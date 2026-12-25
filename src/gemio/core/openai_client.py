"""
OpenAI Chat Completions API（および互換サーバー）通信クライアント実装モジュール。

プロジェクト内で唯一 `openai` SDK へ直接依存する境界モジュールです。
中立 LLMClient 契約および ChatMessage / GenerationConfig / LLMResponse と
OpenAI Chat Completions API リクエスト・レスポンス間の変換を担当します。
"""

import base64
import copy
import json
import os
import threading
from typing import Any, Callable, Sequence

import openai

from gemio.core.llm_client import (
    DEFAULT_BACKOFF_FACTOR,
    DEFAULT_INITIAL_BACKOFF,
    DEFAULT_MAX_RETRIES,
    LLMClient,
    RETRYABLE_STATUS_CODES,
    TokenUsageTracker,
    key_name_to_env_var,
    normalize_api_key_name,
    resolve_api_key_by_name,
    validate_base_url,
)
from gemio.core.llm_types import (
    ChatMessage,
    GenerationConfig,
    LLMResponse,
    TokenUsage,
    ToolCall,
)
from gemio.core.models import (
    DEFAULT_THINKING_LEVEL,
    ModelInfo,
    normalize_thinking_level,
)
from gemio.core.tools.schema import callables_to_openai_tools

DEFAULT_OPENAI_TIMEOUT = 120.0
DEFAULT_OPENAI_MODELS_TIMEOUT = 10.0
DEFAULT_DUMMY_OPENAI_API_KEY = "not-needed"

# 独自拡張フィールド（プロバイダ固有のトークン上限表記）の優先順
_OPENAI_INPUT_TOKEN_LIMIT_KEYS = (
    "context_length",
    "max_model_len",
    "context_window",
    "input_token_limit",
)
_OPENAI_OUTPUT_TOKEN_LIMIT_KEYS = (
    "max_output_tokens",
    "max_completion_tokens",
)
_OPENAI_OUTPUT_TOKEN_LIMIT_FALLBACK_KEYS = ("output_token_limit",)

_KNOWN_MESSAGE_FIELDS = frozenset(
    {"role", "content", "tool_calls", "function_call", "refusal", "audio", "annotations"}
)
_KNOWN_TOOL_CALL_FIELDS = frozenset({"id", "type", "function"})
_MOCK_FALLBACK_EXTRA_KEYS = (
    "extra_content",
    "reasoning_details",
    "reasoning_content",
    "reasoning",
)


class OpenAICompatClient(LLMClient):
    """
    公式 OpenAI API および OpenAI 互換サーバー（Ollama / LM Studio / vLLM / OpenRouter / LiteLLM 等）向けの
    Chat Completions クライアント実装クラス。
    """

    def __init__(
        self,
        model_name: str,
        api_key: str | None = None,
        base_url: str | None = None,
        key_name: str | None = None,
        token_tracker: TokenUsageTracker | None = None,
        timeout: float = DEFAULT_OPENAI_TIMEOUT,
    ) -> None:
        """
        OpenAI 互換クライアントを初期化します。

        API キーの解決優先順位:
            1. 明示引数 `api_key`（`strip()` 後が非空）
            2. `key_name` 指定時は環境変数 `GEMIO_API_KEY_<大文字識別子>` を参照
               （未設定・空の場合は `ValueError`。`OPENAI_API_KEY` やダミー値へは
               一切フォールバックしない）
            3. いずれも未指定の場合は従来通り `OPENAI_API_KEY` -> ダミーキー

        解決した API キーの生値はインスタンス属性として保持しません
        （保持するのは `key_name` と導出される環境変数名のみ）。

        Args:
            model_name: 使用するモデル名（必須）。
            api_key: 明示指定の API キー（最優先）。
            base_url: OpenAI 互換 API のベース URL（未指定時は `OPENAI_BASE_URL`）。
            key_name: API キー参照用の識別子（`GEMIO_API_KEY_<NAME>` を参照）。
            token_tracker: トークン使用量トラッカー（任意）。
            timeout: リクエストタイムアウト秒数。

        Raises:
            ValueError: `model_name` が空、`key_name` が形式不正、`key_name` 対応の
                環境変数が未設定・空、または `base_url` が安全性検証に違反した場合。
        """
        clean_model = (model_name or "").strip()
        if not clean_model:
            raise ValueError("OpenAI 互換クライアントでは model_name の指定が必須です。")

        normalized_key_name = normalize_api_key_name(key_name)

        clean_api_key = (api_key or "").strip()
        if clean_api_key:
            effective_api_key = clean_api_key
        elif normalized_key_name is not None:
            # 未設定・空の場合は ValueError（他環境変数・ダミー値へのフォールバック禁止）
            effective_api_key = resolve_api_key_by_name(normalized_key_name)
        else:
            effective_api_key = (
                os.environ.get("OPENAI_API_KEY", "").strip()
                or DEFAULT_DUMMY_OPENAI_API_KEY
            )

        effective_base_url = validate_base_url(
            (base_url or "").strip()
            or os.environ.get("OPENAI_BASE_URL", "").strip()
            or None
        )

        self.model_name = clean_model
        self.base_url = effective_base_url
        self.key_name: str | None = normalized_key_name
        self.token_tracker = token_tracker or TokenUsageTracker()

        # リトライ制御と警告ログ通知を LLMClient._execute_with_retry() へ一本化するため max_retries=0 とする
        self._sdk_client = openai.OpenAI(
            api_key=effective_api_key,
            base_url=effective_base_url,
            timeout=timeout,
            max_retries=0,
        )

        # GenAIClient と同等のスレッドセーフなモデルキャッシュ構造
        self._cache_lock = threading.Lock()
        self._model_info_cache: dict[str, ModelInfo] = {}
        self._cached_model_list: list[ModelInfo] | None = None

    @property
    def provider_name(self) -> str:
        """プロバイダ識別子 'openai' を返します。"""
        return "openai"

    @property
    def api_key_env(self) -> str | None:
        """参照先の環境変数名（`GEMIO_API_KEY_<NAME>`）を返します（未指定時は None）。"""
        if self.key_name:
            return key_name_to_env_var(self.key_name)
        return None

    def set_model(self, model_name: str) -> None:
        """使用するAIモデルを変更します（Gemini エイリアスは適用しません）。"""
        clean_model = (model_name or "").strip()
        if not clean_model:
            raise ValueError("モデル名 (model_name) を空にすることはできません。")
        self.model_name = clean_model

    def _fallback_current_model_list(self) -> list[ModelInfo]:
        """`GET /models` を取得できない場合に返す、現在選択中モデル 1 件のフォールバック。"""
        return [
            ModelInfo(
                model_id=self.model_name,
                description="OpenAI 互換モデル",
                is_dynamic=False,
            )
        ]

    def get_cached_model_info(self, model: str | None = None) -> ModelInfo | None:
        """通信を行わず、キャッシュ済みの ModelInfo があれば返します。"""
        target_model = (
            model.strip() if isinstance(model, str) else ""
        ) or self.model_name
        with self._cache_lock:
            return self._model_info_cache.get(target_model)

    def get_cached_models(self) -> list[ModelInfo] | None:
        """通信を行わず、取得済みのモデル一覧キャッシュがあればコピーを返します。"""
        with self._cache_lock:
            if self._cached_model_list is None:
                return None
            return list(self._cached_model_list)

    def get_model_info(
        self,
        model: str | None = None,
        *,
        force_refresh: bool = False,
    ) -> ModelInfo | None:
        """
        指定モデル（省略時は現在モデル）のメタデータをキャッシュから返します。

        `GET /models` で一括取得済みのメタデータを再利用する位置付けであり、
        互換サーバー非対応が多い個別 `models.retrieve` は呼び出しません。
        `force_refresh=True` の場合は `GET /models` を再取得してキャッシュを更新します。
        """
        if force_refresh:
            self.list_available_models(force_refresh=True)
        return self.get_cached_model_info(model)

    @staticmethod
    def _coerce_positive_int(value: Any) -> int | None:
        """正の `int`（`bool` を除く）のみを採用し、それ以外は `None` を返します。"""
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        if value <= 0:
            return None
        return value

    @staticmethod
    def _coerce_str(value: Any) -> str:
        """文字列のみを `strip()` して返し、それ以外は空文字列を返します。"""
        if not isinstance(value, str):
            return ""
        return value.strip()

    @staticmethod
    def _extra_field_candidates(raw_model: Any, key: str) -> list[Any]:
        """
        独自拡張フィールドの候補値を `model_extra`（dict）と通常属性の双方から収集します。
        存在しない・型が不正な値は後段の型検査で安全に無視されます。
        """
        candidates: list[Any] = []
        model_extra = getattr(raw_model, "model_extra", None)
        if isinstance(model_extra, dict) and key in model_extra:
            candidates.append(model_extra[key])
        candidates.append(getattr(raw_model, key, None))
        return candidates

    @classmethod
    def _first_positive_int_field(
        cls,
        raw_model: Any,
        keys: Sequence[str],
    ) -> int | None:
        """指定キー優先順で最初に見つかった正の `int` を返します（`bool` は除外）。"""
        for key in keys:
            for candidate in cls._extra_field_candidates(raw_model, key):
                coerced = cls._coerce_positive_int(candidate)
                if coerced is not None:
                    return coerced
        return None

    @classmethod
    def _nested_positive_int_field(
        cls,
        raw_model: Any,
        outer_key: str,
        inner_key: str,
    ) -> int | None:
        """`<outer_key>.<inner_key>` 形式のネスト拡張フィールドから正の `int` を取得します。"""
        for outer in cls._extra_field_candidates(raw_model, outer_key):
            if outer is None:
                continue
            inner_candidates: list[Any] = []
            if isinstance(outer, dict):
                inner_candidates.append(outer.get(inner_key))
            else:
                inner_candidates.append(getattr(outer, inner_key, None))
            for candidate in inner_candidates:
                coerced = cls._coerce_positive_int(candidate)
                if coerced is not None:
                    return coerced
        return None

    @classmethod
    def _model_info_from_openai(cls, raw_model: Any) -> ModelInfo | None:
        """
        `GET /models` の 1 要素（OpenAI SDK の `Model` または同等属性を持つオブジェクト）を
        `ModelInfo` へ変換します。`model_id` が取得できない場合は `None` を返します。
        """
        if raw_model is None:
            return None

        model_id = cls._coerce_str(getattr(raw_model, "id", None))
        if not model_id:
            return None

        raw_name = ""
        for candidate in cls._extra_field_candidates(raw_model, "name"):
            normalized = cls._coerce_str(candidate)
            if normalized:
                raw_name = normalized
                break
        display_name = raw_name if raw_name and raw_name != model_id else ""

        description = cls._coerce_str(getattr(raw_model, "owned_by", None))

        input_token_limit = cls._first_positive_int_field(
            raw_model,
            _OPENAI_INPUT_TOKEN_LIMIT_KEYS,
        )
        output_token_limit = cls._first_positive_int_field(
            raw_model,
            _OPENAI_OUTPUT_TOKEN_LIMIT_KEYS,
        )
        if output_token_limit is None:
            output_token_limit = cls._nested_positive_int_field(
                raw_model,
                "top_provider",
                "max_completion_tokens",
            )
        if output_token_limit is None:
            output_token_limit = cls._first_positive_int_field(
                raw_model,
                _OPENAI_OUTPUT_TOKEN_LIMIT_FALLBACK_KEYS,
            )

        return ModelInfo(
            model_id=model_id,
            display_name=display_name,
            description=description,
            supports_thinking=False,
            input_token_limit=input_token_limit,
            output_token_limit=output_token_limit,
            supported_actions=(),
            is_dynamic=True,
        )

    def _fetch_raw_model_list(self) -> Any:
        """`GET /models` を短めタイムアウト付きで呼び出します（`timeout` 未対応時は引数なし）。"""
        try:
            return self._sdk_client.models.list(
                timeout=DEFAULT_OPENAI_MODELS_TIMEOUT
            )
        except TypeError:
            return self._sdk_client.models.list()

    def list_available_models(self, *, force_refresh: bool = False) -> list[ModelInfo]:
        """
        `GET /models` から OpenAI 互換サーバーのモデル一覧を動的取得し、キャッシュして返します。

        取得成功時は `model_id` 昇順でソートしてキャッシュを更新します。
        例外発生時や 0 件の場合はキャッシュを書き換えず、現在選択中モデル 1 件の
        フォールバック（`is_dynamic=False`）を返します。
        """
        if not force_refresh:
            cached_list = self.get_cached_models()
            if cached_list is not None:
                return cached_list

        try:
            raw_models = self._fetch_raw_model_list()
        except Exception:
            return self._fallback_current_model_list()

        collected: dict[str, ModelInfo] = {}
        try:
            for raw_model in raw_models:
                info = self._model_info_from_openai(raw_model)
                if info is None:
                    continue
                if info.model_id in collected:
                    continue
                collected[info.model_id] = info
        except Exception:
            return self._fallback_current_model_list()

        if not collected:
            return self._fallback_current_model_list()

        sorted_list = sorted(
            collected.values(),
            key=lambda m: (m.model_id.lower(), m.model_id),
        )
        with self._cache_lock:
            self._cached_model_list = sorted_list
            for item in sorted_list:
                self._model_info_cache[item.model_id] = item
        return list(sorted_list)

    def supports_thinking(self, model: str | None = None) -> bool:
        """MVP では Thinking 制御を非サポートとし、常に False を返します。"""
        return False

    def count_tokens(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str | None = None,
        system_instruction: str | None = None,
    ) -> int | None:
        """MVP ではクライアント側事前トークン計測を行わず None を返します。"""
        return None

    @staticmethod
    def is_retryable_error(err: Exception) -> bool:
        """
        発生した例外が自動リトライ対象（レートリミット、タイムアウト、接続エラー、5xx 等）かを判定します。
        """
        if isinstance(
            err,
            (
                openai.RateLimitError,
                openai.APITimeoutError,
                openai.APIConnectionError,
                openai.InternalServerError,
            ),
        ):
            return True

        if isinstance(err, openai.APIStatusError):
            status_code = getattr(err, "status_code", None)
            if status_code in RETRYABLE_STATUS_CODES:
                return True
            if isinstance(status_code, int) and 400 <= status_code < 500:
                return False

        return LLMClient.is_retryable_error(err)

    @staticmethod
    def _serialize_tool_result(result: Any) -> str:
        """ツール戻り値を OpenAI `role="tool"` の文字列コンテンツへ安全に変換します。"""
        if result is None:
            return ""
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False, default=str)

    @classmethod
    def _to_plain_json_value(cls, value: Any) -> Any:
        """SDK 拡張フィールドを不変・JSON 互換のプレーンな Python 値へ再帰的に正規化します。"""
        if value is None or isinstance(value, (bool, int, float, str)):
            return value
        if isinstance(value, bytes):
            return base64.b64encode(value).decode("ascii")
        if isinstance(value, dict):
            return {str(k): cls._to_plain_json_value(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [cls._to_plain_json_value(item) for item in value]
        model_dump = getattr(value, "model_dump", None)
        if callable(model_dump):
            try:
                return cls._to_plain_json_value(model_dump(exclude_none=True))
            except Exception:
                pass
        return str(value)

    @classmethod
    def _is_json_like_value(cls, value: Any) -> bool:
        """モックフォールバック抽出時に MagicMock 等を誤抽出しないための型判定。"""
        if value is None or isinstance(value, (bool, int, float, str, bytes)):
            return True
        if isinstance(value, dict):
            return all(isinstance(k, str) and cls._is_json_like_value(v) for k, v in value.items())
        if isinstance(value, (list, tuple)):
            return all(cls._is_json_like_value(item) for item in value)
        return callable(getattr(value, "model_dump", None))

    @classmethod
    def _extract_extra_fields(
        cls,
        obj: Any,
        *,
        standard_keys: frozenset[str],
    ) -> dict[str, Any]:
        """
        OpenAI SDK オブジェクトの `model_extra`（またはモック互換属性）から
        プロバイダ固有の拡張フィールド（`extra_content`, `reasoning_details`, `reasoning_content` 等）を
        名前を限定せず不透明データとして抽出します。
        """
        if obj is None:
            return {}

        raw_extra = getattr(obj, "model_extra", None)
        if isinstance(raw_extra, dict):
            return {
                str(k): cls._to_plain_json_value(v)
                for k, v in raw_extra.items()
                if k not in standard_keys and v is not None
            }

        obj_dict = getattr(obj, "__dict__", None)
        if not isinstance(obj_dict, dict):
            return {}

        extracted: dict[str, Any] = {}
        for key in _MOCK_FALLBACK_EXTRA_KEYS:
            if key in standard_keys or key not in obj_dict:
                continue
            val = obj_dict[key]
            if val is not None and cls._is_json_like_value(val):
                extracted[key] = cls._to_plain_json_value(val)
        return extracted

    @classmethod
    def _to_openai_messages(
        cls,
        messages: Sequence[ChatMessage],
        *,
        system_instruction: str = "",
    ) -> list[dict[str, Any]]:
        """中立 ChatMessage シーケンスを OpenAI Chat Completions の `messages` リストへ変換します。"""
        payload: list[dict[str, Any]] = []
        if system_instruction and system_instruction.strip():
            payload.append(
                {
                    "role": "system",
                    "content": system_instruction,
                }
            )

        for msg in messages:
            if msg.role == "user":
                if not msg.attachments:
                    payload.append(
                        {
                            "role": "user",
                            "content": msg.text,
                        }
                    )
                else:
                    content_parts: list[dict[str, Any]] = []
                    if msg.text:
                        content_parts.append(
                            {
                                "type": "text",
                                "text": msg.text,
                            }
                        )
                    for attachment in msg.attachments:
                        encoded = base64.b64encode(attachment.data).decode("ascii")
                        if attachment.is_image:
                            content_parts.append(
                                {
                                    "type": "image_url",
                                    "image_url": {
                                        "url": (
                                            f"data:{attachment.mime_type};base64,{encoded}"
                                        ),
                                    },
                                }
                            )
                        elif attachment.is_pdf:
                            content_parts.append(
                                {
                                    "type": "file",
                                    "file": {
                                        "filename": attachment.display_name,
                                        "file_data": (
                                            f"data:{attachment.mime_type};base64,{encoded}"
                                        ),
                                    },
                                }
                            )
                        else:
                            raise ValueError(
                                "未対応の添付 MIME タイプです: "
                                f"{attachment.mime_type}"
                            )
                    payload.append(
                        {
                            "role": "user",
                            "content": content_parts,
                        }
                    )
            elif msg.role == "assistant":
                openai_meta = (
                    msg.provider_payload
                    if msg.provider_name == "openai"
                    and isinstance(msg.provider_payload, dict)
                    else {}
                )
                msg_extra = openai_meta.get("message_extra")
                tool_calls_extra = openai_meta.get("tool_calls_extra")

                if msg.tool_calls:
                    tool_calls_list: list[dict[str, Any]] = []
                    for idx, tc in enumerate(msg.tool_calls):
                        tc_dict: dict[str, Any] = {
                            "id": tc.id or f"call_{idx}",
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(
                                    tc.arguments, ensure_ascii=False
                                ),
                            },
                        }
                        if isinstance(tool_calls_extra, list) and idx < len(tool_calls_extra):
                            tc_ext = tool_calls_extra[idx]
                            if isinstance(tc_ext, dict):
                                for ext_k, ext_v in tc_ext.items():
                                    if ext_k not in _KNOWN_TOOL_CALL_FIELDS:
                                        tc_dict[ext_k] = copy.deepcopy(ext_v)
                        tool_calls_list.append(tc_dict)

                    asst_dict: dict[str, Any] = {
                        "role": "assistant",
                        "content": msg.text or None,
                        "tool_calls": tool_calls_list,
                    }
                else:
                    asst_dict = {
                        "role": "assistant",
                        "content": msg.text,
                    }

                if isinstance(msg_extra, dict):
                    for ext_k, ext_v in msg_extra.items():
                        if ext_k not in _KNOWN_MESSAGE_FIELDS:
                            asst_dict[ext_k] = copy.deepcopy(ext_v)

                payload.append(asst_dict)
            elif msg.role == "tool":
                for tr in msg.tool_results:
                    payload.append(
                        {
                            "role": "tool",
                            "tool_call_id": tr.call_id,
                            "content": cls._serialize_tool_result(tr.result),
                        }
                    )
        return payload

    @classmethod
    def _to_openai_kwargs(
        cls,
        messages: Sequence[ChatMessage],
        config: GenerationConfig | None,
        *,
        model: str,
    ) -> dict[str, Any]:
        """中立メッセージ列と GenerationConfig から `chat.completions.create` 用の引数辞書を構築します。"""
        sys_inst = config.system_instruction if config is not None else ""
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": cls._to_openai_messages(
                messages, system_instruction=sys_inst
            ),
        }
        if config is None:
            return kwargs

        # サンプリング・生成パラメータ: 未指定（None）の項目はキー自体を送信しない
        if config.temperature is not None:
            kwargs["temperature"] = config.temperature
        if config.top_p is not None:
            kwargs["top_p"] = config.top_p
        if config.max_output_tokens is not None:
            kwargs["max_tokens"] = config.max_output_tokens
        if config.presence_penalty is not None:
            kwargs["presence_penalty"] = config.presence_penalty
        if config.frequency_penalty is not None:
            kwargs["frequency_penalty"] = config.frequency_penalty
        if config.seed is not None:
            kwargs["seed"] = config.seed
        # top_k は OpenAI 公式パラメータではないため extra_body 経由でのみ送信する
        if config.top_k is not None:
            kwargs["extra_body"] = {"top_k": config.top_k}
        if config.response_mime_type == "application/json":
            kwargs["response_format"] = {"type": "json_object"}
        if config.tools:
            kwargs["tools"] = callables_to_openai_tools(config.tools)

        # 思考の深度（reasoning_effort）: "auto" 時はキー自体を送信しない
        raw_level = normalize_thinking_level(
            getattr(config, "thinking_level", DEFAULT_THINKING_LEVEL),
            provider="openai",
        )
        if raw_level != "auto":
            kwargs["reasoning_effort"] = raw_level

        return kwargs

    @staticmethod
    def _extract_token_usage_from_openai(response: Any) -> TokenUsage | None:
        """OpenAI SDK レスポンスの `usage` オブジェクトから正規化 TokenUsage を構築します。"""
        raw_usage = getattr(response, "usage", None)
        if raw_usage is None:
            return None

        safe_int = TokenUsageTracker._safe_int
        prompt_tokens = safe_int(getattr(raw_usage, "prompt_tokens", 0))
        completion_tokens = safe_int(getattr(raw_usage, "completion_tokens", 0))
        total_tokens = safe_int(getattr(raw_usage, "total_tokens", 0))

        comp_details = getattr(raw_usage, "completion_tokens_details", None)
        thoughts_tokens = (
            safe_int(getattr(comp_details, "reasoning_tokens", 0))
            if comp_details is not None
            else 0
        )

        prompt_details = getattr(raw_usage, "prompt_tokens_details", None)
        cached_tokens = (
            safe_int(getattr(prompt_details, "cached_tokens", 0))
            if prompt_details is not None
            else 0
        )

        if total_tokens == 0 and (prompt_tokens > 0 or completion_tokens > 0):
            total_tokens = prompt_tokens + completion_tokens

        return TokenUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            thoughts_tokens=thoughts_tokens,
            cached_tokens=cached_tokens,
            tool_use_tokens=0,
            total_tokens=total_tokens,
        )

    @classmethod
    def _from_openai_response(cls, response: Any) -> LLMResponse:
        """OpenAI Chat Completions レスポンスから中立 LLMResponse を構築します。"""
        choices = getattr(response, "choices", None) or []
        message = getattr(choices[0], "message", None) if choices else None

        raw_content = getattr(message, "content", None) if message is not None else None
        text = raw_content if isinstance(raw_content, str) else ""

        thoughts_list: list[str] = []
        if message is not None:
            for attr_name in ("reasoning_content", "reasoning"):
                reasoning_val = getattr(message, attr_name, None)
                if isinstance(reasoning_val, str) and reasoning_val.strip():
                    thoughts_list.append(reasoning_val.strip())
                    break

        message_extra = cls._extract_extra_fields(
            message,
            standard_keys=_KNOWN_MESSAGE_FIELDS,
        )

        tool_calls_list: list[ToolCall] = []
        tool_calls_extra_list: list[dict[str, Any]] = []
        raw_tool_calls = getattr(message, "tool_calls", None) or []
        for idx, raw_tc in enumerate(raw_tool_calls):
            raw_id = getattr(raw_tc, "id", None)
            call_id = (
                raw_id.strip()
                if isinstance(raw_id, str) and raw_id.strip()
                else f"call_{idx}"
            )
            fn_obj = getattr(raw_tc, "function", None)
            fn_name = getattr(fn_obj, "name", None) if fn_obj is not None else None
            if not isinstance(fn_name, str) or not fn_name.strip():
                continue
            fn_name = fn_name.strip()

            raw_args = getattr(fn_obj, "arguments", None) if fn_obj is not None else None
            parsed_args: dict[str, Any] = {}
            parse_error: str | None = None

            if raw_args is None or (isinstance(raw_args, str) and not raw_args.strip()):
                parsed_args = {}
            elif isinstance(raw_args, dict):
                parsed_args = dict(raw_args)
            elif isinstance(raw_args, str):
                try:
                    decoded = json.loads(raw_args)
                except Exception as exc:
                    parse_error = str(exc)
                else:
                    if isinstance(decoded, dict):
                        parsed_args = decoded
                    else:
                        parse_error = (
                            f"JSON オブジェクト (dict) が期待されましたが "
                            f"{type(decoded).__name__} が返されました"
                        )
            else:
                parse_error = f"未対応の引数型です: {type(raw_args).__name__}"

            tool_calls_list.append(
                ToolCall(
                    name=fn_name,
                    arguments=parsed_args,
                    id=call_id,
                    parse_error=parse_error,
                )
            )
            tool_calls_extra_list.append(
                cls._extract_extra_fields(
                    raw_tc,
                    standard_keys=_KNOWN_TOOL_CALL_FIELDS,
                )
            )

        payload_meta: dict[str, Any] = {}
        if message_extra:
            payload_meta["message_extra"] = message_extra
        if any(tc_ext for tc_ext in tool_calls_extra_list):
            payload_meta["tool_calls_extra"] = tool_calls_extra_list

        tool_calls = tuple(tool_calls_list)
        thoughts = tuple(thoughts_list)
        assistant_msg = ChatMessage.assistant(
            text=text,
            tool_calls=tool_calls,
            thoughts=thoughts,
            provider_name="openai" if payload_meta else None,
            provider_payload=payload_meta if payload_meta else None,
        )
        usage = cls._extract_token_usage_from_openai(response)

        return LLMResponse(
            text=text,
            tool_calls=tool_calls,
            thoughts=thoughts,
            usage=usage,
            assistant_message=assistant_msg,
            raw_response=response,
        )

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
        """
        中立 ChatMessage 列と GenerationConfig から Chat Completions API を呼び出し、
        指数バックオフ付きリトライを経て LLMResponse を返します。
        """
        target_model = (model or "").strip() or self.model_name
        req_kwargs = self._to_openai_kwargs(messages, config, model=target_model)

        def _invoke() -> Any:
            return self._sdk_client.chat.completions.create(**req_kwargs)

        sdk_response = self._execute_with_retry(
            _invoke,
            is_retryable=self.is_retryable_error,
            on_retry_warning=on_retry_warning,
            max_retries=max_retries,
            initial_delay=initial_delay,
            backoff_factor=backoff_factor,
        )
        llm_response = self._from_openai_response(sdk_response)
        self.token_tracker.record(llm_response, source=usage_source)
        return llm_response

    def close(self) -> None:
        """内部の OpenAI SDK クライアントをクローズします。"""
        self._sdk_client.close()


__all__ = [
    "DEFAULT_DUMMY_OPENAI_API_KEY",
    "DEFAULT_OPENAI_MODELS_TIMEOUT",
    "DEFAULT_OPENAI_TIMEOUT",
    "OpenAICompatClient",
]
