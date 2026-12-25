"""
画像（PNG / JPEG / WEBP / GIF）および PDF を選択して添付するファイルピッカーモーダル
（AttachModal）モジュール。

- 初期ディレクトリはプロジェクトルート（`controller.project.project_path`）。
- プロジェクト内外を移動可能（`↑ 上へ` / `Project` / `Home` / パス直接入力）。
- 機密ディレクトリ・機密ファイル・プロジェクト内除外ディレクトリは App 層で除外済み。
- 最小 80×24 端末でフッターボタンを含め見切れず、キーボードのみで完結・Esc で閉じられます。
"""

from pathlib import Path

from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from gemio.app.controller import GemioController
from gemio.app.state import AttachmentDirectoryEntry, AttachmentFileMetadata
from gemio.core.media import format_byte_size
from gemio.tui.links import open_local_file_externally

_DEFAULT_HINT = "↑↓:選択 / Enter:決定 / 入力:パス移動・絞り込み / Esc:閉じる"
_ATTACH_ENTRY_PREFIX = "attach-entry-"


def _format_entry_option(entry: AttachmentDirectoryEntry) -> str:
    """ディレクトリ／添付候補ファイルをプレーンテキストの1行表記へ整形します。"""
    if entry.is_dir:
        return f"[DIR] {entry.name}/"
    if entry.mime_type == "application/pdf":
        tag = "[PDF]"
    else:
        tag = "[IMG]"
    size_label = (
        format_byte_size(entry.size_bytes)
        if entry.size_bytes is not None
        else "?"
    )
    return f"{tag} {entry.name} ({size_label})"


def _format_metadata_text(meta: AttachmentFileMetadata) -> str:
    """選択ファイルのメタデータ表示行テキストを生成します。"""
    mime = meta.detected_mime_type or meta.extension_mime_type or "不明"
    parts = [
        f"ファイル: {meta.name}",
        f"種別: {mime}",
        f"サイズ: {format_byte_size(meta.size_bytes)}",
    ]
    if meta.width is not None and meta.height is not None:
        parts.append(f"解像度: {meta.width}×{meta.height}")
    text = " | ".join(parts)
    if meta.is_animated:
        text += " | ※ アニメーション GIF（先頭フレームのみ扱う場合があります）"
    return text


class AttachModal(ModalScreen[Path | None]):
    """ファイルピッカー兼メタデータプレビュー付き添付選択モーダル画面。"""

    def __init__(
        self,
        controller: GemioController,
        *,
        initial_dir: Path | None = None,
    ) -> None:
        super().__init__()
        self.controller = controller
        self._initial_dir: Path | None = initial_dir
        self._current_dir: Path = controller.project.project_path
        self._all_entries: list[AttachmentDirectoryEntry] = []
        self._visible_entries: list[AttachmentDirectoryEntry] = []
        self._selected_file: AttachmentDirectoryEntry | None = None
        self._filter_query: str = ""
        self._dom_ready: bool = False

    # =====================================================================
    # 1. 画面構築
    # =====================================================================

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog-large", id="attach-dialog"):
            yield Static(
                "添付ファイル選択（画像・PDF）",
                markup=False,
                id="attach-modal-title",
                classes="modal-title",
            )
            with Horizontal(id="attach-nav-row"):
                yield Button(
                    "↑ 上へ",
                    id="btn-attach-up",
                    variant="default",
                    compact=True,
                )
                yield Button(
                    "Project",
                    id="btn-attach-project",
                    variant="default",
                    compact=True,
                )
                yield Button(
                    "Home",
                    id="btn-attach-home",
                    variant="default",
                    compact=True,
                )
            yield Static(
                "",
                markup=False,
                id="attach-current-dir",
                classes="attach-current-dir",
            )
            yield Input(
                placeholder="ディレクトリパスを入力して Enter、またはファイル名で絞り込み...",
                id="attach-path-input",
            )
            yield OptionList(id="attach-option-list")
            yield Static(
                "",
                markup=False,
                id="attach-metadata",
                classes="attach-metadata",
            )
            yield Static(
                _DEFAULT_HINT,
                markup=False,
                id="attach-status",
                classes="attach-status",
            )
            with Horizontal(classes="modal-buttons"):
                yield Button(
                    "添付",
                    id="btn-attach-confirm",
                    variant="primary",
                    compact=True,
                )
                yield Button(
                    "外部プレビュー",
                    id="btn-attach-preview",
                    variant="default",
                    compact=True,
                )
                yield Button(
                    "閉じる (Esc)",
                    id="btn-attach-close",
                    variant="default",
                    compact=True,
                )

    def on_mount(self) -> None:
        self._dom_ready = True
        initial = self._initial_dir or self.controller.project.project_path
        self._load_directory(initial)
        self.query_one("#attach-option-list", OptionList).focus()

    # =====================================================================
    # 2. ディレクトリ読み込み・オプション再構築
    # =====================================================================

    def _set_status(self, message: str, *, error: bool = False) -> None:
        if not self._dom_ready:
            return
        status = self.query_one("#attach-status", Static)
        status.update(message)
        status.set_class(error, "attach-status-error")

    def _set_metadata(self, message: str) -> None:
        if not self._dom_ready:
            return
        self.query_one("#attach-metadata", Static).update(message)

    def _update_current_dir_display(self) -> None:
        if not self._dom_ready:
            return
        self.query_one("#attach-current-dir", Static).update(str(self._current_dir))

    def _clear_input_silently(self) -> None:
        if not self._dom_ready:
            return
        inp = self.query_one("#attach-path-input", Input)
        if inp.value:
            with inp.prevent(Input.Changed):
                inp.value = ""
        self._filter_query = ""

    def _load_directory(self, target: Path, *, clear_input: bool = True) -> None:
        if self.controller.is_path_blocked_for_attachment(target):
            self._set_status(
                "セキュリティ保護のため、このディレクトリは表示できません。",
                error=True,
            )
            return

        try:
            listing = self.controller.list_attachment_directory(target)
        except ValueError as err:
            self._set_status(str(err), error=True)
            return

        self._current_dir = listing.directory
        self._all_entries = list(listing.entries)
        if clear_input:
            self._clear_input_silently()
        self._update_current_dir_display()
        self._rebuild_options()
        self._set_status(_DEFAULT_HINT)

    def _build_option(self, idx: int, entry: AttachmentDirectoryEntry) -> Option:
        return Option(
            Content(_format_entry_option(entry)),
            id=f"{_ATTACH_ENTRY_PREFIX}{idx}",
        )

    def _rebuild_options(self) -> None:
        if not self._dom_ready:
            return
        query = self._filter_query.strip().lower()
        if query:
            visible = [
                entry
                for entry in self._all_entries
                if query in entry.name.lower()
            ]
        else:
            visible = list(self._all_entries)
        self._visible_entries = visible

        opt_list = self.query_one("#attach-option-list", OptionList)
        opt_list.clear_options()
        opt_list.add_options(
            [
                self._build_option(idx, entry)
                for idx, entry in enumerate(visible)
            ]
        )

        if visible:
            opt_list.highlighted = 0
            self._apply_selected_entry(visible[0])
        else:
            self._apply_selected_entry(None)
            if query:
                self._set_status(
                    "一致するディレクトリ・ファイルがありません。",
                    error=False,
                )

    def _entry_from_option_id(self, option_id: str | None) -> AttachmentDirectoryEntry | None:
        if not option_id or not option_id.startswith(_ATTACH_ENTRY_PREFIX):
            return None
        raw_idx = option_id.removeprefix(_ATTACH_ENTRY_PREFIX)
        if not raw_idx.isdigit():
            return None
        idx = int(raw_idx)
        if 0 <= idx < len(self._visible_entries):
            return self._visible_entries[idx]
        return None

    # =====================================================================
    # 3. 選択・メタデータ表示
    # =====================================================================

    def _apply_selected_entry(
        self,
        entry: AttachmentDirectoryEntry | None,
    ) -> None:
        if entry is None:
            self._selected_file = None
            self._set_metadata("添付するファイルを選択してください。")
            self._update_action_buttons_enabled()
            return
        if entry.is_dir:
            self._selected_file = None
            self._set_metadata(f"ディレクトリ: {entry.name}/ （Enter で移動）")
            self._update_action_buttons_enabled()
            return

        self._selected_file = entry
        self._update_metadata_for_path(entry.path)
        self._update_action_buttons_enabled()

    def _update_metadata_for_path(self, path: Path) -> None:
        try:
            meta = self.controller.inspect_attachment_file_metadata(path)
        except ValueError as err:
            self._set_metadata(str(err))
            return
        self._set_metadata(_format_metadata_text(meta))

    def _update_action_buttons_enabled(self) -> None:
        if not self._dom_ready:
            return
        enabled = self._selected_file is not None
        self.query_one("#btn-attach-confirm", Button).disabled = not enabled
        self.query_one("#btn-attach-preview", Button).disabled = not enabled

    # =====================================================================
    # 4. ナビゲーション・入力操作
    # =====================================================================

    def _go_up(self) -> None:
        parent = self._current_dir.parent
        if parent == self._current_dir:
            self._set_status("これより上のディレクトリはありません。", error=False)
            return
        self._load_directory(parent)

    def _go_project(self) -> None:
        self._load_directory(self.controller.project.project_path)

    def _go_home(self) -> None:
        self._load_directory(Path.home())

    def _resolve_directory_input(self, raw: str) -> Path | None:
        try:
            candidate = Path(raw).expanduser()
        except (RuntimeError, KeyError):
            return None
        if candidate.is_absolute():
            candidates = [candidate]
        else:
            candidates = [
                self._current_dir / candidate,
                self.controller.project.project_path / candidate,
            ]
        for cand in candidates:
            try:
                if cand.is_dir():
                    return cand.resolve()
            except OSError:
                continue
        return None

    def on_input_changed(self, event: Input.Changed) -> None:
        self._filter_query = event.value.strip()
        if self._dom_ready:
            self._rebuild_options()
            if self._filter_query:
                self._set_status(
                    f"絞り込み中: {len(self._visible_entries)}件"
                )
            else:
                self._set_status(_DEFAULT_HINT)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        raw = event.value.strip()
        if not raw:
            return

        resolved_dir = self._resolve_directory_input(raw)
        if resolved_dir is not None:
            self._load_directory(resolved_dir)
            return

        if not self._visible_entries:
            self._set_status(
                "指定されたディレクトリが見つかりません。",
                error=True,
            )
        else:
            self._set_status(
                f"「{raw}」で絞り込み中（{len(self._visible_entries)}件）"
            )

    def on_option_list_option_highlighted(
        self,
        event: OptionList.OptionHighlighted,
    ) -> None:
        entry = self._entry_from_option_id(event.option.id)
        if entry is not None:
            self._apply_selected_entry(entry)

    def on_option_list_option_selected(
        self,
        event: OptionList.OptionSelected,
    ) -> None:
        event.stop()
        entry = self._entry_from_option_id(event.option.id)
        if entry is None:
            return
        if entry.is_dir:
            self._load_directory(entry.path)
            self.query_one("#attach-option-list", OptionList).focus()
            return
        self._apply_selected_entry(entry)

    # =====================================================================
    # 5. ボタン・キー操作・外部プレビュー
    # =====================================================================

    def _preview_selected_file(self) -> None:
        if self._selected_file is None:
            self._set_status(
                "外部プレビューするファイルを選択してください。",
                error=True,
            )
            return
        target = self._selected_file.path
        try:
            ok, msg = open_local_file_externally(
                target,
                suspend_cm=self.app.suspend,
                allow_cli_editor=False,
            )
        except Exception:
            ok, msg = False, "外部アプリ/エディタの起動に失敗しました。"
        self._set_status(msg, error=not ok)
        try:
            self.app.notify(
                msg,
                severity="information" if ok else "warning",
            )
        except Exception:
            pass

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        btn_id = event.button.id or ""
        if btn_id == "btn-attach-up":
            self._go_up()
        elif btn_id == "btn-attach-project":
            self._go_project()
        elif btn_id == "btn-attach-home":
            self._go_home()
        elif btn_id == "btn-attach-confirm":
            if self._selected_file is None:
                self._set_status(
                    "添付するファイルを選択してください。",
                    error=True,
                )
                return
            self.dismiss(self._selected_file.path)
        elif btn_id == "btn-attach-preview":
            self._preview_selected_file()
        elif btn_id == "btn-attach-close":
            self.dismiss(None)

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(None)


__all__ = [
    "AttachModal",
]
