"""
`gemio.core.mcp`（MCP クライアント中立型・抽象セッション契約・マネージャ）の単体テスト。

外部 `mcp` SDK・実 MCP サーバープロセス・ネットワークに一切依存せず、
すべてオフラインかつインメモリの `FakeMcpSession` で完結します。
"""

import threading
from typing import Any

import pytest

from gemio.core.exceptions import AgentExecutionAborted
from gemio.core.mcp import (
    MAX_MCP_TOOL_NAME_LENGTH,
    MISSING_SECRETS_ERROR_MESSAGE,
    McpConnectionError,
    McpError,
    McpManager,
    McpServerConfig,
    McpServerStatus,
    McpSessionClient,
    McpToolCallResult,
    McpToolDescriptor,
    McpToolExecutionError,
    build_sanitized_subprocess_env,
    format_mcp_tool_call_result,
    make_mcp_toolset_name,
    normalize_mcp_tool_name,
    redact_mcp_error_text,
)
from gemio.core.tools.guard import CircuitBreaker, ToolExecutionGuard
from gemio.core.tools.policy import ApprovalRequirement
from gemio.core.tools.registry import StaticToolProvider, ToolRegistry
from gemio.core.tools.schema import get_explicit_tool_schema

DUMMY_SECRET_VALUE = "DUMMY_MCP_SECRET_VALUE_SHOULD_NEVER_LEAK"


# ---------------------------------------------------------------------------
# テスト用フェイクセッション
# ---------------------------------------------------------------------------


def _descriptor(
    raw_name: str,
    *,
    description: str = "",
    input_schema: dict[str, Any] | None = None,
) -> McpToolDescriptor:
    return McpToolDescriptor(
        raw_name=raw_name,
        registered_name="",
        description=description,
        input_schema=(
            input_schema
            if input_schema is not None
            else {"type": "object", "properties": {}}
        ),
    )


class FakeMcpSession(McpSessionClient):
    """実プロセスを起動しないインメモリの MCP セッション実装。"""

    def __init__(
        self,
        config: McpServerConfig,
        env: dict[str, str],
        *,
        descriptors: list[McpToolDescriptor] | None = None,
        connect_error: Exception | None = None,
        list_tools_error: Exception | None = None,
        call_result: McpToolCallResult | None = None,
        call_error: Exception | None = None,
        close_error: Exception | None = None,
    ) -> None:
        self.config = config
        self.env = env
        self.descriptors = list(descriptors or [])
        self.connect_error = connect_error
        self.list_tools_error = list_tools_error
        self.call_result = call_result or McpToolCallResult(text="ok")
        self.call_error = call_error
        self.close_error = close_error

        self.connect_calls = 0
        self.list_tools_calls = 0
        self.call_tool_calls: list[tuple[str, dict[str, Any], float, Any]] = []
        self.close_calls = 0

    def connect(self) -> None:
        self.connect_calls += 1
        if self.connect_error is not None:
            raise self.connect_error

    def list_tools(self) -> list[McpToolDescriptor]:
        self.list_tools_calls += 1
        if self.list_tools_error is not None:
            raise self.list_tools_error
        return list(self.descriptors)

    def call_tool(
        self,
        raw_tool_name: str,
        arguments: dict[str, Any],
        *,
        timeout_seconds: float,
        cancel_event: threading.Event | None = None,
    ) -> McpToolCallResult:
        self.call_tool_calls.append(
            (raw_tool_name, dict(arguments), timeout_seconds, cancel_event)
        )
        if self.call_error is not None:
            raise self.call_error
        return self.call_result

    def close(self) -> None:
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error


def _config(name: str = "demo", **kwargs: Any) -> McpServerConfig:
    base: dict[str, Any] = {"name": name, "command": "uvx", "args": ("mcp-demo",)}
    base.update(kwargs)
    return McpServerConfig(**base)  # type: ignore[arg-type]


def _strip_untrusted_wrapper(text: str) -> str:
    """Spotlighting 信頼境界タグを外して内部本文のみを取り出します。"""
    start_marker = "---\n"
    end_marker = "\n---\n[/EXTERNAL_UNTRUSTED_DATA]"
    start = text.find(start_marker)
    end = text.rfind(end_marker)
    assert start != -1 and end != -1, f"Spotlighting ラップがありません: {text!r}"
    return text[start + len(start_marker) : end]


# ---------------------------------------------------------------------------
# 1. 名前空間正規化・衝突防止
# ---------------------------------------------------------------------------


def test_make_mcp_toolset_name():
    assert make_mcp_toolset_name("context7") == "mcp:context7"
    assert make_mcp_toolset_name("demo") == "mcp:demo"


def test_normalize_mcp_tool_name_basic_and_sanitization():
    assert (
        normalize_mcp_tool_name("demo", "search_docs")
        == "mcp__demo__search_docs"
    )
    # 非許可文字は `_` へ置換され、連続 `_` は縮約・前後 `_` はトリムされる
    assert normalize_mcp_tool_name("demo", "foo.bar/baz") == "mcp__demo__foo_bar_baz"
    assert normalize_mcp_tool_name("demo", "a__b") == "mcp__demo__a_b"
    assert normalize_mcp_tool_name("demo", "__leading__trailing__") == (
        "mcp__demo__leading_trailing"
    )
    # 正規化後に空になる場合は "tool"
    assert normalize_mcp_tool_name("demo", "///...") == "mcp__demo__tool"
    assert normalize_mcp_tool_name("demo", "") == "mcp__demo__tool"
    # ハイフンは保持される
    assert normalize_mcp_tool_name("demo", "get-doc") == "mcp__demo__get-doc"


def test_normalize_mcp_tool_name_over_length_and_collisions():
    # 64 文字超過時は SHA-256 先頭 8 桁サフィックス付与で 64 文字以内に収まる
    long_raw = "very_long_tool_name_" * 6
    name = normalize_mcp_tool_name("demo", long_raw)
    assert len(name) <= MAX_MCP_TOOL_NAME_LENGTH
    assert name.startswith("mcp__demo__")
    assert name.endswith(f"_{name.rsplit('_', 1)[-1]}")
    suffix = name.rsplit("_", 1)[-1]
    assert len(suffix) == 8
    assert int(suffix, 16) >= 0  # 16進数 8 桁

    # 同一サーバー内での衝突は追加サフィックスで回避される
    used: set[str] = set()
    first = normalize_mcp_tool_name("demo", "search.docs", used_names=used)
    second = normalize_mcp_tool_name("demo", "search/docs", used_names=used)
    third = normalize_mcp_tool_name("demo", "search_docs", used_names=used)
    assert first == "mcp__demo__search_docs"
    assert second != first
    assert third not in (first, second)
    assert len({first, second, third}) == 3
    for candidate in (first, second, third):
        assert len(candidate) <= MAX_MCP_TOOL_NAME_LENGTH

    # 同一 raw 名を繰り返しても一意な名前が割り当てられる
    used2: set[str] = set()
    a = normalize_mcp_tool_name("demo", "dup", used_names=used2)
    b = normalize_mcp_tool_name("demo", "dup", used_names=used2)
    c = normalize_mcp_tool_name("demo", "dup", used_names=used2)
    assert len({a, b, c}) == 3
    assert all(len(item) <= MAX_MCP_TOOL_NAME_LENGTH for item in (a, b, c))


# ---------------------------------------------------------------------------
# 2. 最小権限サブプロセス環境変数
# ---------------------------------------------------------------------------


def test_build_sanitized_subprocess_env_posix_whitelist_and_no_secret_leak():
    base_env = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/home/tester",
        "USER": "tester",
        "LOGNAME": "tester",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TERM": "xterm-256color",
        "TMPDIR": "/tmp",
        "SHELL": "/bin/bash",
        "XDG_CONFIG_HOME": "/home/tester/.config",
        # 以下はホワイトリスト外（子プロセスへ渡ってはいけない）
        "GEMINI_API_KEY": "dummy-gemini",
        "OPENAI_API_KEY": "dummy-openai",
        "GEMIO_API_KEY_OPENROUTER": "dummy-openrouter",
        "AWS_SECRET_ACCESS_KEY": "dummy-aws",
        "HTTP_PROXY": "http://proxy.local:8080",
        "EMPTY_PASS": "   ",
    }
    cfg = _config(
        pass_env=("HTTP_PROXY", "EMPTY_PASS", "NOT_SET_IN_HOST"),
        required_secrets=("DEMO_API_KEY", "UNSET_SECRET"),
    )

    env = build_sanitized_subprocess_env(
        cfg,
        base_env=base_env,
        secret_resolver={"DEMO_API_KEY": DUMMY_SECRET_VALUE}.get,
        is_windows=False,
    )

    # POSIX 最小ホワイトリストのみがコピーされる
    assert env["PATH"] == "/usr/bin:/bin"
    assert env["HOME"] == "/home/tester"
    assert env["USER"] == "tester"
    assert env["LANG"] == "C.UTF-8"
    assert env["TERM"] == "xterm-256color"
    assert env["SHELL"] == "/bin/bash"
    assert env["XDG_CONFIG_HOME"] == "/home/tester/.config"
    assert "LC_CTYPE" not in env  # ホストに存在しないキーは追加されない
    assert "XDG_CACHE_HOME" not in env
    assert "XDG_DATA_HOME" not in env

    # pass_env は非空値のみ、required_secrets は resolver が非空値を返したもののみ
    assert env["HTTP_PROXY"] == "http://proxy.local:8080"
    assert "EMPTY_PASS" not in env
    assert "NOT_SET_IN_HOST" not in env
    assert env["DEMO_API_KEY"] == DUMMY_SECRET_VALUE
    assert "UNSET_SECRET" not in env

    # 明示指定されない限り API キー等は一切漏洩しない
    for forbidden in (
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "GEMIO_API_KEY_OPENROUTER",
        "AWS_SECRET_ACCESS_KEY",
    ):
        assert forbidden not in env


def test_build_sanitized_subprocess_env_windows_whitelist():
    base_env = {
        "PATH": r"C:\Windows\System32",
        "SYSTEMROOT": r"C:\Windows",
        "COMSPEC": r"C:\Windows\System32\cmd.exe",
        "TEMP": r"C:\Users\tester\AppData\Local\Temp",
        "TMP": r"C:\Users\tester\AppData\Local\Temp",
        "USERPROFILE": r"C:\Users\tester",
        "PATHEXT": ".COM;.EXE;.BAT",
        "APPDATA": r"C:\Users\tester\AppData\Roaming",
        "LOCALAPPDATA": r"C:\Users\tester\AppData\Local",
        # POSIX 用キーおよび機密は Windows ではコピーされない
        "HOME": "/home/tester",
        "USER": "tester",
        "SHELL": "/bin/bash",
        "GEMINI_API_KEY": "dummy-gemini",
    }
    cfg = _config()

    env = build_sanitized_subprocess_env(
        cfg,
        base_env=base_env,
        secret_resolver=None,
        is_windows=True,
    )

    assert env["PATH"] == r"C:\Windows\System32"
    assert env["SYSTEMROOT"] == r"C:\Windows"
    assert env["USERPROFILE"] == r"C:\Users\tester"
    assert env["PATHEXT"] == ".COM;.EXE;.BAT"
    assert "HOME" not in env
    assert "USER" not in env
    assert "SHELL" not in env
    assert "GEMINI_API_KEY" not in env


def test_build_sanitized_subprocess_env_defaults_to_os_environ_and_os_name(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini")
    monkeypatch.setenv("DEMO_PASS_THROUGH", "pass-through-value")
    cfg = _config(pass_env=("DEMO_PASS_THROUGH",))

    env = build_sanitized_subprocess_env(cfg)

    assert env.get("DEMO_PASS_THROUGH") == "pass-through-value"
    assert "GEMINI_API_KEY" not in env


# ---------------------------------------------------------------------------
# 3. 応答テキスト整形・エラー秘匿化
# ---------------------------------------------------------------------------


def test_format_mcp_tool_call_result():
    name = "mcp__demo__search"

    # 通常テキスト
    assert (
        format_mcp_tool_call_result(name, McpToolCallResult(text="hello"))
        == "hello"
    )

    # 非テキストコンテンツは重複除去・順序維持で末尾へ注記される
    formatted = format_mcp_tool_call_result(
        name,
        McpToolCallResult(
            text="body",
            omitted_content_types=("image", "audio", "image"),
        ),
    )
    assert formatted.startswith("body\n")
    assert (
        "[MCP 注記: 非テキストコンテンツ (image, audio) は現在未対応のため省略されました]"
        in formatted
    )
    assert formatted.count("[MCP 注記:") == 1

    # テキストなし・非テキストのみ
    only_omitted = format_mcp_tool_call_result(
        name,
        McpToolCallResult(text="", omitted_content_types=("image",)),
    )
    assert only_omitted == (
        "[MCP 注記: 非テキストコンテンツ (image) は現在未対応のため省略されました]"
    )

    # 空応答（エラーなし）は "(出力なし)"
    assert (
        format_mcp_tool_call_result(name, McpToolCallResult(text=""))
        == "(出力なし)"
    )

    # エラー応答
    err = format_mcp_tool_call_result(
        name,
        McpToolCallResult(text="boom", is_error=True),
    )
    assert err == f"[ERROR] MCP ツール '{name}' がエラーを返しました:\nboom"


def test_redact_mcp_error_text():
    posix = "failed to open /home/alice/secret/notes.txt for reading"
    redacted = redact_mcp_error_text(posix)
    assert "(物理パス省略)" in redacted
    assert "/home/alice" not in redacted

    windows = r"spawn failed: C:\Users\alice\AppData\Local\uv\uvx.exe not found"
    redacted_win = redact_mcp_error_text(windows)
    assert "(物理パス省略)" in redacted_win
    assert "C:\\Users" not in redacted_win

    # 空白正規化（改行・連続空白を 1 行へ）
    normalized = redact_mcp_error_text("line1\n\n   line2\tline3")
    assert normalized == "line1 line2 line3"

    # 長さ上限
    long_text = "x" * 1000
    truncated = redact_mcp_error_text(long_text, max_chars=50)
    assert len(truncated) <= 50
    assert truncated.endswith("...(省略)")


def test_mcp_exception_hierarchy():
    assert issubclass(McpConnectionError, McpError)
    assert issubclass(McpToolExecutionError, McpError)
    assert issubclass(McpError, Exception)


# ---------------------------------------------------------------------------
# 4. McpManager: 接続・フィルタ・失敗・再接続・回収
# ---------------------------------------------------------------------------


def test_manager_skips_disabled_and_missing_secret_servers():
    created: list[FakeMcpSession] = []

    def factory(cfg: McpServerConfig, env: dict[str, str]) -> FakeMcpSession:
        session = FakeMcpSession(cfg, env)
        created.append(session)
        return session

    servers = [
        _config("disabled_srv", enabled=False),
        _config("secret_srv", required_secrets=("DEMO_API_KEY",)),
    ]
    secrets: dict[str, str] = {"DEMO_API_KEY": "   "}  # 空白のみも未設定扱い
    manager = McpManager(
        servers,
        secret_resolver=secrets.get,
        session_factory=factory,
    )

    statuses, toolsets = manager.connect_all()

    assert [s.server_name for s in statuses] == ["disabled_srv", "secret_srv"]
    assert created == []  # どちらも接続されない

    disabled_status, disabled_ts = statuses[0], toolsets[0]
    assert disabled_status.state == "disabled"
    assert disabled_status.configured_enabled is False
    assert disabled_status.toolset_name == "mcp:disabled_srv"
    assert disabled_status.error_message == ""
    assert disabled_status.missing_secrets == ()
    assert disabled_status.host_side_process is True
    assert disabled_ts.name == "mcp:disabled_srv"
    assert disabled_ts.enabled is False
    assert disabled_ts.trust_origin == "mcp"
    assert disabled_ts.tools == []

    secret_status, secret_ts = statuses[1], toolsets[1]
    assert secret_status.state == "disconnected"
    assert secret_status.configured_enabled is True
    assert secret_status.missing_secrets == ("DEMO_API_KEY",)
    assert secret_status.error_message == MISSING_SECRETS_ERROR_MESSAGE
    assert secret_ts.enabled is False
    assert secret_ts.trust_origin == "mcp"

    assert manager.get_status("disabled_srv") is disabled_status
    assert manager.get_status("secret_srv") is secret_status
    assert manager.get_status("unknown") is None
    assert manager.get_server_config("disabled_srv") is servers[0]
    assert manager.get_server_config("unknown") is None
    assert [s.server_name for s in manager.list_statuses()] == [
        "disabled_srv",
        "secret_srv",
    ]


def test_manager_connect_all_filters_tools_and_applies_governance_policy():
    cfg = _config(
        "demo",
        args=("mcp-demo", "--flag"),
        approval=ApprovalRequirement.WRITE_LOCAL,
        timeout_seconds=30.0,
        required_secrets=("DEMO_API_KEY",),
        allowed_tools=("search_docs", "get_doc", "blocked_tool"),
        disabled_tools=("blocked_tool",),
        max_output_chars=12_000,
        max_calls_per_turn=5,
        max_calls_per_session=20,
        description="デモ MCP サーバー",
    )
    descriptors = [
        _descriptor(
            "search_docs",
            description="ドキュメントを検索します。",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        ),
        _descriptor("get_doc", description="ドキュメントを取得します。"),
        _descriptor("blocked_tool", description="無効化対象"),
        _descriptor("not_allowed", description="許可リスト外"),
    ]
    session = FakeMcpSession(cfg, {}, descriptors=descriptors)
    captured_envs: list[dict[str, str]] = []

    def factory(config: McpServerConfig, env: dict[str, str]) -> FakeMcpSession:
        captured_envs.append(dict(env))
        session.env = env
        return session

    manager = McpManager(
        [cfg],
        secret_resolver={"DEMO_API_KEY": DUMMY_SECRET_VALUE}.get,
        session_factory=factory,
    )

    statuses, toolsets = manager.connect_all()

    status, toolset = statuses[0], toolsets[0]
    assert status.state == "connected"
    assert status.tool_count == 2
    assert status.error_message == ""
    assert status.missing_secrets == ()
    assert status.toolset_name == "mcp:demo"

    assert toolset.name == "mcp:demo"
    assert toolset.enabled is True
    assert toolset.trust_origin == "mcp"
    assert toolset.self_managed_guard is False
    assert toolset.required_secrets == ("DEMO_API_KEY",)
    assert toolset.description == "デモ MCP サーバー"
    assert [spec.name for spec in toolset.tools] == [
        "mcp__demo__search_docs",
        "mcp__demo__get_doc",
    ]

    # 設計書 §3.2 のガバナンスポリシーが強制設定されていること
    policy = toolset.default_policy
    assert policy is not None
    assert policy.approval == ApprovalRequirement.WRITE_LOCAL
    assert policy.triggers_circuit_breaker is True
    assert policy.blocked_when_rejection_pending is True
    assert policy.sanitize_output is True
    assert policy.wrap_as_untrusted_external is True
    assert policy.untrusted_source_label == "mcp:demo"
    assert policy.max_output_chars == 12_000
    assert policy.default_max_calls_per_turn == 5
    assert policy.default_max_calls_per_session == 20

    # ラッパー関数のメタデータと明示的 JSON Schema
    search_spec = toolset.tools[0]
    assert search_spec.func.__name__ == "mcp__demo__search_docs"
    assert search_spec.func.__doc__ == "ドキュメントを検索します。"
    assert search_spec.summary == "ドキュメントを検索します。"
    explicit = get_explicit_tool_schema(search_spec.func)
    assert explicit is not None
    assert explicit.name == "mcp__demo__search_docs"
    assert explicit.description == "ドキュメントを検索します。"
    assert explicit.parameters_json_schema == {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    }

    # セッションへ渡された環境変数にシークレットが含まれ、API キー等は含まれないこと
    assert captured_envs and captured_envs[0]["DEMO_API_KEY"] == DUMMY_SECRET_VALUE
    assert "GEMINI_API_KEY" not in captured_envs[0]
    assert "OPENAI_API_KEY" not in captured_envs[0]
    assert not any(k.startswith("GEMIO_API_KEY_") for k in captured_envs[0])


def test_manager_connect_failure_redacts_paths_closes_session_and_continues():
    failing = _config("broken")
    healthy = _config("healthy")

    broken_session = FakeMcpSession(
        failing,
        {},
        connect_error=RuntimeError(
            "spawn failed: /home/alice/.local/bin/uvx is not executable"
        ),
    )
    healthy_session = FakeMcpSession(
        healthy,
        {},
        descriptors=[_descriptor("ping", description="疎通確認")],
    )
    sessions = {"broken": broken_session, "healthy": healthy_session}

    manager = McpManager(
        [failing, healthy],
        session_factory=lambda cfg, env: sessions[cfg.name],
    )

    statuses, toolsets = manager.connect_all()

    broken_status, broken_ts = statuses[0], toolsets[0]
    assert broken_status.state == "failed"
    assert broken_status.tool_count == 0
    assert broken_status.configured_enabled is True
    assert "(物理パス省略)" in broken_status.error_message
    assert "/home/alice" not in broken_status.error_message
    assert "RuntimeError" in broken_status.error_message
    assert broken_ts.enabled is False
    assert broken_ts.name == "mcp:broken"
    assert broken_ts.tools == []
    # 失敗セッションは即座に close され、マネージャへ登録されない
    assert broken_session.close_calls == 1
    assert manager.get_status("broken") is broken_status

    # 他サーバーの接続は継続される
    healthy_status, healthy_ts = statuses[1], toolsets[1]
    assert healthy_status.state == "connected"
    assert healthy_status.tool_count == 1
    assert healthy_ts.enabled is True
    assert [spec.name for spec in healthy_ts.tools] == ["mcp__healthy__ping"]

    # close() は接続済みセッションのみを対象とする
    manager.close()
    assert healthy_session.close_calls == 1
    assert broken_session.close_calls == 1


def test_manager_list_tools_failure_is_non_fatal_and_closes_session():
    failing = _config("list_fail")
    session = FakeMcpSession(
        failing,
        {},
        list_tools_error=McpConnectionError(
            r"connection lost while reading C:\Users\alice\cache\mcp.sock"
        ),
    )
    manager = McpManager([failing], session_factory=lambda c, e: session)

    statuses, toolsets = manager.connect_all()

    status, toolset = statuses[0], toolsets[0]
    assert status.state == "failed"
    assert "(物理パス省略)" in status.error_message
    assert "C:\\Users" not in status.error_message
    assert toolset.enabled is False
    assert session.close_calls == 1
    assert session.connect_calls == 1
    assert session.list_tools_calls == 1


def test_manager_reconnect_server_uses_latest_secrets_and_replaces_session():
    cfg = _config("docs", required_secrets=("DOCS_API_KEY",))
    secrets: dict[str, str] = {}
    created: list[FakeMcpSession] = []

    def factory(config: McpServerConfig, env: dict[str, str]) -> FakeMcpSession:
        session = FakeMcpSession(
            config,
            env,
            descriptors=[_descriptor("search_docs", description="検索")],
        )
        created.append(session)
        return session

    manager = McpManager([cfg], secret_resolver=secrets.get, session_factory=factory)

    # 初回はシークレット未設定で未接続
    statuses, toolsets = manager.connect_all()
    assert statuses[0].state == "disconnected"
    assert toolsets[0].enabled is False
    assert created == []

    # シークレット設定後に再接続すると接続成功
    secrets["DOCS_API_KEY"] = "first-value"
    status, toolset = manager.reconnect_server("docs")
    assert status.state == "connected"
    assert status.tool_count == 1
    assert toolset.enabled is True
    assert [spec.name for spec in toolset.tools] == ["mcp__docs__search_docs"]
    assert len(created) == 1
    assert created[0].env["DOCS_API_KEY"] == "first-value"
    assert manager.get_status("docs") is status

    # 再度再接続すると旧セッションが close され、新しいシークレット値が使われる
    secrets["DOCS_API_KEY"] = "second-value"
    status2, toolset2 = manager.reconnect_server("docs")
    assert status2.state == "connected"
    assert toolset2.enabled is True
    assert len(created) == 2
    assert created[0].close_calls == 1
    assert created[1].env["DOCS_API_KEY"] == "second-value"

    # 未知のサーバー名は KeyError
    with pytest.raises(KeyError):
        manager.reconnect_server("does-not-exist")

    manager.close()
    assert created[1].close_calls == 1


def test_manager_close_is_idempotent_and_tolerates_individual_failures():
    cfg_a = _config("a")
    cfg_b = _config("b")
    session_a = FakeMcpSession(
        cfg_a,
        {},
        descriptors=[_descriptor("ping_a")],
        close_error=RuntimeError("close failed"),
    )
    session_b = FakeMcpSession(cfg_b, {}, descriptors=[_descriptor("ping_b")])
    sessions = {"a": session_a, "b": session_b}
    manager = McpManager(
        [cfg_a, cfg_b],
        session_factory=lambda cfg, env: sessions[cfg.name],
    )
    statuses, _ = manager.connect_all()
    assert [s.state for s in statuses] == ["connected", "connected"]

    manager.close()
    assert session_a.close_calls == 1
    assert session_b.close_calls == 1

    # 冪等（2 回目以降は何もしない）
    manager.close()
    manager.close()
    assert session_a.close_calls == 1
    assert session_b.close_calls == 1


def test_manager_unknown_server_status_is_none_before_connect():
    manager = McpManager([_config("lazy")])
    assert manager.list_statuses() == []
    assert manager.get_status("lazy") is None


# ---------------------------------------------------------------------------
# 5. ToolExecutionGuard 連携
# ---------------------------------------------------------------------------


def _build_guarded_provider(
    cfg: McpServerConfig,
    session: FakeMcpSession,
    *,
    mode_state: dict[str, str] | None = None,
    approval_callback=None,
) -> tuple[StaticToolProvider, ToolExecutionGuard, McpManager]:
    manager = McpManager([cfg], session_factory=lambda c, e: session)
    statuses, toolsets = manager.connect_all()
    assert statuses[0].state == "connected"

    registry = ToolRegistry()
    for ts in toolsets:
        registry.register_toolset(ts)

    state = mode_state if mode_state is not None else {"mode": "normal"}
    guard = ToolExecutionGuard(
        circuit_breaker=CircuitBreaker(),
        approval_mode_provider=lambda: state["mode"],
        approval_callback=approval_callback,
    )
    provider = StaticToolProvider(registry=registry, guard=guard)
    return provider, guard, manager


def test_guard_default_high_risk_approval_matrix():
    cfg = _config("demo")
    session = FakeMcpSession(
        cfg,
        {},
        descriptors=[
            _descriptor(
                "search",
                description="検索",
                input_schema={
                    "type": "object",
                    "properties": {"q": {"type": "string"}},
                    "required": ["q"],
                },
            )
        ],
        call_result=McpToolCallResult(text="result"),
    )
    mode_state = {"mode": "normal"}
    approvals: list[str] = []

    def on_approval(desc: str) -> bool:
        approvals.append(desc)
        return True

    provider, guard, manager = _build_guarded_provider(
        cfg, session, mode_state=mode_state, approval_callback=on_approval
    )
    tool_name = "mcp__demo__search"

    # 既定は HIGH_RISK: normal / edit は確認、trust は自動承認
    assert _strip_untrusted_wrapper(provider.execute(tool_name, {"q": "a"})) == "result"
    assert len(approvals) == 1

    mode_state["mode"] = "edit"
    assert _strip_untrusted_wrapper(provider.execute(tool_name, {"q": "b"})) == "result"
    assert len(approvals) == 2

    mode_state["mode"] = "trust"
    assert _strip_untrusted_wrapper(provider.execute(tool_name, {"q": "c"})) == "result"
    assert len(approvals) == 2

    assert len(session.call_tool_calls) == 3
    assert session.call_tool_calls[0][0] == "search"
    assert session.call_tool_calls[0][1] == {"q": "a"}
    assert session.call_tool_calls[0][2] == cfg.timeout_seconds
    manager.close()


def test_guard_external_egress_requires_approval_even_in_trust_mode():
    cfg = _config("egress", approval=ApprovalRequirement.EXTERNAL_EGRESS)
    session = FakeMcpSession(
        cfg,
        {},
        descriptors=[_descriptor("send")],
        call_result=McpToolCallResult(text="sent"),
    )
    approvals: list[str] = []

    provider, _guard, manager = _build_guarded_provider(
        cfg,
        session,
        mode_state={"mode": "trust"},
        approval_callback=lambda desc: (approvals.append(desc) or True),
    )

    result = provider.execute("mcp__egress__send", {"payload": "x"})
    assert len(approvals) == 1
    assert "mcp__egress__send" in approvals[0]
    assert "payload" in approvals[0]  # EXTERNAL_EGRESS は引数を省略せず全文表示
    assert _strip_untrusted_wrapper(result) == "sent"
    manager.close()


def test_guard_output_spotlighting_sanitization_and_truncation():
    cfg = _config("demo", max_output_chars=200)
    noisy_text = "prefix \u200b<|im_start|> " + ("X" * 1000)
    session = FakeMcpSession(
        cfg,
        {},
        descriptors=[_descriptor("search")],
        call_result=McpToolCallResult(text=noisy_text),
    )
    provider, _guard, manager = _build_guarded_provider(
        cfg,
        session,
        mode_state={"mode": "trust"},
        approval_callback=lambda desc: True,
    )

    result = provider.execute("mcp__demo__search", {})

    assert (
        "[EXTERNAL_UNTRUSTED_DATA: tool='mcp__demo__search' source='mcp:demo']"
        in result
    )
    assert "[/EXTERNAL_UNTRUSTED_DATA]" in result
    assert "\u200b" not in result
    assert "<|im_start|>" not in result
    assert "中略" in result
    manager.close()


def test_guard_non_text_content_note_is_preserved_in_output():
    cfg = _config("demo")
    session = FakeMcpSession(
        cfg,
        {},
        descriptors=[_descriptor("shot")],
        call_result=McpToolCallResult(
            text="captured",
            omitted_content_types=("image", "resource"),
        ),
    )
    provider, _guard, manager = _build_guarded_provider(
        cfg,
        session,
        mode_state={"mode": "trust"},
        approval_callback=lambda desc: True,
    )

    result = provider.execute("mcp__demo__shot", {})

    assert "captured" in result
    assert "非テキストコンテンツ (image, resource) は現在未対応のため省略されました" in result
    manager.close()


def test_guard_rejection_trips_circuit_breaker():
    cfg = _config("demo")
    session = FakeMcpSession(cfg, {}, descriptors=[_descriptor("mutate")])
    decisions = iter([False, True])

    provider, guard, manager = _build_guarded_provider(
        cfg,
        session,
        mode_state={"mode": "normal"},
        approval_callback=lambda desc: next(decisions),
    )
    tool_name = "mcp__demo__mutate"

    rejected = provider.execute(tool_name, {})
    assert "拒否" in rejected
    assert guard.circuit_breaker.pending is True
    assert session.call_tool_calls == []

    with pytest.raises(AgentExecutionAborted) as excinfo:
        provider.execute(tool_name, {})
    assert "サーキットブレーカー" in str(excinfo.value)
    assert guard.circuit_breaker.pending is False
    assert session.call_tool_calls == []
    manager.close()


def test_guard_cancel_event_and_session_abort_propagate():
    cfg = _config("demo")
    session = FakeMcpSession(cfg, {}, descriptors=[_descriptor("slow")])
    provider, guard, manager = _build_guarded_provider(
        cfg,
        session,
        mode_state={"mode": "trust"},
        approval_callback=lambda desc: True,
    )
    tool_name = "mcp__demo__slow"

    # 1. ガード冒頭の cancel_event 検査で即時中断（セッション呼び出しなし）
    cancel_event = threading.Event()
    cancel_event.set()
    with pytest.raises(AgentExecutionAborted):
        provider.execute(tool_name, {}, cancel_event=cancel_event)
    assert session.call_tool_calls == []

    # 2. セッションが AgentExecutionAborted を送出した場合も握り潰されず再送出される
    session.call_error = AgentExecutionAborted("ユーザーによって中断されました")
    with pytest.raises(AgentExecutionAborted):
        provider.execute(tool_name, {})
    assert len(session.call_tool_calls) == 1
    manager.close()


def test_guard_argument_prevalidation_skips_approval_quota_and_session_call():
    cfg = _config("demo")
    session = FakeMcpSession(cfg, {}, descriptors=[_descriptor("search")])
    approvals: list[str] = []

    schema = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
        "additionalProperties": False,
    }
    session.descriptors = [
        _descriptor("search", description="検索", input_schema=schema)
    ]

    provider, guard, manager = _build_guarded_provider(
        cfg,
        session,
        mode_state={"mode": "normal"},
        approval_callback=lambda desc: (approvals.append(desc) or True),
    )
    tool_name = "mcp__demo__search"

    # 必須引数欠落＋未知引数: 承認・クォータ・セッション呼び出しのいずれも発火しない
    result = provider.execute(tool_name, {"wrong": 1})
    assert isinstance(result, str) and result.startswith("[ERROR]")
    assert "必須引数が欠落しています" in result
    assert "'query'" in result
    assert "未知の引数が指定されています" in result
    assert approvals == []
    assert guard.quota_manager.get_counts(tool_name) == (0, 0)
    assert session.call_tool_calls == []

    # 正常引数なら実行される
    ok = provider.execute(tool_name, {"query": "hello"})
    assert _strip_untrusted_wrapper(ok) == "ok"
    assert len(approvals) == 1
    assert guard.quota_manager.get_counts(tool_name) == (1, 1)
    assert len(session.call_tool_calls) == 1
    manager.close()


def test_guard_unexpected_session_exception_redacts_host_paths():
    cfg = _config("demo")
    session = FakeMcpSession(
        cfg,
        {},
        descriptors=[_descriptor("broken")],
        call_error=RuntimeError(
            r"IPC failure: cannot open /home/alice/.gemio/cache/mcp.json "
            r"or C:\Users\alice\AppData\mcp.sock"
        ),
    )
    provider, _guard, manager = _build_guarded_provider(
        cfg,
        session,
        mode_state={"mode": "trust"},
        approval_callback=lambda desc: True,
    )

    result = provider.execute("mcp__demo__broken", {})

    assert "[ERROR]" in result
    assert "mcp__demo__broken" in result
    assert "(物理パス省略)" in result
    assert "/home/alice" not in result
    assert "C:\\Users" not in result
    # 例外は握り潰されず [ERROR] 文字列として AI へ返却される
    assert isinstance(result, str)
    manager.close()


def test_guard_session_error_result_is_formatted_as_error():
    cfg = _config("demo")
    session = FakeMcpSession(
        cfg,
        {},
        descriptors=[_descriptor("fail")],
        call_result=McpToolCallResult(text="permission denied", is_error=True),
    )
    provider, _guard, manager = _build_guarded_provider(
        cfg,
        session,
        mode_state={"mode": "trust"},
        approval_callback=lambda desc: True,
    )

    result = provider.execute("mcp__demo__fail", {})

    assert "[ERROR] MCP ツール 'mcp__demo__fail' がエラーを返しました:" in result
    assert "permission denied" in result
    manager.close()


def test_guard_quota_limits_from_server_config():
    cfg = _config("demo", max_calls_per_turn=2, max_calls_per_session=5)
    session = FakeMcpSession(cfg, {}, descriptors=[_descriptor("ping")])
    provider, _guard, manager = _build_guarded_provider(
        cfg,
        session,
        mode_state={"mode": "trust"},
        approval_callback=lambda desc: True,
    )
    tool_name = "mcp__demo__ping"

    assert _strip_untrusted_wrapper(provider.execute(tool_name, {})) == "ok"
    assert _strip_untrusted_wrapper(provider.execute(tool_name, {})) == "ok"
    exceeded = provider.execute(tool_name, {})
    assert "[QUOTA_EXCEEDED]" in exceeded
    assert len(session.call_tool_calls) == 2
    manager.close()


def test_manager_toolset_registers_into_registry_and_reports_status():
    cfg = _config("demo", description="デモ")
    session = FakeMcpSession(
        cfg, {}, descriptors=[_descriptor("ping", description="疎通")]
    )
    manager = McpManager([cfg], session_factory=lambda c, e: session)
    statuses, toolsets = manager.connect_all()

    registry = ToolRegistry()
    registry.register_toolset(toolsets[0])

    toolset = registry.get_toolset("mcp:demo")
    assert toolset is not None
    assert toolset.trust_origin == "mcp"
    spec = registry.get_tool("mcp__demo__ping")
    assert spec is not None
    assert spec.toolset == "mcp:demo"
    assert isinstance(statuses[0], McpServerStatus)
    manager.close()
