"""
AI モデル選択モーダル（ModelSelectModal）モジュール。

キャッシュ済みまたは標準フォールバック一覧を待ち時間ゼロで即時表示しつつ、
バックグラウンドで API から最新のモデル一覧を取得して更新します。
入力欄を検索・絞り込みとモデル名直接入力の双方に使用し、
`textual.fuzzy.Matcher` によるリアルタイムファジー検索・表示件数上限・固定高さ・
入力欄主導のキーボード操作を提供します。
"""

from typing import Callable

from textual import events, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.content import Content, Span
from textual.fuzzy import Matcher
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from gemio.core.models import (
    ModelInfo,
    get_fallback_model_catalog,
    sort_model_catalog,
)

MAX_DISPLAYED_MODELS = 100

_DIALOG_MAX_WIDTH = 112
_MIN_OPTION_CELL_WIDTH = 36
_DIALOG_MIN_HEIGHT = 16
_DIALOG_MAX_HEIGHT = 32

_STATUS_NO_MATCH = "一致するモデルがありません（Enter で入力名をそのまま適用できます）"
_STATUS_FETCH_FAILED = (
    "モデル一覧の取得に失敗しました（入力欄からモデル名を直接指定できます）"
)


class ModelSelectModal(ModalScreen[str | None]):
    """利用可能モデル一覧（動的カタログ対応）からの選択またはモデル名直接指定を行うモーダル画面。"""

    def __init__(
        self,
        current_model: str,
        models: list[ModelInfo] | None = None,
        *,
        provider_name: str = "gemini",
        fetch_callback: Callable[[bool], list[ModelInfo]] | None = None,
        auto_fetch: bool = False,
    ) -> None:
        super().__init__()
        self.current_model: str = current_model
        self.provider_name: str = provider_name
        initial_models = (
            list(models) if models is not None else get_fallback_model_catalog()
        )
        self._all_models: list[ModelInfo] = self._order_models(initial_models)
        self._fetch_callback = fetch_callback
        self._auto_fetch: bool = auto_fetch
        self._last_avail_cells: int = 0

        self._filter_query: str = ""
        self._visible_models: list[ModelInfo] = []
        self._visible_matcher: Matcher | None = None
        self._filtered_total: int = len(self._all_models)
        self._fetch_failed: bool = False

        # 入力欄へのプログラム反映（候補選択）時に再絞り込みを抑止するための状態
        self._syncing_input_from_list: bool = False
        self._programmatic_input_value: str | None = None

    # =====================================================================
    # 1. 並び順・レイアウト計算ヘルパー
    # =====================================================================

    def _order_models(self, models: list[ModelInfo]) -> list[ModelInfo]:
        """未検索時の基本並び順をプロバイダに応じて整列します。"""
        if self.provider_name == "gemini":
            return sort_model_catalog(list(models))
        return sorted(models, key=lambda m: (m.model_id.lower(), m.model_id))

    def _compute_available_option_cells(self, screen_width: int) -> int:
        dlg_width = min(max(int(screen_width * 0.96), 48), _DIALOG_MAX_WIDTH)
        # ダイアログ枠線(2) + 左右padding(4) + OptionList枠線(2) + 項目左右padding(2) + スクロールバー余白(2) = 12
        return max(_MIN_OPTION_CELL_WIDTH, dlg_width - 12)

    def _compute_dialog_height(self, screen_height: int) -> int:
        """モデル件数に依存しない固定ダイアログ高さ（画面高さのみで決定）を返します。"""
        return max(
            _DIALOG_MIN_HEIGHT,
            min(int(screen_height * 0.85), _DIALOG_MAX_HEIGHT),
        )

    def _input_placeholder(self) -> str:
        if self.provider_name == "gemini":
            return "モデル名を検索、または直接入力して Enter (neon, lite 等)..."
        return "モデル名を検索、または直接入力して Enter (例: gpt-4o)..."

    def _title_text(self) -> str:
        text = (
            f"AIモデル選択 "
            f"(現在: {self.current_model} / 利用可能: {len(self._all_models)}件)"
        )
        if self._fetch_failed:
            text += " / 一覧取得失敗・直接入力可"
        return text

    def _build_option(
        self,
        idx: int,
        info: ModelInfo,
        max_cells: int | None = None,
        matcher: Matcher | None = None,
    ) -> Option:
        line = Content()
        marker = "* " if info.model_id == self.current_model else "  "
        line = line.append_text(marker, style="bold green")

        id_start = len(line)
        line = line.append_text(info.model_id, style="bold")
        if matcher is not None:
            highlighted = matcher.highlight(info.model_id)
            shifted_spans = [
                Span(
                    id_start + span.start,
                    id_start + span.end,
                    span.style,
                )
                for span in highlighted.spans
            ]
            line = line.add_spans(shifted_spans)

        if info.supports_thinking:
            line = line.append_text(" [Think]", style="bold magenta")
        ctx_str = info.format_context_limit()
        if ctx_str:
            line = line.append_text(f" [{ctx_str}]", style="cyan")

        desc = info.description or info.display_name
        if desc:
            first_line = desc.splitlines()[0].strip()
            if first_line:
                line = line.append_text(f" - {first_line}", style="dim")

        if max_cells is not None and max_cells > 0:
            line = line.truncate(max_cells, ellipsis=True)

        return Option(line, id=f"model-idx-{idx}")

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
            yield Input(
                placeholder=self._input_placeholder(),
                id="model-custom-input",
            )
            yield OptionList(
                id="model-option-list",
                classes="model-select-option-list",
            )
            yield Static(
                "",
                markup=False,
                id="model-list-status",
                classes="modal-hint",
            )
            yield Static(
                "入力:絞り込み / ↑↓:候補選択 / Enter:適用 / Tab:一覧へ移動 / Esc:キャンセル",
                markup=False,
                id="model-modal-hint",
                classes="modal-hint",
            )
            with Horizontal(classes="modal-buttons"):
                if self._fetch_callback is not None:
                    yield Button(
                        "一覧更新",
                        id="btn-refresh",
                        variant="default",
                        compact=True,
                    )
                yield Button(
                    "適用",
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
    # 3. マウント・リサイズ・絞り込み描画
    # =====================================================================

    def on_mount(self) -> None:
        self._sync_layout_and_options(rebuild_options=True)
        self.query_one("#model-custom-input", Input).focus()
        if self._auto_fetch and self._fetch_callback is not None:
            self._refresh_models_in_thread(force_refresh=False)

    def on_resize(self, event: events.Resize) -> None:
        self._sync_layout_and_options(rebuild_options=False)

    def _sync_layout_and_options(self, *, rebuild_options: bool = False) -> None:
        if not self.is_mounted or self.app is None:
            return
        screen_w, screen_h = self.app.size
        dlg = self.query_one("#model-select-dialog", Vertical)
        dlg.styles.height = self._compute_dialog_height(screen_h)

        avail_cells = self._compute_available_option_cells(screen_w)
        if rebuild_options or avail_cells != self._last_avail_cells:
            self._last_avail_cells = avail_cells
            self._rebuild_options(avail_cells)

    def _compute_filtered_models(
        self,
    ) -> tuple[list[ModelInfo], int, Matcher | None]:
        """現在の検索クエリに基づく表示対象（上限適用後）・全一致件数・Matcher を返します。"""
        query = self._filter_query
        if not query:
            ordered = list(self._all_models)
            matcher = None
        else:
            matcher = Matcher(query)
            scored: list[tuple[int, int, ModelInfo]] = []
            for idx, info in enumerate(self._all_models):
                haystack = (
                    f"{info.model_id} {info.description} {info.display_name}"
                )
                score = matcher.match(haystack)
                if score > 0:
                    scored.append((-score, idx, info))
            scored.sort(key=lambda item: (item[0], item[1]))
            ordered = [info for _, _, info in scored]

        total = len(ordered)
        visible = ordered[:MAX_DISPLAYED_MODELS]
        return visible, total, matcher

    def _rebuild_options(self, avail_cells: int) -> None:
        visible, total, matcher = self._compute_filtered_models()
        self._visible_models = visible
        self._filtered_total = total
        self._visible_matcher = matcher

        opt_list = self.query_one("#model-option-list", OptionList)
        opt_list.clear_options()
        opt_list.add_options(
            [
                self._build_option(idx, info, avail_cells, matcher)
                for idx, info in enumerate(visible)
            ]
        )
        self._highlight_after_rebuild()
        self._update_title()
        self._update_status()

    def _highlight_after_rebuild(self) -> None:
        if not self._visible_models:
            return
        opt_list = self.query_one("#model-option-list", OptionList)
        target = 0
        scroll = False
        if not self._filter_query:
            for idx, info in enumerate(self._visible_models):
                if info.model_id == self.current_model:
                    target = idx
                    scroll = True
                    break
        opt_list.highlighted = target
        if scroll:
            self.call_after_refresh(self._scroll_to_highlight_safe)

    def _scroll_to_highlight_safe(self) -> None:
        try:
            self.query_one("#model-option-list", OptionList).scroll_to_highlight()
        except Exception:
            pass

    def _update_title(self) -> None:
        try:
            title_w = self.query_one("#model-modal-title", Static)
        except Exception:
            return
        title_w.update(self._title_text())

    def _update_status(self) -> None:
        try:
            status_w = self.query_one("#model-list-status", Static)
        except Exception:
            return
        if self._filter_query and self._filtered_total == 0:
            text = _STATUS_NO_MATCH
        elif self._fetch_failed:
            text = _STATUS_FETCH_FAILED
        elif self._filtered_total > MAX_DISPLAYED_MODELS:
            text = (
                f"上位 {MAX_DISPLAYED_MODELS} 件を表示中"
                f"（全 {self._filtered_total} 件・入力で絞り込み可能）"
            )
        else:
            text = ""
        status_w.update(text)

    # =====================================================================
    # 4. バックグラウンド取得
    # =====================================================================

    @work(thread=True, exclusive=True, group="model_catalog_fetch")
    def _refresh_models_in_thread(self, force_refresh: bool = True) -> None:
        if self._fetch_callback is None:
            return
        fetched: list[ModelInfo] | None
        try:
            fetched = self._fetch_callback(force_refresh)
        except Exception:
            fetched = None
        if self.app is not None and self.is_mounted:
            try:
                self.app.call_from_thread(self._apply_fetched_models, fetched)
            except Exception:
                pass

    def _apply_fetched_models(self, fetched: list[ModelInfo] | None) -> None:
        if not self.is_mounted:
            return
        if not fetched or all(not info.is_dynamic for info in fetched):
            self._fetch_failed = True
            self._update_title()
            self._update_status()
            return

        self._fetch_failed = False
        self._all_models = self._order_models(list(fetched))
        if self.app is not None:
            avail_cells = self._compute_available_option_cells(self.app.size[0])
            self._last_avail_cells = avail_cells
            self._rebuild_options(avail_cells)

    # =====================================================================
    # 5. 入力・キーボード・マウス操作
    # =====================================================================

    def on_input_changed(self, event: Input.Changed) -> None:
        if self._syncing_input_from_list:
            return
        if (
            self._programmatic_input_value is not None
            and event.value == self._programmatic_input_value
        ):
            return
        self._programmatic_input_value = None
        self._filter_query = event.value.strip()
        if not self.is_mounted or self.app is None:
            return
        avail_cells = self._compute_available_option_cells(self.app.size[0])
        self._last_avail_cells = avail_cells
        self._rebuild_options(avail_cells)

    def _move_highlight_from_input(self, key: str) -> None:
        """入力欄フォーカス時の上下キーで候補を移動し、モデル名を入力欄へ反映します。"""
        count = len(self._visible_models)
        if count == 0:
            return
        opt_list = self.query_one("#model-option-list", OptionList)
        current = opt_list.highlighted
        if current is None:
            target = 0 if key == "down" else count - 1
        else:
            step = 1 if key == "down" else -1
            target = (current + step) % count
        opt_list.highlighted = target

        model_id = self._visible_models[target].model_id
        custom_input = self.query_one("#model-custom-input", Input)
        self._syncing_input_from_list = True
        try:
            custom_input.value = model_id
            custom_input.cursor_position = len(model_id)
        finally:
            self._syncing_input_from_list = False
            self._programmatic_input_value = model_id

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        raw = event.value.strip()
        if raw:
            self.dismiss(raw)

    def on_option_list_option_selected(
        self,
        event: OptionList.OptionSelected,
    ) -> None:
        event.stop()
        opt_id = event.option.id or ""
        if opt_id.startswith("model-idx-"):
            idx = int(opt_id.split("model-idx-", 1)[1])
            if 0 <= idx < len(self._visible_models):
                self.dismiss(self._visible_models[idx].model_id)

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(None)
            return

        custom_input = self.query_one("#model-custom-input", Input)
        if self.focused is custom_input:
            if event.key in {"up", "down"}:
                self._move_highlight_from_input(event.key)
                event.stop()
                event.prevent_default()
            return

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        btn_id = event.button.id or ""
        if btn_id == "btn-cancel":
            self.dismiss(None)
        elif btn_id == "btn-refresh":
            self._refresh_models_in_thread(force_refresh=True)
        elif btn_id == "btn-apply-custom":
            raw = self.query_one("#model-custom-input", Input).value.strip()
            if raw:
                self.dismiss(raw)


__all__ = [
    "MAX_DISPLAYED_MODELS",
    "ModelSelectModal",
]
