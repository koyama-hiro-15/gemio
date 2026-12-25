import threading
import time
from unittest.mock import patch

import pytest
from rich.console import Console
from textual import events
from textual.app import ComposeResult
from textual.screen import ModalScreen
from textual.widgets import Collapsible, Footer, Static, TextArea

from gemio.app import AppConfig, GemioController
from gemio.core.llm_types import LLMResponse
from gemio.tui import GemioApp
from tests.helpers.fake_client import FakeLLMClient
from gemio.tui.widgets import (
    ActivityBar,
    ChatTimeline,
    PromptComposer,
    StatusHeader,
    SummaryCard,
    TurnWidget,
)

pytestmark = pytest.mark.tui


def _render_widget_plain(widget, width: int = 80) -> str:
    """Textual Static ウィジェットの render() 出力をプレーンテキスト化して検証します。"""
    console = Console(width=width, record=True)
    console.print(widget.render())
    return console.export_text()


async def _wait_for_screen(app, pilot, screen_type, timeout: float = 10.0):
    """指定の ModalScreen が表示・マウントされるまで実時間タイムアウト付きで待機します。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if isinstance(app.screen, screen_type):
            await pilot.pause()
            return app.screen
        await pilot.pause(0.02)
    raise AssertionError(
        f"{screen_type.__name__} did not appear within {timeout}s "
        f"(current screen: {type(app.screen).__name__})"
    )


async def _wait_for_condition(pilot, predicate, timeout: float = 10.0, desc: str = "condition"):
    """任意の条件が真になるまで実時間タイムアウト付きで待機します。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await pilot.pause(0.02)
    raise AssertionError(f"{desc} was not satisfied within {timeout}s")


class _DummyApprovalModal(ModalScreen[str]):
    """ThreadModalBridge の往復同期動作を検証するための軽量テストモーダル。"""

    def __init__(self, desc: str) -> None:
        super().__init__()
        self.desc = desc

    def compose(self) -> ComposeResult:
        yield Static(self.desc, markup=False)

    def on_key(self, event: events.Key) -> None:
        if event.key in {"y", "n", "a", "k"}:
            event.stop()
            self.dismiss(event.key)


async def test_tui_layout_80x24_and_composer_keybindings(tmp_path):
    """
    最小画面サイズ (80x24) で4ゾーンすべてが正常にマウントされ、
    F7->Backspace (全選択消去・Undo可能) および F4 (エディタへフォーカス移動) が動作すること
    """
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        assert app.query_one(StatusHeader) is not None
        assert app.query_one(ChatTimeline) is not None
        assert app.query_one(ActivityBar) is not None
        assert app.query_one(PromptComposer) is not None
        assert app.query_one(Footer) is not None

        f4_bindings = [b for b in app.BINDINGS if b.key == "f4" and b.show]
        assert len(f4_bindings) == 1

        editor = app.composer.editor
        assert app.focused is editor
        assert editor.placeholder == " プロンプトまたはコマンド (/help 等) を入力..."
        rendered_first_line = "".join(seg.text for seg in editor.render_line(0))
        assert rendered_first_line.startswith(" プロンプト")

        editor.insert("1行目のテキスト\n2行目のテキスト")
        await pilot.pause()
        assert "1行目のテキスト" in editor.text

        await pilot.press("f7")
        await pilot.press("backspace")
        await pilot.pause()
        assert editor.text == ""

        await pilot.press("ctrl+z")
        await pilot.pause()
        assert editor.text == "1行目のテキスト\n2行目のテキスト"

        await pilot.press("ctrl+y")
        await pilot.pause()
        assert editor.text == ""

        app.timeline.focus()
        await pilot.pause()
        assert app.focused is app.timeline

        await pilot.press("f4")
        await pilot.pause()
        assert app.focused is editor


async def test_user_prompt_renders_raw_plain_text_while_assistant_renders_markdown_and_tools_collapse(
    tmp_path,
):
    """
    1. UserMessageCard が Markdown や Rich マークアップを一切解釈せず生テキストをそのまま表示すること
    2. ツール呼び出しが ActivityGroup (折りたたみ状態) に格納されること
    3. AssistantMessageCard が Markdown で回答を表示し、/rewind で末尾ターンが除去されること
    """
    from gemio.core.llm_types import LLMResponse, ToolCall
    from tests.helpers.fake_client import FakeLLMClient

    factory = FakeLLMClient.make_factory(
        responses=[
            LLMResponse(tool_calls=[ToolCall(name="get_current_datetime", arguments={})]),
            LLMResponse(text="確認結果: **すべて正常** です。"),
        ]
    )
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=factory)

    raw_tricky_prompt = (
        "# 見出し記号\n"
        "def __init__(self): *斜体にならない* [bold red]タグ保持[/bold red] <tag>"
    )

    app = GemioApp(ctrl)
    async with app.run_test(size=(80, 24)) as pilot:
        app.composer.editor.insert(raw_tricky_prompt)
        await pilot.press("ctrl+j")
        await app.workers.wait_for_complete()
        await pilot.pause()

        turns = list(app.timeline.query(TurnWidget))
        assert len(turns) == 1
        turn_w = turns[0]

        body_static = turn_w.user_card.query_one(".user-prompt-body", Static)
        rendered_user = _render_widget_plain(body_static, width=100)
        assert "# 見出し記号" in rendered_user
        assert "def __init__(self):" in rendered_user
        assert "*斜体にならない*" in rendered_user
        assert "[bold red]タグ保持[/bold red]" in rendered_user
        assert "<tag>" in rendered_user

        assert turn_w.activity_group.display is True
        collapsible = turn_w.activity_group.query_one(Collapsible)
        assert collapsible.collapsed is True
        assert "get_current_datetime" in str(collapsible.title)

        assert turn_w.assistant_card.display is True
        assert turn_w.assistant_card.response_text == "確認結果: **すべて正常** です。"

        with patch.object(app, "copy_to_clipboard") as mock_copy:
            app.composer.editor.insert("/cp")
            await pilot.press("ctrl+j")
            await pilot.pause()
            mock_copy.assert_called_once_with("確認結果: **すべて正常** です。")

        app.composer.editor.insert("/rewind")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert len(list(app.timeline.query(TurnWidget))) == 0


async def test_slash_commands_header_updates_and_clear_invalid_args(tmp_path):
    """
    1. ヘッダーにWeb検索バッジ(#hdr-web)が存在せず、/edit と /model が即時ヘッダーに反映されること
    2. /clear --all 等の廃止オプション指定時はエラー通知され、セッションがリセットされないこと
    3. 引数なしの /clear でセッションが正常リセットされること
    """
    from gemio.core.context import ChatTurn
    from gemio.core.llm_types import ChatMessage

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    ctrl.chat_session.history.append_turn(
        ChatTurn(
            turn_id="t1",
            user_prompt="テスト",
            contents=[ChatMessage.user("テスト"), ChatMessage.assistant("応答")],
            assistant_response="応答",
        )
    )
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        assert len(app.status_header.query("#hdr-web")) == 0

        # /edit と /model の即時ヘッダー更新
        app.composer.editor.insert("/edit on")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert app.status_header.snapshot.approval_badge_text == "EDIT"

        app.composer.editor.insert("/model argon")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert app.status_header.snapshot.current_model == "gemini-4-argon"

        # /clear --all は廃止オプションのためエラーになり、履歴が消えないこと
        app.composer.editor.insert("/clear --all")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert ctrl.chat_session.history.turn_count == 1

        # 引数なしの /clear で履歴がリセットされること
        app.composer.editor.insert("/clear")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert ctrl.chat_session.history.turn_count == 0


async def test_thread_modal_bridge_and_esc_safe_turn_cancel(tmp_path):
    """
    1. ワーカースレッドでの承認確認時に ThreadModalBridge が ModalScreen を表示し、
       メインスレッドをフリーズさせずに結果 ('y') をワーカースレッドへ返せること
    2. AI処理中の Esc キー押下でアプリを終了させず進行中ターンのみを中断できること
    """
    from gemio.core.llm_types import LLMResponse, ToolCall
    from tests.helpers.fake_client import FakeLLMClient

    started = threading.Event()
    unblock = threading.Event()

    def slow_generate(msgs, cfg, model):
        started.set()
        unblock.wait(timeout=2.0)
        return LLMResponse(text="遅れて届いた応答")

    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="write_file",
                        arguments={"file_path": "hello.txt", "content": "Hello TUI!"},
                    )
                ]
            ),
            LLMResponse(text="ファイルを作成しました。"),
        ],
    )
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=factory)
    target_file = tmp_path / "hello.txt"

    app = GemioApp(
        ctrl,
        approval_screen_factory=lambda desc: _DummyApprovalModal(desc),
    )
    async with app.run_test(size=(80, 24)) as pilot:
        app.composer.editor.insert("hello.txt を作って")
        await pilot.press("ctrl+j")

        await _wait_for_screen(app, pilot, _DummyApprovalModal)

        await pilot.press("y")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert target_file.read_text(encoding="utf-8") == "Hello TUI!"
        assert app.activity_bar.is_busy is False

    created[0].queue_response(slow_generate)
    app2 = GemioApp(ctrl)
    async with app2.run_test(size=(80, 24)) as pilot:
        app2.composer.editor.insert("重い質問")
        await pilot.press("ctrl+j")

        await _wait_for_condition(pilot, started.is_set, desc="worker started")
        assert started.is_set() is True
        assert app2.controller.is_busy is True

        await pilot.press("escape")
        unblock.set()
        await app2.workers.wait_for_complete()
        await pilot.pause()

        assert app2.is_running is True
        assert app2.activity_bar.is_busy is False
        last_turn = app2.controller.chat_session.history.last_turn
        assert last_turn is not None
        assert last_turn.aborted is True


async def test_phase1_layout_header_copy_buttons_collapsible_and_composer_height(tmp_path):
    """
    1. StatusHeader の全バッジが 80x24 画面内に収まって表示されること
    2. UserMessageCard / AssistantMessageCard の Copy ボタンがヘッダー行内に収まること
    3. ActivityGroup 展開時の高さが内容の行数（タイトル1行 + ログ行数）に一致すること
    4. PromptTextArea が改行ごとに即座に1行ずつ伸長すること（border分の2行を考慮）
    """
    from textual.widgets import Button

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()

        hdr = app.status_header
        for wid in (
            "#hdr-project",
            "#hdr-mode",
            "#hdr-approval",
            "#hdr-model",
            "#hdr-tokens",
        ):
            badge = hdr.query_one(wid)
            assert badge.region.width > 0
            assert hdr.region.contains_region(badge.region), f"{wid} がヘッダー外にはみ出しています"

        tw = TurnWidget("hello\nworld")
        app.timeline.mount_entry(tw, force_scroll=True)
        tw.activity_group.add_tool_call("12:00:00", "Tool call: read_file (file_path='a.py')")
        tw.activity_group.add_tool_call("12:00:01", "Tool call: write_file (file_path='b.py')")
        tw.assistant_card.set_response("AI answer", timestamp="12:00:02")
        await pilot.pause()

        for card in (tw.user_card, tw.assistant_card):
            row = card.query_one(".card-header-row")
            copy_btn = card.query_one(".copy-btn", Button)
            assert copy_btn.region.width > 0
            assert row.region.contains_region(copy_btn.region)

        col = tw.activity_group.query_one(Collapsible)
        col.collapsed = False
        await pilot.pause()
        items = tw.activity_group.query_one(".activity-items")
        assert items.region.height == 2
        assert tw.activity_group.region.height == 3

        ed = app.composer.editor
        ed.load_text("line1")
        await pilot.pause()
        assert ed.region.height == 3
        assert ed.content_region.height == 1

        ed.load_text("line1\nline2")
        await pilot.pause()
        assert ed.region.height == 4
        assert ed.content_region.height == 2

        ed.load_text("line1\nline2\nline3")
        await pilot.pause()
        assert ed.region.height == 5
        assert ed.content_region.height == 3


async def test_composer_scrolls_immediately_on_newline_at_max_height(tmp_path):
    """
    PromptTextArea が最大高さ（外寸8行・内寸6行）に達した状態で最下行から改行したとき、
    文字入力を待たずに即座に新しい行へスクロール追従すること
    """
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        editor = app.composer.editor
        editor.insert("1\n2\n3\n4\n5\n6")
        await pilot.pause()
        assert editor.outer_size.height == 8
        assert editor.content_region.height == 6
        assert editor.scroll_y == 0

        for expected_row, expected_scroll in ((6, 1), (7, 2), (8, 3)):
            await pilot.press("enter")
            await pilot.pause()
            assert editor.cursor_location == (expected_row, 0)
            assert editor.max_scroll_y == expected_scroll
            assert editor.scroll_y == expected_scroll


async def test_thinking_model_enables_thoughts_and_displays_in_activity_group(tmp_path):
    """
    supports_thinking()=True のクライアントでは GenerationConfig(include_thoughts=True) が送信され、
    抽出された思考テキストが重複なく ActivityGroup に表示されること
    """
    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        supports_thinking_default=True,
        responses=[
            LLMResponse(
                text="最終的な結論です。",
                thoughts=["問題を段階的に整理します。"],
            )
        ],
    )
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=factory)
    app = GemioApp(ctrl)
    async with app.run_test(size=(80, 24)) as pilot:
        app.composer.editor.insert("推論テスト")
        await pilot.press("ctrl+j")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert len(created[0].generate_calls) == 1
        sent_cfg = created[0].generate_calls[0].config
        assert sent_cfg is not None
        assert sent_cfg.include_thoughts is True

        turns = list(app.timeline.query(TurnWidget))
        assert len(turns) == 1
        ag = turns[0].activity_group
        assert ag.display is True
        assert ag.thought_count == 1
        col = ag.query_one(Collapsible)
        assert "Thinking (1)" in str(col.title)
        assert turns[0].assistant_card.response_text == "最終的な結論です。"


async def test_compact_command_immediately_updates_header_and_token_modal(tmp_path):
    """
    /compact 実行直後（次のプロンプト実行前）に、
    1. StatusHeader の #hdr-tokens（Ctx表示と健全性カラークラス）が即座に更新されること
    2. /tokens で開いた TokenUsageModal のコンテキスト量・会話履歴要素数・要約圧縮回数が即座に更新されていること
    """
    from gemio.core.context import ChatTurn
    from gemio.core.llm_types import ChatMessage, LLMResponse, TokenUsage
    from gemio.tui.screens import TokenUsageModal
    from tests.helpers.fake_client import FakeLLMClient

    def _turn(tid: str, prompt: str, resp: str) -> ChatTurn:
        return ChatTurn(
            turn_id=tid,
            user_prompt=prompt,
            contents=[
                ChatMessage.user(prompt),
                ChatMessage.assistant(resp),
            ],
            assistant_response=resp,
        )

    factory = FakeLLMClient.make_factory(
        responses=[
            LLMResponse(
                text="1. **目的・背景**: 要約された文脈",
                usage=TokenUsage(prompt_tokens=40_000, completion_tokens=200, total_tokens=40_200),
            )
        ],
        count_tokens_result=2_500,
    )
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=factory)

    ctrl.token_tracker.record(
        TokenUsage(prompt_tokens=160_000, completion_tokens=500, total_tokens=160_500),
        source="chat",
    )
    ctrl.chat_session.history.append_turn(_turn("t1", "設計1", "回答1"))
    ctrl.chat_session.history.append_turn(_turn("t2", "設計2", "回答2"))
    ctrl.chat_session.history.append_turn(_turn("t3", "設計3", "回答3"))

    app = GemioApp(ctrl)
    async with app.run_test(size=(100, 28)) as pilot:
        await pilot.pause()

        tok_badge = app.status_header.query_one("#hdr-tokens", Static)
        assert "Ctx:160.0k" in str(tok_badge.render())
        assert tok_badge.has_class("badge-ctx-danger")

        app.composer.editor.insert("/compact 1")
        await pilot.press("ctrl+j")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert "Ctx:2.5k" in str(tok_badge.render())
        assert tok_badge.has_class("badge-ctx-normal")
        assert not tok_badge.has_class("badge-ctx-danger")

        app.composer.editor.insert("/tokens")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert isinstance(app.screen, TokenUsageModal)
        summary_text = _render_widget_plain(
            app.screen.query_one("#token-summary-box", Static)
        )
        assert "2,500 tokens" in summary_text
        assert "快適・余裕あり" in summary_text
        assert "会話履歴要素数: 4 件" in summary_text


async def test_composer_multiline_paste_undo_and_redo_without_crash(tmp_path):
    """
    PromptTextArea（SafeTextArea 継承）において:
    1. 縦スクロールバーが表示される行数の複数行テキストをペーストした直後に Ctrl+Z で Undo しても
       ValueError でクラッシュせず、高さ・カーソル・スクロール位置が初期状態へ戻ること
    2. 続く Ctrl+Y (Redo) / Ctrl+Z (Undo) および F7->Backspace->Ctrl+Z->Ctrl+Y も正常動作すること
    3. 長文の途中行（スクロール位置あり）へ複数行ペーストして Undo した際も、
       スクロール位置がズレずに元の位置へ復元され、SelectionChanged が1回のみ発火すること
    """
    from gemio.tui.widgets import SafeTextArea

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        editor = app.composer.editor
        assert isinstance(editor, SafeTextArea)

        # 1. 空の状態から10行ペースト -> スクロールバー表示 -> Ctrl+Z / Ctrl+Y / Ctrl+Z
        pasted_10 = "\n".join(f"line{i}" for i in range(10))
        await editor._on_paste(events.Paste(pasted_10))
        await pilot.pause()
        assert editor.document.line_count == 10
        assert editor.show_vertical_scrollbar is True

        await pilot.press("ctrl+z")
        await pilot.pause()
        assert editor.text == ""
        assert editor.cursor_location == (0, 0)
        assert editor.outer_size.height == 3
        assert editor.scroll_y == 0
        assert editor.show_vertical_scrollbar is False

        await pilot.press("ctrl+y")
        await pilot.pause()
        assert editor.text == pasted_10
        assert editor.document.line_count == 10

        await pilot.press("ctrl+z")
        await pilot.pause()
        assert editor.text == ""

        # 2. F7 -> Backspace (全選択消去) -> Ctrl+Z -> Ctrl+Y
        await editor._on_paste(events.Paste(pasted_10))
        await pilot.pause()
        await pilot.press("f7")
        await pilot.press("backspace")
        await pilot.pause()
        assert editor.text == ""

        await pilot.press("ctrl+z")
        await pilot.pause()
        assert editor.text == pasted_10

        await pilot.press("ctrl+y")
        await pilot.pause()
        assert editor.text == ""

        # 3. 20行テキストの途中行(15行目, scroll_y=14)に10行ペースト -> Ctrl+Z でスクロール位置がズレないこと
        editor.history.clear()
        base_20 = "\n".join(f"L{i}" for i in range(20))
        editor.insert(base_20)
        await pilot.pause()
        editor.move_cursor((15, 2))
        await pilot.pause()
        editor.scroll_to(0, 14, animate=False, force=True)
        await pilot.pause()
        assert editor.scroll_y == 14

        editor.history.checkpoint()
        await editor._on_paste(events.Paste("\n".join(f"P{i}" for i in range(10))))
        await pilot.pause()
        assert editor.document.line_count == 29

        sel_events = []
        orig_post = editor.post_message

        def _spy_post(msg):
            if isinstance(msg, TextArea.SelectionChanged):
                sel_events.append(msg.selection)
            return orig_post(msg)

        with patch.object(editor, "post_message", side_effect=_spy_post):
            await pilot.press("ctrl+z")
            await pilot.pause()

        assert editor.text == base_20
        assert editor.cursor_location == (15, 2)
        assert editor.scroll_y == 14
        assert len(sel_events) == 1
        assert sel_events[0].end == (15, 2)


async def test_compact_summary_card_insertion_collapsed_lazy_load_copy_and_no_scroll(tmp_path):
    """
    /compact 実行時の SummaryCard 表示仕様を検証:
    1. 要約したターンの直後（残したターンの直前）の境界に挿入されること
    2. 初期状態は折りたたみ（collapsed=True）で、展開前には Markdown が遅延ロードされていないこと
    3. 挿入時にタイムラインのスクロール位置を移動しないこと
    4. 折りたたみ状態でも [Copy] ボタンで要約全文をクリップボードへコピーできること
    5. Collapsible 展開時に Markdown 本文が遅延レンダリングされること
    6. その後の /rewind で保持ターンのみが削除され、SummaryCard が維持されること
    7. retained_turns=0 (/compact 0) の場合はタイムライン末尾へ追加されること
    """
    from textual.widgets import Button, Markdown
    from gemio.core.llm_types import LLMResponse, TokenUsage
    from gemio.tui.widgets import WelcomeBanner
    from tests.helpers.fake_client import FakeLLMClient

    summary_md = (
        "1. **目的・背景**: 要約テストの目的\n"
        "2. **実施済みの作業・変更点**: 3つの手順を確認\n"
        "3. **決定事項・制約条件**: 折りたたみ表示\n"
        "4. **現在の状況・残課題**: 後続確認"
    )
    turn_counter = 0

    def fake_generate(msgs, cfg, model):
        nonlocal turn_counter
        if cfg is not None and "履歴要約スペシャリスト" in cfg.system_instruction:
            return LLMResponse(
                text=summary_md,
                usage=TokenUsage(prompt_tokens=1_000, completion_tokens=100, total_tokens=1_100),
            )
        turn_counter += 1
        long_lines = "\n".join(f"- 回答{turn_counter}の明細行 {i}" for i in range(12))
        return LLMResponse(
            text=f"ターン{turn_counter}の回答:\n{long_lines}",
            usage=TokenUsage(
                prompt_tokens=500 * turn_counter,
                completion_tokens=100,
                total_tokens=500 * turn_counter + 100,
            ),
        )

    factory = FakeLLMClient.make_factory(
        responses=[fake_generate] * 10,
        count_tokens_result=900,
    )
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=factory)

    app = GemioApp(ctrl)
    async with app.run_test(size=(80, 24)) as pilot:
        for idx in range(1, 4):
            app.composer.editor.insert(f"質問{idx}")
            await pilot.press("ctrl+j")
            await app.workers.wait_for_complete()
            await pilot.pause()

        turns_before = list(app.timeline.query(TurnWidget))
        assert len(turns_before) == 3

        # 任意のスクロール位置（最下部ではない位置）へ移動して /compact 1 を実行
        app.timeline.scroll_to(0, 5, animate=False, force=True)
        await pilot.pause()
        scroll_before_compact = app.timeline.scroll_y
        assert scroll_before_compact == 5

        with patch.object(app, "notify", wraps=app.notify) as spy_notify:
            app.composer.editor.insert("/compact 1")
            await pilot.press("ctrl+j")
            await app.workers.wait_for_complete()
            await pilot.pause()

        # スクロール位置が移動していないこと
        assert app.timeline.scroll_y == scroll_before_compact
        assert any(
            "タイムラインにサマリを挿入しました" in str(call.args[0])
            for call in spy_notify.call_args_list
            if call.args
        )

        # タイムラインの子要素順: WelcomeBanner, t1, t2, SummaryCard, t3
        children = list(app.timeline.children)
        assert isinstance(children[0], WelcomeBanner)
        assert isinstance(children[1], TurnWidget)
        assert isinstance(children[2], TurnWidget)
        assert isinstance(children[3], SummaryCard)
        assert isinstance(children[4], TurnWidget)
        assert children[1].prompt_text == "質問1"
        assert children[2].prompt_text == "質問2"
        assert children[4].prompt_text == "質問3"

        summary_card = children[3]
        header_text = _render_widget_plain(
            summary_card.query_one(".card-role-summary", Static), width=80
        )
        assert "Context Summary (2ターン要約 / 直近1ターン保持)" in header_text

        # 初期状態は折りたたみ・Markdown未ロード
        collapsible = summary_card.query_one(Collapsible)
        assert collapsible.collapsed is True
        assert summary_card._markdown_loaded is False

        # ユーザーがスクロールして表示領域に入れた上で、折りたたみ状態でも Copy ボタンで全文コピーできること
        app.timeline.scroll_to_widget(summary_card, animate=False)
        await pilot.pause()
        with patch.object(app, "copy_to_clipboard") as mock_copy:
            await pilot.click(summary_card.query_one(".copy-btn", Button))
            await pilot.pause()
        mock_copy.assert_called_once_with(summary_md)

        # 展開したタイミングで Markdown が遅延レンダリングされること
        collapsible.collapsed = False
        await pilot.pause()
        assert summary_card._markdown_loaded is True
        md_widget = summary_card.query_one(".summary-markdown", Markdown)
        assert "要約テストの目的" in md_widget.source

        # /rewind 1 で保持ターンのみ削除され、SummaryCard は残ること
        await pilot.press("f4")
        app.composer.editor.insert("/rewind 1")
        await pilot.press("ctrl+j")
        await pilot.pause()
        turns_after_rewind = list(app.timeline.query(TurnWidget))
        assert len(turns_after_rewind) == 2
        assert len(list(app.timeline.query(SummaryCard))) == 1

        # 新規ターン追加後に /compact 0（保持ターン0件）を実行すると末尾に挿入されること
        app.composer.editor.insert("質問4")
        await pilot.press("ctrl+j")
        await app.workers.wait_for_complete()
        await pilot.pause()

        app.composer.editor.insert("/compact 0")
        await pilot.press("ctrl+j")
        await app.workers.wait_for_complete()
        await pilot.pause()
        children_after_zero = list(app.timeline.children)
        assert isinstance(children_after_zero[-1], SummaryCard)
        assert len(list(app.timeline.query(SummaryCard))) == 2


# =========================================================================
# 思考の深度（Thinking Depth）設定機能 - TUI ヘッドレステスト
# =========================================================================


def _notify_records(spy) -> list[tuple[str, str]]:
    """`app.notify` スパイから `(メッセージ, severity)` の一覧を取り出します。"""
    records: list[tuple[str, str]] = []
    for call in spy.call_args_list:
        if not call.args:
            continue
        records.append(
            (str(call.args[0]), str(call.kwargs.get("severity", "information")))
        )
    return records


async def test_status_header_and_welcome_banner_reflect_thinking_level_at_80x24(
    tmp_path,
):
    """
    1. 80x24 環境で `#hdr-model` はモデル名のみを表示し、独立バッジ `#hdr-thinking` が
       `(high)` を表示して全バッジがヘッダー領域内に収まること
    2. WelcomeBanner の Model 行直後に `Thinking: <level>` 行が表示されること
    3. `auto` へ戻すと `#hdr-thinking` は控えめな色（badge-thinking-auto）の `(auto)` として常時表示され、バナー行は消えること
    """
    from gemio.tui.widgets import WelcomeBanner

    cfg = AppConfig(project_path=tmp_path, thinking_level="high")
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(thinking_models=["gemini-4-neon"]),
    )
    assert ctrl.thinking_level == "high"
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()

        hdr = app.status_header
        model_badge = hdr.query_one("#hdr-model", Static)
        thinking_badge = hdr.query_one("#hdr-thinking", Static)
        assert str(model_badge.render()) == "gemini-4-neon"
        assert thinking_badge.display is True
        assert str(thinking_badge.render()) == "(high)"
        for wid in (
            "#hdr-project",
            "#hdr-mode",
            "#hdr-approval",
            "#hdr-model",
            "#hdr-thinking",
            "#hdr-tokens",
        ):
            badge = hdr.query_one(wid)
            assert badge.region.width > 0
            assert hdr.region.contains_region(badge.region), (
                f"{wid} がヘッダー外にはみ出しています"
            )

        welcome_text = str(app.query_one(WelcomeBanner).content)
        assert "  Model   : gemini-4-neon\n" in welcome_text
        assert "  Thinking: high\n" in welcome_text

        # auto へ戻すと思考バッジは (auto)（控えめ色）で表示されたまま、バナー行は消えること
        app.composer.editor.insert("/thinking auto")
        await pilot.press("ctrl+j")
        await pilot.pause()

        assert ctrl.thinking_level == "auto"
        assert str(model_badge.render()) == "gemini-4-neon"
        assert thinking_badge.display is True
        assert str(thinking_badge.render()) == "(auto)"
        assert thinking_badge.has_class("badge-thinking-auto") is True
        welcome_text_auto = str(app.query_one(WelcomeBanner).content)
        assert "Thinking:" not in welcome_text_auto
        assert "  Model   : gemini-4-neon\n" in welcome_text_auto


async def test_thinking_command_immediate_update_invalid_value_and_unsupported_model(
    tmp_path,
):
    """
    1. `/thinking <level>` / `/think <level>` で即時更新され、ヘッダー・バナーへ反映されること
    2. 同一値の再指定では「すでに設定済み」通知になること
    3. 不正値・Gemini 非対応値（none/max）はエラー通知のみで設定が変わらないこと
    4. Gemini の Thinking 非対応モデル使用中は `auto` を維持し警告通知が出ること
    """
    from gemio.tui.widgets import WelcomeBanner

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(thinking_models=["gemini-4-neon"]),
    )
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        with patch.object(app, "notify", wraps=app.notify) as spy:
            app.composer.editor.insert("/thinking high")
            await pilot.press("ctrl+j")
            await pilot.pause()
        assert ctrl.thinking_level == "high"
        assert ctrl.chat_agent.thinking_level == "high"
        assert (
            "思考の深度を 'high' に設定しました。",
            "information",
        ) in _notify_records(spy)
        assert str(app.status_header.query_one("#hdr-model", Static).render()) == (
            "gemini-4-neon"
        )
        assert str(
            app.status_header.query_one("#hdr-thinking", Static).render()
        ) == "(high)"
        assert "  Thinking: high\n" in str(app.query_one(WelcomeBanner).content)

        # /think エイリアスでも即時更新されること
        with patch.object(app, "notify", wraps=app.notify) as spy:
            app.composer.editor.insert("/think low")
            await pilot.press("ctrl+j")
            await pilot.pause()
        assert ctrl.thinking_level == "low"
        assert (
            "思考の深度を 'low' に設定しました。",
            "information",
        ) in _notify_records(spy)

        # 同一値の再指定は「すでに設定済み」通知
        with patch.object(app, "notify", wraps=app.notify) as spy:
            app.composer.editor.insert("/thinking low")
            await pilot.press("ctrl+j")
            await pilot.pause()
        assert ctrl.thinking_level == "low"
        assert (
            "思考の深度はすでに 'low' です。",
            "information",
        ) in _notify_records(spy)

        # 不正値はエラー通知のみで設定は変わらないこと
        with patch.object(app, "notify", wraps=app.notify) as spy:
            app.composer.editor.insert("/thinking turbo")
            await pilot.press("ctrl+j")
            await pilot.pause()
        assert ctrl.thinking_level == "low"
        records = _notify_records(spy)
        assert any(sev == "error" for _, sev in records)
        assert any("思考の深度" in msg for msg, sev in records if sev == "error")

        # Gemini では none / max が拒否されること
        with patch.object(app, "notify", wraps=app.notify) as spy:
            app.composer.editor.insert("/thinking none")
            await pilot.press("ctrl+j")
            await pilot.pause()
        assert ctrl.thinking_level == "low"
        assert any(sev == "error" for _, sev in _notify_records(spy))

    # 4. Thinking 非対応モデル使用中は auto を維持し警告通知が出ること
    unsupported_ctrl = GemioController(
        AppConfig(project_path=tmp_path),
        client_factory=FakeLLMClient.make_factory(thinking_models=[]),
    )
    unsupported_app = GemioApp(unsupported_ctrl)
    async with unsupported_app.run_test(size=(80, 24)) as pilot:
        with patch.object(
            unsupported_app, "notify", wraps=unsupported_app.notify
        ) as spy:
            unsupported_app.composer.editor.insert("/thinking high")
            await pilot.press("ctrl+j")
            await pilot.pause()
        assert unsupported_ctrl.thinking_level == "auto"
        assert unsupported_ctrl.chat_agent.thinking_level == "auto"
        records = _notify_records(spy)
        assert any(
            sev == "warning" and "Thinking 非対応" in msg for msg, sev in records
        )
        assert str(
            unsupported_app.status_header.query_one("#hdr-model", Static).render()
        ) == "gemini-4-neon"
        unsupported_thinking = unsupported_app.status_header.query_one(
            "#hdr-thinking", Static
        )
        assert unsupported_thinking.display is True
        assert str(unsupported_thinking.render()) == "(auto)"
        assert unsupported_thinking.has_class("badge-thinking-auto") is True


async def test_thinking_command_without_args_opens_modal_focused_on_thinking(tmp_path):
    """
    `/thinking`（引数なし）および `/think`（引数なし）で ThinkingSelectModal が
    現在選択中プリセットへ初期フォーカスされた状態で開くこと
    """
    from textual.widgets import Button

    from gemio.tui import ThinkingSelectModal

    cfg = AppConfig(project_path=tmp_path, thinking_level="medium")
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(thinking_models=["gemini-4-neon"]),
    )
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        app.composer.editor.insert("/thinking")
        await pilot.press("ctrl+j")
        await pilot.pause()

        assert isinstance(app.screen, ThinkingSelectModal)
        focused = app.screen.focused
        assert isinstance(focused, Button)
        assert focused.id == "btn-think-medium"
        assert focused.variant == "primary"

        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ThinkingSelectModal)

        # /think エイリアスでも同様に開くこと
        app.composer.editor.insert("/think")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert isinstance(app.screen, ThinkingSelectModal)
        assert app.screen.focused is not None
        assert app.screen.focused.id == "btn-think-medium"
        await pilot.press("escape")
        await pilot.pause()


async def test_clear_session_keeps_thinking_level_in_header_and_banner(tmp_path):
    """
    `/clear` 実行後も思考深度の設定値が維持され、ヘッダー・バナー表示に残ること
    """
    from gemio.tui.widgets import WelcomeBanner

    cfg = AppConfig(project_path=tmp_path, thinking_level="xhigh")
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(thinking_models=["gemini-4-neon"]),
    )
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        assert ctrl.thinking_level == "xhigh"

        app.composer.editor.insert("/clear")
        await pilot.press("ctrl+j")
        await pilot.pause()

        assert ctrl.thinking_level == "xhigh"
        assert ctrl.chat_agent.thinking_level == "xhigh"
        assert str(app.status_header.query_one("#hdr-model", Static).render()) == (
            "gemini-4-neon"
        )
        assert str(
            app.status_header.query_one("#hdr-thinking", Static).render()
        ) == "(xhigh)"
        welcome_text = str(app.query_one(WelcomeBanner).content)
        assert "  Thinking: xhigh\n" in welcome_text


async def test_status_header_keeps_all_badges_visible_with_long_model_and_thinking(
    tmp_path,
):
    """
    長いモデル名＋独立した思考深度バッジ（OpenAI 互換）でも 80x24 で
    StatusHeader の全バッジがヘッダー領域内に収まり、`#hdr-thinking` は完全表示されること
    """
    long_project = tmp_path / "some_long_project_name_here"
    long_project.mkdir()
    cfg = AppConfig(
        project_path=long_project,
        provider="openai",
        base_url="http://localhost:11434/v1",
        initial_model="anthropic/claude-3.7-sonnet",
        thinking_level="high",
    )
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(provider="openai"),
    )
    assert ctrl.thinking_level == "high"
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        hdr = app.status_header
        for wid in (
            "#hdr-project",
            "#hdr-mode",
            "#hdr-approval",
            "#hdr-model",
            "#hdr-thinking",
            "#hdr-tokens",
        ):
            badge = hdr.query_one(wid)
            assert badge.region.width > 0
            assert hdr.region.contains_region(badge.region), (
                f"{wid} がヘッダー外にはみ出しています"
            )
        assert str(hdr.query_one("#hdr-model", Static).render()) == (
            "anthropic/claude-3.7-sonnet"
        )
        assert str(hdr.query_one("#hdr-thinking", Static).render()) == "(high)"


async def test_header_model_group_truncates_only_model_on_80x24_with_long_model(
    tmp_path,
):
    """
    80x24 端末 × 長いモデル名（30 文字超）× 非 auto 思考深度（minimal）で:
    1. ヘッダー全バッジ（#hdr-project / #hdr-mode / #hdr-approval / #hdr-model /
       #hdr-thinking / #hdr-tokens）が 80 列内に収まること
    2. `#hdr-thinking` は width: auto により `(minimal)` を省略されずに完全表示すること
    3. モデル名側だけが `...` で省略されること（hdr-model-shrink クラス付与・幅が全文より小さい）
    """
    long_project = tmp_path / "some_long_project_name_here"
    long_project.mkdir()
    cfg = AppConfig(
        project_path=long_project,
        provider="openai",
        base_url="http://localhost:11434/v1",
        initial_model="anthropic/claude-3.7-sonnet-20250219-experimental",
        thinking_level="minimal",
    )
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(provider="openai"),
    )
    assert ctrl.thinking_level == "minimal"
    assert len(ctrl.current_model) > 30

    app = GemioApp(ctrl)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        hdr = app.status_header
        for wid in (
            "#hdr-project",
            "#hdr-mode",
            "#hdr-approval",
            "#hdr-model",
            "#hdr-thinking",
            "#hdr-tokens",
        ):
            badge = hdr.query_one(wid)
            assert badge.region.width > 0
            assert hdr.region.contains_region(badge.region), (
                f"{wid} がヘッダー外にはみ出しています"
            )

        thinking_badge = hdr.query_one("#hdr-thinking", Static)
        model_badge = hdr.query_one("#hdr-model", Static)
        assert thinking_badge.display is True
        assert str(thinking_badge.render()) == "(minimal)"
        # width: auto ⇒ テキスト幅＋左右パディング 1 文字分の自然幅で完全表示（省略なし）
        assert thinking_badge.region.width == len("(minimal)") + 2
        # モデル名側だけ #hdr-model-group の残余幅を占有して ... 省略される
        assert model_badge.has_class("hdr-model-shrink")
        assert model_badge.region.width < len(ctrl.current_model) + 2


async def test_header_model_and_thinking_are_adjacent_without_truncation_on_wide_terminal(
    tmp_path,
):
    """
    ワイド端末（140x24）× 長いモデル名 × 非 auto 思考深度で:
    モデル名が省略されず（hdr-model-shrink 不在・自然幅）、`#hdr-model` と `#hdr-thinking` が
    隣接表示されること（モデル右パディング 0 ＋ 思考バッジ左パディング 1 の半角スペース 1 文字分）
    """
    cfg = AppConfig(
        project_path=tmp_path,
        provider="openai",
        base_url="http://localhost:11434/v1",
        initial_model="anthropic/claude-3.7-sonnet-20250219-experimental",
        thinking_level="minimal",
    )
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(provider="openai"),
    )
    app = GemioApp(ctrl)

    async with app.run_test(size=(140, 24)) as pilot:
        await pilot.pause()
        hdr = app.status_header
        model_badge = hdr.query_one("#hdr-model", Static)
        thinking_badge = hdr.query_one("#hdr-thinking", Static)

        assert not model_badge.has_class("hdr-model-shrink")
        # 省略なし ⇒ 左パディング 1 文字＋モデル名全文の自然幅（右パディングは 0 へ調整済み）
        assert model_badge.region.width == len(ctrl.current_model) + 1
        # 思考バッジの先頭がモデルバッジの末尾と一致し、隙間なく隣接していること
        assert (
            thinking_badge.region.x == model_badge.region.x + model_badge.region.width
        )
        assert str(model_badge.render()) == ctrl.current_model
        assert str(thinking_badge.render()) == "(minimal)"

        for wid in (
            "#hdr-project",
            "#hdr-mode",
            "#hdr-approval",
            "#hdr-model",
            "#hdr-thinking",
            "#hdr-tokens",
        ):
            badge = hdr.query_one(wid)
            assert hdr.region.contains_region(badge.region), (
                f"{wid} がヘッダー外にはみ出しています"
            )


async def test_header_model_and_thinking_tooltips_show_compact_model_and_level(
    tmp_path,
):
    """
    `#hdr-model` と `#hdr-thinking` の双方の tooltip が常に `<モデル名>(<level>)` 形式であること
    （"Model:" / "Thinking:" プレフィックスや改行を含まない。auto 時も gemini-4-neon(auto) となる）
    """
    cfg = AppConfig(project_path=tmp_path, thinking_level="high")
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(thinking_models=["gemini-4-neon"]),
    )
    app = GemioApp(ctrl)

    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        for wid in ("#hdr-model", "#hdr-thinking"):
            assert app.status_header.query_one(wid).tooltip == "gemini-4-neon(high)"

        # auto 時も (<level>) を含む同一形式の tooltip が維持され、バッジは (auto) で表示されること
        app.composer.editor.insert("/thinking auto")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert ctrl.thinking_level == "auto"
        thinking_badge = app.status_header.query_one("#hdr-thinking", Static)
        assert thinking_badge.display is True
        assert str(thinking_badge.render()) == "(auto)"
        assert thinking_badge.has_class("badge-thinking-auto") is True
        for wid in ("#hdr-model", "#hdr-thinking"):
            assert app.status_header.query_one(wid).tooltip == "gemini-4-neon(auto)"


async def test_shutdown_while_modal_bridge_waiting_does_not_deadlock(tmp_path):
    """
    ワーカースレッドが ThreadModalBridge でモーダル応答を待機中のまま
    アプリが終了（run_test の __aexit__ / _shutdown）してもデッドロックせず即座に解放されること
    """
    from gemio.core.llm_types import LLMResponse, ToolCall

    factory = FakeLLMClient.make_factory(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="write_file",
                        arguments={"file_path": "never_written.txt", "content": "nope"},
                    )
                ]
            ),
        ]
    )
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=factory)
    app = GemioApp(
        ctrl,
        approval_screen_factory=lambda desc: _DummyApprovalModal(desc),
    )

    started_exit = None
    async with app.run_test(size=(80, 24)) as pilot:
        app.composer.editor.insert("ファイルを作って")
        await pilot.press("ctrl+j")
        await _wait_for_screen(app, pilot, _DummyApprovalModal)
        # モーダルを閉じないままコンテキストマネージャを抜ける
        started_exit = time.monotonic()

    elapsed = time.monotonic() - started_exit
    assert elapsed < 5.0
    assert not (tmp_path / "never_written.txt").exists()


# =========================================================================
# マルチモーダル入力（#028 Phase 3） - 添付バー・空本文送信・エラー復元・プレビュー
# =========================================================================


async def test_attach_command_bar_visibility_remove_clear_and_clear_session(tmp_path):
    """
    1. 添付 0 件時は AttachmentBar が非表示（display=False）であること
    2. `/attach <path>` で添付バーが表示され、サマリ・チップ（解像度付き）が描画されること
    3. 個別解除 `[×]`・全解除 `[クリア]`・`/attach --clear`・`/clear` の各経路で
       ステージング添付が解除され添付バーが非表示へ戻ること
    4. ファイル名に含まれる Rich マークアップ風文字列が誤解釈されずそのまま表示されること
    """
    from textual.widgets import Button, Static

    from gemio.tui.widgets import AttachmentBar
    from tests.helpers.media_fixtures import make_png_bytes

    (tmp_path / "screen.png").write_bytes(make_png_bytes(1280, 720))
    (tmp_path / "[bold red]shot.png").write_bytes(make_png_bytes(10, 10))

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        bar = app.composer.attachment_bar
        assert isinstance(bar, AttachmentBar)
        assert bar.display is False
        assert bar.has_attachments is False

        app.composer.editor.insert("/attach screen.png")
        await pilot.press("ctrl+j")
        await pilot.pause()

        assert len(ctrl.get_staged_attachments()) == 1
        assert bar.display is True
        summary_text = str(bar.query_one("#attachment-summary", Static).render())
        assert "添付 1件" in summary_text
        assert "上限 15MB" in summary_text

        chip = bar.query_one(".attachment-chip-btn", Button)
        assert "[IMG] screen.png" in str(chip.label)
        assert "1280×720" in str(chip.label)

        # 添付チップのクリックで外部プレビュー要求が発火すること
        with patch(
            "gemio.tui.app.open_local_file_externally",
            return_value=(True, "外部アプリで開きました。"),
        ) as mock_open, patch.object(app, "notify") as mock_notify:
            await pilot.click(chip)
            await pilot.pause()
        mock_open.assert_called_once()
        assert mock_open.call_args.args[0] == (tmp_path / "screen.png").resolve()
        mock_notify.assert_called_with(
            "外部アプリで開きました。",
            severity="information",
        )
        await pilot.pause(0.3)

        # 個別解除 [×]
        await pilot.click(bar.query_one(".attachment-remove-btn", Button))
        await pilot.pause()
        assert ctrl.get_staged_attachments() == []
        assert bar.display is False

        # マークアップ誤認防止（角括弧付きファイル名をそのまま表示）
        app.composer.focus_editor()
        await pilot.pause()
        app.composer.editor.insert("/attach [bold red]shot.png")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert len(ctrl.get_staged_attachments()) == 1
        chip = bar.query_one(".attachment-chip-btn", Button)
        assert "[bold red]shot.png" in str(chip.label)

        # 全解除 [クリア] ボタン
        await pilot.click("#attachment-clear-btn")
        await pilot.pause()
        assert ctrl.get_staged_attachments() == []
        assert bar.display is False

        # /attach --clear
        app.composer.focus_editor()
        await pilot.pause()
        app.composer.editor.insert("/attach screen.png")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert bar.display is True
        app.composer.editor.insert("/attach --clear")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert ctrl.get_staged_attachments() == []
        assert bar.display is False

        # /clear でもステージング添付がクリアされ添付バーが非表示になること
        app.composer.editor.insert("/attach screen.png")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert bar.display is True
        app.composer.editor.insert("/clear")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert ctrl.get_staged_attachments() == []
        assert bar.display is False


async def test_attach_command_error_secret_block_and_animated_gif_warning(tmp_path):
    """
    1. 存在しないパス指定はエラー通知のみでステージングされないこと
    2. 機密ファイル（.env）はブロックされエラー通知されること
    3. アニメーション GIF は警告通知しつつ添付は追加されること
    """
    from tests.helpers.media_fixtures import make_gif_bytes

    (tmp_path / "anim.gif").write_bytes(make_gif_bytes(4, 4, animated=True))
    (tmp_path / ".env").write_text("SECRET=DUMMY_VALUE", encoding="utf-8")

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        with patch.object(app, "notify", wraps=app.notify) as spy:
            app.composer.editor.insert("/attach missing.png")
            await pilot.press("ctrl+j")
            await pilot.pause()
        assert any(sev == "error" for _, sev in _notify_records(spy))
        assert ctrl.get_staged_attachments() == []
        assert app.composer.attachment_bar.display is False

        with patch.object(app, "notify", wraps=app.notify) as spy:
            app.composer.editor.insert("/attach .env")
            await pilot.press("ctrl+j")
            await pilot.pause()
        records = _notify_records(spy)
        assert any(sev == "error" for _, sev in records)
        assert any("機密" in msg for msg, sev in records if sev == "error")
        assert ctrl.get_staged_attachments() == []

        with patch.object(app, "notify", wraps=app.notify) as spy:
            app.composer.editor.insert("/attach anim.gif")
            await pilot.press("ctrl+j")
            await pilot.pause()
        records = _notify_records(spy)
        assert any(
            sev == "warning" and "アニメーション GIF" in msg
            for msg, sev in records
        )
        assert len(ctrl.get_staged_attachments()) == 1
        assert app.composer.attachment_bar.display is True


async def test_empty_prompt_with_attachment_send_via_ctrl_j_and_send_button(tmp_path):
    """
    1. 本文空＋添付ありで Ctrl+J 送信でき、FakeLLMClient へ添付付きの空本文ユーザーメッセージが渡ること
    2. UserMessageCard に添付バッジが表示され、本文空時は user-prompt-body が描画されないこと
    3. 正常完了後に AttachmentBar がクリアされ、ターン添付参照マップへ紐づくこと
    4. 本文空＋添付ありで Send ボタンからも送信できること
    """
    from textual.widgets import Button

    from gemio.core.llm_types import LLMResponse
    from tests.helpers.media_fixtures import make_png_bytes

    (tmp_path / "screen.png").write_bytes(make_png_bytes(1280, 720))

    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        responses=[
            LLMResponse(text="1枚目の画像を確認しました。"),
            LLMResponse(text="2枚目の画像も確認しました。"),
        ],
    )
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=factory)
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        app.composer.editor.insert("/attach screen.png")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert app.composer.editor.text == ""
        assert app.composer.attachment_bar.display is True

        # 本文空のまま Ctrl+J 送信
        await pilot.press("ctrl+j")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert len(created[0].generate_calls) == 1
        user_msgs = [
            m
            for m in created[0].generate_calls[0].messages
            if m.role == "user"
        ]
        assert user_msgs
        assert user_msgs[-1].text == ""
        assert len(user_msgs[-1].attachments) == 1
        assert user_msgs[-1].attachments[0].display_name == "screen.png"

        turns = list(app.timeline.query(TurnWidget))
        assert len(turns) == 1
        turn = turns[0]
        assert turn.prompt_text == ""
        assert len(turn.user_card.attachments) == 1
        assert len(turn.user_card.query(".user-prompt-body")) == 0
        badge = turn.user_card.query_one(".attachment-badge-btn", Button)
        assert "[IMG] screen.png" in str(badge.label)
        assert turn.assistant_card.response_text == "1枚目の画像を確認しました。"
        assert ctrl.get_staged_attachments() == []
        assert app.composer.attachment_bar.display is False
        assert turn.turn_id is not None
        assert len(ctrl.get_turn_attachments(turn.turn_id)) == 1

        # 本文空＋添付ありで Send ボタン送信
        app.composer.editor.insert("/attach screen.png")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert app.composer.attachment_bar.display is True
        assert app.composer.editor.text == ""

        await pilot.click("#send-btn")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert len(created[0].generate_calls) == 2
        turns = list(app.timeline.query(TurnWidget))
        assert len(turns) == 2
        assert turns[1].prompt_text == ""
        assert app.composer.attachment_bar.display is False


async def test_attachment_size_limit_and_initial_api_error_keep_staged_and_show_error(
    tmp_path,
):
    """
    1. 送信時の AttachmentSizeLimitError をワーカースレッド内で安全に捕捉し、
       クラッシュせずエラー表示・通知のうえ UI をアイドル状態へ戻し、
       ステージング済み添付と AttachmentBar を維持すること
    2. 初回 API エラー中断（total_tool_calls == 0）でもステージング添付が維持され、
       エラー表示のまま再送可能であること
    """
    from gemio.core.exceptions import AttachmentSizeLimitError
    from gemio.core.llm_types import LLMResponse

    from tests.helpers.media_fixtures import make_png_bytes

    (tmp_path / "screen.png").write_bytes(make_png_bytes(1280, 720))

    # 1. AttachmentSizeLimitError
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        app.composer.editor.insert("/attach screen.png")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert app.composer.attachment_bar.display is True

        with patch.object(app, "notify", wraps=app.notify) as spy, patch.object(
            ctrl,
            "run_chat_turn",
            side_effect=AttachmentSizeLimitError("上限超過テスト（15MB）"),
        ):
            await pilot.press("ctrl+j")
            await app.workers.wait_for_complete()
            await pilot.pause()

        assert app.activity_bar.is_busy is False
        turns = list(app.timeline.query(TurnWidget))
        assert len(turns) == 1
        assert turns[0].assistant_card.aborted is True
        assert "上限" in turns[0].assistant_card.response_text
        records = _notify_records(spy)
        assert any(sev == "error" and "上限" in msg for msg, sev in records)
        assert len(ctrl.get_staged_attachments()) == 1
        assert app.composer.attachment_bar.display is True

    # 2. 初回 API エラー中断（実フロー: ChatAgent が aborted 応答を返し、Controller はステージングを維持）
    err_ctrl = GemioController(
        AppConfig(project_path=tmp_path),
        client_factory=FakeLLMClient.make_factory(
            responses=[RuntimeError("HTTP 400: unsupported media")]
        ),
    )
    err_app = GemioApp(err_ctrl)
    async with err_app.run_test(size=(80, 24)) as pilot:
        err_app.composer.editor.insert("/attach screen.png")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert err_app.composer.attachment_bar.display is True

        await pilot.press("ctrl+j")
        await err_app.workers.wait_for_complete()
        await pilot.pause()

        assert err_app.activity_bar.is_busy is False
        assert len(err_ctrl.get_staged_attachments()) == 1
        assert err_app.composer.attachment_bar.display is True
        turns = list(err_app.timeline.query(TurnWidget))
        assert len(turns) == 1
        assert turns[0].assistant_card.aborted is True
        assert "API" in turns[0].assistant_card.response_text


async def test_past_turn_attachment_badge_click_previews_and_handles_missing(tmp_path):
    """
    1. 過去ターンの UserMessageCard 添付バッジクリックで open_local_file_externally() が呼ばれること
    2. ファイルが削除済みの場合は外部起動を呼ばず安全に警告通知すること
    3. local_path が None の添付バッジでも安全に警告通知すること
    """
    from textual.widgets import Button

    from gemio.app import StagedAttachment
    from gemio.core.llm_types import LLMResponse, MediaAttachment
    from tests.helpers.media_fixtures import make_png_bytes

    png_path = tmp_path / "screen.png"
    png_bytes = make_png_bytes(1280, 720)
    png_path.write_bytes(png_bytes)

    factory = FakeLLMClient.make_factory(
        responses=[LLMResponse(text="確認しました。")]
    )
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=factory)
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        app.composer.editor.insert("/attach screen.png")
        await pilot.press("ctrl+j")
        await pilot.pause()
        await pilot.press("ctrl+j")
        await app.workers.wait_for_complete()
        await pilot.pause()

        turn = list(app.timeline.query(TurnWidget))[0]
        badge = turn.user_card.query_one(".attachment-badge-btn", Button)

        with patch(
            "gemio.tui.app.open_local_file_externally",
            return_value=(True, "外部アプリで開きました。"),
        ) as mock_open, patch.object(app, "notify") as mock_notify:
            await pilot.click(badge)
            await pilot.pause()
        mock_open.assert_called_once()
        assert mock_open.call_args.args[0] == png_path.resolve()
        assert "suspend_cm" in mock_open.call_args.kwargs
        assert mock_open.call_args.kwargs.get("allow_cli_editor") is False
        mock_notify.assert_called_with(
            "外部アプリで開きました。",
            severity="information",
        )

        # ファイル削除後は外部起動を呼ばず警告通知
        png_path.unlink()
        await pilot.pause(0.3)
        with patch(
            "gemio.tui.app.open_local_file_externally",
            return_value=(True, "外部アプリで開きました。"),
        ) as mock_open_missing, patch.object(app, "notify") as mock_notify_missing:
            await pilot.click(badge)
            await pilot.pause()
        mock_open_missing.assert_not_called()
        mock_notify_missing.assert_called_once()
        assert "見つかりません" in mock_notify_missing.call_args.args[0]
        assert mock_notify_missing.call_args.kwargs.get("severity") == "warning"

        # local_path=None の添付バッジ
        media = MediaAttachment(
            mime_type="image/png",
            data=png_bytes,
            display_name="ghost.png",
            width=1280,
            height=720,
        )
        ghost_turn = TurnWidget(
            "",
            attachments=[
                StagedAttachment(
                    attachment_id="ghost-1",
                    media=media,
                    local_path=None,
                )
            ],
        )
        app.timeline.mount_entry(ghost_turn, force_scroll=True)
        await pilot.pause()
        app.timeline.scroll_to_widget(ghost_turn, animate=False)
        await pilot.pause()
        ghost_badge = ghost_turn.user_card.query_one(
            ".attachment-badge-btn", Button
        )
        with patch(
            "gemio.tui.app.open_local_file_externally"
        ) as mock_open_ghost, patch.object(app, "notify") as mock_notify_ghost:
            await pilot.click(ghost_badge)
            await pilot.pause()
        mock_open_ghost.assert_not_called()
        mock_notify_ghost.assert_called_once()
        assert "ローカルパス情報" in mock_notify_ghost.call_args.args[0]
        assert mock_notify_ghost.call_args.kwargs.get("severity") == "warning"
