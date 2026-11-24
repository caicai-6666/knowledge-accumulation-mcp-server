"""Excel整表导出：一张工作表一页，页面随内容扩展，不压缩到A4。"""

import json
import struct
import zlib
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

import olefile

from .model import ConversionError, ConvertedPDF
from .office import (
    MAX_CONTENT_TYPES_BYTES,
    MAX_UNPACKED_BYTES,
    MAX_ZIP_ENTRIES,
    convert_office_to_pdf,
    read_bounded_zip_entry,
    verify_zip_unpacked_limit,
)

WORKBOOK_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"


def excel_format(content: bytes) -> str | None:
    if content.startswith(b"PK"):
        try:
            with ZipFile(BytesIO(content)) as archive:
                # 先确认Excel主工作簿锚点，避免拦截其他Office或普通ZIP容器。
                archive.getinfo("xl/workbook.xml")
                items = archive.infolist()
                if (
                    len(items) > MAX_ZIP_ENTRIES
                    or sum(max(item.file_size, 0) for item in items) > MAX_UNPACKED_BYTES
                ):
                    raise ConversionError("document_too_large", "Excel解压后内容过大。")
                if any(item.flag_bits & 1 for item in items):
                    raise ConversionError("encrypted_document", "Excel已加密，请提供无需密码的文件。")
                # 宏工作簿不作为普通XLSX接收；防止仅保留标准ContentType伪装绕过。
                if any(item.filename.lower().endswith("vbaproject.bin") for item in items):
                    raise ConversionError("unsupported_format", "不支持含宏的Excel工作簿，请导出无宏 XLSX 或 PDF。")
                names = [item.filename for item in items]
                if len(names) != len(set(names)):
                    raise ConversionError("invalid_excel", "Excel工作簿包含重复条目。")
                types = archive.getinfo("[Content_Types].xml")
                types_bytes = read_bounded_zip_entry(
                    archive,
                    types,
                    MAX_CONTENT_TYPES_BYTES,
                    "invalid_excel",
                    "Excel类型声明过大。",
                )
                root = ElementTree.fromstring(types_bytes)
                # OPC允许按扩展名声明默认类型；显式Override优先，不能误接收XLSM。
                defaults = {
                    item.get("Extension"): item.get("ContentType")
                    for item in root
                    if item.tag.endswith("}Default")
                }
                overrides = {
                    item.get("PartName"): item.get("ContentType")
                    for item in root
                    if item.tag.endswith("}Override")
                }
                if overrides.get("/xl/workbook.xml", defaults.get("xml")) == WORKBOOK_TYPE:
                    verify_zip_unpacked_limit(
                        archive,
                        items,
                        error_message="Excel解压后内容过大。",
                        corrupt_code="invalid_excel",
                        corrupt_message="Excel工作簿压缩流损坏或条目大小不一致。",
                    )
                    return "XLSX"
        except (BadZipFile, KeyError, ElementTree.ParseError, RuntimeError, OSError, EOFError, zlib.error):
            return None
    elif content.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        try:
            with olefile.OleFileIO(BytesIO(content)) as archive:
                if archive.exists("EncryptedPackage"):
                    raise ConversionError("encrypted_document", "Excel已加密，请提供无需密码的文件。")
                stream_name = (
                    "Workbook"
                    if archive.exists("Workbook")
                    else ("Book" if archive.exists("Book") else None)
                )
                if stream_name is not None:
                    with archive.openstream(stream_name) as stream:
                        biff = stream.read(1024 * 1024)
                    if isinstance(biff, (bytes, bytearray)):
                        pos = 0
                        while pos + 4 <= len(biff):
                            opcode, length = struct.unpack_from("<HH", biff, pos)
                            if opcode == 0x002F:
                                raise ConversionError("encrypted_document", "Excel已加密，请提供无需密码的文件。")
                            if opcode == 0x000A:
                                break
                            pos += 4 + length
                    return "XLS"
        except ConversionError:
            raise
        except (OSError, ValueError):
            return None
    return None


EXCEL_PDF_FILTER = "pdf:calc_pdf_Export:" + json.dumps(
    {
        # 整表模式忽略纸张/打印范围，包含隐藏工作表；不截取已保存打印区域。
        "SinglePageSheets": {"type": "boolean", "value": "true"},
        "ReduceImageResolution": {"type": "boolean", "value": "false"},
        "UseLosslessCompression": {"type": "boolean", "value": "true"},
        "ExportBookmarks": {"type": "boolean", "value": "true"},
    },
    separators=(",", ":"),
)


def convert_excel_to_pdf(
    content: bytes,
    *,
    executable: str | None = None,
    timeout_seconds: float = 60,
    temporary_directory: str | Path | None = None,
) -> ConvertedPDF:
    """保留可缩放的文本/线条，不重写单元格、宽高、合并或公式。"""
    if not isinstance(content, bytes):
        raise TypeError("Excel转换只接受内存bytes")
    if not content:
        raise ConversionError("empty_file", "Excel内容为空。")
    kind = excel_format(content)
    if kind is None:
        raise ConversionError("unsupported_format", "文件不是支持的XLSX或XLS工作簿。")
    return convert_office_to_pdf(
        content,
        kind=kind,
        export_filter=EXCEL_PDF_FILTER,
        executable=executable,
        timeout_seconds=timeout_seconds,
        temporary_directory=temporary_directory,
    )
