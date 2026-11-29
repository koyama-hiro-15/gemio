"""
登録済みツールセットの閲覧・有効/無効切替・シークレット設定・クォータ上限上書きを行う管理モーダル（ToolsModal）モジュール。
"""

from typing import Any, Callable

from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Static

from gemio.core.tools.loader import ProjectToolCandidate
from gemio.tui.screens.project_tools_trust import ProjectToolsTrustModal
from gemio.tui.screens.secret_input import SecretInputModal


class ToolQuotaEditModal(ModalScreen[tuple[bool, int | None, int | None, bool]]):
    """
    ツールセットの 1ターン上限 / セッション上限 を上書き設定または既定値へ戻すサブモーダル。
    戻り値: `(適用したか, max_per_turn, max_per_session, reset_to_default)`
    """

    def __init__(
        self,
        target_name: str,
        current_turn_limit: int | None,
        current_session_limit: int | None,
    ) -> None:
        super().__init__()
        self.target_name = target_name
        self.current_turn_limit = current_turn_limit
        self.current_session_limit = current_session_limit

    def compose(self) -> ComposeResult:
        turn_str = "" if self.current_turn_limit is None else str(self.current_turn_limit)
        sess_str = "" if self.current_session_limit is None else str(self.current_session_limit)
        with Vertical(classes="modal-dialog"):
            yield Static(
                f"呼び出し回数上限の設定: {self.target_name}",
                markup=False,
                classes="modal-title",
            )
            yield Static(
                "正の整数で上限を指定してください（空欄にすると無制限になります）。",
                markup=False,
            )
            yield Static("1ターンあたりの上限:", markup=False)
            yield Input(
                value=turn_str,
                restrict=r"[0-9]*",
                placeholder="空欄 = 無制限",
                id="quota-edit-turn",
            )
            yield Static("セッションあたりの上限:", markup=False)
            yield Input(
                value=sess_str,
                restrict=r"[0-9]*",
                placeholder="空欄 = 無制限",
                id="quota-edit-session",
            )
            with Horizontal(classes="modal-buttons"):
                yield Button("既定に戻す", id="btn-reset", variant="warning", compact=True)
                yield Button("キャンセル (Esc)", id="btn-cancel", variant="default", compact=True)
                yield Button("保存", id="btn-save", variant="success", compact=True)

    def on_mount(self) -> None:
        self.query_one("#quota-edit-turn", Input).focus()

    @staticmethod
    def _parse_optional_int(raw: str) -> int | None:
        cleaned = raw.strip()
        if not cleaned:
            return None
        return max(1, int(cleaned))

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss((False, None, None, False))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        btn_id = event.button.id or ""
        if btn_id == "btn-cancel":
            self.dismiss((False, None, None, False))
        elif btn_id == "btn-reset":
            self.dismiss((True, None, None, True))
        elif btn_id == "btn-save":
            turn_val = self._parse_optional_int(
                self.query_one("#quota-edit-turn", Input).value
            )
            sess_val = self._parse_optional_int(
                self.query_one("#quota-edit-session", Input).value
            )
            self.dismiss((True, turn_val, sess_val, False))


class ToolsModal(ModalScreen[bool]):
    """
    全登録ツールセットの状態確認、ON/OFF 切替、シークレット設定、クォータ上書き、
    および未ロードのプロジェクトローカルツールの承認ロードを行うモーダル画面。
    """

    def __init__(
        self,
        *,
        list_toolsets_callback: Callable[[], list[dict[str, Any]]],
        toggle_toolset_callback: Callable[[str, bool], bool],
        set_secret_callback: Callable[[str, str], None],
        clear_secret_callback: Callable[[str], bool],
        set_quota_callback: Callable[[str, int | None, int | None], None],
        clear_quota_callback: Callable[[str], None],
        get_skipped_tools_callback: Callable[[], list[tuple[ProjectToolCandidate, str]]]
        | None = None,
        load_skipped_tool_callback: Callable[[str], list[Any]] | None = None,
    ) -> None:
        super().__init__()
        self._list_toolsets_callback = list_toolsets_callback
        self._toggle_toolset_callback = toggle_toolset_callback
        self._set_secret_callback = set_secret_callback
        self._clear_secret_callback = clear_secret_callback
        self._set_quota_callback = set_quota_callback
        self._clear_quota_callback = clear_quota_callback
        self._get_skipped_tools_callback = get_skipped_tools_callback
        self._load_skipped_tool_callback = load_skipped_tool_callback

        self._items_by_name: dict[str, dict[str, Any]] = {}
        self._selected_name: str | None = None
        self._changed: bool = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog-large tools-dialog"):
            yield Static(
                "拡張ツール & ガバナンス管理 (/tools)",
                markup=False,
                classes="modal-title",
            )
            yield DataTable(
                show_row_labels=False,
                zebra_stripes=True,
                cursor_type="row",
                id="tools-table",
                classes="tools-table",
            )
            with VerticalScroll(classes="tools-detail-scroll"):
                yield Static(
                    "ツールセットを選択してください。",
                    markup=False,
                    id="tools-detail",
                )
            with Horizontal(classes="tools-actions-row"):
                yield Button(
                    "有効/無効 切替",
                    id="btn-tool-toggle",
                    variant="primary",
                    compact=True,
                )
                yield Button(
                    "APIキー設定",
                    id="btn-tool-secret",
                    variant="warning",
                    compact=True,
                )
                yield Button(
                    "キー削除",
                    id="btn-tool-secret-clear",
                    variant="default",
                    compact=True,
                )
                yield Button(
                    "上限設定",
                    id="btn-tool-quota",
                    variant="default",
                    compact=True,
                )
                yield Button(
                    "未承認ツール読込",
                    id="btn-tool-load-skipped",
                    variant="warning",
                    compact=True,
                )
            with Horizontal(classes="modal-buttons"):
                yield Button(
                    "閉じる (Esc)",
                    id="btn-close",
                    variant="primary",
                    compact=True,
                )

    def on_mount(self) -> None:
        table = self.query_one("#tools-table", DataTable)
        table.add_columns("状態", "ツールセット", "由来", "承認区分", "シークレット", "数")
        self._reload_table()
        self.query_one("#tools-table", DataTable).focus()

    @staticmethod
    def _origin_label(origin: str) -> str:
        mapping = {
            "builtin": "標準",
            "user_global": "~/.gemio",
            "project_local": ".gemio",
        }
        return mapping.get(origin, origin)

    @staticmethod
    def _approval_label(approval: str) -> str:
        mapping = {
            "read_only": "読取専用",
            "write_local": "ローカル変更",
            "high_risk": "高リスク",
            "external_egress": "外部送信(常時確認)",
        }
        return mapping.get(approval, approval)

    def _reload_table(self) -> None:
        items = self._list_toolsets_callback()
        self._items_by_name = {it["name"]: it for it in items}

        prev_selected = self._selected_name
        table = self.query_one("#tools-table", DataTable)
        table.clear()
        target_row_idx: int | None = None
        for idx, it in enumerate(items):
            state_str = "ON" if it["enabled"] else "OFF"
            req_sec = it["required_secrets"]
            miss_sec = it["missing_secrets"]
            if not req_sec:
                sec_str = "不要"
            elif miss_sec:
                sec_str = f"未設定({len(miss_sec)})"
            else:
                sec_str = "設定済"

            table.add_row(
                state_str,
                it["name"],
                self._origin_label(it["trust_origin"]),
                self._approval_label(it["primary_approval"]),
                sec_str,
                str(len(it["tools"])),
                key=it["name"],
            )
            if prev_selected and it["name"] == prev_selected:
                target_row_idx = idx

        if prev_selected and prev_selected in self._items_by_name:
            target = self._items_by_name[prev_selected]
            self._selected_name = prev_selected
        elif items:
            target = items[0]
            self._selected_name = target["name"]
            target_row_idx = 0
        else:
            target = None
            self._selected_name = None

        if target_row_idx is not None:
            table.move_cursor(row=target_row_idx)

        self._update_detail_and_buttons(target)

    def _update_detail_and_buttons(self, item: dict[str, Any] | None) -> None:
        detail_w = self.query_one("#tools-detail", Static)
        skipped = (
            self._get_skipped_tools_callback()
            if self._get_skipped_tools_callback is not None
            else []
        )
        load_skipped_btn = self.query_one("#btn-tool-load-skipped", Button)
        load_skipped_btn.display = bool(skipped)
        load_skipped_btn.disabled = not bool(skipped)
        if skipped:
            load_skipped_btn.label = f"未承認読込({len(skipped)})"

        if item is None:
            detail_w.update("登録されているツールセットはありません。")
            for bid in (
                "#btn-tool-toggle",
                "#btn-tool-secret",
                "#btn-tool-secret-clear",
                "#btn-tool-quota",
            ):
                self.query_one(bid, Button).disabled = True
            return

        lines = [
            f"[{item['name']}] {'有効 (ON)' if item['enabled'] else '無効 (OFF)'} | 説明: {item['description']}",
        ]
        if item["required_secrets"]:
            sec_parts = [
                f"{k}({'未設定' if k in item['missing_secrets'] else '設定済'})"
                for k in item["required_secrets"]
            ]
            lines.append(f"必要シークレット: {', '.join(sec_parts)}")

        for t in item["tools"]:
            t_lim = "無制限" if t["turn_limit"] is None else f"{t['turn_limit']}回"
            s_lim = "無制限" if t["session_limit"] is None else f"{t['session_limit']}回"
            lines.append(
                f"  • {t['name']} [{self._approval_label(t['approval'])}] "
                f"(ターン: {t['turn_count']}/{t_lim}, セッション: {t['session_count']}/{s_lim}) - {t['summary']}"
            )
        detail_w.update("\n".join(lines))

        self.query_one("#btn-tool-toggle", Button).disabled = False
        has_secrets = bool(item["required_secrets"])
        self.query_one("#btn-tool-secret", Button).disabled = not has_secrets
        has_any_set = has_secrets and (
            len(item["missing_secrets"]) < len(item["required_secrets"])
        )
        self.query_one("#btn-tool-secret-clear", Button).disabled = not has_any_set
        self.query_one("#btn-tool-quota", Button).disabled = item["self_managed_guard"]

    def on_data_table_row_highlighted(
        self,
        event: DataTable.RowHighlighted,
    ) -> None:
        if event.row_key and event.row_key.value is not None:
            name = str(event.row_key.value)
            self._selected_name = name
            self._update_detail_and_buttons(self._items_by_name.get(name))

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(self._changed)

    def _prompt_secrets_sequentially(
        self,
        toolset_name: str,
        secrets: list[str],
        idx: int = 0,
    ) -> None:
        if idx >= len(secrets):
            self._reload_table()
            return
        sec_key = secrets[idx]

        def _on_entered(val: str | None) -> None:
            if val:
                self._set_secret_callback(sec_key, val)
                self._changed = True
                self.app.notify(f"シークレット '{sec_key}' を設定しました。")
            self._prompt_secrets_sequentially(toolset_name, secrets, idx + 1)

        self.app.push_screen(
            SecretInputModal(sec_key, toolset_name=toolset_name),
            callback=_on_entered,
        )

    def _prompt_skipped_sequentially(
        self,
        skipped_list: list[tuple[ProjectToolCandidate, str]],
        idx: int = 0,
    ) -> None:
        if idx >= len(skipped_list):
            self._reload_table()
            return
        cand, status = skipped_list[idx]

        def _on_decided(trusted: bool | None) -> None:
            if trusted and self._load_skipped_tool_callback is not None:
                self._load_skipped_tool_callback(cand.module_name)
                self._changed = True
                self.app.notify(f"拡張ツール '{cand.module_name}' を読み込みました。")
            self._prompt_skipped_sequentially(skipped_list, idx + 1)

        self.app.push_screen(
            ProjectToolsTrustModal(
                cand,
                status=status,
                index=idx + 1,
                total=len(skipped_list),
            ),
            callback=_on_decided,
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        btn_id = event.button.id or ""

        if btn_id == "btn-close":
            self.dismiss(self._changed)
            return

        if btn_id == "btn-tool-load-skipped":
            if self._get_skipped_tools_callback is not None:
                skipped = self._get_skipped_tools_callback()
                if skipped:
                    self._prompt_skipped_sequentially(skipped, 0)
            return

        if not self._selected_name or self._selected_name not in self._items_by_name:
            return
        item = self._items_by_name[self._selected_name]

        if btn_id == "btn-tool-toggle":
            new_state = not item["enabled"]
            if self._toggle_toolset_callback(item["name"], new_state):
                self._changed = True
                self.app.notify(
                    f"ツールセット '{item['name']}' を {'ON' if new_state else 'OFF'} にしました。"
                )
                self._reload_table()
            return

        if btn_id == "btn-tool-secret":
            if item["required_secrets"]:
                self._prompt_secrets_sequentially(
                    item["name"], list(item["required_secrets"]), 0
                )
            return

        if btn_id == "btn-tool-secret-clear":
            removed_any = False
            for k in item["required_secrets"]:
                if self._clear_secret_callback(k):
                    removed_any = True
            if removed_any:
                self._changed = True
                self.app.notify(f"'{item['name']}' のシークレットを削除しました。")
                self._reload_table()
            return

        if btn_id == "btn-tool-quota":
            tools = item["tools"]
            cur_t = tools[0]["turn_limit"] if tools else None
            cur_s = tools[0]["session_limit"] if tools else None

            def _on_quota_edited(
                res: tuple[bool, int | None, int | None, bool] | None,
            ) -> None:
                if not res or not res[0]:
                    return
                _, t_lim, s_lim, is_reset = res
                if is_reset:
                    self._clear_quota_callback(item["name"])
                    for t in item["tools"]:
                        self._clear_quota_callback(t["name"])
                    self.app.notify(f"'{item['name']}' の上限を既定値に戻しました。")
                else:
                    self._set_quota_callback(item["name"], t_lim, s_lim)
                    self.app.notify(f"'{item['name']}' の呼び出し回数上限を更新しました。")
                self._changed = True
                self._reload_table()

            self.app.push_screen(
                ToolQuotaEditModal(item["name"], cur_t, cur_s),
                callback=_on_quota_edited,
            )


__all__ = [
    "ToolQuotaEditModal",
    "ToolsModal",
]
