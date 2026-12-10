"""
プロバイダ非依存の抽象 LLM クライアント（LLMClient）およびトークン使用量追跡（TokenUsageTracker）モジュール。
外部SDK（google-genai, openai 等）に一切依存せず、全プロバイダ実装およびテストフェイクの共通契約を定義します。
"""

from abc import ABC, abstractmethod
import os
import random
import re
import time
import urllib.parse
from typing import Any, Callable, Sequence, TypeVar

from gemio.core.llm_types import (
    ChatMessage,
    GenerationConfig,
    LLMResponse,
    TokenUsage,
)
from gemio.core.models import ModelInfo, get_now_time_text

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
DEFAULT_MAX_RETRIES = 3
DEFAULT_INITIAL_BACKOFF = 2.0
DEFAULT_BACKOFF_FACTOR = 2.0

# API キー参照用の固定プレフィックス（他用途の環境変数を原理的に読み取れないようにする）
GEMIO_API_KEY_PREFIX = "GEMIO_API_KEY_"
# キー識別子の許容形式（先頭は英数字、英数字と '_' のみ、最大 32 文字）
API_KEY_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_]{0,31}$")

_LOOPBACK_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1"})

_T = TypeVar("_T")


def normalize_api_key_name(raw_name: str | None) -> str | None:
    """
    API キー識別子（`--key-name` / `key_name`）を検証し、大文字正規化した識別子を返します。

    `None` はそのまま `None` を返します。空文字・空白のみ・`GEMIO_API_KEY_` プレフィックスの
    重複指定・許容パターン不一致の場合は `ValueError` を送出します。

    セキュリティ要件（非エコーバック）:
        形式不正時のエラーメッセージには入力された生の文字列を含めません
        （生 API キーを誤入力した場合の露出を防止するため）。

    Args:
        raw_name: 検証対象のキー識別子（前後空白は許容）。

    Returns:
        大文字正規化されたキー識別子（例: "openrouter" -> "OPENROUTER"）。`None` 入力時は `None`。

    Raises:
        ValueError: 文字列以外、空文字、プレフィックス重複、または形式不正の場合。
    """
    if raw_name is None:
        return None
    if not isinstance(raw_name, str):
        raise ValueError(
            "API キー識別子 (key_name) は文字列で指定してください。"
        )

    cleaned = raw_name.strip()
    if not cleaned:
        raise ValueError(
            "API キー識別子 (key_name) を空にすることはできません。"
            "先頭を英数字とし、英数字と '_' のみ（最大 32 文字）で指定してください"
            "（例: openrouter）。"
        )

    normalized = cleaned.upper()
    if normalized.startswith(GEMIO_API_KEY_PREFIX):
        raise ValueError(
            f"API キー識別子 (key_name) にはプレフィックス '{GEMIO_API_KEY_PREFIX}' を"
            "除いた識別子を指定してください（例: openrouter）。"
        )

    if not API_KEY_NAME_PATTERN.fullmatch(cleaned):
        raise ValueError(
            "API キー識別子 (key_name) の形式が不正です。"
            "先頭を英数字とし、英数字と '_' のみ（最大 32 文字）で指定してください"
            "（例: openrouter）。"
        )

    return normalized


def key_name_to_env_var(key_name: str) -> str:
    """
    キー識別子から参照先の環境変数名（`GEMIO_API_KEY_<大文字識別子>`）を生成します。

    Args:
        key_name: キー識別子（前後空白・小文字は許容）。

    Returns:
        参照先の環境変数名（例: "openrouter" -> "GEMIO_API_KEY_OPENROUTER"）。

    Raises:
        ValueError: 識別子が `None` 相当、または形式不正の場合。
    """
    normalized = normalize_api_key_name(key_name)
    if normalized is None:
        raise ValueError(
            "API キー識別子 (key_name) が指定されていません。"
        )
    return f"{GEMIO_API_KEY_PREFIX}{normalized}"


def resolve_api_key_by_name(key_name: str) -> str:
    """
    キー識別子に対応する環境変数から API キーの値を解決します。

    未設定または空文字の場合は、他の環境変数やダミー値へ一切フォールバックせず
    `ValueError` を送出します（誤送信防止のための Fail-Fast）。

    Args:
        key_name: キー識別子（前後空白・小文字は許容）。

    Returns:
        環境変数から取得した非空の API キー文字列。

    Raises:
        ValueError: 識別子が形式不正、または対応する環境変数が未設定・空の場合。
    """
    env_var = key_name_to_env_var(key_name)
    value = os.environ.get(env_var, "").strip()
    if not value:
        raise ValueError(
            f"環境変数 '{env_var}' が設定されていないか空です。"
            f"'{env_var}' に API キーを設定してください。"
        )
    return value


def validate_base_url(raw_url: str | None) -> str | None:
    """
    OpenAI 互換 API 等のベース URL を安全性検証し、前後空白を除去した URL を返します。

    検証内容:
        1. スキームは `http` / `https`（大文字小文字無視）のみ許可し、ホスト名を必須とする。
        2. `userinfo`（`user:pass@`）を含む URL は拒否する（資格情報露出防止）。
        3. クエリ文字列（`?...`）およびフラグメント（`#...`）を含む URL は拒否する
           （クエリへの API キー混入・予期せぬパス結合防止）。

    セキュリティ要件（非エコーバック）:
        検証失敗時のエラーメッセージには入力された URL の生文字列を含めません
        （資格情報やクエリ内キーの露出を防止するため）。

    Args:
        raw_url: 検証対象の URL。`None` または空白のみの場合は `None` を返す。

    Returns:
        前後空白を除去した URL。`None` / 空白のみの場合は `None`。

    Raises:
        ValueError: 文字列以外、または上記検証に違反した場合。
    """
    if raw_url is None:
        return None
    if not isinstance(raw_url, str):
        raise ValueError("base_url は文字列で指定してください。")

    cleaned = raw_url.strip()
    if not cleaned:
        return None

    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except ValueError:
        raise ValueError(
            "base_url の形式が不正です。http:// または https:// で始まる URL を"
            "指定してください。"
        ) from None

    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(
            "base_url は http:// または https:// で始まり、ホスト名を含む URL を"
            "指定してください。"
        )

    if parsed.username is not None or parsed.password is not None:
        raise ValueError(
            "base_url にユーザー情報（userinfo）を含めることはできません。"
            "資格情報は環境変数 'GEMIO_API_KEY_<NAME>' で指定してください。"
        )

    if parsed.query or parsed.fragment:
        raise ValueError(
            "base_url にクエリ文字列（?...）やフラグメント（#...）を含めることは"
            "できません。"
        )

    return cleaned


def is_loopback_base_url(url: str) -> bool:
    """
    指定 URL のホストがループバックアドレス（localhost / 127.0.0.1 / ::1）かを判定します。

    平文 HTTP 接続時の警告判定（非ループバック先への実キー送信の注意喚起）に使用します。

    Args:
        url: 判定対象の URL。

    Returns:
        ループバック先の場合は `True`、それ以外（解析不能含む）は `False`。
    """
    if not isinstance(url, str):
        return False
    try:
        hostname = urllib.parse.urlsplit(url.strip()).hostname
    except ValueError:
        return False
    if not hostname:
        return False
    return hostname.lower() in _LOOPBACK_HOSTNAMES


class TokenUsageTracker:
    """
    セッション内のAPI呼び出し回数、直近の対話コンテキスト量、および累積トークン消費量を追跡するクラス。
    通常対話（chat）とコンテキスト要約（compaction）を呼び出し元種別ごとに区別して記録します。
    """

    def __init__(self) -> None:
        self._usage: dict[str, int] = {}
        self.reset()

    def reset(self) -> None:
        """統計カウンタをすべて初期状態（0）にリセットします。"""
        self._usage = {
            "last_prompt_tokens": 0,
            "last_candidates_tokens": 0,
            "last_total_tokens": 0,
            "cumulative_prompt_tokens": 0,
            "cumulative_candidates_tokens": 0,
            "cumulative_thoughts_tokens": 0,
            "cumulative_cached_tokens": 0,
            "cumulative_tool_use_tokens": 0,
            "cumulative_total_tokens": 0,
            "chat_api_calls": 0,
            "compaction_api_calls": 0,
            "total_api_calls": 0,
        }

    @staticmethod
    def _safe_int(value: Any) -> int:
        """属性値が正の整数（boolを除く）である場合のみその数値を返し、それ以外は0を返します。"""
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        return 0

    def _extract_normalized_usage(self, response: Any) -> TokenUsage | None:
        """TokenUsage / LLMResponse / SDKレスポンス(usage_metadata) から TokenUsage を抽出します。"""
        if isinstance(response, TokenUsage):
            return response
        if isinstance(response, LLMResponse):
            return response.usage

        usage = getattr(response, "usage_metadata", None)
        if usage is None:
            return None

        return TokenUsage(
            prompt_tokens=self._safe_int(getattr(usage, "prompt_token_count", 0)),
            completion_tokens=self._safe_int(
                getattr(usage, "candidates_token_count", 0)
            ),
            thoughts_tokens=self._safe_int(getattr(usage, "thoughts_token_count", 0)),
            cached_tokens=self._safe_int(
                getattr(usage, "cached_content_token_count", 0)
            ),
            tool_use_tokens=self._safe_int(
                getattr(usage, "tool_use_prompt_token_count", 0)
            ),
            total_tokens=self._safe_int(getattr(usage, "total_token_count", 0)),
        )

    def record(self, response: Any, source: str = "chat") -> None:
        """
        TokenUsage、LLMResponse、または usage_metadata 属性を持つレスポンスから
        トークン使用量を抽出し、統計を更新します。

        Args:
            response: TokenUsage、LLMResponse、または usage_metadata を持つレスポンスオブジェクト。
            source: 呼び出し元種別 ("chat" | "compaction")。
        """
        if source == "compaction":
            self._usage["compaction_api_calls"] += 1
        else:
            self._usage["chat_api_calls"] += 1
        self._usage["total_api_calls"] += 1

        normalized = self._extract_normalized_usage(response)
        if normalized is None:
            return

        prompt_tokens = self._safe_int(normalized.prompt_tokens)
        candidates_tokens = self._safe_int(normalized.completion_tokens)
        thoughts_tokens = self._safe_int(normalized.thoughts_tokens)
        cached_tokens = self._safe_int(normalized.cached_tokens)
        tool_use_tokens = self._safe_int(normalized.tool_use_tokens)
        total_tokens = self._safe_int(normalized.total_tokens)

        if total_tokens == 0 and (
            prompt_tokens > 0
            or candidates_tokens > 0
            or thoughts_tokens > 0
            or tool_use_tokens > 0
        ):
            total_tokens = (
                prompt_tokens + candidates_tokens + thoughts_tokens + tool_use_tokens
            )

        if source == "chat":
            self._usage["last_prompt_tokens"] = prompt_tokens
            self._usage["last_candidates_tokens"] = candidates_tokens
            self._usage["last_total_tokens"] = total_tokens

        self._usage["cumulative_prompt_tokens"] += prompt_tokens
        self._usage["cumulative_candidates_tokens"] += candidates_tokens
        self._usage["cumulative_thoughts_tokens"] += thoughts_tokens
        self._usage["cumulative_cached_tokens"] += cached_tokens
        self._usage["cumulative_tool_use_tokens"] += tool_use_tokens
        self._usage["cumulative_total_tokens"] += total_tokens

    @property
    def last_prompt_tokens(self) -> int:
        return self._usage["last_prompt_tokens"]

    def set_context_tokens(self, prompt_tokens: int) -> None:
        """
        コンテキスト圧縮（/compact）後などの再計測により、
        直近コンテキスト量（last_prompt_tokens）のみを更新します。
        累積トークン消費量や API 呼び出し回数は変更しません。
        """
        if (
            isinstance(prompt_tokens, int)
            and not isinstance(prompt_tokens, bool)
            and prompt_tokens >= 0
        ):
            self._usage["last_prompt_tokens"] = prompt_tokens

    @property
    def cumulative_total_tokens(self) -> int:
        return self._usage["cumulative_total_tokens"]

    def get_snapshot(
        self,
        history_messages: int = 0,
        materials_count: int = 0,
    ) -> dict[str, int]:
        """
        現在のコンテキスト量、累積トークン量、API呼び出し回数、および履歴・資料件数のスナップショット辞書を返します。
        """
        snapshot = dict(self._usage)
        snapshot["chat_history_messages"] = history_messages
        snapshot["materials_count"] = materials_count
        return snapshot


class LLMClient(ABC):
    """
    プロバイダ非依存の LLM 通信クライアント抽象基底クラス。
    各プロバイダ実装（GenAIClient 等）およびテストフェイク（FakeLLMClient）の共通契約を定義します。
    """

    model_name: str
    token_tracker: TokenUsageTracker

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """プロバイダ識別子（例: 'gemini', 'fake'）を返します。"""

    @abstractmethod
    def set_model(self, model_name: str) -> None:
        """使用するAIモデルを変更します。"""

    @abstractmethod
    def generate(
        self,
        messages: Sequence[ChatMessage],
        config: GenerationConfig | None = None,
        *,
        model: str | None = None,
        on_retry_warning: Callable[[str], None] | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        initial_delay: float = DEFAULT_INITIAL_BACKOFF,
        backoff_factor: float = DEFAULT_BACKOFF_FACTOR,
        usage_source: str = "chat",
    ) -> LLMResponse:
        """中立メッセージ列と生成設定からモデル応答を生成します。"""

    @abstractmethod
    def count_tokens(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str | None = None,
        system_instruction: str | None = None,
    ) -> int | None:
        """指定されたメッセージ列およびシステム指示のトークン数を計測して返します。"""

    @abstractmethod
    def list_available_models(self, *, force_refresh: bool = False) -> list[ModelInfo]:
        """利用可能なテキスト生成モデルの一覧を返します。"""

    @abstractmethod
    def get_model_info(
        self,
        model: str | None = None,
        *,
        force_refresh: bool = False,
    ) -> ModelInfo | None:
        """指定モデルのメタデータ（ModelInfo）を取得して返します。"""

    @abstractmethod
    def get_cached_model_info(self, model: str | None = None) -> ModelInfo | None:
        """通信を行わず、キャッシュ済みの ModelInfo があれば返します。"""

    @abstractmethod
    def get_cached_models(self) -> list[ModelInfo] | None:
        """通信を行わず、取得済みのモデル一覧キャッシュがあればコピーを返します。"""

    @abstractmethod
    def supports_thinking(self, model: str | None = None) -> bool:
        """指定モデルが Thinking（思考機能）に対応しているかを返します。"""

    @abstractmethod
    def close(self) -> None:
        """クライアントのリソースを解放します。"""

    @staticmethod
    def is_retryable_error(err: Exception) -> bool:
        """
        発生した例外が一般的なネットワーク/レートリミット/サーバー混雑等の
        リトライ対象エラーかを判定します。
        """
        if isinstance(err, (ConnectionError, TimeoutError, OSError)):
            return True

        err_str = str(err).lower()
        retryable_keywords = (
            "503",
            "429",
            "500",
            "502",
            "504",
            "resource_exhausted",
            "unavailable",
            "rate limit",
            "server is overloaded",
            "internal error",
            "timeout",
            "timed out",
        )
        return any(kw in err_str for kw in retryable_keywords)

    def _execute_with_retry(
        self,
        operation: Callable[[], _T],
        *,
        is_retryable: Callable[[Exception], bool] | None = None,
        on_retry_warning: Callable[[str], None] | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        initial_delay: float = DEFAULT_INITIAL_BACKOFF,
        backoff_factor: float = DEFAULT_BACKOFF_FACTOR,
    ) -> _T:
        """
        指数バックオフおよびジッター付きで通信処理を実行する共通リトライヘルパー。
        """
        retry_checker = is_retryable or self.is_retryable_error
        delay = initial_delay

        for attempt in range(max_retries + 1):
            try:
                return operation()
            except Exception as err:
                if attempt < max_retries and retry_checker(err):
                    jitter = random.uniform(-0.5, 0.5) * min(delay, 2.0)
                    wait_time = max(1.0, delay + jitter)
                    if on_retry_warning:
                        on_retry_warning(
                            f"{get_now_time_text()}\n"
                            f"[警告] サーバー混雑または通信エラーを検知しました ({err})。\n"
                            f"{wait_time:.1f}秒後に自動再試行します (試行 {attempt + 1}/{max_retries})..."
                        )
                    time.sleep(wait_time)
                    delay *= backoff_factor
                else:
                    raise

        raise AssertionError("Unreachable retry loop termination")


__all__ = [
    "API_KEY_NAME_PATTERN",
    "DEFAULT_BACKOFF_FACTOR",
    "DEFAULT_INITIAL_BACKOFF",
    "DEFAULT_MAX_RETRIES",
    "GEMIO_API_KEY_PREFIX",
    "LLMClient",
    "RETRYABLE_STATUS_CODES",
    "TokenUsageTracker",
    "is_loopback_base_url",
    "key_name_to_env_var",
    "normalize_api_key_name",
    "resolve_api_key_by_name",
    "validate_base_url",
]
