"""
拡張ツール用シークレット（APIキー等）をオンデマンドまたは /tools 画面から
安全にマスク入力するモーダル（SecretInputModal）モジュール。
"""

from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static


class SecretInputModal(ModalScreen[str | None]):
    """
    拡張ツールが要求するシークレット（例: TAVILY_API_KEY）をマスク入力で受け取るモーダル画面。
    入力値はメモリ内の SecretStore にのみ保持され、ディスクや環境変数には保存されません。
    """

    def __init__(
        self,
        secret_name: str,
        toolset_name: str = "",
    ) -> None:
        super().__init__()
        self.secret_name = secret_name.strip()
        self.toolset_name = toolset_name.strip()

    def compose(self) -> ComposeResult:
        title_target = f"{self.secret_name}"
        if self.toolset_name:
            title_target += f" ({self.toolset_name})"

        with Vertical(classes="modal-dialog modal-dialog-warn"):
            yield Static(
                f"シークレット入力: {title_target}",
                markup=False,
                classes="modal-title modal-title-warn",
            )
            yield Static(
                f"拡張ツールを実行するために '{self.secret_name}' の値が必要です。\n"
                "※ 入力文字はすべてマスク表示され、現在のセッション中メモリ内にのみ安全に保持されます\n"
                "  （ディスクやサンドボックス子プロセスの環境変数には一切渡されません）。",
                markup=False,
            )
            yield Input(
                password=True,
                placeholder=f"{self.secret_name} を入力して Enter...",
                id="secret-value-input",
            )
            yield Static("", markup=False, id="secret-input-error", classes="modal-error-msg")
            with Horizontal(classes="modal-buttons"):
                yield Button("確定 (Enter)", id="btn-submit", variant="success", compact=True)
                yield Button("キャンセル (Esc)", id="btn-cancel", variant="default", compact=True)

    def on_mount(self) -> None:
        self.query_one("#secret-input-error", Static).display = False
        self.query_one("#secret-value-input", Input).focus()

    def _try_submit(self) -> None:
        val = self.query_one("#secret-value-input", Input).value.strip()
        if not val:
            err_w = self.query_one("#secret-input-error", Static)
            err_w.update("値が空です。入力してから Enter を押してください。")
            err_w.display = True
            self.query_one("#secret-value-input", Input).focus()
            return
        self.dismiss(val)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._try_submit()

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "btn-submit":
            self._try_submit()
        elif event.button.id == "btn-cancel":
            self.dismiss(None)


__all__ = [
    "SecretInputModal",
]
