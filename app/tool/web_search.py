"""网页搜索与搜索结果分页查看通用 MCP 工具与独立渲染钩子。"""

import logging
from textwrap import dedent
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field, StrictInt, StringConstraints, ValidationError

from app.schema.web import (
    RESULT_ID_DESCRIPTION,
    SEARCH_PAGE_DESCRIPTION,
    SEARCH_QUERY_DESCRIPTION,
    SearchWebArguments,
    SearchWebData,
    ViewWebSearchResultsArguments,
    ViewWebSearchResultsData,
    WebToolError,
)
from app.service.web_search_service import (
    SearchResultExpiredError,
    WebSearchPool,
    WebSearchService,
    get_default_web_search_pool,
    get_default_web_search_service,
)
from app.tool.base import ToolOutcome, ToolProgress, register_rendered_tool

logger = logging.getLogger(__name__)

SEARCH_WEB_TOOL_DESCRIPTION = (
    "当你需要从公开网络寻找资料、事实依据或候选网页时，使用这个工具。"
    "说明要查的对象及所需资料，获得结果集ID和条数后，调用view_web_search_results查看候选；"
    "搜索摘要不代表已读取或核实网页正文。"
)

VIEW_WEB_SEARCH_RESULTS_TOOL_DESCRIPTION = (
    "当你需要查看搜索到的资料或选择可打开的网页时，使用这个工具查看搜索候选。"
    "展示网页标题、链接和摘要。只有带链接的网页来源可以继续打开；"
    "省略页码首次查看第一页，后续查看下一页。"
)


def render_search_feedback(outcome: ToolOutcome[SearchWebData | WebToolError]) -> str:
    """独立只读渲染钩子：渲染 search_web 的模型可读业务正文。"""
    data = outcome.data
    if outcome.is_error or isinstance(data, WebToolError):
        message = data.message if isinstance(data, WebToolError) else "本次搜索未取得可用结果，请稍后重试或调整搜索需求。"
        return dedent(
            f"""
            ### 网页搜索

            状态：查询失败
            原因及处理方向：{message}
            """
        ).strip()
    if data.count == 0:
        return dedent(
            """
            ### 网页搜索

            状态：查询完成，未找到符合条件的结果。
            搜索结果：0 条
            未生成结果集 ID，请调整搜索需求或换用其他来源。
            """
        ).strip()
    return dedent(
        f"""
        ### 网页搜索

        状态：查询成功
        结果集 ID：{data.result_id}
        搜索结果：{data.count} 条
        下一步：调用 view_web_search_results 查看候选及来源标识。
        """
    ).strip()


def render_search_view_feedback(outcome: ToolOutcome[ViewWebSearchResultsData | WebToolError]) -> str:
    """独立只读渲染钩子：渲染 view_web_search_results 的当前页结果与状态提示。"""
    data = outcome.data
    if outcome.is_error or isinstance(data, WebToolError):
        message = data.message if isinstance(data, WebToolError) else "搜索结果查看失败，请重新查看或重新搜索。"
        return dedent(
            f"""
            ### 网页搜索结果查看

            状态：查看失败，页码未推进。
            原因及处理方向：{message}
            """
        ).strip()
    return (
        dedent(
            f"""
            ### 网页搜索结果查看

            状态：查看记录已提交
            结果集 ID：{data.result_id}
            当前页：第 {data.page} / {data.total_pages} 页
            搜索结果：{data.count} 条
            资料状态：候选见下方资料；可继续翻页或明确指定有效页码重看，末页不循环。
            """
        ).strip()
        + "\n\n"
        + data.content
    )


def register_web_search_tools(
    server: MCPServer,
    *,
    search_pool: WebSearchPool | None = None,
    search_service: WebSearchService | None = None,
) -> WebSearchPool:
    """向指定 MCPServer 注册 search_web 与 view_web_search_results 工具。"""
    pool = search_pool if search_pool is not None else get_default_web_search_pool()
    service = search_service if search_service is not None else get_default_web_search_service()

    async def execute_search_web(
        query: Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=128),
            Field(description=SEARCH_QUERY_DESCRIPTION),
        ],
    ) -> ToolOutcome[SearchWebData | WebToolError]:
        try:
            args = SearchWebArguments(query=query)
        except ValidationError:
            return ToolOutcome(
                status="failed",
                data=WebToolError(
                    error_code="invalid_arguments",
                    message="搜索关键词不能为空或超过 128 个字符，请调整后重试。",
                ),
                is_error=True,
            )

        records: list[dict[str, Any]] = []
        pool.audit.append(records)
        try:
            result = await service.search(args.query, audit=records)
            records.append(
                {
                    "stage": "search_outcome",
                    "status": result.status,
                    "error_code": result.error_code,
                    "hint": result.hint,
                    "count": len(result.entries),
                }
            )
            if result.status == "error":
                return ToolOutcome(
                    status="failed",
                    data=WebToolError(
                        error_code="search_failed",
                        message="本次搜索未取得可用结果，请稍后重试或调整搜索需求。",
                    ),
                    is_error=True,
                )
            result_id, count = pool.put(
                args.query,
                result.entries,
                status=result.status,
                hint=result.hint,
            )
        except Exception as error:
            logger.warning("网页搜索失败：error_type=%s", type(error).__name__)
            return ToolOutcome(
                status="failed",
                data=WebToolError(
                    error_code="search_failed",
                    message="本次搜索未取得可用结果，请稍后重试或调整搜索需求。",
                ),
                is_error=True,
            )

        if count == 0 or not result_id:
            return ToolOutcome(
                status="empty",
                data=SearchWebData(
                    count=0,
                    result_id=None,
                    message="未找到符合条件的结果，请调整搜索需求。",
                ),
                is_error=False,
            )
        return ToolOutcome(
            status="succeeded",
            data=SearchWebData(count=count, result_id=result_id, message=None),
            is_error=False,
        )

    async def execute_view_web_search_results(
        result_id: Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1),
            Field(description=RESULT_ID_DESCRIPTION),
        ],
        page: Annotated[StrictInt | None, Field(description=SEARCH_PAGE_DESCRIPTION)] = None,
    ) -> ToolOutcome[ViewWebSearchResultsData | WebToolError]:
        try:
            args = ViewWebSearchResultsArguments(result_id=result_id, page=page)
        except ValidationError:
            return ToolOutcome(
                status="failed",
                data=WebToolError(
                    error_code="invalid_arguments",
                    message="结果集标识或页码参数不合法，请检查后重试。",
                ),
                is_error=True,
            )

        execution = await pool.view(args.result_id, page=args.page, defer_commit=True)
        if execution.is_error or execution.reference is None:
            return ToolOutcome(
                status="failed",
                data=execution.error
                or WebToolError(
                    error_code="result_expired",
                    message="搜索结果已释放或不存在，请重新搜索。",
                ),
                is_error=True,
            )
        try:
            content = await pool.resolve_page(execution.reference)
        except SearchResultExpiredError as exc:
            return ToolOutcome(
                status="failed",
                data=WebToolError(
                    error_code="result_expired",
                    message=str(exc),
                ),
                is_error=True,
            )
        except ValueError:
            return ToolOutcome(
                status="failed",
                data=WebToolError(
                    error_code="result_expired",
                    message="搜索结果已释放或不存在，请重新搜索。",
                ),
                is_error=True,
            )
        if not execution.commit():
            return ToolOutcome(
                status="failed",
                data=WebToolError(
                    error_code="result_expired",
                    message="搜索结果已释放或不存在，请重新搜索。",
                ),
                is_error=True,
            )
        assert execution.result_id is not None
        assert execution.page is not None
        assert execution.total_pages is not None
        assert execution.count is not None
        return ToolOutcome(
            status="succeeded",
            data=ViewWebSearchResultsData(
                result_id=execution.result_id,
                page=execution.page,
                total_pages=execution.total_pages,
                count=execution.count,
                content=content,
            ),
            is_error=False,
        )

    register_rendered_tool(
        server,
        name="search_web",
        title="网页搜索",
        description=SEARCH_WEB_TOOL_DESCRIPTION,
        progress=ToolProgress(type="online-search", message="正在搜索网页"),
        executor=execute_search_web,
        renderer=render_search_feedback,
        annotations=ToolAnnotations(
            title="网页搜索",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )

    register_rendered_tool(
        server,
        name="view_web_search_results",
        title="查看网页搜索结果",
        description=VIEW_WEB_SEARCH_RESULTS_TOOL_DESCRIPTION,
        progress=ToolProgress(type="thinking", message="正在查看搜索结果"),
        executor=execute_view_web_search_results,
        renderer=render_search_view_feedback,
        annotations=ToolAnnotations(
            title="查看网页搜索结果",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=False,
        ),
    )

    return pool
