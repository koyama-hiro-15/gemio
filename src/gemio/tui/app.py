"""
Gemio Textual TUI メインアプリケーション（GemioApp）モジュール。

4ゾーンレイアウト（StatusHeader / ChatTimeline / ActivityBar + PromptComposer / Footer）、
ModalScreen 群、コマンドパレット (Ctrl+P)、ワーカースレッド同期ブリッジ、
およびアプリを終了させない安全なターン中断（Esc）を統合管理します。
"""

from pathlib import Path
from typing import Any, Callable

from textual import work
from textual.app import App, ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.screen import ModalScreen
from textual.widgets import Footer, Markdown

from gemio.app import (
    AttachCommand,
    ChatPromptInput,
    ClearCommand,
    CompactCommand,
    CopyCommand,
    EditModeCommand,
    ExitCommand,
    GemioController,
    HelpCommand,
    ModelCommand,
    RedrawCommand,
    RewindCommand,
    SandboxCommand,
    ThinkingCommand,
    TokensCommand,
    StagedAttachment,
    ToolsCommand,
    TrustModeCommand,
    parse_slash_command,
)
from gemio.core.agent import ChatTurnResult
from gemio.core.exceptions import AttachmentSizeLimitError
from gemio.core.models import get_now_time_text
from gemio.project import (
    APPROVAL_MODE_EDIT,
    APPROVAL_MODE_NORMAL,
    APPROVAL_MODE_TRUST,
)
from gemio.tui.bridge import ThreadModalBridge
from gemio.tui.commands_palette import GemioCommandProvider
from gemio.tui.links import (
    ParsedLink,
    can_open_browser,
    can_open_local_file_externally,
    open_local_file_externally,
    open_url_in_browser,
    parse_markdown_link,
)
from gemio.tui.messages import (
    AttachmentPreviewRequested,
    AttachmentRemoveRequested,
    AttachmentsClearRequested,
    CancelTurnRequested,
    CopyTextRequested,
    HeaderBadgeClicked,
    PromptSubmitted,
)
from gemio.tui.screens import (
    ApprovalModal,
    AskUserModal,
    AttachModal,
    FilePreviewModal,
    HelpModal,
    IterationLimitModal,
    LinkActionModal,
    ModelSelectModal,
    ProjectToolsTrustModal,
    SandboxStatusModal,
    SecretInputModal,
    ThinkingSelectModal,
    TokenUsageModal,
    ToolQuotaModal,
    ToolsModal,
    TrustConsentModal,
)
from gemio.tui.widgets import (
    ActivityBar,
    ChatTimeline,
    PromptComposer,
    StatusHeader,
    TurnWidget,
    WelcomeBanner,
)


class GemioApp(App[int]):
    """Gemio のフルスクリーン TUI メインアプリケーション。"""

    TITLE = "Gemio"
    CSS_PATH = "styles/app.tcss"
    COMMANDS = App.COMMANDS | {GemioCommandProvider}

    BINDINGS = [
        Binding("ctrl+q", "quit_app", "終了", priority=True),
        Binding("escape", "cancel_turn", "中断", show=False),
        Binding("pageup", "scroll_timeline_up", "ログ上へ", show=False, priority=True),
        Binding("pagedown", "scroll_timeline_down", "ログ下へ", show=False, priority=True),
        Binding("f1", "show_help", "ヘルプ"),
        Binding("f2", "select_model", "モデル"),
        Binding("f3", "cycle_approval", "承認切替"),
        Binding("f4", "focus_composer", "入力欄"),
        Binding("ctrl+l", "redraw_screen", "再描画", priority=True),
        Binding("f8", "redraw_screen", "再描画", show=False, priority=True),
    ]

    def __init__(
        self,
        controller: GemioController,
        *,
        approval_screen_factory: Callable[[str], ModalScreen[str]] | None = None,
        ask_user_screen_factory: Callable[
            [str, list[str] | None, str], ModalScreen[str]
        ]
        | None = None,
        iteration_limit_screen_factory: Callable[
            [], ModalScreen[tuple[bool, int]]
        ]
        | None = None,
        secret_screen_factory: Callable[[str, str], ModalScreen[str | None]]
        | None = None,
        tool_quota_screen_factory: Callable[
            [str, str, int, int], ModalScreen[tuple[bool, int | None]]
        ]
        | None = None,
        bind_bridge: bool = True,
        run_initial_sandbox_probe: bool = True,
    ) -> None:
        super().__init__()
        self.controller: GemioController = controller
        self._run_initial_sandbox_probe = run_initial_sandbox_probe
        self.bridge = ThreadModalBridge(
            self,
            approval_screen_factory=approval_screen_factory or ApprovalModal,
            ask_user_screen_factory=ask_user_screen_factory or AskUserModal,
            iteration_limit_screen_factory=(
                iteration_limit_screen_factory or IterationLimitModal
            ),
            secret_screen_factory=secret_screen_factory or SecretInputModal,
            tool_quota_screen_factory=tool_quota_screen_factory or ToolQuotaModal,
            on_kill_requested=self._handle_emergency_kill,
        )
        if bind_bridge:
            self.controller.bind_interaction_handler(self.bridge)

    # =====================================================================
    # 1. レイアウト構築 & 起動オンボーディングチェーン
    # =====================================================================

    def compose(self) -> ComposeResult:
        initial_snap = self.controller.get_snapshot()
        yield StatusHeader(initial_snap, id="status-header")
        yield ChatTimeline(initial_snap, id="chat-timeline")
        yield ActivityBar(id="activity-bar")
        yield PromptComposer(id="prompt-composer")
        yield Footer()

    @property
    def status_header(self) -> StatusHeader:
        return self.query_one("#status-header", StatusHeader)

    @property
    def timeline(self) -> ChatTimeline:
        return self.query_one("#chat-timeline", ChatTimeline)

    @property
    def activity_bar(self) -> ActivityBar:
        return self.query_one("#activity-bar", ActivityBar)

    @property
    def composer(self) -> PromptComposer:
        return self.query_one("#prompt-composer", PromptComposer)

    def on_mount(self) -> None:
        self.composer.focus_editor()
        self._sync_attachment_bar()
        for warn in self.controller.startup_warnings:
            self.notify(warn, title="拡張読み込み警告", severity="warning")
        self._run_startup_onboarding()

    def _run_startup_onboarding(self) -> None:
        """起動直後に必要なモーダル（トラスト同意 ➔ 拡張ツールTOFU確認 ➔ サンドボックス検査）を順次実行します。"""
        self._continue_onboarding_trust_consent()

    def _continue_onboarding_trust_consent(self) -> None:
        if self.controller.needs_initial_trust_consent:
            self.push_screen(
                TrustConsentModal(),
                callback=self._on_startup_trust_consented,
            )
            return
        self._continue_onboarding_project_tools()

    def _on_startup_trust_consented(self, consented: bool | None) -> None:
        mode, fallback = self.controller.apply_initial_trust_consent(
            bool(consented)
        )
        self.refresh_status_and_welcome()
        if mode == APPROVAL_MODE_TRUST:
            self.notify(
                "トラストモード（自動承認）を有効化しました。",
                severity="warning",
            )
        elif fallback and mode == APPROVAL_MODE_EDIT:
            self.notify(
                "トラストモードをキャンセルし、エディットモードで起動しました。"
            )
        elif fallback:
            self.notify(
                "トラストモードをキャンセルし、通常承認モードで起動しました。"
            )
        self._continue_onboarding_project_tools()

    def _continue_onboarding_project_tools(
        self,
        total_initial: int | None = None,
    ) -> None:
        pending = self.controller.get_pending_project_tools()
        if not pending:
            self._continue_onboarding_sandbox_probe()
            return

        total = total_initial if total_initial is not None else len(pending)
        current_idx = max(1, total - len(pending) + 1)
        cand, status = pending[0]

        self.push_screen(
            ProjectToolsTrustModal(
                cand,
                status=status,
                index=current_idx,
                total=total,
            ),
            callback=lambda trusted: self._on_project_tool_trust_decided(
                cand.module_name,
                bool(trusted),
                total,
            ),
        )

    def _on_project_tool_trust_decided(
        self,
        module_name: str,
        trusted: bool,
        total: int,
    ) -> None:
        loaded = self.controller.resolve_pending_project_tool(
            module_name,
            trust_and_load=trusted,
        )
        if trusted:
            if loaded:
                self.notify(f"プロジェクト拡張ツール '{module_name}' を読み込みました。")
            else:
                self.notify(
                    f"プロジェクト拡張ツール '{module_name}' の読み込みを完了できませんでした。",
                    severity="warning",
                )
        else:
            self.notify(
                f"プロジェクト拡張ツール '{module_name}' の読み込みをスキップしました（/tools から後で読込可）。",
                severity="warning",
            )
        self.refresh_status()
        self._continue_onboarding_project_tools(total_initial=total)

    def _continue_onboarding_sandbox_probe(self) -> None:
        self.composer.focus_editor()
        if self.controller.config.dev_mode and self._run_initial_sandbox_probe:
            self._probe_startup_sandbox_in_thread()

    @work(thread=True, group="sandbox_probe")
    def _probe_startup_sandbox_in_thread(self) -> None:
        try:
            status = self.controller.inspect_sandbox()
            self.call_from_thread(self._on_startup_sandbox_probed, status)
        except Exception:
            pass

    def _on_startup_sandbox_probed(self, status: dict[str, Any]) -> None:
        warnings = status.get("warnings") or []
        danger_cnt = sum(1 for w in warnings if w.get("level") == "danger")
        warn_cnt = sum(1 for w in warnings if w.get("level") == "warning")

        if danger_cnt > 0:
            # 機密キー露出や未マスク機密ファイルがある場合は即座に診断モーダルを開いて警告
            self.push_screen(SandboxStatusModal(status))
        elif warn_cnt > 0:
            self.notify(
                f"サンドボックス注意項目が {warn_cnt} 件あります（詳細: /sandbox）。",
                severity="warning",
            )

    def refresh_status(self) -> None:
        """コントローラの最新スナップショットで StatusHeader を更新します。"""
        if self.is_mounted:
            self.status_header.update_snapshot(self.controller.get_snapshot())

    def refresh_status_and_welcome(self) -> None:
        """StatusHeader とタイムライン先頭の WelcomeBanner をともに最新スナップショットで更新します。"""
        if not self.is_mounted:
            return
        snap = self.controller.get_snapshot()
        self.status_header.update_snapshot(snap)
        for wb in self.timeline.query(WelcomeBanner):
            wb.update_snapshot(snap)

    def _cleanup_before_shutdown(self) -> None:
        """終了・シャットダウン前に待機中モーダルと稼働中ターンを確実に解除します。"""
        self.bridge.close()
        self.controller.cancel_active_execution()

    def exit(
        self,
        result: int | None = None,
        return_code: int = 0,
        message: Any = None,
    ) -> None:
        self._cleanup_before_shutdown()
        super().exit(result=result, return_code=return_code, message=message)

    async def _shutdown(self) -> None:
        self._cleanup_before_shutdown()
        await super()._shutdown()

    def on_unmount(self) -> None:
        self._cleanup_before_shutdown()

    def _handle_emergency_kill(self) -> None:
        """承認モーダル等で 'k' (Kill) が選択された際の緊急停止・終了処理。"""
        self.bridge.close()
        self.controller.close()
        self.exit(result=1, return_code=1)

    # =====================================================================
    # 2. カスタムメッセージハンドラ
    # =====================================================================

    def on_copy_text_requested(self, message: CopyTextRequested) -> None:
        if not message.text:
            self.notify("コピー対象のテキストが空です。", severity="warning")
            return
        self.copy_to_clipboard(message.text)
        self.notify(f"{message.label}をクリップボードにコピーしました。")

    def on_markdown_link_clicked(self, event: Markdown.LinkClicked) -> None:
        event.stop()
        parsed = parse_markdown_link(
            event.href,
            project_path=self.controller.project_path,
        )
        allow_browser = False
        can_preview = False
        preview_note: str | None = None
        can_open_external = False

        if parsed.kind == "web":
            allow_browser = can_open_browser()
        elif parsed.kind == "local_file":
            if parsed.resolved_path is not None:
                can_preview, _, preview_note = (
                    self.controller.check_local_file_for_preview(
                        parsed.resolved_path
                    )
                )
                can_open_external = can_open_local_file_externally(
                    parsed.resolved_path
                )
            else:
                preview_note = "パスを解決できません。"

        self.push_screen(
            LinkActionModal(
                parsed,
                allow_browser=allow_browser,
                can_preview=can_preview,
                preview_note=preview_note,
                can_open_external=can_open_external,
            ),
            callback=lambda act: self._handle_link_action(parsed, act),
        )

    def _handle_link_action(
        self,
        parsed: ParsedLink,
        action: str | None,
    ) -> None:
        if not action:
            return
        if action == "copy":
            if not parsed.copy_text:
                self.notify("コピー対象が空です。", severity="warning")
                return
            self.copy_to_clipboard(parsed.copy_text)
            self.notify("クリップボードにコピーしました。")
        elif action == "open_browser":
            ok, msg = open_url_in_browser(parsed.raw_href)
            self.notify(msg, severity="information" if ok else "warning")
        elif action == "preview":
            self._open_local_file_preview(parsed)
        elif action == "open_external":
            self._open_local_file_externally(parsed)

    def _open_local_file_preview(self, parsed: ParsedLink) -> None:
        target = parsed.resolved_path or parsed.raw_href
        ok, content_or_err, truncated = self.controller.read_local_file_for_preview(
            target
        )
        if not ok:
            self.notify(content_or_err, severity="warning")
            return
        can_ext = can_open_local_file_externally(parsed.resolved_path)
        self.push_screen(
            FilePreviewModal(
                display_path=parsed.display_path or parsed.display_address,
                content=content_or_err,
                copy_text=parsed.copy_text,
                target_line=parsed.line_number,
                truncated=truncated,
                can_open_external=can_ext,
            ),
            callback=lambda act: (
                self._open_local_file_externally(parsed)
                if act == "open_external"
                else None
            ),
        )

    def _open_local_file_externally(self, parsed: ParsedLink) -> None:
        if parsed.resolved_path is None:
            self.notify("対象のファイルが見つかりません。", severity="warning")
            return
        ok, msg = open_local_file_externally(
            parsed.resolved_path,
            line_number=parsed.line_number,
            suspend_cm=self.suspend,
        )
        self.notify(msg, severity="information" if ok else "warning")

    def on_cancel_turn_requested(self, message: CancelTurnRequested) -> None:
        self.action_cancel_turn()

    def on_attachment_preview_requested(
        self,
        message: AttachmentPreviewRequested,
    ) -> None:
        self._open_attachment_externally(
            message.local_path,
            display_name=message.display_name,
        )

    def on_attachment_remove_requested(
        self,
        message: AttachmentRemoveRequested,
    ) -> None:
        removed = self.controller.unstage_attachment(message.attachment_id)
        self._sync_attachment_bar()
        if removed:
            self.notify("添付を解除しました。")

    def on_attachments_clear_requested(
        self,
        message: AttachmentsClearRequested,
    ) -> None:
        count = self.controller.clear_staged_attachments()
        self._sync_attachment_bar()
        if count:
            self.notify(f"ステージング済みの添付をすべて解除しました（{count}件）。")
        else:
            self.notify("解除対象の添付はありませんでした。")

    def _sync_attachment_bar(self) -> None:
        """コントローラのステージング済み添付一覧を添付バーへ確実に同期します。"""
        if not self.is_mounted:
            return
        self.composer.sync_attachments(self.controller.get_staged_attachments())

    def _handle_attach_command(self, command: AttachCommand) -> None:
        if command.action == "open":
            self.action_attach_file()
            return
        if command.action == "add":
            self._add_attachment_from_path(command.target)
            return
        if command.action == "clear":
            count = self.controller.clear_staged_attachments()
            self._sync_attachment_bar()
            if count:
                self.notify(f"添付をすべて解除しました（{count}件）。")
            else:
                self.notify("解除対象の添付はありませんでした。")

    def _add_attachment_from_path(self, raw_path: str) -> None:
        try:
            staged, warnings = self.controller.stage_attachment_from_path(raw_path)
        except AttachmentSizeLimitError as err:
            self.notify(str(err), severity="error")
            return
        except ValueError as err:
            self.notify(str(err), severity="error")
            return

        self._sync_attachment_bar()
        self.notify(
            f"添付を追加しました: {staged.media.display_name} "
            f"({staged.media.format_size()})"
        )
        for warning in warnings:
            self.notify(warning, severity="warning")

    def _on_attach_modal_closed(self, selected_path: Path | None) -> None:
        if selected_path is not None:
            self._add_attachment_from_path(str(selected_path))
        self.composer.focus_editor()

    def _open_attachment_externally(
        self,
        local_path: Path | None,
        *,
        display_name: str = "",
    ) -> None:
        if local_path is None:
            self.notify(
                "この添付にはローカルパス情報がないため外部プレビューできません。",
                severity="warning",
            )
            return
        if not local_path.exists():
            label = display_name or local_path.name
            self.notify(
                f"添付ファイルが見つかりません（削除された可能性があります）: {label}",
                severity="warning",
            )
            return
        try:
            ok, msg = open_local_file_externally(
                local_path,
                suspend_cm=self.suspend,
                allow_cli_editor=False,
            )
        except Exception:
            ok, msg = False, "外部アプリ/エディタの起動に失敗しました。"
        self.notify(msg, severity="information" if ok else "warning")

    def action_attach_file(self) -> None:
        """ファイルピッカーモーダル（AttachModal）を開いて画像・PDF を添付します。"""
        if self.controller.is_busy:
            self.notify("AI処理中は添付を追加できません。", severity="warning")
            return
        self.push_screen(
            AttachModal(self.controller),
            callback=self._on_attach_modal_closed,
        )

    def on_header_badge_clicked(self, message: HeaderBadgeClicked) -> None:
        if message.target == "sandbox":
            self.action_show_sandbox()
        elif message.target == "approval":
            self.action_cycle_approval()
        elif message.target == "model":
            self.action_select_model()
        elif message.target == "thinking":
            self.action_select_thinking()
        elif message.target == "tokens":
            self.action_show_tokens()

    def on_prompt_submitted(self, message: PromptSubmitted) -> None:
        parsed = parse_slash_command(message.text)
        if parsed is None:
            # 本文が空（または空白のみ）でもステージング済み添付があればチャットターンとして送信する
            if not self.controller.get_staged_attachments():
                return
            if self.controller.is_busy:
                self.notify(
                    "現在AIが処理中です（現在のターンを中断するには Esc を押してください）。",
                    severity="warning",
                )
                return
            self.composer.clear_after_accept()
            self._start_chat_worker("")
            return

        if isinstance(parsed, ExitCommand):
            self.composer.clear_after_accept()
            self.action_quit_app()
            return

        if isinstance(parsed, HelpCommand):
            self.composer.clear_after_accept()
            self.action_show_help()
            return
        if isinstance(parsed, TokensCommand):
            self.composer.clear_after_accept()
            self.action_show_tokens()
            return
        if isinstance(parsed, CopyCommand):
            self.composer.clear_after_accept()
            self.action_copy_last_response()
            return
        if isinstance(parsed, RedrawCommand):
            self.composer.clear_after_accept()
            self.action_redraw_screen()
            return

        if self.controller.is_busy:
            self.notify(
                "現在AIが処理中です（現在のターンを中断するには Esc を押してください）。",
                severity="warning",
            )
            return

        self.composer.clear_after_accept()

        if isinstance(parsed, SandboxCommand):
            self.action_show_sandbox()
        elif isinstance(parsed, ClearCommand):
            if parsed.invalid_args:
                self.notify(
                    f"/clear コマンドに不明な引数 '{parsed.invalid_args}' が指定されました。オプションなしで実行してください。",
                    severity="error",
                )
            else:
                self._execute_clear_session()
        elif isinstance(parsed, EditModeCommand):
            self._execute_edit_mode(parsed.enable)
        elif isinstance(parsed, TrustModeCommand):
            self._execute_trust_mode(parsed.enable)
        elif isinstance(parsed, ModelCommand):
            if parsed.target_model:
                self._switch_model_directly(parsed.target_model)
            else:
                self.action_select_model()
        elif isinstance(parsed, ThinkingCommand):
            if parsed.level:
                self._apply_thinking_level(parsed.level)
            else:
                self.action_select_thinking()
        elif isinstance(parsed, RewindCommand):
            self._execute_rewind(parsed.steps)
        elif isinstance(parsed, CompactCommand):
            self._start_compact_worker(parsed.keep_recent_turns)
        elif isinstance(parsed, ToolsCommand):
            if parsed.action == "enable":
                self._set_toolset_enabled_action(parsed.target, True)
            elif parsed.action == "disable":
                self._set_toolset_enabled_action(parsed.target, False)
            else:
                self.action_show_tools()
        elif isinstance(parsed, AttachCommand):
            self._handle_attach_command(parsed)
        elif isinstance(parsed, ChatPromptInput):
            self._start_chat_worker(parsed.text)

    # =====================================================================
    # 3. 状態変更・セッション操作ヘルパー
    # =====================================================================

    def _switch_model_directly(self, target_model: str) -> None:
        new_model, thinking_reset = self.controller.set_model_and_sync_thinking(
            target_model
        )
        self.refresh_status_and_welcome()
        self.notify(f"AIモデルを切り替えました: {new_model}")
        if thinking_reset:
            self.notify(
                f"Thinking 非対応モデル '{new_model}' へ切り替えたため"
                "思考深度を 'auto' にリセットしました。",
                severity="warning",
            )

    def _apply_thinking_level(self, raw_level: str) -> None:
        """思考の深度（Thinking Depth）を即時適用し、結果を通知します。"""
        try:
            applied, changed, warning = self.controller.set_thinking_level(raw_level)
        except ValueError as err:
            self.notify(str(err), severity="error")
            return
        self.refresh_status_and_welcome()
        if warning:
            self.notify(warning, severity="warning")
        if changed:
            self.notify(f"思考の深度を '{applied}' に設定しました。")
        else:
            self.notify(f"思考の深度はすでに '{applied}' です。")

    def _set_normal_approval_mode(self) -> None:
        _, changed = self.controller.set_approval_mode(APPROVAL_MODE_NORMAL)
        self.refresh_status_and_welcome()
        if changed:
            self.notify("通常承認モード（都度確認）に戻しました。")
        else:
            self.notify("現在はすでに通常承認モードです。")

    def _execute_clear_session(self) -> None:
        if self.controller.is_busy:
            self.notify("AI処理中はセッションをクリアできません。", severity="warning")
            return
        summary = self.controller.clear_session()
        snap = self.controller.get_snapshot()
        self.status_header.update_snapshot(snap)
        self.timeline.reset_timeline(snap)
        self._sync_attachment_bar()
        self.notify(
            f"対話セッションをリセットしました（消去履歴: {summary['cleared_messages']}件）。"
        )

    def _execute_edit_mode(self, enable: bool | None = None) -> None:
        enabled, changed = self.controller.set_edit_mode(enable)
        self.refresh_status_and_welcome()
        if not changed:
            label = "エディットモード" if enabled else "通常承認モード"
            self.notify(f"現在はすでに {label} です。")
            return
        if enabled:
            self.notify(
                "エディットモードを有効化しました（作成・編集は自動承認 / 削除・コマンドは都度確認）。",
                severity="warning",
            )
        else:
            self.notify("通常承認モード（都度確認）に戻しました。")

    def _execute_trust_mode(self, enable: bool | None = None) -> None:
        target = (not self.controller.project.trust_mode) if enable is None else enable
        if not target:
            _, changed = self.controller.set_trust_mode(False)
            self.refresh_status_and_welcome()
            if changed:
                self.notify("通常承認モード（都度確認）に戻しました。")
            else:
                self.notify("現在はすでに通常承認モードです。")
            return

        if self.controller.project.trust_mode:
            self.notify("現在はすでにトラストモードです。")
            return

        self._request_trust_mode_activation()

    def _request_trust_mode_activation(self) -> None:
        self.push_screen(
            TrustConsentModal(),
            callback=self._on_runtime_trust_consent,
        )

    def _on_runtime_trust_consent(self, consented: bool | None) -> None:
        if consented:
            self.controller.set_trust_mode(True)
            self.refresh_status_and_welcome()
            self.notify(
                "トラストモード（自動承認）を有効化しました。",
                severity="warning",
            )
        else:
            self.notify("トラストモードへの切り替えをキャンセルしました。")
        self.composer.focus_editor()

    def _execute_rewind(self, steps: int = 1) -> None:
        if self.controller.is_busy:
            self.notify("AI処理中は巻き戻しできません。", severity="warning")
            return
        removed_turns = self.controller.rewind_turns(steps=steps)
        if not removed_turns:
            self.notify("巻き戻せる対話ターンがありません。", severity="warning")
            return
        self.timeline.remove_last_turns(len(removed_turns))
        self.refresh_status()
        self.notify(f"直近 {len(removed_turns)} ターンを巻き戻しました。")

    # =====================================================================
    # 4. 非同期ワーカー実行（通常対話 / コンテキスト圧縮 / 診断）
    # =====================================================================

    def _start_chat_worker(self, prompt_text: str) -> None:
        staged_snapshot: list[StagedAttachment] = (
            self.controller.get_staged_attachments()
        )
        turn_widget = TurnWidget(prompt_text, attachments=staged_snapshot)
        self.timeline.mount_entry(turn_widget, force_scroll=True)
        self.activity_bar.start_busy("Gemioが思考・実行中...")
        self._run_chat_in_thread(prompt_text, turn_widget)

    @work(thread=True, exclusive=True, group="ai_execution")
    def _run_chat_in_thread(
        self,
        prompt_text: str,
        turn_widget: TurnWidget,
    ) -> None:
        def _on_log(message: str, category: str = "assistant") -> None:
            self.call_from_thread(
                self._apply_turn_log_on_main,
                turn_widget,
                message,
                category,
            )

        try:
            turn_result = self.controller.run_chat_turn(
                prompt_text,
                on_log=_on_log,
            )
            self.call_from_thread(
                self._finalize_turn_on_main,
                turn_widget,
                turn_result,
            )
        except Exception as err:
            self.call_from_thread(
                self._handle_worker_error_on_main,
                turn_widget,
                err,
            )

    def _apply_turn_log_on_main(
        self,
        turn_widget: TurnWidget,
        message: str,
        category: str,
    ) -> None:
        tool_name = turn_widget.append_agent_log(message, category)
        if tool_name:
            self.activity_bar.update_detail(f"Tool: {tool_name}")
        self.refresh_status()
        self.timeline.follow_if_near_bottom()

    def _finalize_turn_on_main(
        self,
        turn_widget: TurnWidget,
        turn_result: ChatTurnResult,
    ) -> None:
        turn_widget.finalize_turn(
            turn_id=turn_result.turn.turn_id,
            response_text=turn_result.response_text,
            thoughts=turn_result.turn.thoughts,
            aborted=turn_result.aborted,
        )
        self.activity_bar.stop_busy()
        self._sync_attachment_bar()
        self.refresh_status()
        self.timeline.follow_if_near_bottom()

    def _handle_worker_error_on_main(
        self,
        turn_widget: TurnWidget,
        error: Exception,
    ) -> None:
        if isinstance(error, AttachmentSizeLimitError):
            err_msg = (
                "**添付ファイルの合計サイズが上限を超えています:**\n\n"
                f"{error}\n\n"
                "ステージング済みの添付は維持されています。"
                "`/compact` で過去の添付を要約整理するか、"
                "添付を解除してから再送してください。"
            )
            self.notify(
                str(error),
                title="添付サイズ上限",
                severity="error",
            )
        else:
            err_msg = (
                f"**予期せぬエラーが発生しました:** `{error}`\n\n"
                "直前までのツール実行結果などの作業状態は維持されています。"
            )
            self.notify(f"エラーが発生しました: {error}", severity="error")
        turn_widget.assistant_card.set_response(
            err_msg,
            timestamp=get_now_time_text(),
            aborted=True,
        )
        self.activity_bar.stop_busy()
        self._sync_attachment_bar()
        self.refresh_status()
        self.timeline.follow_if_near_bottom()

    def _start_compact_worker(self, keep_recent_turns: int) -> None:
        if self.controller.is_busy:
            self.notify("AI処理中はコンテキスト圧縮を実行できません。", severity="warning")
            return
        self.activity_bar.start_busy("古い対話履歴を構造化要約へ圧縮中...")
        self._run_compact_in_thread(keep_recent_turns)

    @work(thread=True, exclusive=True, group="ai_execution")
    def _run_compact_in_thread(self, keep_recent_turns: int) -> None:
        try:
            comp_res = self.controller.compact_context(
                keep_recent_turns=keep_recent_turns
            )
            self.call_from_thread(self._finalize_compact_on_main, comp_res)
        except Exception as err:
            self.call_from_thread(self._handle_compact_error_on_main, err)

    def _finalize_compact_on_main(self, comp_res) -> None:
        self.activity_bar.stop_busy()
        self.refresh_status()
        if not comp_res.compacted:
            self.notify(comp_res.reason or "圧縮対象のターンがありません。")
            return
        if comp_res.summary_text:
            self.timeline.append_summary_card(
                comp_res.summary_text,
                summarized_turns=comp_res.summarized_turns,
                retained_turns=comp_res.retained_turns,
            )
            self.notify(
                f"古い {comp_res.summarized_turns} ターンを要約圧縮し、タイムラインにサマリを挿入しました（直近 {comp_res.retained_turns} ターンを保持）。"
            )
            return
        self.notify(
            f"古い {comp_res.summarized_turns} ターンを要約圧縮しました（直近 {comp_res.retained_turns} ターンを保持）。"
        )

    def _handle_compact_error_on_main(self, error: Exception) -> None:
        self.activity_bar.stop_busy()
        self.notify(
            f"コンテキスト圧縮中にエラーが発生しました: {error}",
            severity="error",
        )

    @work(thread=True, exclusive=True, group="sandbox_inspect")
    def _inspect_sandbox_for_modal_in_thread(self) -> None:
        try:
            status = self.controller.inspect_sandbox()
            self.call_from_thread(
                lambda st: self.push_screen(SandboxStatusModal(st)),
                status,
            )
        except Exception as err:
            self.call_from_thread(
                self.notify,
                f"サンドボックス診断エラー: {err}",
                severity="error",
            )

    # =====================================================================
    # 5. キーバインド・モーダルアクション群
    # =====================================================================

    def action_cancel_turn(self) -> None:
        """AI実行中のみ、アプリを終了させずに現在のターンと子プロセスを中断します。"""
        if len(self.screen_stack) > 1:
            return
        if self.controller.is_busy:
            self.bridge.cancel_all_pending()
            self.controller.cancel_active_execution()
            self.notify(
                "現在のターンを中断しています...",
                severity="warning",
            )

    def action_copy_last_response(self) -> None:
        """直近のAI回答をクリップボードへコピーします。"""
        if len(self.screen_stack) > 1:
            return
        last_resp = self.controller.get_last_assistant_response()
        if not last_resp:
            self.notify("コピー可能な直近のAI回答がありません。", severity="warning")
            return
        self.copy_to_clipboard(last_resp)
        self.notify("直近のAI回答をクリップボードにコピーしました。")

    def action_redraw_screen(self) -> None:
        """端末画面を強制再初期化・再描画し、表示崩れを復旧します。"""
        try:
            with self.suspend():
                pass
        except SuspendNotSupported:
            pass
        for scr in self.screen_stack:
            scr.refresh(repaint=True, layout=True)
        self.refresh(repaint=True, layout=True)
        self.notify("画面を再描画しました。")

    def action_focus_composer(self) -> None:
        """プロンプト入力エディタへフォーカスを移動します。"""
        if len(self.screen_stack) > 1:
            return
        self.composer.focus_editor()

    def action_scroll_timeline_up(self) -> None:
        """入力欄にフォーカスしたままタイムラインを1ページ上へスクロールします。"""
        self.timeline.scroll_page_up(animate=False)

    def action_scroll_timeline_down(self) -> None:
        """入力欄にフォーカスしたままタイムラインを1ページ下へスクロールします。"""
        self.timeline.scroll_page_down(animate=False)

    def action_cycle_approval(self) -> None:
        """承認モードを切り替えます（通常 ⇄ エディット。トラスト中なら通常へ戻す）。"""
        curr = self.controller.project.approval_mode
        if curr == APPROVAL_MODE_NORMAL:
            self._execute_edit_mode(True)
        else:
            self._set_normal_approval_mode()

    def action_show_help(self) -> None:
        """ヘルプモーダルを開きます。"""
        self.push_screen(HelpModal())

    def _set_toolset_enabled_action(self, target: str, enabled: bool) -> None:
        if self.controller.is_busy:
            self.notify("AI処理中はツール設定を変更できません。", severity="warning")
            return
        if not self.controller.set_toolset_enabled(target, enabled):
            self.notify(
                f"指定されたツールセット '{target}' が見つかりませんでした。",
                severity="warning",
            )
            return
        state_str = "有効 (ON)" if enabled else "無効 (OFF)"
        self.notify(f"ツールセット '{target}' を {state_str} にしました。")

    def action_show_tools(self) -> None:
        """拡張ツール管理モーダルを開きます。"""
        if self.controller.is_busy:
            self.notify("AI処理中はツール管理を開けません。", severity="warning")
            return
        self.push_screen(
            ToolsModal(
                list_toolsets_callback=self.controller.list_toolsets_status,
                toggle_toolset_callback=self.controller.set_toolset_enabled,
                set_secret_callback=self.controller.set_tool_secret,
                clear_secret_callback=self.controller.clear_tool_secret,
                set_quota_callback=lambda name, t_lim, s_lim: (
                    self.controller.set_tool_quota_override(
                        name,
                        max_per_turn=t_lim,
                        max_per_session=s_lim,
                    )
                ),
                clear_quota_callback=self.controller.clear_tool_quota_override,
                get_skipped_tools_callback=self.controller.get_skipped_project_tools,
                load_skipped_tool_callback=lambda mod: (
                    self.controller.load_skipped_project_tool(mod, trust_and_load=True)
                ),
                reconnect_mcp_callback=self.controller.reconnect_mcp_server,
            ),
            callback=self._on_tools_modal_closed,
        )

    def _on_tools_modal_closed(self, _changed: bool | None) -> None:
        self.refresh_status()
        self.composer.focus_editor()

    def action_select_model(self) -> None:
        """AIモデル選択モーダルを開きます。"""
        provider_name = self.controller.config.provider
        self.push_screen(
            ModelSelectModal(
                self.controller.current_model,
                models=self.controller.get_cached_models(),
                provider_name=provider_name,
                fetch_callback=lambda force: self.controller.fetch_available_models(
                    force_refresh=force
                ),
                auto_fetch=not self.controller.has_cached_models,
            ),
            callback=self._on_model_selected,
        )

    def _on_model_selected(self, model_id: str | None) -> None:
        if not model_id:
            self.composer.focus_editor()
            return

        new_model, thinking_reset = self.controller.set_model_and_sync_thinking(
            model_id
        )
        self.refresh_status_and_welcome()
        self.notify(f"AIモデルを切り替えました: {new_model}")
        if thinking_reset:
            self.notify(
                f"Thinking 非対応モデル '{new_model}' へ切り替えたため"
                "思考深度を 'auto' にリセットしました。",
                severity="warning",
            )
        self.composer.focus_editor()

    def action_select_thinking(self) -> None:
        """思考の深度（Thinking Depth）選択モーダルを開きます。"""
        self.push_screen(
            ThinkingSelectModal(
                self.controller.current_model,
                current_thinking=self.controller.thinking_level,
                provider_name=self.controller.config.provider,
            ),
            callback=self._on_thinking_selected,
        )

    def _on_thinking_selected(self, level: str | None) -> None:
        if level is not None:
            self._apply_thinking_level(level)
        self.composer.focus_editor()

    def action_show_tokens(self) -> None:
        """トークン使用量・コンテキスト診断モーダルを開きます。"""
        self.push_screen(
            TokenUsageModal(self.controller.get_token_usage()),
            callback=self._on_token_modal_closed,
        )

    def _on_token_modal_closed(self, action: str | None) -> None:
        if action == "clear":
            self._execute_clear_session()
        self.composer.focus_editor()

    def action_show_sandbox(self) -> None:
        """サンドボックス・ワークスペース保護診断モーダルを開きます。"""
        if not self.controller.config.dev_mode:
            self.push_screen(
                SandboxStatusModal(self.controller.inspect_sandbox())
            )
            return
        self._inspect_sandbox_for_modal_in_thread()

    def action_quit_app(self) -> None:
        """稼働中の子プロセスや待機モーダルをクリーンアップして TUI を終了します。"""
        self.bridge.close()
        self.controller.close()
        self.exit(result=0, return_code=0)


__all__ = [
    "GemioApp",
]
