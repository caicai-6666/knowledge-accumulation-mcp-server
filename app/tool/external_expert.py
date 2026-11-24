"""外部专家通用 MCP 工具注册与独立只读渲染钩子。"""

from collections.abc import Awaitable, Callable
from textwrap import dedent
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from app.agent.external_expert import (
    build_external_expert_system_prompt,
    format_expert_user_question,
    render_external_expert_reply,
    run_ask_external_expert,
    run_continue_external_expert,
)
from app.infrastructure.deepseek import DeepSeekClient
from app.schema.external_expert import (
    ASK_EXTERNAL_EXPERT_DESCRIPTION,
    ASK_QUESTION_DESCRIPTION,
    CONTINUE_EXTERNAL_EXPERT_DESCRIPTION,
    CONTINUE_QUESTION_DESCRIPTION,
    CONTINUE_SESSION_ID_DESCRIPTION,
    EXPERT_PROMPT_AUTHORING_GUIDANCE,
    AskExternalExpertArguments,
    ContinueExternalExpertArguments,
    ExpertText,
    ExternalExpertErrorResult,
    ExternalExpertReplyResult,
)
from app.service.external_expert_service import (
    ExternalExpertOutcome,
    ExternalExpertSessionPool,
)
from app.tool.base import ToolOutcome, ToolProgress, register_rendered_tool

_EXPERT_PROGRESS = ToolProgress(type="external-expert", message="正在咨询外部专家")


def render_expert_feedback(
    outcome: ToolOutcome[ExternalExpertOutcome],
) -> str:
    """独立只读渲染钩子：成功时逐字透传专家答复模板，失败时渲染脱敏错误方向。"""
    data = outcome.data
    if outcome.status == "succeeded" and isinstance(data, ExternalExpertReplyResult):
        # 专家答复已包含会话标识、轮次和适用条件边界，不再二次总结或套 JSON 外壳。
        return data.content
    message = (
        data.message
        if isinstance(data, ExternalExpertErrorResult)
        else data.get("message", "外部专家请求未成功，请稍后重试。")
        if isinstance(data, dict)
        else "外部专家请求未成功，请稍后重试。"
    )
    return dedent(
        f"""
        ### 外部专家咨询

        状态：未取得有效专家答复
        原因及处理方向：{message}
        """
    ).strip()


def _to_tool_outcome(result: ExternalExpertOutcome) -> ToolOutcome[ExternalExpertOutcome]:
    if isinstance(result, ExternalExpertReplyResult):
        return ToolOutcome(status="succeeded", data=result, is_error=False)
    return ToolOutcome(status="failed", data=result, is_error=True)


def register_external_expert_tools(
    server: MCPServer,
    *,
    session_pool: ExternalExpertSessionPool | None = None,
    client: DeepSeekClient | None = None,
    client_factory: Callable[[], DeepSeekClient] | None = None,
    on_audit: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
) -> ExternalExpertSessionPool:
    """向指定 MCPServer 注册 ask_external_expert 与 continue_external_expert 工具。

    返回绑定的 ExternalExpertSessionPool，供宿主在服务关闭阶段统一释放会话与自建客户端。
    """
    pool = (
        session_pool
        if session_pool is not None
        else ExternalExpertSessionPool(
            client=client,
            client_factory=client_factory,
            prompt_builder=build_external_expert_system_prompt,
            question_formatter=format_expert_user_question,
            reply_renderer=render_external_expert_reply,
        )
    )

    async def execute_ask_external_expert(
        question: Annotated[ExpertText, Field(description=ASK_QUESTION_DESCRIPTION)],
        system_prompt: Annotated[
            ExpertText | None,
            Field(description=EXPERT_PROMPT_AUTHORING_GUIDANCE),
        ] = None,
    ) -> ToolOutcome[ExternalExpertOutcome]:
        args = AskExternalExpertArguments(question=question, system_prompt=system_prompt)
        result = await run_ask_external_expert(pool, args, on_audit=on_audit)
        return _to_tool_outcome(result)

    async def execute_continue_external_expert(
        session_id: Annotated[ExpertText, Field(description=CONTINUE_SESSION_ID_DESCRIPTION)],
        question: Annotated[ExpertText, Field(description=CONTINUE_QUESTION_DESCRIPTION)],
    ) -> ToolOutcome[ExternalExpertOutcome]:
        args = ContinueExternalExpertArguments(session_id=session_id, question=question)
        result = await run_continue_external_expert(pool, args, on_audit=on_audit)
        return _to_tool_outcome(result)

    register_rendered_tool(
        server,
        name="ask_external_expert",
        title="咨询外部专家",
        description=ASK_EXTERNAL_EXPERT_DESCRIPTION,
        progress=_EXPERT_PROGRESS,
        executor=execute_ask_external_expert,
        renderer=render_expert_feedback,
        annotations=ToolAnnotations(
            title="咨询外部专家",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )

    register_rendered_tool(
        server,
        name="continue_external_expert",
        title="继续咨询外部专家",
        description=CONTINUE_EXTERNAL_EXPERT_DESCRIPTION,
        progress=_EXPERT_PROGRESS,
        executor=execute_continue_external_expert,
        renderer=render_expert_feedback,
        annotations=ToolAnnotations(
            title="继续咨询外部专家",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )

    return pool


__all__ = [
    "register_external_expert_tools",
    "render_expert_feedback",
]
