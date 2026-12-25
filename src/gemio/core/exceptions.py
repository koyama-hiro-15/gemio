"""
Gemio コアパッケージ共通例外定義モジュール。
外部SDK（google-genai 等）やUIライブラリに依存しない軽量な例外クラスを定義します。
"""


class AgentExecutionAborted(Exception):
    """
    ユーザーの指示（Abort）または承認拒否無視の検知（サーキットブレーカー）等により、
    エージェントの現在の作業ループを強制中止するための例外。
    """

    pass


class AttachmentSizeLimitError(Exception):
    """
    送信リクエスト全体の添付ファイル合計サイズが上限を超過したことを表す例外。

    API 呼び出しを行う前のサイズガードで送出され、履歴やステージング済み添付を
    破壊せずにターンを中断します。メッセージにはローカル物理パスを含めません。
    """

    pass


__all__ = [
    "AgentExecutionAborted",
    "AttachmentSizeLimitError",
]
