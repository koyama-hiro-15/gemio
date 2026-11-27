"""
ツール呼び出し回数上限（Quota）到達時の追加許可・打ち切り確認モーダル（ToolQuotaModal）モジュール。
"""

from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static


class ToolQuotaModal(ModalScreen[tuple[bool, int | None]]):
    """
    ツール呼び出し回数が上限に達した際、追加回数の許可・無制限許可・または打ち切りを確認するモーダル画面。
    """

    def __init__(
        self,
        tool_name: str,
        scope: str,
        current_count: int,
        limit: int,
        default_extra: int = 5,
    ) -> None:
        super().__init__()
        self.tool_name = tool_name
        self.scope = scope
        self.current_count = current_count
        self.limit = limit
        self.default_extra = max(1, int(default_extra))

    def compose(self) -> ComposeResult:
        scope_label = "1ターンあたり" if self.scope == "turn" else "セッションあたり"
        with Vertical(classes="modal-dialog modal-dialog-warn"):
            yield Static(
                f"ツール呼び出し回数上限に到達: {self.tool_name}",
                markup=False,
                classes="modal-title modal-title-warn",
            )
            yield Static(
                f"ツール '{self.tool_name}' の呼び出しが{scope_label}の上限（{self.current_count}/{self.limit} 回）に達しました。\n"
                "追加で実行回数を許可するか、これまでの情報のみで回答をまとめさせてください:",
                markup=False,
            )
            yield Input(
                value=str(self.default_extra),
                restrict=r"[0-9]*",
                placeholder="追加する回数 (例: 5)",
                id="quota-extra-input",
            )
            yield Static(
                "Enter: 指定回数を追加許可  |  Esc: 追加せず打ち切る",
                markup=False,
                classes="modal-hint",
            )
            with Horizontal(classes="modal-buttons"):
                yield Button("追加許可 (Enter)", id="btn-allow", variant="success", compact=True)
                yield Button("無制限で続行", id="btn-unlimited", variant="warning", compact=True)
                yield Button("打ち切る (Esc)", id="btn-stop", variant="error", compact=True)

    def on_mount(self) -> None:
        self.query_one("#quota-extra-input", Input).focus()

    def _parse_extra_count(self) -> int:
        raw = self.query_one("#quota-extra-input", Input).value.strip()
        if raw.isdigit() and int(raw) > 0:
            return int(raw)
        return self.default_extra

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss((True, self._parse_extra_count()))

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss((False, 0))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "btn-allow":
            self.dismiss((True, self._parse_extra_count()))
        elif event.button.id == "btn-unlimited":
            self.dismiss((True, None))
        elif event.button.id == "btn-stop":
            self.dismiss((False, 0))


__all__ = [
    "ToolQuotaModal",
]
