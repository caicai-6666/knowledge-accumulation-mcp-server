"""外部专家多轮调用编排工作流（与 MCP 传输及工具注册解耦）。"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from app.agent.external_expert.prompt import (
    build_external_expert_system_prompt,
    format_expert_user_question,
    render_external_expert_reply,
)
from app.infrastructure.deepseek import DeepSeekClient, DeepSeekCompletion
from app.schema.external_expert import (
    AskExternalExpertArguments,
    ContinueExternalExpertArguments,
)
from app.service.external_expert_service import (
    ExternalExpertOutcome,
    ExternalExpertSessionPool,
)

AuditCallback = Callable[[dict[str, Any]], Awaitable[None] | None]


async def invoke_external_expert_model(
    client: DeepSeekClient,
    *,
    input_items: list[dict[str, Any]],
) -> DeepSeekCompletion:
    """调用 DeepSeek Responses API 执行单轮外部专家推理与联网搜索。"""
    return await client.create_response(input_items=input_items)


async def _flush_audit_events(
    events: list[dict[str, Any]],
    on_audit: AuditCallback | None,
) -> None:
    """在 finally 阶段刷新私有审计事件；存储异常直接上抛，避免发布未落盘的成功回执。"""
    if on_audit is None:
        return
    for event in events:
        maybe_awaitable = on_audit(event)
        if inspect.isawaitable(maybe_awaitable):
            await maybe_awaitable


async def run_ask_external_expert(
    session_pool: ExternalExpertSessionPool,
    arguments: AskExternalExpertArguments,
    *,
    on_audit: AuditCallback | None = None,
) -> ExternalExpertOutcome:
    """编排首轮外部专家咨询：构造固定前缀提示词、执行会话池调用并落盘审计。"""
    system_prompt_text = build_external_expert_system_prompt(arguments.system_prompt)
    user_content = format_expert_user_question(arguments.question)
    events: list[dict[str, Any]] = []
    try:
        return await session_pool.execute_new_session(
            system_prompt_text=system_prompt_text,
            user_content=user_content,
            reply_renderer=render_external_expert_reply,
            model_invoker=invoke_external_expert_model,
            audit=events.append,
        )
    finally:
        # 失败、截断和取消也保留完整私有审计；若持久化失败则直接中断发布。
        await _flush_audit_events(events, on_audit)


async def run_continue_external_expert(
    session_pool: ExternalExpertSessionPool,
    arguments: ContinueExternalExpertArguments,
    *,
    on_audit: AuditCallback | None = None,
) -> ExternalExpertOutcome:
    """编排多轮外部专家追问：沿用首轮系统职责并回传完整历史输出项目。"""
    user_content = format_expert_user_question(arguments.question)
    events: list[dict[str, Any]] = []
    try:
        return await session_pool.execute_continue_session(
            session_id=arguments.session_id,
            user_content=user_content,
            reply_renderer=render_external_expert_reply,
            model_invoker=invoke_external_expert_model,
            audit=events.append,
        )
    finally:
        await _flush_audit_events(events, on_audit)


__all__ = [
    "AuditCallback",
    "invoke_external_expert_model",
    "run_ask_external_expert",
    "run_continue_external_expert",
]
