"""通用 MCP 工具注册与独立渲染钩子管线。

强制落地 description/standard/tool-feedback.md 与单状态约定：
1. 每个工具必须显式声明单一执行状态（ToolProgress）与独立只读渲染钩子（renderer）；
2. 执行器（executor）只负责产出结构化 ToolOutcome，渲染钩子只负责生成面向模型的可读正文；
3. 自动保留 executor 的原始参数签名，并强制 extra='forbid'，确保 MCP SDK 生成精确的输入 JSON Schema 并在运行期拒绝未定义参数。
"""

from __future__ import annotations

import base64
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import wraps
from typing import Annotated, Any, Generic, Literal, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.utilities.func_metadata import ArgModelBase
from mcp.types import (
    AudioContent,
    CallToolResult,
    ContentBlock,
    EmbeddedResource,
    ImageContent,
    ResourceLink,
    TextContent,
    ToolAnnotations,
)
from pydantic import BaseModel, ConfigDict, create_model

T = TypeVar("T")

ToolOutcomeStatus = Literal["succeeded", "empty", "unchanged", "failed"]

VALID_TOOL_PROGRESS_TYPES = (
    "thinking",
    "online-search",
    "external-expert",
    "project-assistant",
    "local-search",
    "a2a",
    "boardcast",
)
ToolProgressType = Literal[
    "thinking",
    "online-search",
    "external-expert",
    "project-assistant",
    "local-search",
    "a2a",
    "boardcast",
]

_MAX_TOOL_PROGRESS_LENGTH = 2000
_CONTENT_BLOCK_TYPES = (TextContent, ImageContent, AudioContent, ResourceLink, EmbeddedResource)


class _StrictArgModelBase(ArgModelBase):
    """为工具入参模型强制启用 extra='forbid'，同时保留 MCP SDK 的单层解包行为。"""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")


@dataclass(frozen=True)
class ToolProgress:
    """工具的单一执行状态元数据（由上游业务应用在调用前统一推送至自身 SSE 通道）。"""

    message: str
    type: ToolProgressType = "thinking"

    def __post_init__(self) -> None:
        if not isinstance(self.type, str) or self.type not in VALID_TOOL_PROGRESS_TYPES:
            raise ValueError(
                f"ToolProgress.type 不受支持：{self.type!r}，允许值为 {VALID_TOOL_PROGRESS_TYPES}"
            )
        if (
            not isinstance(self.message, str)
            or not self.message.startswith("正在")
            or not self.message[2:].strip()
            or len(self.message) > _MAX_TOOL_PROGRESS_LENGTH
        ):
            raise ValueError(
                f"ToolProgress.message 必须以 '正在' 开头、后续非空且长度不超过 {_MAX_TOOL_PROGRESS_LENGTH}"
            )

    def to_meta(self) -> dict[str, dict[str, str]]:
        return {
            "progress": {
                "type": self.type,
                "message": self.message,
            }
        }


@dataclass(frozen=True)
class ToolOutcome(Generic[T]):
    """工具执行后的结构化结果，供程序侧消费并作为独立渲染钩子的唯一输入。"""

    status: ToolOutcomeStatus
    data: T
    is_error: bool = False

    def to_structured_content(self) -> dict[str, Any] | None:
        if self.data is None:
            return None
        if isinstance(self.data, BaseModel):
            return self.data.model_dump(mode="json")
        if isinstance(self.data, dict):
            return dict(self.data)
        return {"value": self.data}


ToolRenderer = Callable[[ToolOutcome[T]], str | list[ContentBlock]]


def make_image_content(data: bytes, *, mime_type: str = "image/png") -> ImageContent:
    """将图片二进制内容编码为 MCP ImageContent。"""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError("图片二进制数据不能为空")
    normalized_mime = mime_type.strip() if isinstance(mime_type, str) else ""
    if not normalized_mime:
        raise ValueError("ImageContent.mime_type 不能为空")
    encoded = base64.b64encode(bytes(data)).decode("ascii")
    return ImageContent(type="image", data=encoded, mime_type=normalized_mime)


def _normalize_rendered_content(rendered: str | list[ContentBlock]) -> list[ContentBlock]:
    if isinstance(rendered, str):
        text = rendered.strip()
        if not text:
            raise ValueError("工具渲染钩子返回的可读正文不能为空")
        return [TextContent(type="text", text=text)]
    if isinstance(rendered, list) and rendered:
        for index, block in enumerate(rendered):
            if not isinstance(block, _CONTENT_BLOCK_TYPES):
                raise ValueError(f"工具渲染结果第 {index} 项不是合法的 ContentBlock")
            if isinstance(block, TextContent) and not block.text.strip():
                raise ValueError(f"工具渲染结果第 {index} 项 TextContent.text 不能为空")
            if isinstance(block, ImageContent):
                if not isinstance(block.data, str) or not block.data.strip():
                    raise ValueError(f"工具渲染结果第 {index} 项 ImageContent.data 不能为空")
                if not isinstance(block.mime_type, str) or not block.mime_type.strip():
                    raise ValueError(f"工具渲染结果第 {index} 项 ImageContent.mime_type 不能为空")
        return rendered
    raise ValueError("工具渲染钩子必须返回非空文本或 ContentBlock 列表")


def _enforce_strict_arg_model(server: MCPServer, tool_name: str) -> None:
    """重建工具入参 Pydantic 模型以启用 extra='forbid' 并同步输出 additionalProperties=false。"""
    tool = server._tool_manager.get_tool(tool_name)
    if tool is None or getattr(tool, "fn_metadata", None) is None:
        return
    orig_model = tool.fn_metadata.arg_model
    fields: dict[str, Any] = {}
    for field_name, field_info in orig_model.model_fields.items():
        annotation = field_info.annotation if field_info.annotation is not None else Any
        if field_info.metadata:
            annotation = Annotated[(annotation, *field_info.metadata)]
        fields[field_name] = (annotation, field_info)
    strict_model = create_model(orig_model.__name__, __base__=_StrictArgModelBase, **fields)
    tool.fn_metadata.arg_model = strict_model
    tool.parameters = strict_model.model_json_schema(by_alias=True)


def register_rendered_tool(
    server: MCPServer,
    *,
    name: str,
    title: str,
    description: str,
    progress: ToolProgress,
    executor: Callable[..., ToolOutcome[T] | Awaitable[ToolOutcome[T]]],
    renderer: ToolRenderer[T],
    annotations: ToolAnnotations | None = None,
    extra_meta: dict[str, Any] | None = None,
) -> None:
    """向 MCPServer 注册具备统一执行-渲染分离管线的通用工具。"""
    if not isinstance(progress, ToolProgress):
        raise TypeError("progress 必须为 ToolProgress 实例")
    if not callable(executor):
        raise TypeError("executor 必须为可调用对象")
    if not callable(renderer):
        raise TypeError("renderer 必须为可调用对象")

    meta: dict[str, Any] = {**(extra_meta or {}), **progress.to_meta()}

    @wraps(executor)
    async def wrapped_tool(*args: Any, **kwargs: Any) -> CallToolResult:
        raw_outcome = executor(*args, **kwargs)
        outcome = await raw_outcome if inspect.isawaitable(raw_outcome) else raw_outcome
        if not isinstance(outcome, ToolOutcome):
            raise TypeError(f"工具 {name} 的 executor 必须返回 ToolOutcome，实际为 {type(outcome).__name__}")

        # 末尾独立只读渲染钩子：只消费本次已确认的 ToolOutcome，不触发额外查询或副作用
        content = _normalize_rendered_content(renderer(outcome))
        return CallToolResult(
            content=content,
            structured_content=outcome.to_structured_content(),
            is_error=outcome.is_error,
        )

    # 保留 executor 的入参签名，同时将返回注解更新为 CallToolResult，确保 MCP SDK 精准提取 inputSchema
    orig_sig = inspect.signature(executor)
    wrapped_tool.__signature__ = orig_sig.replace(return_annotation=CallToolResult)  # type: ignore[attr-defined]
    wrapped_tool.__annotations__ = {
        **getattr(executor, "__annotations__", {}),
        "return": CallToolResult,
    }

    server.add_tool(
        wrapped_tool,
        name=name,
        title=title,
        description=description,
        annotations=annotations,
        meta=meta,
    )
    _enforce_strict_arg_model(server, name)
