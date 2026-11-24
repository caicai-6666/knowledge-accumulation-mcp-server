"""MCP 工具注册期 JSON Schema 描述完整性自检。

遵循 AGENTS.md 与 description/standard/prompt-engineering.md#3-工具参数描述：
确保所有模型可见工具无重复名称，具备有效的 ToolProgress 元数据，
且每个嵌套参数字段、引用目标和动态字典值 Schema 均具备非空 description 与严格额外字段约束。
"""

from __future__ import annotations

from typing import Any

from app.tool.base import VALID_TOOL_PROGRESS_TYPES


def _has_description(schema: dict[str, Any]) -> bool:
    desc = schema.get("description")
    return isinstance(desc, str) and bool(desc.strip())


def _resolve_ref(ref: str, root_schema: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return None
    current: Any = root_schema
    for part in ref[2:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current if isinstance(current, dict) else None


def _check_schema_node(
    node: Any,
    path: str,
    violations: list[str],
    *,
    root_schema: dict[str, Any],
    require_desc: bool,
) -> None:
    if not isinstance(node, dict):
        return

    if "$ref" in node:
        ref = node["$ref"]
        target = _resolve_ref(ref, root_schema)
        if target is None:
            violations.append(f"{path} 的 $ref 引用无效：{ref!r}")
        elif require_desc and not _has_description(node) and not _has_description(target):
            violations.append(f"{path} 缺少非空 description")
    elif require_desc and not _has_description(node):
        violations.append(f"{path} 缺少非空 description")

    # 对象节点检查额外字段约束（不提前 return，确保同步收集嵌套属性缺失问题）
    if node.get("type") == "object":
        additional = node.get("additionalProperties")
        if "properties" in node:
            if additional is not False and not isinstance(additional, dict):
                violations.append(f"{path} 必须设置 additionalProperties=False（禁止额外字段）")
        else:
            if not isinstance(additional, dict):
                violations.append(f"{path}.additionalProperties 必须提供带 description 的值 Schema")

    # 检查嵌套对象属性
    properties = node.get("properties")
    if isinstance(properties, dict):
        for prop_name, prop_schema in properties.items():
            _check_schema_node(
                prop_schema,
                f"{path}.properties.{prop_name}",
                violations,
                root_schema=root_schema,
                require_desc=True,
            )

    # 检查动态字典值 Schema（additionalProperties 为 dict 时必须具备 description）
    additional = node.get("additionalProperties")
    if isinstance(additional, dict):
        _check_schema_node(
            additional,
            f"{path}.additionalProperties",
            violations,
            root_schema=root_schema,
            require_desc=True,
        )

    # 检查数组元素 Schema（含 items 列表及 prefixItems 元组项）
    items = node.get("items")
    if isinstance(items, dict):
        _check_schema_node(
            items,
            f"{path}.items",
            violations,
            root_schema=root_schema,
            require_desc=False,
        )
    elif isinstance(items, list):
        for idx, item_schema in enumerate(items):
            _check_schema_node(
                item_schema,
                f"{path}.items[{idx}]",
                violations,
                root_schema=root_schema,
                require_desc=False,
            )

    prefix_items = node.get("prefixItems")
    if isinstance(prefix_items, list):
        for idx, item_schema in enumerate(prefix_items):
            _check_schema_node(
                item_schema,
                f"{path}.prefixItems[{idx}]",
                violations,
                root_schema=root_schema,
                require_desc=False,
            )

    # 检查联合类型分支
    for union_key in ("anyOf", "oneOf", "allOf"):
        variants = node.get(union_key)
        if isinstance(variants, list):
            for idx, variant in enumerate(variants):
                _check_schema_node(
                    variant,
                    f"{path}.{union_key}[{idx}]",
                    violations,
                    root_schema=root_schema,
                    require_desc=False,
                )

    # 检查 Schema 定义区（$defs / definitions）
    for defs_key in ("$defs", "definitions"):
        defs = node.get(defs_key)
        if isinstance(defs, dict):
            for def_name, def_schema in defs.items():
                _check_schema_node(
                    def_schema,
                    f"{path}.{defs_key}.{def_name}",
                    violations,
                    root_schema=root_schema,
                    require_desc=False,
                )


def _check_progress_meta(tool: Any, name: str, violations: list[str]) -> None:
    meta = getattr(tool, "meta", None)
    if not isinstance(meta, dict):
        violations.append(f"工具 {name} 缺少有效的 meta.progress 元数据")
        return
    progress = meta.get("progress")
    if not isinstance(progress, dict):
        violations.append(f"工具 {name} 缺少有效的 meta.progress 字典")
        return
    ptype = progress.get("type")
    message = progress.get("message")
    if not isinstance(ptype, str) or ptype not in VALID_TOOL_PROGRESS_TYPES:
        violations.append(f"工具 {name} 的 meta.progress.type 非法：{ptype!r}")
    if (
        not isinstance(message, str)
        or not message.startswith("正在")
        or not message[2:].strip()
        or len(message) > 2000
    ):
        violations.append(f"工具 {name} 的 meta.progress.message 必须以 '正在' 开头且非空（<=2000 字符）")


def validate_tool_schemas(tools: list[Any]) -> None:
    """校验已注册工具列表的名称唯一性、总描述、进度元数据与输入 Schema 契约。"""
    seen_names: set[str] = set()
    violations: list[str] = []

    for tool in tools:
        name = getattr(tool, "name", "")
        if not isinstance(name, str) or not name.strip():
            violations.append("存在未命名的工具注册项")
            continue
        if name in seen_names:
            violations.append(f"工具名重复：{name}")
        seen_names.add(name)

        description = getattr(tool, "description", None)
        if not isinstance(description, str) or not description.strip():
            violations.append(f"工具 {name} 缺少总体 description")

        _check_progress_meta(tool, name, violations)

        input_schema = (
            getattr(tool, "inputSchema", None)
            or getattr(tool, "input_schema", None)
            or getattr(tool, "parameters", None)
        )
        if not isinstance(input_schema, dict):
            violations.append(f"工具 {name} 缺少有效的输入 JSON Schema")
        else:
            _check_schema_node(
                input_schema,
                f"{name}.inputSchema",
                violations,
                root_schema=input_schema,
                require_desc=False,
            )

    if violations:
        details = "; ".join(violations)
        raise ValueError(f"MCP 工具 Schema 自检未通过：{details}")
