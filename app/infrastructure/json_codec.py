"""模型 JSON 传输兼容；沿用参考项目的 Schema 定向解码，不修复语法。"""

from __future__ import annotations

import json
from math import isfinite
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

Model = TypeVar("Model", bound=BaseModel)


class ModelActionRejected(ValueError):
    """仅传递校验位置提供的安全反馈；此类不维护业务提示文案。"""

    def __init__(self, reason: str, required_action: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.required_action = required_action


def _deref_schema(schema: dict[str, Any], root: dict[str, Any]) -> dict[str, Any]:
    seen: set[str] = set()
    current = schema
    while "$ref" in current:
        ref = current["$ref"]
        if not isinstance(ref, str) or ref in seen or not ref.startswith("#/"):
            break
        seen.add(ref)
        target: Any = root
        for seg in ref[2:].split("/"):
            key = seg.replace("~1", "/").replace("~0", "~")
            if not isinstance(target, dict) or key not in target:
                return current
            target = target[key]
        if not isinstance(target, dict):
            break
        current = target
    return current


def _disc_scalar_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, bool):
        return a is b
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    if isinstance(a, int) and isinstance(b, int):
        return a == b
    return False


def _is_extra_forbidden_target(
    schema: dict[str, Any],
    root: dict[str, Any],
    _seen: frozenset[int] = frozenset(),
) -> bool:
    schema = _deref_schema(schema, root)
    if id(schema) in _seen:
        return False
    next_seen = _seen | {id(schema)}
    branches = schema.get("anyOf", schema.get("oneOf"))
    if isinstance(branches, list):
        return any(
            _is_extra_forbidden_target(b, root, next_seen)
            for b in branches
            if isinstance(b, dict) and _deref_schema(b, root).get("type") != "null"
        )
    if schema.get("type") != "object":
        return False
    additional = schema.get("additionalProperties")
    return additional is None or additional is False


def _resolve_loc_schema_inner(
    schema: dict[str, Any],
    loc: tuple[Any, ...],
    root: dict[str, Any],
    *,
    extra_forbidden: bool = False,
) -> tuple[int, list[str], dict[str, Any]]:
    schema = _deref_schema(schema, root)
    seen_unwraps: set[int] = set()
    while isinstance(schema.get("anyOf", schema.get("oneOf")), list) and not schema.get("discriminator"):
        branches = schema.get("anyOf", schema.get("oneOf"))
        non_null = [
            _deref_schema(b, root)
            for b in branches
            if isinstance(b, dict) and _deref_schema(b, root).get("type") != "null"
        ]
        if len(non_null) != 1 or id(non_null[0]) in seen_unwraps:
            break
        seen_unwraps.add(id(non_null[0]))
        merged = dict(non_null[0])
        if schema.get("description") and not merged.get("description"):
            merged["description"] = schema["description"]
        schema = merged

    if not loc:
        if extra_forbidden and not _is_extra_forbidden_target(schema, root):
            return -1, [], schema
        return 0, [], schema

    part = loc[0]
    rest = loc[1:]

    branches = schema.get("anyOf", schema.get("oneOf"))
    if isinstance(branches, list):
        discriminator = schema.get("discriminator")
        disc_mapping = discriminator.get("mapping") if isinstance(discriminator, dict) else None
        disc_prop = discriminator.get("propertyName") if isinstance(discriminator, dict) else None
        if isinstance(disc_mapping, dict):
            mapped_ref: Any = None
            if isinstance(part, str):
                mapped_ref = disc_mapping.get(part)
            elif isinstance(part, bool):
                mapped_ref = disc_mapping.get("true" if part else "false")
            elif isinstance(part, int):
                mapped_ref = disc_mapping.get(str(int(part)))
                if mapped_ref is None and part in (0, 1):
                    # Pydantic v2 Rust core 在 bool 判别器下会在 loc 中输出 int 1/0
                    mapped_ref = disc_mapping.get("true" if part else "false")
            if isinstance(mapped_ref, str):
                mapped_target = _deref_schema({"$ref": mapped_ref}, root)
                if "$ref" not in mapped_target:
                    sub_consumed, sub_path, sub_schema = _resolve_loc_schema_inner(
                        mapped_target,
                        rest,
                        root,
                        extra_forbidden=extra_forbidden,
                    )
                    if sub_consumed >= 0:
                        return 1 + sub_consumed, sub_path, sub_schema

        best_score = (-1, -1, -1)
        best_result: tuple[list[str], dict[str, Any]] | None = None
        matched_disc = False
        for raw_branch in branches:
            if not isinstance(raw_branch, dict):
                continue
            branch = _deref_schema(raw_branch, root)
            if branch.get("type") == "null":
                continue
            is_exact_disc_tag = False
            is_bool_int_disc_tag = False
            if isinstance(part, (str, int)) and isinstance(disc_prop, str):
                prop_raw = branch.get("properties", {}).get(disc_prop)
                if isinstance(prop_raw, dict):
                    prop_schema = _deref_schema(prop_raw, root)
                    if "const" in prop_schema:
                        const_val = prop_schema["const"]
                        if _disc_scalar_equal(const_val, part):
                            is_exact_disc_tag = True
                        elif (
                            isinstance(part, int)
                            and not isinstance(part, bool)
                            and isinstance(const_val, bool)
                            and prop_schema.get("type") == "boolean"
                            and part in (0, 1)
                            and const_val is bool(part)
                        ):
                            is_bool_int_disc_tag = True
                    if not is_exact_disc_tag and isinstance(prop_schema.get("enum"), list):
                        enum_vals = prop_schema["enum"]
                        if any(_disc_scalar_equal(item, part) for item in enum_vals):
                            is_exact_disc_tag = True
                        elif (
                            isinstance(part, int)
                            and not isinstance(part, bool)
                            and prop_schema.get("type") == "boolean"
                            and part in (0, 1)
                            and any(isinstance(item, bool) and item is bool(part) for item in enum_vals)
                        ):
                            is_bool_int_disc_tag = True

            # Pydantic 多模型 Union 在 loc 中会插入模型 title 或判别标签；仅当其不是属性名时跳过该判别段
            if (
                is_exact_disc_tag
                or is_bool_int_disc_tag
                or (
                    isinstance(part, str)
                    and branch.get("title") == part
                    and part not in branch.get("properties", {})
                )
            ):
                if is_exact_disc_tag or is_bool_int_disc_tag:
                    matched_disc = True
                sub_consumed, sub_path, sub_schema = _resolve_loc_schema_inner(
                    branch,
                    rest,
                    root,
                    extra_forbidden=extra_forbidden,
                )
                if sub_consumed >= 0:
                    disc_tier = 2 if is_exact_disc_tag else (1 if is_bool_int_disc_tag else 0)
                    score = (disc_tier, 1 + sub_consumed, 0)
                    if score > best_score:
                        best_score = score
                        best_result = (sub_path, sub_schema)
                continue
            sub_consumed, sub_path, sub_schema = _resolve_loc_schema_inner(
                branch,
                loc,
                root,
                extra_forbidden=extra_forbidden,
            )
            if sub_consumed >= 0:
                score = (0, sub_consumed, 1)
                if score > best_score:
                    best_score = score
                    best_result = (sub_path, sub_schema)

        # 可调用 Discriminator(fn) + Tag(...) 在 JSON Schema 中不生成 discriminator 元数据，
        # 但 ValidationError.loc 仍包含 Tag 段；仅在未命中显式 discriminator 时尝试跳过，平局保留直接匹配。
        if rest and isinstance(part, (str, int)) and not matched_disc:
            for raw_branch in branches:
                if not isinstance(raw_branch, dict):
                    continue
                branch = _deref_schema(raw_branch, root)
                if branch.get("type") == "null":
                    continue
                sub_consumed, sub_path, sub_schema = _resolve_loc_schema_inner(
                    branch,
                    rest,
                    root,
                    extra_forbidden=extra_forbidden,
                )
                if sub_consumed >= 0 and sub_path and (best_result is None or (0, 1 + sub_consumed, 0) > best_score):
                    best_score = (0, 1 + sub_consumed, 0)
                    best_result = (sub_path, sub_schema)

        if best_result is not None and best_score[1] > 0:
            return best_score[1], best_result[0], best_result[1]
        if extra_forbidden and not _is_extra_forbidden_target(schema, root):
            return -1, [], schema
        return 0, [], schema

    if isinstance(part, str) and part in schema.get("properties", {}):
        sub_consumed, sub_path, sub_schema = _resolve_loc_schema_inner(
            schema["properties"][part],
            rest,
            root,
            extra_forbidden=extra_forbidden,
        )
        if sub_consumed >= 0:
            return 1 + sub_consumed, [part, *sub_path], sub_schema
    if isinstance(part, str) and isinstance(schema.get("additionalProperties"), dict):
        # 动态字典键来自外部输入，路径使用占位符避免回显任意键名
        sub_consumed, sub_path, sub_schema = _resolve_loc_schema_inner(
            schema["additionalProperties"],
            rest,
            root,
            extra_forbidden=extra_forbidden,
        )
        if sub_consumed >= 0:
            return 1 + sub_consumed, ["*", *sub_path], sub_schema
    if isinstance(part, int) and schema.get("type") == "array":
        prefix = schema.get("prefixItems")
        if isinstance(prefix, list) and 0 <= part < len(prefix) and isinstance(prefix[part], dict):
            sub_consumed, sub_path, sub_schema = _resolve_loc_schema_inner(
                prefix[part],
                rest,
                root,
                extra_forbidden=extra_forbidden,
            )
            if sub_consumed >= 0:
                return 1 + sub_consumed, [f"[{part}]", *sub_path], sub_schema
        items = schema.get("items")
        if isinstance(items, dict):
            sub_consumed, sub_path, sub_schema = _resolve_loc_schema_inner(
                items,
                rest,
                root,
                extra_forbidden=extra_forbidden,
            )
            if sub_consumed >= 0:
                return 1 + sub_consumed, ["[]", *sub_path], sub_schema
    if extra_forbidden and not _is_extra_forbidden_target(schema, root):
        return -1, [], schema
    return 0, [], schema


def _resolve_loc_schema(
    schema: dict[str, Any],
    loc: tuple[Any, ...],
    root: dict[str, Any],
    *,
    extra_forbidden: bool = False,
) -> tuple[list[str], dict[str, Any]]:
    _, path, resolved_schema = _resolve_loc_schema_inner(
        schema,
        loc,
        root,
        extra_forbidden=extra_forbidden,
    )
    return path, resolved_schema


def model_validation_feedback(error: ValidationError, model: type[BaseModel]) -> ModelActionRejected:
    """按可信 Schema 格式化字段约束，不带原始输入、任意键名或异常消息。"""
    issues = error.errors(include_input=False, include_url=False)
    for issue in issues:
        specific = issue.get("ctx", {}).get("error")
        if isinstance(specific, ModelActionRejected):
            return specific
    root = model.model_json_schema()
    details: list[str] = []
    for issue in issues[:5]:
        loc = tuple(issue["loc"])
        is_extra = issue["type"] == "extra_forbidden"
        # extra_forbidden 的末段为非法输入键名，剥离后定位所属对象并排除非对象/动态字典叶子
        target_loc = loc[:-1] if (is_extra and loc) else loc
        path, schema = _resolve_loc_schema(root, target_loc, root, extra_forbidden=is_extra)
        rule = {
            "missing": "缺少必填字段",
            "extra_forbidden": "包含未定义字段",
            "string_type": "需要字符串",
            "int_type": "需要整数",
            "bool_type": "需要布尔值",
            "dict_type": "需要对象",
            "list_type": "需要数组",
            "literal_error": "不在允许值中",
        }.get(issue["type"], "不符合字段约束")
        # 所有值来自代码中的 Schema；不读取 issue.msg、input 或任意 ctx 文本。
        constraints = {
            key: schema[key]
            for key in (
                "type",
                "enum",
                "const",
                "minimum",
                "maximum",
                "exclusiveMinimum",
                "exclusiveMaximum",
                "minLength",
                "maxLength",
                "minItems",
                "maxItems",
                "pattern",
            )
            if key in schema
        }
        details.append(
            (".".join(path) or "参数对象")
            + "："
            + rule
            + "；"
            + schema.get("description", "")
            + " "
            + render_json(constraints)
        )
    return ModelActionRejected(
        "参数校验未通过：" + "；".join(details),
        "按上述字段说明和当前 Schema 补全或修正参数，移除未定义字段；不要编造缺失事实。",
    )


def load_model_json(raw: str | bytes | bytearray) -> Any:
    """严格读取一层 JSON，内嵌层同样拒绝重复键和非标准数值。"""
    if not isinstance(raw, (str, bytes, bytearray)):
        raise ModelActionRejected(
            "JSON 输入必须是字符串。",
            "提交完整合法的 JSON 字符串，不要传入非文本类型。",
        )

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ModelActionRejected(
                    "JSON 对象包含重复字段。",
                    "每个对象字段只保留一次，重新提交完整 JSON；不要追加第二份同名字段。",
                )
            result[key] = value
        return result

    def invalid(value: str) -> Any:
        raise ModelActionRejected(
            "JSON 包含 NaN 或 Infinity 等非标准数值。",
            "使用有限 JSON 数字；只有 Schema 允许空值时才可使用 null。",
        )

    def finite_float(value: str) -> float:
        number = float(value)
        if not isfinite(number):
            raise ModelActionRejected(
                "JSON 数字超出有限范围。",
                "改用可表示的有限数值，不能使用无穷大或超大指数绕过范围约束。",
            )
        return number

    try:
        return json.loads(
            raw,
            object_pairs_hook=unique,
            parse_constant=invalid,
            parse_float=finite_float,
        )
    except json.JSONDecodeError:
        raise ModelActionRejected(
            "JSON 语法不完整或不合法。",
            "提交完整合法的 JSON，使用双引号，不带 Markdown 围栏、注释或尾随逗号。",
        ) from None


def load_tool_object(raw: str) -> dict[str, Any]:
    """原生工具要求顶层对象；只有对象内部的字段采用 Schema 定向解码。"""
    if isinstance(raw, str):
        value = load_model_json(raw)
        if isinstance(value, dict):
            return value
    raise ModelActionRejected(
        "工具参数顶层必须是 JSON 对象。",
        "直接提交参数对象，去掉包裹整个对象的字符串引号。",
    )


def normalize_model_json(
    value: Any,
    schema: dict[str, Any],
    *,
    root: dict[str, Any] | None = None,
    depth: int = 0,
) -> Any:
    """仅对期望对象/数组的字段解码；字符串及无类型字段原样保留。

    union 允许字符串时优先保留文本；调用方可依据业务判别字段缩小 Schema。
    返回新容器，不改写原始响应或私有审计。最终合法性仍由原校验器负责。
    """
    if depth > 64:
        raise ModelActionRejected(
            "JSON 嵌套过深。",
            "简化参数层级，按 Schema 提交必要结构，较长内容分次处理。",
        )
    root = schema if root is None else root
    if "$ref" in schema:
        ref = schema["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/"):
            raise ValueError("模型 JSON Schema 仅支持本地引用")
        resolved = root
        for part in ref[2:].split("/"):
            resolved = resolved[part.replace("~1", "/").replace("~0", "~")]
        return normalize_model_json(value, resolved, root=root, depth=depth + 1)
    branches = schema.get("anyOf", schema.get("oneOf"))
    if branches:
        def resolve_ref(ref: str) -> dict[str, Any]:
            if not ref.startswith("#/"):
                raise ValueError("模型 JSON Schema 仅支持本地引用")
            target: Any = root
            for part in ref[2:].split("/"):
                target = target[part.replace("~1", "/").replace("~0", "~")]
            if not isinstance(target, dict):
                raise ValueError("模型 JSON Schema 引用目标必须是对象")
            return target

        # 递归展开链式引用与嵌套联合分支以判断允许的 JSON 类型（含环检测）；不猜测字符串是否意在提交对象。
        def allowed_types(
            node: dict[str, Any],
            seen_refs: frozenset[str] = frozenset(),
            seen_ids: frozenset[int] = frozenset(),
        ) -> set[str | None]:
            if id(node) in seen_ids:
                return set()
            next_ids = seen_ids | {id(node)}
            next_refs = seen_refs
            current = node
            while "$ref" in current:
                ref = current["$ref"]
                if not isinstance(ref, str) or not ref.startswith("#/"):
                    raise ValueError("模型 JSON Schema 仅支持本地引用")
                if ref in next_refs:
                    return set()
                next_refs = next_refs | {ref}
                target = resolve_ref(ref)
                if id(target) in next_ids:
                    return set()
                next_ids = next_ids | {id(target)}
                current = target
            nested = current.get("anyOf", current.get("oneOf"))
            if isinstance(nested, list):
                collected: set[str | None] = set()
                for sub in nested:
                    if isinstance(sub, dict):
                        collected.update(allowed_types(sub, next_refs, next_ids))
                return collected
            node_type = current.get("type")
            if isinstance(node_type, list):
                return {item if isinstance(item, str) else None for item in node_type} or {None}
            if isinstance(node_type, str):
                return {node_type}
            return {None}

        branch_type_sets = [
            allowed_types(b) if isinstance(b, dict) else set()
            for b in branches
        ]
        if isinstance(value, str) and any(
            None in types or "string" in types for types in branch_type_sets
        ):
            return value
        if isinstance(value, str) and any(
            "object" in types or "array" in types for types in branch_type_sets
        ):
            decoded = load_model_json(value)
            return normalize_model_json(decoded, schema, root=root, depth=depth + 1)

        discriminator = schema.get("discriminator")
        if isinstance(value, dict) and isinstance(discriminator, dict):
            prop_name = discriminator.get("propertyName")
            if isinstance(prop_name, str) and prop_name in value:
                disc_val = value.get(prop_name)
                mapping = discriminator.get("mapping")
                mapping_key: str | None = None
                if isinstance(disc_val, str):
                    mapping_key = disc_val
                elif isinstance(disc_val, bool):
                    mapping_key = "true" if disc_val else "false"
                elif isinstance(disc_val, int):
                    mapping_key = str(int(disc_val))
                if (
                    mapping_key is not None
                    and isinstance(mapping, dict)
                    and isinstance(mapping.get(mapping_key), str)
                ):
                    return normalize_model_json(
                        value,
                        resolve_ref(mapping[mapping_key]),
                        root=root,
                        depth=depth + 1,
                    )
                disc_matches: list[dict[str, Any]] = []
                for raw_branch in branches:
                    if not isinstance(raw_branch, dict):
                        continue
                    branch = _deref_schema(raw_branch, root)
                    prop_raw = branch.get("properties", {}).get(prop_name)
                    if not isinstance(prop_raw, dict):
                        continue
                    prop_schema = _deref_schema(prop_raw, root)
                    matched = False
                    if "const" in prop_schema:
                        matched = _disc_scalar_equal(prop_schema["const"], disc_val)
                    elif isinstance(prop_schema.get("enum"), list):
                        matched = any(
                            _disc_scalar_equal(item, disc_val)
                            for item in prop_schema["enum"]
                        )
                    if matched:
                        disc_matches.append(branch)
                if len(disc_matches) == 1:
                    return normalize_model_json(value, disc_matches[0], root=root, depth=depth + 1)

        expected = "object" if isinstance(value, dict) else "array" if isinstance(value, list) else None
        candidates = [
            b for b, types in zip(branches, branch_type_sets) if expected and expected in types
        ]
        if len(candidates) == 1:
            return normalize_model_json(value, candidates[0], root=root, depth=depth + 1)
        # 多个对象分支只在产生一致结果时采用转换，避免擅自选中错误分支。
        if candidates:
            results = [normalize_model_json(value, b, root=root, depth=depth + 1) for b in candidates]
            if all(result == results[0] for result in results):
                return results[0]
        return value
    expected = schema.get("type")
    if isinstance(value, str) and expected in ("object", "array"):
        return normalize_model_json(load_model_json(value), schema, root=root, depth=depth + 1)
    if isinstance(value, dict) and expected == "object":
        properties = schema.get("properties", {})
        additional = schema.get("additionalProperties", {})
        return {
            key: normalize_model_json(
                item,
                properties.get(key, additional) if isinstance(properties.get(key, additional), dict) else {},
                root=root,
                depth=depth + 1,
            )
            for key, item in value.items()
        }
    if isinstance(value, list) and expected == "array":
        prefix = schema.get("prefixItems", [])
        return [
            normalize_model_json(
                item,
                prefix[index] if index < len(prefix) else schema.get("items", {}),
                root=root,
                depth=depth + 1,
            )
            for index, item in enumerate(value)
        ]
    return value


def validate_model_payload(model: type[Model], payload: Any, **kwargs: Any) -> Model:
    """用于工具参数：兼容传输后继续执行原 Pydantic Python 校验。"""
    return model.model_validate(normalize_model_json(payload, model.model_json_schema()), **kwargs)


def validate_model_json(model: type[Model], raw: str, **kwargs: Any) -> Model:
    """用于强制 JSON 输出：保留原有 JSON 模式（如严格 tuple/date）的语义。"""
    payload = normalize_model_json(load_model_json(raw), model.model_json_schema())
    return model.model_validate_json(json.dumps(payload, ensure_ascii=False, allow_nan=False), **kwargs)


def render_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
