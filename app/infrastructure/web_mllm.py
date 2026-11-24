"""网页内部路由与精炼的模型适配；完整响应供私有审计使用。"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass
import json
from typing import Any, Self

import httpx
from openai import APIConnectionError, APIResponseValidationError, APIStatusError, AsyncOpenAI

from app.config.mllm import MLLMGenerationSettings, MLLMSettings
from app.infrastructure.model_concurrency import get_model_request_limiter


class WebMLLMRequestError(RuntimeError):
    """配置、输入、响应格式或不可重试的网页模型请求错误。"""


class WebMLLMUnavailableError(RuntimeError):
    """连接、超时、限流或服务端故障；由调用方决定是否降级或重试。"""


def build_api_base_url(base_url: str) -> str:
    """规范化 OpenAI 兼容服务端根地址，确保以 /v1/ 结尾。"""
    base = str(base_url).rstrip("/")
    return (base if base.endswith("/v1") else base + "/v1") + "/"


@dataclass(frozen=True, slots=True)
class WebCompletion:
    raw_response: dict[str, Any]
    assistant_message: dict[str, Any]
    content: str
    finish_reason: str | None
    tool_calls: tuple[Any, ...]
    usage: dict[str, Any]


class WebMLLMClient:
    """网页路由与内容精炼用 OpenAI 兼容聊天客户端。"""

    def __init__(
        self,
        settings: MLLMSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self._client = AsyncOpenAI(
            api_key=settings.api_key.get_secret_value() or "unused",
            base_url=build_api_base_url(str(settings.base_url)),
            max_retries=0,
            http_client=httpx.AsyncClient(
                timeout=settings.timeout_seconds,
                trust_env=False,
                follow_redirects=False,
                transport=transport,
            ),
        )

    async def __aenter__(self) -> Self:
        if self._client.is_closed():
            raise WebMLLMRequestError("网页处理模型客户端已关闭")
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    async def close(self) -> None:
        if not self._client.is_closed():
            await self._client.close()

    async def create_chat_completion(
        self,
        *,
        messages: list[dict[str, Any]],
        generation: MLLMGenerationSettings | None = None,
    ) -> WebCompletion:
        """发起单次聊天补全并保留完整的助手消息与思考字段供内部消费。"""
        if self._client.is_closed():
            raise WebMLLMRequestError("网页处理模型客户端已关闭")
        active_generation = self.settings.generation if generation is None else generation
        template = self.settings.thinking_template_kwargs()
        try:
            async with asyncio.timeout(self.settings.timeout_seconds):
                async with get_model_request_limiter("mllm", self._settings_max_concurrent()):
                    response = await self._client.chat.completions.create(
                        model=self.settings.model,
                        messages=deepcopy(messages),
                        temperature=active_generation.temperature,
                        top_p=active_generation.top_p,
                        max_completion_tokens=active_generation.max_completion_tokens,
                        extra_body={"chat_template_kwargs": template},
                    )
            if not hasattr(response, "model_dump"):
                raise WebMLLMRequestError("网页处理模型响应不符合接口契约")
            raw = response.model_dump(mode="json", exclude_none=False)
            if not isinstance(raw, dict):
                raise WebMLLMRequestError("网页处理模型响应不符合接口契约")
            choices = raw.get("choices")
            if not isinstance(choices, list) or not choices:
                raise WebMLLMRequestError("网页处理模型未返回响应")
            choice = choices[0]
            if not isinstance(choice, dict):
                raise WebMLLMRequestError("网页处理模型响应不符合接口契约")
            message = choice.get("message")
            if not isinstance(message, dict):
                raise WebMLLMRequestError("网页处理模型响应不符合接口契约")
            content = message.get("content")
            if content is None:
                content = ""
            elif not isinstance(content, str):
                raise WebMLLMRequestError("网页处理模型响应不符合接口契约")
            finish_reason = choice.get("finish_reason")
            if finish_reason is not None and not isinstance(finish_reason, str):
                raise WebMLLMRequestError("网页处理模型响应不符合接口契约")
            tool_calls_raw = message.get("tool_calls")
            if tool_calls_raw is None:
                tool_calls: tuple[Any, ...] = ()
            elif isinstance(tool_calls_raw, list):
                tool_calls = tuple(tool_calls_raw)
            else:
                raise WebMLLMRequestError("网页处理模型响应不符合接口契约")
            usage = raw.get("usage")
            if usage is None:
                usage = {}
            elif not isinstance(usage, dict):
                raise WebMLLMRequestError("网页处理模型响应不符合接口契约")
            return WebCompletion(
                raw_response=raw,
                assistant_message=message,
                content=content,
                finish_reason=finish_reason,
                tool_calls=tool_calls,
                usage=usage,
            )
        except APIStatusError as exc:
            # 脱敏映射远端 HTTP 错误，避免泄露上游 URL、请求凭据或原始响应正文。
            error_type = (
                WebMLLMUnavailableError
                if exc.status_code >= 500 or exc.status_code in {408, 409, 429}
                else WebMLLMRequestError
            )
            raise error_type(f"网页处理模型请求失败：HTTP {exc.status_code}") from exc
        except (APIConnectionError, TimeoutError) as exc:
            raise WebMLLMUnavailableError("网页处理模型连接失败或请求超时") from exc
        except (APIResponseValidationError, json.JSONDecodeError, AttributeError, TypeError, ValueError) as exc:
            raise WebMLLMRequestError("网页处理模型响应不符合接口契约") from exc

    def _settings_max_concurrent(self) -> int:
        return self.settings.max_concurrent_requests
