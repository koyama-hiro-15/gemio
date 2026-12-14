"""
AIモデル定義・スペック構造（ModelInfo）・エイリアス解決・トークン閾値・ログカテゴリ等のコア定数モジュール。
外部SDK（google-genai 等）に依存せず、どのレイヤーからも軽量にインポート可能です。
"""

from dataclasses import dataclass
import datetime
import re
from typing import Any, Literal

ProviderName = Literal["gemini", "openai"]
VALID_PROVIDERS: tuple[str, ...] = ("gemini", "openai")

DEFAULT_AI_MODEL_NAME = "gemini-4-neon"

MIN_SUPPORTED_GEMINI_MAJOR = 3

EXCLUDED_MODEL_KEYWORDS: tuple[str, ...] = (
    "tts",
    "image",
    "live",
    "transcribe",
    "translate",
    "omni",
    "nano-banana",
)

_GEMINI_VERSION_PATTERN = re.compile(r"^gemini-(\d+(?:\.\d+)*)")

MODEL_PRESETS = [
    ("gemini-4-neon", "最新バランス型モデル（標準・高速）"),
    ("gemini-4-carbon", "現最上位モデル（高度な推論・複雑なタスク）"),
    ("gemini-4-argon", "上位推論モデル（高度な推論・複雑なタスク）"),
    ("gemini-4-hydrogen", "高速・軽量モデル（旧Flash相当）"),
    ("gemini-3.8-flash", "Flash 3.8（バージョン固定）"),
    ("gemini-3.6-flash", "Flash 3.6（前世代固定）"),
    ("gemini-3.5-flash-lite", "Flash 3.5 Lite（軽量・低レイテンシ）"),
    ("gemini-3.1-flash-lite", "Flash 3.1 Lite（旧世代軽量）"),
    ("gemini-flash-latest", "最新Flashモデル（高速・標準、常に最新に追従）"),
]

MODEL_ALIASES = {
    # gemini-4-neon (デフォルト・バランス型)
    "default": "gemini-4-neon",
    "neon": "gemini-4-neon",
    "gemini-4": "gemini-4-neon",
    "4": "gemini-4-neon",
    # gemini-4-carbon (現最上位)
    "carbon": "gemini-4-carbon",
    # gemini-4-argon
    "argon": "gemini-4-argon",
    # gemini-4-hydrogen (旧Flash相当)
    "hydrogen": "gemini-4-hydrogen",
    # gemini-3.8-flash (バージョン固定)
    "flash-3.8": "gemini-3.8-flash",
    "3.8": "gemini-3.8-flash",
    # gemini-3.6-flash
    "flash-3.6": "gemini-3.6-flash",
    "3.6": "gemini-3.6-flash",
    # gemini-3.5-flash-lite
    "lite": "gemini-3.5-flash-lite",
    "flash-lite": "gemini-3.5-flash-lite",
    "3.5-lite": "gemini-3.5-flash-lite",
    "3.5": "gemini-3.5-flash-lite",
    # gemini-3.1-flash-lite
    "3.1-lite": "gemini-3.1-flash-lite",
    "3.1": "gemini-3.1-flash-lite",
    # gemini-flash-latest (Gemini 3系以前互換・直接指定維持)
    "flash": "gemini-flash-latest",
    "latest": "gemini-flash-latest",
    "flash-latest": "gemini-flash-latest",
}

CONTEXT_TOKEN_WARNING_THRESHOLD = 50_000
CONTEXT_TOKEN_DANGER_THRESHOLD = 150_000

# =========================================================================
# 思考の深度（Thinking Depth）プリセット定義
# 数値トークンバジェット（thinking_budget の数値直接指定）は非対応です。
# =========================================================================

DEFAULT_THINKING_LEVEL = "auto"

VALID_THINKING_LEVELS: tuple[str, ...] = (
    "auto",
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)

# Gemini の thinking_level 仕様には "none" / "max" が存在しないため除外します。
GEMINI_THINKING_LEVELS: tuple[str, ...] = (
    "auto",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
)

# OpenAI 互換（reasoning_effort）は全プリセットを受理し、サーバー側判定に委ねます。
OPENAI_THINKING_LEVELS: tuple[str, ...] = VALID_THINKING_LEVELS


class AgentLogCategory:
    """
    エージェントから出力されるログの種別を表す定数クラス。
    UI層とコア層で共有します。
    """

    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    THOUGHT = "thought"
    WARNING = "warning"
    ABORT = "abort"


@dataclass(frozen=True)
class ModelInfo:
    """
    単一のAIモデルの識別情報・対応機能・トークン上限を表す不変データクラス。
    """

    model_id: str
    display_name: str = ""
    description: str = ""
    supports_thinking: bool = False
    input_token_limit: int | None = None
    output_token_limit: int | None = None
    supported_actions: tuple[str, ...] = ()
    is_dynamic: bool = False

    def format_context_limit(self) -> str:
        """最大入力トークン上限をコンパクトな表記（例: '1M', '128k'）へ整形します。"""
        limit = self.input_token_limit
        if limit is None or limit <= 0:
            return ""
        if limit >= 1_000_000:
            if limit % 1_048_576 == 0:
                return f"{limit // 1_048_576}M"
            if limit % 1_000_000 == 0:
                return f"{limit // 1_000_000}M"
            return f"{limit / 1_000_000:.1f}M"
        if limit >= 1_000:
            if limit % 1_024 == 0:
                return f"{limit // 1_024}k"
            return f"{limit // 1_000}k"
        return str(limit)

    def summary_label(self) -> str:
        """UI一覧やコマンドパレット向けの簡潔な説明ラベルを返します。"""
        base = self.display_name or self.description
        if self.display_name and self.description and self.display_name != self.description:
            first_line = self.description.splitlines()[0].strip()
            if len(first_line) <= 48:
                base = f"{self.display_name} ({first_line})"
        return base or "テキスト生成モデル"


def _safe_optional_int(value: Any) -> int | None:
    """値が正の整数（boolを除く）である場合のみその数値を返し、それ以外は None を返します。"""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _safe_str(value: Any) -> str:
    """値が文字列である場合のみ前後空白を除去して返し、それ以外は空文字列を返します。"""
    return value.strip() if isinstance(value, str) else ""


def normalize_model_id(raw_name: str) -> str:
    """
    APIリソース名（'models/gemini-...' や 'publishers/google/models/...'）から
    プレフィックスを除去し、正規化されたモデルIDを返します。
    """
    cleaned = raw_name.strip()
    if cleaned.startswith("publishers/google/models/"):
        cleaned = cleaned.removeprefix("publishers/google/models/")
    elif cleaned.startswith("models/"):
        cleaned = cleaned.removeprefix("models/")
    return cleaned


def resolve_model_name(input_name: str, *, provider: str = "gemini") -> str:
    """
    プロバイダに応じて、入力されたモデル名・リソース名・またはエイリアスを正規のモデルIDに解決します。

    `provider == "gemini"` の場合はリソースプレフィックス除去と Gemini エイリアス解決を行い、
    それ以外のプロバイダ（"openai" 等）の場合は前後空白の除去のみ行ってモデルIDをそのまま返します。
    """
    if provider != "gemini":
        return input_name.strip()

    cleaned = normalize_model_id(input_name)
    lowered = cleaned.lower()
    if lowered in MODEL_ALIASES:
        return MODEL_ALIASES[lowered]
    return cleaned


def get_supported_thinking_levels(provider: str = "gemini") -> tuple[str, ...]:
    """
    指定プロバイダで選択可能な思考の深度（Thinking Depth）プリセット一覧を返します。

    Args:
        provider: プロバイダ識別子（"gemini" / "openai" 等）。

    Returns:
        `provider == "gemini"` の場合は `GEMINI_THINKING_LEVELS`、
        それ以外（"openai" 等）の場合は `OPENAI_THINKING_LEVELS`。
    """
    if provider == "gemini":
        return GEMINI_THINKING_LEVELS
    return OPENAI_THINKING_LEVELS


def normalize_thinking_level(raw_level: str | None, *, provider: str = "gemini") -> str:
    """
    思考の深度（Thinking Depth）指定値を検証し、正規化したプリセット値を返します。

    正規化:
        * `None` は既定値 `DEFAULT_THINKING_LEVEL`（"auto"）を返します。
        * 前後空白を除去し小文字化します（例: " HIGH " -> "high"）。

    検証:
        * 文字列以外・空文字・`VALID_THINKING_LEVELS` 外（数値トークンバジェット文字列を含む）は
          `ValueError` を送出します。
        * `provider == "gemini"` で "none" / "max" が指定された場合は、Gemini では選択不可で
          あること・許可値一覧・代替案内を含む `ValueError` を送出します。

    Args:
        raw_level: 検証対象の深度指定値（`None` 許容）。
        provider: プロバイダ識別子（"gemini" / "openai" 等）。

    Returns:
        正規化されたプリセット値（例: "auto", "high"）。

    Raises:
        ValueError: 文字列以外、空文字、プリセット外の値、または Gemini 非対応値の場合。
    """
    allowed_text = ", ".join(VALID_THINKING_LEVELS)

    if raw_level is None:
        return DEFAULT_THINKING_LEVEL

    if not isinstance(raw_level, str):
        raise ValueError(
            "思考の深度 (thinking_level) は文字列で指定してください。"
            "数値によるトークンバジェット指定は非対応です。"
            f"指定可能な値: {allowed_text}"
        )

    cleaned = raw_level.strip().lower()
    if not cleaned:
        raise ValueError(
            "思考の深度 (thinking_level) を空にすることはできません。"
            f"指定可能な値: {allowed_text}"
        )

    if cleaned not in VALID_THINKING_LEVELS:
        raise ValueError(
            "思考の深度 (thinking_level) の値が不正です。"
            "数値によるトークンバジェット指定は非対応です。"
            f"指定可能な値: {allowed_text}"
        )

    if provider == "gemini" and cleaned in ("none", "max"):
        gemini_allowed_text = ", ".join(GEMINI_THINKING_LEVELS)
        raise ValueError(
            f"Gemini プロバイダでは思考の深度 '{cleaned}' は指定できません。"
            f"指定可能な値: {gemini_allowed_text}。"
            "'minimal' 等の利用を検討してください。"
        )

    return cleaned


def extract_model_version(model_id: str) -> tuple[int, ...]:
    """
    モデルIDから 'gemini-' 直後のバージョン番号タプル（例: 'gemini-4-neon' -> (4,), 'gemini-3.8-flash' -> (3, 8)）を抽出します。
    'gemini-' の直後に数字がない場合は空タプル () を返します。
    """
    lowered = normalize_model_id(model_id).lower()
    match = _GEMINI_VERSION_PATTERN.match(lowered)
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def is_text_generation_model(
    sdk_model: Any,
    *,
    exclude_specialized_media: bool = True,
) -> bool:
    """
    SDKの Model オブジェクトが対象世代（gemini-3以上）のテキスト生成モデルかを判定します。

    絞り込み条件:
    1. supported_actions に "generateContent" が含まれる
    2. "gemini-" の直後に数字が来る名前で、メジャーバージョンが 3 以上である
    3. exclude_specialized_media=True の場合、モデル名に除外キーワード
       ("tts", "image", "live", "transcribe", "translate", "omni", "nano-banana") を含まない
    """
    raw_name = _safe_str(getattr(sdk_model, "name", None))
    if not raw_name:
        return False

    raw_actions = getattr(sdk_model, "supported_actions", None)
    if not isinstance(raw_actions, (list, tuple, set)):
        return False
    actions = [a for a in raw_actions if isinstance(a, str)]
    if "generateContent" not in actions:
        return False

    lowered_id = normalize_model_id(raw_name).lower()
    version = extract_model_version(lowered_id)
    if not version or version[0] < MIN_SUPPORTED_GEMINI_MAJOR:
        return False

    if exclude_specialized_media:
        if any(kw in lowered_id for kw in EXCLUDED_MODEL_KEYWORDS):
            return False

    return True


def is_thinking_supported(sdk_model: Any) -> bool:
    """
    SDKの Model オブジェクトが Thinking（思考機能）に対応しているかを厳密に判定します。
    """
    return getattr(sdk_model, "thinking", None) is True


def model_info_from_sdk(sdk_model: Any, fallback_id: str = "") -> ModelInfo:
    """
    SDKの types.Model（または同等の属性を持つオブジェクト）から不変の ModelInfo を構築します。
    """
    raw_name = _safe_str(getattr(sdk_model, "name", None))
    model_id = normalize_model_id(raw_name) if raw_name else normalize_model_id(fallback_id)

    raw_actions = getattr(sdk_model, "supported_actions", None)
    actions: tuple[str, ...] = ()
    if isinstance(raw_actions, (list, tuple, set)):
        actions = tuple(a for a in raw_actions if isinstance(a, str))

    return ModelInfo(
        model_id=model_id,
        display_name=_safe_str(getattr(sdk_model, "display_name", None)),
        description=_safe_str(getattr(sdk_model, "description", None)),
        supports_thinking=is_thinking_supported(sdk_model),
        input_token_limit=_safe_optional_int(getattr(sdk_model, "input_token_limit", None)),
        output_token_limit=_safe_optional_int(getattr(sdk_model, "output_token_limit", None)),
        supported_actions=actions,
        is_dynamic=True,
    )


def get_fallback_model_catalog() -> list[ModelInfo]:
    """
    API未接続時・オフライン時・モックテスト環境向けの標準フォールバックモデル一覧を返します。
    """
    catalog = [
        ModelInfo(
            model_id=m_id,
            display_name="",
            description=m_desc,
            supports_thinking=False,
            supported_actions=("generateContent",),
            is_dynamic=False,
        )
        for m_id, m_desc in MODEL_PRESETS
    ]
    return sort_model_catalog(catalog)


def sort_model_catalog(models: list[ModelInfo]) -> list[ModelInfo]:
    """
    モデル一覧を以下の優先順で整列します（同一バージョン内の並び順は元の順序を維持）。
    1. 動的取得したモデル（is_dynamic=True）を優先
    2. モデルのバージョン番号が大きいほう（新モデル）を優先
    """
    if not models:
        return []

    parsed_versions = [extract_model_version(m.model_id) for m in models]
    pad_len = max(max((len(v) for v in parsed_versions), default=0), 3)

    def _sort_key(item: tuple[int, ModelInfo]) -> tuple[int, tuple[int, ...]]:
        idx, info = item
        ver = parsed_versions[idx]
        padded = ver + (0,) * (pad_len - len(ver))
        neg_version = tuple(-v for v in padded)
        dynamic_rank = 0 if info.is_dynamic else 1
        return (dynamic_rank, neg_version)

    return [info for _, info in sorted(enumerate(models), key=_sort_key)]


def get_now_time_text() -> str:
    """
    現在時刻のフォーマット済み文字列（"HH:MM:SS" 形式）を取得します。
    """
    return datetime.datetime.now().strftime("%H:%M:%S")


__all__ = [
    "AgentLogCategory",
    "CONTEXT_TOKEN_DANGER_THRESHOLD",
    "CONTEXT_TOKEN_WARNING_THRESHOLD",
    "DEFAULT_AI_MODEL_NAME",
    "DEFAULT_THINKING_LEVEL",
    "EXCLUDED_MODEL_KEYWORDS",
    "GEMINI_THINKING_LEVELS",
    "MIN_SUPPORTED_GEMINI_MAJOR",
    "MODEL_ALIASES",
    "MODEL_PRESETS",
    "ModelInfo",
    "OPENAI_THINKING_LEVELS",
    "ProviderName",
    "VALID_PROVIDERS",
    "VALID_THINKING_LEVELS",
    "extract_model_version",
    "get_fallback_model_catalog",
    "get_now_time_text",
    "get_supported_thinking_levels",
    "is_text_generation_model",
    "is_thinking_supported",
    "model_info_from_sdk",
    "normalize_model_id",
    "normalize_thinking_level",
    "resolve_model_name",
    "sort_model_catalog",
]
