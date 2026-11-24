"""Word/Excel/PPT共用LibreOffice进程、临时目录、字体、超时和PDF校验。"""

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile, ZipInfo
import zlib

import pymupdf

from app.config.file_conversion import load_office_converter_executable
from .fonts import FONT_DIRECTORY, normalize_odf_fonts, require_fonts
from .model import ConversionError, ConvertedPDF
from .pdf_compression import compress_pdf_losslessly
from .pdf_lock import serialized_pdf_operation
from .pdf_open import inspect_pdf_openable

_CONVERSIONS = BoundedSemaphore(2)
MAX_ZIP_ENTRIES = 10_000
MAX_UNPACKED_BYTES = 256 * 1024 * 1024
MAX_CONTENT_TYPES_BYTES = 1024 * 1024
_ZIP_STREAM_CHUNK_BYTES = 262_144


def read_bounded_zip_entry(
    archive: ZipFile,
    info: ZipInfo,
    max_bytes: int,
    error_code: str,
    error_message: str,
) -> bytes:
    """流式读取单个 ZIP 条目并强制执行真实解压字节上限，防止伪造 file_size 绕过。"""
    if max(info.file_size, 0) > max_bytes:
        raise ConversionError(error_code, error_message)
    try:
        with archive.open(info) as fp:
            data = fp.read(max_bytes + 1)
    except (BadZipFile, EOFError, zlib.error, RuntimeError):
        raise ConversionError(error_code, error_message) from None
    if len(data) > max_bytes:
        raise ConversionError(error_code, error_message)
    return data


def verify_zip_unpacked_limit(
    archive: ZipFile,
    entries: list[ZipInfo],
    *,
    max_entries: int = MAX_ZIP_ENTRIES,
    max_unpacked_bytes: int = MAX_UNPACKED_BYTES,
    error_message: str = "文档解压后内容过大。",
    corrupt_code: str = "document_too_large",
    corrupt_message: str | None = None,
) -> None:
    """结合头部快检与流式累计解压字节校验，防止 ZIP 炸弹及伪造 file_size 头部。"""
    if len(entries) > max_entries or sum(max(item.file_size, 0) for item in entries) > max_unpacked_bytes:
        raise ConversionError("document_too_large", error_message)
    total = 0
    for item in entries:
        try:
            with archive.open(item) as fp:
                while chunk := fp.read(_ZIP_STREAM_CHUNK_BYTES):
                    total += len(chunk)
                    if total > max_unpacked_bytes:
                        raise ConversionError("document_too_large", error_message)
        except ConversionError:
            raise
        except (BadZipFile, EOFError, zlib.error, RuntimeError):
            raise ConversionError(corrupt_code, corrupt_message or error_message) from None


def _executable(explicit: str | None) -> str:
    explicit = explicit or load_office_converter_executable()
    candidates = (
        [shutil.which(explicit) or explicit]
        if explicit
        else [
            shutil.which("soffice"),
            shutil.which("libreoffice"),
            "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        ]
    )
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise ConversionError("converter_unavailable", "Office转换服务不可用，请安装LibreOffice。")


@serialized_pdf_operation
def _validated_pdf(content: bytes) -> tuple[bytes, int]:
    pages = inspect_pdf_openable(content)
    with pymupdf.open(stream=content, filetype="pdf") as pdf:
        for page in pdf:
            if page.rect.is_empty or page.rect.is_infinite:
                raise ConversionError("invalid_output", "转换后的PDF包含无效页面。")
        # 清除生成时刻及文档标识；字体子集等仍可能不同，重试靠持久摘要复用。
        pdf.set_metadata({})
        pdf.del_xml_metadata()
        pdf.xref_set_key(-1, "ID", "null")
        result = pdf.tobytes(garbage=4, deflate=True, no_new_id=True)
    return compress_pdf_losslessly(result), pages


def convert_office_to_pdf(
    content: bytes,
    *,
    kind: str,
    export_filter: str,
    executable: str | None = None,
    timeout_seconds: float = 60,
    temporary_directory: str | Path | None = None,
) -> ConvertedPDF:
    """同步内存接口；仅转换期间落临时文件，完成/失败都清理。"""
    if not isinstance(content, bytes):
        raise TypeError("Office转换只接受内存bytes")
    if not content:
        raise ConversionError("empty_file", "Office内容为空。")
    if timeout_seconds <= 0:
        raise ValueError("转换超时必须大于0")
    binary = _executable(executable)
    require_fonts()
    if not _CONVERSIONS.acquire(timeout=timeout_seconds):
        raise ConversionError("converter_busy", "Office转换服务忙，当前保留原件。")
    try:
        with TemporaryDirectory(prefix="pm-office-", dir=temporary_directory) as directory:
            root = Path(directory).resolve()
            source = root / ("input." + kind.lower())
            source.write_bytes(content)
            profile = root / "profile"
            profile.mkdir()
            # 每份文档独立配置，避免连接桌面Office进程；禁用宏和外部链接自动更新。
            (profile / "user").mkdir()
            (profile / "user/registrymodifications.xcu").write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>2</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>2</value></prop></item>
</oor:items>""",
                encoding="utf-8",
            )
            environment = dict(os.environ)
            # 每次转换显式扫描项目字体资产；系统字体仅用于目标字体不包含的字符。
            font_config = ElementTree.Element("fontconfig")
            if Path("/etc/fonts/fonts.conf").is_file():
                ElementTree.SubElement(font_config, "include").text = "/etc/fonts/fonts.conf"
            for fonts in (
                str(FONT_DIRECTORY),
                "/System/Library/Fonts",
                "/Library/Fonts",
                str(Path.home() / "Library/Fonts"),
            ):
                ElementTree.SubElement(font_config, "dir").text = fonts
            ElementTree.SubElement(font_config, "cachedir").text = str(root / "font-cache")
            font_path = root / "fonts.conf"
            ElementTree.ElementTree(font_config).write(font_path, encoding="utf-8", xml_declaration=True)
            environment["FONTCONFIG_FILE"] = str(font_path)
            deadline = time.monotonic() + timeout_seconds

            def export(input_path: Path, filter_name: str, outdir: Path) -> int:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ConversionError("conversion_timeout", "Office转换超时，当前保留原件。")
                command = [
                    binary,
                    "-env:UserInstallation=" + profile.as_uri(),
                    "--headless",
                    "--nologo",
                    "--nodefault",
                    "--nofirststartwizard",
                    "--convert-to",
                    filter_name,
                    "--outdir",
                    str(outdir),
                    str(input_path),
                ]
                process = subprocess.Popen(
                    command,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    env=environment,
                )
                try:
                    return process.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
                    raise ConversionError("conversion_timeout", "Office转换超时，当前保留原件。") from None

            # 旧DOC/XLS/PPT和OOXML统一借助LibreOffice转临时ODF，再改字体；原件不回写。
            extension = "ods" if kind in ("XLS", "XLSX") else ("odp" if kind in ("PPT", "PPTX") else "odt")
            intermediate = root / "normalized"
            intermediate.mkdir()
            normalized = intermediate / ("input." + extension)
            if export(source, extension, intermediate) != 0 or not normalized.is_file():
                raise ConversionError("conversion_failed", "Office无法生成临时文档，当前保留原件。")
            normalized.write_bytes(normalize_odf_fonts(normalized.read_bytes()))
            code = export(normalized, export_filter, root)
            output = root / "input.pdf"
            if code != 0 or not output.is_file():
                raise ConversionError("conversion_failed", "Office无法转换，可能损坏、加密或格式不支持。")
            if not 0 < output.stat().st_size:
                raise ConversionError("output_too_large", "Office转换输出为空。")
            result, pages = _validated_pdf(output.read_bytes())
            return ConvertedPDF(result, kind, pages)
    except ConversionError:
        raise
    except (OSError, ValueError, RuntimeError):
        raise ConversionError("conversion_failed", "Office转换或输出校验失败，当前保留原件。") from None
    finally:
        _CONVERSIONS.release()
