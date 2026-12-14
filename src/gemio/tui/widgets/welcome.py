"""
対話タイムライン先頭に表示するコンパクトな WelcomeBanner ウィジェット。
"""

from rich.text import Text
from textual.widgets import Static

from gemio.app.state import SessionSnapshot
from gemio.project import APPROVAL_MODE_EDIT, APPROVAL_MODE_TRUST


class WelcomeBanner(Static):
    """起動時およびセッション初期化時に表示する案内バナー。"""

    def __init__(
        self,
        snapshot: SessionSnapshot,
        *,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self._snapshot = snapshot

    def on_mount(self) -> None:
        self.update_snapshot(self._snapshot)

    def update_snapshot(self, snap: SessionSnapshot) -> None:
        self._snapshot = snap
        body = Text()
        body.append("Welcome to Gemio! ", style="bold green")
        body.append("あなたの作業と開発を安全にサポートします。\n", style="")

        body.append("  Project : ", style="bold cyan")
        body.append(f"{snap.project_path}\n")

        body.append("  Mode    : ", style="bold cyan")
        mode_style = "bold magenta" if snap.is_dev_mode else "bold green"
        body.append(f"{snap.mode_display_label}", style=mode_style)
        body.append("  |  ", style="dim")

        if snap.approval_mode == APPROVAL_MODE_TRUST:
            appr_style = "bold red"
        elif snap.approval_mode == APPROVAL_MODE_EDIT:
            appr_style = "bold yellow"
        else:
            appr_style = "bold green"
        body.append(f"{snap.approval_display_label}\n", style=appr_style)

        if snap.profile_name:
            body.append("  Profile : ", style="bold cyan")
            body.append(f"{snap.profile_name}\n")

        body.append("  Model   : ", style="bold cyan")
        if snap.provider_name == "gemini":
            body.append(f"{snap.current_model}\n")
        else:
            body.append(f"{snap.current_model} ({snap.provider_name})\n")
            if snap.base_url:
                body.append("  BaseURL : ", style="bold cyan")
                body.append(f"{snap.base_url}\n")

        if snap.thinking_level and snap.thinking_level != "auto":
            body.append("  Thinking: ", style="bold cyan")
            body.append(f"{snap.thinking_level}\n")

        if snap.api_key_env:
            body.append("  KeyEnv  : ", style="bold cyan")
            body.append(f"{snap.api_key_env}\n")

        body.append("\n")

        body.append(
            "  送信: Ctrl+J  |  改行: Enter  |  全選択・消去: F7 ➔ Backspace  |  中断: Esc\n",
            style="dim",
        )
        body.append(
            "  入力欄へ移動: F4  |  コマンド検索: Ctrl+P  |  ヘルプ: F1 (/help)  |  トークン: /tokens",
            style="dim",
        )
        self.update(body)


__all__ = [
    "WelcomeBanner",
]
