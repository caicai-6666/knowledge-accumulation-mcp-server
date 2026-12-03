"""知识沉淀MCP Server 应用入口（FastAPI + 官方 MCP SDK Streamable HTTP）。"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI
from mcp.server.transport_security import TransportSecuritySettings

from app.config.middleware import MiddlewareSettings, load_middleware_settings
from app.config.server import ServerSettings, load_server_settings
from app.router.health import router as health_router
from app.service.middleware_session import MiddlewareSessionService
from app.tool.registry import create_mcp_server, get_registered_resources


def create_app(
    settings: ServerSettings | None = None,
    *,
    now_provider: Callable[[timezone], datetime] | None = None,
    middleware_settings: MiddlewareSettings | None = None,
) -> FastAPI:
    """创建 FastAPI 应用并挂载知识沉淀MCP Server 的 Streamable HTTP 端点。"""
    resolved_settings = settings if settings is not None else load_server_settings()
    resolved_middleware_settings = (
        middleware_settings if middleware_settings is not None else load_middleware_settings()
    )
    mcp_server = create_mcp_server(
        name=resolved_settings.app_name,
        now_provider=now_provider,
    )
    tool_resources = get_registered_resources(mcp_server)
    middleware_session = MiddlewareSessionService(resolved_middleware_settings)
    transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=list(resolved_settings.mcp_allowed_hosts),
        allowed_origins=list(resolved_settings.mcp_allowed_origins),
    )
    # 将 streamable_http_path 设为完整挂载路径并挂在根路径下，避免 FastAPI mount 子路径触发 307 尾斜杠重定向
    mcp_asgi_app = mcp_server.streamable_http_app(
        streamable_http_path=resolved_settings.full_mcp_path,
        stateless_http=resolved_settings.mcp_stateless_http,
        json_response=True,
        max_request_body_size=resolved_settings.mcp_max_request_body_bytes,
        transport_security=transport_security,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        # 官方 MCP SDK 要求在宿主 ASGI lifespan 中托管 session_manager，确保请求任务组正确启停
        await middleware_session.start()
        active_error: BaseException | None = None
        try:
            async with mcp_server.session_manager.run():
                yield
        except BaseException as exc:
            active_error = exc
            raise
        finally:
            close_errors: list[Exception] = []
            if tool_resources is not None:
                try:
                    await tool_resources.aclose()
                except Exception as exc:
                    close_errors.append(exc)
            try:
                await middleware_session.close()
            except Exception as exc:
                close_errors.append(exc)
            if close_errors and active_error is None:
                raise close_errors[0]

    application = FastAPI(
        title="知识沉淀MCP Server",
        description="跨项目通用 MCP 工具服务（混合模式：通用工具集中封装，业务专用工具由各应用自治）。",
        lifespan=lifespan,
    )
    application.state.server_settings = resolved_settings
    application.state.mcp_server = mcp_server
    application.state.tool_resources = tool_resources
    application.state.middleware_session_service = middleware_session

    application.include_router(health_router, prefix=resolved_settings.app_path_prefix)
    application.mount("/", mcp_asgi_app)
    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn

    runtime_settings = load_server_settings()
    uvicorn.run(
        "app.main:app",
        host=runtime_settings.app_host,
        port=runtime_settings.app_port,
        reload=False,
    )
