"""当前时间查询通用 MCP 工具与独立渲染钩子。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from textwrap import dedent

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from app.schema.time import CurrentTimeResult
from app.service.time_service import get_current_time
from app.tool.base import ToolOutcome, ToolProgress, register_rendered_tool

CURRENT_TIME_TOOL_DESCRIPTION = dedent(
    """
    当你需要确认此刻的日期或时间时，使用这个工具。例如回答“现在几点”，或长任务执行中需要核对最新时间。

    无需参数，以空对象调用。返回调用执行时的北京时间（UTC+08:00）、明确时区及星期；时间包含日期、时分秒和毫秒。

    每次调用重新读取时钟，旧回执只代表当时的时间。结果依赖服务端系统时钟，不证明业务事件发生时间，也不替换历史任务的时间基准。
    """
).strip()


def render_current_time_feedback(outcome: ToolOutcome[CurrentTimeResult]) -> str:
    """独立只读渲染钩子：将已确认的结构化时间结果渲染为面向模型的可读业务正文。

    严格只消费执行结果，不在渲染阶段重新取时、不输出 JSON 外壳或工程追踪信息。
    """
    result = outcome.data
    return dedent(
        f"""
        ### 当前时间

        状态：查询成功
        当前时间：{result.current_time}
        时区：北京时间（{result.timezone}）
        星期：{result.weekday}
        """
    ).strip()


def register_current_time_tool(
    server: MCPServer,
    *,
    now_provider: Callable[[timezone], datetime] | None = None,
) -> None:
    """向指定 MCPServer 注册 get_current_time 通用工具。"""

    async def execute_current_time() -> ToolOutcome[CurrentTimeResult]:
        # 单一时钟读取点：仅由纯服务层读取时钟并封装为结构化结果
        result = get_current_time(now_provider=now_provider)
        return ToolOutcome(status="succeeded", data=result)

    register_rendered_tool(
        server,
        name="get_current_time",
        title="获取当前时间",
        description=CURRENT_TIME_TOOL_DESCRIPTION,
        progress=ToolProgress(type="thinking", message="正在获取当前时间"),
        executor=execute_current_time,
        renderer=render_current_time_feedback,
        annotations=ToolAnnotations(
            title="获取当前时间",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=False,
        ),
    )
