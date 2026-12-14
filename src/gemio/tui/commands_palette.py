"""
Textual 標準コマンドパレット (Ctrl+P) 向けの GemioCommandProvider モジュール。

スラッシュコマンドを暗記していなくても、Ctrl+P から全機能・モデル切替・承認切替を
一覧表示（discover）およびインクリメンタル検索（search）して実行できます。
"""

from functools import partial
from typing import TYPE_CHECKING, Callable

from textual.command import DiscoveryHit, Hit, Hits, Provider

from gemio.core.models import get_supported_thinking_levels

if TYPE_CHECKING:
    from gemio.tui.app import GemioApp


class GemioCommandProvider(Provider):
    """Gemio TUI の全アクション・設定変更をコマンドパレットへ公開するプロバイダ。"""

    def _collect_commands(self) -> list[tuple[str, str, Callable[[], None]]]:
        app: GemioApp = self.app  # type: ignore[assignment]
        items: list[tuple[str, str, Callable[[], None]]] = [
            (
                "Help: 操作ガイド・コマンド一覧を表示 (/help)",
                "キーバインド、スラッシュコマンド、安全仕様のヘルプモーダルを開きます",
                app.action_show_help,
            ),
            (
                "Model: AIモデルを選択して切り替え (/model)",
                "プリセット一覧またはカスタム指定でAIモデルを変更します",
                app.action_select_model,
            ),
            (
                "Thinking: 思考の深度を設定 (/thinking)",
                "AIの推論深度（Thinking Depth）プリセットを選択・変更します",
                lambda: app.action_select_model(initial_focus="thinking"),
            ),
            (
                "Sandbox: サンドボックス・マウント保護診断 (/sandbox)",
                "コンテナ設定、ファイル権限、機密マスク状態を検査・表示します",
                app.action_show_sandbox,
            ),
            (
                "Tokens: トークン使用量・コンテキスト健全性診断 (/tokens)",
                "直近コンテキスト量とセッション累積トークン消費量の内訳を表示します",
                app.action_show_tokens,
            ),
            (
                "Approval: エディットモード (EDIT) を切り替え (/edit)",
                "ファイル作成・編集の自動承認モードを ON/OFF します",
                lambda: app._execute_edit_mode(None),
            ),
            (
                "Approval: トラストモード (TRUST) を有効化 (/trust on)",
                "同意確認の上で変更操作の自動承認モードを有効化します",
                lambda: app._execute_trust_mode(True),
            ),
            (
                "Approval: 通常承認モード (NORMAL) に戻す",
                "すべての変更・コマンド実行で都度確認を行う標準モードに戻します",
                lambda: app._set_normal_approval_mode(),
            ),
            (
                "Copy: 直近のAI回答をクリップボードにコピー (/copy)",
                "直近ターンのAI回答テキストをコピーします",
                app.action_copy_last_response,
            ),
            (
                "Screen: 画面を再描画・復旧 (/redraw)",
                "端末画面を再初期化・再描画して表示崩れを復旧します (Ctrl+L / F8)",
                app.action_redraw_screen,
            ),
            (
                "Session: 直近1ターンを巻き戻す (/rewind)",
                "直前の対話ターンを取り消して履歴とタイムラインから除去します",
                lambda: app._execute_rewind(1),
            ),
            (
                "Session: 古い対話履歴を構造化要約へ圧縮 (/compact)",
                "直近2ターンを残し、それ以前の履歴を要約してコンテキストを圧縮します",
                lambda: app._start_compact_worker(2),
            ),
            (
                "Session: 対話履歴をリセット・新規セッション開始 (/clear)",
                "作業前提資料を維持したまま会話履歴とトークン統計をリセットします",
                lambda: app._execute_clear_session(clear_materials=False),
            ),
            (
                "Session: 作業前提資料も含めて完全リセット (/clear --all)",
                "会話履歴・トークン統計・作業前提資料をすべて初期状態に戻します",
                lambda: app._execute_clear_session(clear_materials=True),
            ),
            (
                "Tools: 拡張ツール & ガバナンス管理画面を開く (/tools)",
                "ツールセットの有効/無効切替、APIキー設定、呼び出し回数上限の管理を行います",
                app.action_show_tools,
            ),
            (
                "Materials: 作業前提資料の管理画面を開く (/materials)",
                "作業前提資料の一覧閲覧・手動追加・削除・全クリアを行います",
                app.action_show_materials,
            ),
            (
                "Materials: 保持中の作業前提資料をすべて破棄 (/materials clear)",
                "セッション内の作業前提資料をすべてクリアします",
                app._clear_materials_action,
            ),
            (
                "Exit: Gemio を終了 (/exit)",
                "稼働中のプロセスを停止してアプリケーションを終了します",
                app.action_quit_app,
            ),
        ]

        for info in app.controller.get_cached_models():
            tags: list[str] = []
            if info.supports_thinking:
                tags.append("Thinking対応")
            ctx = info.format_context_limit()
            if ctx:
                tags.append(f"Ctx:{ctx}")
            tag_prefix = f"[{' / '.join(tags)}] " if tags else ""
            items.append(
                (
                    f"Model Switch: {info.model_id}",
                    f"AIモデルを {info.model_id} ({tag_prefix}{info.summary_label()}) に即時変更します",
                    partial(app._switch_model_directly, info.model_id),
                )
            )

        for level in get_supported_thinking_levels(app.controller.config.provider):
            items.append(
                (
                    f"Thinking Level: {level}",
                    f"思考の深度を {level} に即時変更します",
                    partial(app._apply_thinking_level, level),
                )
            )

        return items

    async def discover(self) -> Hits:
        for title, desc, callback in self._collect_commands():
            yield DiscoveryHit(title, callback, help=desc)

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for title, desc, callback in self._collect_commands():
            score = matcher.match(f"{title} {desc}")
            if score > 0:
                yield Hit(
                    score,
                    matcher.highlight(title),
                    callback,
                    help=desc,
                )


__all__ = [
    "GemioCommandProvider",
]
