"""
公式 `mcp` Python SDK を用いた `stdio` クライアント境界アダプタ実装モジュール。

プロジェクト内で唯一 `mcp` SDK へ直接依存する境界モジュールです。
Gemio 本体の同期実行モデル（`ChatAgent` / `ToolProvider.execute()`）へ合わせるため、
専用の daemon スレッド上で `asyncio` イベントループを保持し、
`asyncio.run_coroutine_threadsafe()` により同期 API（`connect` / `list_tools` /
`call_tool` / `close`）へブリッジします。

設計上の要点:
- `stdio_client()` が保持する anyio タスクグループは「開始したタスクと同一タスク」で
  終了する必要があるため、セッションの生存期間全体を 1 つのランナータスク
  （`_run_session`）へ閉じ込め、`close()` 時はイベント通知またはキャンセルによって
  同一タスク内で `AsyncExitStack.aclose()` を実行します。
- サブプロセスの標準エラー出力（`errlog`）は端末表示を壊さないよう、既定では
  `os.devnull` を開いた実ファイルオブジェクトへ逃がし、`close()` で確実に閉じます。
- AI へ返却され得るすべてのエラーメッセージは `redact_mcp_error_text()` を通し、
  ホスト OS の物理パスを一切漏洩させません。
"""

import asyncio
from collections.abc import Mapping
from contextlib import AsyncExitStack, suppress
import copy
import logging
import os
import threading
from typing import Any, TextIO

from mcp import ClientSession, StdioServerParameters, types as mcp_types
from mcp.client.stdio import stdio_client

from gemio.core.exceptions import AgentExecutionAborted
from gemio.core.mcp.session import McpSessionClient
from gemio.core.mcp.types import (
    McpConnectionError,
    McpServerConfig,
    McpToolCallResult,
    McpToolDescriptor,
    redact_mcp_error_text,
)

logger = logging.getLogger(__name__)

#: `cancel_event` のポーリング監視間隔（秒）。
_CANCEL_POLL_INTERVAL_SECONDS = 0.05

#: `list_tools()` のページネーション上限（無限ループ防止）。
_MAX_LIST_TOOLS_PAGES = 50

#: イベントループスレッドの起動待ちタイムアウト（秒）。
_THREAD_START_TIMEOUT_SECONDS = 5.0

#: イベントループ停止・スレッド join の待機猶予（秒）。
_SHUTDOWN_GRACE_SECONDS = 2.0

#: タスクキャンセル後の完了待ち猶予（秒）。
_TASK_CANCEL_GRACE_SECONDS = 2.0

#: 既定の接続タイムアウト（秒）。`McpServerConfig.connect_timeout_seconds` の既定値と同一。
_DEFAULT_CONNECT_TIMEOUT_SECONDS = 15.0

#: 既定のツール実行タイムアウト（秒）。`McpServerConfig.timeout_seconds` の既定値と同一。
_DEFAULT_TOOL_TIMEOUT_SECONDS = 60.0

#: スキーマが取得できなかった場合に使用するフォールバック JSON Schema。
_FALLBACK_INPUT_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


def _read_attr(obj: Any, snake_name: str, camel_name: str) -> Any:
    """
    snake_case 属性を優先し、`None` / 未定義の場合に camelCase（v1 互換エイリアス）へ
    フォールバックして読み取ります。
    """
    value = getattr(obj, snake_name, None)
    if value is None:
        value = getattr(obj, camel_name, None)
    return value


def _coerce_timeout(raw: Any, *, default: float) -> float:
    """任意の値を正のタイムアウト秒へ安全に変換します（不正値は既定値へフォールバック）。"""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if value != value or value <= 0.0:  # NaN または 0 以下
        return default
    return value


def _consume_task_exception(task: "asyncio.Task[Any]") -> None:
    """タスクの例外を取得して「例外が取得されませんでした」警告を抑止します（例外は送出しません）。"""
    try:
        if task.done() and not task.cancelled():
            task.exception()
    except BaseException:
        pass


async def _cancel_and_await(task: "asyncio.Task[Any]") -> None:
    """進行中のタスクをキャンセルし、完了待ちの上で未処理例外を消費します。"""
    if not task.done():
        task.cancel()
        with suppress(BaseException):
            await asyncio.wait({task}, timeout=_TASK_CANCEL_GRACE_SECONDS)
    _consume_task_exception(task)


class McpSdkStdioSession(McpSessionClient):
    """
    公式 `mcp` Python SDK（`stdio` トランスポート）を用いた `McpSessionClient` 実装。

    専用の daemon スレッドで `asyncio` イベントループを保持し、同期 API から
    `stdio_client` / `ClientSession` を操作します。`connect` / `list_tools` /
    `call_tool` / `close` はすべてスレッドセーフ（内部ロックで直列化）です。
    """

    def __init__(
        self,
        config: McpServerConfig,
        env: Mapping[str, str] | None = None,
        *,
        errlog: TextIO | None = None,
        close_timeout_seconds: float = 5.0,
    ) -> None:
        """
        Args:
            config: 対象 MCP サーバーの接続設定。
            env: 子プロセスへ渡す最小権限の環境変数辞書（`None` の場合は空辞書）。
            errlog: サブプロセスの標準エラー出力先。未指定時は `os.devnull` を
                自前で開き、`close()` 時に閉じます（呼び出し側が渡した場合は閉じません）。
            close_timeout_seconds: `close()` 時の `AsyncExitStack.aclose()` 待機上限（秒）。
        """
        self._config = config
        self._env: dict[str, str] | None = dict(env) if env is not None else None
        self._user_errlog: TextIO | None = errlog
        self._errlog: TextIO | None = errlog
        self._owns_errlog = False
        self._close_timeout_seconds = _coerce_timeout(
            close_timeout_seconds, default=5.0
        )

        self._lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: threading.Thread | None = None
        self._runner_task: "asyncio.Task[Any] | None" = None
        self._close_event: asyncio.Event | None = None
        self._session: Any = None
        self._connected = False

    # ------------------------------------------------------------------
    # 公開プロパティ
    # ------------------------------------------------------------------

    @property
    def config(self) -> McpServerConfig:
        """対象 MCP サーバーの接続設定を返します。"""
        return self._config

    @property
    def is_connected(self) -> bool:
        """現在接続済み（初期化完了）であるかを返します。"""
        with self._lock:
            return self._connected and self._session is not None

    # ------------------------------------------------------------------
    # McpSessionClient 実装
    # ------------------------------------------------------------------

    def connect(self) -> None:
        """
        サーバープロセスを起動し、`initialize()` までのハンドシェイクを完了します。

        既に接続済みの場合は旧セッションを安全に閉じてから再接続します。

        Raises:
            McpConnectionError: 起動・接続・初期化の失敗またはタイムアウト時。
                メッセージは物理パス秘匿済みです。
        """
        with self._lock:
            # 既存接続（および前回の残骸）を確実に解放してから接続する
            self._shutdown()

            transport = getattr(self._config, "transport", "stdio")
            if transport != "stdio":
                raise McpConnectionError(
                    "現在のバージョンでは transport = 'stdio' のみ対応しています。"
                )

            params = self._build_server_parameters()
            errlog = self._resolve_errlog()

            try:
                loop = self._start_loop_thread()
            except Exception as err:
                self._shutdown()
                raise McpConnectionError(
                    redact_mcp_error_text(
                        f"MCP サーバー '{self._config.name}' の接続用スレッドを"
                        f"開始できませんでした: {type(err).__name__}: {err}"
                    )
                ) from err

            self._loop = loop
            timeout = self._connect_timeout_seconds()
            try:
                future = asyncio.run_coroutine_threadsafe(
                    self._start_session(params, errlog), loop
                )
                future.result(timeout=timeout)
            except TimeoutError as err:
                self._shutdown()
                raise McpConnectionError(
                    redact_mcp_error_text(
                        f"MCP サーバー '{self._config.name}' への接続が"
                        f"タイムアウトしました（{timeout:g} 秒）。"
                    )
                ) from err
            except McpConnectionError:
                self._shutdown()
                raise
            except Exception as err:
                self._shutdown()
                raise McpConnectionError(
                    redact_mcp_error_text(
                        f"MCP サーバー '{self._config.name}' への接続に失敗しました: "
                        f"{type(err).__name__}: {err}"
                    )
                ) from err

            self._connected = True

    def list_tools(self) -> list[McpToolDescriptor]:
        """
        サーバーが申告するツール一覧を取得し、中立型 `McpToolDescriptor` のリストで返します。

        `next_cursor`（または v1 互換 `nextCursor`）が返された場合は後続ページも取得します。

        Raises:
            McpConnectionError: 未接続時、タイムアウト時、または取得失敗時
                （メッセージは物理パス秘匿済み）。
        """
        session, loop = self._require_connection()
        timeout = self._connect_timeout_seconds()
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._list_tools_async(session, timeout), loop
            )
        except Exception as err:
            raise McpConnectionError(
                redact_mcp_error_text(
                    f"MCP サーバー '{self._config.name}' のツール一覧取得を"
                    f"開始できませんでした: {type(err).__name__}: {err}"
                )
            ) from err

        try:
            return future.result(timeout=timeout + _SHUTDOWN_GRACE_SECONDS)
        except TimeoutError as err:
            future.cancel()
            raise McpConnectionError(
                redact_mcp_error_text(
                    f"MCP サーバー '{self._config.name}' のツール一覧取得が"
                    f"タイムアウトしました（{timeout:g} 秒）。"
                )
            ) from err
        except McpConnectionError:
            raise
        except Exception as err:
            raise McpConnectionError(
                redact_mcp_error_text(
                    f"MCP サーバー '{self._config.name}' のツール一覧取得に失敗しました: "
                    f"{type(err).__name__}: {err}"
                )
            ) from err

    def call_tool(
        self,
        raw_tool_name: str,
        arguments: dict[str, Any],
        *,
        timeout_seconds: float,
        cancel_event: threading.Event | None = None,
    ) -> McpToolCallResult:
        """
        指定ツールを同期的に実行し、正規化済みの `McpToolCallResult` を返します。

        `cancel_event` が発火した場合は進行中のタスクをキャンセルし、
        `AgentExecutionAborted` を送出します（握り潰しません）。
        タイムアウト・通信切断・プロトコル例外時は、物理パス秘匿済みの
        エラーメッセージを持つ `McpToolCallResult(is_error=True)` を返します。

        Raises:
            McpConnectionError: 未接続時。
            AgentExecutionAborted: `cancel_event` の発火による中断時。
        """
        session, loop = self._require_connection()
        timeout = _coerce_timeout(
            timeout_seconds, default=_DEFAULT_TOOL_TIMEOUT_SECONDS
        )
        safe_arguments = dict(arguments or {})

        try:
            future = asyncio.run_coroutine_threadsafe(
                self._call_tool_async(
                    session, raw_tool_name, safe_arguments, timeout, cancel_event
                ),
                loop,
            )
        except Exception as err:
            return McpToolCallResult(
                text=redact_mcp_error_text(
                    f"MCP ツール '{raw_tool_name}' の実行を開始できませんでした: "
                    f"{type(err).__name__}: {err}"
                ),
                is_error=True,
            )

        try:
            return future.result(timeout=timeout + _SHUTDOWN_GRACE_SECONDS)
        except AgentExecutionAborted:
            # ユーザー中断は絶対に握り潰さない
            raise
        except TimeoutError:
            future.cancel()
            return McpToolCallResult(
                text=redact_mcp_error_text(
                    f"MCP ツール '{raw_tool_name}' の実行がタイムアウトしました"
                    f"（{timeout:g} 秒）。"
                ),
                is_error=True,
            )
        except Exception as err:
            return McpToolCallResult(
                text=redact_mcp_error_text(
                    f"MCP ツール '{raw_tool_name}' の実行に失敗しました: "
                    f"{type(err).__name__}: {err}"
                ),
                is_error=True,
            )

    def close(self) -> None:
        """
        セッション・配下サブプロセス・イベントループスレッドを安全に終了します。

        冪等であり、未接続時・複数回呼び出し時・終了処理中の例外発生時でも
        例外を送出しません。
        """
        try:
            self._shutdown()
        except Exception:  # pragma: no cover - 防御的ガード
            logger.debug("MCP セッションの終了処理で例外を無視しました", exc_info=True)

    # ------------------------------------------------------------------
    # 設定・パラメータ構築
    # ------------------------------------------------------------------

    def _connect_timeout_seconds(self) -> float:
        """接続・`tools/list` 用タイムアウト（秒）を返します。"""
        return _coerce_timeout(
            getattr(self._config, "connect_timeout_seconds", None),
            default=_DEFAULT_CONNECT_TIMEOUT_SECONDS,
        )

    def _build_server_parameters(self) -> StdioServerParameters:
        """`StdioServerParameters` をキーワード引数専用シグネチャに従って構築します。"""
        return StdioServerParameters(
            command=self._config.command,
            args=list(self._config.args),
            env=dict(self._env) if self._env is not None else {},
        )

    def _resolve_errlog(self) -> TextIO:
        """
        サブプロセスの標準エラー出力先を返します。

        呼び出し側から `errlog` が渡されていない場合は、実ファイル記述子を持つ
        `os.devnull` のファイルオブジェクトを自前で開きます
        （`io.StringIO` は `fileno()` を持たず実サブプロセス起動時に失敗するため使用しません）。
        """
        if self._user_errlog is not None:
            self._errlog = self._user_errlog
            self._owns_errlog = False
            return self._user_errlog

        if self._errlog is None or getattr(self._errlog, "closed", False):
            self._errlog = open(os.devnull, "w", encoding="utf-8")
            self._owns_errlog = True
        return self._errlog

    def _close_owned_errlog(self) -> None:
        """自前で開いた `errlog` のみを閉じます（呼び出し側提供のものは閉じません）。"""
        if not self._owns_errlog:
            return
        errlog = self._errlog
        self._errlog = None
        self._owns_errlog = False
        if errlog is not None:
            try:
                errlog.close()
            except Exception:  # pragma: no cover - 防御的ガード
                logger.debug("errlog のクローズに失敗しました", exc_info=True)

    def _require_connection(self) -> tuple[Any, asyncio.AbstractEventLoop]:
        """接続済みであることを確認し、`(session, loop)` を返します。"""
        with self._lock:
            session = self._session
            loop = self._loop
            if (
                not self._connected
                or session is None
                or loop is None
                or loop.is_closed()
            ):
                raise McpConnectionError(
                    f"MCP サーバー '{self._config.name}' へ接続されていません。"
                    "先に connect() を呼び出してください。"
                )
            return session, loop

    # ------------------------------------------------------------------
    # 専用イベントループスレッド
    # ------------------------------------------------------------------

    def _start_loop_thread(self) -> asyncio.AbstractEventLoop:
        """daemon スレッド上で `asyncio` イベントループを開始し、そのループを返します。"""
        loop = asyncio.new_event_loop()
        ready = threading.Event()

        def _loop_runner() -> None:
            asyncio.set_event_loop(loop)
            ready.set()
            try:
                loop.run_forever()
            finally:
                try:
                    pending = [
                        task for task in asyncio.all_tasks(loop) if not task.done()
                    ]
                    for task in pending:
                        task.cancel()
                    if pending:
                        loop.run_until_complete(
                            asyncio.gather(*pending, return_exceptions=True)
                        )
                    loop.run_until_complete(loop.shutdown_asyncgens())
                except Exception:  # pragma: no cover - ループ終了時の防御的ガード
                    logger.debug("MCP イベントループの終了処理で例外を無視しました", exc_info=True)
                finally:
                    try:
                        loop.close()
                    except Exception:  # pragma: no cover - 防御的ガード
                        pass

        thread = threading.Thread(
            target=_loop_runner,
            name=f"gemio-mcp-{self._config.name}",
            daemon=True,
        )
        thread.start()
        ready.wait(timeout=_THREAD_START_TIMEOUT_SECONDS)
        self._loop_thread = thread
        return loop

    def _shutdown(self) -> None:
        """
        ランナータスク・イベントループスレッド・自前 `errlog` を安全に解放します。

        冪等であり、いかなる状態から呼ばれても例外を送出しません。
        """
        with self._lock:
            loop = self._loop
            thread = self._loop_thread
            runner = self._runner_task
            close_event = self._close_event

            self._connected = False
            self._session = None
            self._runner_task = None
            self._close_event = None
            self._loop = None
            self._loop_thread = None

            wait_timeout = self._close_timeout_seconds + _SHUTDOWN_GRACE_SECONDS
            try:
                if loop is not None and not loop.is_closed():
                    if loop.is_running() and (
                        runner is not None or close_event is not None
                    ):
                        try:
                            future = asyncio.run_coroutine_threadsafe(
                                self._shutdown_runner(runner, close_event), loop
                            )
                            future.result(timeout=wait_timeout)
                        except Exception:  # pragma: no cover - 終了処理の防御的ガード
                            logger.debug(
                                "MCP セッションの終了待機で例外を無視しました",
                                exc_info=True,
                            )
                    try:
                        loop.call_soon_threadsafe(loop.stop)
                    except Exception:  # pragma: no cover - 防御的ガード
                        pass
                if thread is not None and thread.is_alive():
                    thread.join(timeout=wait_timeout)
            finally:
                self._close_owned_errlog()

    async def _shutdown_runner(
        self,
        runner: "asyncio.Task[Any] | None",
        close_event: asyncio.Event | None,
    ) -> None:
        """イベントループ上でランナータスクの正常終了（同一タスク内の後始末）を待ちます。"""
        if close_event is not None:
            close_event.set()
        if runner is None:
            return

        if not runner.done():
            try:
                await asyncio.wait_for(
                    asyncio.shield(runner), timeout=self._close_timeout_seconds
                )
            except (TimeoutError, asyncio.CancelledError):
                # 時間内に終了しない場合はキャンセルし、同一タスク内で後始末を走らせる
                runner.cancel()
                with suppress(BaseException):
                    await asyncio.wait_for(
                        asyncio.shield(runner), timeout=_TASK_CANCEL_GRACE_SECONDS
                    )
            except BaseException:
                pass

        _consume_task_exception(runner)

    # ------------------------------------------------------------------
    # 非同期側実装（イベントループ上で実行）
    # ------------------------------------------------------------------

    async def _start_session(
        self, params: StdioServerParameters, errlog: TextIO
    ) -> None:
        """ランナータスクを起動し、接続・初期化の完了（または失敗）を待ちます。"""
        loop = asyncio.get_running_loop()
        ready: "asyncio.Future[None]" = loop.create_future()
        close_event = asyncio.Event()
        self._close_event = close_event
        self._runner_task = loop.create_task(
            self._run_session(ready, close_event, params, errlog)
        )
        await ready

    async def _run_session(
        self,
        ready: "asyncio.Future[None]",
        close_event: asyncio.Event,
        params: StdioServerParameters,
        errlog: TextIO,
    ) -> None:
        """
        セッションの生存期間全体を 1 タスクとして保持します。

        `stdio_client()` が内部で使う anyio タスクグループは開始タスクと同一タスクで
        終了する必要があるため、`AsyncExitStack` の開始と終了をこのタスク内で完結させます。
        """
        stack = AsyncExitStack()
        try:
            read_stream, write_stream = await stack.enter_async_context(
                stdio_client(params, errlog=errlog)
            )
            session = await stack.enter_async_context(
                ClientSession(read_stream, write_stream)
            )
            await session.initialize()
        except BaseException as err:
            with suppress(BaseException):
                await stack.aclose()
            if not ready.done():
                if isinstance(err, asyncio.CancelledError):
                    ready.cancel()
                else:
                    ready.set_exception(err)
            return

        self._session = session
        if not ready.done():
            ready.set_result(None)

        try:
            await close_event.wait()
        except asyncio.CancelledError:
            pass
        finally:
            self._connected = False
            self._session = None
            with suppress(BaseException):
                await stack.aclose()

    async def _list_tools_async(
        self, session: Any, timeout_seconds: float
    ) -> list[McpToolDescriptor]:
        """`tools/list` をページネーション込みで取得し、中立型へ変換します。"""
        descriptors: list[McpToolDescriptor] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        page_count = 0

        while True:
            page_count += 1
            if cursor is None:
                result = await asyncio.wait_for(
                    session.list_tools(), timeout=timeout_seconds
                )
            else:
                params = mcp_types.PaginatedRequestParams(cursor=cursor)
                result = await asyncio.wait_for(
                    session.list_tools(params=params), timeout=timeout_seconds
                )

            for raw_tool in getattr(result, "tools", None) or ():
                descriptor = self._convert_tool_descriptor(raw_tool)
                if descriptor is not None:
                    descriptors.append(descriptor)

            next_cursor = _read_attr(result, "next_cursor", "nextCursor")
            if not isinstance(next_cursor, str) or not next_cursor.strip():
                break
            if next_cursor in seen_cursors:
                # 既出カーソルの再提示は無限ループの原因になるため打ち切る
                break
            if page_count >= _MAX_LIST_TOOLS_PAGES:
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor

        return descriptors

    async def _call_tool_async(
        self,
        session: Any,
        raw_tool_name: str,
        arguments: dict[str, Any],
        timeout_seconds: float,
        cancel_event: threading.Event | None,
    ) -> McpToolCallResult:
        """`tools/call` を実行しつつ、タイムアウトと `cancel_event` を並行監視します。"""
        loop = asyncio.get_running_loop()
        task: "asyncio.Task[Any]" = asyncio.ensure_future(
            session.call_tool(raw_tool_name, arguments=arguments)
        )
        deadline = loop.time() + timeout_seconds

        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    await _cancel_and_await(task)
                    raise AgentExecutionAborted(
                        f"MCP ツール '{raw_tool_name}' の実行がユーザーによって中断されました。"
                    )

                remaining = deadline - loop.time()
                if remaining <= 0:
                    await _cancel_and_await(task)
                    return McpToolCallResult(
                        text=redact_mcp_error_text(
                            f"MCP ツール '{raw_tool_name}' の実行がタイムアウトしました"
                            f"（{timeout_seconds:g} 秒）。"
                        ),
                        is_error=True,
                    )

                await asyncio.wait(
                    {task},
                    timeout=min(_CANCEL_POLL_INTERVAL_SECONDS, remaining),
                )
                if task.done():
                    break
        except (AgentExecutionAborted, asyncio.CancelledError):
            await _cancel_and_await(task)
            raise
        except BaseException:
            await _cancel_and_await(task)
            raise

        if task.cancelled():
            return McpToolCallResult(
                text=redact_mcp_error_text(
                    f"MCP ツール '{raw_tool_name}' の実行が中断されました。"
                ),
                is_error=True,
            )

        error = task.exception()
        if error is not None:
            if isinstance(error, AgentExecutionAborted):
                # ユーザー中断は握り潰さず再送出する
                raise error
            return McpToolCallResult(
                text=redact_mcp_error_text(
                    f"MCP ツール '{raw_tool_name}' の実行に失敗しました: "
                    f"{type(error).__name__}: {error}"
                ),
                is_error=True,
            )

        return self._convert_call_result(task.result())

    # ------------------------------------------------------------------
    # SDK 型 → 中立型 変換
    # ------------------------------------------------------------------

    @staticmethod
    def _convert_tool_descriptor(raw_tool: Any) -> McpToolDescriptor | None:
        """SDK のツール定義を中立型 `McpToolDescriptor` へ変換します。"""
        raw_name = getattr(raw_tool, "name", None)
        if not isinstance(raw_name, str) or not raw_name.strip():
            return None

        raw_description = getattr(raw_tool, "description", None)
        description = (
            raw_description.strip() if isinstance(raw_description, str) else ""
        )

        raw_schema = _read_attr(raw_tool, "input_schema", "inputSchema")
        if isinstance(raw_schema, Mapping):
            input_schema: dict[str, Any] = copy.deepcopy(dict(raw_schema))
        else:
            input_schema = dict(_FALLBACK_INPUT_SCHEMA)

        return McpToolDescriptor(
            raw_name=raw_name,
            registered_name="",
            description=description,
            input_schema=input_schema,
        )

    @staticmethod
    def _convert_call_result(result: Any) -> McpToolCallResult:
        """SDK の `CallToolResult` を中立型 `McpToolCallResult` へ変換します。"""
        raw_contents = getattr(result, "content", None)
        contents = raw_contents if isinstance(raw_contents, (list, tuple)) else ()

        texts: list[str] = []
        omitted: list[str] = []
        for item in contents:
            content_type = getattr(item, "type", None)
            if content_type == "text":
                text = getattr(item, "text", None)
                if isinstance(text, str):
                    texts.append(text)
                continue
            if isinstance(content_type, str) and content_type:
                # 画像・音声・リソース等はバイナリを展開せず種類名のみ収集する
                if content_type not in omitted:
                    omitted.append(content_type)
                continue
            # `type` を持たない互換オブジェクトは `text` 属性の有無で判定する
            text = getattr(item, "text", None)
            if isinstance(text, str):
                texts.append(text)

        raw_is_error = _read_attr(result, "is_error", "isError")
        is_error = bool(raw_is_error) if raw_is_error is not None else False

        return McpToolCallResult(
            text="\n".join(texts),
            is_error=is_error,
            omitted_content_types=tuple(omitted),
        )


__all__ = [
    "McpSdkStdioSession",
]
