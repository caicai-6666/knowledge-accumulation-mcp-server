"""外部专家提示词构造与多轮调用编排模块。"""

from __future__ import annotations

from app.agent.external_expert.prompt import (
    DEFAULT_EXPERT_SYSTEM_PROMPT,
    EXPERT_FIXED_CONSTRAINTS,
    EXPERT_PROMPT_AUTHORING_GUIDANCE,
    EXTERNAL_EXPERT_PROMPT_VERSION,
    EXTERNAL_EXPERT_RENDER_VERSION,
    build_external_expert_system_prompt,
    format_expert_user_question,
    render_external_expert_reply,
)
from app.agent.external_expert.workflow import (
    AuditCallback,
    invoke_external_expert_model,
    run_ask_external_expert,
    run_continue_external_expert,
)

__all__ = [
    "AuditCallback",
    "DEFAULT_EXPERT_SYSTEM_PROMPT",
    "EXPERT_FIXED_CONSTRAINTS",
    "EXPERT_PROMPT_AUTHORING_GUIDANCE",
    "EXTERNAL_EXPERT_PROMPT_VERSION",
    "EXTERNAL_EXPERT_RENDER_VERSION",
    "build_external_expert_system_prompt",
    "format_expert_user_question",
    "invoke_external_expert_model",
    "render_external_expert_reply",
    "run_ask_external_expert",
    "run_continue_external_expert",
]
