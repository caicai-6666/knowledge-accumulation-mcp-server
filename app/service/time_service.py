"""通用时间查询服务（与 MCP 传输协议解耦，支持隔离时钟注入测试）。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from app.schema.time import CurrentTimeResult

# 显式固定东八区，避免容器或宿主机系统时区差异导致不同环境返回不一致的时间基准。
BEIJING_TIME = timezone(timedelta(hours=8))
_WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")


def get_current_time(
    *,
    now_provider: Callable[[timezone], datetime] | None = None,
) -> CurrentTimeResult:
    """读取当前系统时钟并返回统一北京时间的毫秒级结构化结果。"""
    current = now_provider(BEIJING_TIME) if now_provider is not None else datetime.now(BEIJING_TIME)
    if current.tzinfo is None:
        raise ValueError("时钟提供器必须返回带时区信息的 datetime 对象")
    beijing_now = current.astimezone(BEIJING_TIME)
    return CurrentTimeResult(
        current_time=beijing_now.isoformat(timespec="milliseconds"),
        timezone="UTC+08:00",
        weekday=_WEEKDAYS[beijing_now.weekday()],
    )
