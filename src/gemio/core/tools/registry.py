"""
ツール仕様（ToolSpec）・ツールセット（Toolset）・レジストリ（ToolRegistry）および
ツール提供プロバイダ（ToolProvider / StaticToolProvider）定義モジュール。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import inspect
import threading
from typing import Any, Callable, Literal

from gemio.core.tools.context import (
    ToolRuntimeContext,
    bind_tool_context,
    get_current_tool_context,
    reset_tool_context,
)
from gemio.core.tools.guard import ToolExecutionGuard
from gemio.core.tools.policy import ApprovalRequirement, ToolPolicy

TrustOrigin = Literal["builtin", "user_global", "project_local"]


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
        `self.guard` が設定されている場合（かつ `self_managed_guard=False` の通常ツール）は、
        サーキットブレーカー・クォータ・プリフライト・シークレット・承認確認・出力保護を経由して実行します。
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
        is_extra_tool = name in self._extra_tools or name == "request_tools"
        spec = None if is_extra_tool else self.registry.get_tool(name)
        toolset = (
            self.registry.get_toolset(spec.toolset) if spec is not None else None
        )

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
