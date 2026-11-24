"""网页正文读取通用 MCP 工具、独立渲染钩子与第 2 梯队网页工具统一装配入口。"""

from textwrap import dedent
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ContentBlock, TextContent, ToolAnnotations
from pydantic import Field, StrictInt, StringConstraints, ValidationError

from app.config.mllm import MLLMSettings
from app.schema.web import (
    OPEN_FOCUS_DESCRIPTION,
    OPEN_KEYWORDS_DESCRIPTION,
    OPEN_PAGE_DESCRIPTION,
    OpenWebPageArguments,
    OpenWebPageData,
    SOURCE_ID_DESCRIPTION,
    WebPageNoContentOutcome,
    WebPagePageOutcome,
    WebToolError,
)
from app.service.web_page_service import WebPageViewer, render_web_page_text
from app.service.web_search_service import (
    WebSearchPool,
    WebSearchService,
    get_default_web_search_pool,
)
from app.tool.base import ToolOutcome, ToolProgress, make_image_content, register_rendered_tool
from app.tool.web_search import register_web_search_tools

OPEN_WEB_PAGE_TOOL_DESCRIPTION = (
    "当你需要阅读搜索候选网页的正文和相关图片时，使用这个工具。"
    "首次提供来源标识和阅读需求，默认摘取相关原文，保留原语言及必要条件；"
    "可在focus中要求全文保留、不翻译，此时直接返回提取原文；要求局部筛选、摘要或翻译时按需求处理。"
    "返回第一页及选中图片；继续阅读同一需求时省略focus和page翻到下一页，重看图片指定page=1。"
    "修改focus会重新读取。没有可用正文时正常返回独立的“网页读取提示”和 no_content，不生成正文页面；"
    "提示不是来源原文或事实证据，可换来源或向用户说明限制，不推断信息不存在。"
    "取得正文也不保证全文完整，需留意来源限制和遗漏；未读取的图片不能凭图注推断，搜索摘要不能当作已核实正文。"
)


def render_web_page_feedback(outcome: ToolOutcome[OpenWebPageData]) -> str | list[ContentBlock]:
    """独立只读渲染钩子：将网页读取结果渲染为文本（第 1 页有图片时附带 ImageContent）。"""
    data = outcome.data
    if outcome.is_error or isinstance(data, WebToolError):
        message = data.message if isinstance(data, WebToolError) else "网页读取暂时失败，请稍后重试。"
        return dedent(
            f"""
            ### 网页读取

            状态：读取失败，阅读位置未推进。
            原因及处理方向：{message}
            """
        ).strip()

    if isinstance(data, WebPageNoContentOutcome):
        if data.guidance:
            return f"{data.message}\n\n{data.guidance}"
        return data.message

    assert isinstance(data, WebPagePageOutcome)
    page_text = render_web_page_text(
        title=data.title,
        source_id=data.source_id,
        url=data.url,
        fetched_at=data.fetched_at,
        focus=data.focus,
        page=data.page,
        total_pages=data.total_pages,
        content=data.content,
        image_notice=data.image_notice,
        images=data.images,
    )
    header = dedent(
        f"""
        ### 网页读取

        状态：查看记录已提交
        来源标识：{data.source_id}
        当前页：第 {data.page} / {data.total_pages} 页
        本次图片：{data.image_count} 张
        资料状态：可读正文和图片见下方资料；可继续翻页或指定有效页码重看，不推断未展示内容。
        """
    ).strip()
    blocks: list[ContentBlock] = [TextContent(type="text", text=f"{header}\n\n{page_text}")]
    if data.page == 1 and data.images:
        for image in data.images:
            blocks.append(make_image_content(image.png, mime_type="image/png"))
    return blocks


def register_web_page_tools(
    server: MCPServer,
    *,
    search_pool: WebSearchPool | None = None,
    page_viewer: WebPageViewer | None = None,
    web_page_runner: Any | None = None,
    mllm_settings: MLLMSettings | None = None,
) -> WebPageViewer:
    """向指定 MCPServer 注册 open_web_page 通用工具。"""
    if search_pool is not None and page_viewer is not None and page_viewer.sources is not search_pool:
        raise ValueError("显式传入的 page_viewer.sources 必须与 search_pool 为同一实例")
    resolved_pool = (
        search_pool
        if search_pool is not None
        else (page_viewer.sources if page_viewer is not None else get_default_web_search_pool())
    )
    viewer = (
        page_viewer
        if page_viewer is not None
        else WebPageViewer(
            sources=resolved_pool,
            settings=mllm_settings,
            graph_factory=web_page_runner,
        )
    )

    async def execute_open_web_page(
        source_id: Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1),
            Field(description=SOURCE_ID_DESCRIPTION),
        ],
        focus: Annotated[
            Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)] | None,
            Field(description=OPEN_FOCUS_DESCRIPTION),
        ] = None,
        keywords: Annotated[
            list[
                Annotated[
                    str,
                    Field(min_length=1, max_length=24, description="简短状态展示关键词，1 至 24 个字符。"),
                ]
            ],
            Field(max_length=5, description=OPEN_KEYWORDS_DESCRIPTION),
        ] = [],
        page: Annotated[StrictInt | None, Field(description=OPEN_PAGE_DESCRIPTION)] = None,
    ) -> ToolOutcome[OpenWebPageData]:
        try:
            args = OpenWebPageArguments(
                source_id=source_id,
                focus=focus,
                keywords=keywords,
                page=page,
            )
        except ValidationError:
            return ToolOutcome(
                status="failed",
                data=WebToolError(
                    error_code="invalid_arguments",
                    message="网页读取参数不合法，请检查来源标识、关注重点和页码后重试。",
                ),
                is_error=True,
            )

        # keywords 仅用于状态展示，严格不传入缓存键或提取流程
        result = await viewer.open(args.source_id, focus=args.focus, page=args.page)
        return ToolOutcome(
            status=result.status,
            data=result.data,
            is_error=result.is_error,
        )

    register_rendered_tool(
        server,
        name="open_web_page",
        title="读取网页正文",
        description=OPEN_WEB_PAGE_TOOL_DESCRIPTION,
        progress=ToolProgress(type="online-search", message="正在读取网页"),
        executor=execute_open_web_page,
        renderer=render_web_page_feedback,
        annotations=ToolAnnotations(
            title="读取网页正文",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )

    return viewer


def register_web_tools(
    server: MCPServer,
    *,
    search_pool: WebSearchPool | None = None,
    search_service: WebSearchService | None = None,
    page_viewer: WebPageViewer | None = None,
    web_page_runner: Any | None = None,
    mllm_settings: MLLMSettings | None = None,
) -> tuple[WebSearchPool, WebPageViewer]:
    """为单个 MCPServer 实例统一装配并共享同一搜索结果池的网页搜索与网页读取工具。"""
    if search_pool is not None and page_viewer is not None and page_viewer.sources is not search_pool:
        raise ValueError("显式传入的 page_viewer.sources 必须与 search_pool 为同一实例")
    resolved_pool = (
        search_pool
        if search_pool is not None
        else (page_viewer.sources if page_viewer is not None else WebSearchPool())
    )
    register_web_search_tools(
        server,
        search_pool=resolved_pool,
        search_service=search_service,
    )
    viewer = register_web_page_tools(
        server,
        search_pool=resolved_pool,
        page_viewer=page_viewer,
        web_page_runner=web_page_runner,
        mllm_settings=mllm_settings,
    )
    return resolved_pool, viewer
