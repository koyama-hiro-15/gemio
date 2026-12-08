"""
google-genai SDK に依存しないテスト用フェイククライアント（FakeLLMClient）モジュール。
"""

from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

from gemio.core.llm_client import (
    DEFAULT_BACKOFF_FACTOR,
    DEFAULT_INITIAL_BACKOFF,
    DEFAULT_MAX_RETRIES,
    LLMClient,
    TokenUsageTracker,
)
from gemio.core.llm_types import ChatMessage, GenerationConfig, LLMResponse
from gemio.core.models import (
    DEFAULT_AI_MODEL_NAME,
    ModelInfo,
    get_fallback_model_catalog,
    resolve_model_name,
)

ResponseScriptItem = LLMResponse | Exception | type[Exception] | Callable[..., LLMResponse]


@dataclass(frozen=True)
class FakeGenerateCall:
    """FakeLLMClient.generate() の1回分の呼び出し記録。"""

    messages: tuple[ChatMessage, ...]
    config: GenerationConfig | None
    model: str
    usage_source: str


@dataclass(frozen=True)
class FakeCountTokensCall:
    """FakeLLMClient.count_tokens() の1回分の呼び出し記録。"""

    messages: tuple[ChatMessage, ...]
    model: str
    system_instruction: str | None


class FakeLLMClient(LLMClient):
    """
    テスト専用の軽量 LLMClient 実装。
    スクリプト応答キューの消費、呼び出し履歴のスナップショット記録、
    Thinking/モデルカタログ/トークン計測の決定的な制御を提供します。
    """

    def __init__(
        self,
        model_name: str = DEFAULT_AI_MODEL_NAME,
        api_key: str | None = None,
        token_tracker: TokenUsageTracker | None = None,
        *,
        provider: str = "gemini",
        responses: Sequence[ResponseScriptItem] | None = None,
        available_models: Sequence[ModelInfo] | None = None,
        initial_cached_models: Sequence[ModelInfo] | None = None,
        thinking_models: Iterable[str] | None = None,
        supports_thinking_default: bool = False,
        count_tokens_result: int | None | Callable[..., int | None] = None,
        raise_on_empty_queue: bool = False,
    ) -> None:
        self.init_api_key = api_key
        self._provider = provider
        self.model_name = resolve_model_name(model_name, provider=provider)
        self.token_tracker = token_tracker or TokenUsageTracker()

        self._responses: deque[ResponseScriptItem] = deque(responses or [])
        self._available_models: list[ModelInfo] = (
            list(available_models)
            if available_models is not None
            else get_fallback_model_catalog()
        )
        self._cached_model_list: list[ModelInfo] | None = (
            list(initial_cached_models)
            if initial_cached_models is not None
            else None
        )
        self._model_info_cache: dict[str, ModelInfo] = {
            m.model_id: m for m in (self._cached_model_list or [])
        }
        self._thinking_models: set[str] = {
            resolve_model_name(m) for m in (thinking_models or ())
        }
        self._supports_thinking_default = supports_thinking_default
        self._count_tokens_result = count_tokens_result
        self._raise_on_empty_queue = raise_on_empty_queue

        self.generate_calls: list[FakeGenerateCall] = []
        self.count_tokens_calls: list[FakeCountTokensCall] = []
        self.list_models_calls: int = 0
        self.closed: bool = False

    @property
    def provider_name(self) -> str:
        return "fake" if self._provider == "gemini" else self._provider

    def set_model(self, model_name: str) -> None:
        self.model_name = resolve_model_name(model_name, provider=self._provider)

    def queue_response(self, *items: ResponseScriptItem) -> None:
        """応答スクリプト（LLMResponse / 例外 / コールバック）を末尾に追加します。"""
        self._responses.extend(items)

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
        target_model = resolve_model_name(model) if model else self.model_name
        snapshot_msgs = tuple(messages)
        self.generate_calls.append(
            FakeGenerateCall(
                messages=snapshot_msgs,
                config=config,
                model=target_model,
                usage_source=usage_source,
            )
        )

        if not self._responses:
            if self._raise_on_empty_queue:
                raise AssertionError("FakeLLMClient response queue is empty.")
            resp = LLMResponse(text="")
        else:
            item = self._responses.popleft()
            if isinstance(item, type) and issubclass(item, Exception):
                raise item()
            if isinstance(item, Exception):
                raise item
            if callable(item):
                resp = item(snapshot_msgs, config, target_model)
            else:
                resp = item

        self.token_tracker.record(resp, source=usage_source)
        return resp

    def count_tokens(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str | None = None,
        system_instruction: str | None = None,
    ) -> int | None:
        target_model = resolve_model_name(model) if model else self.model_name
        snapshot_msgs = tuple(messages)
        self.count_tokens_calls.append(
            FakeCountTokensCall(
                messages=snapshot_msgs,
                model=target_model,
                system_instruction=system_instruction,
            )
        )
        if callable(self._count_tokens_result):
            return self._count_tokens_result(
                snapshot_msgs,
                model=target_model,
                system_instruction=system_instruction,
            )
        return self._count_tokens_result

    def list_available_models(self, *, force_refresh: bool = False) -> list[ModelInfo]:
        if not force_refresh and self._cached_model_list is not None:
            return list(self._cached_model_list)
        self.list_models_calls += 1
        self._cached_model_list = list(self._available_models)
        for info in self._cached_model_list:
            self._model_info_cache[info.model_id] = info
        return list(self._cached_model_list)

    def get_model_info(
        self,
        model: str | None = None,
        *,
        force_refresh: bool = False,
    ) -> ModelInfo | None:
        target_model = resolve_model_name(model) if model else self.model_name
        if not force_refresh and target_model in self._model_info_cache:
            return self._model_info_cache[target_model]
        for info in self._available_models:
            if info.model_id == target_model:
                self._model_info_cache[target_model] = info
                return info
        return None

    def get_cached_model_info(self, model: str | None = None) -> ModelInfo | None:
        target_model = resolve_model_name(model) if model else self.model_name
        return self._model_info_cache.get(target_model)

    def get_cached_models(self) -> list[ModelInfo] | None:
        if self._cached_model_list is None:
            return None
        return list(self._cached_model_list)

    def supports_thinking(self, model: str | None = None) -> bool:
        target_model = resolve_model_name(model) if model else self.model_name
        if target_model in self._thinking_models:
            return True
        info = self.get_cached_model_info(target_model)
        if info is not None:
            return info.supports_thinking
        return self._supports_thinking_default

    def close(self) -> None:
        self.closed = True

    @classmethod
    def make_factory(
        cls,
        *,
        created_clients: list["FakeLLMClient"] | None = None,
        **default_kwargs: Any,
    ) -> Callable[..., "FakeLLMClient"]:
        """
        GemioController の client_factory 注入テスト向けのファクトリ関数を生成します。
        """

        def _factory(
            *,
            model_name: str = DEFAULT_AI_MODEL_NAME,
            api_key: str | None = None,
            token_tracker: TokenUsageTracker | None = None,
        ) -> "FakeLLMClient":
            client = cls(
                model_name=model_name,
                api_key=api_key,
                token_tracker=token_tracker,
                **default_kwargs,
            )
            if created_clients is not None:
                created_clients.append(client)
            return client

        return _factory


__all__ = [
    "FakeCountTokensCall",
    "FakeGenerateCall",
    "FakeLLMClient",
]
