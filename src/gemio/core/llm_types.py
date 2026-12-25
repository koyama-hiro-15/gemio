"""
プロバイダ非依存の中立 LLM ドメイン型定義モジュール。
外部SDK（google-genai, openai 等）やUIライブラリに一切依存しない不変データ構造を提供します。
"""

import math
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Literal, Sequence

from gemio.core.models import DEFAULT_THINKING_LEVEL

MessageRole = Literal["user", "assistant", "tool"]

#: プロバイダ中立の推論サンプリング・生成パラメータ名（7 項目）。
SAMPLING_PARAM_FIELDS: frozenset[str] = frozenset(
    {
        "temperature",
        "top_p",
        "top_k",
        "max_output_tokens",
        "presence_penalty",
        "frequency_penalty",
        "seed",
    }
)

#: 実数（int | float）で指定し float へ正規化するパラメータの許容範囲 (下限, 上限)。
_FLOAT_SAMPLING_RANGES: dict[str, tuple[float, float]] = {
    "temperature": (0.0, 2.0),
    "top_p": (0.0, 1.0),
    "presence_penalty": (-2.0, 2.0),
    "frequency_penalty": (-2.0, 2.0),
}

#: 純粋な int のみ許可するパラメータの下限値（範囲制限のない `seed` は含まない）。
_INT_SAMPLING_MIN_VALUES: dict[str, int] = {
    "top_k": 1,
    "max_output_tokens": 1,
}


def _validate_sampling_value(name: str, value: Any) -> Any:
    """
    単一のサンプリングパラメータ値を厳格に検証し、正規化後の値を返します。

    - `None` は「未指定」としてそのまま返します。
    - `bool` は全項目で明示的に拒否します（Python では `int` のサブクラスのため）。
    - 実数系パラメータは `int | float` を許可し、`math.isfinite()` 検証と範囲検証のうえ
      `float` へ正規化します。
    - 整数系パラメータは純粋な `int` のみ許可します（`float` は拒否）。

    Raises:
        ValueError: 型不正・非有限値・範囲外の場合。
    """
    if value is None:
        return None

    if isinstance(value, bool):
        raise ValueError(
            f"{name} に bool は指定できません（数値を指定してください）: {value!r}"
        )

    if name in _FLOAT_SAMPLING_RANGES:
        lower, upper = _FLOAT_SAMPLING_RANGES[name]
        if not isinstance(value, (int, float)):
            raise ValueError(
                f"{name} は int または float で指定してください: {value!r}"
            )
        float_value = float(value)
        if not math.isfinite(float_value):
            raise ValueError(
                f"{name} には NaN / inf を指定できません: {value!r}"
            )
        if not (lower <= float_value <= upper):
            raise ValueError(
                f"{name} は {lower} 以上 {upper} 以下で指定してください: {value!r}"
            )
        return float_value

    if not isinstance(value, int):
        raise ValueError(f"{name} は整数 (int) で指定してください: {value!r}")

    min_value = _INT_SAMPLING_MIN_VALUES.get(name)
    if min_value is not None and value < min_value:
        raise ValueError(
            f"{name} は {min_value} 以上で指定してください: {value!r}"
        )
    return value


def validate_sampling_values(
    *,
    temperature: Any = None,
    top_p: Any = None,
    top_k: Any = None,
    max_output_tokens: Any = None,
    presence_penalty: Any = None,
    frequency_penalty: Any = None,
    seed: Any = None,
) -> dict[str, Any]:
    """
    7 種のサンプリングパラメータを一括で厳格検証し、正規化後の値辞書を返します。

    未指定（`None`）の項目は `None` のまま返します。

    Returns:
        パラメータ名をキー、正規化後の値（または `None`）を値とする辞書。

    Raises:
        ValueError: いずれかの項目が型・範囲の検証に違反した場合。
    """
    raw_values: dict[str, Any] = {
        "temperature": temperature,
        "top_p": top_p,
        "top_k": top_k,
        "max_output_tokens": max_output_tokens,
        "presence_penalty": presence_penalty,
        "frequency_penalty": frequency_penalty,
        "seed": seed,
    }
    return {
        name: _validate_sampling_value(name, value)
        for name, value in raw_values.items()
    }


@dataclass(frozen=True)
class SamplingConfig:
    """
    プロバイダ中立の推論サンプリング・生成パラメータ設定を表す不変データクラス。

    全フィールドの既定値は `None`（未指定）であり、未指定の項目は API リクエストへ
    キー自体を送信せずモデル／サーバー側の既定動作に委ねます。
    """

    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    max_output_tokens: int | None = None
    presence_penalty: float | None = None
    frequency_penalty: float | None = None
    seed: int | None = None

    def __post_init__(self) -> None:
        normalized = validate_sampling_values(
            temperature=self.temperature,
            top_p=self.top_p,
            top_k=self.top_k,
            max_output_tokens=self.max_output_tokens,
            presence_penalty=self.presence_penalty,
            frequency_penalty=self.frequency_penalty,
            seed=self.seed,
        )
        for name, value in normalized.items():
            object.__setattr__(self, name, value)

    @property
    def is_empty(self) -> bool:
        """全フィールドが未指定（None）であれば True を返します。"""
        return all(getattr(self, name) is None for name in SAMPLING_PARAM_FIELDS)

    def merge_with(self, override: "SamplingConfig | None") -> "SamplingConfig":
        """
        `override` 側で非 None のフィールドのみを上書きした新しい SamplingConfig を返します。

        Args:
            override: 上書き用の設定（`None` の場合は全フィールド未指定として扱います）。

        Returns:
            マージ結果を表す新しい SamplingConfig。
        """
        merged: dict[str, Any] = {}
        for name in SAMPLING_PARAM_FIELDS:
            override_value = (
                getattr(override, name) if override is not None else None
            )
            merged[name] = (
                override_value
                if override_value is not None
                else getattr(self, name)
            )
        return SamplingConfig(**merged)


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


#: display_name が空だった場合に MIME タイプから補完する既定ファイル名。
_DEFAULT_ATTACHMENT_DISPLAY_NAMES: dict[str, str] = {
    "image/png": "attachment.png",
    "image/jpeg": "attachment.jpg",
    "image/webp": "attachment.webp",
    "image/gif": "attachment.gif",
    "application/pdf": "attachment.pdf",
}


def _normalize_display_name(raw_name: Any, mime_type: str) -> str:
    """
    表示用ファイル名からパス区切り（`/`・`\\`）やディレクトリ構造を除去し、
    basename のみを返します。空になった場合は MIME タイプに応じた既定名を補完します。
    """
    candidate = raw_name if isinstance(raw_name, str) else ""
    candidate = candidate.replace("\\", "/").replace("\x00", "")
    candidate = candidate.rsplit("/", 1)[-1].strip()
    if candidate in ("", ".", ".."):
        return _DEFAULT_ATTACHMENT_DISPLAY_NAMES.get(mime_type, "attachment.bin")
    return candidate


def _format_byte_size(num_bytes: int) -> str:
    """バイト数を人間可読なサイズ表記（例: '512B', '128KB', '2.4MB'）へ整形します。"""
    size = max(0, int(num_bytes))
    if size < 1024:
        return f"{size}B"
    value = float(size)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024.0 or unit == "TB":
            rounded = round(value, 1)
            if rounded == int(rounded):
                return f"{int(rounded)}{unit}"
            return f"{rounded:.1f}{unit}"
    return f"{size}B"


@dataclass(frozen=True)
class MediaAttachment:
    """
    プロバイダ中立のバイナリメディア添付を表す不変データクラス。

    ローカル物理パスは一切保持せず、表示用のファイル名（basename）のみを保持します。
    将来の Computer Use / CV ツール等からも再利用できる汎用型として定義しています。
    """

    mime_type: str
    data: bytes
    display_name: str
    width: int | None = None
    height: int | None = None
    is_animated: bool = False

    def __post_init__(self) -> None:
        raw_mime = self.mime_type if isinstance(self.mime_type, str) else ""
        normalized_mime = raw_mime.strip().lower()
        if not normalized_mime:
            raise ValueError("MediaAttachment の mime_type は空にできません。")
        object.__setattr__(self, "mime_type", normalized_mime)

        if not isinstance(self.data, bytes):
            raise ValueError("MediaAttachment の data は bytes 型で指定してください。")
        if len(self.data) == 0:
            raise ValueError("MediaAttachment の data は空にできません。")

        normalized_name = _normalize_display_name(self.display_name, normalized_mime)
        object.__setattr__(self, "display_name", normalized_name)
        object.__setattr__(self, "is_animated", bool(self.is_animated))

    @property
    def size_bytes(self) -> int:
        """添付バイナリのサイズ（バイト数）を返します。"""
        return len(self.data)

    @property
    def is_image(self) -> bool:
        """画像添付（`image/*`）であれば True を返します。"""
        return self.mime_type.startswith("image/")

    @property
    def is_pdf(self) -> bool:
        """PDF 添付（`application/pdf`）であれば True を返します。"""
        return self.mime_type == "application/pdf"

    def format_size(self) -> str:
        """人間可読なサイズ表記（例: '512B', '128KB', '2.4MB'）を返します。"""
        return _format_byte_size(self.size_bytes)

    def format_metadata(self) -> str:
        """MIME・サイズ・解像度をまとめたメタデータ要約文字列を返します。"""
        parts: list[str] = [self.mime_type, self.format_size()]
        if self.width is not None and self.height is not None:
            parts.append(f"{self.width}×{self.height}")
        return ", ".join(parts)

    def to_compaction_note(self) -> str:
        """`/compact` 要約用のテキスト注記（例: '[添付: screen.png (image/png, 128KB, 1280×720)]'）を返します。"""
        return f"[添付: {self.display_name} ({self.format_metadata()})]"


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
    attachments: tuple[MediaAttachment, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "tool_calls", tuple(self.tool_calls))
        object.__setattr__(self, "tool_results", tuple(self.tool_results))
        object.__setattr__(self, "thoughts", tuple(self.thoughts))
        object.__setattr__(self, "attachments", tuple(self.attachments))

    @property
    def total_attachment_bytes(self) -> int:
        """このメッセージに含まれる添付バイナリの合計バイト数を返します。"""
        return sum(att.size_bytes for att in self.attachments)

    @classmethod
    def user(
        cls,
        text: str = "",
        *,
        attachments: Sequence[MediaAttachment] = (),
    ) -> "ChatMessage":
        """ユーザー発話メッセージ（テキストおよび/または添付）を構築します。"""
        return cls(role="user", text=text, attachments=tuple(attachments))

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
    """
    プロバイダ中立のテキスト生成・ツール利用・Thinking 設定を表すデータクラス。

    サンプリング系 7 フィールド（`temperature`, `top_p`, `top_k`, `max_output_tokens`,
    `presence_penalty`, `frequency_penalty`, `seed`）は既定値 `None`（未指定）であり、
    未指定の項目は API リクエストへキー自体を送信しません。
    """

    system_instruction: str = ""
    tools: tuple[Callable[..., Any], ...] = ()
    temperature: float | None = None
    response_mime_type: str | None = "text/plain"
    include_thoughts: bool = False
    thinking_level: str = DEFAULT_THINKING_LEVEL
    disable_automatic_function_calling: bool = True
    max_output_tokens: int | None = None
    top_p: float | None = None
    top_k: int | None = None
    presence_penalty: float | None = None
    frequency_penalty: float | None = None
    seed: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "tools", tuple(self.tools))
        # ライブラリ直接利用時の不正値混入を防ぐため、サンプリング 7 項目も厳格検証する
        normalized = validate_sampling_values(
            temperature=self.temperature,
            top_p=self.top_p,
            top_k=self.top_k,
            max_output_tokens=self.max_output_tokens,
            presence_penalty=self.presence_penalty,
            frequency_penalty=self.frequency_penalty,
            seed=self.seed,
        )
        for name, value in normalized.items():
            object.__setattr__(self, name, value)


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
    "MediaAttachment",
    "MessageRole",
    "SAMPLING_PARAM_FIELDS",
    "SamplingConfig",
    "TokenUsage",
    "ToolCall",
    "ToolResult",
    "validate_sampling_values",
]
