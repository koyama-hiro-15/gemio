"""
画面下部の実行状態バー（ActivityBar）、送信前添付バー（AttachmentBar）、
および自動伸縮マルチライン入力欄（PromptComposer）。
"""

from collections.abc import Callable, Sequence
import time

from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Button, Static, TextArea

from gemio.app.state import StagedAttachment
from gemio.core.llm_types import MediaAttachment
from gemio.core.media import MAX_REQUEST_ATTACHMENTS_BYTES, format_byte_size
from gemio.tui.messages import (
    AttachmentPreviewRequested,
    AttachmentRemoveRequested,
    AttachmentsClearRequested,
    CancelTurnRequested,
    PromptSubmitted,
)
from gemio.tui.widgets.text_area import SafeTextArea

_SPINNER_FRAMES = ("|", "/", "-", "\\")
_IDLE_GUIDE_TEXT = (
    "Ready — Ctrl+J: 送信 | Enter: 改行 | F7→BS: 全消去 | F4: 入力欄 | PageUp/Down: スクロール"
)
# PromptTextArea は border: tall により上下2行の枠を消費するため、
# height=3 が内寸1行、height=8 が内寸6行に対応する。
COMPOSER_BORDER_HEIGHT = 2
MIN_COMPOSER_LINES = 3
MAX_COMPOSER_LINES = 8

#: 添付チップ・バッジの表示ラベル最大文字数（80 列端末での見切れ防止）。
MAX_ATTACHMENT_LABEL_CHARS = 64


def attachment_kind_tag(media: MediaAttachment) -> str:
    """添付の種別を Nerd Fonts 非依存の互換タグ（`[IMG]` / `[PDF]` / `[FILE]`）で返します。"""
    if media.is_pdf:
        return "[PDF]"
    if media.is_image:
        return "[IMG]"
    return "[FILE]"


def format_attachment_chip_label(media: MediaAttachment) -> str:
    """
    添付チップ／バッジ表示用のプレーンテキストラベルを生成します。

    例: `[IMG] screen.png (128KB, 1280×720)`、`[PDF] spec.pdf (1.2MB)`
    呼び出し側は必ず `markup=False` または `Content(...)` で描画してください。
    """
    meta_parts: list[str] = [media.format_size()]
    if media.width is not None and media.height is not None:
        meta_parts.append(f"{media.width}×{media.height}")
    meta = ", ".join(meta_parts)
    anim_suffix = " [アニメ]" if media.is_animated else ""
    return f"{attachment_kind_tag(media)} {media.display_name} ({meta}){anim_suffix}"


def truncate_attachment_label(
    label: str,
    max_chars: int = MAX_ATTACHMENT_LABEL_CHARS,
) -> str:
    """添付ラベルが最大文字数を超える場合のみ末尾を省略記号へ置き換えます。"""
    if len(label) <= max_chars:
        return label
    return label[: max_chars - 1] + "…"


class ActivityBar(Widget):
    """AI実行中・Web検索中の進行状況スピナー、経過秒数、およびターン中断ボタンを表示する1行バー。"""

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._busy: bool = False
        self._base_label: str = ""
        self._detail: str = ""
        self._started_at: float = 0.0
        self._frame_idx: int = 0
        self._timer: Timer | None = None

    @property
    def is_busy(self) -> bool:
        return self._busy

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield Static(
                _IDLE_GUIDE_TEXT,
                markup=False,
                id="activity-label",
                classes="activity-status-text",
            )
            yield Button(
                "Esc: ターン中断",
                id="cancel-turn-btn",
                classes="cancel-turn-btn",
                compact=True,
            )

    def on_mount(self) -> None:
        self.query_one("#cancel-turn-btn", Button).display = False

    def start_busy(self, label: str = "Gemioが思考・実行中...") -> None:
        """実行中アニメーションと経過時間カウントを開始します。"""
        self._busy = True
        self._base_label = label
        self._detail = ""
        self._started_at = time.monotonic()
        self._frame_idx = 0
        self.add_class("busy")

        if self.is_mounted:
            self.query_one("#cancel-turn-btn", Button).display = True
            self._render_busy_frame()
            if self._timer is not None:
                self._timer.stop()
            self._timer = self.set_interval(0.2, self._tick)

    def update_detail(self, detail: str) -> None:
        """現在実行中のツール名等の補足情報を更新します。"""
        self._detail = detail
        if self._busy and self.is_mounted:
            self._render_busy_frame()

    def stop_busy(self) -> None:
        """実行中表示を終了し、待機ガイド表示へ戻します。"""
        self._busy = False
        self._detail = ""
        self.remove_class("busy")
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        if self.is_mounted:
            self.query_one("#cancel-turn-btn", Button).display = False
            self.query_one("#activity-label", Static).update(_IDLE_GUIDE_TEXT)

    def _tick(self) -> None:
        if not self._busy:
            return
        self._frame_idx = (self._frame_idx + 1) % len(_SPINNER_FRAMES)
        self._render_busy_frame()

    def _render_busy_frame(self) -> None:
        spinner = _SPINNER_FRAMES[self._frame_idx]
        elapsed = max(0.0, time.monotonic() - self._started_at)
        detail_part = f" ({self._detail})" if self._detail else ""
        text = f"[{spinner}] {self._base_label}{detail_part} [{elapsed:.1f}s]"
        self.query_one("#activity-label", Static).update(text)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel-turn-btn":
            event.stop()
            self.post_message(CancelTurnRequested())


class AttachmentBar(Widget):
    """
    PromptTextArea 直上に配置される送信前の添付バー。

    - 添付が 0 件の間は `display = False` として最小 80×24 端末の表示領域を圧迫しません。
    - 1 件以上の場合はサマリ・各添付チップ（クリックで外部プレビュー要求）・
      個別解除ボタン `[×]`・全解除ボタン `[クリア]` をコンパクトに表示します。
    - 添付名・メタデータは必ず `Content(...)`（プレーンテキスト）で描画し、
      マークアップ誤認を防止します。
    """

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._attachments: list[StagedAttachment] = []
        self._dom_ready: bool = False
        self.display = False

    @property
    def attachments(self) -> list[StagedAttachment]:
        return list(self._attachments)

    @property
    def has_attachments(self) -> bool:
        return bool(self._attachments)

    @property
    def total_bytes(self) -> int:
        return sum(staged.media.size_bytes for staged in self._attachments)

    def compose(self) -> ComposeResult:
        with Horizontal(id="attachment-summary-row"):
            yield Static(
                "",
                markup=False,
                id="attachment-summary",
                classes="attachment-summary",
            )
            yield Button(
                "[クリア]",
                id="attachment-clear-btn",
                classes="attachment-clear-btn",
                compact=True,
            )
        with Vertical(id="attachment-chip-list"):
            pass

    def on_mount(self) -> None:
        self._dom_ready = True
        self._rebuild_chips()
        self._update_summary()
        self.display = bool(self._attachments)

    def set_attachments(self, attachments: Sequence[StagedAttachment]) -> None:
        """ステージング済み添付の最新一覧を反映します（0 件時は非表示）。"""
        self._attachments = list(attachments)
        self.display = bool(self._attachments)
        if not self._dom_ready:
            return
        self._rebuild_chips()
        self._update_summary()

    def _update_summary(self) -> None:
        if not self._dom_ready:
            return
        total_label = format_byte_size(self.total_bytes)
        limit_label = format_byte_size(MAX_REQUEST_ATTACHMENTS_BYTES)
        summary = (
            f"添付 {len(self._attachments)}件 / {total_label} "
            f"(上限 {limit_label})"
        )
        self.query_one("#attachment-summary", Static).update(summary)

    def _rebuild_chips(self) -> None:
        if not self._dom_ready:
            return
        container = self.query_one("#attachment-chip-list", Vertical)
        for child in list(container.children):
            child.remove()

        for staged in self._attachments:
            media = staged.media
            label_text = truncate_attachment_label(
                format_attachment_chip_label(media)
            )
            chip_btn = Button(
                Content(label_text),
                id=f"attachment-chip-{staged.attachment_id}",
                classes="attachment-chip-btn",
                compact=True,
                tooltip=f"クリックで外部プレビュー: {media.display_name}",
            )
            remove_btn = Button(
                "[×]",
                id=f"attachment-remove-{staged.attachment_id}",
                classes="attachment-remove-btn",
                compact=True,
                tooltip=f"添付を解除: {media.display_name}",
            )
            container.mount(
                Horizontal(
                    chip_btn,
                    remove_btn,
                    classes="attachment-chip-row",
                )
            )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "attachment-clear-btn":
            event.stop()
            self.post_message(AttachmentsClearRequested())
            return
        if btn_id.startswith("attachment-remove-"):
            event.stop()
            attachment_id = btn_id.removeprefix("attachment-remove-")
            self.post_message(AttachmentRemoveRequested(attachment_id))
            return
        if btn_id.startswith("attachment-chip-"):
            event.stop()
            attachment_id = btn_id.removeprefix("attachment-chip-")
            staged = next(
                (
                    item
                    for item in self._attachments
                    if item.attachment_id == attachment_id
                ),
                None,
            )
            if staged is not None:
                self.post_message(
                    AttachmentPreviewRequested(
                        staged.local_path,
                        staged.media.display_name,
                        staged.attachment_id,
                    )
                )


class PromptTextArea(SafeTextArea):
    """
    Ctrl+J 送信、Enter 改行、および自動高さ伸縮を備えたクロスプラットフォーム対応入力エディタ。
    """

    def __init__(
        self,
        *,
        id: str | None = None,
        has_attachments: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(
            "",
            soft_wrap=True,
            tab_behavior="focus",
            show_line_numbers=False,
            highlight_cursor_line=False,
            placeholder=" プロンプトまたはコマンド (/help 等) を入力...",
            id=id,
        )
        self._has_attachments_provider = has_attachments or (lambda: False)

    def clear_undoable(self) -> None:
        """入力中の全テキストを Undo (Ctrl+Z) で復元可能な状態で消去します。"""
        if self.text:
            self.replace("", (0, 0), self.document.end)
            self._sync_auto_height()

    def _sync_auto_height(self) -> None:
        line_cnt = max(1, self.document.line_count)
        visual_lines = line_cnt
        if self.is_mounted and self.size.width > 0:
            visual_lines = max(line_cnt, self.wrapped_document.height)
        new_height = min(
            MAX_COMPOSER_LINES,
            max(MIN_COMPOSER_LINES, visual_lines + COMPOSER_BORDER_HEIGHT),
        )
        self.styles.height = new_height

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        old_height = self.styles.height
        self._sync_auto_height()
        # TextArea.edit() は _refresh_size() より前に scroll_cursor_visible() を呼ぶため、
        # 最大高さ到達後の改行などで virtual_size が増えた直後にスクロールが追従しない。
        # Changed 処理時点では virtual_size が更新済みのため、ここで追従を補完する。
        if self.styles.height == old_height:
            self.scroll_cursor_visible()
        else:
            self.call_after_refresh(self.scroll_cursor_visible)

    def on_resize(self, event: events.Resize) -> None:
        self._sync_auto_height()

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "ctrl+j":
            event.stop()
            event.prevent_default()
            raw = self.text
            if raw.strip():
                self.post_message(PromptSubmitted(raw))
            elif self._has_attachments_provider():
                # 本文が空であってもステージング済み添付が 1 件以上あれば送信を許可する
                self.post_message(PromptSubmitted(""))
            return

        await super()._on_key(event)


class PromptComposer(Widget):
    """
    AttachmentBar・PromptTextArea・Send ボタンを組み合わせた下部プロンプト入力コンポーネント。
    """

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._attachment_bar = AttachmentBar(id="attachment-bar")

    def compose(self) -> ComposeResult:
        yield self._attachment_bar
        with Horizontal():
            yield PromptTextArea(
                id="prompt-input",
                has_attachments=self._has_staged_attachments,
            )
            yield Button("Send", id="send-btn", classes="send-btn")

    @property
    def attachment_bar(self) -> AttachmentBar:
        return self._attachment_bar

    @property
    def editor(self) -> PromptTextArea:
        return self.query_one("#prompt-input", PromptTextArea)

    def _has_staged_attachments(self) -> bool:
        return self._attachment_bar.has_attachments

    def sync_attachments(self, attachments: Sequence[StagedAttachment]) -> None:
        """コントローラのステージング済み添付一覧を添付バーへ同期します。"""
        self._attachment_bar.set_attachments(attachments)

    def focus_editor(self) -> None:
        """プロンプト入力エディタへフォーカスを移動します。"""
        if self.is_mounted:
            self.editor.focus()

    def clear_after_accept(self) -> None:
        """送信がアプリ側に受理された後に入力欄をクリアして高さを初期状態へ戻します。"""
        self.editor.clear()
        self.editor.styles.height = MIN_COMPOSER_LINES

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "send-btn":
            event.stop()
            raw = self.editor.text
            if raw.strip():
                self.post_message(PromptSubmitted(raw))
            elif self._has_staged_attachments():
                # 本文空＋添付ありでも Send ボタンから送信を許可する
                self.post_message(PromptSubmitted(""))


__all__ = [
    "ActivityBar",
    "AttachmentBar",
    "MAX_ATTACHMENT_LABEL_CHARS",
    "MAX_COMPOSER_LINES",
    "MIN_COMPOSER_LINES",
    "PromptComposer",
    "PromptTextArea",
    "attachment_kind_tag",
    "format_attachment_chip_label",
    "truncate_attachment_label",
]
