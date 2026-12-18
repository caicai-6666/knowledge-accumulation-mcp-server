"""钉钉工作通知（Markdown）通用 MCP 工具与独立只读渲染钩子。"""

from __future__ import annotations

import asyncio
import re
from textwrap import dedent
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from app.config.dingtalk import DingTalkSettings
from app.infrastructure.dingtalk import DingTalkClient
from app.schema.dingtalk_work_notification import (
    DingTalkWorkNotificationErrorData,
    DingTalkWorkNotificationResult,
    SendDingTalkWorkNotificationArguments,
)
from app.service.dingtalk_work_notification_service import (
    DingTalkWorkNotificationService,
    WorkNotificationError,
)
from app.tool.base import ToolOutcome, ToolProgress, register_rendered_tool

DINGTALK_WORK_NOTIFICATION_TOOL_DESCRIPTION = dedent(
    """
    当你需要通过钉钉企业内部应用「工作通知」通道，向指定员工发送 Markdown 格式通知卡片时，使用这个工具。

    输入约束：
    - `user_ids`：1 到 100 个钉钉企业员工 `userid`（精确企业员工标识，不含空白或逗号）；不支持部门 ID 群发或全员发送。
    - `app_name`：发起本次通知的业务应用名称（1 到 40 个单行非空字符）；工具会自动在通知栏标题与卡片底部弱化署名中展示来源应用。
    - `title`：会话列表、通知栏及卡片顶部展示的单行摘要标题（1 到 64 个单行字符，不含换行与控制字符）。
    - `text`：Markdown 正文内容（1 到 4800 个字符）。工具会自动在卡片顶部插入 `title` 与分隔线、底部插入来源署名，因此 `text` 无需重复标题或来源，建议直接撰写清爽短段落与加粗关键信息。

    行为与业务边界：
    - 仅在服务端完成钉钉工作通知配置后可用。
    - 成功返回的 `task_id` 仅代表钉钉已受理异步发送任务，不代表员工已收到或已读；同员工同内容一天仅送达 1 条。
    - 若返回发送结果不确定，切勿盲目重复发送，应先核对钉钉工作通知记录。
    """
).strip()

_CONTROL_OR_NEWLINE_RE = re.compile(r"[\r\n\t\x00-\x1f\x7f]+")


def _collapse_inline(text: str) -> str:
    return _CONTROL_OR_NEWLINE_RE.sub(" ", text).strip()


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(item) for item in err.get("loc", ())) or "arguments"
        msg = str(err.get("msg", "参数校验失败")).removeprefix("Value error, ").strip()
        parts.append(f"{loc}：{msg}")
    return "；".join(parts) if parts else "工作通知入参不合法。"


def render_dingtalk_work_notification_feedback(
    outcome: ToolOutcome[DingTalkWorkNotificationResult | DingTalkWorkNotificationErrorData],
) -> str:
    """独立只读渲染钩子：将工作通知受理结果或受控错误渲染为模型可读正文。"""
    if isinstance(outcome.data, DingTalkWorkNotificationResult):
        result = outcome.data
        recipients = "、".join(_collapse_inline(uid) for uid in result.user_ids)
        safe_app_name = _collapse_inline(result.app_name)
        safe_title = _collapse_inline(result.title)
        return dedent(
            f"""
            ### 钉钉工作通知

            状态：已受理（异步发送）
            任务 ID：{result.task_id}
            来源应用：{safe_app_name}
            接收人数：{result.recipient_count}
            接收员工：{recipients}
            标题：{safe_title}
            说明：钉钉已受理该异步工作通知任务，不代表员工已收到或已读；同员工同内容一天仅送达 1 条。
            """
        ).strip()

    err = outcome.data
    status_line = "状态：发送结果不确定（请勿盲目重发）" if err.uncertain else "状态：发送失败"
    upstream_line = (
        f"\n钉钉业务错误码：{err.upstream_code}"
        if err.upstream_code is not None
        else ""
    )
    return dedent(
        f"""
        ### 钉钉工作通知

        {status_line}
        错误码：{err.error_code}{upstream_line}
        原因：{err.message}
        建议：{err.required_action}
        """
    ).strip()


def register_dingtalk_work_notification_tool(
    server: MCPServer,
    *,
    settings: DingTalkSettings | None = None,
    client: DingTalkClient | None = None,
    service: DingTalkWorkNotificationService | None = None,
) -> DingTalkWorkNotificationService:
    """向指定 MCPServer 注册 send_dingtalk_work_notification 通用工具，并返回其服务实例。"""
    resolved_service = (
        service
        if service is not None
        else DingTalkWorkNotificationService(settings=settings, client=client)
    )

    async def execute_send_dingtalk_work_notification(
        user_ids: Annotated[
            list[str],
            Field(
                description="接收通知的钉钉企业员工 userid 列表（1 到 100 个非空唯一标识，不含空白或逗号）。",
            ),
        ],
        app_name: Annotated[
            str,
            Field(
                description="发起本次通知的业务应用名称（如“项目管理平台”“合同审查系统”，1 到 40 个单行非空字符），将自动展示在通知栏标题与卡片底部来源署名。",
            ),
        ],
        title: Annotated[
            str,
            Field(
                description="会话列表、系统通知栏及卡片顶部展示的单行摘要标题（1 到 64 个单行非空字符，不含换行与控制字符）。",
            ),
        ],
        text: Annotated[
            str,
            Field(
                description="工作通知卡片的 Markdown 格式正文内容（1 到 4800 个非空字符，无需重复填写顶部标题或底部来源）。",
            ),
        ],
    ) -> ToolOutcome[DingTalkWorkNotificationResult | DingTalkWorkNotificationErrorData]:
        try:
            args = SendDingTalkWorkNotificationArguments(
                user_ids=user_ids,
                app_name=app_name,
                title=title,
                text=text,
            )
        except ValidationError as exc:
            return ToolOutcome(
                status="failed",
                data=DingTalkWorkNotificationErrorData(
                    error_code="invalid_arguments",
                    message=_format_validation_error(exc),
                    required_action="请按 Schema 约束修正 user_ids（1–100 个员工 userid）、app_name（1–40 个单行字符）、title（1–64 个单行字符）和 text（<=4800 字）后重试。",
                    uncertain=False,
                ),
                is_error=True,
            )

        try:
            result = await resolved_service.send_markdown(args)
            return ToolOutcome(status="succeeded", data=result)
        except asyncio.CancelledError:
            raise
        except WorkNotificationError as exc:
            return ToolOutcome(
                status="failed",
                data=DingTalkWorkNotificationErrorData(
                    error_code=exc.error_code,
                    message=exc.message,
                    required_action=exc.required_action,
                    uncertain=exc.uncertain,
                    upstream_code=exc.upstream_code,
                ),
                is_error=True,
            )

    register_rendered_tool(
        server,
        name="send_dingtalk_work_notification",
        title="发送钉钉工作通知",
        description=DINGTALK_WORK_NOTIFICATION_TOOL_DESCRIPTION,
        progress=ToolProgress(type="boardcast", message="正在发送钉钉工作通知"),
        executor=execute_send_dingtalk_work_notification,
        renderer=render_dingtalk_work_notification_feedback,
        annotations=ToolAnnotations(
            title="发送钉钉工作通知",
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )
    return resolved_service
