"""
Gemio アプリケーション起動設定（AppConfig）および起動前検証モジュール。

本モジュールは UI フレームワーク（Textual 等）や sys.exit に依存せず、
設定値の正規化と起動前ディレクトリ検証を行います。
"""

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any

from gemio.core.models import (
    DEFAULT_AI_MODEL_NAME,
    VALID_PROVIDERS,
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
    """Gemio アプリケーションセッションの正規化済み起動設定。"""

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

    @property
    def resolved_initial_model(self) -> str:
        """プロバイダに応じて解決済みの初期AIモデル名を返します。"""
        return resolve_model_name(self.initial_model, provider=self.provider)

    @classmethod
    def from_namespace(cls, args: Any) -> "AppConfig":
        """argparse.Namespace 等の引数オブジェクトから検証済み AppConfig を構築します。"""
        raw_dir = getattr(args, "project_dir", ".")
        validated_path = validate_project_dir(raw_dir)

        raw_base_url = getattr(args, "base_url", None)
        cli_base_url = (
            raw_base_url.strip()
            if isinstance(raw_base_url, str) and raw_base_url.strip()
            else None
        )

        raw_provider = getattr(args, "provider", None)
        if isinstance(raw_provider, str) and raw_provider.strip():
            provider = raw_provider.strip().lower()
            if provider not in VALID_PROVIDERS:
                raise AppStartupError(
                    f"エラー: 未対応のプロバイダが指定されました: {raw_provider} "
                    f"(指定可能: {', '.join(VALID_PROVIDERS)})"
                )
        elif cli_base_url is not None:
            provider = "openai"
        else:
            provider = "gemini"

        if provider == "openai":
            effective_base_url = cli_base_url or (
                os.environ.get("OPENAI_BASE_URL", "").strip() or None
            )
        else:
            effective_base_url = None

        raw_model = getattr(args, "model", None)
        clean_model = raw_model.strip() if isinstance(raw_model, str) else ""
        if provider == "openai":
            if not clean_model:
                raise AppStartupError(
                    "エラー: OpenAI 互換プロバイダ（--provider openai / --base-url）では "
                    "--model (-m) の指定が必須です。使用するモデル名を指定して再実行してください。"
                )
            resolved_initial = resolve_model_name(clean_model, provider="openai")
        else:
            resolved_initial = resolve_model_name(
                clean_model or DEFAULT_AI_MODEL_NAME,
                provider="gemini",
            )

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
        )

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
