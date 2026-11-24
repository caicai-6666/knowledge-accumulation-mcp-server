"""时间查询相关的结构化数据契约。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class CurrentTimeResult(BaseModel):
    """当前时间查询的结构化返回结果（供程序侧消费，与模型可读正文分离）。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    current_time: str = Field(
        description="执行时刻的 ISO-8601 北京时间字符串，精确到毫秒并携带 +08:00 时区偏移。",
    )
    timezone: str = Field(
        description="返回时间对应的固定时区标识，统一为 UTC+08:00。",
    )
    weekday: str = Field(
        description="返回日期对应的中文星期名称，取值范围为星期一至星期日。",
    )
