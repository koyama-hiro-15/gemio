import threading
from unittest.mock import MagicMock, patch

from google.genai import types
from rich.console import Console
from textual import events
from textual.app import ComposeResult
from textual.screen import ModalScreen
from textual.widgets import Collapsible, Footer, Static, TextArea

from gemio.app import AppConfig, GemioController
from gemio.tui import GemioApp, MaterialsModal
from gemio.tui.widgets import (
    ActivityBar,
    ChatTimeline,
    PromptComposer,
    StatusHeader,
    SummaryCard,
    TurnWidget,
)


def _render_widget_plain(widget, width: int = 80) -> str:
    """Textual Static ウィジェットの render() 出力をプレーンテキスト化して検証します。"""
    console = Console(width=width, record=True)
    console.print(widget.render())
    return console.export_text()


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
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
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
    cfg = AppConfig(project_path=tmp_path)
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
        assert ctrl.ai_client is not None

        fc_content = types.Content(
            role="model",
            parts=[types.Part.from_function_call(name="get_current_date", args={})],
        )
        resp_tool = MagicMock()
        resp_tool.candidates = [MagicMock(content=fc_content)]
        resp_tool.function_calls = [fc_content.parts[0].function_call]
        resp_tool.text = ""

        resp_final = MagicMock()
        resp_final.candidates = []
        resp_final.function_calls = None
        resp_final.text = "確認結果: **すべて正常** です。"

        raw_tricky_prompt = (
            "# 見出し記号\n"
            "def __init__(self): *斜体にならない* [bold red]タグ保持[/bold red] <tag>"
        )

        with patch.object(
            ctrl.ai_client,
            "generate_content",
            side_effect=[resp_tool, resp_final],
        ):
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
                assert "get_current_date" in str(collapsible.title)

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


async def test_slash_commands_header_updates_and_materials_management(tmp_path):
    """
    1. ヘッダーにWeb検索バッジ(#hdr-web)が存在せず、/edit と /model が即時ヘッダーに反映されること
    2. /materials で MaterialsModal が開き、/materials rm / /materials clear で削除でき、
       ヘッダーの M: カウンタへ即座に反映されること
    """
    cfg = AppConfig(project_path=tmp_path)
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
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

            # /materials で管理モーダルが開くこと
            ctrl.add_user_material("設計メモ", "前提仕様の内容")
            app.composer.editor.insert("/materials")
            await pilot.press("ctrl+j")
            await pilot.pause()
            assert isinstance(app.screen, MaterialsModal)
            await pilot.press("escape")
            await pilot.pause()
            assert app.status_header.snapshot.materials_count == 1

            # /materials rm m1 で削除され M:0 になること
            app.composer.editor.insert("/materials rm m1")
            await pilot.press("ctrl+j")
            await pilot.pause()
            assert app.status_header.snapshot.materials_count == 0

            # /clear --all が正常動作すること
            ctrl.add_user_material("残存資料", "内容")
            app.composer.editor.insert("/clear --all")
            await pilot.press("ctrl+j")
            await pilot.pause()
            assert app.status_header.snapshot.materials_count == 0


async def test_thread_modal_bridge_and_esc_safe_turn_cancel(tmp_path):
    """
    1. ワーカースレッドでの承認確認時に ThreadModalBridge が ModalScreen を表示し、
       メインスレッドをフリーズさせずに結果 ('y') をワーカースレッドへ返せること
    2. AI処理中の Esc キー押下でアプリを終了させず進行中ターンのみを中断できること
    """
    cfg = AppConfig(project_path=tmp_path)
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
        assert ctrl.ai_client is not None

        target_file = tmp_path / "hello.txt"
        fc_write = types.Content(
            role="model",
            parts=[
                types.Part.from_function_call(
                    name="write_file",
                    args={"file_path": "hello.txt", "content": "Hello TUI!"},
                )
            ],
        )
        resp_write = MagicMock()
        resp_write.candidates = [MagicMock(content=fc_write)]
        resp_write.function_calls = [fc_write.parts[0].function_call]
        resp_write.text = ""

        resp_done = MagicMock()
        resp_done.candidates = []
        resp_done.function_calls = None
        resp_done.text = "ファイルを作成しました。"

        with patch.object(
            ctrl.ai_client,
            "generate_content",
            side_effect=[resp_write, resp_done],
        ):
            app = GemioApp(
                ctrl,
                approval_screen_factory=lambda desc: _DummyApprovalModal(desc),
            )
            async with app.run_test(size=(80, 24)) as pilot:
                app.composer.editor.insert("hello.txt を作って")
                await pilot.press("ctrl+j")

                for _ in range(30):
                    await pilot.pause(0.02)
                    if isinstance(app.screen, _DummyApprovalModal):
                        break
                assert isinstance(app.screen, _DummyApprovalModal)

                await pilot.press("y")
                await app.workers.wait_for_complete()
                await pilot.pause()

                assert target_file.read_text(encoding="utf-8") == "Hello TUI!"
                assert app.activity_bar.is_busy is False

        started = threading.Event()
        unblock = threading.Event()

        def slow_generate(*args, **kwargs):
            started.set()
            unblock.wait(timeout=2.0)
            r = MagicMock()
            r.candidates = []
            r.function_calls = None
            r.text = "遅れて届いた応答"
            return r

        with patch.object(ctrl.ai_client, "generate_content", side_effect=slow_generate):
            app2 = GemioApp(ctrl)
            async with app2.run_test(size=(80, 24)) as pilot:
                app2.composer.editor.insert("重い質問")
                await pilot.press("ctrl+j")

                for _ in range(50):
                    await pilot.pause(0.01)
                    if started.is_set():
                        break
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
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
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
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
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
    models.get() で thinking=True と判定されたモデルでは ThinkingConfig(include_thoughts=True) が付与され、
    抽出された思考テキストが重複なく ActivityGroup に表示されること
    """
    cfg = AppConfig(project_path=tmp_path)
    with patch("gemio.core.client.genai.Client") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        mock_sdk.models.get.return_value = types.Model(
            name="models/gemini-2.5-flash",
            display_name="Gemini 2.5 Flash",
            supported_actions=["generateContent"],
            thinking=True,
            input_token_limit=1_048_576,
        )

        resp = types.GenerateContentResponse(
            candidates=[
                types.Candidate(
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part(text="問題を段階的に整理します。", thought=True),
                            types.Part(text="最終的な結論です。"),
                        ],
                    )
                )
            ]
        )
        mock_sdk.models.generate_content.return_value = resp

        ctrl = GemioController(cfg)
        app = GemioApp(ctrl)
        async with app.run_test(size=(80, 24)) as pilot:
            app.composer.editor.insert("推論テスト")
            await pilot.press("ctrl+j")
            await app.workers.wait_for_complete()
            await pilot.pause()

            gen_cfg = mock_sdk.models.generate_content.call_args.kwargs["config"]
            assert "thinking_config" in gen_cfg
            assert gen_cfg["thinking_config"].include_thoughts is True

            turns = list(app.timeline.query(TurnWidget))
            assert len(turns) == 1
            ag = turns[0].activity_group
            assert ag.display is True
            assert ag.thought_count == 1
            col = ag.query_one(Collapsible)
            assert "Thinking (1)" in str(col.title)
            assert turns[0].assistant_card.response_text == "最終的な結論です。"


async def test_manual_material_registered_via_modal_is_injected_into_chat_turn(
    tmp_path,
):
    """
    MaterialsModal から手動登録した作業前提資料がヘッダー M:1 へ反映され、
    続く通常対話ターンのプロンプト先頭へ自動注入されること
    """
    from textual.widgets import Input, TabbedContent

    cfg = AppConfig(project_path=tmp_path)
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
        assert ctrl.ai_client is not None

        captured_contents_calls: list[list[types.Content]] = []

        def fake_generate_content(contents, **kwargs):
            captured_contents_calls.append(list(contents))
            return MagicMock(
                candidates=[],
                function_calls=None,
                text="PEP 735 の形式に基づいて設定を案内しました。",
            )

        with patch.object(
            ctrl.ai_client, "generate_content", side_effect=fake_generate_content
        ):
            app = GemioApp(ctrl)
            async with app.run_test(size=(90, 28)) as pilot:
                app.composer.editor.insert("/materials")
                await pilot.press("ctrl+j")
                await pilot.pause()
                assert isinstance(app.screen, MaterialsModal)

                app.screen.query_one("#materials-tabs", TabbedContent).active = "tab-mat-add"
                await pilot.pause()
                app.screen.query_one("#mat-add-title", Input).value = "PEP 735 Dependency Groups"
                app.screen.query_one("#mat-add-content", TextArea).load_text(
                    "[dependency-groups]\ndev = ['pytest>=9.0']"
                )
                await pilot.pause()
                await pilot.click("#btn-mat-add-submit")
                await pilot.pause()
                await pilot.click("#btn-close")
                await pilot.pause()

                assert app.status_header.snapshot.materials_count == 1

                app.composer.editor.insert("この仕様で設定して")
                await pilot.press("ctrl+j")
                await app.workers.wait_for_complete()
                await pilot.pause()

                assert len(captured_contents_calls) == 1
                sent_text = captured_contents_calls[0][0].parts[0].text
                assert "【作業前提資料】" in sent_text
                assert "PEP 735 Dependency Groups" in sent_text
                assert "[dependency-groups]" in sent_text
                assert "【ユーザーの指示】\nこの仕様で設定して" in sent_text


async def test_compact_command_immediately_updates_header_and_token_modal(tmp_path):
    """
    /compact 実行直後（次のプロンプト実行前）に、
    1. StatusHeader の #hdr-tokens（Ctx表示と健全性カラークラス）が即座に更新されること
    2. /tokens で開いた TokenUsageModal のコンテキスト量・会話履歴要素数・要約圧縮回数が即座に更新されていること
    """
    from types import SimpleNamespace
    from gemio.core.context import ChatTurn
    from gemio.tui.screens import TokenUsageModal

    def _turn(tid: str, prompt: str, resp: str) -> ChatTurn:
        return ChatTurn(
            turn_id=tid,
            user_prompt=prompt,
            contents=[
                types.Content(role="user", parts=[types.Part.from_text(text=prompt)]),
                types.Content(role="model", parts=[types.Part.from_text(text=resp)]),
            ],
            assistant_response=resp,
        )

    cfg = AppConfig(project_path=tmp_path)
    with patch("gemio.core.client.genai.Client") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        ctrl = GemioController(cfg)

        ctrl.token_tracker.record(
            SimpleNamespace(
                usage_metadata=SimpleNamespace(
                    prompt_token_count=160_000,
                    candidates_token_count=500,
                    thoughts_token_count=0,
                    cached_content_token_count=0,
                    tool_use_prompt_token_count=0,
                    total_token_count=160_500,
                )
            ),
            source="chat",
        )
        ctrl.chat_session.history.append_turn(_turn("t1", "設計1", "回答1"))
        ctrl.chat_session.history.append_turn(_turn("t2", "設計2", "回答2"))
        ctrl.chat_session.history.append_turn(_turn("t3", "設計3", "回答3"))

        mock_sdk.models.generate_content.return_value = SimpleNamespace(
            text="1. **目的・背景**: 要約された文脈",
            usage_metadata=SimpleNamespace(
                prompt_token_count=40_000,
                candidates_token_count=200,
                thoughts_token_count=0,
                cached_content_token_count=0,
                tool_use_prompt_token_count=0,
                total_token_count=40_200,
            ),
        )
        mock_sdk.models.count_tokens.return_value = SimpleNamespace(total_tokens=2_500)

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
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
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
    from types import SimpleNamespace
    from textual.widgets import Button, Markdown
    from gemio.tui.widgets import WelcomeBanner

    summary_md = (
        "1. **目的・背景**: 要約テストの目的\n"
        "2. **実施済みの作業・変更点**: 3つの手順を確認\n"
        "3. **決定事項・制約条件**: 折りたたみ表示\n"
        "4. **現在の状況・残課題**: 後続確認"
    )
    turn_counter = 0

    def fake_generate_content(contents, config=None, model=None, on_retry_warning=None, usage_source="chat"):
        nonlocal turn_counter
        if usage_source == "compaction":
            return SimpleNamespace(
                text=summary_md,
                candidates=[],
                function_calls=None,
                usage_metadata=SimpleNamespace(
                    prompt_token_count=1_000,
                    candidates_token_count=100,
                    thoughts_token_count=0,
                    cached_content_token_count=0,
                    tool_use_prompt_token_count=0,
                    total_token_count=1_100,
                ),
            )
        turn_counter += 1
        long_lines = "\n".join(f"- 回答{turn_counter}の明細行 {i}" for i in range(12))
        return SimpleNamespace(
            text=f"ターン{turn_counter}の回答:\n{long_lines}",
            candidates=[],
            function_calls=None,
            usage_metadata=SimpleNamespace(
                prompt_token_count=500 * turn_counter,
                candidates_token_count=100,
                thoughts_token_count=0,
                cached_content_token_count=0,
                tool_use_prompt_token_count=0,
                total_token_count=500 * turn_counter + 100,
            ),
        )

    cfg = AppConfig(project_path=tmp_path)
    with patch("gemio.core.client.genai.Client") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        mock_sdk.models.count_tokens.return_value = SimpleNamespace(total_tokens=900)
        ctrl = GemioController(cfg)

        with patch.object(ctrl.ai_client, "generate_content", side_effect=fake_generate_content):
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
