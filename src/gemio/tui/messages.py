"""
Gemio Textual UI 内部で使用するカスタム Message 定義モジュール。
"""

from pathlib import Path
from typing import Literal

from textual.message import Message

HeaderBadgeTarget = Literal["sandbox", "approval", "model", "thinking", "tokens"]


class PromptSubmitted(Message):
    """PromptComposer からテキスト（通常プロンプトまたはスラッシュコマンド）が送信された際のメッセージ。"""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text


class HeaderBadgeClicked(Message):
    """StatusHeader 上の各ステータスバッジがクリックされた際のメッセージ。"""

    def __init__(self, target: HeaderBadgeTarget) -> None:
        super().__init__()
        self.target: HeaderBadgeTarget = target


class CopyTextRequested(Message):
    """タイムライン内のカード等からテキストのクリップボードコピーが要求された際のメッセージ。"""

    def __init__(self, text: str, label: str = "テキスト") -> None:
        super().__init__()
        self.text = text
        self.label = label


class CancelTurnRequested(Message):
    """ActivityBar 等から現在実行中のAIターンの中断が要求された際のメッセージ。"""


class AttachmentPreviewRequested(Message):
    """
    添付バーのチップまたは過去ターンカードの添付バッジがクリックされた際のメッセージ。

    ローカル物理パス（`local_path`）は外部アプリによるプレビュー専用であり、
    Core 層や AI 送信内容へは一切渡しません。
    """

    def __init__(
        self,
        local_path: Path | None,
        display_name: str = "",
        attachment_id: str = "",
    ) -> None:
        super().__init__()
        self.local_path: Path | None = local_path
        self.display_name: str = display_name
        self.attachment_id: str = attachment_id


class AttachmentRemoveRequested(Message):
    """添付バー上の個別解除ボタン `[×]` が押下された際のメッセージ。"""

    def __init__(self, attachment_id: str) -> None:
        super().__init__()
        self.attachment_id: str = attachment_id


class AttachmentsClearRequested(Message):
    """添付バー上の全解除ボタン `[クリア]` が押下された際のメッセージ。"""


__all__ = [
    "AttachmentPreviewRequested",
    "AttachmentRemoveRequested",
    "AttachmentsClearRequested",
    "CancelTurnRequested",
    "CopyTextRequested",
    "HeaderBadgeClicked",
    "HeaderBadgeTarget",
    "PromptSubmitted",
]
