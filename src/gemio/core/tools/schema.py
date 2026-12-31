"""
Python 関数（Callable）から OpenAI Chat Completions API 互換のツール定義（JSON Schema）へ変換するモジュール。
外部 SDK に一切依存せず、Python 標準ライブラリのみで実装されています。
"""

from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Mapping,
    MutableMapping,
    MutableSequence,
    Sequence,
)
import copy
from dataclasses import dataclass
from enum import Enum
import inspect
from pathlib import Path, PurePath
import re
import types
from typing import Annotated, Any, Literal, Union, get_args, get_origin, get_type_hints

_SECTION_HEADER_RE = re.compile(
    r"^(Args|Arguments|Params|Parameters|Returns|Return|Raises|Yields|Yield|"
    r"Note|Notes|Example|Examples|Attributes|Warning|Warnings|See Also)\s*:\s*$",
    re.IGNORECASE,
)
_ARG_ENTRY_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*)(?:\s*\([^)]*\))?\s*:\s*(.*)$"
)


def _deduplicate_schemas(schemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """順序を保持したまま重複する JSON Schema 辞書を除外します。"""
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for schema in schemas:
        key = repr(sorted(schema.items()))
        if key not in seen:
            seen.add(key)
            unique.append(schema)
    return unique


def _infer_literal_schema(values: tuple[Any, ...]) -> dict[str, Any]:
    """Literal / Enum 値群から JSON Schema の type および enum を推論します。"""
    enum_values = list(values)
    if not enum_values:
        return {"type": "string"}

    non_none = [v for v in enum_values if v is not None]
    schema: dict[str, Any] = {"enum": enum_values}
    if not non_none:
        return schema

    if all(isinstance(v, bool) for v in non_none):
        schema["type"] = "boolean"
    elif all(isinstance(v, int) and not isinstance(v, bool) for v in non_none):
        schema["type"] = "integer"
    elif all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in non_none):
        schema["type"] = "number"
    elif all(isinstance(v, str) for v in non_none):
        schema["type"] = "string"
    return schema


def _split_top_level(text: str, sep: str) -> list[str]:
    """括弧 `[...]` のネストを考慮しつつトップレベルの区切り文字で分割します。"""
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(text):
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        elif ch == sep and depth == 0:
            parts.append(text[start:idx].strip())
            start = idx + 1
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _string_annotation_to_schema(raw_ann: str) -> dict[str, Any]:
    """文字列型アノテーション（from __future__ import annotations 等）を安全に JSON Schema へ変換します。"""
    text = raw_ann.strip()
    if not text:
        return {"type": "string"}

    union_parts = _split_top_level(text, "|")
    if len(union_parts) > 1:
        non_none = [p for p in union_parts if p not in ("None", "NoneType")]
        if not non_none:
            return {"type": "string"}
        if len(non_none) == 1:
            return _string_annotation_to_schema(non_none[0])
        sub_schemas = _deduplicate_schemas(
            [_string_annotation_to_schema(p) for p in non_none]
        )
        return sub_schemas[0] if len(sub_schemas) == 1 else {"anyOf": sub_schemas}

    if text.startswith("Optional[") and text.endswith("]"):
        return _string_annotation_to_schema(text[len("Optional[") : -1])

    if text.startswith("Annotated[") and text.endswith("]"):
        inner_parts = _split_top_level(text[len("Annotated[") : -1], ",")
        if inner_parts:
            return _string_annotation_to_schema(inner_parts[0])

    for prefix in ("list[", "List[", "Sequence[", "set[", "Set["):
        if text.startswith(prefix) and text.endswith("]"):
            inner = text[len(prefix) : -1].strip()
            return {"type": "array", "items": _string_annotation_to_schema(inner)}

    for prefix in ("dict[", "Dict[", "Mapping["):
        if text.startswith(prefix) and text.endswith("]"):
            inner_parts = _split_top_level(text[len(prefix) : -1], ",")
            if len(inner_parts) == 2 and inner_parts[1] not in ("Any", "typing.Any"):
                return {
                    "type": "object",
                    "additionalProperties": _string_annotation_to_schema(inner_parts[1]),
                }
            return {"type": "object"}

    simple_map: dict[str, dict[str, Any]] = {
        "str": {"type": "string"},
        "Path": {"type": "string"},
        "pathlib.Path": {"type": "string"},
        "PurePath": {"type": "string"},
        "int": {"type": "integer"},
        "float": {"type": "number"},
        "bool": {"type": "boolean"},
        "list": {"type": "array"},
        "List": {"type": "array"},
        "Sequence": {"type": "array"},
        "set": {"type": "array"},
        "tuple": {"type": "array"},
        "dict": {"type": "object"},
        "Dict": {"type": "object"},
        "Mapping": {"type": "object"},
        "Any": {"type": "string"},
        "typing.Any": {"type": "string"},
    }
    return dict(simple_map.get(text, {"type": "string"}))


def _annotation_to_json_schema(annotation: Any) -> dict[str, Any]:
    """Python の型アノテーションを OpenAI 互換の JSON Schema 辞書へ変換します。"""
    if annotation is inspect.Parameter.empty or annotation is Any:
        return {"type": "string"}

    if isinstance(annotation, str):
        return _string_annotation_to_schema(annotation)

    origin = get_origin(annotation)
    args = get_args(annotation)

    # Annotated[T, ...]
    if origin is Annotated and args:
        return _annotation_to_json_schema(args[0])

    # Union / Optional / T1 | T2
    if origin is Union or origin is types.UnionType:
        non_none = [arg for arg in args if arg is not type(None)]
        if not non_none:
            return {"type": "string"}
        if len(non_none) == 1:
            return _annotation_to_json_schema(non_none[0])
        sub_schemas = _deduplicate_schemas(
            [_annotation_to_json_schema(arg) for arg in non_none]
        )
        if len(sub_schemas) == 1:
            return sub_schemas[0]
        return {"anyOf": sub_schemas}

    # Literal[...]
    if origin is Literal:
        return _infer_literal_schema(args)

    # bool は int のサブクラスであるため必ず先に判定する
    if annotation is bool:
        return {"type": "boolean"}
    if annotation is int:
        return {"type": "integer"}
    if annotation is float:
        return {"type": "number"}
    if annotation is str:
        return {"type": "string"}

    if isinstance(annotation, type):
        if issubclass(annotation, PurePath):
            return {"type": "string"}
        if issubclass(annotation, Enum):
            return _infer_literal_schema(tuple(member.value for member in annotation))

    # list / Sequence / set / tuple 等の配列系
    sequence_origins = (
        list,
        set,
        frozenset,
        Sequence,
        MutableSequence,
        Iterable,
        Collection,
    )
    if annotation in sequence_origins or annotation is tuple:
        return {"type": "array"}

    if origin in sequence_origins:
        if args and args[0] is not Any:
            return {"type": "array", "items": _annotation_to_json_schema(args[0])}
        return {"type": "array"}

    if origin is tuple:
        if not args or (len(args) == 1 and args[0] == ()):
            return {"type": "array"}
        if len(args) == 2 and args[1] is Ellipsis:
            if args[0] is Any:
                return {"type": "array"}
            return {"type": "array", "items": _annotation_to_json_schema(args[0])}
        item_schemas = _deduplicate_schemas(
            [_annotation_to_json_schema(arg) for arg in args]
        )
        if len(item_schemas) == 1:
            return {"type": "array", "items": item_schemas[0]}
        return {"type": "array", "items": {"anyOf": item_schemas}}

    # dict / Mapping 等のオブジェクト系
    dict_origins = (dict, Mapping, MutableMapping)
    if annotation in dict_origins:
        return {"type": "object"}

    if origin in dict_origins:
        if len(args) == 2 and args[1] not in (Any, inspect.Parameter.empty):
            return {
                "type": "object",
                "additionalProperties": _annotation_to_json_schema(args[1]),
            }
        return {"type": "object"}

    # 未対応型は例外にせず安全に string へフォールバック
    return {"type": "string"}


def _parse_google_docstring(func: Callable[..., Any]) -> tuple[str, dict[str, str]]:
    """
    Google スタイルの Docstring から関数全体の概要説明と、
    `Args:` セクション内の各パラメータ説明を抽出します。
    """
    raw_doc = inspect.getdoc(func) or ""
    if not raw_doc:
        return "", {}

    lines = raw_doc.splitlines()
    summary_lines: list[str] = []
    arg_descriptions: dict[str, str] = {}

    in_args_section = False
    passed_first_section = False
    args_base_indent: int | None = None
    current_arg_name: str | None = None
    current_arg_parts: list[str] = []

    def flush_current_arg() -> None:
        nonlocal current_arg_name, current_arg_parts
        if current_arg_name is not None:
            joined = " ".join(part for part in current_arg_parts if part).strip()
            if joined:
                arg_descriptions[current_arg_name] = joined
        current_arg_name = None
        current_arg_parts = []

    for line in lines:
        stripped = line.strip()

        if _SECTION_HEADER_RE.match(stripped):
            passed_first_section = True
            header_name = stripped.rstrip(":").strip().lower()
            if header_name in ("args", "arguments", "params", "parameters"):
                in_args_section = True
                args_base_indent = None
                flush_current_arg()
            else:
                if in_args_section:
                    flush_current_arg()
                in_args_section = False
            continue

        if not passed_first_section:
            summary_lines.append(stripped)
            continue

        if not in_args_section:
            continue

        if not stripped:
            continue

        indent = len(line) - len(line.lstrip())
        entry_match = _ARG_ENTRY_RE.match(stripped)

        if entry_match and (args_base_indent is None or indent <= args_base_indent):
            flush_current_arg()
            args_base_indent = indent
            current_arg_name = entry_match.group(1)
            first_desc = entry_match.group(2).strip()
            current_arg_parts = [first_desc] if first_desc else []
        elif current_arg_name is not None:
            current_arg_parts.append(stripped)

    if in_args_section:
        flush_current_arg()

    # 概要文の先頭・末尾の空行をトリム
    while summary_lines and not summary_lines[0]:
        summary_lines.pop(0)
    while summary_lines and not summary_lines[-1]:
        summary_lines.pop()

    description = "\n".join(summary_lines).strip()
    return description, arg_descriptions


_EXPLICIT_TOOL_SCHEMA_ATTR = "_gemio_explicit_tool_schema"


@dataclass(frozen=True)
class ExplicitToolSchema:
    """
    Python シグネチャに依存せず明示的な JSON Schema を持つツール宣言メタデータ。
    MCP ツール等の動的生成ラッパー関数へ属性として付与して使用します。
    """

    name: str
    description: str
    parameters_json_schema: dict[str, Any]


def normalize_tool_input_schema(raw_schema: Any) -> dict[str, Any]:
    """
    任意の入力スキーマを OpenAI / Gemini 互換のオブジェクト JSON Schema へ安全に正規化します。

    元辞書は変更せずディープコピーを返却し、`type` が欠落している場合は `"object"` を補完、
    `type == "object"` かつ `properties` が欠落または辞書以外の場合は `{}` を補完します。
    `dict` 以外が渡された場合は `{"type": "object", "properties": {}}` へフォールバックします。
    """
    if not isinstance(raw_schema, dict):
        return {"type": "object", "properties": {}}

    normalized = copy.deepcopy(raw_schema)
    raw_type = normalized.get("type")
    if not isinstance(raw_type, str) or not raw_type.strip():
        normalized["type"] = "object"
    if normalized.get("type") == "object" and not isinstance(
        normalized.get("properties"), dict
    ):
        normalized["properties"] = {}
    return normalized


def attach_explicit_tool_schema(
    func: Callable[..., Any],
    *,
    name: str,
    description: str,
    parameters_json_schema: Any,
) -> Callable[..., Any]:
    """
    ラッパー関数へ明示的 JSON Schema メタデータを専用属性として安全に付与し、`func` を返します。
    `parameters_json_schema` は `normalize_tool_input_schema()` で正規化したコピーを保持します。
    """
    schema = ExplicitToolSchema(
        name=name,
        description=description,
        parameters_json_schema=normalize_tool_input_schema(parameters_json_schema),
    )
    try:
        setattr(func, _EXPLICIT_TOOL_SCHEMA_ATTR, schema)
    except (AttributeError, TypeError) as err:
        raise TypeError(
            "明示的ツールスキーマを付与できない callable です。"
        ) from err
    return func


def get_explicit_tool_schema(func: Any) -> ExplicitToolSchema | None:
    """関数へ付与された明示的 JSON Schema メタデータを取得します（未付与時は None）。"""
    schema = getattr(func, _EXPLICIT_TOOL_SCHEMA_ATTR, None)
    if isinstance(schema, ExplicitToolSchema):
        return schema
    return None


def callable_to_openai_tool_schema(func: Callable[..., Any]) -> dict[str, Any]:
    """
    単一の Python 関数（またはバインドメソッド）を OpenAI Chat Completions API の
    `tools` パラメータ形式（`{"type": "function", "function": {...}}`）へ変換します。

    `get_explicit_tool_schema(func)` が存在する場合は `inspect.signature()` をスキップし、
    明示的 JSON Schema をそのまま採用します（返却辞書はディープコピーで元スキーマを汚染しません）。
    """
    explicit_schema = get_explicit_tool_schema(func)
    if explicit_schema is not None:
        return {
            "type": "function",
            "function": {
                "name": explicit_schema.name,
                "description": explicit_schema.description
                or f"{explicit_schema.name} tool",
                "parameters": copy.deepcopy(explicit_schema.parameters_json_schema),
            },
        }

    func_name = getattr(func, "__name__", "").strip()
    if not func_name:
        raise ValueError("ツール関数には有効な __name__ 属性が必要です。")

    sig = inspect.signature(func)
    try:
        type_hints = get_type_hints(func)
    except Exception:
        type_hints = {}

    description, arg_descriptions = _parse_google_docstring(func)
    if not description:
        description = f"{func_name} tool"

    properties: dict[str, dict[str, Any]] = {}
    required: list[str] = []

    for param_name, param in sig.parameters.items():
        if param.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue

        annotation = type_hints.get(param_name, param.annotation)
        prop_schema = _annotation_to_json_schema(annotation)
        arg_desc = arg_descriptions.get(param_name)
        if arg_desc:
            prop_schema["description"] = arg_desc

        properties[param_name] = prop_schema
        if param.default is inspect.Parameter.empty:
            required.append(param_name)

    return {
        "type": "function",
        "function": {
            "name": func_name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


def callables_to_openai_tools(
    funcs: Sequence[Callable[..., Any]],
) -> list[dict[str, Any]]:
    """複数の Python 関数を OpenAI Chat Completions API 互換の `tools` リストへ変換します。"""
    return [callable_to_openai_tool_schema(func) for func in funcs]


__all__ = [
    "ExplicitToolSchema",
    "attach_explicit_tool_schema",
    "callable_to_openai_tool_schema",
    "callables_to_openai_tools",
    "get_explicit_tool_schema",
    "normalize_tool_input_schema",
]
