"""
Textual TextArea の既知バグを安全に回避する共通基底ウィジェットモジュール。
"""

from collections.abc import Callable

from textual.widgets import TextArea
from textual.widgets.text_area import Selection


class SafeTextArea(TextArea):
    """
    Undo/Redo 時のカーソル位置不整合によるクラッシュを回避する TextArea 共通基底クラス。

    Textual 8.2.8 の TextArea._undo_batch() / _redo_batch() では、edit.after() で
    selection が復元される前に _refresh_size() が呼ばれる。このとき縦スクロールバーの
    表示切替に伴う scroll_cursor_visible() が更新前の行番号で
    WrappedDocument.location_to_offset() を参照し、ValueError (line index out of bounds)
    を発生させる場合がある。

    これを防ぐため、Undo/Redo 実行直前に set_reactive() でウォッチャー（スクロールや
    イベント通知）を発火させずに selection を安全な原点 (0, 0) へ退避する。
    """

    def _run_with_safe_selection(
        self,
        has_pending: bool,
        action: Callable[[], None],
    ) -> None:
        if not has_pending:
            action()
            return

        prev_selection = self.selection
        safe_origin = Selection.cursor((0, 0))
        self.set_reactive(TextArea.selection, safe_origin)
        action()
        if self.selection == safe_origin and prev_selection != safe_origin:
            self.set_reactive(TextArea.selection, prev_selection)
            self.selection = safe_origin

    def undo(self) -> None:
        self._run_with_safe_selection(bool(self.history.undo_stack), super().undo)

    def redo(self) -> None:
        self._run_with_safe_selection(bool(self.history.redo_stack), super().redo)


__all__ = [
    "SafeTextArea",
]
