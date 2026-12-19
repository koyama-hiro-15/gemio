"""
思考の深度（Thinking Depth）選択モーダル（ThinkingSelectModal）モジュール。

モデル選択モーダルから独立した思考深度プリセット専用のモーダル画面です。
Gemini は 6 種 / OpenAI 互換は 8 種のプリセットを表示し、
左右矢印キーでフォーカス移動、クリックまたは Enter で一時選択、
[適用] で確定（戻り値: 選択した深度文字列）、Esc / [キャンセル] でキャンセル（None）します。
"""

from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from gemio.core.models import (
    DEFAULT_THINKING_LEVEL,
    get_supported_thinking_levels,
    normalize_thinking_level,
)

_THINKING_NOTE_TEXT = "※ 非対応の値を指定するとAPIエラーとなり処理が中断されます"
_THINKING_BUTTON_PREFIX = "btn-think-"


class ThinkingSelectModal(ModalScreen[str | None]):
    """思考の深度（Thinking Depth）プリセットを選択する専用モーダル画面。"""

    def __init__(
        self,
        current_model: str,
        current_thinking: str = DEFAULT_THINKING_LEVEL,
        provider_name: str = "gemini",
    ) -> None:
        super().__init__()
        self.current_model: str = current_model
        self.provider_name: str = provider_name
        self._thinking_levels: tuple[str, ...] = get_supported_thinking_levels(
            provider_name
        )
        self._selected_thinking: str = self._normalize_initial_thinking(
            current_thinking
        )

    def _normalize_initial_thinking(self, raw_thinking: str) -> str:
        """初期思考深度をプロバイダ制約に沿って正規化します（不正値は auto へ退避）。"""
        try:
            return normalize_thinking_level(
                raw_thinking,
                provider=self.provider_name,
            )
        except ValueError:
            return DEFAULT_THINKING_LEVEL

    def _title_text(self) -> str:
        return (
            f"思考の深度設定 "
            f"(現在: {self.current_model} / {self._selected_thinking})"
        )

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog", id="thinking-select-dialog"):
            yield Static(
                self._title_text(),
                markup=False,
                id="thinking-modal-title",
                classes="modal-title",
            )
            with Horizontal(id="thinking-preset-row"):
                for level in self._thinking_levels:
                    yield Button(
                        level,
                        id=f"{_THINKING_BUTTON_PREFIX}{level}",
                        variant=(
                            "primary"
                            if level == self._selected_thinking
                            else "default"
                        ),
                        compact=True,
                    )
            yield Static(
                _THINKING_NOTE_TEXT,
                markup=False,
                id="thinking-modal-note",
                classes="thinking-modal-note",
            )
            yield Static(
                "←/→:選択移動 / Enter・クリック:選択 / Esc:キャンセル",
                markup=False,
                id="thinking-modal-hint",
                classes="modal-hint",
            )
            with Horizontal(classes="modal-buttons"):
                yield Button(
                    "適用",
                    id="btn-apply",
                    variant="primary",
                    compact=True,
                )
                yield Button(
                    "キャンセル (Esc)",
                    id="btn-cancel",
                    variant="default",
                    compact=True,
                )

    # =====================================================================
    # フォーカス・選択状態の管理
    # =====================================================================

    def _preset_button(self, level: str) -> Button | None:
        target_id = f"{_THINKING_BUTTON_PREFIX}{level}"
        for btn in self.query(Button):
            if btn.id == target_id:
                return btn
        return None

    def _select_thinking_level(self, level: str) -> None:
        """一時選択状態とプリセットボタンのハイライトのみを更新します。"""
        if level not in self._thinking_levels:
            return
        self._selected_thinking = level
        for btn in self.query(Button):
            btn_id = btn.id or ""
            if not btn_id.startswith(_THINKING_BUTTON_PREFIX):
                continue
            btn.variant = (
                "primary"
                if btn_id == f"{_THINKING_BUTTON_PREFIX}{level}"
                else "default"
            )

    def on_mount(self) -> None:
        btn = self._preset_button(self._selected_thinking)
        if btn is not None:
            btn.focus()

    def _handle_preset_navigation(self, event: events.Key) -> bool:
        """プリセットボタン上の左右矢印キーによるフォーカス循環移動を処理します。"""
        focused = self.focused
        if not isinstance(focused, Button):
            return False
        focused_id = focused.id or ""
        if not focused_id.startswith(_THINKING_BUTTON_PREFIX):
            return False
        if event.key not in {"left", "right"}:
            return False
        current = focused_id.removeprefix(_THINKING_BUTTON_PREFIX)
        levels = list(self._thinking_levels)
        if current not in levels:
            return False
        step = -1 if event.key == "left" else 1
        target = levels[(levels.index(current) + step) % len(levels)]
        target_btn = self._preset_button(target)
        if target_btn is None:
            return False
        event.stop()
        event.prevent_default()
        target_btn.focus()
        return True

    # =====================================================================
    # キー・ボタン操作
    # =====================================================================

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(None)
            return
        self._handle_preset_navigation(event)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        btn_id = event.button.id or ""
        if btn_id == "btn-cancel":
            self.dismiss(None)
        elif btn_id == "btn-apply":
            self.dismiss(self._selected_thinking)
        elif btn_id.startswith(_THINKING_BUTTON_PREFIX):
            self._select_thinking_level(
                btn_id.removeprefix(_THINKING_BUTTON_PREFIX)
            )


__all__ = [
    "ThinkingSelectModal",
]
