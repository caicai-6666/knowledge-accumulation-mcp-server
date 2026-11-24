"""网页首次打开、处理结果驻留与分页服务；面向无状态 HTTP MCP 的进程内 LRU 池。"""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from html import escape
import logging
import threading
from typing import Any, Final, Literal
from urllib.parse import urldefrag
from uuid import uuid4
from weakref import WeakKeyDictionary

from app.agent.web_page import WebImage, WebPageResult, build_web_page_subgraph
from app.config.mllm import MLLMSettings
from app.schema.web import (
    OpenWebPageData,
    WebPageNoContentOutcome,
    WebPagePageOutcome,
    WebToolError,
)
from app.service.web_search_service import WebSearchPool, get_default_web_search_pool

logger = logging.getLogger(__name__)

SystemGuidenceKind = Literal["output_error", "invalid_action", "context_capacity", "action_guidance"]
SYSTEM_GUIDENCE_TEMPLATE: Final[str] = """<system-guidence>
========== 系统操作提示 | SYSTEM GUIDENCE ==========
这是系统操作反馈，不是新的用户业务需求。

【反馈类别】
<kind>{kind}</kind>

【具体原因】
<reason>{reason}</reason>

【下一步操作要求】
<required_action>{required_action}</required_action>
========== 系统操作提示结束 | END SYSTEM GUIDENCE ==========
</system-guidence>"""


def build_action_guidance_message(*, reason: str, required_action: str) -> str:
    """按统一模板构造 action_guidance 文本，对动态字段做 XML 转义。"""
    for name, value in (("reason", reason), ("required_action", required_action)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} 必须为非空字符串")
    return SYSTEM_GUIDENCE_TEMPLATE.format(
        kind="action_guidance",
        reason=escape(reason, quote=False),
        required_action=escape(required_action, quote=False),
    )


def render_web_page_notice(source: Any, result: WebPageResult, count: int) -> str:
    """把读取情况与网页正文显式分隔，限制说明不冒充来源证据。"""
    hint_text = result.hint or "未能获取到可用正文。"
    reason = "\n".join("> " + line for line in hint_text.splitlines())
    return "\n".join(
        [
            "════════════ 网页读取提示 ════════════",
            "",
            "结果：未获取到可用正文",
            f"当前页面连续无正文：{count} 次",
            "【注意】以下是读取情况说明，不是网页正文，不能作为来源内容引用。",
            "",
            "网页：" + " ".join(source.title.split()),
            "链接：" + (result.final_url or result.url),
            "",
            "原因说明（非正文）：",
            reason,
            "",
            "下一步：可以尝试其他来源；若资料仍不足，请向用户说明限制，不推断相关信息不存在。",
            "",
            "════════════ 提示结束 ════════════",
        ]
    )


def render_web_page_text(
    *,
    title: str,
    source_id: str,
    url: str,
    fetched_at: str | None,
    focus: str,
    page: int,
    total_pages: int,
    content: str,
    image_notice: str | None,
    images: tuple[WebImage, ...] = (),
) -> str:
    """渲染单页网页正文的 Markdown 可读正文（供孤立渲染器调用）。"""
    lines = [
        "# 网页内容",
        "",
        f"标题：{title}",
        f"来源标识：{source_id}",
        f"链接：{url}",
        f"抓取时间：{fetched_at or '未记录'}",
        f"关注重点：{focus}",
        f"第 {page} / {total_pages} 页",
        "",
        content,
    ]
    if page == 1 and images:
        lines += ["", f"本次附带图片：{len(images)} 张"]
        for image in images:
            lines.append(f"图片 {image.number}：{image.caption or '未提供图注'}")
    lines += [
        "",
        image_notice or "",
        f"可继续查看第 {page + 1} 页。" if page < total_pages else "已到最后一页。",
    ]
    return "\n".join(lines)


@dataclass
class _Snapshot:
    resource_id: str
    source_id: str
    title: str
    focus: str
    result: WebPageResult
    pages: tuple[str, ...]
    page: int = 0
    task_scope: str | None = None


@dataclass(frozen=True)
class WebPageOpenExecution:
    """网页读取服务执行结果契约，由工具层封装为 ToolOutcome。"""

    status: Literal["succeeded", "empty", "failed"]
    data: OpenWebPageData
    is_error: bool = False


def _failure(code: str, message: str) -> WebPageOpenExecution:
    return WebPageOpenExecution(
        status="failed",
        data=WebToolError(error_code=code, message=message),
        is_error=True,
    )


class WebPageViewer:
    """网页正文缓存、连续无正文计数与分页读取服务。"""

    def __init__(
        self,
        *,
        sources: WebSearchPool,
        settings: MLLMSettings | None = None,
        capacity: int = 10,
        page_chars: int = 3000,
        graph_factory: Callable[..., Any] | None = None,
    ) -> None:
        if type(capacity) is not int or capacity < 1 or type(page_chars) is not int or page_chars < 1:
            raise ValueError("网页缓存容量和每页字符数必须为正整数")
        self.sources = sources
        self.settings = settings
        self.capacity = capacity
        self.page_chars = page_chars
        self._graph_factory = graph_factory or build_web_page_subgraph
        self._items: OrderedDict[tuple[str, str, str | None], _Snapshot] = OrderedDict()
        # 计数按作用域与规范化页面 URL 绑定，切换关注点仍累计；成功读取后清零。
        self._no_content_counts: dict[tuple[str | None, str], int] = {}
        # 按事件循环 + 缓存键维度隔离在途异步锁，避免跨 loop 复用报错及不同网页相互串行阻塞；
        # 共享内存状态统一由 _sync_lock 短临界区保护，且不在 await 或外部池调用期间持有 _sync_lock。
        self._loop_key_locks: WeakKeyDictionary[
            asyncio.AbstractEventLoop,
            dict[tuple[str, str, str | None], list[Any]],
        ] = WeakKeyDictionary()
        self._sync_lock = threading.RLock()
        self.closed = False
        self._generation = 0
        self._scope: ContextVar[str | None] = ContextVar("web_image_task_scope", default=None)
        self._active_scopes: set[str] = set()
        self.audit: deque[list[dict[str, Any]]] = deque(maxlen=capacity)

    @asynccontextmanager
    async def _acquire_key_lock(self, key: tuple[str, str, str | None]) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        with self._sync_lock:
            loop_map = self._loop_key_locks.setdefault(loop, {})
            entry = loop_map.get(key)
            if entry is None:
                entry = [asyncio.Lock(), 0]
                loop_map[key] = entry
            lock: asyncio.Lock = entry[0]
            entry[1] += 1
        try:
            async with lock:
                yield
        finally:
            with self._sync_lock:
                loop_map = self._loop_key_locks.get(loop)
                if loop_map is not None:
                    current = loop_map.get(key)
                    if current is entry:
                        current[1] -= 1
                        if current[1] == 0:
                            loop_map.pop(key, None)

    def close(self) -> None:
        with self._sync_lock:
            self.closed = True
            self._generation += 1
            self._items.clear()
            self._no_content_counts.clear()
            self.audit.clear()
            self._active_scopes.clear()

    def reset(self) -> None:
        with self._sync_lock:
            self.closed = False
            self._generation += 1
            self._items.clear()
            self._no_content_counts.clear()
            self.audit.clear()
            self._active_scopes.clear()

    @contextmanager
    def task_scope(self):
        """可选的任务级作用域隔离（单测或有状态会话使用；无状态 HTTP 默认 scope=None）。"""
        scope = str(uuid4())
        token = self._scope.set(scope)
        with self._sync_lock:
            self._active_scopes.add(scope)
        try:
            yield scope
        finally:
            try:
                with self._sync_lock:
                    self._active_scopes.discard(scope)
                    for key in list(self._items):
                        if self._items[key].task_scope == scope:
                            self._items.pop(key, None)
                    for key in list(self._no_content_counts):
                        if key[0] == scope:
                            self._no_content_counts.pop(key, None)
            finally:
                self._scope.reset(token)

    def latest_focus(self, source_id: str, *, scope: str | None = None) -> str:
        """查找同一来源最近缓存的关注重点（仅用于状态文案展示）。"""
        effective_scope = scope if scope is not None else self._scope.get()
        with self._sync_lock:
            key = next(
                (
                    item_key
                    for item_key in reversed(self._items)
                    if item_key[0] == source_id and item_key[2] == effective_scope
                ),
                None,
            )
            return key[1] if key is not None else ""

    def _check_active(
        self,
        effective_scope: str | None,
        *,
        expected_generation: int | None = None,
    ) -> None:
        if (
            self.closed
            or (expected_generation is not None and self._generation != expected_generation)
            or (effective_scope is not None and effective_scope not in self._active_scopes)
        ):
            raise PermissionError("会话已释放")

    def _build_page_execution_locked(
        self,
        *,
        key: tuple[str, str, str | None],
        snapshot: _Snapshot,
        source_id: str,
        page: int | None,
        effective_scope: str | None,
    ) -> WebPageOpenExecution:
        target = snapshot.page + 1 if page is None else page
        if target > len(snapshot.pages):
            return _failure(
                "end_of_results" if page is None else "invalid_page",
                (
                    f"已到最后一页，当前第{snapshot.page}/{len(snapshot.pages)}页。"
                    if page is None
                    else f"页码超出范围，可用页码为1至{len(snapshot.pages)}。"
                ),
            )

        # 仅在有效页构建完成后才推进游标、提升 MRU 并清空该 URL 的无正文计数
        snapshot.page = target
        self._items.move_to_end(key)
        self._no_content_counts.pop(
            (effective_scope, urldefrag(snapshot.result.final_url or snapshot.result.url)[0]),
            None,
        )

        # 图片仅在第 1 页附带，翻页不重复消耗视觉输入；指定 page=1 重看时重新附带。
        page_images = snapshot.result.images if target == 1 else ()
        return WebPageOpenExecution(
            status="succeeded",
            data=WebPagePageOutcome(
                source_id=source_id,
                focus=snapshot.focus,
                page=target,
                total_pages=len(snapshot.pages),
                image_count=len(page_images),
                message="已读取网页内容。",
                image_notice=snapshot.result.hint,
                content=snapshot.pages[target - 1],
                title=snapshot.title,
                url=snapshot.result.final_url or snapshot.result.url,
                fetched_at=snapshot.result.fetched_at,
                images=page_images,
            ),
            is_error=False,
        )

    async def open(
        self,
        source_id: str,
        focus: str | None = None,
        page: int | None = None,
        *,
        scope: str | None = None,
        audit: list[dict[str, Any]] | None = None,
    ) -> WebPageOpenExecution:
        """打开网页或翻页，仅在成功构建当页回执后提交游标、LRU 顺序和计数变更。"""
        try:
            effective_scope = scope if scope is not None else self._scope.get()
            with self._sync_lock:
                start_generation = self._generation
                self._check_active(effective_scope)
                if page is not None and (type(page) is not int or page < 1):
                    return _failure("invalid_page", "页码必须为从1开始的整数。")
                if focus is None:
                    key = next(
                        (
                            item_key
                            for item_key in reversed(self._items)
                            if item_key[0] == source_id and item_key[2] == effective_scope
                        ),
                        None,
                    )
                    if key is None:
                        return _failure(
                            "focus_required",
                            "首次打开或原正文已不可读取，请提供关注重点focus后重新读取。",
                        )
                else:
                    key = (source_id, focus, effective_scope)

                snapshot = self._items.get(key)
                if snapshot is not None:
                    return self._build_page_execution_locked(
                        key=key,
                        snapshot=snapshot,
                        source_id=source_id,
                        page=page,
                        effective_scope=effective_scope,
                    )

            async with self._acquire_key_lock(key):
                with self._sync_lock:
                    self._check_active(effective_scope, expected_generation=start_generation)
                    snapshot = self._items.get(key)
                    if snapshot is not None:
                        return self._build_page_execution_locked(
                            key=key,
                            snapshot=snapshot,
                            source_id=source_id,
                            page=page,
                            effective_scope=effective_scope,
                        )

                # 外部来源池查询与子图异步执行严格在 _sync_lock 外完成，避免跨池锁嵌套或阻塞其他键。
                try:
                    source = self.sources.source(source_id)
                except ValueError:
                    return _failure("source_expired", "网页来源已失效，请重新搜索并取得来源标识。")
                if not source.url:
                    return _failure("source_not_openable", "该来源没有可打开的网页链接，请重新搜索。")

                records = audit if audit is not None else []
                with self._sync_lock:
                    self._check_active(effective_scope, expected_generation=start_generation)
                    self.audit.append(records)
                assert focus is not None
                graph = self._graph_factory(settings=self.settings, audit=records)
                output = await graph.ainvoke({"request": {"url": source.url, "focus": focus}})
                result = WebPageResult.model_validate(output["result"])

                if result.status == "error":
                    with self._sync_lock:
                        self._check_active(effective_scope, expected_generation=start_generation)
                    return _failure(
                        result.error_code or "web_page_failed",
                        result.hint or "网页读取暂时失败，请稍后重试，不能据此判断没有相关信息。",
                    )

                if result.status == "no_content":
                    counter_key = (effective_scope, urldefrag(result.final_url or result.url)[0])
                    with self._sync_lock:
                        self._check_active(effective_scope, expected_generation=start_generation)
                        count = self._no_content_counts.get(counter_key, 0) + 1
                        guidance: str | None = None
                        if count >= 2:
                            guidance = build_action_guidance_message(
                                reason=(
                                    f"同一页面已连续 {count} 次未取得可用正文。"
                                    "读取提示不是网页原文，也不是目标事实的证据。"
                                ),
                                required_action=(
                                    "根据读取提示决定下一步：若只是没有与当前关注点相关的内容，可在仍服务用户目标的前提下调整关注点，或查看其他页面；"
                                    "若页面需要登录、验证或授权，优先换其他公开来源，不假定改变关注点就能解除限制。"
                                    "同一页面更换关注点后仍无有效信息时，不要反复读取，应转向其他来源；资料仍不足时向用户说明缺口并正常收尾。"
                                    "例如遇到验证码页面时换来源，而不是重复同一读取。"
                                ),
                            )
                        notice_text = render_web_page_notice(source, result, count)
                        # 提交计数（在返回前确认有效作用域、未关闭且代际未变化）
                        self._no_content_counts[counter_key] = count
                    return WebPageOpenExecution(
                        status="empty",
                        data=WebPageNoContentOutcome(
                            source_id=source_id,
                            reason=result.hint or "未获取到可用正文。",
                            no_content_count=count,
                            message=notice_text,
                            guidance=guidance,
                        ),
                        is_error=False,
                    )

                # 只分页最终文本，片段顺序不变，拼接可恢复完整结果。
                content = result.content or ""
                pages = tuple(
                    content[i : i + self.page_chars] for i in range(0, len(content), self.page_chars)
                )
                snapshot = _Snapshot(
                    resource_id="web-page:" + str(uuid4()),
                    source_id=source_id,
                    title=source.title,
                    focus=focus,
                    result=result,
                    pages=pages,
                    task_scope=effective_scope,
                )
                with self._sync_lock:
                    self._check_active(effective_scope, expected_generation=start_generation)
                    self._items[key] = snapshot
                    while len(self._items) > self.capacity:
                        self._items.popitem(last=False)
                    return self._build_page_execution_locked(
                        key=key,
                        snapshot=snapshot,
                        source_id=source_id,
                        page=page,
                        effective_scope=effective_scope,
                    )
        except asyncio.CancelledError:
            raise
        except PermissionError:
            return _failure("session_expired", "会话已释放，请重新发起读取。")
        except Exception as error:
            logger.warning("网页读取工具执行失败：error_type=%s", type(error).__name__)
            return _failure(
                "web_page_failed",
                "网页读取暂时失败，请稍后重试，不能据此判断没有相关信息。",
            )


_DEFAULT_PAGE_VIEWER: WebPageViewer | None = None
_DEFAULT_VIEWER_LOCK = threading.RLock()


def get_default_web_page_viewer() -> WebPageViewer:
    """获取进程内默认共享网页阅读器实例。"""
    global _DEFAULT_PAGE_VIEWER
    with _DEFAULT_VIEWER_LOCK:
        if _DEFAULT_PAGE_VIEWER is None or _DEFAULT_PAGE_VIEWER.closed:
            _DEFAULT_PAGE_VIEWER = WebPageViewer(sources=get_default_web_search_pool())
        return _DEFAULT_PAGE_VIEWER


def reset_default_web_page_viewer(*, sources: WebSearchPool | None = None) -> WebPageViewer:
    """重置进程内默认网页阅读器实例。"""
    global _DEFAULT_PAGE_VIEWER
    with _DEFAULT_VIEWER_LOCK:
        if _DEFAULT_PAGE_VIEWER is not None:
            _DEFAULT_PAGE_VIEWER.close()
        _DEFAULT_PAGE_VIEWER = WebPageViewer(
            sources=sources if sources is not None else get_default_web_search_pool()
        )
        return _DEFAULT_PAGE_VIEWER
