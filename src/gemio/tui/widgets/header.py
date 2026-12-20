"""
画面最上部に常駐し、セッション状態（モード・承認・モデル・トークン/資料数）を表示する StatusHeader ウィジェット。

モデル名（#hdr-model）と思考深度バッジ（#hdr-thinking）は #hdr-model-group 内で隣接配置し、
端末幅とモデル名の長さに応じてモデル名側だけを自動省略（auto ⇄ 1fr 切り替え）しつつ、
思考バッジの表示領域を確保するとともに、双方に "<モデル名>(<level>)" のホバーツールチップを備える。
"""

from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.css.query import NoMatches
from textual.widget import Widget
from textual.widgets import Static

from gemio.app.state import SessionSnapshot
from gemio.project import APPROVAL_MODE_EDIT, APPROVAL_MODE_TRUST
from gemio.tui.messages import HeaderBadgeClicked, HeaderBadgeTarget


def format_compact_tokens(count: int) -> str:
    """トークン数を 80 列画面でも収まりの良い短縮表記（例: 850, 14.2k, 1.2M）へ整形します。"""
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)


class _ClickableBadge(Static):
    """クリック時に指定ターゲットの HeaderBadgeClicked メッセージを送出するバッジウィジェット。"""

    def __init__(
        self,
        label: str,
        target: HeaderBadgeTarget,
        *,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(label, markup=False, id=id, classes=classes)
        self._target: HeaderBadgeTarget = target

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(HeaderBadgeClicked(self._target))


class StatusHeader(Widget):
    """Gemio TUI の上部常駐ステータスヘッダー。"""

    def __init__(
        self,
        snapshot: SessionSnapshot,
        *,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self._snapshot = snapshot
        # モデルグループ（#hdr-model-group）の伸縮切り替え判定に必要な表示文字列と状態
        self._model_label = ""
        self._thinking_label = ""
        self._thinking_visible = False

    @property
    def snapshot(self) -> SessionSnapshot:
        return self._snapshot

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield Static("", markup=False, id="hdr-project", classes="header-brand")
            yield Static("|", markup=False, classes="header-sep")
            yield _ClickableBadge(
                "",
                "sandbox",
                id="hdr-mode",
                classes="header-badge",
            )
            yield Static("|", markup=False, classes="header-sep")
            yield _ClickableBadge(
                "",
                "approval",
                id="hdr-approval",
                classes="header-badge",
            )
            yield Static("|", markup=False, classes="header-sep")
            with Horizontal(id="hdr-model-group"):
                yield _ClickableBadge(
                    "",
                    "model",
                    id="hdr-model",
                    classes="header-badge badge-model",
                )
                yield _ClickableBadge(
                    "",
                    "thinking",
                    id="hdr-thinking",
                    classes="header-badge badge-model",
                )
            yield Static("|", markup=False, classes="header-sep")
            yield _ClickableBadge(
                "",
                "tokens",
                id="hdr-tokens",
                classes="header-badge",
            )

    def on_mount(self) -> None:
        self._apply_snapshot(self._snapshot)
        # 初回レイアウト完了後に実利用幅でモデルグループの伸縮判定を再反映する
        self.call_after_refresh(self._sync_model_group_layout)

    def on_resize(self, event: events.Resize) -> None:
        """端末やヘッダーのリサイズ時にモデルグループの自動伸縮切り替えを再判定する。"""
        self._sync_model_group_layout()

    def update_snapshot(self, snapshot: SessionSnapshot) -> None:
        """最新の SessionSnapshot を受け取り、各バッジの表示内容と警告色を即時更新します。"""
        self._snapshot = snapshot
        if self.is_mounted:
            self._apply_snapshot(snapshot)

    def _apply_snapshot(self, snap: SessionSnapshot) -> None:
        proj_w = self.query_one("#hdr-project", Static)
        mode_w = self.query_one("#hdr-mode", _ClickableBadge)
        appr_w = self.query_one("#hdr-approval", _ClickableBadge)
        model_w = self.query_one("#hdr-model", _ClickableBadge)
        thinking_w = self.query_one("#hdr-thinking", _ClickableBadge)
        tok_w = self.query_one("#hdr-tokens", _ClickableBadge)

        proj_w.update(f"[Gemio] {snap.project_name}")

        mode_w.update(snap.mode_badge_text)
        mode_w.set_class(not snap.is_dev_mode, "badge-mode-std")
        mode_w.set_class(snap.is_dev_mode, "badge-mode-dev")

        appr_w.update(snap.approval_badge_text)
        appr_w.set_class(
            snap.approval_mode not in {APPROVAL_MODE_EDIT, APPROVAL_MODE_TRUST},
            "badge-approval-normal",
        )
        appr_w.set_class(
            snap.approval_mode == APPROVAL_MODE_EDIT,
            "badge-approval-edit",
        )
        appr_w.set_class(
            snap.approval_mode == APPROVAL_MODE_TRUST,
            "badge-approval-trust",
        )

        # モデル名バッジはモデル名のみを表示し、思考深度は独立バッジ (#hdr-thinking) に分離する。
        # auto 時もクリックして ThinkingSelectModal を開けるよう (auto) として常時表示し、控えめな配色で区別する。
        model_w.update(snap.current_model)
        self._model_label = snap.current_model
        show_thinking = bool(snap.thinking_level)
        self._thinking_visible = show_thinking
        if show_thinking:
            thinking_label = f"({snap.thinking_level})"
            thinking_w.update(thinking_label)
            self._thinking_label = thinking_label
        thinking_w.set_class(snap.thinking_level == "auto", "badge-thinking-auto")
        thinking_w.display = show_thinking

        # ホバーツールチップは双方とも "<モデル名>(<level>)" を常時設定する（auto 時も (<level>) 含む）
        tooltip = f"{snap.current_model}({snap.thinking_level})"
        model_w.tooltip = tooltip
        thinking_w.tooltip = tooltip

        ctx_str = format_compact_tokens(snap.context_tokens)
        tok_text = f"Ctx:{ctx_str} M:{snap.materials_count}"
        if snap.active_skills:
            tok_text += f" S:{len(snap.active_skills)}"
        tok_w.update(tok_text)

        health = snap.context_health
        tok_w.set_class(health == "normal", "badge-ctx-normal")
        tok_w.set_class(health == "warning", "badge-ctx-warning")
        tok_w.set_class(health == "danger", "badge-ctx-danger")

        self._sync_model_group_layout()
        # 他バッジ（#hdr-tokens / #hdr-approval 等）の幅変化に伴う再レイアウト後にも
        # 最新の #hdr-model-group 利用可能幅で伸縮判定を再反映する
        self.call_after_refresh(self._sync_model_group_layout)

    def _sync_model_group_layout(self) -> None:
        """
        #hdr-model-group の利用可能幅と「モデル名＋思考バッジの必要幅」を比較して伸縮表示を切り替えます。

        * 収まる場合（ワイド端末・短いモデル名）: `#hdr-model` は `width: auto` のまま
          モデル名の直後に `(level)` を隙間なく隣接表示します。
        * 収まらない場合（80 列端末・長いモデル名）: `#hdr-model` に `hdr-model-shrink`
          クラス（`width: 1fr`）を付与してグループ内の残余幅のみを占有させ、思考バッジ
          （`width: auto`）の表示領域を確保したうえでモデル名側だけを `...` で省略します。

        パディングはモデル名側が左 1 文字、思考バッジ表示時はモデル名右 0・思考バッジ左右 1
        とし、モデル名と `(level)` の間にちょうど半角スペース 1 文字分の隙間を作ります。
        """
        if not self.is_mounted:
            return
        try:
            group_w = self.query_one("#hdr-model-group", Horizontal)
            model_w = self.query_one("#hdr-model", _ClickableBadge)
        except NoMatches:
            return

        required = len(self._model_label) + 1 + (
            (1 + len(self._thinking_label) + 1) if self._thinking_visible else 1
        )
        model_w.set_class(required > group_w.region.width, "hdr-model-shrink")
        group_w.set_class(self._thinking_visible, "hdr-thinking-visible")


__all__ = [
    "StatusHeader",
    "format_compact_tokens",
]
