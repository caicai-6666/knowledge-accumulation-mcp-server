"""钉钉企业内部应用连接基座：应用 Token 单飞缓存刷新与新旧版 OpenAPI 统一调用。

所有请求统一经由 `DingTalkHTTPClient` 与可选 `DINGTALK_PROXY_URL` 发出，不读取系统代理，
代理失败绝不回退直连，异常与日志不携带上游正文、签名 URL 或应用凭据。
"""

from __future__ import annotations

import asyncio
import json
import logging
from time import monotonic
from typing import Any, Self

import httpx
from pydantic import BaseModel, Field, SecretStr, field_validator

from app.config.dingtalk import DingTalkSettings
from app.infrastructure.dingtalk_http import DingTalkHTTPClient

logger = logging.getLogger(__name__)

_TOKEN_ENDPOINT_PATH = "/v1.0/oauth2/accessToken"
_API_BASE_URL = "https://api.dingtalk.com"
_LEGACY_BASE_URL = "https://oapi.dingtalk.com"
_TOKEN_URL = _API_BASE_URL + _TOKEN_ENDPOINT_PATH
_TOKEN_RESPONSE_MAX_BYTES = 1024 * 1024
_ERROR_BODY_MAX_BYTES = 64 * 1024
_ALLOWED_API_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_TOKEN_ERROR_CODES = frozenset({40014, 42001, 88})


class DingTalkError(RuntimeError):
    """钉钉基础设施受控异常基类（仅暴露安全状态、错误码与结果不确定标记）。"""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | int | None = None,
        uncertain: bool = False,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.uncertain = uncertain


class DingTalkRequestError(DingTalkError):
    """配置、入参、客户端已关闭或不可重试的调用方/权限错误。"""


class DingTalkUnavailableError(DingTalkError):
    """网络、代理、超时、限流、认证刷新失败或上游服务不可用错误。"""


class _ApplicationToken(BaseModel):
    accessToken: SecretStr = Field(min_length=1)
    expireIn: int = Field(gt=0, strict=True)

    @field_validator("accessToken")
    @classmethod
    def validate_access_token(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if not raw.strip() or raw != raw.strip():
            raise ValueError("应用令牌不能为空或包含首尾空白")
        return value


class DingTalkClient:
    """钉钉企业内部应用 Token 管理与新旧版 OpenAPI 统一调用基座。"""

    def __init__(
        self,
        settings: DingTalkSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_response_bytes: int = 4 * 1024 * 1024,
    ) -> None:
        settings.require_credentials()
        if type(max_response_bytes) is not int or max_response_bytes <= 0:
            raise ValueError("max_response_bytes 必须为正整数")
        self._settings = settings
        self._max_response_bytes = max_response_bytes
        self._client = DingTalkHTTPClient(
            proxy_url=settings.dingtalk_proxy_url,
            timeout=settings.timeout_seconds,
            transport=transport,
        )
        self._token: SecretStr | None = None
        self._expires_at = 0.0
        self._lock = asyncio.Lock()
        self._closed = False

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> None:
        await self.close()

    def _check_open(self) -> None:
        if self._closed:
            raise DingTalkRequestError("钉钉客户端已关闭")

    def _resolve_limit(self, max_response_bytes: int | None) -> int:
        if max_response_bytes is None:
            return self._max_response_bytes
        if type(max_response_bytes) is not int or max_response_bytes <= 0:
            raise DingTalkRequestError("max_response_bytes 必须为正整数")
        return max_response_bytes

    @staticmethod
    def _validate_api_path(path: str) -> None:
        if (
            not isinstance(path, str)
            or not path.startswith("/v1.0/")
            or "://" in path
            or "?" in path
            or "#" in path
            or any(ch.isspace() for ch in path)
            or ".." in path.split("/")
        ):
            raise DingTalkRequestError("钉钉新版接口路径必须是以 /v1.0/ 开头的合法路径")

    @staticmethod
    def _validate_legacy_path(path: str) -> None:
        if (
            not isinstance(path, str)
            or not path.startswith("/")
            or "://" in path
            or "?" in path
            or "#" in path
            or any(ch.isspace() for ch in path)
            or ".." in path.split("/")
        ):
            raise DingTalkRequestError("钉钉旧版接口路径必须是以 / 开头的合法路径")

    @staticmethod
    async def _read_bounded_json(response: httpx.Response, *, limit: int) -> Any:
        data = bytearray()
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > limit:
                raise ValueError("响应体大小超出上限")
            data.extend(chunk)
        return json.loads(data)

    async def _clear_token(self, token: str) -> None:
        async with self._lock:
            if self._token is not None and self._token.get_secret_value() == token:
                self._token = None
                self._expires_at = 0.0

    async def close(self) -> None:
        """清空应用 Token 缓存并关闭底层异步 HTTP 客户端。"""
        self._closed = True
        async with self._lock:
            self._token = None
            self._expires_at = 0.0
        await self._client.aclose()

    def create_download_client(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> DingTalkHTTPClient:
        """创建独立的附件/资源下载客户端，复用固定代理配置且不共享应用鉴权头。"""
        self._check_open()
        return DingTalkHTTPClient(
            proxy_url=self._settings.dingtalk_proxy_url,
            pinned_download=True,
            timeout=self._settings.timeout_seconds,
            transport=transport,
        )

    async def get_application_token(self) -> str:
        """获取或刷新企业内部应用 accessToken，在单进程内对并发请求合并单飞。"""
        self._check_open()
        async with self._lock:
            self._check_open()
            if self._token is not None and monotonic() < self._expires_at:
                return self._token.get_secret_value()
            try:
                async with asyncio.timeout(self._settings.timeout_seconds):
                    async with self._client.stream(
                        "POST",
                        _TOKEN_URL,
                        json={
                            "appKey": self._settings.app_key.get_secret_value(),
                            "appSecret": self._settings.app_secret.get_secret_value(),
                        },
                    ) as response:
                        if response.status_code != 200:
                            logger.warning(
                                "钉钉应用认证请求失败：endpoint=%s status=%s",
                                _TOKEN_ENDPOINT_PATH,
                                response.status_code,
                            )
                            raise DingTalkUnavailableError(
                                "钉钉应用认证暂不可用",
                                status=response.status_code,
                            )
                        payload = await self._read_bounded_json(
                            response,
                            limit=_TOKEN_RESPONSE_MAX_BYTES,
                        )
                token = _ApplicationToken.model_validate(payload)
            except asyncio.CancelledError:
                raise
            except DingTalkError:
                raise
            except (httpx.HTTPError, ValueError, TypeError, TimeoutError) as error:
                logger.warning(
                    "钉钉应用认证异常：endpoint=%s error_type=%s",
                    _TOKEN_ENDPOINT_PATH,
                    type(error).__name__,
                )
                raise DingTalkUnavailableError("钉钉应用认证暂不可用") from None

            self._token = token.accessToken
            self._expires_at = monotonic() + token.expireIn - min(60, token.expireIn / 10)
            return self._token.get_secret_value()

    async def call_api(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        unwrap_result: bool = False,
        retry_on_unauthorized: bool = True,
        max_response_bytes: int | None = None,
    ) -> Any:
        """调用新版 `https://api.dingtalk.com/v1.0/*` 接口，统一处理 401 刷新与脱敏错误。"""
        self._check_open()
        method_upper = method.upper() if isinstance(method, str) else ""
        if method_upper not in _ALLOWED_API_METHODS:
            raise DingTalkRequestError("不支持的钉钉接口 HTTP 方法")
        self._validate_api_path(path)
        limit = self._resolve_limit(max_response_bytes)

        for attempt in range(2):
            token = await self.get_application_token()
            try:
                async with asyncio.timeout(self._settings.timeout_seconds):
                    async with self._client.stream(
                        method_upper,
                        _API_BASE_URL + path,
                        params=params,
                        json=json_body,
                        headers={"x-acs-dingtalk-access-token": token},
                    ) as response:
                        status = response.status_code
                        if status == 401:
                            logger.warning("钉钉接口认证失效：endpoint=%s status=401", path)
                            await self._clear_token(token)
                            if retry_on_unauthorized and attempt == 0:
                                continue
                            raise DingTalkUnavailableError("钉钉应用认证暂不可用", status=401)

                        if status >= 400:
                            err_code: str | int | None = None
                            try:
                                err_payload = await self._read_bounded_json(
                                    response,
                                    limit=min(limit, _ERROR_BODY_MAX_BYTES),
                                )
                                if isinstance(err_payload, dict):
                                    raw_code = err_payload.get("code")
                                    if isinstance(raw_code, (str, int)) and not isinstance(raw_code, bool):
                                        err_code = raw_code
                            except (httpx.HTTPError, ValueError, TypeError):
                                pass
                            logger.warning(
                                "钉钉接口请求失败：endpoint=%s status=%s code=%s",
                                path,
                                status,
                                err_code,
                            )
                            if status == 403:
                                raise DingTalkRequestError(
                                    "钉钉应用未开通所需接口权限",
                                    status=status,
                                    code=err_code,
                                )
                            if status == 400:
                                raise DingTalkRequestError(
                                    "钉钉接口参数不合法",
                                    status=status,
                                    code=err_code,
                                )
                            if status == 404:
                                raise DingTalkRequestError(
                                    "钉钉接口目标资源不存在",
                                    status=status,
                                    code=err_code,
                                )
                            raise DingTalkUnavailableError(
                                "钉钉接口暂不可用",
                                status=status,
                                code=err_code,
                            )

                        if status != 200:
                            logger.warning("钉钉接口状态异常：endpoint=%s status=%s", path, status)
                            raise DingTalkUnavailableError("钉钉接口暂不可用", status=status)

                        payload = await self._read_bounded_json(response, limit=limit)
            except asyncio.CancelledError:
                raise
            except DingTalkError:
                raise
            except (httpx.HTTPError, ValueError, TypeError, TimeoutError) as error:
                logger.warning(
                    "钉钉接口请求异常：endpoint=%s error_type=%s",
                    path,
                    type(error).__name__,
                )
                raise DingTalkUnavailableError("钉钉接口请求失败") from None

            if not isinstance(payload, dict):
                raise DingTalkUnavailableError("钉钉接口响应异常")
            has_errcode = "errcode" in payload and payload.get("errcode") != 0
            has_code = "code" in payload and payload.get("code") is not None
            if payload.get("success") is False or has_code or has_errcode:
                biz_code = payload.get("code") if has_code else payload.get("errcode")
                safe_code = (
                    biz_code if isinstance(biz_code, (str, int)) and not isinstance(biz_code, bool) else None
                )
                logger.warning("钉钉接口业务失败：endpoint=%s code=%s", path, safe_code)
                raise DingTalkUnavailableError("钉钉接口暂不可用", code=safe_code)

            if unwrap_result:
                if "result" not in payload:
                    raise DingTalkUnavailableError("钉钉接口响应缺少 result 字段")
                return payload["result"]
            return payload

        raise DingTalkUnavailableError("钉钉接口暂不可用")

    async def call_legacy(
        self,
        path: str,
        body: dict[str, Any],
        *,
        unwrap_result: bool = True,
        retry_on_token_expired: bool = True,
        uncertain_on_transport_error: bool = False,
        max_response_bytes: int | None = None,
    ) -> dict[str, Any]:
        """调用旧版 `https://oapi.dingtalk.com/*` POST 接口，校验 errcode 及可选 result 解包。"""
        self._check_open()
        self._validate_legacy_path(path)
        if not isinstance(body, dict):
            raise DingTalkRequestError("钉钉旧版接口请求体必须为字典")
        limit = self._resolve_limit(max_response_bytes)

        for attempt in range(2):
            token = await self.get_application_token()
            try:
                async with asyncio.timeout(self._settings.timeout_seconds):
                    async with self._client.stream(
                        "POST",
                        _LEGACY_BASE_URL + path,
                        params={"access_token": token},
                        json=body,
                    ) as response:
                        if response.status_code != 200:
                            logger.warning(
                                "钉钉旧版接口状态异常：endpoint=%s status=%s",
                                path,
                                response.status_code,
                            )
                            raise DingTalkUnavailableError(
                                "钉钉旧版接口暂不可用",
                                status=response.status_code,
                                uncertain=uncertain_on_transport_error and response.status_code >= 500,
                            )
                        payload = await self._read_bounded_json(response, limit=limit)
                if not isinstance(payload, dict) or type(payload.get("errcode")) is not int:
                    raise ValueError("钉钉旧版接口响应格式异常")
                errcode = payload["errcode"]
                if errcode == 0:
                    if not unwrap_result:
                        return payload
                    result = payload.get("result")
                    if not isinstance(result, dict):
                        raise ValueError("钉钉旧版接口缺少结果对象")
                    return result
            except asyncio.CancelledError:
                raise
            except DingTalkError:
                raise
            except (httpx.HTTPError, ValueError, TypeError, TimeoutError) as error:
                # 仅记录固定路径和异常类别，避免 query 中的 access_token 泄漏。
                logger.warning(
                    "钉钉旧版接口请求失败：endpoint=%s error_type=%s",
                    path,
                    type(error).__name__,
                )
                raise DingTalkUnavailableError(
                    "钉钉旧版接口暂不可用",
                    uncertain=uncertain_on_transport_error,
                ) from None

            logger.warning("钉钉旧版接口业务失败：endpoint=%s errcode=%s", path, errcode)
            if errcode in _TOKEN_ERROR_CODES:
                await self._clear_token(token)
                if retry_on_token_expired and attempt == 0:
                    continue
                raise DingTalkUnavailableError("钉钉应用凭证刷新失败", code=errcode, uncertain=False)
            raise DingTalkUnavailableError("钉钉旧版接口调用失败", code=errcode, uncertain=False)

        raise DingTalkUnavailableError("钉钉旧版接口暂不可用")
