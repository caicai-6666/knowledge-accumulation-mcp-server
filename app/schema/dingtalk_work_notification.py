"""钉钉工作通知通用工具的结构化入参、输出与错误契约。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _validate_single_line_text(value: object, *, label: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label}必须为字符串")
    stripped = value.strip()
    if (
        not stripped
        or len(stripped) > max_length
        or any(ch in ("\r", "\n", "\t", "\x7f") or ord(ch) < 32 for ch in stripped)
    ):
        raise ValueError(
            f"{label}去除首尾空白后长度必须为 1 到 {max_length} 个单行字符，不得包含换行或控制字符"
        )
    return stripped


class SendDingTalkWorkNotificationArguments(BaseModel):
    """发送钉钉工作通知（Markdown）的严格输入契约。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    user_ids: list[str] = Field(
        min_length=1,
        max_length=100,
        description="接收通知的钉钉企业员工 userid 列表（1 到 100 个非空唯一标识，不含空白或逗号）。",
    )
    app_name: str = Field(
        min_length=1,
        max_length=40,
        description="发起本次通知的业务应用名称（去除首尾空白后 1 到 40 个单行字符，不含换行与控制字符）。",
    )
    title: str = Field(
        min_length=1,
        max_length=64,
        description="会话列表、系统通知栏及卡片顶部展示的单行摘要标题（去除首尾空白后 1 到 64 个单行字符，不含换行与控制字符）。",
    )
    text: str = Field(
        min_length=1,
        max_length=4800,
        description="工作通知卡片的 Markdown 正文内容（去除首尾空白后 1 到 4800 个字符）。",
    )

    @field_validator("user_ids")
    @classmethod
    def validate_user_ids(cls, value: list[str]) -> list[str]:
        deduped: list[str] = []
        seen: set[str] = set()
        for raw_item in value:
            if not isinstance(raw_item, str):
                raise ValueError("接收员工 userid 必须为字符串")
            if (
                not raw_item
                or raw_item != raw_item.strip()
                or len(raw_item) > 128
                or any(ch.isspace() or ch == "," or ord(ch) < 32 for ch in raw_item)
            ):
                raise ValueError("接收员工 userid 须为 1–128 位非空字符，不得包含空白、逗号或控制字符")
            if raw_item not in seen:
                seen.add(raw_item)
                deduped.append(raw_item)
        if not deduped or len(deduped) > 100:
            raise ValueError("接收员工 userid 列表数量必须为 1 到 100 个")
        return deduped

    @field_validator("app_name", mode="before")
    @classmethod
    def validate_app_name(cls, value: object) -> str:
        return _validate_single_line_text(value, label="来源应用名称", max_length=40)

    @field_validator("title", mode="before")
    @classmethod
    def validate_title(cls, value: object) -> str:
        return _validate_single_line_text(value, label="工作通知标题", max_length=64)

    @field_validator("text", mode="before")
    @classmethod
    def validate_text(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("工作通知正文必须为字符串")
        stripped = value.strip()
        if not stripped or len(stripped) > 4800:
            raise ValueError("工作通知 Markdown 正文去除首尾空白后长度必须为 1 到 4800 个字符")
        return stripped


class DingTalkWorkNotificationResult(BaseModel):
    """工作通知提交受理后的结构化执行结果。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["submitted"] = Field(
        default="submitted",
        description="工作通知受理状态；submitted 仅代表钉钉已受理异步任务，不代表用户已收到或已读。",
    )
    task_id: int = Field(
        gt=0,
        strict=True,
        description="钉钉返回的异步工作通知任务 ID，可用于后续排查任务送达结果。",
    )
    recipient_count: int = Field(
        ge=1,
        le=100,
        strict=True,
        description="本次去重后的目标接收员工数量。",
    )
    user_ids: list[str] = Field(
        min_length=1,
        max_length=100,
        description="本次去重后的目标接收员工 userid 列表。",
    )
    app_name: str = Field(
        min_length=1,
        max_length=40,
        description="本次工作通知展示的来源业务应用名称。",
    )
    title: str = Field(
        min_length=1,
        max_length=64,
        description="本次提交的工作通知摘要标题。",
    )


class DingTalkWorkNotificationErrorData(BaseModel):
    """工作通知失败或结果不确定时的结构化错误契约。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    error_code: Literal[
        "invalid_arguments",
        "not_configured",
        "auth_unavailable",
        "upstream_rejected",
        "delivery_uncertain",
        "upstream_unavailable",
    ] = Field(description="稳定的受控错误分类码。")
    message: str = Field(description="面向调用方的脱敏错误说明。")
    required_action: str = Field(description="下一步建议动作（结果不确定时明确禁止盲目重发）。")
    uncertain: bool = Field(
        default=False,
        description="是否处于发送结果不确定状态；为 true 时代表请求可能已被钉钉受理，禁止自动重发。",
    )
    upstream_code: int | None = Field(
        default=None,
        description="钉钉接口返回的可选数值业务错误码（不回显上游原始文本）。",
    )
