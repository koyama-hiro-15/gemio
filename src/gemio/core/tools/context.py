"""
ツール実行時のスレッド/コルーチンローカル実行コンテキスト（ToolRuntimeContext）モジュール。

Gemini API の Function Calling スキーマ生成（Python 関数の引数・型ヒント解析）に
内部制御オブジェクトを露出させないため、`contextvars.ContextVar` を通じて
キャンセルイベント・ログ送出・スコープ限定シークレット取得を提供します。
"""

import contextvars
from dataclasses import dataclass, field
import inspect
import threading
from typing import Callable

from gemio.core.exceptions import AgentExecutionAborted
from gemio.core.models import AgentLogCategory


def dispatch_tool_log(
    callback: Callable | None,
    message: str,
    category: str,
) -> None:
    """
    ツール関連のログ送出コールバックを呼び出します。
    コールバックがキーワード引数 `category` を受け取れる場合は明示的なログ種別を渡し、
    1引数のみのコールバックの場合は文字列のみを渡します。
    """
    if callback is None:
        return
    accepts_category = False
    try:
        sig = inspect.signature(callback)
        params = sig.parameters
        if "category" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        ):
            accepts_category = True
    except (TypeError, ValueError):
        accepts_category = False

    if accepts_category:
        callback(message, category=category)
    else:
        callback(message)


@dataclass
class ToolRuntimeContext:
    """
    1回のツール関数呼び出し中に `get_current_tool_context()` 経由で参照可能な実行コンテキスト。
    """

    tool_name: str = ""
    toolset_name: str = ""
    cancel_event: threading.Event | None = None
    allowed_secrets: frozenset[str] = field(default_factory=frozenset)
    _secret_resolver: Callable[[str], str | None] | None = field(
        default=None, repr=False, compare=False
    )
    _log_callback: Callable | None = field(
        default=None, repr=False, compare=False
    )

    def is_cancelled(self) -> bool:
        """現在のターンに対するキャンセル要求（Esc 等）が発行されているかを返します。"""
        return self.cancel_event is not None and self.cancel_event.is_set()

    def check_cancelled(self) -> None:
        """キャンセル要求が発行されている場合、AgentExecutionAborted を送出して即時中断します。"""
        if self.is_cancelled():
            raise AgentExecutionAborted(
                "ユーザーによって現在のターンが中断されました。"
            )

    def emit_log(
        self,
        message: str,
        category: str = AgentLogCategory.TOOL,
    ) -> None:
        """実行中のツール経過ログをエージェントのログタイムラインへ送出します。"""
        dispatch_tool_log(self._log_callback, message, category)

    def get_secret(self, key_name: str) -> str | None:
        """
        現在実行中の Toolset.required_secrets で明示宣言されているシークレットキーのみを取得します。
        未宣言のキーへアクセスしようとした場合は PermissionError を送出します。
        """
        clean_key = (key_name or "").strip()
        if not clean_key or clean_key not in self.allowed_secrets:
            raise PermissionError(
                f"[SECURITY_ALERT] シークレット '{clean_key}' へのアクセスは"
                f"ツールセット '{self.toolset_name or 'unknown'}' で許可されていません。"
            )
        if self._secret_resolver is None:
            return None
        return self._secret_resolver(clean_key)


_current_tool_context: contextvars.ContextVar[ToolRuntimeContext | None] = (
    contextvars.ContextVar("gemio_tool_runtime_context", default=None)
)


def get_current_tool_context() -> ToolRuntimeContext:
    """
    現在の実行フレームに束縛されている ToolRuntimeContext を返します。
    直接呼び出し（単体テスト等）でコンテキスト未束縛の場合は、安全な空のデフォルトコンテキストを返します。
    """
    ctx = _current_tool_context.get()
    return ctx if ctx is not None else ToolRuntimeContext()


def bind_tool_context(ctx: ToolRuntimeContext) -> contextvars.Token:
    """指定された ToolRuntimeContext を現在のコンテキストへ束縛し、復元用トークンを返します。"""
    return _current_tool_context.set(ctx)


def reset_tool_context(token: contextvars.Token) -> None:
    """`bind_tool_context` で取得したトークンを用いて実行コンテキストを元に戻します。"""
    _current_tool_context.reset(token)


__all__ = [
    "ToolRuntimeContext",
    "bind_tool_context",
    "dispatch_tool_log",
    "get_current_tool_context",
    "reset_tool_context",
]
