"""
MCP クライアント機能の中立コアパッケージ（外部 SDK 非依存）。

`types` / `session` / `manager` の主要シンボルを再エクスポートします。
公式 `mcp` Python SDK の境界モジュール `sdk_client` はここからはインポートせず、
`McpManager` が必要時に遅延インポートします。
"""

from gemio.core.mcp.manager import MISSING_SECRETS_ERROR_MESSAGE, McpManager
from gemio.core.mcp.session import McpSessionClient
from gemio.core.mcp.types import (
    MAX_MCP_TOOL_NAME_LENGTH,
    POSIX_BASE_ENV_KEYS,
    REDACTED_PATH_PLACEHOLDER,
    WINDOWS_BASE_ENV_KEYS,
    McpConnectionError,
    McpError,
    McpServerConfig,
    McpServerState,
    McpServerStatus,
    McpToolCallResult,
    McpToolDescriptor,
    McpToolExecutionError,
    build_sanitized_subprocess_env,
    format_mcp_tool_call_result,
    make_mcp_toolset_name,
    normalize_mcp_tool_name,
    redact_mcp_error_text,
)

__all__ = [
    "MAX_MCP_TOOL_NAME_LENGTH",
    "MISSING_SECRETS_ERROR_MESSAGE",
    "McpConnectionError",
    "McpError",
    "McpManager",
    "McpServerConfig",
    "McpServerState",
    "McpServerStatus",
    "McpSessionClient",
    "McpToolCallResult",
    "McpToolDescriptor",
    "McpToolExecutionError",
    "POSIX_BASE_ENV_KEYS",
    "REDACTED_PATH_PLACEHOLDER",
    "WINDOWS_BASE_ENV_KEYS",
    "build_sanitized_subprocess_env",
    "format_mcp_tool_call_result",
    "make_mcp_toolset_name",
    "normalize_mcp_tool_name",
    "redact_mcp_error_text",
]
