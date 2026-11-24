"""内存文件转 PDF 与 PDF 无损压缩；各格式转换器共享结果与失败契约。"""

from .excel import convert_excel_to_pdf
from .image import convert_image_to_pdf
from .model import ConversionError, ConvertedPDF
from .pdf_compression import compress_pdf_losslessly
from .powerpoint import convert_powerpoint_to_pdf
from .prepare import PreparedAttachment, prepare_attachment, prepare_group_attachment
from .word import convert_word_to_pdf

__all__ = [
    "ConvertedPDF",
    "ConversionError",
    "PreparedAttachment",
    "convert_image_to_pdf",
    "convert_word_to_pdf",
    "convert_excel_to_pdf",
    "convert_powerpoint_to_pdf",
    "compress_pdf_losslessly",
    "prepare_attachment",
    "prepare_group_attachment",
]
