"""vLLM OpenAI 兼容聊天模型配置。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)

from app.config.server import PROJECT_ROOT


class MLLMGenerationSettings(BaseModel):
    """MLLM 采样与生成长度配置。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    temperature: float = Field(default=0.2, ge=0, allow_inf_nan=False)
    top_p: float = Field(default=0.9, gt=0, le=1, allow_inf_nan=False)
    max_completion_tokens: int = Field(default=4096, gt=0)
    top_k: int = Field(default=20, ge=0)
    min_p: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    presence_penalty: float = Field(default=1.5, ge=-2, le=2, allow_inf_nan=False)
    repetition_penalty: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    seed: int = 3407


class MLLMSettings(BaseModel):
    """网页精炼与路由所需的 OpenAI 兼容聊天模型配置。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: Literal["vllm"] = "vllm"
    endpoint: Literal["chat_completions"] = "chat_completions"
    base_url: HttpUrl
    model: str = Field(default="qwen3.8-flash-next", min_length=1, max_length=200)
    tool_tag_enabled: bool = Field(
        default=True,
        description="是否注入工具格式说明；不改变原生工具协议和思考档位映射。",
    )
    tool_tag_file: str = Field(
        default="qwen3.8-flash-next-nvfp4.txt",
        description="assets/tool-tag 下的单个模板文件名，同时选择模型协议。",
    )
    api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    timeout_seconds: float = Field(default=120, gt=0, allow_inf_nan=False)
    max_concurrent_requests: int = Field(default=8, ge=1)
    context_window_tokens: int = Field(default=131072, gt=0)
    enable_thinking: bool = Field(default=True, description="是否启用 vLLM 原生思考模式。")
    reasoning_effort: Literal["low", "medium", "xhigh"] = Field(
        default="medium",
        description="全局思考强度，统一用于本项目模型调用。",
    )
    generation: MLLMGenerationSettings = Field(default_factory=MLLMGenerationSettings)

    @field_validator("tool_tag_file")
    @classmethod
    def validate_tool_tag_file(cls, value: str) -> str:
        if (
            not value.strip()
            or value != value.strip()
            or value in {".", ".."}
            or any(c in value for c in ("/", "\\", "\x00"))
        ):
            raise ValueError("工具格式模板必须是单个非空文件名")
        return value

    @property
    def tool_tag_path(self) -> Path:
        return PROJECT_ROOT / "assets" / "tool-tag" / self.tool_tag_file

    def thinking_template_kwargs(self, generation: Any = None) -> dict[str, Any]:
        enabled = self.enable_thinking if generation is None else generation.enable_thinking
        effort = self.reasoning_effort if generation is None else generation.reasoning_effort
        result: dict[str, Any] = {"enable_thinking": enabled}
        if enabled:
            # 显式按协议映射思考档位，不猜测服务端模型别名；关闭注入仍保留映射。
            profiles: dict[str, dict[str, int | str]] = {
                "deepseek-v4.1-flash.txt": {"low": 50, "medium": 75, "xhigh": 100},
                "glm-5.3-flash.txt": {"low": "low", "medium": "high", "xhigh": "max"},
                "qwen4.txt": {"low": "low", "medium": "high", "xhigh": "xhigh"},
            }
            result["reasoning_effort"] = profiles.get(self.tool_tag_file, {}).get(effort, effort)
        return result

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        if value != value.strip():
            raise ValueError("模型名称不能包含首尾空白")
        return value

    @model_validator(mode="after")
    def validate_address(self) -> MLLMSettings:
        if self.base_url.username or self.base_url.password or self.base_url.query or self.base_url.fragment:
            raise ValueError("模型地址不能包含凭据、查询参数或片段")
        if self.generation.max_completion_tokens >= self.context_window_tokens:
            raise ValueError("最大生成长度必须小于上下文窗口")
        return self


def load_mllm_settings(env_file: Path | None = None) -> MLLMSettings:
    """读取并校验 MLLM 配置（进程环境变量优先于 .env）。"""
    values = {
        **dotenv_values(env_file if env_file is not None else PROJECT_ROOT / ".env", interpolate=False),
        **os.environ,
    }
    defaults = MLLMGenerationSettings()
    prefix = "VLLM_MLLM_"
    try:
        generation = MLLMGenerationSettings.model_validate(
            {
                "top_k": values.get(prefix + "TOP_K", defaults.top_k),
                "min_p": values.get(prefix + "MIN_P") or None,
                "presence_penalty": values.get(prefix + "PRESENCE_PENALTY", defaults.presence_penalty),
                "repetition_penalty": values.get(prefix + "REPETITION_PENALTY", defaults.repetition_penalty),
                "seed": values.get(prefix + "SEED", defaults.seed),
                "temperature": values.get(prefix + "TEMPERATURE", defaults.temperature),
                "top_p": values.get(prefix + "TOP_P", defaults.top_p),
                "max_completion_tokens": values.get(
                    prefix + "MAX_COMPLETION_TOKENS",
                    defaults.max_completion_tokens,
                ),
            }
        )
        return MLLMSettings(
            provider=values.get(prefix + "PROVIDER", "vllm"),
            endpoint=values.get(prefix + "ENDPOINT", "chat_completions"),
            base_url=values.get(prefix + "BASE_URL") or "",
            model=values.get(prefix + "MODEL", "qwen3.8-flash-next"),
            tool_tag_enabled=values.get(prefix + "TOOL_TAG_ENABLED", "true"),
            tool_tag_file=values.get(prefix + "TOOL_TAG_FILE", "qwen3.8-flash-next-nvfp4.txt"),
            api_key=SecretStr(values.get(prefix + "API_KEY") or ""),
            timeout_seconds=values.get(prefix + "TIMEOUT_SECONDS", "120"),
            max_concurrent_requests=values.get(prefix + "MAX_CONCURRENT_REQUESTS", "8"),
            context_window_tokens=values.get(prefix + "CONTEXT_WINDOW_TOKENS", "131072"),
            enable_thinking=values.get(prefix + "ENABLE_THINKING", "true"),
            reasoning_effort=values.get(prefix + "REASONING_EFFORT", "medium"),
            generation=generation,
        )
    except ValidationError:
        raise ValueError("vLLM 聊天模型配置不完整或不合法，请检查地址、模型、超时和生成参数") from None


def load_optional_mllm_settings(env_file: Path | None = None) -> MLLMSettings | None:
    """当未配置 VLLM_MLLM_BASE_URL 时返回 None，否则按完整规则校验并返回配置。"""
    values = {
        **dotenv_values(env_file if env_file is not None else PROJECT_ROOT / ".env", interpolate=False),
        **os.environ,
    }
    if not (values.get("VLLM_MLLM_BASE_URL") or "").strip():
        return None
    return load_mllm_settings(env_file)
