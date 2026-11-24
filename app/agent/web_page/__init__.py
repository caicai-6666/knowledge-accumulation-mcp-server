"""网页首次读取子图：HTTP、正文提取、图片筛选与模型精炼；外层负责来源及缓存。"""

from __future__ import annotations

from app.agent.web_page.state import WebPageInput, WebPageOutput, WebPageState
from app.agent.web_page.workflow import build_web_page_subgraph
from app.schema.web import WebImage, WebPageRefinement, WebPageRequest, WebPageResult

__all__ = [
    "WebImage",
    "WebPageInput",
    "WebPageOutput",
    "WebPageRefinement",
    "WebPageRequest",
    "WebPageResult",
    "WebPageState",
    "build_web_page_subgraph",
]
