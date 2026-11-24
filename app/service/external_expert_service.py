"""外部专家会话池与单轮原子提交服务（不依赖 agent/tool/router 层）。"""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from app.config.deepseek import load_deepseek_settings
from app.infrastructure.deepseek import (
    DeepSeekClient,
    DeepSeekCompletion,
    DeepSeekRequestError,
    DeepSeekUnavailableError,
)
from app.schema.external_expert import (
    AskExternalExpertArguments,
    ContinueExternalExpertArguments,
    ExternalExpertErrorResult,
    ExternalExpertReplyResult,
    build_external_expert_system_prompt,
    format_expert_user_question,
    render_external_expert_reply,
)

ExternalExpertOutcome = ExternalExpertReplyResult | ExternalExpertErrorResult
ReplyRenderer = Callable[..., str]
ModelInvoker = Callable[..., Awaitable[DeepSeekCompletion]]


@dataclass
class _ExpertSession:
    messages: list[dict[str, Any]]
    rounds: int = 0
    busy: bool = False


class ExternalExpertSessionPool:
    """单事件循环内的 LRU 专家会话池；在途会话锁定防驱逐，失败严格回滚不提交半轮历史。

    支持延迟创建 DeepSeekClient，避免无密钥环境下服务端启动失败；
    close/aclose 仅释放由池自身延迟创建的客户端，不关闭调用方注入的共享客户端。
    """

    def __init__(
        self,
        client: DeepSeekClient | None = None,
        *,
        conversation_id: str = "mcp-server",
        capacity: int = 10,
        max_rounds: int = 20,
        max_history_chars: int = 100_000,
        audit: Callable[[dict[str, Any]], None] | None = None,
        client_factory: Callable[[], DeepSeekClient] | None = None,
        prompt_builder: Callable[[str | None], str] | None = None,
        question_formatter: Callable[[str], str] | None = None,
        reply_renderer: ReplyRenderer | None = None,
    ) -> None:
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("必须绑定宿主会话标识")
        if any(type(n) is not int or n < 1 for n in (capacity, max_rounds, max_history_chars)):
            raise ValueError("池容量、轮数及历史字符上限必须为正整数")
        self.conversation_id = conversation_id
        self._client = client
        self._owns_client = False
        self._client_factory = client_factory
        self._audit = audit
        self._prompt_builder = (
            prompt_builder if prompt_builder is not None else build_external_expert_system_prompt
        )
        self._question_formatter = (
            question_formatter if question_formatter is not None else format_expert_user_question
        )
        self._reply_renderer = (
            reply_renderer if reply_renderer is not None else render_external_expert_reply
        )
        self.capacity = capacity
        self.max_rounds = max_rounds
        self.max_history_chars = max_history_chars
        self._sessions: OrderedDict[str, _ExpertSession] = OrderedDict()
        self._closed = False

    @property
    def busy(self) -> bool:
        return any(entry.busy for entry in self._sessions.values())

    def close(self) -> None:
        """同步释放全部会话槽位；在途异步完成时将被识别为已释放并丢弃结果。"""
        self._closed = True
        self._sessions.clear()

    async def aclose(self) -> None:
        """关闭会话池，并在客户端由本池创建时安全关闭底层连接。"""
        self.close()
        if self._owns_client and self._client is not None:
            client = self._client
            self._client = None
            await client.close()

    def _get_or_create_client(self) -> DeepSeekClient:
        """按需延迟初始化 DeepSeekClient，避免服务端启动期因未配置密钥而崩溃。"""
        if self._client is not None:
            return self._client
        client = (
            self._client_factory()
            if self._client_factory is not None
            else DeepSeekClient(load_deepseek_settings())
        )
        self._client = client
        self._owns_client = True
        return client

    def _record(self, event: dict[str, Any]) -> None:
        if self._audit is not None:
            try:
                self._audit(event)
            except Exception:
                # 审计旁路异常不得影响已确认的会话提交或错误返回状态。
                pass

    @staticmethod
    def _error(
        code: str,
        message: str,
        session_id: str | None = None,
    ) -> ExternalExpertErrorResult:
        return ExternalExpertErrorResult(
            status="error",
            error_code=code,
            message=message,
            session_id=session_id,
        )

    async def ask(
        self,
        arguments: AskExternalExpertArguments | dict[str, Any],
        *,
        audit: Callable[[dict[str, Any]], None] | None = None,
    ) -> ExternalExpertOutcome:
        """直接发起新专家会话的便捷入口；默认强制保留固定共同规则与标准答复渲染。"""
        args = AskExternalExpertArguments.model_validate(arguments)
        system_prompt_text = self._prompt_builder(args.system_prompt)
        user_content = self._question_formatter(args.question)
        return await self.execute_new_session(
            system_prompt_text=system_prompt_text,
            user_content=user_content,
            reply_renderer=self._reply_renderer,
            audit=audit,
        )

    async def continue_conversation(
        self,
        arguments: ContinueExternalExpertArguments | dict[str, Any],
        *,
        audit: Callable[[dict[str, Any]], None] | None = None,
    ) -> ExternalExpertOutcome:
        """直接继续已有专家会话的便捷入口；沿用首轮系统职责，不接受职责变更。"""
        args = ContinueExternalExpertArguments.model_validate(arguments)
        user_content = self._question_formatter(args.question)
        return await self.execute_continue_session(
            session_id=args.session_id,
            user_content=user_content,
            reply_renderer=self._reply_renderer,
            audit=audit,
        )

    async def execute_new_session(
        self,
        *,
        system_prompt_text: str,
        user_content: str,
        reply_renderer: ReplyRenderer,
        model_invoker: ModelInvoker | None = None,
        audit: Callable[[dict[str, Any]], None] | None = None,
    ) -> ExternalExpertOutcome:
        """执行首轮专家咨询并在成功后原子注册新会话。"""
        if not isinstance(system_prompt_text, str) or not system_prompt_text.strip():
            raise ValueError("专家系统提示词不能为空")
        if not isinstance(user_content, str) or not user_content.strip():
            raise ValueError("专家求助消息不能为空")
        return await self._execute(
            created=True,
            session_id=None,
            system_prompt_text=system_prompt_text,
            user_content=user_content,
            reply_renderer=reply_renderer,
            model_invoker=model_invoker,
            audit=audit,
        )

    async def execute_continue_session(
        self,
        *,
        session_id: str,
        user_content: str,
        reply_renderer: ReplyRenderer,
        model_invoker: ModelInvoker | None = None,
        audit: Callable[[dict[str, Any]], None] | None = None,
    ) -> ExternalExpertOutcome:
        """复用既有会话历史执行追问，失败时完整保留原有轮次与消息。"""
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("专家会话标识不能为空")
        if not isinstance(user_content, str) or not user_content.strip():
            raise ValueError("专家求助消息不能为空")
        return await self._execute(
            created=False,
            session_id=session_id.strip(),
            system_prompt_text=None,
            user_content=user_content,
            reply_renderer=reply_renderer,
            model_invoker=model_invoker,
            audit=audit,
        )

    async def _execute(
        self,
        *,
        created: bool,
        session_id: str | None,
        system_prompt_text: str | None,
        user_content: str,
        reply_renderer: ReplyRenderer,
        model_invoker: ModelInvoker | None,
        audit: Callable[[dict[str, Any]], None] | None,
    ) -> ExternalExpertOutcome:
        """新建与续聊复用同一原子提交与回滚逻辑，确保并发、驱逐与异常一致性。"""
        if self._closed:
            return self._error("pool_closed", "专家会话池已释放，不能继续求助。")

        sid = session_id
        if created:
            assert system_prompt_text is not None
            entry = _ExpertSession([{"role": "system", "content": system_prompt_text}])
        else:
            assert sid is not None
            entry = self._sessions.get(sid)
            if entry is None:
                return self._error(
                    "session_expired",
                    "专家会话不存在或已驱逐，请调用 ask_external_expert 新建求助并补充必要背景。",
                    sid,
                )
            if entry.busy:
                return self._error(
                    "session_busy",
                    "该专家会话正在回答，请等待本次调用结束后再追问。",
                    sid,
                )

        if entry.rounds >= self.max_rounds:
            return self._error(
                "session_limit",
                "该专家会话已达到轮数上限，请新建会话并提供必要背景。",
                sid,
            )

        messages = deepcopy(entry.messages) + [{"role": "user", "content": user_content}]
        if len(json.dumps(messages, ensure_ascii=False)) > self.max_history_chars:
            return self._error(
                "session_limit",
                "专家会话文字容量不足，请精简本次内容或新建会话；未删除已有历史。",
                sid,
            )

        # 在驱逐或占槽前解析客户端；配置缺失/非法时直接失败，不破坏既有会话槽位。
        try:
            client = self._get_or_create_client()
        except (DeepSeekRequestError, DeepSeekUnavailableError, ValueError):
            return self._error(
                "expert_unavailable",
                "外部专家服务尚未配置或不可用，请稍后再试。",
                None if created else sid,
            )

        # 槽位预留与 busy 标记之间禁止 await，防止单事件循环内并发竞争或驱逐在途条目。
        if created:
            if len(self._sessions) >= self.capacity:
                victim = next(
                    (key for key, value in self._sessions.items() if not value.busy),
                    None,
                )
                if victim is None:
                    return self._error(
                        "pool_busy",
                        "专家会话池均在使用中，请等待正在进行的求助结束。",
                    )
                del self._sessions[victim]
            sid = str(uuid4())
            self._sessions[sid] = entry

        assert sid is not None
        entry.busy = True
        self._sessions.move_to_end(sid)

        committed = False
        event: dict[str, Any] = {
            "conversation_id": self.conversation_id,
            "session_id": sid,
            "messages": messages,
            "status": "cancelled",
        }
        try:
            response = (
                await model_invoker(client, input_items=messages)
                if model_invoker is not None
                else await client.create_response(input_items=messages)
            )
            event["response"] = response.raw_response

            # 在途期间若会话池被关闭或槽位被释放，丢弃迟到响应而不提交状态。
            if self._closed or self._sessions.get(sid) is not entry:
                event["status"] = "released"
                return self._error(
                    "session_expired",
                    "专家会话已释放，本次答复未提交。",
                )

            if not response.is_complete or not response.content.strip():
                event["status"] = "incomplete"
                return self._error(
                    "incomplete_response",
                    "专家答复不完整，本轮未加入会话；请缩小问题范围后重试。",
                    None if created else sid,
                )

            # 保留服务端原生输出项目顺序（含 reasoning / web_search_call / message），保证多轮上下文完整恢复。
            next_messages = messages + deepcopy(list(response.output_items))
            if len(json.dumps(next_messages, ensure_ascii=False)) > self.max_history_chars:
                event["status"] = "history_limit"
                return self._error(
                    "session_limit",
                    "答复超过会话文字容量，本轮未提交；请缩小问题范围或新建会话。",
                    None if created else sid,
                )

            rendered = reply_renderer(
                session_id=sid,
                round_number=entry.rounds + 1,
                content=response.content,
            )
            entry.messages = next_messages
            entry.rounds += 1
            self._sessions.move_to_end(sid)
            committed = True
            event["status"] = "success"
            return ExternalExpertReplyResult(
                status="success",
                session_id=sid,
                round=entry.rounds,
                content=rendered,
            )
        except (DeepSeekRequestError, DeepSeekUnavailableError) as exc:
            event.update(status="failed", error_type=type(exc).__name__)
            return self._error(
                "expert_unavailable"
                if isinstance(exc, DeepSeekUnavailableError)
                else "expert_request_failed",
                "专家请求未成功，本轮未加入会话。请检查求助内容或稍后重试。",
                None if created else sid,
            )
        except Exception as exc:
            event.update(status="failed", error_type=type(exc).__name__)
            raise
        finally:
            entry.busy = False
            # 新建会话未提交时删除临时槽位；续聊失败则保持原 messages 与 rounds 不变。
            if created and not committed and self._sessions.get(sid) is entry:
                del self._sessions[sid]
            self._record(event)
            if audit is not None:
                audit(deepcopy(event))
