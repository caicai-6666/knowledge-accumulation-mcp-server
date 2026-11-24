"""文档转换与 PDF 无损压缩通用 MCP 工具及独立只读渲染钩子。"""

import asyncio
import base64
import binascii
import logging
import zlib
from io import BytesIO
from textwrap import dedent
from typing import Annotated, NoReturn
from zipfile import BadZipFile, ZipFile

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from app.schema.file_conversion import (
    FileConversionArguments,
    FileConversionErrorData,
    FileConversionOperation,
    FileConversionResult,
)
from app.service.file_conversion import (
    ConversionError,
    compress_pdf_losslessly,
    convert_excel_to_pdf,
    convert_image_to_pdf,
    convert_powerpoint_to_pdf,
    convert_word_to_pdf,
)
from app.service.file_conversion.excel import excel_format
from app.service.file_conversion.office import (
    MAX_UNPACKED_BYTES as _MAX_UNPACKED_BYTES,
    MAX_ZIP_ENTRIES as _MAX_ZIP_ENTRIES,
    verify_zip_unpacked_limit,
)
from app.service.file_conversion.pdf_open import PDFOpenError, inspect_pdf_openable
from app.service.file_conversion.powerpoint import powerpoint_format
from app.service.file_conversion.word import word_format
from app.tool.base import ToolOutcome, ToolProgress, register_rendered_tool

logger = logging.getLogger(__name__)

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

FILE_CONVERSION_TOOL_DESCRIPTION = dedent(
    """
    当你需要将非 PDF 办公文档或图片转换为标准 PDF，或对已有 PDF 执行无损压缩时，使用这个工具。

    输入 Base64 编码的文件内容（`content_base64`），系统严格按文件字节内容嗅探真实格式（不依赖 `filename` 扩展名）：
    - `operation='auto'`（默认）：若输入为 PDF 则校验并执行无损压缩；否则按 Excel、PowerPoint、Word、单帧图片顺序识别并转为 PDF。
    - `operation='to_pdf'`：仅将非 PDF 文档（无宏 DOCX/DOC、XLSX/XLS、PPTX/PPT）或单帧静态图片（JPEG/PNG/WebP/BMP/AVIF/HEIC/HEIF/单帧 GIF/单帧 TIFF）转换为 PDF。
    - `operation='compress_pdf'`：仅校验输入 PDF 并执行无损压缩；含数字签名的 PDF 或压缩后未变小的 PDF 会原样保留（`unchanged_pdf`）。

    调用后在结构化结果中获取转换或压缩后的 `pdf_base64`、页数与字节大小。加密文档、密码保护 PDF、含宏 Office 文档、多帧图片、超过 4000 万像素图片或 0 页 PDF 会明确返回失败码与修正建议。
    """
).strip()


def _required_action_for_error(error_code: str) -> str:
    actions = {
        "empty_file": "请提供非空的文件内容后重试。",
        "invalid_base64": "请确认 content_base64 使用标准 Base64 编码且无非法字符后重试。",
        "not_pdf": "请提供有效的 PDF 文件，或改用 auto / to_pdf 模式处理非 PDF 文档。",
        "password_required": "请先移除 PDF 打开密码后再重新提交处理。",
        "no_pages": "请提供至少包含 1 页有效内容的 PDF 文件。",
        "invalid_pdf": "请确认 PDF 文件未损坏且结构完整后重试。",
        "encrypted_document": "请先解除文档加密或密码保护，或导出为无密码 PDF 后重试。",
        "unsupported_format": "请提供受支持的无宏 Word（DOCX/DOC）、Excel（XLSX/XLS）、PowerPoint（PPTX/PPT）、常见单帧图片或 PDF 文件。",
        "document_too_large": "请精简文档内部条目或拆分过大附件后重试。",
        "invalid_word": "请确认 Word 文档结构完整且未损坏后重试。",
        "invalid_excel": "请确认 Excel 工作簿结构完整且未损坏后重试。",
        "invalid_powerpoint": "请确认 PowerPoint 演示文稿结构完整且未包含重复条目后重试。",
        "multiple_frames": "请将动图或多页图片拆分为单帧静态图片后再转换。",
        "too_many_pixels": "请将图片分辨率降至 4000 万像素以内后重试。",
        "unsupported_pixel_mode": "请将高位深或浮点图片转换为常规 8 位色彩模式后重试。",
        "invalid_image": "请检查图片是否损坏或截断后重试。",
        "converter_unavailable": "请检查服务端 LibreOffice 转换依赖是否安装并正确配置。",
        "font_unavailable": "请检查服务端中文字体资产是否完整安装。",
        "converter_busy": "当前文档转换并发队列繁忙，请稍后重试。",
        "conversion_timeout": "文档转换耗时过长已中止，请精简文档内容或拆分后重试。",
        "output_too_large": "请检查源文档内容是否异常或尝试拆分后重试。",
        "invalid_output": "请检查源文档页面尺寸及内容完整性后重试。",
    }
    return actions.get(error_code, "请检查文件内容是否完整、未加密且格式受支持后重试。")


def _raise_unrecognized_office_container_error(raw: bytes) -> NoReturn:
    if raw.startswith(b"PK"):
        try:
            with ZipFile(BytesIO(raw)) as archive:
                entries = archive.infolist()
                if (
                    len(entries) > _MAX_ZIP_ENTRIES
                    or sum(max(item.file_size, 0) for item in entries) > _MAX_UNPACKED_BYTES
                ):
                    raise ConversionError("document_too_large", "压缩包内部条目过多或解压后内容过大。")
                if any(item.flag_bits & 1 for item in entries):
                    raise ConversionError("encrypted_document", "文档已加密，请提供无需密码的文件。")
                verify_zip_unpacked_limit(
                    archive,
                    entries,
                    error_message="压缩包内部条目过多或解压后内容过大。",
                )
        except ConversionError:
            raise
        except (BadZipFile, OSError, RuntimeError, EOFError, zlib.error):
            pass
        raise ConversionError(
            "unsupported_format",
            "不支持该压缩包或含宏文档格式，请提供无宏 DOCX、XLSX、PPTX 或 PDF 文件。",
        )
    raise ConversionError(
        "unsupported_format",
        "不支持该 OLE 文档格式，请提供无宏 DOC、XLS、PPT、OOXML 或 PDF 文件。",
    )


def _compress_pdf_sync(raw: bytes) -> FileConversionResult:
    page_count = inspect_pdf_openable(raw)
    compressed = compress_pdf_losslessly(raw)
    is_compressed = len(compressed) < len(raw)
    return FileConversionResult(
        status="compressed_pdf" if is_compressed else "unchanged_pdf",
        source_format="PDF",
        page_count=page_count,
        original_size_bytes=len(raw),
        output_size_bytes=len(compressed),
        pdf_base64=base64.b64encode(compressed).decode("ascii"),
    )


def _convert_non_pdf_sync(raw: bytes) -> FileConversionResult:
    if excel_format(raw):
        converted = convert_excel_to_pdf(raw)
    elif powerpoint_format(raw):
        converted = convert_powerpoint_to_pdf(raw)
    elif word_format(raw):
        converted = convert_word_to_pdf(raw)
    elif raw.startswith((b"PK", _OLE_MAGIC)):
        _raise_unrecognized_office_container_error(raw)
    else:
        converted = convert_image_to_pdf(raw)
    return FileConversionResult(
        status="converted_pdf",
        source_format=converted.source_format,
        page_count=converted.page_count,
        original_size_bytes=len(raw),
        output_size_bytes=len(converted.content),
        pdf_base64=base64.b64encode(converted.content).decode("ascii"),
    )


def _has_pdf_header(raw: bytes) -> bool:
    """判断字节流去除 UTF-8 BOM、空白与前置 NUL 后是否以 %PDF- 开头。"""
    return raw.lstrip(b"\xef\xbb\xbf\r\n\t \x00").startswith(b"%PDF-")


def _execute_file_conversion_sync(raw: bytes, operation: FileConversionOperation) -> FileConversionResult:
    if not raw:
        raise ConversionError("empty_file", "文件内容为空。")
    if operation == "compress_pdf":
        return _compress_pdf_sync(raw)
    if operation == "to_pdf":
        if _has_pdf_header(raw):
            raise ConversionError("unsupported_format", "输入文件已是 PDF，请改用 compress_pdf 或 auto 模式。")
        if not raw.startswith((b"PK", _OLE_MAGIC)) and b"%PDF-" in raw[:1024]:
            try:
                inspect_pdf_openable(raw)
            except PDFOpenError as exc:
                if exc.code in ("password_required", "no_pages"):
                    raise ConversionError(
                        "unsupported_format",
                        "输入文件已是 PDF，请改用 compress_pdf 或 auto 模式。",
                    ) from exc
            else:
                raise ConversionError(
                    "unsupported_format",
                    "输入文件已是 PDF，请改用 compress_pdf 或 auto 模式。",
                )
        return _convert_non_pdf_sync(raw)
    if _has_pdf_header(raw):
        return _compress_pdf_sync(raw)
    if not raw.startswith((b"PK", _OLE_MAGIC)) and b"%PDF-" in raw[:1024]:
        # PyMuPDF 按规范在文件前 1024 字节内识别 %PDF- 前导偏移；与 compress_pdf / to_pdf 保持一致。
        # 若内嵌于 PNG 等非 PDF 容器中则回退常规转换，密码保护与 0 页 PDF 仍直接传播错误。
        try:
            inspect_pdf_openable(raw)
        except PDFOpenError as exc:
            if exc.code in ("password_required", "no_pages"):
                raise
        else:
            return _compress_pdf_sync(raw)
    return _convert_non_pdf_sync(raw)


def render_file_conversion_feedback(
    outcome: ToolOutcome[FileConversionResult | FileConversionErrorData],
) -> str:
    """独立只读渲染钩子：将结构化文件转换/压缩结果渲染为模型可读业务正文。"""
    data = outcome.data
    if outcome.is_error or isinstance(data, FileConversionErrorData):
        return dedent(
            f"""
            ### 文件转换失败

            状态：处理失败（未生成可用 PDF）
            错误码：{data.error_code}
            原因：{data.reason}
            建议操作：{data.required_action}
            """
        ).strip()

    status_labels = {
        "converted_pdf": "已转换为 PDF",
        "compressed_pdf": "已无损压缩 PDF",
        "unchanged_pdf": "无需修改（已保留原样 PDF）",
    }
    status_notes = {
        "converted_pdf": "已完成格式转换并输出可打开的标准 PDF，可在结构化结果中获取 pdf_base64。",
        "compressed_pdf": "已完成 PDF 流与对象表无损压缩且体积减小，可在结构化结果中获取 pdf_base64。",
        "unchanged_pdf": "输入 PDF 包含数字签名或压缩后未减小体积，已原样保留字节，可在结构化结果中获取 pdf_base64。",
    }
    return dedent(
        f"""
        ### 文件转换结果

        状态：{status_labels[data.status]}
        来源格式：{data.source_format}
        页数：{data.page_count} 页
        原始大小：{data.original_size_bytes} 字节
        输出大小：{data.output_size_bytes} 字节
        说明：{status_notes[data.status]}
        """
    ).strip()


def register_file_conversion_tool(server: MCPServer) -> None:
    """向指定 MCPServer 注册 file_conversion 通用工具（不注册任何 PDF 查看工具）。"""

    async def execute_file_conversion(
        content_base64: Annotated[
            str,
            Field(
                min_length=1,
                description=FileConversionArguments.model_fields["content_base64"].description,
            ),
        ],
        operation: Annotated[
            FileConversionOperation,
            Field(
                description=FileConversionArguments.model_fields["operation"].description,
            ),
        ] = "auto",
        filename: Annotated[
            str | None,
            Field(
                description=FileConversionArguments.model_fields["filename"].description,
            ),
        ] = None,
    ) -> ToolOutcome[FileConversionResult | FileConversionErrorData]:
        try:
            args = FileConversionArguments(
                content_base64=content_base64,
                operation=operation,
                filename=filename,
            )
        except ValidationError:
            return ToolOutcome(
                status="failed",
                is_error=True,
                data=FileConversionErrorData(
                    error_code="invalid_base64",
                    reason="输入参数格式不合法。",
                    required_action="请检查 content_base64（非空字符串）与 operation 取值后重试。",
                ),
            )

        stripped_b64 = args.content_base64.strip()
        if not stripped_b64:
            return ToolOutcome(
                status="failed",
                is_error=True,
                data=FileConversionErrorData(
                    error_code="invalid_base64",
                    reason="content_base64 不能为空白字符串。",
                    required_action=_required_action_for_error("invalid_base64"),
                ),
            )
        try:
            raw_bytes = base64.b64decode(stripped_b64.encode("ascii"), validate=True)
        except (binascii.Error, ValueError, UnicodeEncodeError):
            return ToolOutcome(
                status="failed",
                is_error=True,
                data=FileConversionErrorData(
                    error_code="invalid_base64",
                    reason="content_base64 不是合法的 Base64 编码字符串。",
                    required_action=_required_action_for_error("invalid_base64"),
                ),
            )
        if not raw_bytes:
            return ToolOutcome(
                status="failed",
                is_error=True,
                data=FileConversionErrorData(
                    error_code="empty_file",
                    reason="解码后的文件内容为空。",
                    required_action=_required_action_for_error("empty_file"),
                ),
            )

        try:
            result = await asyncio.to_thread(_execute_file_conversion_sync, raw_bytes, args.operation)
        except (ConversionError, PDFOpenError) as exc:
            return ToolOutcome(
                status="failed",
                is_error=True,
                data=FileConversionErrorData(
                    error_code=exc.code,
                    reason=exc.reason,
                    required_action=_required_action_for_error(exc.code),
                ),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "file_conversion 执行发生未预期异常：operation=%s, error_type=%s",
                args.operation,
                type(exc).__name__,
            )
            return ToolOutcome(
                status="failed",
                is_error=True,
                data=FileConversionErrorData(
                    error_code="conversion_failed",
                    reason="文件转换处理失败，请确认文件内容完整且格式受支持。",
                    required_action=_required_action_for_error("conversion_failed"),
                ),
            )

        outcome_status = "unchanged" if result.status == "unchanged_pdf" else "succeeded"
        return ToolOutcome(status=outcome_status, data=result, is_error=False)

    register_rendered_tool(
        server,
        name="file_conversion",
        title="文档转换与 PDF 无损压缩",
        description=FILE_CONVERSION_TOOL_DESCRIPTION,
        progress=ToolProgress(type="thinking", message="正在转换或压缩文件"),
        executor=execute_file_conversion,
        renderer=render_file_conversion_feedback,
        annotations=ToolAnnotations(
            title="文档转换与 PDF 无损压缩",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
