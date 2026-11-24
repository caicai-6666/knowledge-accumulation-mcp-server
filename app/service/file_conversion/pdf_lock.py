"""进程内 PyMuPDF 线程安全串行锁（内部原语，不对外暴露为工具）。"""

from __future__ import annotations

from functools import wraps
from threading import RLock
from typing import Callable, ParamSpec, TypeVar

# PyMuPDF 不支持多个线程同时执行；使用可重入锁允许同一调用链内嵌套复用底层 PDF 检查与压缩。
_PDF_PROCESSING_LOCK = RLock()
_P = ParamSpec("_P")
_T = TypeVar("_T")


def serialized_pdf_operation(function: Callable[_P, _T]) -> Callable[_P, _T]:
    """串行执行进程内 PDF 操作；调用方仍可通过 to_thread 避免阻塞事件循环。"""

    @wraps(function)
    def wrapped(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        with _PDF_PROCESSING_LOCK:
            return function(*args, **kwargs)

    return wrapped


__all__ = ["serialized_pdf_operation"]
