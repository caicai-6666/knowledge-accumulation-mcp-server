"""PDF无损压缩：压缩各页及共享资源流，不下采样、不转JPEG、不栅格化。"""

import logging

import pymupdf

from .pdf_lock import serialized_pdf_operation
from .pdf_open import inspect_pdf_openable

logger = logging.getLogger(__name__)


@serialized_pdf_operation
def compress_pdf_losslessly(content: bytes) -> bytes:
    """只采用更小且可打开的结果；优化失败保留可读PDF，不退回Office原件。"""
    pages = inspect_pdf_openable(content)
    try:
        with pymupdf.open(stream=content, filetype="pdf") as pdf:
            # 重写会破坏数字签名，保留这类PDF原始字节。
            if pdf.get_sigflags() > 0:
                return content
            result = pdf.tobytes(
                garbage=4,
                deflate=True,
                deflate_images=True,
                deflate_fonts=True,
                use_objstms=1,
                no_new_id=True,
            )
        if len(result) < len(content) and inspect_pdf_openable(result) == pages:
            return result
    except Exception as error:
        logger.warning("PDF无损压缩未完成，保留转换结果：error_type=%s", type(error).__name__)
    return content
