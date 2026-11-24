"""单帧图片转单页 PDF：保留像素、纠正方向、透明铺白，不保存原件。"""

import warnings
from io import BytesIO

import pymupdf
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

from .model import ConversionError, ConvertedPDF
from .pdf_compression import compress_pdf_losslessly
from .pdf_lock import serialized_pdf_operation
from .pdf_open import inspect_pdf_openable

# 容器方向由解码器处理，缩略图不作为独立正文帧。
# Pillow入口输出8位显示像素，不表示保留了HDR增益图或完成专业色调映射。
register_heif_opener(thumbnails=False)

SUPPORTED_FORMATS = frozenset({"JPEG", "PNG", "WEBP", "BMP", "GIF", "TIFF", "HEIF", "AVIF"})
MAX_PIXELS = 40_000_000
# 统一按96dpi定义页面尺寸，避免来源DPI异常导致极大/极小的页面；不缩放原始像素。
POINTS_PER_PIXEL = 72 / 96
MAX_PAGE_POINTS = 14400


@serialized_pdf_operation
def convert_image_to_pdf(content: bytes) -> ConvertedPDF:
    """接受单帧图片bytes，返回可打开的单页PDF；异步宿主应在线程中调用。"""
    if not isinstance(content, bytes):
        raise TypeError("图片转换只接受内存 bytes")
    if not content:
        raise ConversionError("empty_file", "图片内容为空。")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content)) as source:
                source_format = source.format
                if source_format not in SUPPORTED_FORMATS:
                    raise ConversionError(
                        "unsupported_format",
                        "图片格式不支持；请提供JPEG、PNG、WebP、BMP、AVIF、HEIC/HEIF或单帧GIF/TIFF。",
                    )
                if getattr(source, "n_frames", 1) != 1:
                    # 不静默丢帧，也不将动画或多页扫描件展开成多个页面。
                    raise ConversionError("multiple_frames", "不支持多帧图片，请提供单帧图片；不会自动截取第一帧。")
                if source.width * source.height > MAX_PIXELS:
                    raise ConversionError("too_many_pixels", "图片超过4000万像素。")
                if source.mode in ("I", "F") or source.mode.startswith("I;16"):
                    raise ConversionError("unsupported_pixel_mode", "暂不支持高位深或浮点图片，请提供常规8位图片。")
                source.load()  # 完整解码，不放行只读到文件头的损坏图片。
                with ImageOps.exif_transpose(source) as oriented:
                    with oriented.convert("RGBA") as rgba:
                        with Image.new("RGBA", rgba.size, "white") as background:
                            background.alpha_composite(rgba)
                            with background.convert("RGB") as rgb:
                                png = BytesIO()
                                # 用无损PNG嵌入PDF，避免JPEG再次有损压缩；清除来源元数据。
                                rgb.info.clear()
                                rgb.save(png, format="PNG")
                                width, height = rgb.size
        scale = min(POINTS_PER_PIXEL, MAX_PAGE_POINTS / max(width, height))
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=width * scale, height=height * scale)
            page.insert_image(page.rect, stream=png.getvalue())
            result = pdf.tobytes(garbage=4, deflate=True, no_new_id=True)
        if inspect_pdf_openable(result) != 1:
            raise ConversionError("invalid_output", "转换后的PDF不是有效单页文件。")
        return ConvertedPDF(content=compress_pdf_losslessly(result), source_format=source_format, page_count=1)
    except ConversionError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ConversionError("too_many_pixels", "图片像素量超过允许范围。") from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, RuntimeError):
        raise ConversionError("invalid_image", "图片无法完整解码或转换，请检查文件是否损坏、格式是否支持。") from None
