"""
Gemio アプリケーション起動設定（AppConfig）および起動前検証モジュール。

本モジュールは UI フレームワーク（Textual 等）や sys.exit に依存せず、
設定値の正規化と起動前ディレクトリ検証を行います。

接続先プロファイル（`~/.gemio/profiles.toml`）と CLI 明示引数の 4 層マージ
（CLI 明示引数 > 適用プロファイル > 環境変数フォールバック > 組み込み既定値）を
本モジュールへ集約し、API キーの生値は一切保持しません。
"""

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Any

from gemio.app.mcp_config import McpConfigError, load_mcp_config
from gemio.app.profiles import (
    ConnectionProfile,
    ProfileCatalog,
    ProfileConfigError,
    load_profile_catalog,
)
from gemio.core.mcp.types import McpServerConfig
from gemio.core.llm_client import (
    key_name_to_env_var,
    normalize_api_key_name,
    resolve_api_key_by_name,
    validate_base_url,
)
from gemio.core.llm_types import SamplingConfig
from gemio.core.models import (
    DEFAULT_AI_MODEL_NAME,
    DEFAULT_THINKING_LEVEL,
    VALID_PROVIDERS,
    normalize_thinking_level,
    resolve_model_name,
)
from gemio.project import (
    APPROVAL_MODE_EDIT,
    APPROVAL_MODE_NORMAL,
    APPROVAL_MODE_TRUST,
)

APP_DEFAULT_MAX_ITERATIONS = 20


class AppStartupError(Exception):
    """起動前の設定・対象ディレクトリ・実行環境の検証失敗を表す例外。"""


def validate_project_dir(raw_dir: str | Path) -> Path:
    """
    対象プロジェクトディレクトリを絶対パスへ解決し、存在かつディレクトリであることを検証します。
    検証に失敗した場合は AppStartupError を送出します。
    """
    project_path = Path(raw_dir).resolve()
    if not project_path.exists():
        raise AppStartupError(
            f"エラー: 指定されたディレクトリが存在しません: {project_path}"
        )
    if not project_path.is_dir():
        raise AppStartupError(
            f"エラー: 指定されたパスはディレクトリではありません: {project_path}"
        )
    return project_path


@dataclass(frozen=True)
class AppConfig:
    """
    Gemio アプリケーションセッションの正規化済み起動設定。

    セキュリティ要件:
        API キーの生値は一切保持せず、`key_name`（識別子）と、そこから導出される
        参照先環境変数名（`api_key_env`）のみを保持します。
    """

    project_path: Path
    initial_model: str = DEFAULT_AI_MODEL_NAME
    provider: str = "gemini"
    base_url: str | None = None
    dev_mode: bool = False
    container_name: str | None = None
    requested_edit: bool = False
    requested_trust: bool = False
    dynamic_tools: bool = False
    max_iterations: int = APP_DEFAULT_MAX_ITERATIONS
    profile_name: str | None = None
    key_name: str | None = None
    thinking_level: str = DEFAULT_THINKING_LEVEL
    profile_sampling: SamplingConfig = field(default_factory=SamplingConfig)
    profile_model_id: str | None = None
    model_sampling_entries: tuple[tuple[str, SamplingConfig], ...] = ()
    mcp_enabled: bool = True
    mcp_config_path: Path | None = None
    mcp_servers: tuple[McpServerConfig, ...] = ()

    @property
    def resolved_initial_model(self) -> str:
        """プロバイダに応じて解決済みの初期AIモデル名を返します。"""
        return resolve_model_name(self.initial_model, provider=self.provider)

    @property
    def api_key_env(self) -> str | None:
        """`key_name` に対応する参照先環境変数名（例: `GEMIO_API_KEY_OPENROUTER`）を返します。"""
        if not self.key_name:
            return None
        return key_name_to_env_var(self.key_name)

    @classmethod
    def from_namespace(
        cls,
        args: Any,
        *,
        user_home_dir: str | Path | None = None,
        profiles_path: str | Path | None = None,
        mcp_config_path: str | Path | None = None,
    ) -> "AppConfig":
        """
        argparse.Namespace 等の引数オブジェクトから検証済み AppConfig を構築します。

        プロファイル選択ロジック:
            * `--profile` / `-p` 明示指定時: 該当プロファイルを適用（不在時は `AppStartupError`）。
            * `--profile` 未指定かつ `--provider` / `--base-url` も未指定時:
              `default_profile` があれば適用。
            * `--profile` 未指定かつ `--provider` / `--base-url` を明示指定時:
              `default_profile` は暗黙適用しない。

        マージ優先順位:
            CLI 明示引数 > 適用プロファイル > 既存環境変数フォールバック > 組み込み既定値

        サンプリング設定:
            `profiles.toml` の `[models."<model_id>"]` はプロファイル未適用時
            （`--provider` / `--base-url` 明示時を含む）でも `model_sampling_entries`
            へ取り込みます。実効値の解決は `resolve_sampling_for_model()` が行います。

        Args:
            args: `project_dir` / `provider` / `base_url` / `model` / `key_name` /
                `profile` 等を持つ引数オブジェクト。
            user_home_dir: ホームディレクトリの上書き指定（テスト用 DI）。
            profiles_path: プロファイル設定ファイルパスの明示指定（テスト用 DI）。
            mcp_config_path: MCP 設定ファイルパスの上書き指定（テスト用 DI）。
                `--mcp-config` 引数より優先されます。

        Returns:
            検証・正規化済みの `AppConfig`。

        Raises:
            AppStartupError: ディレクトリ検証、プロファイル読込・選択、URL 検証、
                キー識別子検証、環境変数存在検証、または必須モデル未指定の場合。
        """
        raw_dir = getattr(args, "project_dir", ".")
        validated_path = validate_project_dir(raw_dir)

        # --- MCP 設定の読込（Fail-Fast、--no-mcp 時は完全スキップ） --------
        no_mcp = bool(getattr(args, "no_mcp", False))
        raw_mcp_config = (
            mcp_config_path
            if mcp_config_path is not None
            else getattr(args, "mcp_config", None)
        )
        if isinstance(raw_mcp_config, str):
            cleaned_mcp_config = raw_mcp_config.strip()
            if not cleaned_mcp_config:
                raise AppStartupError(
                    "エラー: --mcp-config には MCP 設定ファイル（TOML）のパスを"
                    "指定してください。"
                )
            raw_mcp_config = cleaned_mcp_config

        if no_mcp:
            mcp_enabled = False
            mcp_catalog_path: Path | None = None
            mcp_servers: tuple[McpServerConfig, ...] = ()
        else:
            try:
                mcp_catalog = load_mcp_config(
                    home_dir=user_home_dir,
                    config_path=raw_mcp_config,
                )
            except McpConfigError as err:
                raise AppStartupError(f"エラー: {err}") from None
            mcp_enabled = True
            mcp_catalog_path = (
                mcp_catalog.source_path
                if (mcp_catalog.exists or raw_mcp_config is not None)
                else None
            )
            mcp_servers = mcp_catalog.servers

        # --- CLI 生引数の抽出 ---------------------------------------------
        raw_profile = getattr(args, "profile", None)
        cli_profile_name: str | None = None
        if raw_profile is not None:
            if not isinstance(raw_profile, str) or not raw_profile.strip():
                raise AppStartupError(
                    "エラー: --profile (-p) にはプロファイル名を指定してください"
                    "（例: -p openrouter）。"
                )
            cli_profile_name = raw_profile.strip()

        raw_provider = getattr(args, "provider", None)
        cli_provider: str | None = None
        if isinstance(raw_provider, str) and raw_provider.strip():
            candidate_provider = raw_provider.strip().lower()
            if candidate_provider not in VALID_PROVIDERS:
                raise AppStartupError(
                    f"エラー: 未対応のプロバイダが指定されました: {raw_provider} "
                    f"(指定可能: {', '.join(VALID_PROVIDERS)})"
                )
            cli_provider = candidate_provider

        raw_base_url = getattr(args, "base_url", None)
        try:
            cli_base_url = validate_base_url(raw_base_url)
        except ValueError as err:
            raise AppStartupError(f"エラー: {err}") from None

        raw_model = getattr(args, "model", None)
        cli_model = (
            raw_model.strip()
            if isinstance(raw_model, str) and raw_model.strip()
            else None
        )

        raw_key_name = getattr(args, "key_name", None)
        cli_key_name: str | None = None
        if raw_key_name is not None:
            try:
                cli_key_name = normalize_api_key_name(raw_key_name)
            except ValueError as err:
                raise AppStartupError(f"エラー: {err}") from None

        # --- プロファイル選択 ---------------------------------------------
        # カタログは 1 回だけ読み込み、プロファイル選択とモデル別サンプリング設定の
        # 双方で共有する（--provider / --base-url 明示時も [models."..."] は取り込む）
        catalog = cls._load_catalog(user_home_dir, profiles_path)
        selected_profile = cls._select_profile(
            catalog=catalog,
            cli_profile_name=cli_profile_name,
            cli_provider=cli_provider,
            cli_base_url=cli_base_url,
        )

        # --- provider 決定（CLI > base_url 自動判定 > プロファイル > 既定） ---
        if cli_provider is not None:
            provider = cli_provider
        elif cli_base_url is not None:
            provider = "openai"
        elif selected_profile is not None:
            provider = selected_profile.effective_provider
        else:
            provider = "gemini"

        profile_base_url = selected_profile.base_url if selected_profile else None

        # --- 矛盾ガード: gemini と base_url の同居禁止 ----------------------
        if provider == "gemini" and (cli_base_url or profile_base_url):
            raise AppStartupError(
                "エラー: provider='gemini' と base_url は同時に指定できません。"
                "OpenAI 互換サーバーへ接続する場合は `--provider openai` を"
                "併せて指定してください。"
            )

        # --- effective_base_url 決定 --------------------------------------
        if provider == "openai":
            effective_base_url = (
                cli_base_url
                or profile_base_url
                or cls._resolve_env_base_url()
            )
        else:
            effective_base_url = None

        # --- effective_key_name 決定 ＆ Fail-Fast 環境変数存在検証 --------
        effective_key_name = cli_key_name or (
            selected_profile.key_name if selected_profile else None
        )
        if effective_key_name:
            try:
                # 起動前検証のみを行い、取得したキー生値は破棄する（保持しない）
                resolve_api_key_by_name(effective_key_name)
            except ValueError as err:
                raise AppStartupError(f"エラー: {err}") from None

        # --- initial_model 決定 -------------------------------------------
        profile_model = selected_profile.model if selected_profile else None
        effective_model = cli_model or profile_model
        if provider == "openai":
            if not effective_model:
                raise AppStartupError(
                    "エラー: OpenAI 互換プロバイダ（--provider openai / --base-url）では "
                    "--model (-m) の指定が必須です。使用するモデル名を指定して再実行してください。"
                )
            resolved_initial = resolve_model_name(effective_model, provider="openai")
        else:
            resolved_initial = resolve_model_name(
                effective_model or DEFAULT_AI_MODEL_NAME,
                provider="gemini",
            )

        # --- thinking_level 決定（CLI > プロファイル > 既定値） --------------
        raw_cli_thinking = getattr(args, "thinking", None)
        if raw_cli_thinking is not None:
            # CLI 明示指定時は空文字・不正型もプロファイルへフォールバックせず即検証する
            effective_raw_thinking = raw_cli_thinking
        else:
            effective_raw_thinking = (
                selected_profile.thinking if selected_profile else None
            )
        try:
            thinking_level = normalize_thinking_level(
                effective_raw_thinking,
                provider=provider,
            )
        except ValueError as err:
            raise AppStartupError(f"エラー: {err}") from None

        # --- サンプリング設定（プロファイル上書き・モデル別設定）-------------
        if selected_profile is not None:
            profile_sampling = selected_profile.sampling
            profile_model_id: str | None = resolved_initial
        else:
            profile_sampling = SamplingConfig()
            profile_model_id = None
        model_sampling_entries = tuple(sorted(catalog.model_sampling.items()))

        return cls(
            project_path=validated_path,
            initial_model=resolved_initial,
            provider=provider,
            base_url=effective_base_url,
            dev_mode=bool(getattr(args, "dev", False)),
            container_name=getattr(args, "container", None),
            requested_edit=bool(getattr(args, "edit", False)),
            requested_trust=bool(getattr(args, "trust", False)),
            dynamic_tools=bool(getattr(args, "dynamic_tools", False)),
            profile_name=selected_profile.name if selected_profile else None,
            key_name=effective_key_name,
            thinking_level=thinking_level,
            profile_sampling=profile_sampling,
            profile_model_id=profile_model_id,
            model_sampling_entries=model_sampling_entries,
            mcp_enabled=mcp_enabled,
            mcp_config_path=mcp_catalog_path,
            mcp_servers=mcp_servers,
        )

    @staticmethod
    def _resolve_env_base_url() -> str | None:
        """
        環境変数 `OPENAI_BASE_URL` をフォールバック参照し、安全性検証済みの URL を返します。

        Raises:
            AppStartupError: 環境変数の URL が安全性検証に違反した場合。
        """
        try:
            return validate_base_url(os.environ.get("OPENAI_BASE_URL", "").strip() or None)
        except ValueError as err:
            raise AppStartupError(
                f"エラー: 環境変数 OPENAI_BASE_URL の値が不正です: {err}"
            ) from None

    @classmethod
    def _select_profile(
        cls,
        *,
        catalog: ProfileCatalog,
        cli_profile_name: str | None,
        cli_provider: str | None,
        cli_base_url: str | None,
    ) -> ConnectionProfile | None:
        """
        プロファイル選択ロジック（2.5 節）に従い、適用すべきプロファイルを決定します。

        Args:
            catalog: 読み込み済みのプロファイルカタログ。
            cli_profile_name: `--profile` / `-p` の明示指定名（未指定時は `None`）。
            cli_provider: `--provider` の明示指定値（未指定時は `None`）。
            cli_base_url: `--base-url` の明示指定値（未指定時は `None`）。

        Returns:
            適用すべき `ConnectionProfile`。適用対象がない場合は `None`。

        Raises:
            AppStartupError: 設定ファイル不在、または指定プロファイル不在の場合。
        """
        if cli_profile_name is not None:
            if not catalog.exists:
                raise AppStartupError(
                    "エラー: 接続先プロファイル設定ファイルが見つかりません: "
                    f"{catalog.source_path}\n"
                    "`--profile` / `-p` を使用するには、上記パスに "
                    "`profiles.toml` を作成してください。"
                )
            profile = catalog.profiles.get(cli_profile_name)
            if profile is None:
                available = ", ".join(sorted(catalog.profiles)) or "(登録なし)"
                raise AppStartupError(
                    f"エラー: 指定されたプロファイルが見つかりません: {cli_profile_name}\n"
                    f"利用可能なプロファイル: {available}"
                )
            return profile

        if cli_provider is not None or cli_base_url is not None:
            # CLI 明示指定時は default_profile を暗黙適用しない
            return None

        if not catalog.exists or not catalog.default_profile:
            return None
        return catalog.profiles.get(catalog.default_profile)

    @staticmethod
    def _load_catalog(
        user_home_dir: str | Path | None,
        profiles_path: str | Path | None,
    ) -> ProfileCatalog:
        """
        プロファイルカタログを読み込みます（`ProfileConfigError` は `AppStartupError` へ変換）。

        Raises:
            AppStartupError: 設定ファイルの安全性・構文・スキーマ検証に違反した場合。
        """
        try:
            return load_profile_catalog(
                home_dir=user_home_dir,
                profiles_path=profiles_path,
            )
        except ProfileConfigError as err:
            raise AppStartupError(f"エラー: {err}") from None

    def resolve_sampling_for_model(self, model_id: str) -> SamplingConfig:
        """
        指定モデルに対する実効サンプリング設定を解決します。

        優先順位:
            `[profiles.<name>]` の指定フィールド > `[models."<M>"]` の指定フィールド > 未指定

        プロファイル側の上書きは、起動時に適用されたプロファイルの初期解決済みモデル
        （`profile_model_id`）と一致する場合のみ適用されます。対話中に別モデルへ
        切り替えた場合は、切替先モデルの `[models."<M>"]` のみが適用されます。

        Args:
            model_id: 対象モデル ID（プロバイダ別の正規化前の文字列で可）。

        Returns:
            解決済みの `SamplingConfig`。
        """
        normalized = resolve_model_name(model_id, provider=self.provider)
        base = SamplingConfig()
        for entry_model_id, entry_sampling in self.model_sampling_entries:
            if entry_model_id == normalized:
                base = entry_sampling
                break

        if self.profile_model_id is not None and normalized == self.profile_model_id:
            return base.merge_with(self.profile_sampling)
        return base

    def resolve_initial_approval_mode(
        self,
        trust_consented: bool = False,
    ) -> tuple[str, bool]:
        """
        起動オプション（--trust / --edit）とトラストモード同意結果に基づき、
        初期承認モードとフォールバック発生有無 `(approval_mode, fallback_from_trust)` を返します。
        """
        if self.requested_trust:
            if trust_consented:
                return APPROVAL_MODE_TRUST, False
            if self.requested_edit:
                return APPROVAL_MODE_EDIT, True
            return APPROVAL_MODE_NORMAL, True

        if self.requested_edit:
            return APPROVAL_MODE_EDIT, False

        return APPROVAL_MODE_NORMAL, False


__all__ = [
    "APP_DEFAULT_MAX_ITERATIONS",
    "AppConfig",
    "AppStartupError",
    "validate_project_dir",
]
