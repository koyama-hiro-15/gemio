"""
MCP 設定ファイル（`~/.gemio/mcp.toml`）の読込・厳格検証モジュール。

外部 SDK や UI フレームワークに一切依存せず、TOML 解析には Python 標準ライブラリの
`tomllib` のみを使用します。`src/gemio/app/profiles.py` と同一水準の厳格検証
（シンボリックリンク拒否・1MB 上限・未知キー拒否・平文シークレットおよび生 `env`
直書き禁止）を行い、違反時は `McpConfigError` で Fail-Fast します。

エラーメッセージへ平文シークレット値や不要な物理パスを露出させません。
"""

from dataclasses import dataclass
import math
from pathlib import Path
import re
import tomllib

from gemio.core.mcp.types import McpServerConfig
from gemio.core.tools.policy import ApprovalRequirement
from gemio.core.utils import diagnose_user_pasted_text

MCP_CONFIG_FILENAME = "mcp.toml"
MAX_MCP_CONFIG_FILE_BYTES = 1024 * 1024

#: サーバー名の許可形式（先頭は英数字、以降は英数字・ハイフン・アンダースコア、最大 32 文字）。
MCP_SERVER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")

#: 環境変数名の許可形式。
ENV_VAR_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: トップレベルで許可するキー。
ALLOWED_TOP_LEVEL_FIELDS = frozenset({"servers"})

#: サーバー定義（`[servers.<name>]`）で許可するキー。
ALLOWED_SERVER_FIELDS = frozenset(
    {
        "transport",
        "command",
        "args",
        "enabled",
        "approval",
        "timeout_seconds",
        "connect_timeout_seconds",
        "pass_env",
        "required_secrets",
        "allowed_tools",
        "disabled_tools",
        "max_output_chars",
        "max_calls_per_turn",
        "max_calls_per_session",
        "description",
    }
)

#: 平文シークレット・生環境変数直書きを禁止するキー集合（大文字小文字不問）。
FORBIDDEN_SECRET_FIELDS = frozenset(
    {
        "env",
        "environment",
        "api_key",
        "apikey",
        "api_token",
        "token",
        "secret",
        "secrets",
        "password",
        "authorization",
        "headers",
    }
)

#: 現バージョンで対応するトランスポート。
ALLOWED_TRANSPORTS: tuple[str, ...] = ("stdio",)

#: `approval` の許可値と `ApprovalRequirement` の対応表。
APPROVAL_VALUE_MAP: dict[str, ApprovalRequirement] = {
    "read_only": ApprovalRequirement.READ_ONLY,
    "write_local": ApprovalRequirement.WRITE_LOCAL,
    "high_risk": ApprovalRequirement.HIGH_RISK,
    "external_egress": ApprovalRequirement.EXTERNAL_EGRESS,
}

#: `approval` の許可値集合。
ALLOWED_APPROVAL_VALUES = frozenset(APPROVAL_VALUE_MAP)

DEFAULT_APPROVAL_VALUE = "high_risk"
DEFAULT_TIMEOUT_SECONDS = 60.0
MIN_TIMEOUT_SECONDS = 1.0
MAX_TIMEOUT_SECONDS = 600.0
DEFAULT_CONNECT_TIMEOUT_SECONDS = 15.0
MIN_CONNECT_TIMEOUT_SECONDS = 1.0
MAX_CONNECT_TIMEOUT_SECONDS = 120.0
DEFAULT_MAX_OUTPUT_CHARS = 40_000
MIN_MAX_OUTPUT_CHARS = 1_000
MAX_MAX_OUTPUT_CHARS = 500_000
MIN_MAX_CALLS = 1


class McpConfigError(ValueError):
    """
    `mcp.toml` のファイル安全性・構文・スキーマ・セキュリティ違反を表す例外。

    `ValueError` を継承しているため、呼び出し側（App / CLI 層）で一括して
    起動エラー（`AppStartupError`）へ変換できます。
    """


@dataclass(frozen=True)
class McpConfigCatalog:
    """
    `mcp.toml` の読込結果を表す不変データクラス。

    `exists=False` の場合は設定ファイルが存在しないことを示し、`servers` は空タプルとなります。
    """

    source_path: Path
    exists: bool
    servers: tuple[McpServerConfig, ...] = ()


def get_default_mcp_config_path(home_dir: str | Path | None = None) -> Path:
    """
    ユーザーホーム配下の MCP 設定ファイルパス（`<home>/.gemio/mcp.toml`）を返します。

    Args:
        home_dir: ホームディレクトリの上書き指定（テスト用 DI）。未指定時は `Path.home()`。

    Returns:
        MCP 設定ファイルの絶対パス。
    """
    base_home = Path(home_dir).resolve() if home_dir is not None else Path.home().resolve()
    return base_home / ".gemio" / MCP_CONFIG_FILENAME


# ---------------------------------------------------------------------------
# 共通バリデーションヘルパー
# ---------------------------------------------------------------------------


def _reject_forbidden_secret_fields(context_label: str, body: dict) -> None:
    """
    平文認証情報キー・生 `env` 直書きキーを明示拒否します（値はエラーメッセージへ含めません）。
    """
    for raw_key in body:
        if not isinstance(raw_key, str):
            continue
        lowered = raw_key.strip().lower()
        if lowered not in FORBIDDEN_SECRET_FIELDS:
            continue
        if lowered in ("env", "environment"):
            raise McpConfigError(
                f"mcp.toml の {context_label} に '{raw_key}' は指定できません。"
                "mcp.toml へ環境変数の生値を直接記載することは禁止されています。"
                "環境変数名を参照する pass_env または required_secrets を使用してください。"
            )
        raise McpConfigError(
            f"mcp.toml の {context_label} に平文の認証情報キー（'{raw_key}'）は記載できません。"
            "環境変数名を参照する pass_env または required_secrets を使用してください。"
        )


def _reject_unknown_server_fields(name: str, body: dict) -> None:
    """サーバー定義内の未知キー（タイポ等）を検知して拒否します。"""
    unknown = sorted(
        key for key in body if isinstance(key, str) and key not in ALLOWED_SERVER_FIELDS
    )
    if unknown:
        allowed = ", ".join(sorted(ALLOWED_SERVER_FIELDS))
        raise McpConfigError(
            f"mcp.toml のサーバー '{name}' に未知のキーが含まれています: "
            f"{', '.join(repr(key) for key in unknown)}。"
            f"指定可能なキーは {allowed} です。"
        )


def _get_str_field(body: dict, key: str, context_label: str, *, default: str = "") -> str:
    """任意の文字列フィールドを取得し、文字列型であることを検証します。"""
    if key not in body:
        return default
    value = body[key]
    if not isinstance(value, str):
        raise McpConfigError(
            f"mcp.toml の {context_label} の '{key}' は文字列で指定してください。"
        )
    return value


def _get_bool_field(body: dict, key: str, context_label: str, *, default: bool) -> bool:
    """任意の真偽値フィールドを取得し、`bool` 型（`int` 不可）であることを検証します。"""
    if key not in body:
        return default
    value = body[key]
    if not isinstance(value, bool):
        raise McpConfigError(
            f"mcp.toml の {context_label} の '{key}' は true / false（真偽値）で指定してください。"
        )
    return value


def _get_number_field(
    body: dict,
    key: str,
    context_label: str,
    *,
    default: float,
    minimum: float,
    maximum: float,
) -> float:
    """
    任意の実数フィールドを取得し、`bool` 除外・`NaN`/`Inf` 拒否・範囲検証を行います。
    """
    if key not in body:
        return default
    value = body[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise McpConfigError(
            f"mcp.toml の {context_label} の '{key}' は数値で指定してください。"
        )
    number = float(value)
    if not math.isfinite(number):
        raise McpConfigError(
            f"mcp.toml の {context_label} の '{key}' は有限の数値で指定してください"
            "（NaN / Inf は使用できません）。"
        )
    if number < minimum or number > maximum:
        raise McpConfigError(
            f"mcp.toml の {context_label} の '{key}' は {minimum} 以上 {maximum} 以下の"
            "範囲で指定してください。"
        )
    return number


def _get_int_field(
    body: dict,
    key: str,
    context_label: str,
    *,
    default: int | None,
    minimum: int,
    maximum: int | None = None,
) -> int | None:
    """
    任意の整数フィールドを取得し、`bool` 除外・範囲検証を行います（未指定時は `default`）。
    """
    if key not in body:
        return default
    value = body[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise McpConfigError(
            f"mcp.toml の {context_label} の '{key}' は整数で指定してください。"
        )
    if value < minimum or (maximum is not None and value > maximum):
        if maximum is None:
            raise McpConfigError(
                f"mcp.toml の {context_label} の '{key}' は {minimum} 以上の整数で"
                "指定してください。"
            )
        raise McpConfigError(
            f"mcp.toml の {context_label} の '{key}' は {minimum} 以上 {maximum} 以下の"
            "整数で指定してください。"
        )
    return value


# ---------------------------------------------------------------------------
# サーバー定義パーサ
# ---------------------------------------------------------------------------


def _parse_transport(body: dict, context_label: str) -> str:
    """`transport` を検証します（現バージョンは `stdio` のみ対応）。"""
    raw = body.get("transport", "stdio")
    if not isinstance(raw, str):
        raise McpConfigError(
            f"mcp.toml の {context_label} の 'transport' は文字列で指定してください。"
        )
    value = raw.strip().lower()
    if value not in ALLOWED_TRANSPORTS:
        raise McpConfigError(
            f"mcp.toml の {context_label} の 'transport' が不正です。"
            "現在のバージョンでは transport = 'stdio' のみ対応しています。"
        )
    return "stdio"


def _parse_command(body: dict, context_label: str) -> str:
    """必須の `command` を取得し、前後空白除去後に非空であることを検証します。"""
    if "command" not in body:
        raise McpConfigError(
            f"mcp.toml の {context_label} に必須キー 'command' が指定されていません。"
        )
    raw = body["command"]
    if not isinstance(raw, str):
        raise McpConfigError(
            f"mcp.toml の {context_label} の 'command' は文字列で指定してください。"
        )
    command = raw.strip()
    if not command:
        raise McpConfigError(
            f"mcp.toml の {context_label} の 'command' は空にできません。"
        )
    return command


def _reject_secret_in_arg(context_label: str, index: int, value: str) -> None:
    """`args` 内の明らかな既知シークレット形式を検知して拒否します（生値は含めません）。"""
    diagnosis = diagnose_user_pasted_text(value)
    if not diagnosis.blocking_secrets:
        return
    labels = ", ".join(diagnosis.blocking_secrets)
    raise McpConfigError(
        f"mcp.toml の {context_label} の 'args' の {index} 番目の要素に"
        f"平文のシークレットと疑われる値が含まれています（{labels}）。"
        "シークレットは args へ直接記載せず、環境変数名を参照する pass_env または"
        " required_secrets を使用してください。"
    )


def _parse_args(body: dict, context_label: str) -> tuple[str, ...]:
    """`args` を文字列リストとして検証し、シークレット混入を拒否します。"""
    if "args" not in body:
        return ()
    raw = body["args"]
    if not isinstance(raw, list):
        raise McpConfigError(
            f"mcp.toml の {context_label} の 'args' は文字列のリストで指定してください。"
        )
    args: list[str] = []
    for index, item in enumerate(raw):
        if not isinstance(item, str):
            raise McpConfigError(
                f"mcp.toml の {context_label} の 'args' の {index} 番目の要素は"
                "文字列で指定してください。"
            )
        _reject_secret_in_arg(context_label, index, item)
        args.append(item)
    return tuple(args)


def _parse_approval(body: dict, context_label: str) -> ApprovalRequirement:
    """`approval` を検証し `ApprovalRequirement` へ変換します（省略時は `high_risk`）。"""
    raw = body.get("approval", DEFAULT_APPROVAL_VALUE)
    if not isinstance(raw, str):
        raise McpConfigError(
            f"mcp.toml の {context_label} の 'approval' は文字列で指定してください。"
        )
    key = raw.strip().lower()
    requirement = APPROVAL_VALUE_MAP.get(key)
    if requirement is None:
        allowed = ", ".join(sorted(APPROVAL_VALUE_MAP))
        raise McpConfigError(
            f"mcp.toml の {context_label} の 'approval' が不正です。"
            f"指定可能な値は {allowed} です。"
        )
    return requirement


def _parse_env_name_list(body: dict, key: str, context_label: str) -> tuple[str, ...]:
    """
    `pass_env` / `required_secrets` を環境変数名リストとして検証します。

    重複は順序を維持して除去します。環境変数名として不正な要素は
    （値の漏洩を避けるため内容を含めずに）拒否します。
    """
    if key not in body:
        return ()
    raw = body[key]
    if not isinstance(raw, list):
        raise McpConfigError(
            f"mcp.toml の {context_label} の '{key}' は文字列のリストで指定してください。"
        )
    names: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, str):
            raise McpConfigError(
                f"mcp.toml の {context_label} の '{key}' の {index} 番目の要素は"
                "文字列で指定してください。"
            )
        name = item.strip()
        if not ENV_VAR_NAME_PATTERN.fullmatch(name):
            raise McpConfigError(
                f"mcp.toml の {context_label} の '{key}' の {index} 番目の要素が"
                "環境変数名として不正です（英字またはアンダースコアで始まり、"
                "英数字・アンダースコアのみ使用できます）。"
            )
        if name not in seen:
            seen.add(name)
            names.append(name)
    return tuple(names)


def _parse_tool_names(
    body: dict,
    key: str,
    context_label: str,
    *,
    empty_list_allowed: bool,
) -> tuple[str, ...] | None:
    """
    `allowed_tools` / `disabled_tools` を非空文字列リストとして検証します。

    未指定時は None を返します（重複は順序を維持して除去します）。
    `allowed_tools = []` のような空リストは、誤設定による全ツール除外を防ぐため
    `empty_list_allowed=False` で明示的に拒否します。
    """
    if key not in body:
        return None
    raw = body[key]
    if not isinstance(raw, list):
        raise McpConfigError(
            f"mcp.toml の {context_label} の '{key}' は文字列のリストで指定してください。"
        )
    if not raw and not empty_list_allowed:
        raise McpConfigError(
            f"mcp.toml の {context_label} の '{key}' に空リストは指定できません。"
            f"ツールを制限しない場合は '{key}' 自体を省略してください。"
        )
    names: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, str):
            raise McpConfigError(
                f"mcp.toml の {context_label} の '{key}' の {index} 番目の要素は"
                "文字列で指定してください。"
            )
        name = item.strip()
        if not name:
            raise McpConfigError(
                f"mcp.toml の {context_label} の '{key}' の {index} 番目の要素は"
                "空にできません。"
            )
        if name not in seen:
            seen.add(name)
            names.append(name)
    return tuple(names)


def _parse_server(name: str, raw_body: object) -> McpServerConfig:
    """
    単一サーバー定義（`[servers.<name>]`）を検証し、`McpServerConfig` を構築します。

    Raises:
        McpConfigError: サーバー名・型・値・セキュリティ検証に違反した場合。
    """
    if not MCP_SERVER_NAME_PATTERN.fullmatch(name):
        raise McpConfigError(
            f"mcp.toml のサーバー名 {name!r} が不正です。"
            "先頭を英数字とし、英数字・ハイフン・アンダースコアのみ"
            "（最大 32 文字）で指定してください。"
        )

    context_label = f"サーバー '{name}'"
    if not isinstance(raw_body, dict):
        raise McpConfigError(
            f"mcp.toml の {context_label} はテーブル（`[servers.{name}]`）として"
            "定義してください。"
        )

    _reject_forbidden_secret_fields(context_label, raw_body)
    _reject_unknown_server_fields(name, raw_body)

    transport = _parse_transport(raw_body, context_label)
    command = _parse_command(raw_body, context_label)
    args = _parse_args(raw_body, context_label)
    enabled = _get_bool_field(raw_body, "enabled", context_label, default=True)
    approval = _parse_approval(raw_body, context_label)
    timeout_seconds = _get_number_field(
        raw_body,
        "timeout_seconds",
        context_label,
        default=DEFAULT_TIMEOUT_SECONDS,
        minimum=MIN_TIMEOUT_SECONDS,
        maximum=MAX_TIMEOUT_SECONDS,
    )
    connect_timeout_seconds = _get_number_field(
        raw_body,
        "connect_timeout_seconds",
        context_label,
        default=DEFAULT_CONNECT_TIMEOUT_SECONDS,
        minimum=MIN_CONNECT_TIMEOUT_SECONDS,
        maximum=MAX_CONNECT_TIMEOUT_SECONDS,
    )
    pass_env = _parse_env_name_list(raw_body, "pass_env", context_label)
    required_secrets = _parse_env_name_list(raw_body, "required_secrets", context_label)
    allowed_tools = _parse_tool_names(
        raw_body,
        "allowed_tools",
        context_label,
        empty_list_allowed=False,
    )
    disabled_tools = (
        _parse_tool_names(
            raw_body,
            "disabled_tools",
            context_label,
            empty_list_allowed=True,
        )
        or ()
    )
    max_output_chars = _get_int_field(
        raw_body,
        "max_output_chars",
        context_label,
        default=DEFAULT_MAX_OUTPUT_CHARS,
        minimum=MIN_MAX_OUTPUT_CHARS,
        maximum=MAX_MAX_OUTPUT_CHARS,
    )
    max_calls_per_turn = _get_int_field(
        raw_body,
        "max_calls_per_turn",
        context_label,
        default=None,
        minimum=MIN_MAX_CALLS,
    )
    max_calls_per_session = _get_int_field(
        raw_body,
        "max_calls_per_session",
        context_label,
        default=None,
        minimum=MIN_MAX_CALLS,
    )
    description = _get_str_field(raw_body, "description", context_label).strip()

    return McpServerConfig(
        name=name,
        command=command,
        transport=transport,  # type: ignore[arg-type]
        args=args,
        enabled=enabled,
        approval=approval,
        timeout_seconds=timeout_seconds,
        connect_timeout_seconds=connect_timeout_seconds,
        pass_env=pass_env,
        required_secrets=required_secrets,
        allowed_tools=allowed_tools,
        disabled_tools=tuple(disabled_tools),
        max_output_chars=(
            max_output_chars
            if max_output_chars is not None
            else DEFAULT_MAX_OUTPUT_CHARS
        ),
        max_calls_per_turn=max_calls_per_turn,
        max_calls_per_session=max_calls_per_session,
        description=description,
    )


def _validate_root_structure(root: object) -> dict:
    """TOML ルートの型・禁止キー・トップレベルキーを検証し、マッピングとして返します。"""
    if not isinstance(root, dict):
        raise McpConfigError(
            "mcp.toml の内容が不正です。TOML のテーブル（キーと値の組）として"
            "記述してください。"
        )

    _reject_forbidden_secret_fields("トップレベル", root)

    unknown = sorted(
        key
        for key in root
        if isinstance(key, str) and key not in ALLOWED_TOP_LEVEL_FIELDS
    )
    if unknown:
        raise McpConfigError(
            "mcp.toml のトップレベルに未知のキーが含まれています: "
            f"{', '.join(repr(key) for key in unknown)}。"
            "指定可能なキーは servers です。"
        )

    return root


def load_mcp_config(
    *,
    home_dir: str | Path | None = None,
    config_path: str | Path | None = None,
) -> McpConfigCatalog:
    """
    MCP 設定ファイル（`~/.gemio/mcp.toml` または明示指定パス）を安全に読み込み、
    厳格に検証した `McpConfigCatalog` を返します。

    既定パスが存在しない場合は例外を送出せず `exists=False` の空カタログを返しますが、
    `config_path` を明示指定した場合の不在は `McpConfigError` とします。

    Args:
        home_dir: ホームディレクトリの上書き指定（テスト用 DI）。
        config_path: 設定ファイルパスの明示指定（`--mcp-config`）。`home_dir` より優先。

    Returns:
        読込・検証済みの `McpConfigCatalog`。

    Raises:
        McpConfigError: シンボリックリンク・非通常ファイル・サイズ超過・文字コード不正・
            TOML 構文不正・スキーマ違反・平文シークレット記載・未対応トランスポート等の場合。
    """
    explicit_path = config_path is not None
    target_path = (
        Path(config_path) if explicit_path else get_default_mcp_config_path(home_dir)
    )

    # シンボリックリンクは（壊れたリンクも含め）存在チェックより先に拒否する
    if target_path.is_symlink():
        raise McpConfigError(
            f"mcp.toml にシンボリックリンクは使用できません: {target_path}"
        )

    if not target_path.exists():
        if explicit_path:
            raise McpConfigError(
                f"指定された mcp.toml が見つかりません: {target_path}"
            )
        return McpConfigCatalog(source_path=target_path, exists=False)

    if not target_path.is_file():
        raise McpConfigError(
            f"mcp.toml が通常ファイルではありません（ディレクトリ等）: {target_path}"
        )

    try:
        file_size = target_path.stat().st_size
    except OSError:
        raise McpConfigError(
            f"mcp.toml の情報取得に失敗しました: {target_path}"
        ) from None

    if file_size > MAX_MCP_CONFIG_FILE_BYTES:
        raise McpConfigError(
            f"mcp.toml のファイルサイズが上限（{MAX_MCP_CONFIG_FILE_BYTES} バイト）を"
            f"超えています: {target_path}"
        )

    try:
        raw_bytes = target_path.read_bytes()
    except OSError:
        raise McpConfigError(
            f"mcp.toml の読み込みに失敗しました: {target_path}"
        ) from None

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise McpConfigError(
            f"mcp.toml は UTF-8 で保存してください: {target_path}"
        ) from None

    try:
        root = tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        raise McpConfigError(
            f"mcp.toml の TOML 構文が不正です: {target_path} ({err})"
        ) from None

    validated_root = _validate_root_structure(root)

    raw_servers = validated_root.get("servers", {})
    if not isinstance(raw_servers, dict):
        raise McpConfigError(
            "mcp.toml の 'servers' はテーブル（`[servers.<name>]`）として"
            "定義してください。"
        )

    servers: list[McpServerConfig] = []
    seen_lower: dict[str, str] = {}
    for raw_name, raw_body in raw_servers.items():
        name = raw_name if isinstance(raw_name, str) else str(raw_name)
        lowered = name.strip().lower()
        if lowered in seen_lower:
            raise McpConfigError(
                "mcp.toml の 'servers' に大文字小文字の違いのみで衝突する"
                f"サーバー名が含まれています: {seen_lower[lowered]!r} と {name!r}"
            )
        seen_lower[lowered] = name
        servers.append(_parse_server(name, raw_body))

    return McpConfigCatalog(
        source_path=target_path,
        exists=True,
        servers=tuple(servers),
    )


__all__ = [
    "ALLOWED_APPROVAL_VALUES",
    "ALLOWED_SERVER_FIELDS",
    "ALLOWED_TOP_LEVEL_FIELDS",
    "ALLOWED_TRANSPORTS",
    "APPROVAL_VALUE_MAP",
    "DEFAULT_APPROVAL_VALUE",
    "DEFAULT_CONNECT_TIMEOUT_SECONDS",
    "DEFAULT_MAX_OUTPUT_CHARS",
    "DEFAULT_TIMEOUT_SECONDS",
    "ENV_VAR_NAME_PATTERN",
    "FORBIDDEN_SECRET_FIELDS",
    "MAX_MCP_CONFIG_FILE_BYTES",
    "MCP_CONFIG_FILENAME",
    "MCP_SERVER_NAME_PATTERN",
    "McpConfigCatalog",
    "McpConfigError",
    "get_default_mcp_config_path",
    "load_mcp_config",
]
