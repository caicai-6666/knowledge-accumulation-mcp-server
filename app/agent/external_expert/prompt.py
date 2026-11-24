"""外部专家系统提示词构造、提问格式化与答复模板渲染（从 schema 层统一重导出）。"""

from __future__ import annotations

from app.schema.external_expert import (
    DEFAULT_EXPERT_SYSTEM_PROMPT,
    EXPERT_FIXED_CONSTRAINTS,
    EXPERT_PROMPT_AUTHORING_GUIDANCE,
    EXTERNAL_EXPERT_PROMPT_VERSION,
    EXTERNAL_EXPERT_RENDER_VERSION,
    build_external_expert_system_prompt,
    format_expert_user_question,
    render_external_expert_reply,
)

__all__ = [
    "DEFAULT_EXPERT_SYSTEM_PROMPT",
    "EXPERT_FIXED_CONSTRAINTS",
    "EXPERT_PROMPT_AUTHORING_GUIDANCE",
    "EXTERNAL_EXPERT_PROMPT_VERSION",
    "EXTERNAL_EXPERT_RENDER_VERSION",
    "build_external_expert_system_prompt",
    "format_expert_user_question",
    "render_external_expert_reply",
]
