"""
Markdown リンククリック時の操作選択モーダル（LinkActionModal）および
ローカルファイルプレビューモーダル（FilePreviewModal）モジュール。
"""

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from gemio.tui.links import ParsedLink


class LinkActionModal(ModalScreen[str | None]):
    """
    クリックされた Markdown リンクのアドレスを表示し、コピー／ブラウザ起動／
    ローカルファイルプレビュー／外部アプリ・エディタ起動を選択するモーダル画面。
    """

    def __init__(
        self,
        parsed_link: ParsedLink,
        *,
        allow_browser: bool = True,
        can_preview: bool = False,
        preview_note: str | None = None,
        can_open_external: bool = False,
    ) -> None:
        super().__init__()
        self.parsed_link = parsed_link
        self.allow_browser = allow_browser
        self.can_preview = can_preview
        self.preview_note = preview_note
        self.can_open_external = can_open_external

    def _title_text(self) -> str:
        kind = self.parsed_link.kind
        if kind == "web":
            return "リンク操作 (Web URL)"
        if kind == "local_file":
            return "リンク操作 (ローカルファイル)"
        if kind == "anchor":
            return "リンク操作 (ページ内アンカー)"
        return "リンク操作"

    def _hint_text(self) -> str:
        kind = self.parsed_link.kind
        parts = ["c: コピー"]
        if kind == "web" and self.allow_browser:
            parts.append("o: ブラウザで開く")
        elif kind == "local_file":
            if self.can_preview:
                parts.append("p: プレビュー")
            if self.can_open_external:
                parts.append("o: 外部で開く")
        parts.append("Esc: 閉じる")
        return " / ".join(parts)

    def compose(self) -> ComposeResult:
        kind = self.parsed_link.kind
        with Vertical(classes="modal-dialog"):
            yield Static(
                self._title_text(),
                markup=False,
                classes="modal-title",
            )
            with VerticalScroll(classes="modal-scroll-body"):
                yield Static("", id="link-address-box")
            yield Static(self._hint_text(), markup=False, classes="modal-hint")
            with Horizontal(classes="modal-buttons"):
                copy_label = "パスをコピー (C)" if kind == "local_file" else "コピー (C)"
                yield Button(
                    copy_label,
                    id="btn-link-copy",
                    variant="primary",
                    compact=True,
                )
                if kind == "web":
                    yield Button(
                        "ブラウザで開く (O)",
                        id="btn-link-open-browser",
                        variant="default",
                        compact=True,
                        disabled=not self.allow_browser,
                    )
                elif kind == "local_file":
                    yield Button(
                        "プレビュー (P)",
                        id="btn-link-preview",
                        variant="success",
                        compact=True,
                        disabled=not self.can_preview,
                    )
                    yield Button(
                        "外部で開く (O)",
                        id="btn-link-open-external",
                        variant="default",
                        compact=True,
                        disabled=not self.can_open_external,
                    )
                yield Button(
                    "閉じる (Esc)",
                    id="btn-link-close",
                    variant="default",
                    compact=True,
                )

    def on_mount(self) -> None:
        info = Text()
        info.append("リンク先: ", style="bold cyan")
        info.append(self.parsed_link.display_address or "(空)")

        if self.parsed_link.kind == "local_file":
            if self.parsed_link.display_path:
                info.append("\n解決パス: ", style="bold cyan")
                info.append(self.parsed_link.display_path)
            if self.parsed_link.line_number is not None:
                info.append(f" (行: {self.parsed_link.line_number})", style="dim")
            if self.preview_note:
                info.append(f"\n注意: {self.preview_note}", style="yellow")
        elif self.parsed_link.kind == "web" and not self.allow_browser:
            info.append(
                "\n注意: 現在の環境ではブラウザ起動を利用できません。",
                style="yellow",
            )

        self.query_one("#link-address-box", Static).update(info)
        self.query_one("#btn-link-copy", Button).focus()

    def on_key(self, event: events.Key) -> None:
        key = event.key.lower()
        if key in {"escape", "q"}:
            event.stop()
            self.dismiss(None)
            return
        if key == "c":
            event.stop()
            self.dismiss("copy")
            return
        if key == "p" and self.parsed_link.kind == "local_file" and self.can_preview:
            event.stop()
            self.dismiss("preview")
            return
        if key == "o":
            if self.parsed_link.kind == "web" and self.allow_browser:
                event.stop()
                self.dismiss("open_browser")
            elif self.parsed_link.kind == "local_file" and self.can_open_external:
                event.stop()
                self.dismiss("open_external")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        btn_id = event.button.id or ""
        if btn_id == "btn-link-copy":
            self.dismiss("copy")
        elif btn_id == "btn-link-open-browser":
            self.dismiss("open_browser")
        elif btn_id == "btn-link-preview":
            self.dismiss("preview")
        elif btn_id == "btn-link-open-external":
            self.dismiss("open_external")
        else:
            self.dismiss(None)


class FilePreviewModal(ModalScreen[str | None]):
    """
    ローカルファイルを Gemio 内で安全に閲覧する読み取り専用プレビューモーダル画面。
    """

    def __init__(
        self,
        *,
        display_path: str,
        content: str,
        copy_text: str,
        target_line: int | None = None,
        truncated: bool = False,
        can_open_external: bool = False,
    ) -> None:
        super().__init__()
        self.display_path = display_path
        self.content = content
        self.copy_text = copy_text
        self.target_line = target_line
        self.truncated = truncated
        self.can_open_external = can_open_external

    def compose(self) -> ComposeResult:
        line_suffix = f" (L{self.target_line})" if self.target_line else ""
        with Vertical(classes="modal-dialog-large file-preview-dialog"):
            yield Static(
                f"ファイルプレビュー: {self.display_path}{line_suffix}",
                markup=False,
                classes="modal-title",
            )
            yield Static("", id="file-preview-meta")
            with VerticalScroll(
                id="file-preview-scroll",
                classes="file-preview-scroll",
            ):
                yield Static("", id="file-preview-body")
            with Horizontal(classes="modal-buttons"):
                yield Button(
                    "パスをコピー (C)",
                    id="btn-preview-copy",
                    variant="default",
                    compact=True,
                )
                yield Button(
                    "外部で開く (O)",
                    id="btn-preview-open-external",
                    variant="default",
                    compact=True,
                    disabled=not self.can_open_external,
                )
                yield Button(
                    "閉じる (Esc)",
                    id="btn-preview-close",
                    variant="primary",
                    compact=True,
                )

    def on_mount(self) -> None:
        raw_lines = self.content.splitlines()
        line_count = len(raw_lines)
        char_count = len(self.content)

        meta = Text()
        meta.append(f"{line_count:,} 行 / {char_count:,} 文字", style="cyan")
        if self.target_line is not None:
            meta.append(f" | 指定行: {self.target_line}", style="bold yellow")
        if self.truncated:
            meta.append(" | ※ サイズ上限のため末尾を省略しています", style="yellow")
        self.query_one("#file-preview-meta", Static).update(meta)

        body = Text()
        if not raw_lines:
            body.append("(空のファイル)", style="dim")
        else:
            num_width = max(3, len(str(line_count)))
            for idx, line in enumerate(raw_lines, 1):
                is_target = self.target_line is not None and idx == self.target_line
                if idx > 1:
                    body.append("\n")
                num_str = f"{idx:>{num_width}} | "
                if is_target:
                    body.append(num_str, style="bold reverse")
                    body.append(line, style="bold reverse")
                else:
                    body.append(num_str, style="dim")
                    body.append(line)

        self.query_one("#file-preview-body", Static).update(body)
        scroll_w = self.query_one("#file-preview-scroll", VerticalScroll)
        scroll_w.focus()
        if self.target_line is not None and self.target_line > 1:
            target_y = max(0, self.target_line - 4)
            self.call_after_refresh(scroll_w.scroll_to, y=target_y, animate=False)

    def on_key(self, event: events.Key) -> None:
        key = event.key.lower()
        if key in {"escape", "q"}:
            event.stop()
            self.dismiss(None)
            return
        if key == "c":
            event.stop()
            self.app.copy_to_clipboard(self.copy_text)
            self.app.notify("クリップボードにコピーしました。")
            return
        if key == "o" and self.can_open_external:
            event.stop()
            self.dismiss("open_external")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        btn_id = event.button.id or ""
        if btn_id == "btn-preview-copy":
            self.app.copy_to_clipboard(self.copy_text)
            self.app.notify("クリップボードにコピーしました。")
        elif btn_id == "btn-preview-open-external":
            self.dismiss("open_external")
        else:
            self.dismiss(None)


__all__ = [
    "FilePreviewModal",
    "LinkActionModal",
]
