"""文档转换程序定位配置。"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values

from app.config.server import PROJECT_ROOT


def load_office_converter_executable(env_file: Path | None = None) -> str | None:
    """读取 LibreOffice 可执行文件配置（进程环境变量优先于 .env）。"""
    values = {
        **dotenv_values(env_file if env_file is not None else PROJECT_ROOT / ".env", interpolate=False),
        **os.environ,
    }
    return (
        values.get("OFFICE_CONVERTER_EXECUTABLE")
        or values.get("WORD_CONVERTER_EXECUTABLE")
        or ""
    ).strip() or None
