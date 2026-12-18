"""知识沉淀MCP Server 工具注册中心与启动期契约装配。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from weakref import WeakKeyDictionary

from mcp.server.mcpserver import MCPServer

from app.config.dingtalk import DingTalkSettings
from app.config.mllm import MLLMSettings
from app.infrastructure.deepseek import DeepSeekClient
from app.infrastructure.dingtalk import DingTalkClient
from app.service.dingtalk_work_notification_service import DingTalkWorkNotificationService
from app.service.external_expert_service import ExternalExpertSessionPool
from app.service.web_page_service import WebPageViewer
from app.service.web_search_service import WebSearchPool, WebSearchService
from app.tool.current_time import register_current_time_tool
from app.tool.date_calculator import register_date_calculator_tool
from app.tool.dingtalk_work_notification import register_dingtalk_work_notification_tool
from app.tool.external_expert import register_external_expert_tools
from app.tool.file_conversion import register_file_conversion_tool
from app.tool.schema_guard import validate_tool_schemas
from app.tool.web_page import register_web_tools


@dataclass(frozen=True)
class RegisteredServerResources:
    """单个 MCPServer 实例持有的进程内有状态工具资源句柄。"""

    search_pool: WebSearchPool
    page_viewer: WebPageViewer
    expert_pool: ExternalExpertSessionPool
    dingtalk_notification_service: DingTalkWorkNotificationService

    async def aclose(self) -> None:
        """依次关闭网页阅读器、搜索结果池、外部专家会话池与钉钉工作通知服务，保证任一异常不阻断其余释放。"""
        try:
            try:
                try:
                    self.page_viewer.close()
                finally:
                    self.search_pool.close()
            finally:
                await self.expert_pool.aclose()
        finally:
            await self.dingtalk_notification_service.aclose()


_SERVER_RESOURCES: WeakKeyDictionary[MCPServer, RegisteredServerResources] = WeakKeyDictionary()


def get_registered_resources(server: MCPServer) -> RegisteredServerResources | None:
    """返回绑定到指定 MCPServer 实例的资源句柄（未找到时返回 None）。"""
    return _SERVER_RESOURCES.get(server)


def create_mcp_server(
    *,
    name: str = "knowledge-accumulation-mcp-server",
    now_provider: Callable[[timezone], datetime] | None = None,
    search_pool: WebSearchPool | None = None,
    search_service: WebSearchService | None = None,
    page_viewer: WebPageViewer | None = None,
    web_page_runner: Any | None = None,
    mllm_settings: MLLMSettings | None = None,
    expert_pool: ExternalExpertSessionPool | None = None,
    deepseek_client: DeepSeekClient | None = None,
    deepseek_client_factory: Callable[[], DeepSeekClient] | None = None,
    on_expert_audit: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
    dingtalk_settings: DingTalkSettings | None = None,
    dingtalk_client: DingTalkClient | None = None,
    dingtalk_notification_service: DingTalkWorkNotificationService | None = None,
) -> MCPServer:
    """创建并装配知识沉淀MCP Server 实例，注册全部通用工具（暂缓 PDF 查看工具）。"""
    if search_pool is not None and page_viewer is not None and page_viewer.sources is not search_pool:
        raise ValueError("显式传入的 page_viewer.sources 必须与 search_pool 为同一实例")
    effective_search_pool = (
        search_pool
        if search_pool is not None
        else (page_viewer.sources if page_viewer is not None else None)
    )

    server = MCPServer(
        name=name,
        title="知识沉淀MCP Server",
        description="面向多业务应用按需复用的跨项目通用 MCP 工具服务。",
        warn_on_duplicate_tools=True,
    )

    # 按梯队顺序统一注册通用工具；不注册任何 PDF 查看工具（pdf_open/pdf_page/view_*_file 等）
    register_current_time_tool(server, now_provider=now_provider)
    register_date_calculator_tool(server)
    resolved_search_pool, resolved_page_viewer = register_web_tools(
        server,
        search_pool=effective_search_pool,
        search_service=search_service,
        page_viewer=page_viewer,
        web_page_runner=web_page_runner,
        mllm_settings=mllm_settings,
    )
    resolved_expert_pool = register_external_expert_tools(
        server,
        session_pool=expert_pool,
        client=deepseek_client,
        client_factory=deepseek_client_factory,
        on_audit=on_expert_audit,
    )
    register_file_conversion_tool(server)
    resolved_dingtalk_notification_service = register_dingtalk_work_notification_tool(
        server,
        settings=dingtalk_settings,
        client=dingtalk_client,
        service=dingtalk_notification_service,
    )

    # 注册期同步校验所有工具的名称唯一性、总描述、ToolProgress 与输入 Schema 描述完整性
    registered_tools = list(server._tool_manager.list_tools())
    validate_tool_schemas(registered_tools)
    _SERVER_RESOURCES[server] = RegisteredServerResources(
        search_pool=resolved_search_pool,
        page_viewer=resolved_page_viewer,
        expert_pool=resolved_expert_pool,
        dingtalk_notification_service=resolved_dingtalk_notification_service,
    )
    return server


def list_registered_tool_names(server: MCPServer) -> list[str]:
    """返回当前 MCPServer 已注册的工具名称列表（用于健康检查与运维观测）。"""
    return sorted(tool.name for tool in server._tool_manager.list_tools())
