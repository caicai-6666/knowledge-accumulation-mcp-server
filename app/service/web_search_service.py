"""网页搜索服务与进程内 LRU 搜索结果池；搜索摘要不等同于网页正文。"""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import logging
import secrets
import threading
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4
from weakref import WeakKeyDictionary

import httpx

from app.config.deepseek import DeepSeekSettings, load_deepseek_settings
from app.schema.web import SearchEntry, SearchWebArguments, WebSearchResult, WebToolError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WebSource:
    """搜索结果集中的单个网页候选来源。"""

    source_id: str
    title: str
    url: str | None
    snippet: str
    channel: str = "general"
    rank: int = 0


@dataclass
class WebSearchSnapshot:
    """单次搜索在结果池中的缓存快照与翻页游标。"""

    query: str
    created_at: str
    sources: tuple[WebSource, ...]
    page: int = 0
    status: str = "success"
    hint: str | None = None


@dataclass(frozen=True)
class SearchPageReference:
    """防篡改的搜索结果分页引用（HMAC-SHA256 签名）。"""

    resource_id: str
    display_id: str
    locator: str
    media_type: Literal["text"] = "text"
    description: str = ""


class SearchResultExpiredError(ValueError):
    """搜索结果集在分页解析前已被释放或不存在。"""


@dataclass(frozen=True)
class SearchViewExecution:
    """分页查看预执行结果，支持延迟提交游标。"""

    result_id: str | None = None
    page: int | None = None
    total_pages: int | None = None
    count: int | None = None
    reference: SearchPageReference | None = None
    error: WebToolError | None = None
    after_commit: Callable[[], bool] | None = None

    @property
    def is_error(self) -> bool:
        return self.error is not None

    def commit(self) -> bool:
        if self.after_commit is not None:
            return self.after_commit()
        return True


def render_web_search_results(
    result_id: str,
    snapshot: WebSearchSnapshot,
    page: int,
    page_size: int,
) -> str:
    """将指定页的搜索结果渲染为面向模型阅读的 Markdown 文本。"""
    total = len(snapshot.sources)
    pages = (total + page_size - 1) // page_size
    lines = [
        "# 搜索结果",
        "",
        f"结果集：{result_id}",
        f"检索词：{snapshot.query}",
        f"检索时间：{snapshot.created_at}",
        f"第 {page} / {pages} 页 · 共 {total} 条",
        "网页摘要不等同于已读取正文。",
    ]
    start = (page - 1) * page_size
    for index, source in enumerate(snapshot.sources[start : start + page_size], start + 1):
        lines += ["", f"## {index}. {source.title}"]
        if source.url:
            lines += [f"来源标识：{source.source_id}", f"链接：{source.url}"]
        lines += ["搜索摘要：" + (source.snippet or "未提供详情")]
    lines += ["", f"可继续查看第 {page + 1} 页。" if page < pages else "已到最后一页。"]
    return "\n".join(lines)


def _normalize_dedup_url(raw_url: str) -> str | None:
    """仅去掉片段并规范化协议/主机；保留查询参数，避免误合并不同正文。"""
    try:
        parts = urlsplit(raw_url.strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))


def _search_error(code: str, hint: str) -> WebSearchResult:
    return WebSearchResult(status="error", error_code=code, hint=hint)


def _parse_web_results(payload: object) -> WebSearchResult:
    """规范化 DeepSeek Search 的 results，保持供应商排序，不把正文当作摘要。"""
    if not isinstance(payload, dict):
        raise ValueError("搜索响应不是对象")
    rows = payload.get("results")
    if not isinstance(rows, list):
        raise ValueError("缺少网页结果数组")
    entries: list[SearchEntry] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("网页条目不是对象")
        title, url = row.get("title"), row.get("url")
        if not isinstance(title, str) or not title.strip() or not isinstance(url, str) or not url.strip():
            raise ValueError("网页缺少标题或链接")
        summary, snippet = row.get("summary"), row.get("snippet")
        if any(v is not None and not isinstance(v, str) for v in (summary, snippet)):
            raise ValueError("摘要格式无效")
        entries.append(
            SearchEntry(
                channel="general",
                rank=len(entries) + 1,
                title=title,
                url=url,  # type: ignore[arg-type]
                content=(summary or "").strip() or (snippet or "").strip(),
            )
        )
    return WebSearchResult(status="success", entries=entries)


def _provider_failure(code: int | str) -> WebSearchResult:
    # 不回显服务商原始消息，避免将敏感请求或不可信正文传给模型。
    mapping = {
        "401": ("deepseek_search_unauthorized", "网页搜索服务鉴权失败，请检查服务配置。"),
        "403": ("deepseek_search_forbidden", "网页搜索服务未获授权，请检查接口权限。"),
        "402": ("deepseek_search_payment_required", "网页搜索服务额度或支付状态异常，请检查账户。"),
        "429": ("deepseek_search_rate_limited", "网页搜索服务请求过于频繁，请稍后重试。"),
    }
    error_code, hint = mapping.get(
        str(code),
        ("deepseek_search_provider_error", "网页搜索服务返回错误，请稍后重试。"),
    )
    return WebSearchResult(status="error", error_code=error_code, hint=hint)


class WebSearchPool:
    """进程内 LRU 搜索结果池；来源映射随所属结果集一起驱逐，不产生悬空映射。"""

    def __init__(self, *, capacity: int = 10, page_size: int = 5) -> None:
        if type(capacity) is not int or capacity < 1 or type(page_size) is not int or page_size < 1:
            raise ValueError("容量和每页条数必须为正整数")
        self.capacity = capacity
        self.page_size = page_size
        self._items: OrderedDict[str, WebSearchSnapshot] = OrderedDict()
        self._key: bytes = secrets.token_bytes(32)
        self._lock = threading.RLock()
        self.closed = False
        self.audit: deque[list[dict[str, Any]]] = deque(maxlen=capacity)

    def close(self) -> None:
        with self._lock:
            self.closed = True
            self._items.clear()
            self.audit.clear()
            self._key = secrets.token_bytes(32)

    def reset(self) -> None:
        with self._lock:
            self.closed = False
            self._items.clear()
            self.audit.clear()
            self._key = secrets.token_bytes(32)

    def _sign(self, resource: str, locator: str, nonce: str) -> str:
        return hmac.new(self._key, f"{resource}\n{locator}\n{nonce}".encode(), hashlib.sha256).hexdigest()

    def put(
        self,
        query: str,
        rows: Iterable[SearchEntry | dict[str, Any]],
        *,
        status: str = "success",
        hint: str | None = None,
    ) -> tuple[str | None, int]:
        with self._lock:
            if self.closed:
                raise ValueError("会话已释放，请重新发起搜索。")
            sources: list[WebSource] = []
            seen: set[str] = set()
            for row in rows:
                if isinstance(row, SearchEntry):
                    raw_url = str(row.url)
                    dedup_key = _normalize_dedup_url(raw_url)
                    if dedup_key is not None:
                        if dedup_key in seen:
                            continue
                        seen.add(dedup_key)
                    sources.append(
                        WebSource(
                            source_id="web-source:" + str(uuid4()),
                            title=" ".join(row.title.split()),
                            url=raw_url,
                            snippet=row.content,
                            channel=row.channel,
                            rank=row.rank,
                        )
                    )
                    continue
                url = str(row.get("href") or row.get("url") or "").strip()
                dedup_key = _normalize_dedup_url(url)
                if dedup_key is None or dedup_key in seen:
                    continue
                seen.add(dedup_key)
                snippet = " ".join(
                    str(row.get("body") or row.get("summary") or row.get("snippet") or "").split()
                )
                sources.append(
                    WebSource(
                        source_id="web-source:" + str(uuid4()),
                        title=" ".join(str(row.get("title") or url).split()),
                        url=url,
                        snippet=snippet,
                    )
                )
            if not sources:
                return None, 0
            result_id = "web-search:" + str(uuid4())
            self._items[result_id] = WebSearchSnapshot(
                query=query,
                created_at=datetime.now(timezone.utc).isoformat(),
                sources=tuple(sources),
                status=status,
                hint=hint,
            )
            while len(self._items) > self.capacity:
                self._items.popitem(last=False)
            return result_id, len(sources)

    def source(self, source_id: str) -> WebSource:
        with self._lock:
            for result_id, snapshot in self._items.items():
                for source in snapshot.sources:
                    if source.source_id == source_id:
                        self._items.move_to_end(result_id)
                        return source
            raise ValueError("网页来源已失效，请重新搜索。")

    async def view(
        self,
        result_id: str,
        page: int | None = None,
        *,
        defer_commit: bool = False,
    ) -> SearchViewExecution:
        with self._lock:
            snapshot = self._items.get(result_id)
            if snapshot is None:
                return SearchViewExecution(
                    error=WebToolError(
                        error_code="result_expired",
                        message="搜索结果已释放或不存在，请重新搜索。",
                    )
                )
            pages = (len(snapshot.sources) + self.page_size - 1) // self.page_size
            target = snapshot.page + 1 if page is None else page
            if type(target) is not int or target < 1 or target > pages:
                if page is None:
                    return SearchViewExecution(
                        error=WebToolError(
                            error_code="end_of_results",
                            message=f"已到最后一页，当前第{snapshot.page}/{pages}页；如需重看，请明确指定有效页码。",
                        )
                    )
                return SearchViewExecution(
                    error=WebToolError(
                        error_code="invalid_page",
                        message=f"页码非法，请指定1至{pages}之间的整数。",
                    )
                )

            def commit() -> bool:
                with self._lock:
                    if not self.closed and self._items.get(result_id) is snapshot:
                        snapshot.page = target
                        self._items.move_to_end(result_id)
                        return True
                    return False

            # 一次打开对应一次展示；签名防篡改且不需要积累无限引用映射。
            locator, nonce = f"page:{target}", str(uuid4())
            ref = SearchPageReference(
                resource_id=result_id,
                locator=locator,
                display_id=nonce + "." + self._sign(result_id, locator, nonce),
                media_type="text",
                description=f"搜索结果第{target}/{pages}页，共{len(snapshot.sources)}条",
            )
            execution = SearchViewExecution(
                result_id=result_id,
                page=target,
                total_pages=pages,
                count=len(snapshot.sources),
                reference=ref,
                after_commit=commit,
            )
            if defer_commit:
                return execution
            commit()
            return execution

    async def resolve_page(
        self,
        reference: SearchPageReference,
        *,
        raise_on_expired: bool = True,
    ) -> str:
        with self._lock:
            try:
                nonce, signature = reference.display_id.split(".", 1)
                prefix, number = reference.locator.split(":", 1)
                page = int(number)
                if (
                    reference.media_type != "text"
                    or prefix != "page"
                    or page < 1
                    or not hmac.compare_digest(
                        signature, self._sign(reference.resource_id, reference.locator, nonce)
                    )
                ):
                    raise ValueError()
            except (ValueError, AttributeError):
                raise ValueError("网页搜索页面引用无效，请重新查看。") from None
            snapshot = self._items.get(reference.resource_id)
            if snapshot is None:
                if raise_on_expired:
                    raise SearchResultExpiredError("搜索结果已释放或不存在，请重新搜索。")
                return "搜索结果已释放或不存在，请重新搜索。"
            pages = (len(snapshot.sources) + self.page_size - 1) // self.page_size
            if page > pages:
                raise ValueError("网页搜索页面引用无效，请重新查看。")
            return render_web_search_results(reference.resource_id, snapshot, page, self.page_size)


class WebSearchService:
    """直接异步请求 DeepSeek Search；与专家生成分开执行，无模型路由。"""

    def __init__(
        self,
        *,
        settings: DeepSeekSettings | None = None,
        concurrency: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if type(concurrency) is not int or concurrency < 1:
            raise ValueError("搜索并发数必须为正数")
        self.settings = settings
        self._concurrency = concurrency
        self._transport = transport
        # 按事件循环维度隔离信号量，避免跨 asyncio.run 测试复用失效的信号量
        self._semaphores: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
            WeakKeyDictionary()
        )

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        semaphore = self._semaphores.get(loop)
        if semaphore is None:
            semaphore = asyncio.Semaphore(self._concurrency)
            self._semaphores[loop] = semaphore
        return semaphore

    async def search(
        self,
        query: str,
        *,
        audit: list[dict[str, Any]] | None = None,
    ) -> WebSearchResult:
        async with self._get_semaphore():
            return await self._request(query, audit=audit)

    async def _request(
        self,
        query: str,
        *,
        audit: list[dict[str, Any]] | None = None,
    ) -> WebSearchResult:
        request = SearchWebArguments(query=query)
        try:
            config = self.settings or load_deepseek_settings()
        except ValueError:
            return _search_error("deepseek_search_not_configured", "网页搜索服务配置不合法，请联系管理员。")
        key = config.api_key.get_secret_value().strip() if config.api_key else ""
        if not key:
            return _search_error("deepseek_search_not_configured", "网页搜索服务尚未配置，请联系管理员。")
        payload = {"query": request.query, "count": config.search_count, "need_content": False}
        event: dict[str, Any] = {"stage": "general_search", "provider": "deepseek", "request": payload}
        if audit is not None:
            audit.append(event)
        try:
            # 总截止时间覆盖整个请求；禁止重定向，避免鉴权头被转发至其他站点。
            async with asyncio.timeout(config.search_timeout_seconds):
                async with httpx.AsyncClient(
                    timeout=config.search_timeout_seconds,
                    trust_env=config.search_trust_env,
                    follow_redirects=False,
                    transport=self._transport,
                ) as client:
                    # 兼容已配置为 /v1 的 OpenAI 兼容地址，避免拼成 /v1/v1。
                    base_url = config.base_url.rstrip("/")
                    endpoint = "/tools/search" if base_url.endswith("/v1") else "/v1/tools/search"
                    response = await client.post(
                        base_url + endpoint,
                        json=payload,
                        headers={"Authorization": "Bearer " + key},
                    )
            event["http_status"] = response.status_code
            if response.status_code != 200:
                return _provider_failure(response.status_code)
            event["response"] = response.text.replace(key, "[REDACTED]")
            return _parse_web_results(response.json())
        except (TimeoutError, httpx.TimeoutException):
            return _search_error("deepseek_search_timeout", "网页搜索服务响应超时，请稍后重试。")
        except httpx.RequestError:
            return _search_error("deepseek_search_connection_failed", "网页搜索服务连接失败，请稍后重试。")
        except (ValueError, TypeError):
            return _search_error("deepseek_search_invalid_response", "网页搜索服务返回的数据格式异常，请稍后重试。")


_DEFAULT_SEARCH_POOL: WebSearchPool | None = None
_DEFAULT_SEARCH_SERVICE: WebSearchService | None = None
_DEFAULT_LOCK = threading.RLock()


def get_default_web_search_pool() -> WebSearchPool:
    """获取进程内默认共享搜索结果池。"""
    global _DEFAULT_SEARCH_POOL
    with _DEFAULT_LOCK:
        if _DEFAULT_SEARCH_POOL is None or _DEFAULT_SEARCH_POOL.closed:
            _DEFAULT_SEARCH_POOL = WebSearchPool()
        return _DEFAULT_SEARCH_POOL


def reset_default_web_search_pool() -> WebSearchPool:
    """重置进程内默认搜索结果池（主要用于隔离测试）。"""
    global _DEFAULT_SEARCH_POOL
    with _DEFAULT_LOCK:
        if _DEFAULT_SEARCH_POOL is not None:
            _DEFAULT_SEARCH_POOL.close()
        _DEFAULT_SEARCH_POOL = WebSearchPool()
        return _DEFAULT_SEARCH_POOL


def get_default_web_search_service() -> WebSearchService:
    """获取进程内默认共享网页搜索服务实例。"""
    global _DEFAULT_SEARCH_SERVICE
    with _DEFAULT_LOCK:
        if _DEFAULT_SEARCH_SERVICE is None:
            _DEFAULT_SEARCH_SERVICE = WebSearchService()
        return _DEFAULT_SEARCH_SERVICE


def reset_default_web_search_service() -> WebSearchService:
    """重置进程内默认网页搜索服务实例。"""
    global _DEFAULT_SEARCH_SERVICE
    with _DEFAULT_LOCK:
        _DEFAULT_SEARCH_SERVICE = WebSearchService()
        return _DEFAULT_SEARCH_SERVICE
