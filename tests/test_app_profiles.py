"""
`gemio.app.profiles`（接続先プロファイル設定基盤）の単体テスト。

開発者マシンの実ホームディレクトリに依存しないよう、すべて `tmp_path` と
`monkeypatch` を用いて検証します。
"""

from argparse import Namespace
from pathlib import Path
import os

import pytest

from gemio.app.config import AppConfig
from gemio.app.profiles import (
    ALLOWED_PROFILE_FIELDS,
    ALLOWED_TOP_LEVEL_FIELDS,
    FORBIDDEN_SECRET_FIELDS,
    MAX_PROFILES_FILE_BYTES,
    PROFILES_FILENAME,
    PROFILE_NAME_PATTERN,
    ConnectionProfile,
    ProfileCatalog,
    ProfileConfigError,
    format_profiles_listing,
    get_default_profiles_path,
    load_profile_catalog,
)
from gemio.core.llm_types import SAMPLING_PARAM_FIELDS

DUMMY_SECRET_VALUE = "DUMMY_SECRET_VALUE_SHOULD_NEVER_LEAK"

VALID_PROFILES_TOML = """
default_profile = "openrouter"

[profiles.openrouter]
provider = "openai"
base_url = "https://openrouter.ai/api/v1"
model = "anthropic/claude-3.7-sonnet"
key_name = "openrouter"
description = "OpenRouter 経由 Claude"

[profiles.implicit-openai]
base_url = "https://api.example.com/v1"
model = "some-model"

[profiles.gemini-work]
provider = "gemini"
model = "default"
key_name = "Gemini_Work"
description = "業務用 Gemini"

[profiles.local-ollama]
provider = "openai"
base_url = "http://localhost:11434/v1"
model = "qwen2.5-coder:14b"
description = "ローカル Ollama"
"""


def _write_profiles_file(home_dir: Path, content: str) -> Path:
    """`<home_dir>/.gemio/profiles.toml` を作成してパスを返すテスト用ヘルパー。"""
    gemio_dir = home_dir / ".gemio"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    path = gemio_dir / PROFILES_FILENAME
    path.write_text(content, encoding="utf-8")
    return path


def _load(content: str, home_dir: Path) -> ProfileCatalog:
    """TOML 文字列を書き込んでからカタログを読み込むテスト用ヘルパー。"""
    _write_profiles_file(home_dir, content)
    return load_profile_catalog(home_dir=home_dir)


def _expect_error(content: str, home_dir: Path) -> str:
    """読み込みが `ProfileConfigError` となることを検証し、そのメッセージを返す。"""
    with pytest.raises(ProfileConfigError) as excinfo:
        _load(content, home_dir)
    return str(excinfo.value)


# ---------------------------------------------------------------------------
# 定数・パス解決
# ---------------------------------------------------------------------------


def test_module_constants():
    assert PROFILES_FILENAME == "profiles.toml"
    assert MAX_PROFILES_FILE_BYTES == 1024 * 1024
    assert ALLOWED_TOP_LEVEL_FIELDS == frozenset(
        {"default_profile", "profiles", "models"}
    )
    assert ALLOWED_PROFILE_FIELDS == frozenset(
        {"provider", "base_url", "model", "key_name", "thinking", "description"}
    ) | SAMPLING_PARAM_FIELDS
    assert FORBIDDEN_SECRET_FIELDS == frozenset(
        {
            "api_key",
            "apikey",
            "api_token",
            "token",
            "secret",
            "password",
            "authorization",
        }
    )
    assert PROFILE_NAME_PATTERN.fullmatch("openrouter")
    assert PROFILE_NAME_PATTERN.fullmatch("local-ollama")
    assert PROFILE_NAME_PATTERN.fullmatch("a" * 64)
    assert PROFILE_NAME_PATTERN.fullmatch("a" * 65) is None
    assert issubclass(ProfileConfigError, ValueError)


def test_get_default_profiles_path_uses_home_dir(tmp_path):
    expected = tmp_path.resolve() / ".gemio" / "profiles.toml"
    assert get_default_profiles_path(tmp_path) == expected
    assert get_default_profiles_path(str(tmp_path)) == expected


def test_get_default_profiles_path_without_home_dir_uses_path_home():
    assert get_default_profiles_path() == Path.home().resolve() / ".gemio" / "profiles.toml"


# ---------------------------------------------------------------------------
# 1. 不在時ハンドリング
# ---------------------------------------------------------------------------


def test_missing_file_returns_empty_catalog(tmp_path):
    catalog = load_profile_catalog(home_dir=tmp_path)

    assert isinstance(catalog, ProfileCatalog)
    assert catalog.exists is False
    assert catalog.profiles == {}
    assert catalog.default_profile is None
    assert catalog.source_path == tmp_path.resolve() / ".gemio" / PROFILES_FILENAME


def test_missing_file_with_explicit_profiles_path(tmp_path):
    missing = tmp_path / "nested" / "custom-profiles.toml"

    catalog = load_profile_catalog(profiles_path=missing)

    assert catalog.exists is False
    assert catalog.profiles == {}
    assert catalog.source_path == missing


# ---------------------------------------------------------------------------
# 2. 正常読込
# ---------------------------------------------------------------------------


def test_load_valid_catalog(tmp_path):
    catalog = _load(VALID_PROFILES_TOML, tmp_path)

    assert catalog.exists is True
    assert catalog.source_path == tmp_path.resolve() / ".gemio" / PROFILES_FILENAME
    assert catalog.default_profile == "openrouter"
    assert set(catalog.profiles) == {
        "openrouter",
        "implicit-openai",
        "gemini-work",
        "local-ollama",
    }

    openrouter = catalog.profiles["openrouter"]
    assert openrouter.name == "openrouter"
    assert openrouter.provider == "openai"
    assert openrouter.base_url == "https://openrouter.ai/api/v1"
    assert openrouter.model == "anthropic/claude-3.7-sonnet"
    assert openrouter.key_name == "OPENROUTER"
    assert openrouter.description == "OpenRouter 経由 Claude"
    assert openrouter.api_key_env == "GEMIO_API_KEY_OPENROUTER"
    assert openrouter.effective_provider == "openai"

    implicit = catalog.profiles["implicit-openai"]
    assert implicit.provider is None
    assert implicit.effective_provider == "openai"
    assert implicit.api_key_env is None
    assert implicit.description == ""

    gemini_work = catalog.profiles["gemini-work"]
    assert gemini_work.provider == "gemini"
    assert gemini_work.base_url is None
    assert gemini_work.key_name == "GEMINI_WORK"
    assert gemini_work.api_key_env == "GEMIO_API_KEY_GEMINI_WORK"
    assert gemini_work.effective_provider == "gemini"

    local = catalog.profiles["local-ollama"]
    assert local.key_name is None
    assert local.api_key_env is None
    assert local.effective_provider == "openai"


def test_profile_without_base_url_and_provider_defaults_to_gemini():
    profile = ConnectionProfile(name="plain")

    assert profile.effective_provider == "gemini"
    assert profile.api_key_env is None


def test_normalization_of_values(tmp_path):
    catalog = _load(
        """
        [profiles.mixed-case]
        provider = "  OpenAI  "
        base_url = "  https://example.com/v1  "
        model = "   "
        key_name = "  openrouter  "
        description = "  trim me  "
        """,
        tmp_path,
    )

    profile = catalog.profiles["mixed-case"]
    assert profile.provider == "openai"
    assert profile.base_url == "https://example.com/v1"
    assert profile.model is None
    assert profile.key_name == "OPENROUTER"
    assert profile.description == "trim me"


def test_explicit_profiles_path_is_used(tmp_path):
    explicit = tmp_path / "explicit" / PROFILES_FILENAME
    explicit.parent.mkdir(parents=True, exist_ok=True)
    explicit.write_text(
        """
        [profiles.only]
        provider = "gemini"
        """,
        encoding="utf-8",
    )

    catalog = load_profile_catalog(home_dir=tmp_path, profiles_path=explicit)

    assert catalog.exists is True
    assert catalog.source_path == explicit
    assert list(catalog.profiles) == ["only"]


# ---------------------------------------------------------------------------
# 3. 読込時の環境変数未設定許容
# ---------------------------------------------------------------------------


def test_load_succeeds_when_api_key_env_vars_are_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMIO_API_KEY_OPENROUTER", raising=False)
    monkeypatch.delenv("GEMIO_API_KEY_GEMINI_WORK", raising=False)

    catalog = _load(VALID_PROFILES_TOML, tmp_path)

    assert catalog.profiles["openrouter"].api_key_env == "GEMIO_API_KEY_OPENROUTER"
    assert os.environ.get("GEMIO_API_KEY_OPENROUTER") is None


# ---------------------------------------------------------------------------
# 4. 平文シークレット記述の明示拒否
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "secret_field",
    ["api_key", "apikey", "api_token", "token", "secret", "password", "authorization"],
)
def test_plaintext_secret_field_is_rejected(tmp_path, secret_field):
    content = f"""
    [profiles.leaky]
    provider = "openai"
    base_url = "https://example.com/v1"
    {secret_field} = "{DUMMY_SECRET_VALUE}"
    """

    message = _expect_error(content, tmp_path)

    assert secret_field in message
    assert "平文の認証情報キー" in message
    assert "key_name" in message
    assert "GEMIO_API_KEY_<NAME>" in message
    assert DUMMY_SECRET_VALUE not in message


@pytest.mark.parametrize("secret_field", ["api_key", "token", "password"])
def test_plaintext_secret_field_is_rejected_case_insensitively(tmp_path, secret_field):
    content = f"""
    [profiles.leaky]
    {secret_field.upper()} = "{DUMMY_SECRET_VALUE}"
    """

    message = _expect_error(content, tmp_path)

    assert "平文の認証情報キー" in message
    assert DUMMY_SECRET_VALUE not in message


def test_plaintext_secret_field_at_top_level_is_rejected(tmp_path):
    content = f"""
    api_key = "{DUMMY_SECRET_VALUE}"

    [profiles.safe]
    provider = "gemini"
    """

    message = _expect_error(content, tmp_path)

    assert "平文の認証情報キー" in message
    assert DUMMY_SECRET_VALUE not in message


# ---------------------------------------------------------------------------
# 5. スキーマ・タイポ・型検証
# ---------------------------------------------------------------------------


def test_unknown_top_level_key_is_rejected(tmp_path):
    content = """
    default_profile = "safe"

    [profiles.safe]
    provider = "gemini"
    """

    content = content.replace(
        'default_profile = "safe"',
        'default_profile = "safe"\nunknown_option = true',
    )
    message = _expect_error(content, tmp_path)

    assert "未知のキー" in message
    assert "unknown_option" in message


@pytest.mark.parametrize("unknown_key", ["base-url", "models", "apikey_name", "base_url_typo"])
def test_unknown_profile_key_is_rejected(tmp_path, unknown_key):
    content = f"""
    [profiles.typo]
    provider = "openai"
    {unknown_key} = "value"
    """

    message = _expect_error(content, tmp_path)

    assert "未知のキー" in message
    assert unknown_key in message


@pytest.mark.parametrize(
    "profile_name",
    [
        "bad name",
        "bad$name",
        "bad.name",
        "bad/name",
        "a" * 65,
        "-leading-hyphen",
    ],
)
def test_invalid_profile_name_is_rejected(tmp_path, profile_name):
    content = f"""
    [profiles."{profile_name}"]
    provider = "gemini"
    """

    message = _expect_error(content, tmp_path)

    assert "プロファイル名" in message


def test_profile_body_must_be_table(tmp_path):
    content = """
    [profiles]
    not_a_table = "value"
    """

    message = _expect_error(content, tmp_path)

    assert "テーブル" in message


def test_profiles_must_be_table(tmp_path):
    content = 'profiles = "not-a-table"\n'

    message = _expect_error(content, tmp_path)

    assert "profiles" in message


def test_invalid_provider_is_rejected(tmp_path):
    content = """
    [profiles.bad]
    provider = "anthropic"
    """

    message = _expect_error(content, tmp_path)

    assert "provider" in message
    assert "gemini" in message
    assert "openai" in message


def test_gemini_with_base_url_is_rejected(tmp_path):
    content = """
    [profiles.conflict]
    provider = "gemini"
    base_url = "https://example.com/v1"
    """

    message = _expect_error(content, tmp_path)

    assert "base_url" in message
    assert "gemini" in message


def test_missing_default_profile_is_rejected(tmp_path):
    content = """
    default_profile = "ghost"

    [profiles.real]
    provider = "gemini"
    """

    message = _expect_error(content, tmp_path)

    assert "ghost" in message
    assert "定義されていません" in message


def test_empty_default_profile_is_rejected(tmp_path):
    content = 'default_profile = "   "\n'

    message = _expect_error(content, tmp_path)

    assert "default_profile" in message


def test_non_string_default_profile_is_rejected(tmp_path):
    content = "default_profile = 123\n"

    message = _expect_error(content, tmp_path)

    assert "default_profile" in message


@pytest.mark.parametrize("field", ["provider", "base_url", "model", "key_name", "description"])
def test_non_string_field_is_rejected(tmp_path, field):
    content = f"""
    [profiles.bad]
    {field} = 123
    """

    message = _expect_error(content, tmp_path)

    assert field in message
    assert "文字列" in message


@pytest.mark.parametrize(
    "raw_key_name",
    [
        "sk-raw-secret-abcdef123456",
        "GEMIO_API_KEY_OPENROUTER",
        "with space",
        "a" * 40,
    ],
)
def test_invalid_key_name_is_rejected_without_echo(tmp_path, raw_key_name):
    content = f"""
    [profiles.badkey]
    provider = "openai"
    base_url = "https://example.com/v1"
    key_name = "{raw_key_name}"
    """

    message = _expect_error(content, tmp_path)

    assert "key_name" in message
    assert raw_key_name not in message


@pytest.mark.parametrize(
    "raw_base_url",
    [
        "https://user:pass@example.com/v1",
        "https://example.com/v1?api_key=SECRET_QUERY_VALUE",
        "file:///tmp/secret-model-path",
        "ftp://example.com/v1",
        "not-a-url",
    ],
)
def test_invalid_base_url_is_rejected_without_echo(tmp_path, raw_base_url):
    content = f"""
    [profiles.badurl]
    provider = "openai"
    base_url = "{raw_base_url}"
    """

    message = _expect_error(content, tmp_path)

    assert "base_url" in message
    assert raw_base_url not in message
    assert "SECRET_QUERY_VALUE" not in message


def test_invalid_toml_syntax_is_rejected(tmp_path):
    content = """
    [profiles.broken
    provider = "gemini"
    """

    message = _expect_error(content, tmp_path)

    assert "TOML" in message


def test_non_utf8_file_is_rejected(tmp_path):
    gemio_dir = tmp_path / ".gemio"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    path = gemio_dir / PROFILES_FILENAME
    path.write_bytes(b"\xff\xfe[profiles.bad]\n")

    with pytest.raises(ProfileConfigError) as excinfo:
        load_profile_catalog(home_dir=tmp_path)

    assert "UTF-8" in str(excinfo.value)


# ---------------------------------------------------------------------------
# 6. ファイル安全性ガード
# ---------------------------------------------------------------------------


def test_symlink_is_rejected(tmp_path):
    real_file = tmp_path / "real-profiles.toml"
    real_file.write_text("[profiles.a]\nprovider = \"gemini\"\n", encoding="utf-8")

    gemio_dir = tmp_path / ".gemio"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    link = gemio_dir / PROFILES_FILENAME
    link.symlink_to(real_file)

    with pytest.raises(ProfileConfigError) as excinfo:
        load_profile_catalog(home_dir=tmp_path)

    assert "シンボリックリンク" in str(excinfo.value)


def test_broken_symlink_is_rejected(tmp_path):
    gemio_dir = tmp_path / ".gemio"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    link = gemio_dir / PROFILES_FILENAME
    link.symlink_to(tmp_path / "missing-target.toml")

    with pytest.raises(ProfileConfigError) as excinfo:
        load_profile_catalog(home_dir=tmp_path)

    assert "シンボリックリンク" in str(excinfo.value)


def test_directory_instead_of_file_is_rejected(tmp_path):
    gemio_dir = tmp_path / ".gemio"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    (gemio_dir / PROFILES_FILENAME).mkdir()

    with pytest.raises(ProfileConfigError) as excinfo:
        load_profile_catalog(home_dir=tmp_path)

    assert "通常ファイル" in str(excinfo.value)


def test_oversized_file_is_rejected(tmp_path):
    gemio_dir = tmp_path / ".gemio"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    path = gemio_dir / PROFILES_FILENAME
    path.write_bytes(b"#" * (MAX_PROFILES_FILE_BYTES + 1))

    with pytest.raises(ProfileConfigError) as excinfo:
        load_profile_catalog(home_dir=tmp_path)

    assert "ファイルサイズ" in str(excinfo.value)


def test_file_at_size_limit_is_accepted(tmp_path):
    gemio_dir = tmp_path / ".gemio"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    path = gemio_dir / PROFILES_FILENAME
    path.write_bytes(b"#" * MAX_PROFILES_FILE_BYTES)

    catalog = load_profile_catalog(home_dir=tmp_path)

    assert catalog.exists is True
    assert catalog.profiles == {}


# ---------------------------------------------------------------------------
# 7. format_profiles_listing()
# ---------------------------------------------------------------------------


def test_format_listing_when_file_missing(tmp_path):
    catalog = load_profile_catalog(home_dir=tmp_path)

    listing = format_profiles_listing(catalog)

    assert str(tmp_path.resolve() / ".gemio" / PROFILES_FILENAME) in listing
    assert "key_name" in listing
    assert "GEMIO_API_KEY_" in listing
    assert "default_profile" in listing


def test_format_listing_when_no_profiles_defined(tmp_path):
    catalog = _load("# プロファイル未定義\n", tmp_path)

    listing = format_profiles_listing(catalog)

    assert catalog.exists is True
    assert str(tmp_path.resolve() / ".gemio" / PROFILES_FILENAME) in listing
    assert "key_name" in listing


def test_format_listing_with_profiles(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMIO_API_KEY_OPENROUTER", DUMMY_SECRET_VALUE)
    monkeypatch.delenv("GEMIO_API_KEY_GEMINI_WORK", raising=False)
    catalog = _load(VALID_PROFILES_TOML, tmp_path)

    listing = format_profiles_listing(catalog)

    assert str(tmp_path.resolve() / ".gemio" / PROFILES_FILENAME) in listing
    assert "(default)" in listing
    assert "[openai]" in listing
    assert "[gemini]" in listing
    assert "GEMIO_API_KEY_OPENROUTER (設定済)" in listing
    assert "GEMIO_API_KEY_GEMINI_WORK (未設定)" in listing
    assert "(既定/不要)" in listing
    assert "OpenRouter 経由 Claude" in listing
    assert "業務用 Gemini" in listing
    assert "anthropic/claude-3.7-sonnet" in listing
    assert "https://openrouter.ai/api/v1" in listing
    assert "openrouter (default)" in listing
    # 環境変数の値そのものは絶対に出力しない
    assert DUMMY_SECRET_VALUE not in listing
    assert "DUMMY_SECRET" not in listing


def test_format_listing_reports_unset_state_when_env_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMIO_API_KEY_OPENROUTER", "   ")
    catalog = _load(VALID_PROFILES_TOML, tmp_path)

    listing = format_profiles_listing(catalog)

    assert "GEMIO_API_KEY_OPENROUTER (未設定)" in listing


def test_format_listing_does_not_emit_env_values(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMIO_API_KEY_OPENROUTER", DUMMY_SECRET_VALUE)
    catalog = _load(VALID_PROFILES_TOML, tmp_path)

    listing = format_profiles_listing(catalog)

    for line in listing.splitlines():
        assert DUMMY_SECRET_VALUE not in line


# ---------------------------------------------------------------------------
# 8. thinking（思考の深度）フィールド
# ---------------------------------------------------------------------------


def test_thinking_field_is_loaded_and_normalized(tmp_path):
    """
    `thinking` キーが読み込まれ、前後空白除去・小文字正規化され、
    実効プロバイダ（provider 明示 / base_url からの推定）に応じて検証されること
    """
    catalog = _load(
        """
        [profiles.gemini-high]
        provider = "gemini"
        thinking = "  HIGH  "

        [profiles.openai-none]
        provider = "openai"
        base_url = "https://example.com/v1"
        thinking = "None"

        [profiles.implicit-openai-max]
        base_url = "https://example.com/v1"
        thinking = "max"

        [profiles.unset]
        provider = "gemini"
        """,
        tmp_path,
    )

    assert catalog.profiles["gemini-high"].thinking == "high"
    assert catalog.profiles["openai-none"].thinking == "none"
    # provider 省略 + base_url あり -> 実効プロバイダ openai として max を受理
    assert catalog.profiles["implicit-openai-max"].thinking == "max"
    assert catalog.profiles["unset"].thinking is None


def test_thinking_blank_is_treated_as_unset(tmp_path):
    catalog = _load(
        """
        [profiles.blank]
        provider = "gemini"
        thinking = "   "
        """,
        tmp_path,
    )

    assert catalog.profiles["blank"].thinking is None


@pytest.mark.parametrize(
    "bad_thinking",
    ["turbo", "1024", "0", "thinking_budget=1024", "high,low"],
)
def test_invalid_thinking_is_rejected(tmp_path, bad_thinking):
    content = f"""
    [profiles.bad]
    provider = "gemini"
    thinking = "{bad_thinking}"
    """

    message = _expect_error(content, tmp_path)

    assert "thinking" in message
    assert "指定可能な値" in message


@pytest.mark.parametrize("bad_thinking", ["none", "max"])
def test_gemini_thinking_none_and_max_are_rejected(tmp_path, bad_thinking):
    """provider 省略（gemini 推定）・明示の双方で Gemini の none / max が拒否されること"""
    implicit_message = _expect_error(
        f"""
        [profiles.implicit]
        thinking = "{bad_thinking}"
        """,
        tmp_path,
    )
    assert "thinking" in implicit_message
    assert "Gemini" in implicit_message
    assert "minimal" in implicit_message

    explicit_message = _expect_error(
        f"""
        [profiles.explicit]
        provider = "gemini"
        thinking = "{bad_thinking}"
        """,
        tmp_path,
    )
    assert "Gemini" in explicit_message
    assert "minimal" in explicit_message


def test_non_string_thinking_is_rejected(tmp_path):
    message = _expect_error(
        """
        [profiles.bad]
        provider = "gemini"
        thinking = 3
        """,
        tmp_path,
    )

    assert "thinking" in message
    assert "文字列" in message


def test_unknown_profile_key_message_lists_thinking_as_allowed(tmp_path):
    message = _expect_error(
        """
        [profiles.typo]
        provider = "gemini"
        thinkin = "high"
        """,
        tmp_path,
    )

    assert "未知のキー" in message
    assert "thinkin" in message
    assert "thinking" in message


def test_format_listing_includes_thinking_only_when_set(tmp_path):
    catalog = _load(
        """
        [profiles.with-thinking]
        provider = "gemini"
        model = "default"
        thinking = "high"

        [profiles.without-thinking]
        provider = "gemini"
        model = "default"
        """,
        tmp_path,
    )

    listing = format_profiles_listing(catalog)
    with_line = next(
        line for line in listing.splitlines() if "with-thinking" in line
    )
    without_line = next(
        line for line in listing.splitlines() if "without-thinking" in line
    )

    assert "thinking=high" in with_line
    assert "thinking=" not in without_line


# ---------------------------------------------------------------------------
# 9. サンプリングパラメータ（[models."<model_id>"] / [profiles.<name>]）
# ---------------------------------------------------------------------------


def test_models_and_profiles_sampling_params_are_loaded_and_normalized(tmp_path):
    """[models."<model_id>"]（org/model:tag 形式含む）と [profiles.<name>] の 7 パラメータが
    読み込まれ、int -> float 正規化されること"""
    catalog = _load(
        """
        default_profile = "local-creative"

        [models."org/model:tag"]
        temperature = 1
        top_p = 1
        top_k = 20
        max_output_tokens = 8192
        presence_penalty = 0
        frequency_penalty = -1
        seed = -42

        [profiles.local-creative]
        provider = "openai"
        base_url = "http://localhost:11434/v1"
        model = "org/model:tag"
        temperature = 1.0
        presence_penalty = 0.4
        """,
        tmp_path,
    )

    model_sampling = catalog.model_sampling["org/model:tag"]
    assert model_sampling.temperature == 1.0
    assert isinstance(model_sampling.temperature, float)
    assert model_sampling.top_p == 1.0
    assert model_sampling.top_k == 20
    assert model_sampling.max_output_tokens == 8192
    assert model_sampling.presence_penalty == 0.0
    assert isinstance(model_sampling.presence_penalty, float)
    assert model_sampling.frequency_penalty == -1.0
    assert model_sampling.seed == -42

    profile = catalog.profiles["local-creative"]
    assert profile.sampling.temperature == 1.0
    assert profile.sampling.presence_penalty == 0.4
    assert profile.sampling.top_p is None
    assert profile.sampling.top_k is None


def test_models_must_be_table(tmp_path):
    message = _expect_error('models = "not-a-table"\n', tmp_path)

    assert "models" in message
    assert "テーブル" in message


def test_model_entry_must_be_table(tmp_path):
    message = _expect_error(
        """
        [models]
        some_model = "not-a-table"
        """,
        tmp_path,
    )

    assert "テーブル" in message


def test_empty_model_id_is_rejected(tmp_path):
    message = _expect_error(
        """
        [models.""]
        temperature = 0.5
        """,
        tmp_path,
    )

    assert "空" in message
    assert "モデルID" in message


def test_too_long_model_id_is_rejected(tmp_path):
    long_id = "a" * 257
    message = _expect_error(
        f"""
        [models."{long_id}"]
        temperature = 0.5
        """,
        tmp_path,
    )

    assert "長すぎます" in message
    assert "256" in message


def test_model_id_with_control_char_is_rejected(tmp_path):
    content = '[models."bad\\u0001id"]\ntemperature = 0.5\n'
    message = _expect_error(content, tmp_path)

    assert "制御文字" in message


def test_duplicate_model_id_after_strip_is_rejected(tmp_path):
    message = _expect_error(
        """
        [models." model "]
        temperature = 0.5

        [models."model"]
        top_p = 0.9
        """,
        tmp_path,
    )

    assert "重複" in message
    assert "model" in message


def test_unknown_key_in_model_entry_is_rejected(tmp_path):
    message = _expect_error(
        """
        [models."m1"]
        temperature = 0.5
        unknown_key = 1
        """,
        tmp_path,
    )

    assert "未知のキー" in message
    assert "unknown_key" in message


@pytest.mark.parametrize("secret_field", ["api_key", "token", "password"])
def test_plaintext_secret_field_in_model_entry_is_rejected(tmp_path, secret_field):
    message = _expect_error(
        f"""
        [models."m1"]
        {secret_field} = "{DUMMY_SECRET_VALUE}"
        """,
        tmp_path,
    )

    assert "平文の認証情報キー" in message
    assert "モデル別設定 'm1'" in message
    assert DUMMY_SECRET_VALUE not in message


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("temperature", "3.0"),
        ("temperature", "true"),
        ("top_p", "1.5"),
        ("top_k", "0"),
        ("top_k", "20.0"),
        ("max_output_tokens", "0"),
        ("presence_penalty", "-2.5"),
        ("frequency_penalty", "2.5"),
        ("seed", "1.5"),
        ("seed", "true"),
    ],
)
def test_invalid_sampling_value_in_model_entry_is_rejected(tmp_path, field, bad_value):
    message = _expect_error(
        f"""
        [models."m1"]
        {field} = {bad_value}
        """,
        tmp_path,
    )

    assert "サンプリングパラメータ" in message


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("temperature", "3.0"),
        ("top_p", "1.5"),
        ("top_k", "0"),
        ("top_k", "20.0"),
        ("seed", "true"),
    ],
)
def test_invalid_sampling_value_in_profile_is_rejected(tmp_path, field, bad_value):
    message = _expect_error(
        f"""
        [profiles.bad]
        provider = "gemini"
        {field} = {bad_value}
        """,
        tmp_path,
    )

    assert "プロファイル 'bad'" in message
    assert "サンプリングパラメータ" in message


def test_profile_secret_rejection_message_uses_profile_context_label(tmp_path):
    """[profiles.<name>] の平文機密キー拒否メッセージが [models."..."] と同じ形式で統一されていること"""
    message = _expect_error(
        f"""
        [profiles.leaky]
        provider = "gemini"
        api_key = "{DUMMY_SECRET_VALUE}"
        """,
        tmp_path,
    )

    assert "プロファイル 'leaky'" in message
    assert "平文の認証情報キー" in message
    assert DUMMY_SECRET_VALUE not in message


def test_format_listing_excludes_sampling_parameters(tmp_path):
    """format_profiles_listing() の出力にサンプリングパラメータが含まれないこと"""
    catalog = _load(
        """
        [models."qwen2.5-coder:14b"]
        temperature = 0.6
        top_p = 0.95
        top_k = 20
        max_output_tokens = 8192
        presence_penalty = 0.4
        frequency_penalty = 0.3
        seed = 42

        [profiles.local]
        provider = "openai"
        base_url = "http://localhost:11434/v1"
        model = "qwen2.5-coder:14b"
        temperature = 1.0
        presence_penalty = 0.5
        """,
        tmp_path,
    )

    listing = format_profiles_listing(catalog)
    for param_name in (
        "temperature",
        "top_p",
        "top_k",
        "max_output_tokens",
        "presence_penalty",
        "frequency_penalty",
        "seed",
    ):
        assert param_name not in listing
    assert "qwen2.5-coder:14b" in listing


SAMPLING_PROFILES_TOML = """
default_profile = "local-coding"

[models."qwen2.5-coder:14b"]
temperature = 0.6
top_p = 0.95
top_k = 20
max_output_tokens = 8192

[models."gemini-4-neon"]
temperature = 0.2

[profiles.local-coding]
provider = "openai"
base_url = "http://localhost:11434/v1"
model = "qwen2.5-coder:14b"
temperature = 1.0
presence_penalty = 0.4
"""


def _app_ns(tmp_path: Path, **kwargs) -> Namespace:
    base = {
        "project_dir": str(tmp_path),
        "provider": None,
        "base_url": None,
        "model": None,
        "key_name": None,
        "profile": None,
    }
    base.update(kwargs)
    return Namespace(**base)


def test_app_config_sampling_merge_priority_profile_over_model_over_unset(tmp_path):
    """AppConfig のマージ優先順位（[profiles.<name>] > [models."<M>"] > 未指定）を検証する"""
    _write_profiles_file(tmp_path, SAMPLING_PROFILES_TOML)

    cfg = AppConfig.from_namespace(_app_ns(tmp_path), user_home_dir=tmp_path)
    assert cfg.profile_name == "local-coding"
    assert cfg.provider == "openai"
    assert cfg.resolved_initial_model == "qwen2.5-coder:14b"
    assert cfg.profile_model_id == "qwen2.5-coder:14b"
    assert cfg.profile_sampling.temperature == 1.0
    assert cfg.profile_sampling.presence_penalty == 0.4

    resolved = cfg.resolve_sampling_for_model("qwen2.5-coder:14b")
    # プロファイル指定フィールドがモデル別設定を上書き
    assert resolved.temperature == 1.0
    assert resolved.presence_penalty == 0.4
    # モデル別設定の未上書きフィールドを継承
    assert resolved.top_p == 0.95
    assert resolved.top_k == 20
    assert resolved.max_output_tokens == 8192
    # どこにも未指定のフィールドは None
    assert resolved.frequency_penalty is None
    assert resolved.seed is None

    # プロファイル対象外のモデルはモデル別設定のみ適用される
    other = cfg.resolve_sampling_for_model("gemini-4-neon")
    assert other.temperature == 0.2
    assert other.top_p is None
    assert other.presence_penalty is None


def test_app_config_explicit_provider_or_base_url_skips_default_profile_but_applies_models(
    tmp_path,
):
    """
    --provider / --base-url 明示指定時に default_profile は暗黙適用されず、
    [models."<model_id>"] のみが自動適用されること
    """
    _write_profiles_file(tmp_path, SAMPLING_PROFILES_TOML)

    cfg_provider = AppConfig.from_namespace(
        _app_ns(tmp_path, provider="gemini"),
        user_home_dir=tmp_path,
    )
    assert cfg_provider.profile_name is None
    assert cfg_provider.profile_model_id is None
    assert cfg_provider.profile_sampling.is_empty is True
    gemini_resolved = cfg_provider.resolve_sampling_for_model("gemini-4-neon")
    assert gemini_resolved.temperature == 0.2
    assert gemini_resolved.presence_penalty is None

    cfg_base_url = AppConfig.from_namespace(
        _app_ns(
            tmp_path,
            base_url="http://localhost:11434/v1",
            model="qwen2.5-coder:14b",
        ),
        user_home_dir=tmp_path,
    )
    assert cfg_base_url.profile_name is None
    assert cfg_base_url.provider == "openai"
    resolved = cfg_base_url.resolve_sampling_for_model("qwen2.5-coder:14b")
    assert resolved.temperature == 0.6
    assert resolved.top_p == 0.95
    assert resolved.top_k == 20
    assert resolved.max_output_tokens == 8192
    # プロファイル側の上書きは適用されない
    assert resolved.presence_penalty is None
