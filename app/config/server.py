"""服务端运行配置解析与启动校验。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# 项目根目录与默认本地配置加载（不覆盖外部已注入的环境变量）
PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)

_VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
DEFAULT_MCP_MAX_REQUEST_BODY_BYTES = 64 * 1024 * 1024
DEFAULT_MCP_ALLOWED_HOSTS: tuple[str, ...] = (
    "127.0.0.1:*",
    "localhost:*",
    "[::1]:*",
    "host.docker.internal:*",
)
DEFAULT_MCP_ALLOWED_ORIGINS: tuple[str, ...] = (
    "http://127.0.0.1:*",
    "http://localhost:*",
    "http://[::1]:*",
    "http://host.docker.internal:*",
)


def _parse_csv_allowlist(
    raw: str | None,
    *,
    default: tuple[str, ...],
    field_name: str,
) -> tuple[str, ...]:
    if raw is None or not raw.strip():
        return default
    seen: list[str] = []
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        if item == "*" or any(ch.isspace() for ch in item):
            raise ValueError(f"{field_name} 包含非法白名单条目：{item!r}")
        if item not in seen:
            seen.append(item)
    if not seen:
        raise ValueError(f"{field_name} 不能为空")
    return tuple(seen)


def _parse_bool(raw: str | None, *, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"布尔配置值非法：{raw!r}")


def _normalize_prefix(raw: str | None, *, allow_empty: bool) -> str:
    value = (raw or "").strip()
    if not value:
        if allow_empty:
            return ""
        raise ValueError("路径前缀不能为空")
    if not value.startswith("/"):
        raise ValueError(f"路径前缀必须以 '/' 开头：{value!r}")
    return value.rstrip("/") or ("/" if not allow_empty else "")


@dataclass(frozen=True)
class ServerSettings:
    """知识沉淀MCP Server 运行时基础配置。"""

    app_name: str
    app_env: str
    app_host: str
    app_port: int
    app_path_prefix: str
    mcp_mount_path: str
    mcp_stateless_http: bool
    log_level: str
    mcp_max_request_body_bytes: int = DEFAULT_MCP_MAX_REQUEST_BODY_BYTES
    mcp_allowed_hosts: tuple[str, ...] = DEFAULT_MCP_ALLOWED_HOSTS
    mcp_allowed_origins: tuple[str, ...] = DEFAULT_MCP_ALLOWED_ORIGINS

    def __post_init__(self) -> None:
        if type(self.mcp_max_request_body_bytes) is not int or self.mcp_max_request_body_bytes <= 0:
            raise ValueError(
                f"mcp_max_request_body_bytes 必须为正整数：{self.mcp_max_request_body_bytes!r}"
            )
        if not self.mcp_allowed_hosts:
            raise ValueError("mcp_allowed_hosts 不能为空")
        for host_item in self.mcp_allowed_hosts:
            if not host_item or host_item == "*" or any(ch.isspace() for ch in host_item):
                raise ValueError(f"mcp_allowed_hosts 包含非法条目：{host_item!r}")
        for origin_item in self.mcp_allowed_origins:
            if not origin_item or origin_item == "*" or any(ch.isspace() for ch in origin_item):
                raise ValueError(f"mcp_allowed_origins 包含非法条目：{origin_item!r}")

    @property
    def full_mcp_path(self) -> str:
        """组合外部网关前缀与 MCP 挂载路径后的完整访问路径。"""
        if self.mcp_mount_path == "/":
            return self.app_path_prefix or "/"
        return f"{self.app_path_prefix}{self.mcp_mount_path}"


def load_server_settings() -> ServerSettings:
    """从环境变量加载并校验服务端运行配置。"""
    app_name = os.environ.get("APP_NAME", "knowledge-accumulation-mcp-server").strip()
    if not app_name:
        raise ValueError("APP_NAME 不能为空")

    app_env = os.environ.get("APP_ENV", "development").strip() or "development"
    app_host = os.environ.get("APP_HOST", "0.0.0.0").strip() or "0.0.0.0"

    raw_port = os.environ.get("APP_PORT", "22100").strip()
    try:
        app_port = int(raw_port)
    except ValueError as exc:
        raise ValueError(f"APP_PORT 必须为整数：{raw_port!r}") from exc
    if not (1 <= app_port <= 65535):
        raise ValueError(f"APP_PORT 必须在 1..65535 范围内：{app_port}")

    app_path_prefix = _normalize_prefix(os.environ.get("APP_PATH_PREFIX", ""), allow_empty=True)
    mcp_mount_path = _normalize_prefix(os.environ.get("MCP_MOUNT_PATH", "/mcp"), allow_empty=False)
    mcp_stateless_http = _parse_bool(os.environ.get("MCP_STATELESS_HTTP"), default=True)

    log_level = os.environ.get("LOG_LEVEL", "INFO").strip().upper()
    if log_level not in _VALID_LOG_LEVELS:
        raise ValueError(f"LOG_LEVEL 不受支持：{log_level!r}")

    raw_max_body = os.environ.get(
        "MCP_MAX_REQUEST_BODY_BYTES",
        str(DEFAULT_MCP_MAX_REQUEST_BODY_BYTES),
    ).strip()
    try:
        mcp_max_request_body_bytes = int(raw_max_body)
    except ValueError as exc:
        raise ValueError(f"MCP_MAX_REQUEST_BODY_BYTES 必须为整数：{raw_max_body!r}") from exc
    if mcp_max_request_body_bytes <= 0:
        raise ValueError(
            f"MCP_MAX_REQUEST_BODY_BYTES 必须为正整数：{mcp_max_request_body_bytes}"
        )

    mcp_allowed_hosts = _parse_csv_allowlist(
        os.environ.get("MCP_ALLOWED_HOSTS"),
        default=DEFAULT_MCP_ALLOWED_HOSTS,
        field_name="MCP_ALLOWED_HOSTS",
    )
    mcp_allowed_origins = _parse_csv_allowlist(
        os.environ.get("MCP_ALLOWED_ORIGINS"),
        default=DEFAULT_MCP_ALLOWED_ORIGINS,
        field_name="MCP_ALLOWED_ORIGINS",
    )

    return ServerSettings(
        app_name=app_name,
        app_env=app_env,
        app_host=app_host,
        app_port=app_port,
        app_path_prefix=app_path_prefix,
        mcp_mount_path=mcp_mount_path,
        mcp_stateless_http=mcp_stateless_http,
        log_level=log_level,
        mcp_max_request_body_bytes=mcp_max_request_body_bytes,
        mcp_allowed_hosts=mcp_allowed_hosts,
        mcp_allowed_origins=mcp_allowed_origins,
    )
