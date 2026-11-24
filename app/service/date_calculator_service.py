"""无状态精确日历运算服务：年月按目标月末截断，随后叠加日时分秒。"""

from __future__ import annotations

import calendar
from datetime import timedelta

from app.schema.date_calculator import (
    BEIJING_TIME,
    DateCalculateArguments,
    DateCalculateError,
    DateCalculateResult,
    parse_start_time,
)

__all__ = [
    "BEIJING_TIME",
    "WEEKDAYS",
    "DateCalculateArguments",
    "DateCalculateError",
    "DateCalculateResult",
    "calculate_date",
    "parse_start_time",
    "run_date_calculation",
]

WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")


def calculate_date(arguments: DateCalculateArguments) -> DateCalculateResult:
    """执行精确日历加减运算，先合并年月偏移并做月末截断，再叠加日时分秒。"""
    start = parse_start_time(arguments.start_time)
    # 先合并年和月偏移后再做边界校验与月末截断，避免分步加年加月产生中间态失真（如 2024-02-29 +1年 -12月）。
    month_index = (start.year - 1) * 12 + start.month - 1 + (arguments.years or 0) * 12 + (arguments.months or 0)
    if not 0 <= month_index < 9999 * 12:
        raise ValueError("年月运算结果超出支持范围（公元1至9999年）")
    year, month = month_index // 12 + 1, month_index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    adjusted = start.replace(year=year, month=month, day=day)
    result = adjusted + timedelta(
        days=arguments.days or 0,
        hours=arguments.hours or 0,
        minutes=arguments.minutes or 0,
        seconds=arguments.seconds or 0,
    )
    return DateCalculateResult(
        start_time=start.isoformat(),
        result_time=result.isoformat(),
        weekday=WEEKDAYS[result.weekday()],
        month_end_clamped=day != start.day,
    )


def run_date_calculation(
    arguments: DateCalculateArguments,
) -> DateCalculateResult | DateCalculateError:
    """执行日期计算并将范围溢出受控映射为可纠错的 DateCalculateError。"""
    try:
        return calculate_date(arguments)
    except (ValueError, OverflowError):
        return DateCalculateError(
            error="日期运算超出支持范围（公元1至9999年），请缩小增减量；未生成结果。",
            # 运算也可能在构造 timedelta 时溢出，不能断言已得到一个越界日期。
            reason="日期或增减量超出运算支持范围，本次未生成结果。",
            required_action=(
                "请核对 start_time 并缩小 years、months、days、hours、minutes、seconds 中的增减量，"
                "确保年月调整及最终日期均在公元 1 至 9999 年内，再调用 calculate_date。"
            ),
        )
