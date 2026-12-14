"""
AI モデル選択モーダル（ModelSelectModal）モジュール。

キャッシュ済みまたは標準フォールバック一覧を待ち時間ゼロで即時表示しつつ、
バックグラウンドで API から最新のテキスト生成モデル一覧・Thinking対応可否・コンテキスト上限を取得して更新できます。
同一モーダル内に思考の深度（Thinking Depth）プリセット選択 UI を統合し、
モデルと深度の同時変更・深度のみの変更の双方に対応します。
"""

from dataclasses import dataclass
from typing import Callable, Literal

from rich.text import Text
from textual import events, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from gemio.core.models import (
    DEFAULT_THINKING_LEVEL,
    ModelInfo,
    get_fallback_model_catalog,
    get_supported_thinking_levels,
    normalize_thinking_level,
)

# ダイアログ内の固定UI要素の合計行数
# 上下枠線2 + タイトル2 + OptionList下余白1 + Input3
# + 思考深度ラベル2 + プリセット行1 + 注記1 + ヒント2 + ボタン2 = 16
_DIALOG_FIXED_CHROME_ROWS = 16
_DIALOG_MAX_WIDTH = 112
_MIN_OPTION_CELL_WIDTH = 36

_THINKING_NOTE_TEXT = "※ 非対応の値を指定するとAPIエラーとなり処理が中断されます"
_THINKING_BUTTON_PREFIX = "btn-think-"


@dataclass(frozen=True)
class ModelSelectResult:
    """ModelSelectModal の確定結果（選択モデルIDと思考の深度）。"""

    model_id: str | None = None
    thinking_level: str | None = None


class ModelSelectModal(ModalScreen[ModelSelectResult | None]):
    """利用可能モデル一覧（動的カタログ対応）からの選択またはエイリアス直接指定を行うモーダル画面。"""

    def __init__(
        self,
        current_model: str,
        models: list[ModelInfo] | None = None,
        *,
        provider_name: str = "gemini",
        fetch_callback: Callable[[bool], list[ModelInfo]] | None = None,
        auto_fetch: bool = False,
        current_thinking: str = DEFAULT_THINKING_LEVEL,
        initial_focus: Literal["model", "thinking"] = "model",
    ) -> None:
        super().__init__()
        self.current_model: str = current_model
        self.provider_name: str = provider_name
        self._models: list[ModelInfo] = (
            list(models) if models is not None else get_fallback_model_catalog()
        )
        self._fetch_callback = fetch_callback
        self._auto_fetch: bool = auto_fetch
        self._last_avail_cells: int = 0
        self.current_thinking: str = current_thinking
        self._thinking_levels: tuple[str, ...] = get_supported_thinking_levels(
            provider_name
        )
        self._selected_thinking: str = self._normalize_initial_thinking(
            current_thinking
        )
        self.initial_focus: Literal["model", "thinking"] = initial_focus

    # =====================================================================
    # 1. 初期化・レイアウト計算ヘルパー
    # =====================================================================

    def _normalize_initial_thinking(self, raw_thinking: str) -> str:
        """初期思考深度をプロバイダ制約に沿って正規化します（不正値は auto へ退避）。"""
        try:
            return normalize_thinking_level(
                raw_thinking,
                provider=self.provider_name,
            )
        except ValueError:
            return DEFAULT_THINKING_LEVEL

    def _compute_available_option_cells(self, screen_width: int) -> int:
        dlg_width = min(max(int(screen_width * 0.96), 48), _DIALOG_MAX_WIDTH)
        # ダイアログ枠線(2) + 左右padding(4) + OptionList枠線(2) + 項目左右padding(2) + スクロールバー余白(2) = 12
        return max(_MIN_OPTION_CELL_WIDTH, dlg_width - 12)

    def _compute_dialog_height(self, screen_height: int) -> int:
        desired_rows = _DIALOG_FIXED_CHROME_ROWS + max(len(self._models), 3)
        max_rows = max(int(screen_height * 0.94), 16)
        return min(desired_rows, max_rows)

    def _build_option(
        self,
        idx: int,
        info: ModelInfo,
        max_cells: int | None = None,
    ) -> Option:
        line = Text(no_wrap=True)
        marker = "* " if info.model_id == self.current_model else "  "
        line.append(marker, style="bold green")
        if idx <= 9:
            line.append(f"[{idx}] ", style="bold cyan")
        else:
            line.append("    ")
        line.append(info.model_id, style="bold")

        if info.supports_thinking:
            line.append(" [Think]", style="bold magenta")
        ctx_str = info.format_context_limit()
        if ctx_str:
            line.append(f" [{ctx_str}]", style="cyan")

        desc = info.description or info.display_name
        if desc:
            first_line = desc.splitlines()[0].strip()
            if first_line:
                line.append(f" - {first_line}", style="dim")

        if max_cells is not None and max_cells > 0:
            line.truncate(max_cells, overflow="ellipsis")

        return Option(line, id=f"model-idx-{idx - 1}")

    def _title_text(self, *, with_catalog_count: bool = False) -> str:
        """モーダルタイトル文字列（現在モデル・思考深度・任意で取得件数）を生成します。"""
        parts = [f"現在: {self.current_model} / {self._selected_thinking}"]
        if with_catalog_count:
            parts.append(f"利用可能: {len(self._models)}件")
        return f"AIモデル & 思考深度設定 ({' / '.join(parts)})"

    # =====================================================================
    # 2. 画面構築
    # =====================================================================

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog-large", id="model-select-dialog"):
            yield Static(
                self._title_text(),
                markup=False,
                id="model-modal-title",
                classes="modal-title",
            )

            options = [
                self._build_option(idx, info)
                for idx, info in enumerate(self._models, 1)
            ]
            yield OptionList(
                *options,
                id="model-option-list",
                classes="model-select-option-list",
            )
            input_placeholder = (
                "またはモデル名・エイリアス (neon, carbon, argon, hydrogen, lite 等) を直接入力して Enter..."
                if self.provider_name == "gemini"
                else "使用するモデル名 (例: gpt-4o, qwen2.5-coder:14b) を直接入力して Enter..."
            )
            yield Input(
                placeholder=input_placeholder,
                id="model-custom-input",
            )

            yield Static(
                "思考の深度 (Thinking):",
                markup=False,
                id="thinking-section-label",
                classes="thinking-section-label",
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

            hint = (
                "数字(1-9)/Enter:選択 / R:一覧更新 / Tab:直接入力 / Esc:キャンセル"
                if self._fetch_callback is not None
                else "数字(1-9)/Enter:選択 / Tab:直接入力欄へ移動 / Esc:キャンセル"
            )
            yield Static(
                hint,
                markup=False,
                id="model-modal-hint",
                classes="modal-hint",
            )
            with Horizontal(classes="modal-buttons"):
                if self._fetch_callback is not None:
                    yield Button(
                        "一覧更新 (R)",
                        id="btn-refresh",
                        variant="default",
                        compact=True,
                    )
                yield Button(
                    "設定を適用",
                    id="btn-apply-custom",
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
    # 3. マウント・リサイズ・動的カタログ反映
    # =====================================================================

    def _sync_layout_and_options(self, *, rebuild_options: bool = False) -> None:
        if not self.is_mounted or self.app is None:
            return
        screen_w, screen_h = self.app.size
        dlg = self.query_one("#model-select-dialog", Vertical)
        dlg.styles.height = self._compute_dialog_height(screen_h)

        avail_cells = self._compute_available_option_cells(screen_w)
        if rebuild_options or avail_cells != self._last_avail_cells:
            self._last_avail_cells = avail_cells
            opt_list = self.query_one("#model-option-list", OptionList)
            prev_highlight = opt_list.highlighted
            opt_list.clear_options()
            opt_list.add_options(
                [
                    self._build_option(idx, info, max_cells=avail_cells)
                    for idx, info in enumerate(self._models, 1)
                ]
            )
            if (
                prev_highlight is not None
                and 0 <= prev_highlight < len(self._models)
                and not rebuild_options
            ):
                opt_list.highlighted = prev_highlight
            else:
                self._highlight_current_model()

    def on_mount(self) -> None:
        self._sync_layout_and_options(rebuild_options=True)
        self._focus_initial_widget()
        if self._auto_fetch and self._fetch_callback is not None:
            self._refresh_models_in_thread(force_refresh=False)

    def _focus_initial_widget(self) -> None:
        """`initial_focus` に応じてモデル一覧または思考深度ボタンへ初期フォーカスを当てます。"""
        if self.initial_focus == "thinking":
            btn = self._thinking_button(self._selected_thinking)
            if btn is not None:
                btn.focus()
                return
        self.query_one("#model-option-list", OptionList).focus()

    def on_resize(self, event: events.Resize) -> None:
        self._sync_layout_and_options(rebuild_options=False)

    def _highlight_current_model(self) -> None:
        opt_list = self.query_one("#model-option-list", OptionList)
        for idx, info in enumerate(self._models):
            if info.model_id == self.current_model:
                opt_list.highlighted = idx
                return
        if self._models:
            opt_list.highlighted = 0

    @work(thread=True, exclusive=True, group="model_catalog_fetch")
    def _refresh_models_in_thread(self, force_refresh: bool = True) -> None:
        if self._fetch_callback is None:
            return
        try:
            fetched = self._fetch_callback(force_refresh)
        except Exception:
            return
        if self.app is not None and self.is_mounted:
            try:
                self.app.call_from_thread(self._apply_fetched_models, fetched)
            except Exception:
                pass

    def _apply_fetched_models(self, models: list[ModelInfo]) -> None:
        if not self.is_mounted or not models:
            return
        self._models = list(models)
        self._sync_layout_and_options(rebuild_options=True)
        title_w = self.query_one("#model-modal-title", Static)
        title_w.update(self._title_text(with_catalog_count=True))

    # =====================================================================
    # 4. 思考深度選択 UI の状態管理
    # =====================================================================

    def _thinking_button(self, level: str) -> Button | None:
        """指定プリセットに対応する思考深度ボタンを返します（存在しない場合は None）。"""
        target_id = f"{_THINKING_BUTTON_PREFIX}{level}"
        for btn in self.query(Button):
            if btn.id == target_id:
                return btn
        return None

    def _select_thinking_level(self, level: str) -> None:
        """モーダル内の一時選択状態とボタンハイライトのみを更新します（即時確定はしない）。"""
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

    def _handle_thinking_navigation(self, event: events.Key) -> bool:
        """思考深度ボタン上での左右矢印キーによるフォーカス移動を処理します。"""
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
        target_btn = self._thinking_button(target)
        if target_btn is None:
            return False
        event.stop()
        target_btn.focus()
        return True

    # =====================================================================
    # 5. 確定操作（モデル選択 / 直接入力 / 設定適用）
    # =====================================================================

    def _dismiss_with_model(self, model_id: str) -> None:
        self.dismiss(
            ModelSelectResult(
                model_id=model_id,
                thinking_level=self._selected_thinking,
            )
        )

    def _apply_current_selection(self) -> None:
        """[設定を適用] 押下時の確定処理（モデル未入力なら深度のみ変更）。"""
        raw = self.query_one("#model-custom-input", Input).value.strip()
        self.dismiss(
            ModelSelectResult(
                model_id=raw or None,
                thinking_level=self._selected_thinking,
            )
        )

    def on_option_list_option_selected(
        self,
        event: OptionList.OptionSelected,
    ) -> None:
        event.stop()
        opt_id = event.option.id or ""
        if opt_id.startswith("model-idx-"):
            idx = int(opt_id.split("model-idx-", 1)[1])
            if 0 <= idx < len(self._models):
                self._dismiss_with_model(self._models[idx].model_id)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        raw = event.value.strip()
        if raw:
            self._dismiss_with_model(raw)

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(None)
            return

        custom_input = self.query_one("#model-custom-input", Input)
        if self.focused is custom_input:
            return

        if self._handle_thinking_navigation(event):
            return

        lowered = event.key.lower()
        if lowered == "r" and self._fetch_callback is not None:
            event.stop()
            self._refresh_models_in_thread(force_refresh=True)
            return

        if event.key.isdigit():
            idx = int(event.key) - 1
            if 0 <= idx < len(self._models):
                event.stop()
                self._dismiss_with_model(self._models[idx].model_id)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        btn_id = event.button.id or ""
        if btn_id == "btn-cancel":
            self.dismiss(None)
        elif btn_id == "btn-refresh":
            self._refresh_models_in_thread(force_refresh=True)
        elif btn_id.startswith(_THINKING_BUTTON_PREFIX):
            self._select_thinking_level(
                btn_id.removeprefix(_THINKING_BUTTON_PREFIX)
            )
        elif btn_id in {"btn-apply-custom", "btn-apply"}:
            self._apply_current_selection()


__all__ = [
    "ModelSelectModal",
    "ModelSelectResult",
]
