"""
`gemio.app.mcp_config`（MCP 設定ファイル `~/.gemio/mcp.toml` の厳格ローダー）の単体テスト。

開発者マシンの実ホームディレクトリに依存しないよう、すべて `tmp_path` を用いて検証します。
"""

from pathlib import Path

import pytest

from gemio.app.mcp_config import (
    ALLOWED_SERVER_FIELDS,
    ALLOWED_TOP_LEVEL_FIELDS,
    ALLOWED_TRANSPORTS,
    APPROVAL_VALUE_MAP,
    FORBIDDEN_SECRET_FIELDS,
    MAX_MCP_CONFIG_FILE_BYTES,
    MCP_CONFIG_FILENAME,
    MCP_SERVER_NAME_PATTERN,
    McpConfigCatalog,
    McpConfigError,
    get_default_mcp_config_path,
    load_mcp_config,
)
from gemio.core.mcp.types import McpServerConfig
from gemio.core.tools.policy import ApprovalRequirement

DUMMY_SECRET_VALUE = "DUMMY_SECRET_VALUE_SHOULD_NEVER_LEAK"

VALID_MCP_TOML = """
[servers.git]
command = "uvx"
args = ["mcp-server-git", "--repository", "."]
description = "Git 操作用 MCP サーバー"

[servers.docs]
transport = "stdio"
command = "npx"
args = ["-y", "@example/docs-mcp@1.0.0"]
enabled = true
approval = "external_egress"
timeout_seconds = 60
connect_timeout_seconds = 15
pass_env = ["HTTP_PROXY"]
required_secrets = ["DOCS_API_KEY"]
allowed_tools = ["search_docs", "get_doc"]
disabled_tools = []
max_output_chars = 40000
max_calls_per_turn = 10
max_calls_per_session = 50
description = "外部ドキュメント検索 MCP"
"""


def _write_mcp_file(home_dir: Path, content: str) -> Path:
    """`<home_dir>/.gemio/mcp.toml` を作成してパスを返すテスト用ヘルパー。"""
    gemio_dir = home_dir / ".gemio"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    path = gemio_dir / MCP_CONFIG_FILENAME
    path.write_text(content, encoding="utf-8")
    return path


def _load(content: str, home_dir: Path) -> McpConfigCatalog:
    """TOML 文字列を書き込んでからカタログを読み込むテスト用ヘルパー。"""
    _write_mcp_file(home_dir, content)
    return load_mcp_config(home_dir=home_dir)


def _expect_error(content: str, home_dir: Path) -> str:
    """読み込みが `McpConfigError` となることを検証し、そのメッセージを返します。"""
    with pytest.raises(McpConfigError) as excinfo:
        _load(content, home_dir)
    return str(excinfo.value)


def _server(extra: str, *, name: str = "demo") -> str:
    """`command` を含む最小構成のサーバー定義 TOML を組み立てます。"""
    return f'[servers.{name}]\ncommand = "uvx"\n{extra}\n'


# ---------------------------------------------------------------------------
# 定数・パス解決
# ---------------------------------------------------------------------------


def test_module_constants():
    assert MCP_CONFIG_FILENAME == "mcp.toml"
    assert MAX_MCP_CONFIG_FILE_BYTES == 1024 * 1024
    assert ALLOWED_TOP_LEVEL_FIELDS == frozenset({"servers"})
    assert ALLOWED_TRANSPORTS == ("stdio",)
    assert FORBIDDEN_SECRET_FIELDS == frozenset(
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
    assert "command" in ALLOWED_SERVER_FIELDS
    assert "pass_env" in ALLOWED_SERVER_FIELDS
    assert "required_secrets" in ALLOWED_SERVER_FIELDS
    assert set(APPROVAL_VALUE_MAP) == {
        "read_only",
        "write_local",
        "high_risk",
        "external_egress",
    }
    assert MCP_SERVER_NAME_PATTERN.fullmatch("demo")
    assert MCP_SERVER_NAME_PATTERN.fullmatch("a" * 32)
    assert MCP_SERVER_NAME_PATTERN.fullmatch("a" * 33) is None
    assert MCP_SERVER_NAME_PATTERN.fullmatch("has space") is None
    assert issubclass(McpConfigError, ValueError)


def test_get_default_mcp_config_path(tmp_path):
    expected = tmp_path.resolve() / ".gemio" / "mcp.toml"
    assert get_default_mcp_config_path(tmp_path) == expected
    assert get_default_mcp_config_path(str(tmp_path)) == expected
    assert get_default_mcp_config_path() == Path.home().resolve() / ".gemio" / "mcp.toml"


# ---------------------------------------------------------------------------
# 1. ファイル安全性・不在時ハンドリング
# ---------------------------------------------------------------------------


def test_missing_default_file_returns_empty_catalog(tmp_path):
    catalog = load_mcp_config(home_dir=tmp_path)

    assert isinstance(catalog, McpConfigCatalog)
    assert catalog.exists is False
    assert catalog.servers == ()
    assert catalog.source_path == tmp_path.resolve() / ".gemio" / MCP_CONFIG_FILENAME


def test_missing_explicit_config_path_raises(tmp_path):
    missing = tmp_path / "nested" / "custom-mcp.toml"

    with pytest.raises(McpConfigError) as excinfo:
        load_mcp_config(config_path=missing)

    assert "見つかりません" in str(excinfo.value)


def test_empty_servers_table_returns_empty_tuple(tmp_path):
    catalog = _load("", tmp_path)
    assert catalog.exists is True
    assert catalog.servers == ()


def test_symlink_is_rejected(tmp_path):
    real = tmp_path / "real.toml"
    real.write_text(VALID_MCP_TOML, encoding="utf-8")
    link_dir = tmp_path / "home" / ".gemio"
    link_dir.mkdir(parents=True, exist_ok=True)
    link = link_dir / MCP_CONFIG_FILENAME
    link.symlink_to(real)

    with pytest.raises(McpConfigError) as excinfo:
        load_mcp_config(home_dir=tmp_path / "home")

    assert "シンボリックリンク" in str(excinfo.value)


def test_broken_symlink_is_rejected(tmp_path):
    link_dir = tmp_path / ".gemio"
    link_dir.mkdir(parents=True, exist_ok=True)
    link = link_dir / MCP_CONFIG_FILENAME
    link.symlink_to(tmp_path / "does-not-exist.toml")

    with pytest.raises(McpConfigError) as excinfo:
        load_mcp_config(home_dir=tmp_path)

    assert "シンボリックリンク" in str(excinfo.value)


def test_non_regular_file_is_rejected(tmp_path):
    target_dir = tmp_path / ".gemio" / MCP_CONFIG_FILENAME
    target_dir.mkdir(parents=True, exist_ok=True)

    with pytest.raises(McpConfigError) as excinfo:
        load_mcp_config(home_dir=tmp_path)

    assert "通常ファイル" in str(excinfo.value)


def test_oversized_file_is_rejected(tmp_path):
    path = _write_mcp_file(tmp_path, "#" * (MAX_MCP_CONFIG_FILE_BYTES + 1))

    with pytest.raises(McpConfigError) as excinfo:
        load_mcp_config(home_dir=tmp_path)

    assert "ファイルサイズ" in str(excinfo.value)
    assert path.exists()


def test_invalid_utf8_file_is_rejected(tmp_path):
    gemio_dir = tmp_path / ".gemio"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    (gemio_dir / MCP_CONFIG_FILENAME).write_bytes(b"\xff\xfe\x00\x01")

    with pytest.raises(McpConfigError) as excinfo:
        load_mcp_config(home_dir=tmp_path)

    assert "UTF-8" in str(excinfo.value)


def test_invalid_toml_is_rejected(tmp_path):
    message = _expect_error("[servers.demo\ncommand = 1\n", tmp_path)
    assert "TOML 構文" in message


# ---------------------------------------------------------------------------
# 2. 正常読込
# ---------------------------------------------------------------------------


def test_load_valid_catalog(tmp_path):
    catalog = _load(VALID_MCP_TOML, tmp_path)

    assert catalog.exists is True
    assert catalog.source_path == tmp_path.resolve() / ".gemio" / MCP_CONFIG_FILENAME
    assert [s.name for s in catalog.servers] == ["git", "docs"]
    assert all(isinstance(s, McpServerConfig) for s in catalog.servers)

    git, docs = catalog.servers

    # 最小構成は既定値が適用される
    assert git.transport == "stdio"
    assert git.command == "uvx"
    assert git.args == ("mcp-server-git", "--repository", ".")
    assert git.enabled is True
    assert git.approval == ApprovalRequirement.HIGH_RISK
    assert git.timeout_seconds == 60.0
    assert git.connect_timeout_seconds == 15.0
    assert git.pass_env == ()
    assert git.required_secrets == ()
    assert git.allowed_tools is None
    assert git.disabled_tools == ()
    assert git.max_output_chars == 40_000
    assert git.max_calls_per_turn is None
    assert git.max_calls_per_session is None
    assert git.description == "Git 操作用 MCP サーバー"

    # 詳細指定がすべて反映される
    assert docs.transport == "stdio"
    assert docs.command == "npx"
    assert docs.args == ("-y", "@example/docs-mcp@1.0.0")
    assert docs.enabled is True
    assert docs.approval == ApprovalRequirement.EXTERNAL_EGRESS
    assert docs.timeout_seconds == 60.0
    assert docs.connect_timeout_seconds == 15.0
    assert docs.pass_env == ("HTTP_PROXY",)
    assert docs.required_secrets == ("DOCS_API_KEY",)
    assert docs.allowed_tools == ("search_docs", "get_doc")
    assert docs.disabled_tools == ()
    assert docs.max_output_chars == 40_000
    assert docs.max_calls_per_turn == 10
    assert docs.max_calls_per_session == 50
    assert docs.description == "外部ドキュメント検索 MCP"


def test_explicit_config_path_is_used_over_home_dir(tmp_path):
    custom = tmp_path / "custom" / "my-mcp.toml"
    custom.parent.mkdir(parents=True, exist_ok=True)
    custom.write_text(_server('args = ["mcp-demo"]'), encoding="utf-8")

    catalog = load_mcp_config(home_dir=tmp_path / "other_home", config_path=custom)

    assert catalog.exists is True
    assert catalog.source_path == custom
    assert [s.name for s in catalog.servers] == ["demo"]


def test_servers_must_be_table(tmp_path):
    message = _expect_error('servers = "oops"\n', tmp_path)
    assert "'servers'" in message


def test_unknown_top_level_key_is_rejected(tmp_path):
    content = f'extra_key = "x"\n\n{_server("")}'
    message = _expect_error(content, tmp_path)
    assert "トップレベル" in message
    assert "'extra_key'" in message
    assert "servers" in message


def test_unknown_server_key_is_rejected(tmp_path):
    message = _expect_error(_server('unknown_option = 1'), tmp_path)
    assert "未知のキー" in message
    assert "'unknown_option'" in message


# ---------------------------------------------------------------------------
# 3. サーバー名検証
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["has space", "-leading", "_leading", "日本語", "a" * 33, "bad/name", "bad.name"],
)
def test_invalid_server_names_are_rejected(tmp_path, name):
    quoted = f'"{name}"'
    content = f'[servers.{quoted}]\ncommand = "uvx"\n'
    message = _expect_error(content, tmp_path)
    assert "サーバー名" in message


@pytest.mark.parametrize("name", ["a", "A-b_1", "a" * 32, "0demo"])
def test_valid_server_names_are_accepted(tmp_path, name):
    content = f'[servers."{name}"]\ncommand = "uvx"\n'
    catalog = _load(content, tmp_path)
    assert [s.name for s in catalog.servers] == [name]


def test_case_insensitive_duplicate_server_names_are_rejected(tmp_path):
    content = (
        '[servers.Docs]\ncommand = "uvx"\n\n'
        '[servers.docs]\ncommand = "npx"\n'
    )
    message = _expect_error(content, tmp_path)
    assert "衝突" in message
    assert "'Docs'" in message
    assert "'docs'" in message


# ---------------------------------------------------------------------------
# 4. 平文シークレット・生 env の拒否
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", sorted(FORBIDDEN_SECRET_FIELDS))
def test_forbidden_secret_keys_are_rejected(tmp_path, key):
    content = _server(f'{key} = ["{DUMMY_SECRET_VALUE}"]')
    message = _expect_error(content, tmp_path)

    assert "pass_env" in message
    assert "required_secrets" in message
    assert DUMMY_SECRET_VALUE not in message


@pytest.mark.parametrize("key", ["env", "environment"])
def test_env_key_message_explains_raw_env_prohibition(tmp_path, key):
    content = _server(f'{key} = {{ FOO = "{DUMMY_SECRET_VALUE}" }}')
    message = _expect_error(content, tmp_path)

    assert "mcp.toml へ環境変数の生値を直接記載することは禁止されています。" in message
    assert "環境変数名を参照する pass_env または required_secrets を使用してください。" in message
    assert DUMMY_SECRET_VALUE not in message


def test_forbidden_secret_key_at_top_level_is_rejected(tmp_path):
    content = f'api_key = "{DUMMY_SECRET_VALUE}"\n\n{_server("")}'
    message = _expect_error(content, tmp_path)

    assert "トップレベル" in message
    assert DUMMY_SECRET_VALUE not in message


def test_forbidden_secret_key_case_insensitive(tmp_path):
    content = _server(f'API_KEY = "{DUMMY_SECRET_VALUE}"')
    message = _expect_error(content, tmp_path)

    assert "平文の認証情報キー" in message
    assert DUMMY_SECRET_VALUE not in message


@pytest.mark.parametrize(
    "secret_arg",
    [
        "sk-" + "a" * 30,
        "AIza" + "B" * 25,
        "ghp_" + "c" * 30,
        "tvly-" + "d" * 20,
        "-----BEGIN RSA PRIVATE KEY-----",
        "API_KEY=abcdef123456",
    ],
)
def test_known_secret_patterns_in_args_are_rejected(tmp_path, secret_arg):
    content = _server(f'args = ["--token", "{secret_arg}"]')
    message = _expect_error(content, tmp_path)

    assert "args" in message
    assert "シークレット" in message
    assert secret_arg not in message


def test_non_secret_args_are_accepted(tmp_path):
    catalog = _load(
        _server('args = ["-y", "@example/docs-mcp@1.0.0", "--verbose"]'),
        tmp_path,
    )
    assert catalog.servers[0].args == (
        "-y",
        "@example/docs-mcp@1.0.0",
        "--verbose",
    )


# ---------------------------------------------------------------------------
# 5. 各フィールド検証
# ---------------------------------------------------------------------------


def test_non_stdio_transport_is_rejected(tmp_path):
    message = _expect_error(_server('transport = "http"'), tmp_path)
    assert "現在のバージョンでは transport = 'stdio' のみ対応しています" in message


def test_stdio_transport_is_accepted(tmp_path):
    catalog = _load(_server('transport = "stdio"'), tmp_path)
    assert catalog.servers[0].transport == "stdio"


def test_transport_type_error(tmp_path):
    message = _expect_error(_server("transport = 1"), tmp_path)
    assert "文字列" in message


def test_missing_command_is_rejected(tmp_path):
    message = _expect_error('[servers.demo]\nargs = ["x"]\n', tmp_path)
    assert "command" in message


def test_empty_command_is_rejected(tmp_path):
    message = _expect_error('[servers.demo]\ncommand = "   "\n', tmp_path)
    assert "空" in message


def test_command_is_trimmed(tmp_path):
    catalog = _load('[servers.demo]\ncommand = "  uvx  "\n', tmp_path)
    assert catalog.servers[0].command == "uvx"


def test_command_type_error(tmp_path):
    message = _expect_error('[servers.demo]\ncommand = 123\n', tmp_path)
    assert "文字列" in message


def test_args_type_errors(tmp_path):
    assert "リスト" in _expect_error(_server('args = "mcp-demo"'), tmp_path)
    assert "文字列" in _expect_error(_server("args = [1, 2]"), tmp_path)


def test_enabled_must_be_bool(tmp_path):
    assert "真偽値" in _expect_error(_server('enabled = "true"'), tmp_path)
    assert "真偽値" in _expect_error(_server("enabled = 1"), tmp_path)

    catalog = _load(_server("enabled = false"), tmp_path)
    assert catalog.servers[0].enabled is False


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("read_only", ApprovalRequirement.READ_ONLY),
        ("write_local", ApprovalRequirement.WRITE_LOCAL),
        ("high_risk", ApprovalRequirement.HIGH_RISK),
        ("external_egress", ApprovalRequirement.EXTERNAL_EGRESS),
    ],
)
def test_approval_values_are_converted(tmp_path, value, expected):
    catalog = _load(_server(f'approval = "{value}"'), tmp_path)
    assert catalog.servers[0].approval == expected


def test_invalid_approval_is_rejected(tmp_path):
    message = _expect_error(_server('approval = "dangerous"'), tmp_path)
    assert "approval" in message
    assert "read_only" in message
    assert "external_egress" in message


def test_approval_type_error(tmp_path):
    message = _expect_error(_server("approval = 1"), tmp_path)
    assert "文字列" in message


@pytest.mark.parametrize("value", ["1.0", "600.0", "60", "0.5e1"])
def test_timeout_seconds_valid_boundaries(tmp_path, value):
    catalog = _load(_server(f"timeout_seconds = {value}"), tmp_path)
    assert 1.0 <= catalog.servers[0].timeout_seconds <= 600.0


@pytest.mark.parametrize("value", ["0.9", "600.1", "-1.0", "nan", "inf", "-inf"])
def test_timeout_seconds_invalid_values(tmp_path, value):
    message = _expect_error(_server(f"timeout_seconds = {value}"), tmp_path)
    assert "timeout_seconds" in message


def test_timeout_seconds_type_errors(tmp_path):
    assert "数値" in _expect_error(_server('timeout_seconds = "60"'), tmp_path)
    assert "数値" in _expect_error(_server("timeout_seconds = true"), tmp_path)


@pytest.mark.parametrize("value", ["1.0", "120.0", "15"])
def test_connect_timeout_seconds_valid_boundaries(tmp_path, value):
    catalog = _load(_server(f"connect_timeout_seconds = {value}"), tmp_path)
    assert 1.0 <= catalog.servers[0].connect_timeout_seconds <= 120.0


@pytest.mark.parametrize("value", ["0.9", "120.1", "nan", "inf"])
def test_connect_timeout_seconds_invalid_values(tmp_path, value):
    message = _expect_error(_server(f"connect_timeout_seconds = {value}"), tmp_path)
    assert "connect_timeout_seconds" in message


def test_pass_env_and_required_secrets_are_deduplicated_in_order(tmp_path):
    catalog = _load(
        _server(
            'pass_env = ["HTTP_PROXY", "HTTPS_PROXY", "HTTP_PROXY"]\n'
            'required_secrets = ["B_KEY", "A_KEY", "B_KEY"]'
        ),
        tmp_path,
    )
    server = catalog.servers[0]
    assert server.pass_env == ("HTTP_PROXY", "HTTPS_PROXY")
    assert server.required_secrets == ("B_KEY", "A_KEY")


@pytest.mark.parametrize("key", ["pass_env", "required_secrets"])
def test_env_name_list_type_errors(tmp_path, key):
    assert "リスト" in _expect_error(_server(f'{key} = "HTTP_PROXY"'), tmp_path)
    assert "文字列" in _expect_error(_server(f"{key} = [1]"), tmp_path)


@pytest.mark.parametrize(
    "bad_name", ["1INVALID", "has-dash", "has space", "日本語", "", "  "]
)
def test_invalid_env_names_are_rejected(tmp_path, bad_name):
    message = _expect_error(
        _server(f'required_secrets = ["{bad_name}"]'),
        tmp_path,
    )
    assert "環境変数名として不正" in message
    # 値の漏洩防止のため、不正な名前自体はエラーに含めない
    if bad_name.strip():
        assert bad_name not in message


def test_allowed_tools_empty_list_is_rejected(tmp_path):
    message = _expect_error(_server("allowed_tools = []"), tmp_path)
    assert "allowed_tools" in message
    assert "空リスト" in message


def test_allowed_tools_and_disabled_tools_deduplication(tmp_path):
    catalog = _load(
        _server(
            'allowed_tools = ["a", "b", "a"]\n'
            'disabled_tools = ["b", "b"]'
        ),
        tmp_path,
    )
    server = catalog.servers[0]
    assert server.allowed_tools == ("a", "b")
    assert server.disabled_tools == ("b",)


def test_disabled_tools_empty_list_is_allowed(tmp_path):
    catalog = _load(_server("disabled_tools = []"), tmp_path)
    assert catalog.servers[0].disabled_tools == ()


@pytest.mark.parametrize("key", ["allowed_tools", "disabled_tools"])
def test_tool_name_list_type_errors(tmp_path, key):
    assert "リスト" in _expect_error(_server(f'{key} = "a"'), tmp_path)
    assert "文字列" in _expect_error(_server(f"{key} = [1]"), tmp_path)
    assert "空にできません" in _expect_error(_server(f'{key} = ["a", "  "]'), tmp_path)


@pytest.mark.parametrize("value", ["1000", "500000", "40000"])
def test_max_output_chars_valid_boundaries(tmp_path, value):
    catalog = _load(_server(f"max_output_chars = {value}"), tmp_path)
    assert catalog.servers[0].max_output_chars == int(value)


@pytest.mark.parametrize("value", ["999", "500001", "0", "-1"])
def test_max_output_chars_invalid_values(tmp_path, value):
    message = _expect_error(_server(f"max_output_chars = {value}"), tmp_path)
    assert "max_output_chars" in message


def test_max_output_chars_type_errors(tmp_path):
    assert "整数" in _expect_error(_server("max_output_chars = 40000.5"), tmp_path)
    assert "整数" in _expect_error(_server("max_output_chars = true"), tmp_path)
    assert "整数" in _expect_error(_server('max_output_chars = "40000"'), tmp_path)


@pytest.mark.parametrize("key", ["max_calls_per_turn", "max_calls_per_session"])
def test_max_calls_valid_and_invalid(tmp_path, key):
    catalog = _load(_server(f"{key} = 1"), tmp_path)
    assert getattr(catalog.servers[0], key) == 1

    assert "整数" in _expect_error(_server(f"{key} = 0"), tmp_path)
    assert "整数" in _expect_error(_server(f"{key} = -3"), tmp_path)
    assert "整数" in _expect_error(_server(f"{key} = true"), tmp_path)
    assert "整数" in _expect_error(_server(f"{key} = 1.5"), tmp_path)


def test_description_type_error(tmp_path):
    message = _expect_error(_server("description = 1"), tmp_path)
    assert "文字列" in message


def test_description_is_trimmed(tmp_path):
    catalog = _load(_server('description = "  説明  "'), tmp_path)
    assert catalog.servers[0].description == "説明"
