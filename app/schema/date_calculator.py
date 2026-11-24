"""日期计算工具的输入与输出数据契约及严格时间解析。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from textwrap import dedent

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

# 未指定时区时统一按东八区北京时间处理，避免运行宿主系统时区差异导致偏移。
BEIJING_TIME = timezone(timedelta(hours=8))

DATE_CALCULATOR_TOOL_DESCRIPTION = dedent(
    """
    当你需要计算精确的日期值时，使用这个工具。例如，将“昨天”“三个月后”换算为具体日期，或计算已知日期前后的一段时间。工具会正确处理月末、闰年和跨年，避免手动推算错误。

    提供有依据的开始时间，以及需要增减的年、月、日、时、分、秒；负数表示向前计算，省略的增减量按零处理。目标月份没有对应日期时取月末，未指定时区时采用北京时间。

    本工具只进行日历运算，不计算工作日或节假日，也不判断业务期限的起止规则。
    """
).strip()

DATE_CALCULATE_FIELD_DESCRIPTIONS: dict[str, str] = {
    "start_time": "计算基准，须取自当前任务时间、用户明确输入或已知事实，不得猜测。格式为YYYY-MM-DD或YYYY-MM-DDTHH:MM:SS，可附小数秒及Z或±HH:MM时区。仅日期按00:00:00处理，未指定时区按北京时间UTC+08:00；必须是有效日期。",
    "years": "增加的年数，负数为减少，省略或null为0；与月份偏移合并计算后再处理月末。",
    "months": "增加的月数，负数为减少，可跨年，省略或null为0；目标月没有原日期时取该月最后一天。",
    "days": "年月调整完成后增加的自然日数，负数为减少，省略或null为0；不是工作日。",
    "hours": "年月调整后增加的小时数，负数为减少，省略或null为0；自动跨日。",
    "minutes": "年月调整后增加的分钟数，负数为减少，省略或null为0；自动进退位。",
    "seconds": "年月调整后增加的秒数，负数为减少，省略或null为0；自动进退位。",
}

_START_TIME_PATTERN = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?)?"
)
_TZ_OFFSET_PATTERN = re.compile(r"([+-])(\d{2}):(\d{2})$")


def parse_start_time(value: str) -> datetime:
    """严格解析开始时间，仅接受 YYYY-MM-DD 或带时分秒的 ISO 日期时间字符串。"""
    # 限制为可读日历日期，不接受 ISO 周日期、时间戳或平台相关宽松解析。
    if not _START_TIME_PATTERN.fullmatch(value):
        raise ValueError("开始时间须为YYYY-MM-DD或ISO日期时间（包含时分秒）")
    offset = _TZ_OFFSET_PATTERN.search(value)
    if offset and (int(offset[2]) > 23 or int(offset[3]) > 59):
        raise ValueError("时区偏移无效")
    # fromisoformat 会校验真实日历日期，例如 2 月 31 日必须拒绝，不能偷偷修正输入。
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=BEIJING_TIME)


class DateCalculateArguments(BaseModel):
    """当你需要计算精确的日期值时，使用这个工具。例如，将“昨天”“三个月后”换算为具体日期，或计算已知日期前后的一段时间。工具会正确处理月末、闰年和跨年，避免手动推算错误。

    提供有依据的开始时间，以及需要增减的年、月、日、时、分、秒；负数表示向前计算，省略的增减量按零处理。目标月份没有对应日期时取月末，未指定时区时采用北京时间。

    本工具只进行日历运算，不计算工作日或节假日，也不判断业务期限的起止规则。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    start_time: str = Field(
        description=DATE_CALCULATE_FIELD_DESCRIPTIONS["start_time"],
    )
    years: StrictInt | None = Field(
        default=None,
        description=DATE_CALCULATE_FIELD_DESCRIPTIONS["years"],
    )
    months: StrictInt | None = Field(
        default=None,
        description=DATE_CALCULATE_FIELD_DESCRIPTIONS["months"],
    )
    days: StrictInt | None = Field(
        default=None,
        description=DATE_CALCULATE_FIELD_DESCRIPTIONS["days"],
    )
    hours: StrictInt | None = Field(
        default=None,
        description=DATE_CALCULATE_FIELD_DESCRIPTIONS["hours"],
    )
    minutes: StrictInt | None = Field(
        default=None,
        description=DATE_CALCULATE_FIELD_DESCRIPTIONS["minutes"],
    )
    seconds: StrictInt | None = Field(
        default=None,
        description=DATE_CALCULATE_FIELD_DESCRIPTIONS["seconds"],
    )

    @field_validator("start_time")
    @classmethod
    def valid_start(cls, value: str) -> str:
        parse_start_time(value)
        return value


class DateCalculateResult(BaseModel):
    """日期计算成功后的结构化输出契约。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    start_time: str = Field(
        description="规范化后的开始时间 ISO-8601 字符串，含显式时区偏移。",
    )
    result_time: str = Field(
        description="日历运算完成后的结果时间 ISO-8601 字符串，保留输入或默认时区偏移。",
    )
    weekday: str = Field(
        description="结果日期对应的中文星期名称，取值范围为星期一至星期日。",
    )
    month_end_clamped: bool = Field(
        description="年月调整阶段是否发生月末日期截断（例如 1 月 31 日加 1 个月截断至 2 月末）。",
    )


class DateCalculateError(BaseModel):
    """日期计算失败或参数语义校验失败时的结构化错误契约。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    error: str = Field(
        description="面向调用方的简明失败摘要，说明本次未生成计算结果。",
    )
    reason: str = Field(
        description="脱敏后的具体失败原因说明。",
    )
    required_action: str = Field(
        description="调用方或模型可直接执行的下一步参数修正动作。",
    )
