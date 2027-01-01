"""
MCP クライアント中立型・例外・名前空間正規化・環境変数最小化・出力整形モジュール。

外部 SDK（`mcp` 等）に一切依存せず、Python 標準ライブラリおよび `gemio.core` の
中立モジュールのみで実装されています。`mcp` SDK との唯一の境界は
`src/gemio/core/mcp/sdk_client.py` に局所化されます。
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import os
import re
from typing import Any, Literal

from gemio.core.tools.policy import ApprovalRequirement
from gemio.core.utils import compute_sha256

#: MCP サーバー接続状態の区分。
McpServerState = Literal["connected", "failed", "disabled", "disconnected"]

#: Gemini / OpenAI 互換 API の関数名長制約（最大 64 文字）。
MAX_MCP_TOOL_NAME_LENGTH = 64

#: ツール名正規化時に許可する文字（それ以外は `_` へ置換する）。
_NON_ALLOWED_TOOL_CHARS_RE = re.compile(r"[^A-Za-z0-9_-]")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")

#: 物理パス秘匿化プレースホルダ。
REDACTED_PATH_PLACEHOLDER = "(物理パス省略)"

# エラーメッセージ内に現れ得るホスト OS 絶対パス（Windows ドライブレター形式および
# POSIX 形式）へマッチし、物理パス漏洩を防ぐための秘匿化パターン。
_ABSOLUTE_PATH_PATTERN = re.compile(
    r"(?:[A-Za-z]:(?:[\\/][^\s\\/]+)+|(?:[\\/][^\s\\/]+){2,})"
)

#: POSIX 環境で子プロセスへ継承する最小ホワイトリスト。
POSIX_BASE_ENV_KEYS: tuple[str, ...] = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TMPDIR",
    "SHELL",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
)

#: Windows 環境で子プロセスへ継承する最小ホワイトリスト。
WINDOWS_BASE_ENV_KEYS: tuple[str, ...] = (
    "PATH",
    "SYSTEMROOT",
    "COMSPEC",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "PATHEXT",
    "APPDATA",
    "LOCALAPPDATA",
)


class McpError(Exception):
    """MCP クライアント機能の基底例外クラス。"""


class McpConnectionError(McpError):
    """MCP サーバーへの接続・初期化・切断に関する例外クラス。"""


class McpToolExecutionError(McpError):
    """MCP ツール実行に関する例外クラス。"""


@dataclass(frozen=True)
class McpServerConfig:
    """
    単一 MCP サーバーの接続設定を表す不変データクラス。

    平文シークレット値は一切保持せず、環境変数名（`pass_env` / `required_secrets`）のみを
    保持します。
    """

    name: str
    command: str
    transport: Literal["stdio"] = "stdio"
    args: tuple[str, ...] = ()
    enabled: bool = True
    approval: ApprovalRequirement = ApprovalRequirement.HIGH_RISK
    timeout_seconds: float = 60.0
    connect_timeout_seconds: float = 15.0
    pass_env: tuple[str, ...] = ()
    required_secrets: tuple[str, ...] = ()
    allowed_tools: tuple[str, ...] | None = None
    disabled_tools: tuple[str, ...] = ()
    max_output_chars: int = 40_000
    max_calls_per_turn: int | None = None
    max_calls_per_session: int | None = None
    description: str = ""


@dataclass(frozen=True)
class McpToolDescriptor:
    """
    MCP サーバーが申告する単一ツールの記述子。

    `raw_name` はサーバー側の元ツール名、`registered_name` は Gemio 内で
    一意・正規化された登録名（`mcp__<server>__<tool>` 形式）です。
    """

    raw_name: str
    registered_name: str
    description: str = ""
    input_schema: dict[str, Any] | None = None


@dataclass(frozen=True)
class McpToolCallResult:
    """
    MCP `tools/call` の実行結果を表す不変データクラス。

    画像・音声等の非テキストコンテンツは展開せず、種類名のみを
    `omitted_content_types` に記録します。
    """

    text: str
    is_error: bool = False
    omitted_content_types: tuple[str, ...] = ()


@dataclass(frozen=True)
class McpServerStatus:
    """
    単一 MCP サーバーの接続状態を表す不変データクラス。

    `error_message` は物理パス秘匿化済みの安全な文字列のみを保持します。
    """

    server_name: str
    toolset_name: str
    configured_enabled: bool
    state: McpServerState
    tool_count: int = 0
    error_message: str = ""
    missing_secrets: tuple[str, ...] = ()
    host_side_process: bool = True


def make_mcp_toolset_name(server_name: str) -> str:
    """MCP サーバー名からツールセット名（`mcp:<server_name>`）を生成します。"""
    return f"mcp:{server_name}"


def _sanitize_tool_name_component(raw_tool_name: Any) -> str:
    """元ツール名を `[A-Za-z0-9_-]` のみの安全な識別子片へ正規化します。"""
    text = raw_tool_name if isinstance(raw_tool_name, str) else str(raw_tool_name or "")
    replaced = _NON_ALLOWED_TOOL_CHARS_RE.sub("_", text)
    collapsed = _MULTI_UNDERSCORE_RE.sub("_", replaced).strip("_")
    return collapsed or "tool"


def _append_suffix_within_limit(base: str, suffix: str) -> str:
    """`base` の末尾へ `suffix` を付与しつつ 64 文字以内へ収めます。"""
    max_base_len = MAX_MCP_TOOL_NAME_LENGTH - len(suffix)
    if max_base_len <= 0:
        return suffix[-MAX_MCP_TOOL_NAME_LENGTH:]
    return f"{base[:max_base_len]}{suffix}"


def normalize_mcp_tool_name(
    server_name: str,
    raw_tool_name: str,
    *,
    used_names: set[str] | None = None,
) -> str:
    """
    元ツール名を Gemio 内で一意な登録名（`mcp__<server_name>__<sanitized_raw_name>`）へ
    正規化します。

    全体が 64 文字を超える場合、または `used_names` に既に含まれている場合は、
    末尾へ `_<sha256(raw_tool_name)[:8]>` を付与して 64 文字以内に収めます。
    それでも衝突する場合は追加の連番サフィックスで一意性を保証します。

    Args:
        server_name: MCP サーバー名。
        raw_tool_name: サーバー側の元ツール名。
        used_names: 同一サーバー内で既に使用済みの登録名集合。指定された場合、
            決定した登録名をこの集合へ追加します。

    Returns:
        64 文字以内に収まった一意な登録名。
    """
    sanitized = _sanitize_tool_name_component(raw_tool_name)
    base = f"mcp__{server_name}__{sanitized}"

    candidate = base
    needs_suffix = len(candidate) > MAX_MCP_TOOL_NAME_LENGTH or (
        used_names is not None and candidate in used_names
    )
    digest = compute_sha256(raw_tool_name or "")[:8]

    if needs_suffix:
        candidate = _append_suffix_within_limit(base, f"_{digest}")

    if used_names is not None:
        counter = 2
        while candidate in used_names:
            candidate = _append_suffix_within_limit(base, f"_{digest}_{counter}")
            counter += 1
        used_names.add(candidate)

    return candidate


def build_sanitized_subprocess_env(
    config: McpServerConfig,
    *,
    base_env: Mapping[str, str] | None = None,
    secret_resolver: Callable[[str], str | None] | None = None,
    is_windows: bool | None = None,
) -> dict[str, str]:
    """
    `stdio` MCP 子プロセスへ渡す最小権限の環境変数辞書を構築します。

    ホスト環境（`os.environ`）を丸ごと継承せず、OS 実行に最低限必要な
    ホワイトリストのみをコピーした上で、`config.pass_env`（ホスト環境に非空値が
    ある場合のみ）と `config.required_secrets`（`secret_resolver` が非空値を返した
    場合のみ）だけを追加マージします。`GEMINI_API_KEY` / `OPENAI_API_KEY` /
    `GEMIO_API_KEY_*` 等は明示指定されない限り一切含まれません。

    Args:
        config: 対象 MCP サーバー設定。
        base_env: ベース環境の上書き（テスト用 DI）。未指定時は `os.environ`。
        secret_resolver: `required_secrets` の解決コールバック。
        is_windows: Windows 判定の上書き（テスト用 DI）。未指定時は `os.name == "nt"`。

    Returns:
        子プロセスへ渡す環境変数辞書（物理パス以外の機密を一切含まない）。
    """
    source: Mapping[str, str] = os.environ if base_env is None else base_env
    windows = (os.name == "nt") if is_windows is None else bool(is_windows)
    whitelist = WINDOWS_BASE_ENV_KEYS if windows else POSIX_BASE_ENV_KEYS

    env: dict[str, str] = {}
    for key in whitelist:
        value = source.get(key)
        if isinstance(value, str) and value:
            env[key] = value

    for key in config.pass_env:
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            env[key] = value

    if secret_resolver is not None:
        for key in config.required_secrets:
            value = secret_resolver(key)
            if isinstance(value, str) and value.strip():
                env[key] = value

    return env


def redact_mcp_error_text(text: Any, *, max_chars: int = 300) -> str:
    """
    MCP 関連のエラーテキストを空白正規化・ホスト物理パス秘匿化・長さ上限付きで整形します。

    POSIX / Windows 形式の絶対パスは `(物理パス省略)` へ置換されます。

    Args:
        text: 整形対象の任意オブジェクト（例外メッセージ等）。
        max_chars: 返却文字列の最大文字数（0 以下で無制限）。

    Returns:
        物理パスを含まない安全な 1 行テキスト。
    """
    raw_text = "" if text is None else str(text)
    cleaned = " ".join(raw_text.split())
    cleaned = _ABSOLUTE_PATH_PATTERN.sub(REDACTED_PATH_PLACEHOLDER, cleaned)

    if max_chars > 0 and len(cleaned) > max_chars:
        suffix = "...(省略)"
        if max_chars <= len(suffix):
            return cleaned[:max_chars]
        return f"{cleaned[: max_chars - len(suffix)]}{suffix}"

    return cleaned


def format_mcp_tool_call_result(registered_name: str, result: McpToolCallResult) -> str:
    """
    MCP `tools/call` の結果を AI へ返却可能なテキストへ整形します。

    - `result.text` と非テキスト省略注記（重複除去・順序維持）を改行結合します。
    - 結果が空かつ `is_error=False` の場合は `(出力なし)` を返します。
    - `is_error=True` の場合は `[ERROR] MCP ツール '<name>' がエラーを返しました:` 形式で返します。
    """
    body = result.text if isinstance(result.text, str) else str(result.text or "")

    omitted: list[str] = []
    for content_type in result.omitted_content_types or ():
        if isinstance(content_type, str) and content_type and content_type not in omitted:
            omitted.append(content_type)

    parts: list[str] = []
    if body:
        parts.append(body)
    if omitted:
        joined_types = ", ".join(omitted)
        parts.append(
            f"[MCP 注記: 非テキストコンテンツ ({joined_types}) は"
            "現在未対応のため省略されました]"
        )

    combined = "\n".join(parts)
    if result.is_error:
        return (
            f"[ERROR] MCP ツール '{registered_name}' がエラーを返しました:\n{combined}"
        )
    if not combined:
        return "(出力なし)"
    return combined


__all__ = [
    "MAX_MCP_TOOL_NAME_LENGTH",
    "McpConnectionError",
    "McpError",
    "McpServerConfig",
    "McpServerState",
    "McpServerStatus",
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
