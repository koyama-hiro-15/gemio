from enum import Enum
import json
from pathlib import Path
from typing import Any, Literal, Optional, Sequence

from examples.tools.tavily_search import TOOLSET as TAVILY_TOOLSET
from gemio.core.skills.loader import SkillSpec
from gemio.core.skills.manager import SkillManager
from gemio.core.tools import (
    DynamicToolsetProvider,
    ToolRegistry,
    callable_to_openai_tool_schema,
    callables_to_openai_tools,
    get_builtin_toolset,
)
from gemio.project.base import Project
from gemio.project.developer import DeveloperProject


class _CustomObj:
    pass


class _ColorEnum(Enum):
    RED = "red"
    BLUE = "blue"


def test_primitive_and_collection_and_union_schema_mapping():
    """基本型・コレクション・Literal・Optional・Union・フォールバック型が正しく JSON Schema 変換されること"""

    def sample_tool(
        text: str,
        path_val: Path,
        count: int,
        ratio: float,
        flag: bool,
        tags: list[str],
        seq_nums: Sequence[int],
        raw_list: list,
        mapping: dict[str, int],
        raw_dict: dict,
        mode: Literal["fast", "accurate"] = "fast",
        level: Literal[1, 2, 3] = 1,
        opt_note: str | None = None,
        opt_legacy: Optional[list[str]] = None,
        path_or_str: str | Path = ".",
        int_or_str: int | str = 0,
        color: _ColorEnum = _ColorEnum.RED,
        untyped=None,
        any_val: Any = None,
        custom_val: _CustomObj | None = None,
        *args: str,
        **kwargs: Any,
    ) -> str:
        """
        サンプルツールの概要説明です。
        複数行にわたる説明文も抽出されます。

        Args:
            text: 必須の文字列引数。
            path_val: パス引数。
            count: 件数。
            ratio: 比率。
            flag: 真偽値フラグ。
            tags: タグ一覧。
            opt_note: 任意メモ。
                      2行目にインデント継続された説明。
        Returns:
            結果文字列。
        """
        return "ok"

    schema = callable_to_openai_tool_schema(sample_tool)
    assert schema["type"] == "function"
    fn = schema["function"]
    assert fn["name"] == "sample_tool"
    assert "サンプルツールの概要説明です。" in fn["description"]
    assert "複数行にわたる説明文も抽出されます。" in fn["description"]

    params = fn["parameters"]
    assert params["type"] == "object"
    props = params["properties"]

    assert "*args" not in props
    assert "args" not in props
    assert "kwargs" not in props

    assert props["text"] == {"type": "string", "description": "必須の文字列引数。"}
    assert props["path_val"] == {"type": "string", "description": "パス引数。"}
    assert props["count"] == {"type": "integer", "description": "件数。"}
    assert props["ratio"] == {"type": "number", "description": "比率。"}
    assert props["flag"] == {"type": "boolean", "description": "真偽値フラグ。"}
    assert props["tags"] == {
        "type": "array",
        "items": {"type": "string"},
        "description": "タグ一覧。",
    }
    assert props["seq_nums"] == {"type": "array", "items": {"type": "integer"}}
    assert props["raw_list"] == {"type": "array"}
    assert props["mapping"] == {"type": "object", "additionalProperties": {"type": "integer"}}
    assert props["raw_dict"] == {"type": "object"}
    assert props["mode"] == {"type": "string", "enum": ["fast", "accurate"]}
    assert props["level"] == {"type": "integer", "enum": [1, 2, 3]}
    assert props["opt_note"] == {
        "type": "string",
        "description": "任意メモ。 2行目にインデント継続された説明。",
    }
    assert props["opt_legacy"] == {"type": "array", "items": {"type": "string"}}
    assert props["path_or_str"] == {"type": "string"}
    assert props["int_or_str"] == {"anyOf": [{"type": "integer"}, {"type": "string"}]}
    assert props["color"] == {"type": "string", "enum": ["red", "blue"]}
    assert props["untyped"] == {"type": "string"}
    assert props["any_val"] == {"type": "string"}
    assert props["custom_val"] == {"type": "string"}

    assert params["required"] == [
        "text",
        "path_val",
        "count",
        "ratio",
        "flag",
        "tags",
        "seq_nums",
        "raw_list",
        "mapping",
        "raw_dict",
    ]
    json.dumps(schema)


def test_zero_arg_function_and_string_annotations():
    """引数なし関数および文字列型アノテーションが安全に変換されること"""

    def ping() -> str:
        """
        疎通確認用ツール。
        Args:
            なし
        Returns:
            "pong"
        """
        return "pong"

    def forward_ref_fn(items: "list[str] | None" = None, limit: "int" = 5) -> str:
        return "ok"

    ping_schema = callable_to_openai_tool_schema(ping)
    assert ping_schema["function"]["name"] == "ping"
    assert ping_schema["function"]["description"] == "疎通確認用ツール。"
    assert ping_schema["function"]["parameters"] == {
        "type": "object",
        "properties": {},
        "required": [],
    }

    fwd_schema = callable_to_openai_tool_schema(forward_ref_fn)
    fwd_params = fwd_schema["function"]["parameters"]
    assert fwd_params["properties"]["items"] == {"type": "array", "items": {"type": "string"}}
    assert fwd_params["properties"]["limit"] == {"type": "integer"}
    assert fwd_params["required"] == []


def test_all_real_gemio_tools_convert_cleanly(tmp_path, monkeypatch):
    """
    Gemio 内の全実ツール（builtin / Project / DeveloperProject / DynamicToolsetProvider /
    SkillManager / Tavily 拡張ツール）が例外なく OpenAI JSON Schema へ変換できること
    """
    builtin_funcs = [spec.func for spec in get_builtin_toolset().tools]

    proj = Project(tmp_path)
    project_funcs = proj.agent_tools()

    monkeypatch.setattr(DeveloperProject, "_verify_and_setup_sandbox", lambda self: None)
    dev_proj = DeveloperProject(tmp_path, container_name="dummy_dev")
    dev_funcs = dev_proj.agent_tools()

    registry = ToolRegistry()
    registry.register_toolset(get_builtin_toolset())
    for ts in dev_proj.agent_toolsets():
        registry.register_toolset(ts)
    registry.register_toolset(TAVILY_TOOLSET)

    dyn_provider = DynamicToolsetProvider(registry=registry)
    dyn_funcs = dyn_provider.get_active_tools()

    skill_mgr = SkillManager(
        skills=[SkillSpec(name="demo", description="demo skill")]
    )
    skill_funcs = skill_mgr.get_meta_tools()

    tavily_funcs = [spec.func for spec in TAVILY_TOOLSET.tools]

    all_groups = [
        builtin_funcs,
        project_funcs,
        dev_funcs,
        dyn_funcs,
        skill_funcs,
        tavily_funcs,
    ]
    for group in all_groups:
        schemas = callables_to_openai_tools(group)
        assert len(schemas) == len(group)
        for item in schemas:
            assert item["type"] == "function"
            fn = item["function"]
            assert isinstance(fn["name"], str) and fn["name"]
            assert isinstance(fn["description"], str) and fn["description"]
            params = fn["parameters"]
            assert params["type"] == "object"
            assert isinstance(params["properties"], dict)
            assert isinstance(params["required"], list)
            json.dumps(item)

    # 代表的な実ツールのスキーマ詳細をスポット検証
    by_name = {
        s["function"]["name"]: s["function"]
        for s in callables_to_openai_tools(dev_funcs + dyn_funcs + tavily_funcs)
    }
    assert by_name["get_structure"]["parameters"]["required"] == []
    assert by_name["get_structure"]["parameters"]["properties"]["max_depth"]["type"] == "integer"
    assert by_name["get_structure"]["parameters"]["properties"]["include_dirs"]["type"] == "boolean"

    assert by_name["ask_user"]["parameters"]["required"] == ["question"]
    assert by_name["ask_user"]["parameters"]["properties"]["options"]["type"] == "array"
    assert "その他" in by_name["ask_user"]["parameters"]["properties"]["options"]["description"]

    assert by_name["run_sandbox_command"]["parameters"]["required"] == ["command"]
    assert by_name["request_tools"]["parameters"]["properties"]["toolsets"] == {
        "type": "array",
        "items": {"type": "string"},
        "description": by_name["request_tools"]["parameters"]["properties"]["toolsets"]["description"],
    }
    assert by_name["tavily_extract"]["parameters"]["required"] == ["urls"]
    assert by_name["tavily_extract"]["parameters"]["properties"]["urls"]["items"] == {"type": "string"}
