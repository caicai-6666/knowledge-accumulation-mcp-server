"""钉钉企业内部应用工作通知（Markdown）领域服务与客户端生命周期管理。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Literal

from app.config.dingtalk import DingTalkSettings, load_dingtalk_settings
from app.infrastructure.dingtalk import DingTalkClient, DingTalkError
from app.schema.dingtalk_work_notification import (
    DingTalkWorkNotificationResult,
    SendDingTalkWorkNotificationArguments,
)

_ASYNC_SEND_V2_PATH = "/topapi/message/corpconversation/asyncsend_v2"
_TOKEN_ERRCODES = frozenset({40014, 42001, 88})

WorkNotificationErrorCode = Literal[
    "invalid_arguments",
    "not_configured",
    "auth_unavailable",
    "upstream_rejected",
    "delivery_uncertain",
    "upstream_unavailable",
]


class WorkNotificationError(RuntimeError):
    """钉钉工作通知受控业务异常，不泄露凭据或上游原始消息。"""

    def __init__(
        self,
        error_code: WorkNotificationErrorCode,
        message: str,
        required_action: str,
        *,
        uncertain: bool = False,
        upstream_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code: WorkNotificationErrorCode = error_code
        self.message = message
        self.required_action = required_action
        self.uncertain = uncertain
        self.upstream_code = upstream_code


class DingTalkWorkNotificationService:
    """封装钉钉工作通知提交、凭据校验与自建客户端生命周期管理。"""

    def __init__(
        self,
        *,
        settings: DingTalkSettings | None = None,
        settings_loader: Callable[[], DingTalkSettings] = load_dingtalk_settings,
        client: DingTalkClient | None = None,
        client_factory: Callable[[DingTalkSettings], DingTalkClient] | None = None,
    ) -> None:
        self._settings = settings
        self._settings_loader = settings_loader
        self._injected_client = client
        self._owned_client: DingTalkClient | None = None
        self._client_factory = client_factory or (lambda cfg: DingTalkClient(cfg))
        self._lock = asyncio.Lock()
        self._closed = False

    def _resolve_settings_and_agent_id(self) -> tuple[DingTalkSettings, int]:
        try:
            resolved = self._settings if self._settings is not None else self._settings_loader()
            agent_id = resolved.require_work_notification_credentials()
            return resolved, agent_id
        except ValueError as exc:
            raise WorkNotificationError(
                "not_configured",
                f"钉钉工作通知尚未完成配置：{exc}",
                "请在环境变量或 .env 中正确配置 DINGTALK_CORP_ID、DINGTALK_APP_KEY、DINGTALK_APP_SECRET 与正整数 DINGTALK_AGENT_ID 后重试。",
                uncertain=False,
            ) from None

    async def _get_client(self, resolved_settings: DingTalkSettings) -> DingTalkClient:
        if self._injected_client is not None:
            return self._injected_client
        async with self._lock:
            if self._closed:
                raise WorkNotificationError(
                    "upstream_unavailable",
                    "钉钉工作通知服务已关闭，无法发送请求。",
                    "请确认服务实例处于运行状态后重试。",
                    uncertain=False,
                )
            if self._owned_client is None:
                try:
                    self._owned_client = self._client_factory(resolved_settings)
                except ValueError as exc:
                    raise WorkNotificationError(
                        "not_configured",
                        f"钉钉客户端配置不完整：{exc}",
                        "请核对 DINGTALK_CORP_ID、DINGTALK_APP_KEY、DINGTALK_APP_SECRET 与代理配置后重试。",
                        uncertain=False,
                    ) from None
            return self._owned_client

    async def aclose(self) -> None:
        """关闭服务自建的 DingTalkClient；不关闭外部显式注入的 client。"""
        async with self._lock:
            self._closed = True
            owned = self._owned_client
            self._owned_client = None
        if owned is not None:
            await owned.close()

    async def send_markdown(
        self,
        args: SendDingTalkWorkNotificationArguments,
    ) -> DingTalkWorkNotificationResult:
        """调用钉钉 `asyncsend_v2` 向指定员工列表发送 Markdown 工作通知。"""
        resolved_settings, agent_id = self._resolve_settings_and_agent_id()
        client = await self._get_client(resolved_settings)

        formatted_title = f"【{args.app_name}】{args.title}"
        formatted_text = (
            f"#### {args.title}\n\n"
            f"---\n\n"
            f"{args.text}\n\n"
            f"---\n\n"
            f"> 来源：{args.app_name}"
        )

        try:
            payload = await client.call_legacy(
                _ASYNC_SEND_V2_PATH,
                {
                    "agent_id": agent_id,
                    "userid_list": ",".join(args.user_ids),
                    "to_all_user": False,
                    "msg": {
                        "msgtype": "markdown",
                        "markdown": {
                            "title": formatted_title,
                            "text": formatted_text,
                        },
                    },
                },
                unwrap_result=False,
                retry_on_token_expired=True,
                uncertain_on_transport_error=True,
            )
        except asyncio.CancelledError:
            raise
        except DingTalkError as exc:
            numeric_code = exc.code if type(exc.code) is int else None
            if exc.uncertain:
                raise WorkNotificationError(
                    "delivery_uncertain",
                    "工作通知请求已发出，但因超时、连接中断或服务端异常无法确认钉钉是否已受理。",
                    "切勿盲目重发，请先在钉钉管理后台或工作通知记录中核对确认未发送后再决定是否重试。",
                    uncertain=True,
                    upstream_code=numeric_code,
                ) from None
            if (
                exc.status == 401
                or (numeric_code is not None and numeric_code in _TOKEN_ERRCODES)
                or "认证" in str(exc)
            ):
                raise WorkNotificationError(
                    "auth_unavailable",
                    "钉钉企业内部应用认证失败，工作通知未发送。",
                    "请核对 DINGTALK_CORP_ID、DINGTALK_APP_KEY、DINGTALK_APP_SECRET 配置及应用状态后重试。",
                    uncertain=False,
                    upstream_code=numeric_code,
                ) from None
            if numeric_code is not None:
                raise WorkNotificationError(
                    "upstream_rejected",
                    f"钉钉工作通知接口拒绝了本次请求（错误码：{numeric_code}），通知未发送。",
                    "请核对 DINGTALK_AGENT_ID、目标员工 userid 是否在应用可见范围内，以及工作通知权限与发送频控后重试。",
                    uncertain=False,
                    upstream_code=numeric_code,
                ) from None
            raise WorkNotificationError(
                "upstream_unavailable",
                "钉钉工作通知服务暂时不可用，通知未发送。",
                "请检查网络连接或固定出口代理配置后稍后重试。",
                uncertain=False,
            ) from None

        task_id = payload.get("task_id")
        if type(task_id) is not int or task_id <= 0:
            raise WorkNotificationError(
                "delivery_uncertain",
                "钉钉工作通知接口返回成功但缺少有效的异步任务 ID（task_id），无法确认后续状态。",
                "切勿盲目重发，请先在钉钉工作通知记录中核对消息是否已发送。",
                uncertain=True,
            )

        return DingTalkWorkNotificationResult(
            status="submitted",
            task_id=task_id,
            recipient_count=len(args.user_ids),
            user_ids=list(args.user_ids),
            app_name=args.app_name,
            title=args.title,
        )
