"""中间件平台注册登录与心跳 HTTP 契约适配，不在客户端保存会话状态。"""

from __future__ import annotations

from typing import Literal, TypeVar

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator


class MiddlewareSessionResponse(BaseModel):
    """中间件平台会话续期（心跳）响应契约。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(
        pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$",
        description="中间件确认的平台代号。",
    )
    expires_in_seconds: int = Field(gt=0, strict=True, description="平台会话有效期，单位为秒。")
    heartbeat_interval_seconds: int = Field(gt=0, strict=True, description="平台心跳间隔，单位为秒。")

    @model_validator(mode="after")
    def validate_interval(self) -> MiddlewareSessionResponse:
        if self.heartbeat_interval_seconds >= self.expires_in_seconds:
            raise ValueError("心跳间隔必须小于会话有效期")
        return self


class MiddlewareLoginResponse(MiddlewareSessionResponse):
    """中间件平台登录响应契约。"""

    access_token: SecretStr = Field(min_length=1, exclude=True, description="平台会话令牌。")
    token_type: Literal["bearer"] = Field(description="令牌类型。")

    @model_validator(mode="after")
    def validate_token(self) -> MiddlewareLoginResponse:
        token = self.access_token.get_secret_value()
        if not token.strip() or token != token.strip():
            raise ValueError("令牌不得为空白或含首尾空白")
        return self


_ResponseT = TypeVar("_ResponseT", bound=MiddlewareSessionResponse)


class MiddlewareClient:
    """只封装中间件平台登录与心跳契约，不自动重试，不记录请求凭据或响应正文。"""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = 30,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            timeout=timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    @staticmethod
    def _validate_response(
        response: httpx.Response,
        model: type[_ResponseT],
        platform_code: str,
    ) -> _ResponseT:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("中间件成功响应状态必须为 200")
        result = model.model_validate(response.json())
        if result.code != platform_code:
            raise ValueError("中间件响应平台与请求不一致")
        return result

    async def login(self, platform_code: str, secret: SecretStr) -> MiddlewareLoginResponse:
        """向中间件申请平台会话令牌。"""
        response = await self._http.post(
            "middleware-service/api/platform/login",
            json={"platform_code": platform_code, "secret": secret.get_secret_value()},
        )
        return self._validate_response(response, MiddlewareLoginResponse, platform_code)

    async def heartbeat(self, platform_code: str, token: SecretStr) -> MiddlewareSessionResponse:
        """发送平台心跳以续期当前会话；不携带或修改用户登录状态。"""
        response = await self._http.post(
            "middleware-service/api/platform/heartbeat",
            headers={"Authorization": f"Bearer {token.get_secret_value()}"},
        )
        return self._validate_response(response, MiddlewareSessionResponse, platform_code)

    async def close(self) -> None:
        """关闭底层异步 HTTP 客户端。"""
        await self._http.aclose()
