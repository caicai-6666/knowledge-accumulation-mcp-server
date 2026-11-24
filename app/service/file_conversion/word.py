"""Word内容识别；导出复用Office独立进程。"""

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
    _executable,
    convert_office_to_pdf,
    read_bounded_zip_entry,
    verify_zip_unpacked_limit,
)

DOCUMENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"


def word_format(content: bytes) -> str | None:
    """仅识别非宏DOCX或含WordDocument流的旧DOC，不相信文件名。"""
    if content.startswith(b"PK"):
        try:
            with ZipFile(BytesIO(content)) as archive:
                # 先确认Word主文档锚点，避免把非Word ZIP或PPTX/XLSX当成Word拦截。
                archive.getinfo("word/document.xml")
                entries = archive.infolist()
                if (
                    len(entries) > MAX_ZIP_ENTRIES
                    or sum(max(item.file_size, 0) for item in entries) > MAX_UNPACKED_BYTES
                ):
                    raise ConversionError("document_too_large", "Word解压后内容过大。")
                if any(item.flag_bits & 1 for item in entries):
                    raise ConversionError("encrypted_document", "文档已加密，请提供无需密码的Word或PDF。")
                # 宏文档不作为普通DOCX接收；防止仅保留标准ContentType伪装绕过。
                if any(item.filename.lower().endswith("vbaproject.bin") for item in entries):
                    raise ConversionError("unsupported_format", "不支持含宏的Word文档，请导出无宏 DOCX 或 PDF。")
                names = [item.filename for item in entries]
                if len(names) != len(set(names)):
                    raise ConversionError("invalid_word", "Word文档包含重复条目。")
                types = archive.getinfo("[Content_Types].xml")
                types_bytes = read_bounded_zip_entry(
                    archive,
                    types,
                    MAX_CONTENT_TYPES_BYTES,
                    "invalid_word",
                    "文档类型声明过大。",
                )
                root = ElementTree.fromstring(types_bytes)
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
                if overrides.get("/word/document.xml", defaults.get("xml")) == DOCUMENT_TYPE:
                    verify_zip_unpacked_limit(
                        archive,
                        entries,
                        error_message="Word解压后内容过大。",
                        corrupt_code="invalid_word",
                        corrupt_message="Word文档压缩流损坏或条目大小不一致。",
                    )
                    return "DOCX"
        except (BadZipFile, KeyError, ElementTree.ParseError, RuntimeError, OSError, EOFError, zlib.error):
            return None
    elif content.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        try:
            with olefile.OleFileIO(BytesIO(content)) as archive:
                if archive.exists("EncryptedPackage"):
                    raise ConversionError("encrypted_document", "文档已加密，请提供无需密码的Word或PDF。")
                if archive.exists("WordDocument") and (archive.exists("0Table") or archive.exists("1Table")):
                    with archive.openstream("WordDocument") as stream:
                        fib_header = stream.read(12)
                    if (
                        isinstance(fib_header, (bytes, bytearray))
                        and len(fib_header) >= 12
                        and (struct.unpack_from("<H", fib_header, 0x0A)[0] & 0x0100)
                    ):
                        raise ConversionError("encrypted_document", "文档已加密，请提供无需密码的Word或PDF。")
                    return "DOC"
        except ConversionError:
            raise
        except (OSError, ValueError):
            return None
    return None


def convert_word_to_pdf(
    content: bytes,
    *,
    executable: str | None = None,
    timeout_seconds: float = 60,
    temporary_directory: str | Path | None = None,
) -> ConvertedPDF:
    if not isinstance(content, bytes):
        raise TypeError("Word转换只接受内存bytes")
    if not content:
        raise ConversionError("empty_file", "Word内容为空。")
    kind = word_format(content)
    if kind is None:
        raise ConversionError("unsupported_format", "文件不是支持的DOCX或DOC文档。")
    return convert_office_to_pdf(
        content,
        kind=kind,
        export_filter="pdf:writer_pdf_Export:"
        + json.dumps(
            {
                "UseLosslessCompression": {"type": "boolean", "value": "true"},
                "ReduceImageResolution": {"type": "boolean", "value": "false"},
            }
        ),
        executable=_executable(executable),
        timeout_seconds=timeout_seconds,
        temporary_directory=temporary_directory,
    )
