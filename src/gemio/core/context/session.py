"""
対話セッション状態（ChatSession）管理モジュール。

ChatHistory（ターン単位の対話履歴）を管理し、巻き戻し、コンテキスト要約圧縮、
コピー・再表示用エクスポート、およびAPIリクエスト送信用コンテンツ構築を提供します。
"""

from typing import Callable, Sequence

from gemio.core.context.compactor import CompactionResult, ContextCompactor
from gemio.core.context.history import ChatHistory, ChatTurn
from gemio.core.llm_client import LLMClient, TokenUsageTracker
from gemio.core.llm_types import ChatMessage


class ChatSession:
    """
    1つの対話セッションの状態（会話履歴）を保持・操作するクラス。
    """

    def __init__(
        self,
        history: ChatHistory | None = None,
    ) -> None:
        self.history: ChatHistory = history or ChatHistory()

    def rewind(self, steps: int = 1) -> list[ChatTurn]:
        """指定ターン数だけ対話履歴を安全に巻き戻し、取り消された ChatTurn リストを返します。"""
        return self.history.rewind(steps=steps)

    def compact(
        self,
        client: LLMClient,
        keep_recent_turns: int = 2,
        model: str | None = None,
        on_retry_warning: Callable[[str], None] | None = None,
    ) -> CompactionResult:
        """古い対話ターン群を構造化要約へ圧縮し、直近ターンのみを生履歴として保持します。"""
        compactor = ContextCompactor(client=client)
        return compactor.compact(
            self.history,
            keep_recent_turns=keep_recent_turns,
            model=model,
            on_retry_warning=on_retry_warning,
        )

    def export_context_markdown(
        self,
        start: int | None = None,
        end: int | None = None,
        *,
        last_n: int | None = None,
        include_summary: bool = True,
        include_thoughts: bool = False,
    ) -> str:
        """
        コンテキスト再表示やクリップボードコピー向けに、指定範囲の履歴（および必要に応じ要約）を
        整形済み Markdown テキストとして出力します。
        """
        selected_turns = self.history.get_turns(start=start, end=end, last_n=last_n)
        return self.history.format_turns_markdown(
            turns=selected_turns,
            include_summary=include_summary,
            include_thoughts=include_thoughts,
        )

    def build_request_contents(
        self,
        pending_contents: Sequence[ChatMessage] | None = None,
    ) -> list[ChatMessage]:
        """
        AIモデルへのAPIリクエスト送信用の ChatMessage リスト（スナップショット）を構築します。
        対話履歴本体（self.history）および pending_contents の元データは変更せずクリーンに保ちます。
        """
        contents = self.history.to_contents()
        if pending_contents:
            contents.extend(pending_contents)
        return contents

    def reset(
        self,
        token_tracker: TokenUsageTracker | None = None,
    ) -> dict[str, int]:
        """
        対話履歴（および指定時はトークン統計）をリセットし、リセット前の統計サマリを返します。
        """
        prev_context_tokens = token_tracker.last_prompt_tokens if token_tracker else 0
        prev_total_tokens = token_tracker.cumulative_total_tokens if token_tracker else 0

        cleared_messages = self.history.clear()
        if token_tracker is not None:
            token_tracker.reset()

        return {
            "cleared_messages": cleared_messages,
            "previous_context_tokens": prev_context_tokens,
            "previous_total_tokens": prev_total_tokens,
        }
