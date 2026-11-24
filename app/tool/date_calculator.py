"""精确日历计算通用 MCP 工具与独立渲染钩子。"""

from __future__ import annotations

from textwrap import dedent
from typing import Annotated, get_type_hints

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field, StrictInt, StrictStr, ValidationError

from app.schema.date_calculator import (
    DATE_CALCULATE_FIELD_DESCRIPTIONS,
    DATE_CALCULATOR_TOOL_DESCRIPTION,
    DateCalculateArguments,
    DateCalculateError,
    DateCalculateResult,
)
from app.service.date_calculator_service import run_date_calculation
from app.tool.base import ToolOutcome, ToolProgress, register_rendered_tool


def _build_start_time_validation_error(exc: ValidationError) -> DateCalculateError:
    """将 start_time 校验异常脱敏为就近中文纠错提示，不回显原始输入或 Pydantic 内部链接。"""
    messages = " ".join(str(err.get("msg", "")) for err in exc.errors(include_url=False, include_input=False))
    if "时区偏移无效" in messages:
        reason = "start_time 时区偏移无效，小时须在 00 至 23 之间、分钟须在 00 至 59 之间。"
    elif "开始时间须为YYYY-MM-DD或ISO日期时间" in messages:
        reason = "start_time 格式不正确，须为 YYYY-MM-DD 或 YYYY-MM-DDTHH:MM:SS（可附小数秒及 Z 或 ±HH:MM 时区）。"
    else:
        reason = "start_time 不是有效的公历日期或时间（如月份天数越界、公元 0 年或时分秒超出合法范围）。"
    return DateCalculateError(
        error="开始时间格式或日历日期无效，未进行计算。",
        reason=reason,
        required_action=(
            "请核对并修正 start_time（须为有效公历日期，格式为 YYYY-MM-DD 或 YYYY-MM-DDTHH:MM:SS，"
            "可附 1–6 位小数秒及 Z 或 ±HH:MM 时区），再调用 calculate_date。"
        ),
    )


def render_date_calculation_feedback(
    outcome: ToolOutcome[DateCalculateResult | DateCalculateError],
) -> str:
    """独立只读渲染钩子：将日期计算结构化结果渲染为面向模型的可读业务正文。"""
    # 只排版本次运算事实；错误原因与修正动作由结构化结果中的失败分支提供。
    data = outcome.data
    if outcome.status == "succeeded":
        if isinstance(data, dict):
            start_time = data["start_time"]
            result_time = data["result_time"]
            weekday = data["weekday"]
            month_end_clamped = data["month_end_clamped"]
        else:
            start_time = data.start_time
            result_time = data.result_time
            weekday = data.weekday
            month_end_clamped = data.month_end_clamped
        adjustment = "已调整为目标月份最后一天" if month_end_clamped else "未发生"
        return dedent(
            f"""
            ### 日期计算

            状态：计算成功
            开始时间：{start_time}
            计算结果：{result_time}
            结果星期：{weekday}
            年月阶段月末调整：{adjustment}
            """
        ).strip()

    if outcome.status == "failed":
        if isinstance(data, dict):
            reason = data["reason"]
            required_action = data["required_action"]
        else:
            reason = data.reason
            required_action = data.required_action
        return dedent(
            f"""
            ### 日期计算

            状态：计算失败
            原因：{reason}
            下一步：{required_action}
            """
        ).strip()

    raise ValueError(f"不支持的日期计算执行状态：{outcome.status!r}")


def wrap_date_calculation_outcome(
    result: DateCalculateResult | DateCalculateError,
) -> ToolOutcome[DateCalculateResult | DateCalculateError]:
    """将服务层返回的日期计算结果或错误契约封装为工具层 ToolOutcome。"""
    if isinstance(result, DateCalculateError):
        return ToolOutcome(status="failed", is_error=True, data=result)
    return ToolOutcome(status="succeeded", data=result)


def register_date_calculator_tool(server: MCPServer) -> None:
    """向指定 MCPServer 注册 calculate_date 通用工具。"""

    async def execute_date_calculation(
        start_time: Annotated[StrictStr, Field(description=DATE_CALCULATE_FIELD_DESCRIPTIONS["start_time"])],
        years: Annotated[StrictInt | None, Field(description=DATE_CALCULATE_FIELD_DESCRIPTIONS["years"])] = None,
        months: Annotated[StrictInt | None, Field(description=DATE_CALCULATE_FIELD_DESCRIPTIONS["months"])] = None,
        days: Annotated[StrictInt | None, Field(description=DATE_CALCULATE_FIELD_DESCRIPTIONS["days"])] = None,
        hours: Annotated[StrictInt | None, Field(description=DATE_CALCULATE_FIELD_DESCRIPTIONS["hours"])] = None,
        minutes: Annotated[StrictInt | None, Field(description=DATE_CALCULATE_FIELD_DESCRIPTIONS["minutes"])] = None,
        seconds: Annotated[StrictInt | None, Field(description=DATE_CALCULATE_FIELD_DESCRIPTIONS["seconds"])] = None,
    ) -> ToolOutcome[DateCalculateResult | DateCalculateError]:
        # 在调用服务层前完成严格领域契约校验，使非法 start_time 也返回脱敏中文纠错而非暴露原始校验异常。
        try:
            arguments = DateCalculateArguments(
                start_time=start_time,
                years=years,
                months=months,
                days=days,
                hours=hours,
                minutes=minutes,
                seconds=seconds,
            )
        except ValidationError as exc:
            return ToolOutcome(
                status="failed",
                is_error=True,
                data=_build_start_time_validation_error(exc),
            )
        return wrap_date_calculation_outcome(run_date_calculation(arguments))

    # 因启用 from __future__ import annotations，app/tool/base.py 调用 inspect.signature(executor) 时
    # 不会自动求值字符串注解；提前解析为真实类型对象，确保 StrictInt/StrictStr 正常被 MCP SDK 构建。
    execute_date_calculation.__annotations__ = get_type_hints(execute_date_calculation, include_extras=True)

    register_rendered_tool(
        server,
        name="calculate_date",
        title="日期计算",
        description=DATE_CALCULATOR_TOOL_DESCRIPTION,
        progress=ToolProgress(type="thinking", message="正在思考"),
        executor=execute_date_calculation,
        renderer=render_date_calculation_feedback,
        annotations=ToolAnnotations(
            title="日期计算",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
