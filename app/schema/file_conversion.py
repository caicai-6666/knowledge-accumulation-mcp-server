"""文件转换与 PDF 无损压缩工具的结构化数据契约。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

FileConversionOperation = Literal["auto", "to_pdf", "compress_pdf"]
FileConversionStatus = Literal["converted_pdf", "compressed_pdf", "unchanged_pdf"]


class FileConversionArguments(BaseModel):
    """file_conversion 工具的严格入参模型。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    content_base64: str = Field(
        min_length=1,
        description=(
            "待处理文件的 Base64 编码字节内容（支持无宏 Word/Excel/PowerPoint、常见单帧图片或 PDF），"
            "不能为空；示例：'JVBERi0xLjQK...'。"
        ),
    )
    operation: FileConversionOperation = Field(
        default="auto",
        description=(
            "处理模式：'auto' 自动识别（若为 PDF 则执行无损压缩，否则按内容嗅探为 Excel/PowerPoint/Word/图片并转为 PDF）；"
            "'to_pdf' 仅将非 PDF 文档或单帧图片转换为 PDF；"
            "'compress_pdf' 仅校验 PDF 并执行无损压缩。省略时默认为 'auto'。"
        ),
    )
    filename: str | None = Field(
        default=None,
        description=(
            "可选的原始文件名提示（仅作辅助元信息记录，不作为格式判断依据；真实格式始终通过文件字节内容嗅探）；"
            "省略或传 null 时表示不提供文件名提示。"
        ),
    )


class FileConversionResult(BaseModel):
    """file_conversion 工具成功或无变化时的结构化返回结果。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: FileConversionStatus = Field(
        description=(
            "处理结果状态：'converted_pdf'（已从非 PDF 转换为 PDF）、"
            "'compressed_pdf'（PDF 已完成无损压缩且体积减小）、"
            "'unchanged_pdf'（PDF 无需改动或包含数字签名已原样保留）。"
        ),
    )
    source_format: str = Field(
        description="通过文件内容嗅探识别出的真实源格式标识（如 'DOCX'、'DOC'、'XLSX'、'XLS'、'PPTX'、'PPT'、'PNG'、'JPEG'、'PDF'）。",
    )
    page_count: int = Field(
        ge=1,
        description="输出 PDF 的总页数（正整数）。",
    )
    original_size_bytes: int = Field(
        ge=0,
        description="输入文件 Base64 解码后的原始字节数。",
    )
    output_size_bytes: int = Field(
        ge=0,
        description="输出 PDF 的字节数。",
    )
    pdf_base64: str = Field(
        min_length=1,
        description="输出 PDF 文件的 Base64 编码字节串。",
    )


class FileConversionErrorData(BaseModel):
    """file_conversion 工具失败时的脱敏结构化错误回执。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    error_code: str = Field(
        description=(
            "稳定的结构化错误码（如 'invalid_base64'、'empty_file'、'password_required'、"
            "'encrypted_document'、'unsupported_format'、'document_too_large'、'multiple_frames'、"
            "'too_many_pixels'、'unsupported_pixel_mode'、'invalid_image'、'no_pages'、"
            "'conversion_timeout'、'converter_unavailable'、'conversion_failed'）。"
        ),
    )
    reason: str = Field(
        description="面向调用方的脱敏失败原因说明。",
    )
    required_action: str = Field(
        description="下一步可执行的修正动作建议。",
    )
