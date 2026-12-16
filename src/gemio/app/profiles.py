"""
接続先プロファイル設定ファイル（`~/.gemio/profiles.toml`）の読込・厳格検証・一覧整形モジュール。

外部 SDK や UI フレームワークに一切依存せず、TOML 解析には Python 標準ライブラリの
`tomllib` のみを使用します。API キーの生値は一切保持せず、参照先の環境変数名
（`GEMIO_API_KEY_<NAME>`）とその設定有無のみを扱います。

`[profiles.<name>]` に加え、トップレベルの `[models."<model_id>"]` による
モデル別サンプリングパラメータ設定（7 項目）も読み込み・厳格検証します。
"""

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import tomllib

from gemio.core.llm_client import (
    key_name_to_env_var,
    normalize_api_key_name,
    validate_base_url,
)
from gemio.core.llm_types import SAMPLING_PARAM_FIELDS, SamplingConfig
from gemio.core.models import VALID_PROVIDERS, normalize_thinking_level

PROFILES_FILENAME = "profiles.toml"
PROFILE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
MAX_PROFILES_FILE_BYTES = 1024 * 1024
MAX_MODEL_ID_LENGTH = 256
ALLOWED_TOP_LEVEL_FIELDS = frozenset({"default_profile", "profiles", "models"})
ALLOWED_PROFILE_FIELDS = (
    frozenset({"provider", "base_url", "model", "key_name", "thinking", "description"})
    | SAMPLING_PARAM_FIELDS
)
ALLOWED_MODEL_FIELDS = SAMPLING_PARAM_FIELDS
FORBIDDEN_SECRET_FIELDS = frozenset(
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


class ProfileConfigError(ValueError):
    """
    `profiles.toml` のファイル安全性・構文・スキーマ・セキュリティ違反を表す例外。

    `ValueError` を継承しているため、呼び出し側（App / CLI 層）で一括して
    起動エラーへ変換できます。
    """


@dataclass(frozen=True)
class ConnectionProfile:
    """
    単一の接続先プロファイル定義を表す不変データクラス。

    セキュリティ要件:
        API キーの生値は一切保持せず、`key_name`（識別子）と、そこから導出される
        参照先環境変数名（`api_key_env`）のみを保持します。
    """

    name: str
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    key_name: str | None = None
    thinking: str | None = None
    description: str = ""
    sampling: SamplingConfig = field(default_factory=SamplingConfig)

    @property
    def api_key_env(self) -> str | None:
        """`key_name` に対応する参照先環境変数名（例: `GEMIO_API_KEY_OPENROUTER`）を返します。"""
        if not self.key_name:
            return None
        return key_name_to_env_var(self.key_name)

    @property
    def effective_provider(self) -> str:
        """実効プロバイダ（`provider` 明示時はその値、省略時は `base_url` 有無から推定）を返します。"""
        if self.provider:
            return self.provider
        if self.base_url:
            return "openai"
        return "gemini"


@dataclass(frozen=True)
class ProfileCatalog:
    """
    `profiles.toml` の読込結果を表す不変データクラス。

    `exists=False` の場合は設定ファイルが存在しないことを示し、`profiles` は空辞書となります。
    """

    source_path: Path
    exists: bool
    default_profile: str | None = None
    profiles: dict[str, ConnectionProfile] = field(default_factory=dict)
    model_sampling: dict[str, SamplingConfig] = field(default_factory=dict)


def get_default_profiles_path(home_dir: str | Path | None = None) -> Path:
    """
    ユーザーホーム配下のプロファイル設定ファイルパス（`<home>/.gemio/profiles.toml`）を返します。

    Args:
        home_dir: ホームディレクトリの上書き指定（テスト用 DI）。未指定時は `Path.home()`。

    Returns:
        プロファイル設定ファイルの絶対パス。
    """
    base_home = Path(home_dir).resolve() if home_dir is not None else Path.home().resolve()
    return base_home / ".gemio" / PROFILES_FILENAME


def _get_str_field(body: dict[str, object], key: str, profile_name: str) -> str:
    """プロファイル内の任意フィールドを取得し、文字列型であることを検証します（未指定時は空文字）。"""
    value = body.get(key, "")
    if not isinstance(value, str):
        raise ProfileConfigError(
            f"profiles.toml のプロファイル '{profile_name}' の '{key}' は"
            "文字列で指定してください。"
        )
    return value


def _reject_forbidden_secret_fields(context_label: str, body: dict[str, object]) -> None:
    """平文認証情報キーを明示拒否します（値はエラーメッセージへ含めません）。"""
    for raw_key in body:
        if not isinstance(raw_key, str):
            continue
        if raw_key.strip().lower() in FORBIDDEN_SECRET_FIELDS:
            raise ProfileConfigError(
                f"profiles.toml の {context_label} に平文の認証情報キー"
                f"（'{raw_key}'）は記載できません。'key_name' と環境変数 "
                "'GEMIO_API_KEY_<NAME>' を使用してください。"
            )


def _reject_unknown_profile_fields(name: str, body: dict[str, object]) -> None:
    """プロファイル内の未知キー（タイポ等）を検知して拒否します。"""
    unknown = sorted(
        key for key in body if isinstance(key, str) and key not in ALLOWED_PROFILE_FIELDS
    )
    if unknown:
        allowed = ", ".join(sorted(ALLOWED_PROFILE_FIELDS))
        raise ProfileConfigError(
            f"profiles.toml のプロファイル '{name}' に未知のキーが含まれています: "
            f"{', '.join(repr(key) for key in unknown)}。"
            f"指定可能なキーは {allowed} です。"
        )


def _reject_unknown_model_fields(model_id: str, body: dict[str, object]) -> None:
    """モデル別設定内の未知キー（タイポ等）を検知して拒否します。"""
    unknown = sorted(
        key for key in body if isinstance(key, str) and key not in ALLOWED_MODEL_FIELDS
    )
    if unknown:
        allowed = ", ".join(sorted(ALLOWED_MODEL_FIELDS))
        raise ProfileConfigError(
            f"profiles.toml のモデル別設定 '{model_id}' に未知のキーが含まれています: "
            f"{', '.join(repr(key) for key in unknown)}。"
            f"指定可能なキーは {allowed} です。"
        )


def _parse_sampling_fields(
    body: dict[str, object],
    context_label: str,
) -> SamplingConfig:
    """
    テーブル本体から 7 種のサンプリングパラメータを取り出し、`SamplingConfig` を構築します。

    未指定のパラメータは `None`（未指定）として扱います。

    Args:
        body: プロファイル本体またはモデル別設定本体のテーブル。
        context_label: エラーメッセージへ含める対象の説明（例: `"プロファイル 'x'"`）。

    Returns:
        検証・正規化済みの `SamplingConfig`。

    Raises:
        ProfileConfigError: いずれかのパラメータが型・範囲の検証に違反した場合。
    """
    raw_values: dict[str, object] = {
        name: body[name] for name in SAMPLING_PARAM_FIELDS if name in body
    }
    try:
        return SamplingConfig(**raw_values)
    except ValueError as err:
        raise ProfileConfigError(
            f"profiles.toml の {context_label} のサンプリングパラメータが不正です: {err}"
        ) from None


def _validate_model_id(raw_key: object) -> str:
    """
    `[models."<model_id>"]` のキーを検証し、前後空白を除去したモデル ID を返します。

    OpenAI 互換の `org/model:tag` 形式を許容するため文字種は英数字に限定せず、
    空文字・長さ超過・制御文字混入のみを拒否します。

    Raises:
        ProfileConfigError: キーが文字列でない、空、長さ超過、または制御文字を含む場合。
    """
    if not isinstance(raw_key, str):
        raise ProfileConfigError(
            "profiles.toml の 'models' のモデルIDキーは文字列で指定してください。"
        )

    model_id = raw_key.strip()
    if not model_id:
        raise ProfileConfigError(
            "profiles.toml の 'models' に空のモデルIDキーは指定できません。"
        )
    if len(model_id) > MAX_MODEL_ID_LENGTH:
        raise ProfileConfigError(
            "profiles.toml の 'models' のモデルIDが長すぎます"
            f"（最大 {MAX_MODEL_ID_LENGTH} 文字）: {len(model_id)} 文字"
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in model_id):
        raise ProfileConfigError(
            "profiles.toml の 'models' のモデルIDに制御文字は使用できません: "
            f"{model_id!r}"
        )
    return model_id


def _parse_model_sampling(raw_models: object) -> dict[str, SamplingConfig]:
    """
    トップレベル `models` テーブル（`[models."<model_id>"]`）を検証し、
    モデル ID ごとの `SamplingConfig` 辞書を構築します。

    Args:
        raw_models: TOML から読み取った `models` の値（未定義時は空辞書）。

    Returns:
        前後空白除去済みのモデル ID をキーとする `SamplingConfig` 辞書。

    Raises:
        ProfileConfigError: テーブル型・モデル ID・エントリ本体・キー・値の検証に違反した場合。
    """
    if not isinstance(raw_models, dict):
        raise ProfileConfigError(
            "profiles.toml の 'models' はテーブル（`[models.\"<model_id>\"]`）として"
            "定義してください。"
        )

    model_sampling: dict[str, SamplingConfig] = {}
    for raw_key, raw_body in raw_models.items():
        model_id = _validate_model_id(raw_key)
        if model_id in model_sampling:
            raise ProfileConfigError(
                "profiles.toml の 'models' に重複したモデルIDが含まれています: "
                f"{model_id!r}"
            )

        context_label = f"モデル別設定 '{model_id}'"
        if not isinstance(raw_body, dict):
            raise ProfileConfigError(
                f"profiles.toml の {context_label} はテーブル"
                "（`[models.\"<model_id>\"]`）として定義してください。"
            )

        _reject_forbidden_secret_fields(context_label, raw_body)
        _reject_unknown_model_fields(model_id, raw_body)
        model_sampling[model_id] = _parse_sampling_fields(raw_body, context_label)

    return model_sampling


def _parse_profile(name: str, raw_body: object) -> ConnectionProfile:
    """
    単一プロファイル（`[profiles.<name>]`）の定義を検証し、`ConnectionProfile` を構築します。

    Args:
        name: プロファイル名。
        raw_body: TOML から読み取ったプロファイル本体（テーブル）。

    Returns:
        検証・正規化済みの `ConnectionProfile`。

    Raises:
        ProfileConfigError: プロファイル名・型・値・セキュリティ検証に違反した場合。
    """
    if not PROFILE_NAME_PATTERN.fullmatch(name):
        raise ProfileConfigError(
            f"profiles.toml のプロファイル名 {name!r} が不正です。"
            "先頭を英数字とし、英数字・ハイフン・アンダースコアのみ"
            "（最大 64 文字）で指定してください。"
        )

    if not isinstance(raw_body, dict):
        raise ProfileConfigError(
            f"profiles.toml のプロファイル '{name}' はテーブル"
            "（`[profiles.<name>]`）として定義してください。"
        )

    _reject_forbidden_secret_fields(f"プロファイル '{name}'", raw_body)
    _reject_unknown_profile_fields(name, raw_body)

    raw_provider = _get_str_field(raw_body, "provider", name)
    provider_text = raw_provider.strip().lower()
    provider: str | None = provider_text or None
    if provider is not None and provider not in VALID_PROVIDERS:
        raise ProfileConfigError(
            f"profiles.toml のプロファイル '{name}' の 'provider' が不正です。"
            f"指定可能な値は {', '.join(VALID_PROVIDERS)} です。"
        )

    raw_base_url = _get_str_field(raw_body, "base_url", name)
    try:
        base_url = validate_base_url(raw_base_url)
    except ValueError as err:
        raise ProfileConfigError(
            f"profiles.toml のプロファイル '{name}' の 'base_url' が不正です: {err}"
        ) from None

    if provider == "gemini" and base_url:
        raise ProfileConfigError(
            f"profiles.toml のプロファイル '{name}' は provider='gemini' のため "
            "'base_url' を指定できません。"
        )

    raw_key_name = _get_str_field(raw_body, "key_name", name)
    key_name: str | None = None
    if raw_key_name.strip():
        try:
            key_name = normalize_api_key_name(raw_key_name)
        except ValueError as err:
            raise ProfileConfigError(
                f"profiles.toml のプロファイル '{name}' の 'key_name' が不正です: {err}"
            ) from None

    raw_model = _get_str_field(raw_body, "model", name)
    model = raw_model.strip() or None

    # 思考の深度（Thinking Depth）: 実効プロバイダに応じてプリセットを検証する
    raw_thinking = _get_str_field(raw_body, "thinking", name)
    thinking: str | None = None
    if raw_thinking.strip():
        effective_provider = provider or ("openai" if base_url else "gemini")
        try:
            thinking = normalize_thinking_level(
                raw_thinking,
                provider=effective_provider,
            )
        except ValueError as err:
            raise ProfileConfigError(
                f"profiles.toml のプロファイル '{name}' の 'thinking' が不正です: {err}"
            ) from None

    raw_description = _get_str_field(raw_body, "description", name)

    sampling = _parse_sampling_fields(raw_body, f"プロファイル '{name}'")

    return ConnectionProfile(
        name=name,
        provider=provider,
        base_url=base_url,
        model=model,
        key_name=key_name,
        thinking=thinking,
        description=raw_description.strip(),
        sampling=sampling,
    )


def _validate_root_structure(root: object) -> dict[str, object]:
    """TOML ルートの型・トップレベルキーを検証し、マッピングとして返します。"""
    if not isinstance(root, dict):
        raise ProfileConfigError(
            "profiles.toml の内容が不正です。TOML のテーブル（キーと値の組）として"
            "記述してください。"
        )

    for raw_key in root:
        if not isinstance(raw_key, str):
            continue
        if raw_key.strip().lower() in FORBIDDEN_SECRET_FIELDS:
            raise ProfileConfigError(
                "profiles.toml のトップレベルに平文の認証情報キー"
                f"（'{raw_key}'）は記載できません。'key_name' と環境変数 "
                "'GEMIO_API_KEY_<NAME>' を使用してください。"
            )

    unknown = sorted(
        key for key in root if isinstance(key, str) and key not in ALLOWED_TOP_LEVEL_FIELDS
    )
    if unknown:
        raise ProfileConfigError(
            "profiles.toml のトップレベルに未知のキーが含まれています: "
            f"{', '.join(repr(key) for key in unknown)}。"
            "指定可能なキーは default_profile, profiles, models です。"
        )

    return root


def load_profile_catalog(
    home_dir: str | Path | None = None,
    *,
    profiles_path: str | Path | None = None,
) -> ProfileCatalog:
    """
    プロファイル設定ファイルを安全に読み込み、厳格に検証した `ProfileCatalog` を返します。

    読込対象はユーザーホーム配下（`~/.gemio/profiles.toml`）専用であり、
    プロジェクト配下（`<project>/.gemio/`）は参照しません（悪意あるリポジトリによる
    接続先の書き換えを構造的に防ぐため）。

    ファイル不在時は例外を送出せず、`exists=False` の空カタログを返します。

    Args:
        home_dir: ホームディレクトリの上書き指定（テスト用 DI）。
        profiles_path: 設定ファイルパスの明示指定（指定時は `home_dir` より優先）。

    Returns:
        読込・検証済みの `ProfileCatalog`。

    Raises:
        ProfileConfigError: シンボリックリンク・非通常ファイル・サイズ超過・
            文字コード不正・TOML 構文不正・スキーマ違反・セキュリティ違反の場合。
    """
    if profiles_path is not None:
        target_path = Path(profiles_path)
    else:
        target_path = get_default_profiles_path(home_dir)

    # シンボリックリンクは（壊れたリンクも含め）存在チェックより先に拒否する
    if target_path.is_symlink():
        raise ProfileConfigError(
            "profiles.toml にシンボリックリンクは使用できません: "
            f"{target_path}"
        )

    if not target_path.exists():
        return ProfileCatalog(source_path=target_path, exists=False)

    if not target_path.is_file():
        raise ProfileConfigError(
            f"profiles.toml が通常ファイルではありません（ディレクトリ等）: {target_path}"
        )

    try:
        file_size = target_path.stat().st_size
    except OSError as err:
        raise ProfileConfigError(
            f"profiles.toml の情報取得に失敗しました: {target_path} ({err})"
        ) from None

    if file_size > MAX_PROFILES_FILE_BYTES:
        raise ProfileConfigError(
            f"profiles.toml のファイルサイズが上限（{MAX_PROFILES_FILE_BYTES} バイト）を"
            f"超えています: {target_path}"
        )

    try:
        raw_bytes = target_path.read_bytes()
    except OSError as err:
        raise ProfileConfigError(
            f"profiles.toml の読み込みに失敗しました: {target_path} ({err})"
        ) from None

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise ProfileConfigError(
            f"profiles.toml は UTF-8 で保存してください: {target_path}"
        ) from None

    try:
        root = tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        raise ProfileConfigError(
            f"profiles.toml の TOML 構文が不正です: {target_path} ({err})"
        ) from None

    validated_root = _validate_root_structure(root)

    raw_profiles = validated_root.get("profiles", {})
    if not isinstance(raw_profiles, dict):
        raise ProfileConfigError(
            "profiles.toml の 'profiles' はテーブル（`[profiles.<name>]`）として"
            "定義してください。"
        )

    profiles: dict[str, ConnectionProfile] = {}
    for raw_name, raw_body in raw_profiles.items():
        name = raw_name if isinstance(raw_name, str) else str(raw_name)
        profiles[name] = _parse_profile(name, raw_body)

    model_sampling = _parse_model_sampling(validated_root.get("models", {}))

    default_profile: str | None = None
    if "default_profile" in validated_root:
        raw_default = validated_root["default_profile"]
        if not isinstance(raw_default, str):
            raise ProfileConfigError(
                "profiles.toml の 'default_profile' は文字列で指定してください。"
            )
        stripped_default = raw_default.strip()
        if not stripped_default:
            raise ProfileConfigError(
                "profiles.toml の 'default_profile' を空にすることはできません。"
            )
        if stripped_default not in profiles:
            raise ProfileConfigError(
                "profiles.toml の 'default_profile' が参照するプロファイル "
                f"{stripped_default!r} が定義されていません。"
            )
        default_profile = stripped_default

    return ProfileCatalog(
        source_path=target_path,
        exists=True,
        default_profile=default_profile,
        profiles=profiles,
        model_sampling=model_sampling,
    )


def _build_listing_sample(source_path: Path) -> str:
    """プロファイル未登録時向けの最小 TOML サンプルを含む案内文を生成します。"""
    return (
        "接続先プロファイルが登録されていません。\n"
        f"設定ファイル: {source_path}\n"
        "\n"
        "上記パスに以下のような TOML を作成すると、`--profile <name>` / `-p <name>` や\n"
        "`default_profile` で接続先を切り替えられます。\n"
        "平文の API キーは記載せず、'key_name' で環境変数を参照してください。\n"
        "\n"
        '  default_profile = "openrouter"\n'
        "\n"
        "  [profiles.openrouter]\n"
        '  provider = "openai"\n'
        '  base_url = "https://openrouter.ai/api/v1"\n'
        '  model = "anthropic/claude-3.7-sonnet"\n'
        '  key_name = "openrouter"  # -> 環境変数 GEMIO_API_KEY_OPENROUTER を参照\n'
        '  description = "OpenRouter 経由 Claude"\n'
        "\n"
        "API キーは環境変数 'GEMIO_API_KEY_<NAME>' に設定してください\n"
        "（例: export GEMIO_API_KEY_OPENROUTER=\"...\"）。\n"
    )


def format_profiles_listing(catalog: ProfileCatalog) -> str:
    """
    `--list-profiles` 用にプロファイル一覧を整形した文字列を返します。

    参照先環境変数の「設定有無」のみを表示し、環境変数の値自体は決して出力しません。

    Args:
        catalog: `load_profile_catalog()` が返したカタログ。

    Returns:
        人間が読みやすい一覧文字列（末尾は改行）。
    """
    if not catalog.exists or not catalog.profiles:
        return _build_listing_sample(catalog.source_path)

    lines: list[str] = [f"接続先プロファイル一覧: {catalog.source_path}"]
    for name in sorted(catalog.profiles):
        profile = catalog.profiles[name]
        default_mark = " (default)" if catalog.default_profile == name else ""
        details = [f"[{profile.effective_provider}]"]
        if profile.model:
            details.append(f"model={profile.model}")
        if profile.thinking:
            details.append(f"thinking={profile.thinking}")
        if profile.base_url:
            details.append(f"url={profile.base_url}")
        env_var = profile.api_key_env
        if env_var:
            state = "設定済" if bool(os.environ.get(env_var, "").strip()) else "未設定"
            details.append(f"key={env_var} ({state})")
        else:
            details.append("key=(既定/不要)")
        line = f"  - {name}{default_mark}: " + " ".join(details)
        if profile.description:
            line += f" - {profile.description}"
        lines.append(line)

    return "\n".join(lines) + "\n"


__all__ = [
    "ALLOWED_MODEL_FIELDS",
    "ALLOWED_PROFILE_FIELDS",
    "ALLOWED_TOP_LEVEL_FIELDS",
    "ConnectionProfile",
    "FORBIDDEN_SECRET_FIELDS",
    "MAX_MODEL_ID_LENGTH",
    "MAX_PROFILES_FILE_BYTES",
    "PROFILES_FILENAME",
    "PROFILE_NAME_PATTERN",
    "ProfileCatalog",
    "ProfileConfigError",
    "format_profiles_listing",
    "get_default_profiles_path",
    "load_profile_catalog",
]
