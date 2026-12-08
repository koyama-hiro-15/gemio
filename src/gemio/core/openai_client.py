"""
OpenAI Chat Completions API（および互換サーバー）通信クライアント実装モジュール。

プロジェクト内で唯一 `openai` SDK へ直接依存する境界モジュールです。
中立 LLMClient 契約および ChatMessage / GenerationConfig / LLMResponse と
OpenAI Chat Completions API リクエスト・レスポンス間の変換を担当します。
"""

import json
import os
from typing import Any, Callable, Sequence

import openai

from gemio.core.llm_client import (
    DEFAULT_BACKOFF_FACTOR,
    DEFAULT_INITIAL_BACKOFF,
    DEFAULT_MAX_RETRIES,
    LLMClient,
    RETRYABLE_STATUS_CODES,
    TokenUsageTracker,
)
from gemio.core.llm_types import (
    ChatMessage,
    GenerationConfig,
    LLMResponse,
    TokenUsage,
    ToolCall,
)
from gemio.core.models import ModelInfo
from gemio.core.tools.schema import callables_to_openai_tools

DEFAULT_OPENAI_TIMEOUT = 120.0
DEFAULT_DUMMY_OPENAI_API_KEY = "not-needed"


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
        token_tracker: TokenUsageTracker | None = None,
        timeout: float = DEFAULT_OPENAI_TIMEOUT,
    ) -> None:
        clean_model = (model_name or "").strip()
        if not clean_model:
            raise ValueError("OpenAI 互換クライアントでは model_name の指定が必須です。")

        effective_api_key = (
            (api_key or "").strip()
            or os.environ.get("OPENAI_API_KEY", "").strip()
            or DEFAULT_DUMMY_OPENAI_API_KEY
        )
        effective_base_url = (
            (base_url or "").strip()
            or os.environ.get("OPENAI_BASE_URL", "").strip()
            or None
        )

        self.model_name = clean_model
        self.base_url = effective_base_url
        self.token_tracker = token_tracker or TokenUsageTracker()

        # リトライ制御と警告ログ通知を LLMClient._execute_with_retry() へ一本化するため max_retries=0 とする
        self._sdk_client = openai.OpenAI(
            api_key=effective_api_key,
            base_url=effective_base_url,
            timeout=timeout,
            max_retries=0,
        )

    @property
    def provider_name(self) -> str:
        """プロバイダ識別子 'openai' を返します。"""
        return "openai"

    def set_model(self, model_name: str) -> None:
        """使用するAIモデルを変更します（Gemini エイリアスは適用しません）。"""
        clean_model = (model_name or "").strip()
        if not clean_model:
            raise ValueError("モデル名 (model_name) を空にすることはできません。")
        self.model_name = clean_model

    def get_cached_model_info(self, model: str | None = None) -> ModelInfo | None:
        """MVP ではモデル詳細スペックの取得・キャッシュを行わないため None を返します。"""
        return None

    def get_cached_models(self) -> list[ModelInfo] | None:
        """現在選択中モデルのみの最小リストを返します。"""
        return [
            ModelInfo(
                model_id=self.model_name,
                description="OpenAI 互換モデル",
                is_dynamic=False,
            )
        ]

    def get_model_info(
        self,
        model: str | None = None,
        *,
        force_refresh: bool = False,
    ) -> ModelInfo | None:
        """MVP では動的モデル詳細取得を行わないため None を返します。"""
        return None

    def list_available_models(self, *, force_refresh: bool = False) -> list[ModelInfo]:
        """MVP では GET /models を行わず、現在選択中モデルの 1 件リストのみ返します。"""
        return [
            ModelInfo(
                model_id=self.model_name,
                description="OpenAI 互換モデル",
                is_dynamic=False,
            )
        ]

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
                payload.append(
                    {
                        "role": "user",
                        "content": msg.text,
                    }
                )
            elif msg.role == "assistant":
                if msg.tool_calls:
                    tool_calls_list = [
                        {
                            "id": tc.id or f"call_{idx}",
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(
                                    tc.arguments, ensure_ascii=False
                                ),
                            },
                        }
                        for idx, tc in enumerate(msg.tool_calls)
                    ]
                    payload.append(
                        {
                            "role": "assistant",
                            "content": msg.text or None,
                            "tool_calls": tool_calls_list,
                        }
                    )
                else:
                    payload.append(
                        {
                            "role": "assistant",
                            "content": msg.text,
                        }
                    )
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

        if config.temperature is not None:
            kwargs["temperature"] = config.temperature
        if config.max_output_tokens is not None:
            kwargs["max_tokens"] = config.max_output_tokens
        if config.response_mime_type == "application/json":
            kwargs["response_format"] = {"type": "json_object"}
        if config.tools:
            kwargs["tools"] = callables_to_openai_tools(config.tools)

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

        tool_calls_list: list[ToolCall] = []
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

        tool_calls = tuple(tool_calls_list)
        thoughts = tuple(thoughts_list)
        assistant_msg = ChatMessage.assistant(
            text=text,
            tool_calls=tool_calls,
            thoughts=thoughts,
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
    "DEFAULT_OPENAI_TIMEOUT",
    "OpenAICompatClient",
]
