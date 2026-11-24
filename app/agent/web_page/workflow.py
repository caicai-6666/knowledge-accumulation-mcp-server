"""首次打开网页的串行提取图；正文、无正文与故障均进入统一收束节点。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

import httpx
from langgraph.graph import END, START, StateGraph

from app.agent.web_page.node import (
    extract_text,
    fetch_html,
    finalize,
    load_images,
    refine_content,
    route_after_stage,
)
from app.agent.web_page.routing import preserve_original, route_processing, select_processing
from app.agent.web_page.state import WebPageInput, WebPageOutput, WebPageState
from app.config.mllm import MLLMSettings


def build_web_page_subgraph(
    *,
    timeout_seconds: float = 30,
    max_bytes: int = 3 * 1024 * 1024,
    max_redirects: int = 5,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Callable[[str, int], Awaitable[str]] | None = None,
    settings: MLLMSettings | None = None,
    client: Any | None = None,
    audit: list[dict[str, Any]] | None = None,
    max_attempts: int = 3,
    image_max_candidates: int = 6,
    image_max_selected: int = 3,
    image_max_bytes: int = 4 * 1024 * 1024,
    image_transport: httpx.AsyncBaseTransport | None = None,
    image_resolver: Callable[[str, int], Awaitable[str]] | None = None,
) -> Any:
    """构建并编译网页抓取、正文提取、图片筛选与路由精炼 LangGraph 子图。"""
    if timeout_seconds <= 0 or max_bytes <= 0 or max_redirects < 0:
        raise ValueError("超时与响应上限必须为正数，重定向上限不得为负数")
    if type(max_attempts) is not int or max_attempts < 1:
        raise ValueError("精炼尝试次数必须为正整数")
    if any(
        type(value) is not int or value < 1
        for value in (image_max_candidates, image_max_selected, image_max_bytes)
    ):
        raise ValueError("图片数量和字节上限必须为正整数")

    graph = StateGraph(WebPageState, input_schema=WebPageInput, output_schema=WebPageOutput)
    graph.add_node(
        "fetch_html",
        partial(
            fetch_html,
            timeout_seconds=timeout_seconds,
            max_bytes=max_bytes,
            max_redirects=max_redirects,
            transport=transport,
            resolver=resolver,
        ),
    )
    graph.add_node("extract_text", partial(extract_text, max_images=image_max_candidates))
    graph.add_node(
        "load_images",
        partial(
            load_images,
            transport=image_transport,
            max_bytes=image_max_bytes,
            resolver=image_resolver,
        ),
    )
    graph.add_node(
        "refine_content",
        partial(
            refine_content,
            settings=settings,
            client=client,
            audit=audit,
            max_attempts=max_attempts,
            max_images=image_max_selected,
        ),
    )
    graph.add_node(
        "select_processing",
        partial(select_processing, settings=settings, client=client, audit=audit),
    )
    graph.add_node(
        "preserve_original",
        partial(preserve_original, max_images=image_max_selected),
    )
    graph.add_node("finalize", finalize)

    graph.add_edge(START, "fetch_html")
    graph.add_conditional_edges(
        "fetch_html",
        route_after_stage,
        {"continue": "extract_text", "finalize": "finalize"},
    )
    graph.add_conditional_edges(
        "extract_text",
        route_after_stage,
        {"continue": "load_images", "finalize": "finalize"},
    )
    graph.add_edge("load_images", "select_processing")
    graph.add_conditional_edges(
        "select_processing",
        route_processing,
        {"original": "preserve_original", "refine": "refine_content"},
    )
    graph.add_edge("preserve_original", "finalize")
    graph.add_edge("refine_content", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile()
