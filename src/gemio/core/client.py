"""
Gemini API 通信基盤（指数バックオフ付き自動リトライ・動的モデルカタログ取得）および
中立 LLMClient 契約と google.genai.types 間の変換境界モジュール。

プロジェクト内で唯一 google.genai SDK へ直接依存する境界モジュールです。
抽象インターフェース（LLMClient）および TokenUsageTracker は外部SDK非依存の
`gemio.core.llm_client` に配置し、後方互換のため本モジュールからも再エクスポートします。
"""

import copy
from dataclasses import replace
from typing import Any, Callable, Sequence

from google import genai
from google.genai import types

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
)
from gemio.core.llm_types import (
    ChatMessage,
    GenerationConfig,
    LLMResponse,
    TokenUsage,
    ToolCall,
)
from gemio.core.models import (
    DEFAULT_AI_MODEL_NAME,
    DEFAULT_THINKING_LEVEL,
    ModelInfo,
    get_fallback_model_catalog,
    is_text_generation_model,
    model_info_from_sdk,
    normalize_thinking_level,
    resolve_model_name,
    sort_model_catalog,
)
from gemio.core.tools.schema import get_explicit_tool_schema

try:
    from google.genai import errors
except ImportError:
    errors = None

import threading


class GenAIClient(LLMClient):
    """
    Google GenAI SDK クライアントの保持、モデル切替、モデルスペックキャッシュ、
    指数バックオフ付きリトライ、およびトークン使用量記録を一元管理する共通通信クライアントクラス。
    """

    def __init__(
        self,
        model_name: str = DEFAULT_AI_MODEL_NAME,
        api_key: str | None = None,
        key_name: str | None = None,
        token_tracker: TokenUsageTracker | None = None,
    ) -> None:
        """
        Gemini クライアントを初期化します。

        API キーの解決優先順位:
            1. 明示引数 `api_key`（`strip()` 後が非空）
            2. `key_name` 指定時は環境変数 `GEMIO_API_KEY_<大文字識別子>` を参照
               （未設定・空の場合は `ValueError`。`GEMINI_API_KEY` / `GOOGLE_API_KEY`
               へは一切フォールバックしない）
            3. いずれも未指定の場合は従来通り `genai.Client()` の既定解決

        解決した API キーの生値はインスタンス属性として保持しません
        （保持するのは `key_name` と導出される環境変数名のみ）。

        Args:
            model_name: 使用するモデル名（エイリアス可）。
            api_key: 明示指定の API キー（最優先）。
            key_name: API キー参照用の識別子（`GEMIO_API_KEY_<NAME>` を参照）。
            token_tracker: トークン使用量トラッカー（任意）。

        Raises:
            ValueError: `key_name` が形式不正、または `key_name` 対応の環境変数が
                未設定・空の場合。
        """
        normalized_key_name = normalize_api_key_name(key_name)

        clean_api_key = api_key.strip() if isinstance(api_key, str) else ""
        if clean_api_key:
            self._sdk_client = genai.Client(api_key=clean_api_key)
        elif normalized_key_name is not None:
            # 未設定・空の場合は ValueError（GEMINI_API_KEY 等へのフォールバック禁止）
            resolved_api_key = resolve_api_key_by_name(normalized_key_name)
            self._sdk_client = genai.Client(api_key=resolved_api_key)
        else:
            self._sdk_client = genai.Client()
        self.model_name = resolve_model_name(model_name)
        self.key_name: str | None = normalized_key_name
        self.token_tracker = token_tracker or TokenUsageTracker()

        self._cache_lock = threading.Lock()
        self._model_info_cache: dict[str, ModelInfo] = {}
        self._cached_model_list: list[ModelInfo] | None = None
        self._thinking_disabled_models: set[str] = set()

    @property
    def provider_name(self) -> str:
        """プロバイダ識別子 'gemini' を返します。"""
        return "gemini"

    @property
    def api_key_env(self) -> str | None:
        """参照先の環境変数名（`GEMIO_API_KEY_<NAME>`）を返します（未指定時は None）。"""
        if self.key_name:
            return key_name_to_env_var(self.key_name)
        return None

    def set_model(self, model_name: str) -> None:
        """使用するAIモデルを変更します（エイリアス指定にも対応）。"""
        self.model_name = resolve_model_name(model_name)

    # =====================================================================
    # 1. モデルスペック取得・動的モデルカタログ・Thinking 対応判定
    # =====================================================================

    def get_cached_model_info(self, model: str | None = None) -> ModelInfo | None:
        """ネットワーク通信を行わず、キャッシュ済みの ModelInfo があれば返します。"""
        target_model = resolve_model_name(model) if model else self.model_name
        with self._cache_lock:
            return self._model_info_cache.get(target_model)

    def get_cached_models(self) -> list[ModelInfo] | None:
        """ネットワーク通信を行わず、取得済みのモデル一覧キャッシュがあればコピーを返します。"""
        with self._cache_lock:
            if self._cached_model_list is None:
                return None
            return list(self._cached_model_list)

    def _fetch_sdk_model_raw(self, target_model: str) -> Any | None:
        """v1beta を優先し、失敗時はデフォルト設定へフォールバックして models.get() を実行します。"""
        try:
            v1beta_cfg = types.GetModelConfig(
                http_options=types.HttpOptions(api_version="v1beta")
            )
            raw = self._sdk_client.models.get(model=target_model, config=v1beta_cfg)
            if isinstance(getattr(raw, "name", None), str) and raw.name.strip():
                return raw
        except Exception:
            pass

        try:
            raw = self._sdk_client.models.get(model=target_model)
            if isinstance(getattr(raw, "name", None), str) and raw.name.strip():
                return raw
        except Exception:
            pass

        return None

    def get_model_info(
        self,
        model: str | None = None,
        *,
        force_refresh: bool = False,
    ) -> ModelInfo | None:
        """
        指定モデル（省略時は現在モデル）のメタデータ（ModelInfo）を取得し、セッション内でキャッシュします。
        オフライン時や未設定モック環境等で取得できない場合はキャッシュを汚染せず None を返します。
        """
        target_model = resolve_model_name(model) if model else self.model_name
        if not force_refresh:
            with self._cache_lock:
                cached = self._model_info_cache.get(target_model)
                if cached is not None:
                    return cached

        raw = self._fetch_sdk_model_raw(target_model)
        if raw is None:
            return None

        info = model_info_from_sdk(raw, fallback_id=target_model)
        with self._cache_lock:
            self._model_info_cache[info.model_id] = info
            if info.model_id != target_model:
                alias_info = replace(info, model_id=target_model)
                self._model_info_cache[target_model] = alias_info
                return alias_info
        return info

    def list_available_models(self, *, force_refresh: bool = False) -> list[ModelInfo]:
        """
        API からテキスト生成対応モデルの一覧を取得し、キャッシュに登録して返します。
        取得に失敗した場合や該当モデルが0件の場合は標準フォールバックカタログを返します。
        """
        if not force_refresh:
            cached_list = self.get_cached_models()
            if cached_list is not None:
                return cached_list

        pager: Any = None
        try:
            list_cfg = types.ListModelsConfig(
                page_size=100,
                http_options=types.HttpOptions(api_version="v1beta"),
            )
            pager = self._sdk_client.models.list(config=list_cfg)
        except Exception:
            try:
                pager = self._sdk_client.models.list(config={"page_size": 100})
            except Exception:
                pager = None

        if pager is None:
            return get_fallback_model_catalog()

        collected: dict[str, ModelInfo] = {}
        try:
            for raw_model in pager:
                if not is_text_generation_model(raw_model):
                    continue
                info = model_info_from_sdk(raw_model)
                if info.model_id and info.model_id not in collected:
                    collected[info.model_id] = info
        except Exception:
            if not collected:
                return get_fallback_model_catalog()

        if not collected:
            return get_fallback_model_catalog()

        sorted_list = sort_model_catalog(list(collected.values()))
        with self._cache_lock:
            self._cached_model_list = sorted_list
            for item in sorted_list:
                self._model_info_cache[item.model_id] = item
        return list(sorted_list)

    def supports_thinking(self, model: str | None = None) -> bool:
        """
        指定モデル（省略時は現在モデル）が Thinking（思考機能）に対応しているかを返します。
        """
        target_model = resolve_model_name(model) if model else self.model_name
        with self._cache_lock:
            if target_model in self._thinking_disabled_models:
                return False
        info = self.get_model_info(target_model)
        return bool(info is not None and info.supports_thinking)

    # =====================================================================
    # 2. エラー判定・中立型/SDK相互変換・コンテンツ生成
    # =====================================================================

    @staticmethod
    def is_thinking_unsupported_error(err: Exception) -> bool:
        """ThinkingConfig 指定が非対応であることに起因する 400 系エラーかどうかを判定します。"""
        if errors and isinstance(err, errors.APIError):
            code = getattr(err, "code", None) or getattr(err, "status_code", None)
            if code and not (400 <= code < 500):
                return False
        err_lower = str(err).lower()
        has_bad_req = any(
            kw in err_lower
            for kw in (
                "400",
                "invalid_argument",
                "invalid argument",
                "not supported",
                "unsupported",
            )
        )
        has_thinking_kw = any(
            kw in err_lower
            for kw in ("thinking", "include_thoughts", "thinking_config", "thought")
        )
        return has_bad_req and has_thinking_kw

    @staticmethod
    def is_retryable_error(err: Exception) -> bool:
        """
        発生した例外が自動リトライ対象（サーバー混雑、レートリミット、通信エラー等）かを判定します。
        """
        if errors and isinstance(err, errors.APIError):
            code = getattr(err, "code", None) or getattr(err, "status_code", None)
            if code in RETRYABLE_STATUS_CODES:
                return True
            if code and 400 <= code < 500:
                return False

        return LLMClient.is_retryable_error(err)

    @staticmethod
    def _to_genai_contents(messages: Sequence[ChatMessage]) -> list[types.Content]:
        """中立 ChatMessage シーケンスを Google GenAI SDK の types.Content リストへ変換します。"""
        contents: list[types.Content] = []
        for msg in messages:
            if msg.provider_name == "gemini" and msg.provider_payload is not None:
                contents.append(msg.provider_payload)
                continue

            if msg.role == "user":
                user_parts: list[types.Part] = []
                if msg.text:
                    user_parts.append(types.Part.from_text(text=msg.text))
                for attachment in msg.attachments:
                    user_parts.append(
                        types.Part.from_bytes(
                            data=attachment.data,
                            mime_type=attachment.mime_type,
                        )
                    )
                if not user_parts:
                    user_parts.append(types.Part.from_text(text=""))
                contents.append(
                    types.Content(
                        role="user",
                        parts=user_parts,
                    )
                )
            elif msg.role == "assistant":
                parts: list[types.Part] = []
                if msg.text:
                    parts.append(types.Part.from_text(text=msg.text))
                for tc in msg.tool_calls:
                    parts.append(
                        types.Part.from_function_call(
                            name=tc.name,
                            args=dict(tc.arguments),
                        )
                    )
                if not parts:
                    parts.append(types.Part.from_text(text=""))
                contents.append(types.Content(role="model", parts=parts))
            elif msg.role == "tool":
                tool_parts: list[types.Part] = [
                    types.Part.from_function_response(
                        name=tr.name,
                        response={"result": tr.result},
                    )
                    for tr in msg.tool_results
                ]
                contents.append(types.Content(role="user", parts=tool_parts))
        return contents

    def _to_genai_config(
        self,
        config: GenerationConfig | None,
        *,
        model: str,
    ) -> dict[str, Any] | None:
        """中立 GenerationConfig を Google GenAI SDK の generate_content 用辞書設定へ変換します。"""
        if config is None:
            return None

        sdk_cfg: dict[str, Any] = {}
        if config.response_mime_type:
            sdk_cfg["response_mime_type"] = config.response_mime_type
        # サンプリング・生成パラメータ: 未指定（None）の項目はキー自体を送信しない
        if config.temperature is not None:
            sdk_cfg["temperature"] = config.temperature
        if config.top_p is not None:
            sdk_cfg["top_p"] = config.top_p
        if config.top_k is not None:
            sdk_cfg["top_k"] = config.top_k
        if config.system_instruction:
            sdk_cfg["system_instruction"] = config.system_instruction
        if config.max_output_tokens is not None:
            sdk_cfg["max_output_tokens"] = config.max_output_tokens
        if config.presence_penalty is not None:
            sdk_cfg["presence_penalty"] = config.presence_penalty
        if config.frequency_penalty is not None:
            sdk_cfg["frequency_penalty"] = config.frequency_penalty
        if config.seed is not None:
            sdk_cfg["seed"] = config.seed

        if config.tools:
            explicit_declarations: list[types.FunctionDeclaration] = []
            passthrough_tools: list[Any] = []
            for tool_fn in config.tools:
                explicit_schema = get_explicit_tool_schema(tool_fn)
                if explicit_schema is None:
                    passthrough_tools.append(tool_fn)
                    continue
                explicit_declarations.append(
                    types.FunctionDeclaration(
                        name=explicit_schema.name,
                        description=explicit_schema.description
                        or f"{explicit_schema.name} tool",
                        parameters_json_schema=copy.deepcopy(
                            explicit_schema.parameters_json_schema
                        ),
                    )
                )

            if explicit_declarations:
                converted_tools: list[Any] = list(passthrough_tools)
                converted_tools.append(
                    types.Tool(function_declarations=explicit_declarations)
                )
                sdk_cfg["tools"] = converted_tools
            else:
                sdk_cfg["tools"] = list(config.tools)

            if config.disable_automatic_function_calling:
                sdk_cfg["automatic_function_calling"] = (
                    types.AutomaticFunctionCallingConfig(disable=True)
                )

        # 防御的境界チェック: 不正型・プリセット外・Gemini 非対応値（none / max）はここで拒否する
        raw_level = normalize_thinking_level(
            getattr(config, "thinking_level", DEFAULT_THINKING_LEVEL),
            provider="gemini",
        )

        thinking_kwargs: dict[str, Any] = {}
        if config.include_thoughts:
            with self._cache_lock:
                thinking_disabled = model in self._thinking_disabled_models
            if not thinking_disabled:
                thinking_kwargs["include_thoughts"] = True
        if raw_level != "auto":
            thinking_kwargs["thinking_level"] = raw_level
        if thinking_kwargs:
            sdk_cfg["thinking_config"] = types.ThinkingConfig(**thinking_kwargs)

        return sdk_cfg

    @staticmethod
    def _extract_token_usage_from_genai(response: Any) -> TokenUsage | None:
        """Google GenAI SDK レスポンスの usage_metadata から正規化 TokenUsage を構築します。"""
        usage = getattr(response, "usage_metadata", None)
        if usage is None:
            return None

        safe_int = TokenUsageTracker._safe_int
        prompt_tokens = safe_int(getattr(usage, "prompt_token_count", 0))
        completion_tokens = safe_int(getattr(usage, "candidates_token_count", 0))
        thoughts_tokens = safe_int(getattr(usage, "thoughts_token_count", 0))
        cached_tokens = safe_int(getattr(usage, "cached_content_token_count", 0))
        tool_use_tokens = safe_int(getattr(usage, "tool_use_prompt_token_count", 0))
        total_tokens = safe_int(getattr(usage, "total_token_count", 0))

        if total_tokens == 0 and (
            prompt_tokens > 0
            or completion_tokens > 0
            or thoughts_tokens > 0
            or tool_use_tokens > 0
        ):
            total_tokens = (
                prompt_tokens + completion_tokens + thoughts_tokens + tool_use_tokens
            )

        return TokenUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            thoughts_tokens=thoughts_tokens,
            cached_tokens=cached_tokens,
            tool_use_tokens=tool_use_tokens,
            total_tokens=total_tokens,
        )

    @classmethod
    def _from_genai_response(cls, response: Any) -> LLMResponse:
        """Google GenAI SDK の GenerateContentResponse から中立 LLMResponse を構築します。"""
        candidates = getattr(response, "candidates", None) or []
        raw_content = getattr(candidates[0], "content", None) if candidates else None
        parts = getattr(raw_content, "parts", None) or []

        thoughts: list[str] = []
        non_thought_texts: list[str] = []
        for part in parts:
            part_text = getattr(part, "text", None)
            if getattr(part, "thought", False) is True:
                if isinstance(part_text, str) and part_text.strip():
                    thoughts.append(part_text.strip())
            elif isinstance(part_text, str):
                non_thought_texts.append(part_text)

        raw_calls = getattr(response, "function_calls", None)
        tool_calls_list: list[ToolCall] = []
        if raw_calls:
            for fc in raw_calls:
                fname = getattr(fc, "name", None)
                if isinstance(fname, str) and fname:
                    fargs = getattr(fc, "args", None)
                    fid = getattr(fc, "id", None)
                    tool_calls_list.append(
                        ToolCall(
                            name=fname,
                            arguments=dict(fargs) if isinstance(fargs, dict) else {},
                            id=fid if isinstance(fid, str) else "",
                        )
                    )
        else:
            for part in parts:
                fc = getattr(part, "function_call", None)
                fname = getattr(fc, "name", None) if fc is not None else None
                if isinstance(fname, str) and fname:
                    fargs = getattr(fc, "args", None)
                    fid = getattr(fc, "id", None)
                    tool_calls_list.append(
                        ToolCall(
                            name=fname,
                            arguments=dict(fargs) if isinstance(fargs, dict) else {},
                            id=fid if isinstance(fid, str) else "",
                        )
                    )

        tool_calls = tuple(tool_calls_list)
        if tool_calls:
            text = "".join(non_thought_texts)
        else:
            raw_text = getattr(response, "text", None)
            if isinstance(raw_text, str):
                text = raw_text
            else:
                text = "".join(non_thought_texts)

        assistant_msg = ChatMessage.assistant(
            text=text,
            tool_calls=tool_calls,
            thoughts=tuple(thoughts),
            provider_name="gemini" if raw_content is not None else None,
            provider_payload=raw_content,
        )
        usage = cls._extract_token_usage_from_genai(response)
        return LLMResponse(
            text=text,
            tool_calls=tool_calls,
            thoughts=tuple(thoughts),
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
        中立 ChatMessage 列と GenerationConfig からコンテンツ生成を実行し、
        指数バックオフ付きリトライおよび Thinking 400 フォールバックを経て LLMResponse を返します。
        """
        target_model = resolve_model_name(model) if model else self.model_name
        sdk_contents = self._to_genai_contents(messages)
        active_config = self._to_genai_config(config, model=target_model)

        # 明示的な思考深度指定時は、非対応エラーでも自動フォールバックせず即座に中断する
        has_explicit_thinking_level = False
        if config is not None:
            raw_thinking = getattr(config, "thinking_level", DEFAULT_THINKING_LEVEL)
            if not isinstance(raw_thinking, str):
                has_explicit_thinking_level = True
            else:
                has_explicit_thinking_level = (
                    (raw_thinking or DEFAULT_THINKING_LEVEL).strip().lower() != "auto"
                )

        def _invoke() -> Any:
            nonlocal active_config
            try:
                return self._sdk_client.models.generate_content(
                    model=target_model,
                    contents=sdk_contents,
                    config=active_config,
                )
            except Exception as err:
                if (
                    not has_explicit_thinking_level
                    and isinstance(active_config, dict)
                    and "thinking_config" in active_config
                    and self.is_thinking_unsupported_error(err)
                ):
                    with self._cache_lock:
                        self._thinking_disabled_models.add(target_model)
                    active_config = {
                        k: v for k, v in active_config.items() if k != "thinking_config"
                    }
                    return self._sdk_client.models.generate_content(
                        model=target_model,
                        contents=sdk_contents,
                        config=active_config,
                    )
                raise

        sdk_response = self._execute_with_retry(
            _invoke,
            is_retryable=self.is_retryable_error,
            on_retry_warning=on_retry_warning,
            max_retries=max_retries,
            initial_delay=initial_delay,
            backoff_factor=backoff_factor,
        )
        llm_response = self._from_genai_response(sdk_response)
        self.token_tracker.record(llm_response, source=usage_source)
        return llm_response

    def count_tokens(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str | None = None,
        system_instruction: str | None = None,
    ) -> int | None:
        """
        指定された中立 ChatMessage 列および任意で system_instruction のトークン数を
        models.count_tokens API で計測して返します。
        API エラー時や非整数応答（モック環境等）の場合は例外を送出せず None を返します。
        """
        target_model = resolve_model_name(model) if model else self.model_name
        target_contents: list[Any] = self._to_genai_contents(messages)

        if system_instruction and system_instruction.strip():
            target_contents.insert(
                0,
                types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=system_instruction)],
                ),
            )
        if not target_contents:
            return 0

        try:
            response = self._sdk_client.models.count_tokens(
                model=target_model,
                contents=target_contents,
            )
        except Exception:
            return None

        total_tokens = getattr(response, "total_tokens", None)
        if (
            isinstance(total_tokens, int)
            and not isinstance(total_tokens, bool)
            and total_tokens >= 0
        ):
            return total_tokens
        return None

    def close(self) -> None:
        """内部の Google GenAI SDK クライアントをクローズします。"""
        self._sdk_client.close()


__all__ = [
    "DEFAULT_BACKOFF_FACTOR",
    "DEFAULT_INITIAL_BACKOFF",
    "DEFAULT_MAX_RETRIES",
    "GenAIClient",
    "LLMClient",
    "RETRYABLE_STATUS_CODES",
    "TokenUsageTracker",
]
