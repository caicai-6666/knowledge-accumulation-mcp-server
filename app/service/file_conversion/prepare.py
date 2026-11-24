"""附件保存前准备：转换成功只留PDF，失败保留原件。"""

from dataclasses import dataclass

from .excel import convert_excel_to_pdf, excel_format
from .image import convert_image_to_pdf
from .model import ConversionError
from .pdf_compression import compress_pdf_losslessly
from .pdf_open import PDFOpenError, inspect_pdf_openable
from .powerpoint import convert_powerpoint_to_pdf, powerpoint_format
from .word import convert_word_to_pdf, word_format


@dataclass(frozen=True, slots=True)
class PreparedAttachment:
    content: bytes
    status: str
    error_code: str | None = None


def prepare_attachment(content: bytes) -> PreparedAttachment:
    if not isinstance(content, bytes) or not content:
        raise ValueError("必须先完整下载非空附件")
    try:
        inspect_pdf_openable(content)
        return PreparedAttachment(compress_pdf_losslessly(content), "original_pdf")
    except PDFOpenError as error:
        if error.code in ("password_required", "no_pages"):
            return PreparedAttachment(content, "original_fallback", error.code)
    try:
        if excel_format(content):
            result = convert_excel_to_pdf(content)
        elif powerpoint_format(content):
            result = convert_powerpoint_to_pdf(content)
        elif word_format(content):
            result = convert_word_to_pdf(content)
        else:
            result = convert_image_to_pdf(content)
        return PreparedAttachment(result.content, "converted_pdf")
    except ConversionError as error:
        return PreparedAttachment(content, "original_fallback", error.code)
    except Exception:
        # 转换依赖故障也保留已下载原件；不将异常原文暴露给Agent。
        return PreparedAttachment(content, "original_fallback", "conversion_failed")


# 保留既有调用入口，统一使用同一转换策略。
prepare_group_attachment = prepare_attachment
