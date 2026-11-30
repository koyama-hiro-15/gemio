"""
対話ターン群を縦方向に積み上げ、スマートオートスクロールを提供する ChatTimeline ウィジェット、
およびコンテキスト圧縮（/compact）要約表示用の SummaryCard ウィジェット。
"""

from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widget import Widget
from textual.widgets import Button, Collapsible, Markdown, Static

from gemio.app.state import SessionSnapshot
from gemio.core.models import get_now_time_text
from gemio.tui.messages import CopyTextRequested
from gemio.tui.widgets.turn import TurnWidget
from gemio.tui.widgets.welcome import WelcomeBanner


class SummaryCard(Widget):
    """
    コンテキスト圧縮（/compact）実行後の引き継ぎ要約を表示する折りたたみカードウィジェット。
    初期状態は折りたたみ（collapsed=True）とし、展開時に Markdown 本文を遅延レンダリングします。
    """

    def __init__(
        self,
        summary_markdown: str,
        *,
        summarized_turns: int = 0,
        retained_turns: int = 0,
        timestamp: str = "",
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self.summary_markdown: str = summary_markdown
        self.summarized_turns: int = max(0, int(summarized_turns))
        self.retained_turns: int = max(0, int(retained_turns))
        self.timestamp: str = timestamp or get_now_time_text()
        self._markdown_loaded: bool = False

    def compose(self) -> ComposeResult:
        if self.summarized_turns > 0:
            header_title = (
                f"Context Summary ({self.summarized_turns}ターン要約"
                f" / 直近{self.retained_turns}ターン保持)"
            )
        else:
            header_title = "Context Summary (圧縮済み履歴の引き継ぎ要約)"

        with Horizontal(classes="card-header-row"):
            yield Static(
                header_title,
                markup=False,
                classes="card-role-summary",
            )
            if self.timestamp:
                yield Static(
                    self.timestamp,
                    markup=False,
                    classes="card-timestamp",
                )
            yield Button("Copy", classes="copy-btn", compact=True)

        char_count = len(self.summary_markdown)
        with Collapsible(
            title=f"要約内容を表示 ({char_count:,}文字)",
            collapsed=True,
            collapsed_symbol="▸",
            expanded_symbol="▾",
        ):
            yield Markdown("", open_links=False, classes="summary-markdown")

    def on_collapsible_expanded(self, event: Collapsible.Expanded) -> None:
        if not self._markdown_loaded:
            self._markdown_loaded = True
            md_widget = self.query_one(".summary-markdown", Markdown)
            md_widget.update(self.summary_markdown)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self.summary_markdown:
            self.post_message(
                CopyTextRequested(self.summary_markdown, label="圧縮サマリ")
            )


class ChatTimeline(VerticalScroll):
    """
    独立スクロール可能なメイン対話タイムライン。
    ユーザーが上方向へスクロールして過去ログを閲覧している最中は自動スクロールを抑止します。
    """

    can_focus = True

    def __init__(
        self,
        initial_snapshot: SessionSnapshot,
        *,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self._initial_snapshot = initial_snapshot

    def compose(self):
        yield WelcomeBanner(self._initial_snapshot)

    def is_near_bottom(self, threshold: float = 3.0) -> bool:
        """現在のスクロール位置が最下部付近にあるかどうかを判定します。"""
        if self.max_scroll_y <= 0:
            return True
        return (self.max_scroll_y - self.scroll_y) <= threshold

    def mount_entry(self, widget: Widget, *, force_scroll: bool = False) -> None:
        """タイムライン末尾にウィジェットを追加し、必要に応じて最下部へ追従スクロールします。"""
        should_follow = force_scroll or self.is_near_bottom()
        self.mount(widget)
        if should_follow:
            self.call_after_refresh(self.scroll_end, animate=False)

    def follow_if_near_bottom(self) -> None:
        """最下部付近を表示中の場合のみ、コンテンツ伸長に合わせて末尾へ追従します。"""
        if self.is_near_bottom():
            self.call_after_refresh(self.scroll_end, animate=False)

    def append_summary_card(
        self,
        summary_markdown: str,
        *,
        summarized_turns: int = 0,
        retained_turns: int = 0,
    ) -> SummaryCard:
        """
        コンテキスト圧縮（/compact）実行後の引き継ぎ要約カードをタイムラインに挿入します。
        残された直近ターンがある場合は要約済みターンと保持ターンの境界（先頭保持ターンの直前）に挿入し、
        スクロール位置は移動しません。
        """
        card = SummaryCard(
            summary_markdown,
            summarized_turns=summarized_turns,
            retained_turns=retained_turns,
        )
        turn_widgets = list(self.query(TurnWidget))
        if retained_turns > 0 and len(turn_widgets) >= retained_turns:
            target_turn = turn_widgets[-retained_turns]
            self.mount(card, before=target_turn)
        else:
            self.mount(card)
        return card

    def remove_last_turns(self, count: int = 1) -> int:
        """
        末尾から指定数の TurnWidget を DOM から除去し、実際に削除した個数を返します（/rewind 連動）。
        """
        if count <= 0:
            return 0
        turn_widgets = list(self.query(TurnWidget))
        targets = turn_widgets[-count:]
        for w in targets:
            w.remove()
        return len(targets)

    def reset_timeline(self, snapshot: SessionSnapshot) -> None:
        """WelcomeBanner 以外の全対話ウィジェットを除去し、WelcomeBanner を最新状態へ更新します。"""
        welcome_list = list(self.query(WelcomeBanner))
        for child in list(self.children):
            if not isinstance(child, WelcomeBanner):
                child.remove()

        if welcome_list:
            welcome_list[0].update_snapshot(snapshot)
        else:
            self.mount(WelcomeBanner(snapshot))
        self.call_after_refresh(self.scroll_home, animate=False)


__all__ = [
    "ChatTimeline",
    "SummaryCard",
]
