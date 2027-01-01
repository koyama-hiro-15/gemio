"""
MCP サーバー接続の抽象セッション契約（`McpSessionClient`）モジュール。

外部 SDK（`mcp` 等）に一切依存せず、同期インターフェースのみを定義します。
公式 `mcp` Python SDK を用いた具体的な実装は
`src/gemio/core/mcp/sdk_client.py`（唯一の SDK 境界モジュール）に配置されます。
"""

from abc import ABC, abstractmethod
import threading
from typing import Any

from gemio.core.mcp.types import McpToolCallResult, McpToolDescriptor


class McpSessionClient(ABC):
    """単一 MCP サーバー接続を表す同期インターフェースの抽象基底クラス。"""

    @abstractmethod
    def connect(self) -> None:
        """サーバープロセス起動・ハンドシェイク（initialize）を実行します。"""

    @abstractmethod
    def list_tools(self) -> list[McpToolDescriptor]:
        """サーバーから利用可能なツール一覧を取得します。"""

    @abstractmethod
    def call_tool(
        self,
        raw_tool_name: str,
        arguments: dict[str, Any],
        *,
        timeout_seconds: float,
        cancel_event: threading.Event | None = None,
    ) -> McpToolCallResult:
        """指定ツールを同期的に実行し、正規化済み結果を返します。"""

    @abstractmethod
    def close(self) -> None:
        """セッションおよび配下プロセスを安全に終了・回収します。"""


__all__ = [
    "McpSessionClient",
]
