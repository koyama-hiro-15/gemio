"""
プロバイダ非依存の中立 LLM ドメイン型定義モジュール。
外部SDK（google-genai, openai 等）やUIライブラリに一切依存しない不変データ構造を提供します。
"""

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Literal, Sequence

from gemio.core.models import DEFAULT_THINKING_LEVEL

MessageRole = Literal["user", "assistant", "tool"]


@dataclass(frozen=True)
class ToolCall:
    """AIモデルから要求された単一のツール（関数）呼び出しを表すデータクラス。"""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    id: str = ""
    parse_error: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "arguments", dict(self.arguments or {}))


@dataclass(frozen=True)
class ToolResult:
    """ローカルで実行したツール（関数）の戻り値を表すデータクラス。"""

    name: str
    result: Any = None
    call_id: str = ""


@dataclass(frozen=True)
class ChatMessage:
    """
    プロバイダ中立の対話メッセージを表す不変データクラス。

    `provider_name` / `provider_payload` は、Gemini Thinking モデルの `thought_signature` など
    プロバイダ固有の応答パートメタデータを同一プロバイダとの往復時に無損失で復元するための不透明領域です。
    """

    role: MessageRole
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_results: tuple[ToolResult, ...] = ()
    thoughts: tuple[str, ...] = ()
    provider_name: str | None = None
    provider_payload: Any = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "tool_calls", tuple(self.tool_calls))
        object.__setattr__(self, "tool_results", tuple(self.tool_results))
        object.__setattr__(self, "thoughts", tuple(self.thoughts))

    @classmethod
    def user(cls, text: str) -> "ChatMessage":
        """ユーザー発話メッセージを構築します。"""
        return cls(role="user", text=text)

    @classmethod
    def assistant(
        cls,
        text: str = "",
        *,
        tool_calls: Sequence[ToolCall] = (),
        thoughts: Sequence[str] = (),
        provider_name: str | None = None,
        provider_payload: Any = None,
    ) -> "ChatMessage":
        """アシスタント発話（テキストおよび/またはツール呼び出し要求）メッセージを構築します。"""
        return cls(
            role="assistant",
            text=text,
            tool_calls=tuple(tool_calls),
            thoughts=tuple(thoughts),
            provider_name=provider_name,
            provider_payload=provider_payload,
        )

    @classmethod
    def tool_result(
        cls,
        name: str,
        result: Any,
        *,
        call_id: str = "",
    ) -> "ChatMessage":
        """単一のツール実行結果メッセージを構築します。"""
        return cls(
            role="tool",
            tool_results=(ToolResult(name=name, result=result, call_id=call_id),),
        )

    @classmethod
    def from_tool_results(cls, results: Sequence[ToolResult]) -> "ChatMessage":
        """複数のツール実行結果をまとめたメッセージを構築します。"""
        return cls(role="tool", tool_results=tuple(results))

    def with_text(self, new_text: str) -> "ChatMessage":
        """
        テキストを差し替えた新しい ChatMessage を返します。
        テキスト変更に伴い内容との不整合を防ぐため、プロバイダ固有ペイロードはクリアされます。
        """
        return replace(
            self,
            text=new_text,
            provider_name=None,
            provider_payload=None,
        )


@dataclass(frozen=True)
class GenerationConfig:
    """プロバイダ中立のテキスト生成・ツール利用・Thinking 設定を表すデータクラス。"""

    system_instruction: str = ""
    tools: tuple[Callable[..., Any], ...] = ()
    temperature: float | None = 0.0
    response_mime_type: str | None = "text/plain"
    include_thoughts: bool = False
    thinking_level: str = DEFAULT_THINKING_LEVEL
    disable_automatic_function_calling: bool = True
    max_output_tokens: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "tools", tuple(self.tools))


@dataclass(frozen=True)
class TokenUsage:
    """プロバイダ中立のトークン使用量を表す不変データクラス。"""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    thoughts_tokens: int = 0
    cached_tokens: int = 0
    tool_use_tokens: int = 0
    total_tokens: int = 0


@dataclass(frozen=True)
class LLMResponse:
    """LLM クライアントの `generate()` 呼び出し結果を表す不変データクラス。"""

    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    thoughts: tuple[str, ...] = ()
    usage: TokenUsage | None = None
    assistant_message: ChatMessage | None = None
    raw_response: Any = None

    def __post_init__(self) -> None:
        normalized_calls = tuple(self.tool_calls)
        normalized_thoughts = tuple(self.thoughts)
        object.__setattr__(self, "tool_calls", normalized_calls)
        object.__setattr__(self, "thoughts", normalized_thoughts)
        if self.assistant_message is None:
            object.__setattr__(
                self,
                "assistant_message",
                ChatMessage.assistant(
                    text=self.text,
                    tool_calls=normalized_calls,
                    thoughts=normalized_thoughts,
                ),
            )

    @property
    def has_tool_calls(self) -> bool:
        """ツール呼び出し要求が含まれているかどうかを返します。"""
        return bool(self.tool_calls)


__all__ = [
    "ChatMessage",
    "GenerationConfig",
    "LLMResponse",
    "MessageRole",
    "TokenUsage",
    "ToolCall",
    "ToolResult",
]
