"""
MCP サーバー群のライフサイクル管理（`McpManager`）モジュール。

外部 SDK（`mcp` 等）に一切依存せず、`McpSessionClient` 抽象契約のみを利用します。
`sdk_client.McpSdkStdioSession` は `session_factory` 未指定時に接続時のみ遅延インポートします。

責務:
- 起動時一括接続（`connect_all`）と `Toolset` 生成（ガバナンスポリシー強制適用）
- サーバー個別再接続（`reconnect_server`）
- 接続状態の参照（`list_statuses` / `get_status` / `get_server_config`）
- 全アクティブセッションの確実な回収（`close`）
"""

from collections.abc import Callable, Sequence
import threading
from typing import Any

from gemio.core.exceptions import AgentExecutionAborted
from gemio.core.mcp.session import McpSessionClient
from gemio.core.mcp.types import (
    McpServerConfig,
    McpServerState,
    McpServerStatus,
    McpToolCallResult,
    McpToolDescriptor,
    build_sanitized_subprocess_env,
    format_mcp_tool_call_result,
    make_mcp_toolset_name,
    normalize_mcp_tool_name,
    redact_mcp_error_text,
)
from gemio.core.tools.context import get_current_tool_context
from gemio.core.tools.policy import ToolPolicy
from gemio.core.tools.registry import Toolset
from gemio.core.tools.schema import attach_explicit_tool_schema

#: 必須シークレット未設定時に `McpServerStatus.error_message` へ設定する案内文。
MISSING_SECRETS_ERROR_MESSAGE = (
    "必須シークレットが未設定です。/tools から設定後に再接続してください。"
)


class McpManager:
    """
    複数の MCP サーバー設定を束ね、接続・ツールセット生成・再接続・回収を行う
    スレッドセーフなマネージャクラス。

    接続に失敗したサーバーは `state="failed"` として記録し、他のサーバーの接続を
    継続します（実行時障害を非致命として扱う）。
    """

    def __init__(
        self,
        servers: Sequence[McpServerConfig],
        *,
        secret_resolver: Callable[[str], str | None] | None = None,
        session_factory: Callable[[McpServerConfig, dict[str, str]], McpSessionClient]
        | None = None,
    ) -> None:
        self._servers: dict[str, McpServerConfig] = {}
        self._server_order: list[str] = []
        for cfg in servers:
            if cfg.name not in self._servers:
                self._server_order.append(cfg.name)
            self._servers[cfg.name] = cfg
        self._secret_resolver = secret_resolver
        self._session_factory = session_factory

        self._lock = threading.RLock()
        self._sessions: dict[str, McpSessionClient] = {}
        self._statuses: dict[str, McpServerStatus] = {}
        self._toolsets: dict[str, Toolset] = {}

    # ------------------------------------------------------------------
    # ライフサイクル
    # ------------------------------------------------------------------

    def connect_all(self) -> tuple[list[McpServerStatus], list[Toolset]]:
        """
        設定順に全サーバーへ順次接続し、`(statuses, toolsets)` を返します。

        - `enabled=False`: 接続せず `state="disabled"`・空 `Toolset(enabled=False)`。
        - `required_secrets` 未設定: 接続せず `state="disconnected"`・空 `Toolset(enabled=False)`。
        - 接続または `list_tools()` 失敗: セッションを即座に `close()` し、
          `state="failed"`（物理パス秘匿済みメッセージ）・空 `Toolset(enabled=False)`。
          他のサーバーの接続は継続します。
        """
        statuses: list[McpServerStatus] = []
        toolsets: list[Toolset] = []
        for server_name in self._server_order:
            cfg = self._servers[server_name]
            status, toolset = self._connect_single(cfg)
            statuses.append(status)
            toolsets.append(toolset)
        return statuses, toolsets

    def reconnect_server(self, server_name: str) -> tuple[McpServerStatus, Toolset]:
        """
        指定サーバーの既存セッションを安全に破棄し、最新のシークレット解決値で再接続します。

        Raises:
            KeyError: 未知のサーバー名が指定された場合。
        """
        cfg = self._servers.get(server_name)
        if cfg is None:
            raise KeyError(f"未知の MCP サーバー名です: {server_name!r}")
        return self._connect_single(cfg)

    def close(self) -> None:
        """
        全アクティブセッションをロック下で確実に `close()` します。

        冪等（何度呼んでも安全）であり、個別の `close()` が例外を送出しても
        残りのセッションをすべて終了します。
        """
        with self._lock:
            for server_name in list(self._sessions.keys()):
                session = self._sessions.pop(server_name)
                self._safe_close(session)

    # ------------------------------------------------------------------
    # 参照メソッド
    # ------------------------------------------------------------------

    def list_statuses(self) -> list[McpServerStatus]:
        """設定順に接続状態一覧を返します（未接続のサーバーは含まれません）。"""
        with self._lock:
            return [
                self._statuses[name]
                for name in self._server_order
                if name in self._statuses
            ]

    def get_status(self, server_name: str) -> McpServerStatus | None:
        """指定サーバーの接続状態を返します（未知または未接続時は None）。"""
        with self._lock:
            return self._statuses.get(server_name)

    def get_server_config(self, server_name: str) -> McpServerConfig | None:
        """指定サーバーの設定を返します（未知のサーバー名は None）。"""
        return self._servers.get(server_name)

    # ------------------------------------------------------------------
    # 内部実装
    # ------------------------------------------------------------------

    def _connect_single(
        self, cfg: McpServerConfig
    ) -> tuple[McpServerStatus, Toolset]:
        """単一サーバーの接続処理（既存セッション破棄・状態記録を含む）。"""
        # 再接続時に旧プロセスを確実に回収してから新規接続する
        self._discard_session(cfg.name)

        if not cfg.enabled:
            return self._store_empty_result(
                cfg,
                state="disabled",
                error_message="",
                missing_secrets=(),
            )

        missing_secrets = self._collect_missing_secrets(cfg)
        if missing_secrets:
            return self._store_empty_result(
                cfg,
                state="disconnected",
                error_message=MISSING_SECRETS_ERROR_MESSAGE,
                missing_secrets=missing_secrets,
            )

        env = build_sanitized_subprocess_env(
            cfg,
            secret_resolver=self._secret_resolver,
        )

        session: McpSessionClient | None = None
        try:
            session = self._create_session(cfg, env)
            session.connect()
            descriptors = list(session.list_tools())
        except Exception as err:
            self._safe_close(session)
            error_message = redact_mcp_error_text(f"{type(err).__name__}: {err}")
            return self._store_empty_result(
                cfg,
                state="failed",
                error_message=error_message,
                missing_secrets=(),
            )

        toolset, tool_count = self._build_toolset(cfg, session, descriptors)
        status = McpServerStatus(
            server_name=cfg.name,
            toolset_name=toolset.name,
            configured_enabled=cfg.enabled,
            state="connected",
            tool_count=tool_count,
            error_message="",
            missing_secrets=(),
            host_side_process=True,
        )
        with self._lock:
            self._sessions[cfg.name] = session
            self._statuses[cfg.name] = status
            self._toolsets[cfg.name] = toolset
        return status, toolset

    def _collect_missing_secrets(self, cfg: McpServerConfig) -> tuple[str, ...]:
        """`required_secrets` のうち未設定（None / 空白のみ）のキー一覧を返します。"""
        missing: list[str] = []
        for raw_key in cfg.required_secrets:
            key = (raw_key or "").strip()
            if not key:
                continue
            value = (
                self._secret_resolver(key) if self._secret_resolver is not None else None
            )
            if value is None or not str(value).strip():
                missing.append(key)
        return tuple(missing)

    def _create_session(
        self, cfg: McpServerConfig, env: dict[str, str]
    ) -> McpSessionClient:
        """セッションを生成します（`session_factory` 未指定時は SDK 境界を遅延インポート）。"""
        if self._session_factory is not None:
            return self._session_factory(cfg, env)

        # 外部 SDK 依存の遅延インポート（トップレベルでは import しない）
        from gemio.core.mcp.sdk_client import McpSdkStdioSession

        return McpSdkStdioSession(cfg, env)

    def _discard_session(self, server_name: str) -> None:
        """指定サーバーの既存セッションを破棄します（存在しない場合は何もしません）。"""
        with self._lock:
            session = self._sessions.pop(server_name, None)
        self._safe_close(session)

    @staticmethod
    def _safe_close(session: McpSessionClient | None) -> None:
        """セッションの `close()` を例外を握りつぶして安全に呼び出します。"""
        if session is None:
            return
        try:
            session.close()
        except Exception:
            pass

    def _build_policy(self, cfg: McpServerConfig) -> ToolPolicy:
        """MCP サーバー向けのガバナンスポリシー（設計書 §3.2）を構築します。"""
        return ToolPolicy(
            approval=cfg.approval,
            triggers_circuit_breaker=True,
            blocked_when_rejection_pending=True,
            sanitize_output=True,
            wrap_as_untrusted_external=True,
            untrusted_source_label=f"mcp:{cfg.name}",
            max_output_chars=cfg.max_output_chars,
            default_max_calls_per_turn=cfg.max_calls_per_turn,
            default_max_calls_per_session=cfg.max_calls_per_session,
        )

    def _build_empty_toolset(self, cfg: McpServerConfig) -> Toolset:
        """未接続・無効・失敗サーバー向けの空 `Toolset`（`enabled=False`）を構築します。"""
        return Toolset(
            name=make_mcp_toolset_name(cfg.name),
            description=cfg.description or f"MCP サーバー '{cfg.name}' のツール",
            tools=[],
            enabled=False,
            default_policy=self._build_policy(cfg),
            required_secrets=tuple(cfg.required_secrets),
            self_managed_guard=False,
            trust_origin="mcp",
        )

    def _store_empty_result(
        self,
        cfg: McpServerConfig,
        *,
        state: McpServerState,
        error_message: str,
        missing_secrets: tuple[str, ...],
    ) -> tuple[McpServerStatus, Toolset]:
        """接続を行わなかったサーバーの状態と空 `Toolset` を記録して返します。"""
        toolset = self._build_empty_toolset(cfg)
        status = McpServerStatus(
            server_name=cfg.name,
            toolset_name=toolset.name,
            configured_enabled=cfg.enabled,
            state=state,
            tool_count=0,
            error_message=error_message,
            missing_secrets=tuple(missing_secrets),
            host_side_process=True,
        )
        with self._lock:
            self._statuses[cfg.name] = status
            self._toolsets[cfg.name] = toolset
        return status, toolset

    def _build_toolset(
        self,
        cfg: McpServerConfig,
        session: McpSessionClient,
        descriptors: Sequence[McpToolDescriptor],
    ) -> tuple[Toolset, int]:
        """`allowed_tools` / `disabled_tools` フィルタとラッパー生成を行い `Toolset` を構築します。"""
        allowed = set(cfg.allowed_tools) if cfg.allowed_tools is not None else None
        disabled = set(cfg.disabled_tools)

        used_names: set[str] = set()
        wrappers: list[Callable[..., str]] = []

        for descriptor in descriptors:
            raw_name = getattr(descriptor, "raw_name", "")
            if not isinstance(raw_name, str) or not raw_name.strip():
                continue
            if allowed is not None and raw_name not in allowed:
                continue
            if raw_name in disabled:
                continue

            registered_name = normalize_mcp_tool_name(
                cfg.name,
                raw_name,
                used_names=used_names,
            )
            description = str(getattr(descriptor, "description", "") or "").strip()
            if not description:
                description = f"MCP ツール '{raw_name}'"

            wrappers.append(
                self._build_tool_wrapper(
                    session=session,
                    cfg=cfg,
                    raw_name=raw_name,
                    registered_name=registered_name,
                    description=description,
                    input_schema=getattr(descriptor, "input_schema", None),
                )
            )

        toolset = Toolset.from_callables(
            name=make_mcp_toolset_name(cfg.name),
            description=cfg.description or f"MCP サーバー '{cfg.name}' のツール",
            funcs=wrappers,
            enabled=True,
            default_policy=self._build_policy(cfg),
            required_secrets=tuple(cfg.required_secrets),
            self_managed_guard=False,
            trust_origin="mcp",
        )
        return toolset, len(wrappers)

    @staticmethod
    def _build_tool_wrapper(
        *,
        session: McpSessionClient,
        cfg: McpServerConfig,
        raw_name: str,
        registered_name: str,
        description: str,
        input_schema: Any,
    ) -> Callable[..., str]:
        """単一 MCP ツールを呼び出すラッパー関数（明示的 JSON Schema 付き）を生成します。"""

        def _mcp_tool_wrapper(**kwargs: Any) -> str:
            ctx = get_current_tool_context()
            cancel_event = ctx.cancel_event
            try:
                result: McpToolCallResult = session.call_tool(
                    raw_name,
                    dict(kwargs),
                    timeout_seconds=cfg.timeout_seconds,
                    cancel_event=cancel_event,
                )
            except AgentExecutionAborted:
                # ユーザー中断・Abort・サーキットブレーカーは絶対に握り潰さない
                raise
            except Exception as err:
                detail = redact_mcp_error_text(f"{type(err).__name__}: {err}")
                return (
                    f"[ERROR] MCP ツール '{registered_name}' の実行中に"
                    f"予期しない例外が発生しました（{detail}）。"
                    "ツール本体は正常に完了していません。"
                )
            return format_mcp_tool_call_result(registered_name, result)

        _mcp_tool_wrapper.__name__ = registered_name
        _mcp_tool_wrapper.__qualname__ = registered_name
        _mcp_tool_wrapper.__doc__ = description
        attach_explicit_tool_schema(
            _mcp_tool_wrapper,
            name=registered_name,
            description=description,
            parameters_json_schema=input_schema,
        )
        return _mcp_tool_wrapper


__all__ = [
    "MISSING_SECRETS_ERROR_MESSAGE",
    "McpManager",
]
