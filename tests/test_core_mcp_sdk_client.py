"""
`gemio.core.mcp.sdk_client`（公式 `mcp` SDK 境界アダプタ）の単体テスト。

プロジェクト内で唯一 `mcp` SDK をインポート・モックする境界テストです。
実 MCP サーバープロセス・ネットワーク・Docker には一切依存せず、`stdio_client` と
`ClientSession` をフェイクへ差し替えてオフラインで完結します。
"""

import asyncio
from contextlib import asynccontextmanager
import io
import itertools
import os
import threading
from types import SimpleNamespace
from typing import Any, Callable

import pytest
from mcp import StdioServerParameters, types as mcp_types

from gemio.core.exceptions import AgentExecutionAborted
from gemio.core.mcp import McpConnectionError, McpManager, McpServerConfig
from gemio.core.mcp import sdk_client as sdk_client_module
from gemio.core.mcp.sdk_client import McpSdkStdioSession

DUMMY_SECRET_VALUE = "DUMMY_DOCS_API_KEY_VALUE_SHOULD_NEVER_LEAK"
DUMMY_BINARY_PAYLOAD = "DUMMY_BASE64_PAYLOAD_SHOULD_NEVER_APPEAR"


# ---------------------------------------------------------------------------
# テスト用フェイク SDK（stdio_client / ClientSession 差し替え）
# ---------------------------------------------------------------------------


class FakeSdk:
    """
    `mcp` SDK の `stdio_client` と `ClientSession` を差し替えるフェイク実装。

    `stdio_client` は非同期コンテキストマネージャ、`ClientSession` は
    非同期コンテキストマネージャ兼クライアントとして振る舞います。
    """

    def __init__(self) -> None:
        self.stdio_calls: list[tuple[Any, Any]] = []
        self.stdio_entered = 0
        self.stdio_exited = 0
        self.stdio_error: BaseException | None = None

        self.sessions: list[Any] = []
        self.session_exited = 0
        self.session_exit_error: BaseException | None = None

        self.initialize_error: BaseException | None = None
        self.initialize_delay = 0.0

        self.list_tools_delay = 0.0
        self.list_tools_error: BaseException | None = None
        self.list_tools_handler: Callable[[str | None], Any] | None = None

        self.call_tool_delay = 0.0
        self.call_tool_error: BaseException | None = None
        self.call_tool_result: Any = mcp_types.CallToolResult(content=[])
        self.call_tool_handler: Callable[[str, dict[str, Any]], Any] | None = None
        self.call_tool_started = threading.Event()

    @asynccontextmanager
    async def stdio_client(self, server: Any, errlog: Any = None):
        """`mcp.client.stdio.stdio_client` のフェイク。"""
        self.stdio_calls.append((server, errlog))
        if self.stdio_error is not None:
            raise self.stdio_error
        self.stdio_entered += 1
        try:
            yield ("fake-read-stream", "fake-write-stream")
        finally:
            self.stdio_exited += 1

    def make_client_session_class(self) -> type:
        """`mcp.ClientSession` のフェイククラスを生成します。"""
        sdk = self

        class FakeClientSession:
            def __init__(self, read_stream: Any, write_stream: Any) -> None:
                self.read_stream = read_stream
                self.write_stream = write_stream
                self.initialize_calls = 0
                self.list_tools_calls: list[str | None] = []
                self.call_tool_calls: list[tuple[str, dict[str, Any]]] = []
                self.exit_calls = 0
                sdk.sessions.append(self)

            async def __aenter__(self) -> "FakeClientSession":
                return self

            async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
                self.exit_calls += 1
                sdk.session_exited += 1
                if sdk.session_exit_error is not None:
                    raise sdk.session_exit_error
                return False

            async def initialize(self) -> Any:
                self.initialize_calls += 1
                if sdk.initialize_delay:
                    await asyncio.sleep(sdk.initialize_delay)
                if sdk.initialize_error is not None:
                    raise sdk.initialize_error
                return SimpleNamespace(
                    server_info=SimpleNamespace(name="fake-mcp-server")
                )

            async def list_tools(self, *, params: Any = None) -> Any:
                cursor = getattr(params, "cursor", None)
                self.list_tools_calls.append(cursor)
                if sdk.list_tools_delay:
                    await asyncio.sleep(sdk.list_tools_delay)
                if sdk.list_tools_error is not None:
                    raise sdk.list_tools_error
                if sdk.list_tools_handler is not None:
                    return sdk.list_tools_handler(cursor)
                return mcp_types.ListToolsResult(tools=[])

            async def call_tool(
                self, name: str, arguments: dict[str, Any] | None = None, **kwargs: Any
            ) -> Any:
                self.call_tool_calls.append((name, dict(arguments or {})))
                sdk.call_tool_started.set()
                if sdk.call_tool_handler is not None:
                    result = sdk.call_tool_handler(name, dict(arguments or {}))
                    if asyncio.iscoroutine(result):
                        return await result
                    return result
                if sdk.call_tool_delay:
                    await asyncio.sleep(sdk.call_tool_delay)
                if sdk.call_tool_error is not None:
                    raise sdk.call_tool_error
                return sdk.call_tool_result

        return FakeClientSession


@pytest.fixture()
def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> FakeSdk:
    """`sdk_client` モジュールの `stdio_client` / `ClientSession` をフェイクへ差し替えます。"""
    sdk = FakeSdk()
    monkeypatch.setattr(sdk_client_module, "stdio_client", sdk.stdio_client)
    monkeypatch.setattr(
        sdk_client_module, "ClientSession", sdk.make_client_session_class()
    )
    return sdk


def _config(**kwargs: Any) -> McpServerConfig:
    base: dict[str, Any] = {
        "name": "demo",
        "command": "uvx",
        "args": ("mcp-demo",),
        "connect_timeout_seconds": 5.0,
        "timeout_seconds": 5.0,
    }
    base.update(kwargs)
    return McpServerConfig(**base)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 1. connect()
# ---------------------------------------------------------------------------


def test_connect_builds_stdio_server_parameters_and_initializes(fake_sdk: FakeSdk):
    cfg = _config(args=("mcp-demo", "--flag"))
    session = McpSdkStdioSession(cfg, {"PATH": "/usr/bin", "DEMO_TOKEN": "DUMMY"})

    session.connect()
    try:
        assert len(fake_sdk.stdio_calls) == 1
        params, errlog = fake_sdk.stdio_calls[0]

        # StdioServerParameters はキーワード引数専用シグネチャで構築される
        assert isinstance(params, StdioServerParameters)
        assert params.command == "uvx"
        assert params.args == ["mcp-demo", "--flag"]
        assert params.env == {"PATH": "/usr/bin", "DEMO_TOKEN": "DUMMY"}

        # 既定の errlog は実ファイル記述子（fileno()）を持つ os.devnull のファイルオブジェクト
        assert hasattr(errlog, "fileno")
        errlog.fileno()  # StringIO 等では送出されるため、実ファイルであることを確認
        assert getattr(errlog, "name", "") == os.devnull
        assert errlog.closed is False

        assert fake_sdk.stdio_entered == 1
        assert len(fake_sdk.sessions) == 1
        sdk_session = fake_sdk.sessions[0]
        assert sdk_session.read_stream == "fake-read-stream"
        assert sdk_session.write_stream == "fake-write-stream"
        assert sdk_session.initialize_calls == 1
        assert session.is_connected is True
    finally:
        session.close()

    # close() で AsyncExitStack・イベントループスレッド・自前 errlog が解放される
    assert fake_sdk.sessions[0].exit_calls == 1
    assert fake_sdk.stdio_exited == 1
    assert errlog.closed is True
    assert session.is_connected is False
    assert session._loop_thread is None
    assert session._errlog is None


def test_connect_uses_provided_errlog_without_closing_it(fake_sdk: FakeSdk):
    user_errlog = io.StringIO()
    session = McpSdkStdioSession(_config(), {}, errlog=user_errlog)

    session.connect()
    try:
        assert fake_sdk.stdio_calls[0][1] is user_errlog
    finally:
        session.close()

    # 呼び出し側が渡した errlog は閉じない
    assert user_errlog.closed is False


def test_connect_twice_closes_previous_session(fake_sdk: FakeSdk):
    session = McpSdkStdioSession(_config(), {})

    session.connect()
    session.connect()
    try:
        assert len(fake_sdk.sessions) == 2
        assert fake_sdk.sessions[0].exit_calls == 1
        assert fake_sdk.sessions[1].exit_calls == 0
        assert fake_sdk.stdio_exited == 1
        assert session.is_connected is True
    finally:
        session.close()

    assert fake_sdk.sessions[1].exit_calls == 1
    assert fake_sdk.stdio_exited == 2


def test_connect_rejects_unsupported_transport(fake_sdk: FakeSdk):
    cfg = _config(transport="sse")
    session = McpSdkStdioSession(cfg, {})

    with pytest.raises(McpConnectionError) as excinfo:
        session.connect()

    assert "stdio" in str(excinfo.value)
    assert fake_sdk.stdio_calls == []


# ---------------------------------------------------------------------------
# 2. connect() の失敗・タイムアウト
# ---------------------------------------------------------------------------


def test_connect_timeout_raises_connection_error_and_cleans_up(fake_sdk: FakeSdk):
    fake_sdk.initialize_delay = 30.0
    cfg = _config(connect_timeout_seconds=0.25)
    session = McpSdkStdioSession(cfg, {}, close_timeout_seconds=0.25)

    with pytest.raises(McpConnectionError) as excinfo:
        session.connect()

    message = str(excinfo.value)
    assert "タイムアウト" in message
    assert "demo" in message
    # 即座にクリーンアップされる（AsyncExitStack・スレッド・自前 errlog）
    assert fake_sdk.stdio_exited == 1
    assert fake_sdk.session_exited == 1
    assert session.is_connected is False
    assert session._loop_thread is None
    assert session._errlog is None


def test_connect_failure_redacts_host_paths(fake_sdk: FakeSdk):
    fake_sdk.initialize_error = OSError(
        "spawn failed: /home/alice/.local/bin/uvx is not executable"
    )
    session = McpSdkStdioSession(_config(), {}, close_timeout_seconds=0.5)

    with pytest.raises(McpConnectionError) as excinfo:
        session.connect()

    message = str(excinfo.value)
    assert "OSError" in message
    assert "(物理パス省略)" in message
    assert "/home/alice" not in message
    assert fake_sdk.stdio_exited == 1
    assert session.is_connected is False
    assert session._loop_thread is None
    assert session._errlog is None


def test_connect_spawn_failure_redacts_windows_paths(fake_sdk: FakeSdk):
    fake_sdk.stdio_error = OSError(
        r"spawn failed: C:\Users\alice\AppData\Local\uv\uvx.exe not found"
    )
    session = McpSdkStdioSession(_config(), {}, close_timeout_seconds=0.5)

    with pytest.raises(McpConnectionError) as excinfo:
        session.connect()

    message = str(excinfo.value)
    assert "(物理パス省略)" in message
    assert "C:\\Users" not in message
    assert session._loop_thread is None
    assert session._errlog is None


# ---------------------------------------------------------------------------
# 3. list_tools()
# ---------------------------------------------------------------------------


def test_list_tools_converts_descriptors_with_schema_compat(fake_sdk: FakeSdk):
    original_schema = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    }
    fake_sdk.list_tools_handler = lambda cursor: SimpleNamespace(
        tools=[
            # mcp 2.x の snake_case フィールド
            mcp_types.Tool(
                name="search_docs",
                description="ドキュメントを検索します。",
                input_schema=original_schema,
            ),
            # v1 互換 camelCase 属性のみを持つモック
            SimpleNamespace(
                name="get_doc",
                description=None,
                inputSchema={
                    "type": "object",
                    "properties": {"id": {"type": "string"}},
                },
            ),
            # 説明・スキーマなし
            SimpleNamespace(name="ping"),
            # 名前が空の不正エントリはスキップされる
            SimpleNamespace(name="", description="ignored"),
        ],
        next_cursor=None,
    )

    session = McpSdkStdioSession(_config(), {})
    session.connect()
    try:
        descriptors = session.list_tools()
    finally:
        session.close()

    assert [d.raw_name for d in descriptors] == ["search_docs", "get_doc", "ping"]
    assert all(d.registered_name == "" for d in descriptors)
    assert descriptors[0].description == "ドキュメントを検索します。"
    assert descriptors[0].input_schema == original_schema
    assert descriptors[1].description == ""
    assert descriptors[1].input_schema == {
        "type": "object",
        "properties": {"id": {"type": "string"}},
    }
    assert descriptors[2].description == ""
    assert descriptors[2].input_schema == {"type": "object", "properties": {}}

    # 返却スキーマはディープコピーであり、SDK 側オブジェクトと共有されない
    assert descriptors[0].input_schema is not None
    descriptors[0].input_schema["properties"]["injected"] = {"type": "string"}
    assert "injected" not in original_schema["properties"]


def test_list_tools_paginates_with_next_cursor(fake_sdk: FakeSdk):
    pages: dict[str | None, Any] = {
        None: SimpleNamespace(
            tools=[SimpleNamespace(name="tool_a")], next_cursor="page-2"
        ),
        "page-2": SimpleNamespace(
            tools=[SimpleNamespace(name="tool_b")], nextCursor="page-3"
        ),
        "page-3": SimpleNamespace(tools=[SimpleNamespace(name="tool_c")]),
    }
    fake_sdk.list_tools_handler = lambda cursor: pages[cursor]

    session = McpSdkStdioSession(_config(), {})
    session.connect()
    try:
        descriptors = session.list_tools()
        requested_cursors = list(fake_sdk.sessions[0].list_tools_calls)
    finally:
        session.close()

    assert [d.raw_name for d in descriptors] == ["tool_a", "tool_b", "tool_c"]
    assert requested_cursors == [None, "page-2", "page-3"]


def test_list_tools_stops_on_repeated_cursor(fake_sdk: FakeSdk):
    fake_sdk.list_tools_handler = lambda cursor: SimpleNamespace(
        tools=[SimpleNamespace(name="looping")], next_cursor="same-cursor"
    )

    session = McpSdkStdioSession(_config(), {})
    session.connect()
    try:
        descriptors = session.list_tools()
        requested_cursors = list(fake_sdk.sessions[0].list_tools_calls)
    finally:
        session.close()

    # 既出カーソルの再提示で打ち切られる（無限ループしない）
    assert requested_cursors == [None, "same-cursor"]
    assert [d.raw_name for d in descriptors] == ["looping", "looping"]


def test_list_tools_stops_at_page_cap(fake_sdk: FakeSdk):
    counter = itertools.count(1)
    fake_sdk.list_tools_handler = lambda cursor: SimpleNamespace(
        tools=[], next_cursor=f"cursor-{next(counter)}"
    )

    session = McpSdkStdioSession(_config(), {})
    session.connect()
    try:
        assert session.list_tools() == []
        requested_cursors = list(fake_sdk.sessions[0].list_tools_calls)
    finally:
        session.close()

    assert len(requested_cursors) == sdk_client_module._MAX_LIST_TOOLS_PAGES


def test_list_tools_and_call_tool_require_connection(fake_sdk: FakeSdk):
    session = McpSdkStdioSession(_config(), {})

    with pytest.raises(McpConnectionError):
        session.list_tools()
    with pytest.raises(McpConnectionError):
        session.call_tool("search_docs", {}, timeout_seconds=1.0)


def test_list_tools_timeout_raises_connection_error(fake_sdk: FakeSdk):
    fake_sdk.list_tools_delay = 30.0
    session = McpSdkStdioSession(
        _config(connect_timeout_seconds=0.25), {}, close_timeout_seconds=0.25
    )
    session.connect()
    try:
        with pytest.raises(McpConnectionError) as excinfo:
            session.list_tools()
    finally:
        session.close()

    assert "タイムアウト" in str(excinfo.value)
    assert "demo" in str(excinfo.value)


def test_list_tools_error_is_redacted(fake_sdk: FakeSdk):
    fake_sdk.list_tools_error = RuntimeError(
        "connection lost while reading /home/alice/.gemio/mcp.sock"
    )
    session = McpSdkStdioSession(_config(), {})
    session.connect()
    try:
        with pytest.raises(McpConnectionError) as excinfo:
            session.list_tools()
    finally:
        session.close()

    message = str(excinfo.value)
    assert "(物理パス省略)" in message
    assert "/home/alice" not in message


# ---------------------------------------------------------------------------
# 4. call_tool() 正常系
# ---------------------------------------------------------------------------


def test_call_tool_joins_text_content_and_collects_omitted_types(fake_sdk: FakeSdk):
    fake_sdk.call_tool_result = mcp_types.CallToolResult(
        content=[
            mcp_types.TextContent(type="text", text="first line"),
            mcp_types.ImageContent(
                type="image", data=DUMMY_BINARY_PAYLOAD, mime_type="image/png"
            ),
            mcp_types.TextContent(type="text", text="second line"),
            mcp_types.AudioContent(
                type="audio", data=DUMMY_BINARY_PAYLOAD, mime_type="audio/wav"
            ),
            mcp_types.EmbeddedResource(
                type="resource",
                resource=mcp_types.TextResourceContents(
                    uri="file:///DUMMY_RESOURCE", text="embedded"
                ),
            ),
            mcp_types.ResourceLink(
                type="resource_link", name="link", uri="file:///DUMMY_LINK"
            ),
            # 重複する種類名は 1 回だけ記録される
            mcp_types.ImageContent(
                type="image", data=DUMMY_BINARY_PAYLOAD, mime_type="image/png"
            ),
        ],
        is_error=False,
    )

    session = McpSdkStdioSession(_config(), {})
    session.connect()
    try:
        result = session.call_tool(
            "search_docs", {"query": "mcp"}, timeout_seconds=5.0
        )
        call_records = list(fake_sdk.sessions[0].call_tool_calls)
    finally:
        session.close()

    assert result.text == "first line\nsecond line"
    assert result.is_error is False
    assert result.omitted_content_types == (
        "image",
        "audio",
        "resource",
        "resource_link",
    )
    # バイナリペイロードは結果へ一切展開されない
    assert DUMMY_BINARY_PAYLOAD not in result.text
    assert DUMMY_BINARY_PAYLOAD not in "".join(result.omitted_content_types)
    assert call_records == [("search_docs", {"query": "mcp"})]


def test_call_tool_propagates_is_error_from_sdk_result(fake_sdk: FakeSdk):
    fake_sdk.call_tool_result = mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text="permission denied")],
        is_error=True,
    )

    session = McpSdkStdioSession(_config(), {})
    session.connect()
    try:
        result = session.call_tool("mutate", {}, timeout_seconds=5.0)
    finally:
        session.close()

    assert result.is_error is True
    assert result.text == "permission denied"
    assert result.omitted_content_types == ()


def test_call_tool_reads_camel_case_aliases(fake_sdk: FakeSdk):
    fake_sdk.call_tool_result = SimpleNamespace(
        content=[
            SimpleNamespace(type="text", text="hello"),
            SimpleNamespace(type="image", data=DUMMY_BINARY_PAYLOAD),
        ],
        isError=True,
    )

    session = McpSdkStdioSession(_config(), {})
    session.connect()
    try:
        result = session.call_tool("search_docs", None, timeout_seconds=5.0)
    finally:
        session.close()

    assert result.text == "hello"
    assert result.is_error is True
    assert result.omitted_content_types == ("image",)
    # arguments=None は空辞書として SDK へ渡される
    assert fake_sdk.sessions[0].call_tool_calls == [("search_docs", {})]


def test_call_tool_empty_content_returns_empty_text(fake_sdk: FakeSdk):
    fake_sdk.call_tool_result = mcp_types.CallToolResult(content=[], is_error=False)

    session = McpSdkStdioSession(_config(), {})
    session.connect()
    try:
        result = session.call_tool("noop", {}, timeout_seconds=5.0)
    finally:
        session.close()

    assert result.text == ""
    assert result.is_error is False
    assert result.omitted_content_types == ()


# ---------------------------------------------------------------------------
# 5. call_tool() タイムアウト・中断・エラー
# ---------------------------------------------------------------------------


def _make_slow_handler(cancelled: threading.Event) -> Callable[[str, dict[str, Any]], Any]:
    async def _slow(name: str, arguments: dict[str, Any]) -> Any:
        try:
            await asyncio.sleep(30.0)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text="too late")]
        )

    return _slow


def test_call_tool_timeout_cancels_task_and_returns_error_result(fake_sdk: FakeSdk):
    cancelled = threading.Event()
    fake_sdk.call_tool_handler = _make_slow_handler(cancelled)

    session = McpSdkStdioSession(_config(), {})
    session.connect()
    try:
        result = session.call_tool("slow_tool", {}, timeout_seconds=0.25)

        assert result.is_error is True
        assert "タイムアウト" in result.text
        assert "slow_tool" in result.text
        assert cancelled.wait(timeout=2.0)

        # タイムアウト後もセッションは継続利用できる
        fake_sdk.call_tool_handler = None
        fake_sdk.call_tool_result = mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text="recovered")]
        )
        recovered = session.call_tool("slow_tool", {}, timeout_seconds=5.0)
    finally:
        session.close()

    assert recovered.is_error is False
    assert recovered.text == "recovered"


def test_call_tool_cancel_event_aborts_and_cancels_running_task(fake_sdk: FakeSdk):
    cancelled = threading.Event()
    fake_sdk.call_tool_handler = _make_slow_handler(cancelled)

    session = McpSdkStdioSession(_config(), {})
    session.connect()
    cancel_event = threading.Event()
    timer = threading.Timer(0.15, cancel_event.set)
    timer.start()
    try:
        with pytest.raises(AgentExecutionAborted) as excinfo:
            session.call_tool(
                "slow_tool",
                {},
                timeout_seconds=10.0,
                cancel_event=cancel_event,
            )
    finally:
        timer.cancel()
        session.close()

    assert "slow_tool" in str(excinfo.value)
    assert cancelled.wait(timeout=2.0)
    assert len(fake_sdk.sessions[0].call_tool_calls) == 1


def test_call_tool_cancel_event_already_set_aborts_immediately(fake_sdk: FakeSdk):
    fake_sdk.call_tool_result = mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text="never")]
    )
    session = McpSdkStdioSession(_config(), {})
    session.connect()
    cancel_event = threading.Event()
    cancel_event.set()
    try:
        with pytest.raises(AgentExecutionAborted):
            session.call_tool(
                "search_docs",
                {},
                timeout_seconds=5.0,
                cancel_event=cancel_event,
            )
    finally:
        session.close()


def test_call_tool_protocol_error_returns_redacted_error_result(fake_sdk: FakeSdk):
    async def _failing(name: str, arguments: dict[str, Any]) -> Any:
        raise RuntimeError(
            "connection lost while reading /home/alice/.gemio/mcp.sock"
        )

    fake_sdk.call_tool_handler = _failing

    session = McpSdkStdioSession(_config(), {})
    session.connect()
    try:
        result = session.call_tool("broken", {}, timeout_seconds=5.0)
    finally:
        session.close()

    assert result.is_error is True
    assert "(物理パス省略)" in result.text
    assert "/home/alice" not in result.text
    assert "broken" in result.text
    assert "RuntimeError" in result.text


def test_call_tool_sdk_aborted_exception_is_propagated(fake_sdk: FakeSdk):
    async def _aborting(name: str, arguments: dict[str, Any]) -> Any:
        raise AgentExecutionAborted("ユーザーによって中断されました")

    fake_sdk.call_tool_handler = _aborting

    session = McpSdkStdioSession(_config(), {})
    session.connect()
    try:
        with pytest.raises(AgentExecutionAborted):
            session.call_tool("aborting", {}, timeout_seconds=5.0)
    finally:
        session.close()


# ---------------------------------------------------------------------------
# 6. close()
# ---------------------------------------------------------------------------


def test_close_is_idempotent_and_safe_when_not_connected(fake_sdk: FakeSdk):
    session = McpSdkStdioSession(_config(), {})

    # 未接続時でも例外を送出しない
    session.close()
    session.close()
    assert fake_sdk.stdio_calls == []

    session.connect()
    session.close()
    session.close()
    session.close()

    assert fake_sdk.sessions[0].exit_calls == 1
    assert fake_sdk.stdio_exited == 1
    assert session.is_connected is False
    assert session._loop_thread is None
    assert session._errlog is None


def test_close_tolerates_exit_stack_failures(fake_sdk: FakeSdk):
    fake_sdk.session_exit_error = RuntimeError(
        "shutdown failed while closing /home/alice/.gemio/mcp.sock"
    )
    session = McpSdkStdioSession(_config(), {}, close_timeout_seconds=0.5)
    session.connect()

    # 終了処理中に例外が発生しても close() は例外を送出しない
    session.close()
    session.close()

    assert fake_sdk.sessions[0].exit_calls == 1
    assert fake_sdk.stdio_exited == 1
    assert session.is_connected is False
    assert session._loop_thread is None
    assert session._errlog is None


# ---------------------------------------------------------------------------
# 7. McpManager との遅延インポート結合
# ---------------------------------------------------------------------------


def test_manager_lazily_imports_sdk_client_and_runs_end_to_end(fake_sdk: FakeSdk):
    fake_sdk.list_tools_handler = lambda cursor: SimpleNamespace(
        tools=[
            SimpleNamespace(
                name="search_docs",
                description="ドキュメントを検索します。",
                input_schema={
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            )
        ],
        next_cursor=None,
    )
    fake_sdk.call_tool_result = mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text="search result")]
    )

    cfg = _config(
        name="docs",
        required_secrets=("DOCS_API_KEY",),
    )
    manager = McpManager(
        [cfg], secret_resolver={"DOCS_API_KEY": DUMMY_SECRET_VALUE}.get
    )

    statuses, toolsets = manager.connect_all()
    status, toolset = statuses[0], toolsets[0]

    assert status.state == "connected"
    assert status.tool_count == 1
    assert status.error_message == ""
    assert toolset.enabled is True
    assert [spec.name for spec in toolset.tools] == ["mcp__docs__search_docs"]

    # 遅延インポートされた `McpSdkStdioSession` が使用されている
    assert isinstance(manager._sessions["docs"], McpSdkStdioSession)
    params, errlog = fake_sdk.stdio_calls[0]
    assert params.command == "uvx"
    assert params.args == ["mcp-demo"]
    assert params.env["DOCS_API_KEY"] == DUMMY_SECRET_VALUE
    assert "GEMINI_API_KEY" not in params.env
    assert "OPENAI_API_KEY" not in params.env
    assert getattr(errlog, "name", "") == os.devnull

    # ツール実行（`call_tool`）まで SDK 境界経由で通る
    wrapper = toolset.tools[0].func
    assert wrapper(query="mcp") == "search result"
    assert fake_sdk.sessions[0].call_tool_calls == [
        ("search_docs", {"query": "mcp"})
    ]

    manager.close()
    manager.close()

    assert fake_sdk.sessions[0].exit_calls == 1
    assert fake_sdk.stdio_exited == 1

    # 終了後は未接続エラーが [ERROR] 文字列として返る（例外は外へ漏れない）
    after_close = wrapper(query="mcp")
    assert after_close.startswith("[ERROR]")
    assert "接続されていません" in after_close
