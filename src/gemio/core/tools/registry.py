"""
ツール仕様（ToolSpec）・ツールセット（Toolset）・レジストリ（ToolRegistry）および
ツール提供プロバイダ（ToolProvider / StaticToolProvider）定義モジュール。
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
import inspect
import re
import threading
from typing import Any, Callable, Literal

from gemio.core.exceptions import AgentExecutionAborted
from gemio.core.models import AgentLogCategory, get_now_time_text
from gemio.core.tools.context import (
    ToolRuntimeContext,
    bind_tool_context,
    dispatch_tool_log,
    get_current_tool_context,
    reset_tool_context,
)
from gemio.core.tools.guard import ToolExecutionGuard
from gemio.core.tools.policy import ApprovalRequirement, ToolPolicy
from gemio.core.tools.schema import get_explicit_tool_schema

TrustOrigin = Literal["builtin", "user_global", "project_local", "mcp"]

#: ツール実行エラーの概要メッセージに含める最大文字数（巨大な例外メッセージのトークン肥大を防止）。
TOOL_ERROR_DETAIL_MAX_CHARS = 300

#: シグネチャ仕様表示で1行あたりに許容するパラメータ行数上限。
MAX_SIGNATURE_PARAM_LINES = 32

#: シグネチャ仕様表示およびエラー概要で単一値として許容する最大文字数。
PARAM_DETAIL_MAX_CHARS = 60

# エラーメッセージ内に現れ得るホストOS絶対パス（Windows ドライブレター形式は1階層以上、
# POSIX 形式は2階層以上）にマッチし、物理パス漏洩を防ぐための秘匿化パターン。
_ABSOLUTE_PATH_IN_ERROR_PATTERN = re.compile(
    r"(?:[A-Za-z]:(?:[\\/][^\s\\/]+)+|(?:[\\/][^\s\\/]+){2,})"
)


def _safe_detail_line(text: Any, *, max_chars: int = TOOL_ERROR_DETAIL_MAX_CHARS) -> str:
    """例外メッセージ等を空白正規化＋長さ上限付きの安全な1行テキストへ整形します。"""
    cleaned = " ".join(str(text).split())
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars] + "...(省略)"
    return cleaned


def _truncate_param_detail(text: str, *, limit: int = PARAM_DETAIL_MAX_CHARS) -> str:
    """シグネチャ仕様表示向けの単一値（型注釈・既定値 repr）を短いプレフィックスへ省略します。"""
    if len(text) <= limit:
        return text
    return text[:limit] + "...(省略)"


def _extract_required_arg_names(raw_required: Any) -> list[str]:
    """JSON Schema の `required` から文字列の必須引数名リストを安全に抽出します。"""
    if isinstance(raw_required, (str, bytes, bytearray)):
        return []
    if isinstance(raw_required, (Sequence, set, frozenset)):
        return [item for item in raw_required if isinstance(item, str)]
    return []


def _summarize_json_schema_type(prop_schema: Any) -> str:
    """JSON Schema のプロパティ定義から AI 向けの短い型表現を生成します。"""
    if not isinstance(prop_schema, dict):
        return "any"

    raw_type = prop_schema.get("type")
    if isinstance(raw_type, list):
        type_names = [str(item) for item in raw_type if isinstance(item, str)]
        type_text = " | ".join(type_names) if type_names else "any"
    elif isinstance(raw_type, str) and raw_type.strip():
        type_text = raw_type.strip()
    elif isinstance(prop_schema.get("anyOf"), list) or isinstance(
        prop_schema.get("oneOf"), list
    ):
        branches = prop_schema.get("anyOf")
        if not isinstance(branches, list):
            branches = prop_schema.get("oneOf")
        branch_types = [_summarize_json_schema_type(branch) for branch in branches]
        type_text = " | ".join(branch_types) if branch_types else "any"
    elif isinstance(prop_schema.get("enum"), list):
        type_text = "enum"
    else:
        type_text = "any"

    if raw_type == "array" and isinstance(prop_schema.get("items"), dict):
        item_type = _summarize_json_schema_type(prop_schema["items"])
        type_text = f"array[{item_type}]"
    return type_text


def _describe_explicit_tool_schema_signature(
    parameters_json_schema: dict[str, Any],
) -> str:
    """明示的 JSON Schema から AI 向けの「受け付ける引数仕様」説明行一覧を構築します。"""
    raw_properties = parameters_json_schema.get("properties")
    properties = raw_properties if isinstance(raw_properties, dict) else {}
    required_names = set(
        _extract_required_arg_names(parameters_json_schema.get("required"))
    )
    additional_properties = parameters_json_schema.get("additionalProperties")

    lines: list[str] = []
    prop_items = list(properties.items())
    if prop_items:
        for idx, (prop_name, prop_schema) in enumerate(prop_items):
            if idx >= MAX_SIGNATURE_PARAM_LINES:
                lines.append(f"  - ほか {len(prop_items) - idx} 個のパラメータ（省略）")
                break
            type_text = _truncate_param_detail(
                _summarize_json_schema_type(prop_schema)
            )
            requirement = "必須" if prop_name in required_names else "任意"
            lines.append(f"  - {prop_name}: {type_text}（{requirement}）")

        if additional_properties is False:
            lines.append("  - 上記以外の追加キー引数は受け付けません")
        elif additional_properties is True or isinstance(additional_properties, dict):
            lines.append("  - 上記以外の追加キー引数も受け付けます")
    else:
        if additional_properties is True or isinstance(additional_properties, dict):
            lines.append("  - 任意の追加キー引数を受け付けます")
        else:
            lines.append("  (引数なし: 空の引数辞書 `{}` で呼び出してください)")

    return "\n".join(lines)


def describe_callable_signature(func: Callable) -> str:
    """
    ツール関数のシグネチャから AI へ提示する「受け付ける引数仕様」説明行的な一覧を構築します。

    明示的 JSON Schema（`get_explicit_tool_schema(func)`）が付与されている場合は
    `parameters_json_schema` の `properties` / `required` / `additionalProperties` から
    説明行を生成し、通常の Python 関数の場合は `inspect.signature()` を使用します。

    Returns:
        `- <名前>: <型注釈>（必須 / 任意・既定値=...）` 各行からなる文字列。
        シグネチャ取得が困難な特殊 callable の場合は取得不可を示す案内文字列を返します。
    """
    explicit_schema = get_explicit_tool_schema(func)
    if explicit_schema is not None:
        return _describe_explicit_tool_schema_signature(
            explicit_schema.parameters_json_schema
        )

    try:
        sig = inspect.signature(func)
    except (TypeError, ValueError):
        return "  (このツールはシグネチャを自動解析できないため引数仕様を表示できません)"

    params = list(sig.parameters.values())
    if not params:
        return "  (引数なし: 空の引数辞書 `{}` で呼び出してください)"

    lines: list[str] = []
    for idx, param in enumerate(params):
        if idx >= MAX_SIGNATURE_PARAM_LINES:
            lines.append(f"  - ほか {len(params) - idx} 個のパラメータ（省略）")
            break

        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            lines.append(f"  - *{param.name}: 可変個の位置引数を受け付けます（任意）")
            continue
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            lines.append(f"  - **{param.name}: 任意のキーワード引数を受け付けます")
            continue

        annotation = ""
        if param.annotation is not inspect.Parameter.empty:
            ann_obj = param.annotation
            ann_name = getattr(ann_obj, "__name__", None)
            annotation = f": {_truncate_param_detail(str(ann_name or ann_obj))}"

        if param.default is inspect.Parameter.empty:
            lines.append(f"  - {param.name}{annotation}（必須）")
        else:
            default_text = _truncate_param_detail(repr(param.default))
            lines.append(f"  - {param.name}{annotation}（任意・既定値={default_text}）")

    return "\n".join(lines)


def _validate_explicit_tool_call_arguments(
    tool_name: str,
    target_fn: Callable,
    parameters_json_schema: dict[str, Any],
    call_args: dict[str, Any],
) -> str | None:
    """明示的 JSON Schema に基づく軽量な引数事前検証を実行します。"""
    reasons: list[str] = []

    required_names = _extract_required_arg_names(
        parameters_json_schema.get("required")
    )
    missing_names = [name for name in required_names if name not in call_args]
    if missing_names:
        missing_text = ", ".join(f"'{name}'" for name in missing_names)
        reasons.append(f"必須引数が欠落しています: {missing_text}")

    raw_properties = parameters_json_schema.get("properties")
    properties = raw_properties if isinstance(raw_properties, dict) else {}
    if (
        parameters_json_schema.get("additionalProperties") is False
        and isinstance(raw_properties, dict)
    ):
        unknown_names = [str(key) for key in call_args if key not in properties]
        if unknown_names:
            unknown_text = ", ".join(f"'{name}'" for name in unknown_names)
            reasons.append(f"未知の引数が指定されています: {unknown_text}")

    if not reasons:
        return None

    reason = (
        _safe_detail_line(" / ".join(reasons))
        or "引数が入力スキーマと一致しませんでした"
    )
    spec_desc = describe_callable_signature(target_fn)
    return (
        f"[ERROR] ツール '{tool_name}' は引数が入力スキーマと一致しなかったため実行されませんでした。\n"
        f"引数誤りの理由: {reason}\n"
        f"受け付ける引数仕様:\n{spec_desc}\n"
        "上記の仕様に従って引数を修正し、正しい引数で再呼び出ししてください。"
    )


def validate_tool_call_arguments(
    tool_name: str,
    target_fn: Callable,
    call_args: dict[str, Any],
) -> str | None:
    """
    ツール実行前に引数の事前検証を行います。

    明示的 JSON Schema（`get_explicit_tool_schema(target_fn)`）が付与されている場合は
    `parameters_json_schema` に基づく必須引数欠落・未知引数チェックを行い、
    通常の Python 関数の場合は `inspect.signature(target_fn).bind(**call_args)` による
    引数バインド検証を行います。

    ツール本体の実行・承認確認・クォータ消費より前で呼ばれることを想定しており、
    引数が一致しない場合はツールを実際に実行せずに [ERROR] 説明文字列を返します。

    Returns:
        引数誤りの説明文字列（`[ERROR]` 始まり）。引数が正しい場合、または
        `inspect.signature()` が取得できず検証を安全にスキップした場合（特殊 callable）は None。
    """
    explicit_schema = get_explicit_tool_schema(target_fn)
    if explicit_schema is not None:
        return _validate_explicit_tool_call_arguments(
            tool_name,
            target_fn,
            explicit_schema.parameters_json_schema,
            call_args,
        )

    try:
        sig = inspect.signature(target_fn)
    except (TypeError, ValueError):
        # シグネチャ introspection が不可能な特殊 callable は検証のみ安全にスキップする
        return None

    try:
        sig.bind(**call_args)
    except TypeError as bind_err:
        reason = _safe_detail_line(bind_err) or type(bind_err).__name__
        spec_desc = describe_callable_signature(target_fn)
        return (
            f"[ERROR] ツール '{tool_name}' は引数がシグネチャと一致しなかったため実行されませんでした。\n"
            f"引数誤りの理由: {reason}\n"
            f"受け付ける引数仕様:\n{spec_desc}\n"
            "上記の仕様に従って引数を修正し、正しい引数で再呼び出ししてください。"
        )
    return None


def format_tool_execution_error(
    tool_name: str,
    err: BaseException,
    *,
    max_chars: int = TOOL_ERROR_DETAIL_MAX_CHARS,
) -> str:
    """
    ツール実行中に発生した未捕捉例外を AI 向けの [ERROR] ツール結果文字列へ安全整形します。

    エラー型名と空白正規化済み・長さ上限付きの概要メッセージを含み、
    メッセージ内に現れるホストOS絶対パスは秘匿化プレースホルダへ置換します。
    """
    err_type = type(err).__name__
    raw_msg = _ABSOLUTE_PATH_IN_ERROR_PATTERN.sub("(物理パス省略)", " ".join(str(err).split()))
    if len(raw_msg) > max_chars:
        raw_msg = raw_msg[:max_chars] + "...(省略)"
    detail = f"{err_type}: {raw_msg}" if raw_msg else err_type
    return (
        f"[ERROR] ツール '{tool_name}' の実行中に予期しない例外が発生しました（{detail}）。\n"
        "ツール本体は正常に完了していません（途中までの部分的な副作用が残っている可能性があります）。"
        "引数や前提条件を見直して再試行するか、作業を止めてユーザーに状況を説明してください。"
    )


def extract_tool_summary(func: Callable) -> str:
    """関数の Docstring から先頭の1行概要を安全に抽出します。"""
    doc = inspect.getdoc(func) or ""
    for line in doc.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(("args:", "returns:", "raises:")):
            break
        return stripped
    return f"{getattr(func, '__name__', 'tool')} ツール"


@dataclass
class ToolSpec:
    """単一ツールの関数実体と論理メタデータ・ポリシーを保持するデータクラス（物理パス非保持）。"""

    func: Callable
    name: str
    summary: str = ""
    toolset: str = "default"
    policy: ToolPolicy | None = None

    @classmethod
    def from_callable(
        cls,
        func: Callable,
        toolset: str = "default",
        summary: str | None = None,
        policy: ToolPolicy | None = None,
    ) -> "ToolSpec":
        fname = getattr(func, "__name__", "").strip()
        if not fname:
            raise ValueError("ツール関数には有効な __name__ 属性が必要です。")
        resolved_summary = (
            summary.strip() if summary is not None else extract_tool_summary(func)
        )
        return cls(
            func=func,
            name=fname,
            summary=resolved_summary,
            toolset=toolset,
            policy=policy,
        )


@dataclass
class Toolset:
    """関連する複数ツールを論理グループ化したデータクラス。"""

    name: str
    description: str
    tools: list[ToolSpec] = field(default_factory=list)
    always_active: bool = False
    enabled: bool = True
    default_policy: ToolPolicy | None = None
    system_instruction: str = ""
    required_secrets: tuple[str, ...] = ()
    self_managed_guard: bool = False
    trust_origin: TrustOrigin = "builtin"

    def get_effective_policy(self, spec: ToolSpec) -> ToolPolicy:
        """
        ツール単体の `policy`、ツールセットの `default_policy`、
        いずれも未指定の場合は安全側の標準（WRITE_LOCAL）を解決して返します。
        """
        if spec.policy is not None:
            return spec.policy
        if self.default_policy is not None:
            return self.default_policy
        return ToolPolicy(approval=ApprovalRequirement.WRITE_LOCAL)

    @classmethod
    def from_callables(
        cls,
        name: str,
        description: str,
        funcs: list[Callable],
        *,
        always_active: bool = False,
        enabled: bool = True,
        default_policy: ToolPolicy | None = None,
        system_instruction: str = "",
        required_secrets: tuple[str, ...] = (),
        self_managed_guard: bool = False,
        trust_origin: TrustOrigin = "builtin",
        tool_policies: dict[str, ToolPolicy] | None = None,
    ) -> "Toolset":
        policy_map = tool_policies or {}
        specs = []
        for f in funcs:
            fname = getattr(f, "__name__", "").strip()
            specs.append(
                ToolSpec.from_callable(
                    f,
                    toolset=name,
                    policy=policy_map.get(fname),
                )
            )
        return cls(
            name=name,
            description=description.strip(),
            tools=specs,
            always_active=always_active,
            enabled=enabled,
            default_policy=default_policy,
            system_instruction=system_instruction.strip(),
            required_secrets=tuple(required_secrets),
            self_managed_guard=self_managed_guard,
            trust_origin=trust_origin,
        )


class ToolRegistry:
    """
    利用可能なすべての Toolset および ToolSpec を一元管理するレジストリクラス。
    """

    def __init__(self) -> None:
        self._toolsets: dict[str, Toolset] = {}
        self._tools_by_name: dict[str, ToolSpec] = {}

    def register_toolset(self, toolset: Toolset) -> None:
        """ツールセットを登録します（同名ツールセットがある場合は更新します）。"""
        if toolset.name in self._toolsets:
            old_ts = self._toolsets[toolset.name]
            for old_spec in old_ts.tools:
                if (
                    old_spec.name in self._tools_by_name
                    and self._tools_by_name[old_spec.name].toolset == toolset.name
                ):
                    del self._tools_by_name[old_spec.name]

        self._toolsets[toolset.name] = toolset
        for spec in toolset.tools:
            spec.toolset = toolset.name
            self._tools_by_name[spec.name] = spec

    def register_functions(
        self,
        funcs: list[Callable],
        toolset_name: str = "default",
        description: str = "標準ツールセット",
        *,
        always_active: bool = False,
        default_policy: ToolPolicy | None = None,
        system_instruction: str = "",
        required_secrets: tuple[str, ...] = (),
        self_managed_guard: bool = False,
        trust_origin: TrustOrigin = "builtin",
    ) -> Toolset:
        """関数リストから Toolset を構築して登録します。"""
        ts = Toolset.from_callables(
            name=toolset_name,
            description=description,
            funcs=funcs,
            always_active=always_active,
            default_policy=default_policy,
            system_instruction=system_instruction,
            required_secrets=required_secrets,
            self_managed_guard=self_managed_guard,
            trust_origin=trust_origin,
        )
        self.register_toolset(ts)
        return ts

    def get_tool(self, name: str) -> ToolSpec | None:
        """ツール名から ToolSpec を取得します。"""
        return self._tools_by_name.get(name)

    def get_toolset(self, name: str) -> Toolset | None:
        """ツールセット名から Toolset を取得します。"""
        return self._toolsets.get(name)

    def list_toolsets(self) -> list[Toolset]:
        """登録されている全 Toolset のリストを返します。"""
        return list(self._toolsets.values())

    def list_tools(self) -> list[ToolSpec]:
        """登録されている全 ToolSpec のリストを返します。"""
        return list(self._tools_by_name.values())


class ToolProvider(ABC):
    """
    ChatAgent の各ループイテレーションに対して「現在有効なツール一覧」と「カタログ説明」を提供し、
    ツール呼び出しを安全に解決・実行する抽象基底クラス。
    """

    def __init__(
        self,
        registry: ToolRegistry | None = None,
        *,
        guard: ToolExecutionGuard | None = None,
    ) -> None:
        self.registry: ToolRegistry = registry or ToolRegistry()
        self.guard: ToolExecutionGuard | None = guard
        self._extra_tools: dict[str, Callable] = {}

    def register_extra_tools(self, funcs: list[Callable]) -> None:
        """
        SkillManager のメタツール（activate_skill 等）のように、プロバイダ種別を問わず
        常時公開するシステムメタツールを追加登録します。
        """
        for fn in funcs:
            fname = getattr(fn, "__name__", "").strip()
            if fname:
                self._extra_tools[fname] = fn

    @abstractmethod
    def get_active_tools(self) -> list[Callable]:
        """現在のイテレーションで Gemini API の tools に渡す有効な関数リストを返します。"""

    def get_catalog_prompt(self) -> str:
        """システムプロンプトへ付加するツールカタログ文字列を返します（標準では空文字列）。"""
        return ""

    def get_tool_instructions(self) -> list[str]:
        """
        現在有効な Toolset が持つ固有のシステムインストラクション一覧を返します。
        """
        instructions: list[str] = []
        for ts in self.registry.list_toolsets():
            if ts.enabled and ts.system_instruction and ts.system_instruction.strip():
                instructions.append(ts.system_instruction.strip())
        return instructions

    def on_prompt_start(self) -> None:
        """プロンプト処理開始時のライフサイクルフック（ガード状態のターン初期化）。"""
        if self.guard is not None:
            self.guard.on_prompt_start()

    def on_prompt_end(self) -> None:
        """プロンプト処理終了時のライフサイクルフック（ガード状態の保留解除）。"""
        if self.guard is not None:
            self.guard.on_prompt_end()

    def _build_unavailable_tool_message(self, name: str) -> str:
        """未知または未有効なツールが呼び出された際の案内メッセージを構築します。"""
        spec = self.registry.get_tool(name)
        if spec is not None:
            ts = self.registry.get_toolset(spec.toolset)
            if ts is not None and not ts.enabled:
                return (
                    f"[ERROR] ツール '{name}'（所属ツールセット: '{spec.toolset}'）は"
                    "現在ユーザー設定により無効化されています。"
                    "このツールを使用せずに手元の情報で対応するか、ユーザーへ有効化を相談してください。"
                )
            return (
                f"[ERROR] ツール '{name}' は現在有効化されていません。"
                "使用する前にツール要求を行って有効化してください。"
            )
        return (
            f"[ERROR] ツール '{name}' は存在しないか、現在有効化されていません。"
            "利用可能なツール名を確認してください。"
        )

    def execute(
        self,
        name: str,
        args: dict[str, Any] | None = None,
        executor: Callable | None = None,
        *,
        cancel_event: threading.Event | None = None,
        on_log_append: Callable | None = None,
    ) -> Any:
        """
        現在有効なツールの中から `name` を検索して実行します。

        実行前に `inspect.signature().bind()` による引数バインド検証を行い、引数がシグネチャと
        一致しない場合はツール本体の実行・承認確認・クォータ消費を行わずに [ERROR] 説明文字列を
        返却します（Project / DeveloperProject の内蔵ツール・外部拡張ツール・メタツール
        （request_tools / activate_skill 等）のすべてに一貫して適用されます）。
        `self.guard` が設定されている場合（かつ `self_managed_guard=False` の通常ツール）は、
        サーキットブレーカー・クォータ・プリフライト・シークレット・承認確認・出力保護を経由して実行します。
        ツール実行中の未捕捉例外（`AgentExecutionAborted` 以外）はターンを中断せず、
        警告ログを送出した上で [ERROR] 説明文字列を返却します。
        """
        active_map = {
            getattr(fn, "__name__", ""): fn for fn in self.get_active_tools()
        }
        target_fn = active_map.get(name)
        if target_fn is None:
            return self._build_unavailable_tool_message(name)

        parent_ctx = get_current_tool_context()
        eff_cancel = cancel_event if cancel_event is not None else parent_ctx.cancel_event
        eff_log = on_log_append if on_log_append is not None else parent_ctx._log_callback

        call_args = dict(args or {})

        # ツール本体の実行およびガードパイプライン（クォータ判定・承認確認）の前に、
        # 引数バインドの事前検証を行って承認要求・クォータ消費を発生させない
        arg_bind_error = validate_tool_call_arguments(name, target_fn, call_args)
        if arg_bind_error is not None:
            dispatch_tool_log(
                eff_log,
                f"{get_now_time_text()}\n{arg_bind_error}",
                AgentLogCategory.WARNING,
            )
            return arg_bind_error

        is_extra_tool = name in self._extra_tools or name == "request_tools"
        spec = None if is_extra_tool else self.registry.get_tool(name)
        toolset = (
            self.registry.get_toolset(spec.toolset) if spec is not None else None
        )

        try:
            if self.guard is not None:
                if (
                    not is_extra_tool
                    and spec is not None
                    and toolset is not None
                    and not toolset.self_managed_guard
                ):
                    policy = toolset.get_effective_policy(spec)
                    return self.guard.execute_guarded(
                        tool_name=spec.name,
                        toolset_name=toolset.name,
                        target_fn=target_fn,
                        call_args=call_args,
                        policy=policy,
                        required_secrets=toolset.required_secrets,
                        executor=executor,
                        cancel_event=eff_cancel,
                        on_log_append=eff_log,
                    )

                ctx = self.guard.build_runtime_context(
                    tool_name=name,
                    toolset_name=toolset.name if toolset is not None else "",
                    allowed_secrets=toolset.required_secrets if toolset is not None else (),
                    cancel_event=eff_cancel,
                    on_log_append=eff_log,
                )
            else:
                ctx = ToolRuntimeContext(
                    tool_name=name,
                    toolset_name=toolset.name if toolset is not None else "",
                    cancel_event=eff_cancel,
                    _log_callback=eff_log,
                )

            token = bind_tool_context(ctx)
            try:
                if executor is not None:
                    return executor(target_fn, **call_args)
                return target_fn(**call_args)
            finally:
                reset_tool_context(token)
        except AgentExecutionAborted:
            # ユーザー中断・Abort・Kill・サーキットブレーカーは絶対に握り潰さない
            raise
        except Exception as err:
            error_text = format_tool_execution_error(name, err)
            dispatch_tool_log(
                eff_log,
                f"{get_now_time_text()}\n{error_text}",
                AgentLogCategory.WARNING,
            )
            return error_text


class StaticToolProvider(ToolProvider):
    """
    登録されているすべてのツールを常時有効状態で提供する標準プロバイダクラス。
    """

    @classmethod
    def from_functions(
        cls,
        funcs: list[Callable],
        *,
        guard: ToolExecutionGuard | None = None,
    ) -> "StaticToolProvider":
        registry = ToolRegistry()
        if funcs:
            registry.register_functions(
                funcs,
                toolset_name="default",
                description="登録ツール群",
                always_active=True,
                self_managed_guard=True,
            )
        return cls(registry=registry, guard=guard)

    def get_active_tools(self) -> list[Callable]:
        seen: set[str] = set()
        active: list[Callable] = []

        for ts in self.registry.list_toolsets():
            if not ts.enabled:
                continue
            for spec in ts.tools:
                if spec.name not in seen:
                    seen.add(spec.name)
                    active.append(spec.func)

        for fname, fn in self._extra_tools.items():
            if fname not in seen:
                seen.add(fname)
                active.append(fn)

        return active
