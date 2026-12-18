"""钉钉企业内部应用连接配置；配置加载允许凭据留空，构造客户端时再显式校验。"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values
from pydantic import ConfigDict, Field, SecretStr, ValidationError, field_validator

from app.config.dingtalk_proxy import DingTalkProxySettings
from app.config.server import PROJECT_ROOT


class DingTalkSettings(DingTalkProxySettings):
    """钉钉应用凭据、超时与固定出口代理配置。"""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    corp_id: str = Field(default="", max_length=128)
    app_key: SecretStr = Field(default_factory=lambda: SecretStr(""), exclude=True, repr=False)
    app_secret: SecretStr = Field(default_factory=lambda: SecretStr(""), exclude=True, repr=False)
    agent_id: int | None = Field(default=None, gt=0)
    timeout_seconds: float = Field(default=10, gt=0, allow_inf_nan=False)

    @field_validator("agent_id", mode="before")
    @classmethod
    def validate_agent_id(cls, value: object) -> int | None:
        """校验可选数字 AgentID（空串视为未配置，拒绝布尔值、空白、负号与非数字）。"""
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            raise ValueError("DINGTALK_AGENT_ID 必须为正整数")
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.isdecimal():
            return int(value)
        raise ValueError("DINGTALK_AGENT_ID 必须为正整数")

    @property
    def configured(self) -> bool:
        """三项企业应用凭据均非空且不含空白字符时返回 True。"""
        values = (
            self.corp_id,
            self.app_key.get_secret_value(),
            self.app_secret.get_secret_value(),
        )
        return all(
            bool(value) and value == value.strip() and not any(ch.isspace() for ch in value)
            for value in values
        )

    def require_credentials(self) -> None:
        """在创建钉钉请求客户端前强制校验三项凭据。"""
        if not self.configured:
            raise ValueError(
                "启用钉钉请求必须配置非空且无空白的 DINGTALK_CORP_ID、DINGTALK_APP_KEY 和 DINGTALK_APP_SECRET"
            )

    def require_work_notification_credentials(self) -> int:
        """发送工作通知前校验基础凭据及正整数 DINGTALK_AGENT_ID。"""
        self.require_credentials()
        if self.agent_id is None or self.agent_id <= 0:
            raise ValueError("发送钉钉工作通知必须配置正整数 DINGTALK_AGENT_ID")
        return self.agent_id


def load_dingtalk_settings(env_file: Path | None = None) -> DingTalkSettings:
    """读取钉钉基础配置，环境变量优先于项目根目录 `.env`。"""
    values = {
        **dotenv_values(env_file if env_file is not None else PROJECT_ROOT / ".env", interpolate=False),
        **os.environ,
    }
    try:
        return DingTalkSettings(
            dingtalk_proxy_url=values.get("DINGTALK_PROXY_URL") or "",
            corp_id=values.get("DINGTALK_CORP_ID") or "",
            app_key=values.get("DINGTALK_APP_KEY") or "",
            app_secret=values.get("DINGTALK_APP_SECRET") or "",
            agent_id=values.get("DINGTALK_AGENT_ID", ""),
            timeout_seconds=values.get("DINGTALK_TIMEOUT_SECONDS", "10"),
        )
    except (ValidationError, ValueError, TypeError):
        # 配置异常不携带 Pydantic 原始输入，避免应用密钥或代理凭据进入日志。
        raise ValueError("钉钉基础配置不合法，请检查应用凭据、超时和代理地址") from None


def load_optional_dingtalk_settings(env_file: Path | None = None) -> DingTalkSettings | None:
    """三项凭据全空时返回 None；仅配置部分凭据时报错，完整配置时返回校验后的配置对象。"""
    settings = load_dingtalk_settings(env_file=env_file)
    if not any(
        (
            settings.corp_id,
            settings.app_key.get_secret_value(),
            settings.app_secret.get_secret_value(),
        )
    ):
        return None
    settings.require_credentials()
    return settings
