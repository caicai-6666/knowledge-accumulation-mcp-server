"""服务健康检查与基础状态路由（非 MCP 协议运维接口）。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.tool.registry import list_registered_tool_names

router = APIRouter(tags=["health"])


@router.get("/health", summary="服务健康检查")
async def health_check(request: Request) -> dict[str, object]:
    """返回服务存活状态、MCP 挂载路径与已注册通用工具清单（脱敏，不含敏感配置）。"""
    mcp_server = request.app.state.mcp_server
    settings = request.app.state.server_settings
    tool_names = list_registered_tool_names(mcp_server)
    return {
        "status": "ok",
        "service": settings.app_name,
        "mcp_endpoint": settings.full_mcp_path,
        "tool_count": len(tool_names),
        "tools": tool_names,
    }
