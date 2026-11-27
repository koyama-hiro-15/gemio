"""
プロジェクトローカル拡張ツール (.gemio/tools/*.py) のロード前信頼確認モーダル（TOFU）モジュール。
"""

from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from gemio.core.tools.loader import ProjectToolCandidate


class ProjectToolsTrustModal(ModalScreen[bool]):
    """
    未信頼または変更されたプロジェクトローカル拡張ツールを import (exec_module) する前に、
    SHA-256 とコード先頭プレビューを提示してユーザー承認を求めるモーダル画面。
    """

    def __init__(
        self,
        candidate: ProjectToolCandidate,
        status: str = "new",
        *,
        index: int = 1,
        total: int = 1,
    ) -> None:
        super().__init__()
        self.candidate = candidate
        self.status = status
        self.index = index
        self.total = total

    def compose(self) -> ComposeResult:
        status_label = (
            "⚠️ ファイル内容の変更を検知しました"
            if self.status == "modified"
            else "初回検出された拡張ツールモジュール"
        )
        progress = f" ({self.index}/{self.total})" if self.total > 1 else ""

        with Vertical(classes="modal-dialog modal-dialog-warn"):
            yield Static(
                f"プロジェクト拡張ツールの読み込み確認{progress}",
                markup=False,
                classes="modal-title modal-title-warn",
            )
            yield Static(
                f"対象: .gemio/tools/{self.candidate.module_name}.py  [{status_label}]\n"
                f"SHA-256: {self.candidate.short_hash}...  |  サイズ: {self.candidate.byte_size:,} bytes\n"
                "※ 拡張ツールは Gemio 本体の Python プロセス上で読み込まれ、実行されます。\n"
                "  信頼できる内容であることを確認した場合のみ読み込んでください。",
                markup=False,
            )
            with VerticalScroll(classes="modal-scroll-body"):
                yield Static(
                    self.candidate.preview_lines or "(空のモジュール)",
                    markup=False,
                    id="project-tool-preview",
                )
            with Horizontal(classes="modal-buttons"):
                yield Button(
                    "読み込まない (Esc)",
                    id="btn-skip",
                    variant="default",
                    compact=True,
                )
                yield Button(
                    "信頼して読み込む",
                    id="btn-trust",
                    variant="warning",
                    compact=True,
                )

    def on_mount(self) -> None:
        # 誤操作防止のため初期フォーカスは安全なスキップ側に置く
        self.query_one("#btn-skip", Button).focus()

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "btn-trust")


__all__ = [
    "ProjectToolsTrustModal",
]
