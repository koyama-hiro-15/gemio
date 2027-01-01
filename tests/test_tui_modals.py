import threading
import time
from unittest.mock import MagicMock, patch

import pytest
from textual.command import CommandPalette
from textual.widgets import DataTable, Input

from gemio.app import AppConfig, GemioController
from gemio.core.mcp import (
    McpServerConfig,
    McpSessionClient,
    McpToolCallResult,
    McpToolDescriptor,
)
from gemio.core.models import ModelInfo
from gemio.project import (
    APPROVAL_MODE_EDIT,
    APPROVAL_MODE_TRUST,
    DeveloperProject,
)
from gemio.tui import (
    ApprovalModal,
    AskUserModal,
    FilePreviewModal,
    GemioApp,
    HelpModal,
    IterationLimitModal,
    LinkActionModal,
    ModelSelectModal,
    ProjectToolsTrustModal,
    SandboxStatusModal,
    SecretInputModal,
    ThinkingSelectModal,
    TokenUsageModal,
    ToolQuotaEditModal,
    ToolQuotaModal,
    ToolsModal,
    TrustConsentModal,
)
from tests.helpers.fake_client import FakeLLMClient

pytestmark = pytest.mark.tui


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
            await pilot.pause()
            return
        await pilot.pause(0.02)
    raise AssertionError(f"{desc} was not satisfied within {timeout}s")


async def test_production_approval_ask_user_and_iteration_limit_modals(tmp_path):
    """
    デフォルト結線された ApprovalModal, AskUserModal, IterationLimitModal が
    ワーカースレッドからの呼び出しに対して 80x24 画面上で正確に往復動作すること
    """
    from gemio.core.llm_types import LLMResponse, ToolCall
    from tests.helpers.fake_client import FakeLLMClient

    # max_iterations=1 に設定し、ツール2回連続時に IterationLimitModal が開くことも合わせて検証
    factory = FakeLLMClient.make_factory(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="ask_user",
                        arguments={
                            "question": "どちらのファイル名にしますか？",
                            "options": ["alpha.txt", "beta.txt"],
                            "context": "**出力先** の確認",
                        },
                    )
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="write_file",
                        arguments={"file_path": "beta.txt", "content": "beta content"},
                    )
                ]
            ),
            LLMResponse(text="作成完了しました。"),
        ]
    )
    cfg = AppConfig(project_path=tmp_path, max_iterations=1)
    ctrl = GemioController(cfg, client_factory=factory)

    app = GemioApp(ctrl)
    async with app.run_test(size=(80, 24)) as pilot:
        app.composer.editor.insert("ファイルを作って")
        await pilot.press("ctrl+j")

        # 1. AskUserModal が開く -> 数字キー '2' で "beta.txt" を即選択
        await _wait_for_screen(app, pilot, AskUserModal)
        await pilot.press("2")

        # 2. max_iterations=1 に達し IterationLimitModal が開く -> Enter で追加継続
        await _wait_for_screen(app, pilot, IterationLimitModal)
        await pilot.press("enter")

        # 3. ApprovalModal が開く -> 'y' で承認
        await _wait_for_screen(app, pilot, ApprovalModal)
        await pilot.press("y")

        await app.workers.wait_for_complete()
        await pilot.pause()

        assert (tmp_path / "beta.txt").read_text(encoding="utf-8") == "beta content"
        last_turn = ctrl.chat_session.history.last_turn
        assert last_turn is not None
        assert last_turn.aborted is False
        assert last_turn.assistant_response == "作成完了しました。"


async def test_ask_user_custom_input_and_approval_kill_exit_code(tmp_path):
    """
    1. AskUserModal で '0' (その他) を押して自由記述を送信できること
    2. ApprovalModal で 'k' (Kill) を押すと終了コード 1 でクリーン終了すること
    """
    from gemio.core.llm_types import LLMResponse, ToolCall
    from tests.helpers.fake_client import FakeLLMClient

    factory = FakeLLMClient.make_factory(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="ask_user",
                        arguments={"question": "方針は？", "options": ["案A"]},
                    )
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        name="write_file",
                        arguments={"file_path": "kill_test.txt", "content": "x"},
                    )
                ]
            ),
        ]
    )
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=factory)

    app = GemioApp(ctrl)
    async with app.run_test(size=(80, 24)) as pilot:
        app.composer.editor.insert("開始")
        await pilot.press("ctrl+j")

        await _wait_for_screen(app, pilot, AskUserModal)

        # '0' で自由記述欄へ移動しテキストを送信
        await pilot.press("0")
        await pilot.pause()
        custom_in = app.screen.query_one("#ask-custom-input", Input)
        custom_in.value = "カスタム方針Z"
        await pilot.press("enter")

        # 次の write_file で ApprovalModal が開く -> 'k' で緊急終了
        await _wait_for_screen(app, pilot, ApprovalModal)
        await pilot.press("k")
        await pilot.pause(0.05)

    assert app.return_code == 1
    assert not (tmp_path / "kill_test.txt").exists()


async def test_startup_onboarding_chain_trust_and_sandbox_danger_alert(tmp_path):
    """
    --dev + --trust + --edit 起動時に:
    1. TrustConsentModal が開き、Escキャンセル時は EDIT モードへフォールバックすること
    2. サンドボックス診断で danger 警告がある場合は自動で SandboxStatusModal が開くこと
    """
    danger_status = {
        "container_name": "safe-dev",
        "workspace_dir": "/app",
        "workspace_rw": True,
        "user": {"user_str": "uid=1000(sandbox)", "is_root": False},
        "network": {"mode": "none", "is_isolated": True},
        "resources": {
            "readonly_rootfs": True,
            "memory_limit": "2G",
            "cpus": "2.0",
            "pids_limit": "128",
        },
        "sensitive_env_keys": ["GITHUB_TOKEN"],
        "entries": [
            {
                "name": "src/",
                "perms": "drwxr-xr-x",
                "uid": 1000,
                "gid": 1000,
                "size": 4096,
                "mount_source": "workspace (rw)",
                "mount_mode": "rw",
                "risk_level": "normal",
                "status_label": "作業対象 (rw)",
            }
        ],
        "warnings": [
            {
                "level": "danger",
                "path": "コンテナ環境変数 (GITHUB_TOKEN)",
                "message": "機密トークンが設定されています。",
                "recommendation": "解除してください。",
            }
        ],
    }

    cfg = AppConfig(
        project_path=tmp_path,
        dev_mode=True,
        container_name="safe-dev",
        requested_edit=True,
        requested_trust=True,
    )
    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(created_clients=created)
    with patch.object(DeveloperProject, "_verify_and_setup_sandbox"):
        ctrl = GemioController(cfg, client_factory=factory)
        assert len(created) == 1
        with patch.object(
            ctrl.project,
            "inspect_sandbox_status",
            return_value=danger_status,
        ):
            app = GemioApp(ctrl)
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()

                # Step 1: TrustConsentModal -> Esc で拒否 -> EDIT にフォールバック
                assert isinstance(app.screen, TrustConsentModal)
                await pilot.press("escape")
                await app.workers.wait_for_complete()
                await pilot.pause()
                assert ctrl.project.approval_mode == APPROVAL_MODE_EDIT

                # Step 2: danger 警告により SandboxStatusModal が自動で開いていること
                await _wait_for_screen(app, pilot, SandboxStatusModal)
                table = app.screen.query_one("#sandbox-table", DataTable)
                assert table.row_count == 1
                await pilot.press("escape")
                await pilot.pause()
                assert not isinstance(app.screen, SandboxStatusModal)


async def test_help_model_tokens_modals_and_command_palette(tmp_path):
    """
    F1 (HelpModal), F2 (ModelSelectModal), /tokens (TokenUsageModal からのクリア実行),
    /trust on (TrustConsentModal 同意), および Ctrl+P (CommandPalette) が正常に動作すること
    """
    from gemio.core.context import ChatTurn
    from gemio.core.llm_types import ChatMessage

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    ctrl.chat_session.history.append_turn(
        ChatTurn(
            turn_id="t1",
            user_prompt="q",
            contents=[ChatMessage.user("q"), ChatMessage.assistant("a")],
            assistant_response="a",
        )
    )
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        # 1. F1 -> HelpModal 開閉（閉じるボタンがダイアログ内に収まりクリックで閉じられること）
        await pilot.press("f1")
        await pilot.pause()
        assert isinstance(app.screen, HelpModal)
        dlg = app.screen.query_one(".modal-dialog-large")
        close_btn = app.screen.query_one("#btn-close")
        assert dlg.region.contains_region(close_btn.region)
        await pilot.click("#btn-close")
        await pilot.pause()
        assert not isinstance(app.screen, HelpModal)

        # 2. F2 -> ModelSelectModal -> 入力欄から gemini-4-carbon を直接指定して切替
        await pilot.press("f2")
        await pilot.pause()
        assert isinstance(app.screen, ModelSelectModal)
        custom_in = app.screen.query_one("#model-custom-input", Input)
        custom_in.value = "gemini-4-carbon"
        await pilot.press("enter")
        await pilot.pause()
        assert ctrl.current_model == "gemini-4-carbon"

        # 3. /tokens -> TokenUsageModal -> [履歴クリア] ボタン押下
        app.composer.editor.insert("/tokens")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert isinstance(app.screen, TokenUsageModal)
        await pilot.click("#btn-clear")
        await pilot.pause()
        assert ctrl.chat_session.history.turn_count == 0

        # 4. /trust on -> TrustConsentModal -> [同意して有効化] ボタン押下
        app.composer.editor.insert("/trust on")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert isinstance(app.screen, TrustConsentModal)
        await pilot.click("#btn-consent")
        await pilot.pause()
        assert ctrl.project.approval_mode == APPROVAL_MODE_TRUST

        # 5. Ctrl+P -> CommandPalette が起動すること
        await pilot.press("ctrl+p")
        await pilot.pause()
        assert isinstance(app.screen, CommandPalette)
        await pilot.press("escape")
        await pilot.pause()


@pytest.mark.parametrize("size", [(80, 24), (100, 48)], ids=["80x24", "100x48"])
@pytest.mark.parametrize(
    "modal_group",
    ["interaction", "status_and_config", "management_and_help"],
)
async def test_modals_fit_content_height_and_keep_buttons_visible(
    tmp_path, size, modal_group
):
    """
    大画面 (100x48) ではダイアログが画面全体に無駄に引き伸ばされず表示内容の高さに収まり、
    最小画面 (80x24) でもすべてのダイアログで下部ボタン行が領域内に収まること
    """
    dev_small = {
        "is_dev_mode": True,
        "container_name": "safe-dev",
        "workspace_dir": "/app",
        "workspace_rw": True,
        "user": {"user_str": "uid=1000", "is_root": False},
        "network": {"mode": "none", "is_isolated": True},
        "resources": {
            "readonly_rootfs": True,
            "memory_limit": "2G",
            "cpus": "2",
            "pids_limit": "128",
        },
        "sensitive_env_keys": [],
        "entries": [
            {
                "name": "a.py",
                "perms": "-rw-r--r--",
                "uid": 1000,
                "gid": 1000,
                "size": 10,
                "mount_source": "ws",
                "mount_mode": "rw",
                "risk_level": "normal",
                "status_label": "ok",
            }
        ],
        "warnings": [],
    }

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)
    async with app.run_test(size=size) as pilot:
        from gemio.tui.links import ParsedLink

        if modal_group == "interaction":
            modals = [
                ApprovalModal("write_file: a.py"),
                LinkActionModal(
                    ParsedLink(
                        raw_href="src/app.py#L10",
                        kind="local_file",
                        display_address="src/app.py#L10",
                        copy_text="src/app.py",
                        resolved_path=tmp_path / "src" / "app.py",
                        display_path="src/app.py",
                        line_number=10,
                    ),
                    can_preview=True,
                    can_open_external=True,
                ),
                FilePreviewModal(
                    display_path="src/app.py",
                    content="line 1\nline 2",
                    copy_text="src/app.py",
                    target_line=2,
                    can_open_external=True,
                ),
                AskUserModal("続行しますか？", ["はい", "いいえ"]),
                IterationLimitModal(),
                TrustConsentModal(),
            ]
        elif modal_group == "status_and_config":
            modals = [
                ModelSelectModal("gemini-4-neon"),
                ThinkingSelectModal("gemini-4-neon", current_thinking="medium"),
                SandboxStatusModal(ctrl.inspect_sandbox()),
                SandboxStatusModal(dev_small),
                TokenUsageModal(ctrl.get_token_usage()),
                SecretInputModal("TAVILY_API_KEY", toolset_name="tavily"),
                ToolQuotaModal("tavily_search", "turn", 5, 5),
            ]
        else:
            modals = [
                ProjectToolsTrustModal(
                    candidate=MagicMock(
                        module_name="demo",
                        short_hash="0123456789ab",
                        byte_size=128,
                        preview_lines="def demo():\n    return 'ok'",
                    ),
                    status="new",
                ),
                ToolQuotaEditModal("tavily", 5, 20),
                HelpModal(),
                ToolsModal(
                    list_toolsets_callback=ctrl.list_toolsets_status,
                    toggle_toolset_callback=ctrl.set_toolset_enabled,
                    set_secret_callback=ctrl.set_tool_secret,
                    clear_secret_callback=ctrl.clear_tool_secret,
                    set_quota_callback=lambda n, t, s: None,
                    clear_quota_callback=lambda n: None,
                ),
            ]

        for modal in modals:
            app.push_screen(modal)
            await pilot.pause()
            dlg = modal.query_one("Vertical")
            btns = modal.query_one(".modal-buttons")
            assert dlg.region.contains_region(btns.region)
            if size == (100, 48) and not isinstance(
                modal,
                (
                    HelpModal,
                    ToolsModal,
                    FilePreviewModal,
                    ModelSelectModal,
                ),
            ):
                # 内容が少ないダイアログが大画面一杯(92%=44行)に引き伸ばされていないこと
                assert dlg.region.height <= 26
            if isinstance(modal, ModelSelectModal) and size == (100, 48):
                # モデル件数に依存しない固定高さ (max(16, min(int(48*0.85), 32)) = 32)
                assert dlg.region.height == 32
            modal.dismiss(None)
            await pilot.pause()


async def test_model_select_modal_fetches_dynamic_catalog_with_fixed_height(
    tmp_path,
):
    """
    F2 (ModelSelectModal) がクライアントの動的カタログを取得して更新し、
    モデル件数に依存しない固定高さのダイアログ内で1行ずつ整列表示・選択適用できること
    """
    from textual.widgets import OptionList

    catalog = [
        ModelInfo(
            model_id="gemini-4-carbon",
            display_name="Gemini 4 Carbon",
            description="Most capable frontier reasoning model for complex engineering tasks",
            supports_thinking=True,
            input_token_limit=2_097_152,
            supported_actions=("generateContent",),
            is_dynamic=True,
        ),
        ModelInfo(
            model_id="gemini-4-neon",
            display_name="Gemini 4 Neon",
            description="Balanced flagship model for daily engineering tasks",
            supports_thinking=True,
            input_token_limit=1_048_576,
            supported_actions=("generateContent",),
            is_dynamic=True,
        ),
        ModelInfo(
            model_id="gemini-3.8-flash",
            display_name="Gemini 3.8 Flash",
            description="Fast standard model",
            supports_thinking=False,
            input_token_limit=1_048_576,
            supported_actions=("generateContent",),
            is_dynamic=True,
        ),
    ]

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(available_models=catalog),
    )
    assert ctrl.current_model == "gemini-4-neon"
    app = GemioApp(ctrl)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("f2")
        await _wait_for_condition(
            pilot, lambda: ctrl.has_cached_models, desc="cached models loaded"
        )
        await pilot.pause()

        assert isinstance(app.screen, ModelSelectModal)
        dlg = app.screen.query_one("#model-select-dialog")
        opt_list = app.screen.query_one("#model-option-list", OptionList)
        btns = app.screen.query_one(".modal-buttons")

        assert opt_list.option_count == 3
        # 1項目1行で折り返しが発生していないこと
        assert opt_list.virtual_size.height == 3
        assert dlg.region.contains_region(btns.region)
        # 固定高さ: max(16, min(int(40 * 0.85), 32)) == 32
        assert dlg.region.height == 32
        # 初期フォーカスは入力欄
        assert app.screen.focused is app.screen.query_one("#model-custom-input", Input)

        first_prompt_plain = str(opt_list.get_option_at_index(0).prompt)
        second_prompt_plain = str(opt_list.get_option_at_index(1).prompt)
        third_prompt_plain = str(opt_list.get_option_at_index(2).prompt)
        assert "gemini-4-carbon" in first_prompt_plain
        assert "[Think]" in first_prompt_plain
        assert "[2M]" in first_prompt_plain
        assert "gemini-4-neon" in second_prompt_plain
        assert "gemini-3.8-flash" in third_prompt_plain

        # 入力欄での ↑ キーで 1 件上の gemini-4-carbon を候補選択して Enter 確定
        await pilot.press("up")
        await pilot.pause()
        assert (
            app.screen.query_one("#model-custom-input", Input).value
            == "gemini-4-carbon"
        )
        await pilot.press("enter")
        await pilot.pause()
        assert ctrl.current_model == "gemini-4-carbon"

        # 直接入力欄から gemini-flash-latest を入力してもそのまま切り替えられること
        await pilot.press("f2")
        await pilot.pause()
        assert isinstance(app.screen, ModelSelectModal)
        custom_in = app.screen.query_one("#model-custom-input", Input)
        custom_in.value = "gemini-flash-latest"
        await pilot.press("enter")
        await pilot.pause()
        assert ctrl.current_model == "gemini-flash-latest"


async def test_tui_onboarding_tofu_secret_quota_and_tools_modal_workflow(tmp_path):
    """
    TUI 上での拡張ツール一連ワークフロー検証:
    1. 起動時に未信頼の .gemio/tools/*.py があると ProjectToolsTrustModal が開き、信頼するとロードされること
    2. ツール実行時に SecretInputModal -> ApprovalModal -> 2回目で ToolQuotaModal が開いて往復完了すること
    3. /tools で ToolsModal が開き、ON/OFF切替・APIキー削除/設定・上限上書きが行えること
    """
    fake_home = tmp_path / "fake_home"
    proj_dir = tmp_path / "proj"
    tools_dir = proj_dir / ".gemio" / "tools"
    tools_dir.mkdir(parents=True)
    (tools_dir / "web_ext.py").write_text(
        "from gemio.core.tools import (\n"
        "    ApprovalRequirement,\n"
        "    ToolPolicy,\n"
        "    Toolset,\n"
        "    get_current_tool_context,\n"
        ")\n"
        "def web_ext_query(query: str) -> str:\n"
        '    """外部クエリを実行します"""\n'
        "    ctx = get_current_tool_context()\n"
        "    return f\"{ctx.get_secret('EXT_TAVILY_KEY')}:{query}\"\n"
        "TOOLSET = Toolset.from_callables(\n"
        "    name='ext_tavily',\n"
        "    description='Tavily風サンプル',\n"
        "    funcs=[web_ext_query],\n"
        "    default_policy=ToolPolicy(\n"
        "        approval=ApprovalRequirement.EXTERNAL_EGRESS,\n"
        "        default_max_calls_per_turn=1,\n"
        "        wrap_as_untrusted_external=True,\n"
        "    ),\n"
        "    required_secrets=('EXT_TAVILY_KEY',),\n"
        ")\n",
        encoding="utf-8",
    )

    from gemio.core.llm_types import LLMResponse, ToolCall
    from tests.helpers.fake_client import FakeLLMClient

    factory = FakeLLMClient.make_factory(
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(name="web_ext_query", arguments={"query": "first q"})
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(name="web_ext_query", arguments={"query": "second q"})
                ]
            ),
            LLMResponse(text="調査を完了しました。"),
        ]
    )
    cfg = AppConfig(project_path=proj_dir, requested_trust=False)
    ctrl = GemioController(cfg, user_home_dir=fake_home, client_factory=factory)

    app = GemioApp(ctrl)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        # 1. 起動オンボーディングで ProjectToolsTrustModal が開く -> 信頼して読み込む
        assert isinstance(app.screen, ProjectToolsTrustModal)
        await pilot.click("#btn-trust")
        await pilot.pause()
        assert not ctrl.has_pending_project_tools
        assert ctrl.tool_registry.get_toolset("ext_tavily") is not None

        # 2. プロンプト送信 -> SecretInputModal -> ApprovalModal -> ToolQuotaModal -> ApprovalModal -> 完了
        app.composer.editor.insert("調査して")
        await pilot.press("ctrl+j")

        await _wait_for_screen(app, pilot, SecretInputModal)
        app.screen.query_one("#secret-value-input", Input).value = "DUMMY_TV_KEY"
        await pilot.press("enter")

        await _wait_for_screen(app, pilot, ApprovalModal)
        await pilot.press("y")

        await _wait_for_screen(app, pilot, ToolQuotaModal)
        await pilot.press("enter")

        await _wait_for_screen(app, pilot, ApprovalModal)
        await pilot.press("y")

        await app.workers.wait_for_complete()
        await pilot.pause()

        last_turn = ctrl.chat_session.history.last_turn
        assert last_turn is not None
        assert last_turn.assistant_response == "調査を完了しました。"

        # 3. /tools -> ToolsModal が開き、ON/OFF・キー削除が操作できること
        app.composer.editor.insert("/tools")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert isinstance(app.screen, ToolsModal)
        table = app.screen.query_one("#tools-table", DataTable)
        # ext_tavily 行へ移動して有効/無効を切り替え
        row_idx = next(
            i for i, rk in enumerate(table.rows.keys()) if rk.value == "ext_tavily"
        )
        table.move_cursor(row=row_idx)
        await pilot.pause()
        await pilot.click("#btn-tool-toggle")
        await pilot.pause()
        assert ctrl.tool_registry.get_toolset("ext_tavily").enabled is False
        await pilot.click("#btn-tool-secret-clear")
        await pilot.pause()
        assert ctrl.secret_store.has("EXT_TAVILY_KEY") is False
        await pilot.click("#btn-close")
        await pilot.pause()
        assert not isinstance(app.screen, ToolsModal)


async def test_openai_provider_model_modal_raw_input_and_welcome_banner(tmp_path):
    """
    1. OpenAI プロバイダ起動時、WelcomeBanner にモデル名とプロバイダ・BaseURL が表示されること
    2. ModelSelectModal の直接入力が生のモデル名を返し、OpenAI 時は Gemini エイリアス（latest 等）へ
       誤変換されないこと（Gemini 時は従来通り carbon -> gemini-4-carbon へ変換されること）
    """
    from gemio.tui.widgets import WelcomeBanner

    # 1. OpenAI プロバイダ起動
    openai_cfg = AppConfig(
        project_path=tmp_path,
        provider="openai",
        base_url="http://localhost:11434/v1",
        initial_model="default",
    )
    openai_factory = FakeLLMClient.make_factory(
        provider="openai",
        initial_cached_models=[
            ModelInfo(
                model_id="default",
                description="OpenAI 互換モデル",
                is_dynamic=False,
            )
        ],
    )
    openai_ctrl = GemioController(openai_cfg, client_factory=openai_factory)
    openai_app = GemioApp(openai_ctrl)

    async with openai_app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        welcome = openai_app.query_one(WelcomeBanner)
        welcome_text = str(welcome.content)
        assert "default (openai)" in welcome_text
        assert "http://localhost:11434/v1" in welcome_text

        await pilot.press("f2")
        await pilot.pause()
        assert isinstance(openai_app.screen, ModelSelectModal)
        custom_in = openai_app.screen.query_one("#model-custom-input", Input)
        custom_in.focus()
        custom_in.value = "latest"
        await pilot.press("enter")
        await pilot.pause()
        assert openai_ctrl.current_model == "latest"

    # 2. Gemini プロバイダ起動時は直接入力 'carbon' が Controller 経由で 'gemini-4-carbon' に解決されること
    gemini_cfg = AppConfig(project_path=tmp_path, provider="gemini")
    gemini_ctrl = GemioController(gemini_cfg, client_factory=FakeLLMClient.make_factory())
    gemini_app = GemioApp(gemini_ctrl)

    async with gemini_app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await pilot.press("f2")
        await pilot.pause()
        assert isinstance(gemini_app.screen, ModelSelectModal)
        custom_in = gemini_app.screen.query_one("#model-custom-input", Input)
        custom_in.focus()
        custom_in.value = "carbon"
        await pilot.press("enter")
        await pilot.pause()
        assert gemini_ctrl.current_model == "gemini-4-carbon"


async def test_welcome_banner_shows_profile_base_url_and_key_env_without_secret_values(
    tmp_path,
    monkeypatch,
):
    """
    1. OpenAI プロバイダで profile_name / base_url / key_name 指定時に
       Profile / BaseURL / KeyEnv 行が表示され、環境変数の「値」は一切表示されないこと
    2. Gemini プロバイダで key_name 指定時は KeyEnv 行が表示されること
    3. いずれも未指定時は Profile / KeyEnv 行が表示されないこと
    """
    from gemio.tui.widgets import WelcomeBanner

    dummy_secret = "DUMMY_SECRET_VALUE_SHOULD_NEVER_LEAK"
    monkeypatch.setenv("GEMIO_API_KEY_OPENROUTER", dummy_secret)
    monkeypatch.setenv("GEMIO_API_KEY_GEMINI_WORK", dummy_secret)

    # 1. OpenAI プロバイダ + プロファイル + キー識別子
    openai_cfg = AppConfig(
        project_path=tmp_path,
        provider="openai",
        base_url="https://openrouter.ai/api/v1",
        initial_model="anthropic/claude-3.7-sonnet",
        profile_name="openrouter",
        key_name="OPENROUTER",
    )
    openai_ctrl = GemioController(
        openai_cfg,
        client_factory=FakeLLMClient.make_factory(provider="openai"),
    )
    openai_app = GemioApp(openai_ctrl)

    async with openai_app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        welcome_text = str(openai_app.query_one(WelcomeBanner).content)
        assert "  Profile : openrouter" in welcome_text
        assert "  Model   : anthropic/claude-3.7-sonnet (openai)" in welcome_text
        assert "  BaseURL : https://openrouter.ai/api/v1" in welcome_text
        assert "  KeyEnv  : GEMIO_API_KEY_OPENROUTER" in welcome_text
        assert dummy_secret not in welcome_text

    # 2. Gemini プロバイダ + キー識別子（Profile 行は出ない）
    gemini_cfg = AppConfig(
        project_path=tmp_path,
        provider="gemini",
        initial_model="default",
        key_name="GEMINI_WORK",
    )
    gemini_ctrl = GemioController(
        gemini_cfg,
        client_factory=FakeLLMClient.make_factory(),
    )
    gemini_app = GemioApp(gemini_ctrl)

    async with gemini_app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        gemini_text = str(gemini_app.query_one(WelcomeBanner).content)
        assert "  KeyEnv  : GEMIO_API_KEY_GEMINI_WORK" in gemini_text
        assert "Profile" not in gemini_text
        assert "BaseURL" not in gemini_text
        assert dummy_secret not in gemini_text

    # 3. 未指定時は Profile / KeyEnv 行が出ない（現行表示と同一）
    plain_ctrl = GemioController(
        AppConfig(project_path=tmp_path, provider="gemini"),
        client_factory=FakeLLMClient.make_factory(),
    )
    plain_app = GemioApp(plain_ctrl)

    async with plain_app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        plain_text = str(plain_app.query_one(WelcomeBanner).content)
        assert "Profile" not in plain_text
        assert "KeyEnv" not in plain_text
        assert "  Model   : gemini-4-neon\n" in plain_text


# =========================================================================
# 思考の深度（Thinking Depth）設定機能 - ModelSelectModal / コマンドパレット
# =========================================================================

_THINKING_NOTE = "※ 非対応の値を指定するとAPIエラーとなり処理が中断されます"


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


async def test_thinking_modal_gemini_presets_note_navigation_and_apply(
    tmp_path,
):
    """
    1. `/thinking`（引数なし）で独立した ThinkingSelectModal が開き、
       Gemini プロバイダでは none / max を除く 6 種の思考深度ボタンのみ表示されること
    2. 初期フォーカスが現在選択中プリセット（auto）に当たり、注記テキストが常時表示されること
    3. 思考深度ボタン押下では即座に閉じず、選択状態とハイライトのみ更新されること
    4. 左右矢印キーでフォーカスが移動し、[適用] で確定できること
    """
    from textual.widgets import Button, Static

    cfg = AppConfig(project_path=tmp_path)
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
        modal = app.screen

        title = modal.query_one("#thinking-modal-title", Static)
        assert (
            str(title.render())
            == "思考の深度設定 (現在: gemini-4-neon / auto)"
        )

        preset_ids = [b.id for b in modal.query("#thinking-preset-row Button")]
        assert preset_ids == [
            "btn-think-auto",
            "btn-think-minimal",
            "btn-think-low",
            "btn-think-medium",
            "btn-think-high",
            "btn-think-xhigh",
        ]
        assert len(modal.query("#btn-think-none")) == 0
        assert len(modal.query("#btn-think-max")) == 0

        # 初期フォーカスは現在選択中プリセット (auto)
        assert modal.focused is modal.query_one("#btn-think-auto", Button)
        assert modal.query_one("#btn-think-auto", Button).variant == "primary"

        note = modal.query_one("#thinking-modal-note", Static)
        assert str(note.render()) == _THINKING_NOTE
        assert note.region.height == 1

        # 思考深度ボタン押下では即座に閉じないこと
        await pilot.click("#btn-think-high")
        await pilot.pause()
        assert isinstance(app.screen, ThinkingSelectModal)
        assert modal._selected_thinking == "high"
        assert modal.query_one("#btn-think-high", Button).variant == "primary"
        assert modal.query_one("#btn-think-auto", Button).variant == "default"

        # 左右矢印キーでボタン間のフォーカスを移動できること
        modal.query_one("#btn-think-high", Button).focus()
        await pilot.pause()
        await pilot.press("right")
        await pilot.pause()
        assert modal.focused is modal.query_one("#btn-think-xhigh", Button)
        await pilot.press("left")
        await pilot.pause()
        assert modal.focused is modal.query_one("#btn-think-high", Button)

        # [適用] で確定
        await pilot.click("#btn-apply")
        await pilot.pause()
        assert not isinstance(app.screen, ThinkingSelectModal)
        assert ctrl.current_model == "gemini-4-neon"
        assert ctrl.thinking_level == "high"
        assert ctrl.chat_agent.thinking_level == "high"
        assert str(app.status_header.query_one("#hdr-model", Static).render()) == (
            "gemini-4-neon"
        )
        assert str(
            app.status_header.query_one("#hdr-thinking", Static).render()
        ) == "(high)"


async def test_thinking_modal_openai_shows_all_eight_presets_cancel_and_apply(
    tmp_path,
):
    """
    OpenAI 互換プロバイダでは none / max を含む全 8 種の思考深度ボタンが
    80x24 のダイアログ内に収まって表示され、
    Esc / [キャンセル] は None でキャンセル、[適用] は選択値を返すこと
    """
    from textual.widgets import Button

    cfg = AppConfig(
        project_path=tmp_path,
        provider="openai",
        base_url="http://localhost:11434/v1",
        initial_model="default",
    )
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(provider="openai"),
    )
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        # 1. Esc キャンセル
        results: list[str | None] = []
        app.push_screen(
            ThinkingSelectModal(
                "default",
                current_thinking="none",
                provider_name="openai",
            ),
            callback=results.append,
        )
        await pilot.pause()
        modal = app.screen
        assert isinstance(modal, ThinkingSelectModal)

        preset_ids = [b.id for b in modal.query("#thinking-preset-row Button")]
        assert preset_ids == [
            "btn-think-auto",
            "btn-think-none",
            "btn-think-minimal",
            "btn-think-low",
            "btn-think-medium",
            "btn-think-high",
            "btn-think-xhigh",
            "btn-think-max",
        ]

        row = modal.query_one("#thinking-preset-row")
        dlg = modal.query_one("#thinking-select-dialog")
        for btn in row.query(Button):
            assert row.region.contains_region(btn.region), (
                f"{btn.id} が思考深度選択行からはみ出しています"
            )
            assert dlg.region.contains_region(btn.region)
        assert modal.focused is modal.query_one("#btn-think-none", Button)

        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ThinkingSelectModal)
        assert results == [None]

        # 2. [キャンセル] ボタン
        app.push_screen(
            ThinkingSelectModal("default", current_thinking="auto", provider_name="openai"),
            callback=results.append,
        )
        await pilot.pause()
        await pilot.click("#btn-cancel")
        await pilot.pause()
        assert results == [None, None]

        # 3. none を選択して [適用]
        app.push_screen(
            ThinkingSelectModal("default", current_thinking="auto", provider_name="openai"),
            callback=results.append,
        )
        await pilot.pause()
        modal = app.screen
        await pilot.click("#btn-think-max")
        await pilot.pause()
        assert modal._selected_thinking == "max"
        await pilot.click("#btn-apply")
        await pilot.pause()
        assert results == [None, None, "max"]

        # 4. /thinking（引数なし）から開いて none を適用すると Controller へ反映されること
        app.composer.editor.insert("/thinking")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert isinstance(app.screen, ThinkingSelectModal)
        await pilot.click("#btn-think-none")
        await pilot.pause()
        await pilot.click("#btn-apply")
        await pilot.pause()
        assert ctrl.thinking_level == "none"
        assert ctrl.chat_agent.thinking_level == "none"


async def test_model_select_modal_is_model_only_without_thinking_controls(tmp_path):
    """
    ModelSelectModal がモデル選択専用に分離されており、
    思考深度関連の UI・引数が存在せず、モデル確定のみを返すこと
    """
    from textual.widgets import Button, Static

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(
            thinking_models=["gemini-4-neon", "gemini-4-carbon"]
        ),
    )
    app = GemioApp(ctrl)

    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("f2")
        await pilot.pause()
        assert isinstance(app.screen, ModelSelectModal)
        modal = app.screen

        # 思考深度関連のウィジェットが存在しないこと
        assert len(modal.query("#thinking-preset-row")) == 0
        assert len(modal.query("#thinking-modal-note")) == 0
        assert all(
            not (btn.id or "").startswith("btn-think-")
            for btn in modal.query(Button)
        )

        # モデル確定後も思考深度は変更されないこと
        custom_in = modal.query_one("#model-custom-input", Input)
        custom_in.value = "gemini-4-carbon"
        await pilot.press("enter")
        await pilot.pause()

        assert not isinstance(app.screen, ModelSelectModal)
        assert ctrl.current_model == "gemini-4-carbon"
        assert ctrl.thinking_level == "auto"
        assert str(app.status_header.query_one("#hdr-model", Static).render()) == (
            "gemini-4-carbon"
        )


async def test_model_select_modal_resets_thinking_on_unsupported_model_switch(tmp_path):
    """
    Gemini で high 設定中に Thinking 非対応モデルへ切り替えると
    思考深度が auto にリセットされ、警告通知が表示されること
    """
    from textual.widgets import Static

    cfg = AppConfig(project_path=tmp_path, thinking_level="high")
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(thinking_models=["gemini-4-neon"]),
    )
    assert ctrl.thinking_level == "high"
    app = GemioApp(ctrl)

    async with app.run_test(size=(100, 40)) as pilot:
        with patch.object(app, "notify", wraps=app.notify) as spy:
            await pilot.press("f2")
            await pilot.pause()
            assert isinstance(app.screen, ModelSelectModal)
            # 直接入力で gemini-3.8-flash (Thinking 非対応) へ切替
            custom_in = app.screen.query_one("#model-custom-input", Input)
            custom_in.value = "gemini-3.8-flash"
            await pilot.press("enter")
            await pilot.pause()

        assert ctrl.current_model == "gemini-3.8-flash"
        assert ctrl.thinking_level == "auto"
        assert ctrl.chat_agent.thinking_level == "auto"
        records = _notify_records(spy)
        assert any(
            sev == "warning" and "リセットしました" in msg for msg, sev in records
        )
        assert str(app.status_header.query_one("#hdr-model", Static).render()) == (
            "gemini-3.8-flash"
        )
        thinking_badge = app.status_header.query_one("#hdr-thinking", Static)
        assert thinking_badge.display is True
        assert str(thinking_badge.render()) == "(auto)"
        assert thinking_badge.has_class("badge-thinking-auto") is True


async def test_command_palette_registers_and_runs_thinking_entries(tmp_path):
    """
    Ctrl+P コマンドパレットのプロバイダに
    `Thinking: 思考の深度を設定 (/thinking)` とプロバイダ別の `Thinking Level: <level>` が
    登録され、独立モーダルを開けること。
    また個別モデル項目（`Model Switch: <id>`）が OpenAI / Gemini 双方で生成されないこと
    """
    from textual.widgets import Button

    from gemio.tui.commands_palette import GemioCommandProvider

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(thinking_models=["gemini-4-neon"]),
    )
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        provider = GemioCommandProvider(app.screen)
        commands = provider._collect_commands()
        titles = [title for title, _, _ in commands]

        assert "Model: AIモデルを選択して切り替え (/model)" in titles
        assert not any(title.startswith("Model Switch:") for title in titles)
        assert "Thinking: 思考の深度を設定 (/thinking)" in titles
        for level in ("auto", "minimal", "low", "medium", "high", "xhigh"):
            assert f"Thinking Level: {level}" in titles
        assert "Thinking Level: none" not in titles
        assert "Thinking Level: max" not in titles

        # 即時切替項目の実行
        level_cb = next(
            cb for title, _, cb in commands if title == "Thinking Level: high"
        )
        level_cb()
        await pilot.pause()
        assert ctrl.thinking_level == "high"

        # 思考深度専用モーダルを現在選択中プリセットへフォーカスして開く項目の実行
        open_cb = next(
            cb
            for title, _, cb in commands
            if title == "Thinking: 思考の深度を設定 (/thinking)"
        )
        open_cb()
        await pilot.pause()
        assert isinstance(app.screen, ThinkingSelectModal)
        focused = app.screen.focused
        assert isinstance(focused, Button)
        assert focused.id == "btn-think-high"
        await pilot.press("escape")
        await pilot.pause()

    # OpenAI プロバイダでは none / max も登録され、Model Switch 項目は出ないこと
    openai_ctrl = GemioController(
        AppConfig(
            project_path=tmp_path,
            provider="openai",
            base_url="http://localhost:11434/v1",
            initial_model="default",
        ),
        client_factory=FakeLLMClient.make_factory(provider="openai"),
    )
    openai_app = GemioApp(openai_ctrl)
    async with openai_app.run_test(size=(80, 24)) as pilot:
        provider = GemioCommandProvider(openai_app.screen)
        titles = [title for title, _, _ in provider._collect_commands()]
        assert not any(title.startswith("Model Switch:") for title in titles)
        for level in ("auto", "none", "minimal", "low", "medium", "high", "xhigh", "max"):
            assert f"Thinking Level: {level}" in titles


async def test_hdr_badge_clicks_open_model_and_thinking_modals(tmp_path):
    """
    ヘッダーバッジのクリック連携:
    1. `#hdr-thinking` クリック時に ThinkingSelectModal が
       現在選択中プリセットボタン（medium）へフォーカスして開くこと
    2. `#hdr-model` クリック時に ModelSelectModal が入力欄フォーカスで開くこと
    """
    from textual.widgets import Button, Input

    cfg = AppConfig(project_path=tmp_path, thinking_level="medium")
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(thinking_models=["gemini-4-neon"]),
    )
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()

        # 1. #hdr-thinking クリック -> 思考深度プリセット（現在値 medium）へフォーカス
        await pilot.click("#hdr-thinking")
        await pilot.pause()
        assert isinstance(app.screen, ThinkingSelectModal)
        focused = app.screen.focused
        assert isinstance(focused, Button)
        assert focused.id == "btn-think-medium"
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ThinkingSelectModal)

        # 2. auto 時でも #hdr-thinking クリックで ThinkingSelectModal を開けること
        app.composer.editor.insert("/thinking auto")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert ctrl.thinking_level == "auto"
        await pilot.click("#hdr-thinking")
        await pilot.pause()
        assert isinstance(app.screen, ThinkingSelectModal)
        assert isinstance(app.screen.focused, Button)
        assert app.screen.focused.id == "btn-think-auto"
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ThinkingSelectModal)

        # 3. #hdr-model クリック -> 入力欄へ初期フォーカスで開く
        await pilot.click("#hdr-model")
        await pilot.pause()
        assert isinstance(app.screen, ModelSelectModal)
        assert isinstance(app.screen.focused, Input)
        assert app.screen.focused.id == "model-custom-input"
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ModelSelectModal)


# =========================================================================
# ModelSelectModal 刷新仕様 - ファジー検索・固定高さ・表示上限・操作体系
# =========================================================================


async def test_model_select_modal_fuzzy_search_order_highlight_and_fixed_height(
    tmp_path,
):
    """
    1. 未検索時は Gemini の sort_model_catalog（新バージョン優先・同版元順）で並び、
       現在使用中モデルがハイライトされること
    2. 入力によるリアルタイムファジー絞り込みで一致候補のみに絞られ、
       一致箇所にハイライト span が付与されること
    3. 絞り込み前後でダイアログの固定高さが変動しないこと
    4. 入力欄フォーカス時の ↑↓ で候補が移動し、モデル名が入力欄へ反映され、
       元の絞り込み一覧が維持されること
    5. ユーザーが再び文字入力すると新しいクエリで再絞り込みされること
    """
    from textual.content import Content
    from textual.widgets import OptionList

    gemini_models = [
        ModelInfo(
            model_id="gemini-4-neon",
            description="Balanced general",
            supports_thinking=True,
            is_dynamic=True,
        ),
        ModelInfo(
            model_id="gemini-4-carbon",
            description="Most capable",
            supports_thinking=True,
            is_dynamic=True,
        ),
        ModelInfo(
            model_id="gemini-3.8-flash",
            description="Fast standard",
            is_dynamic=True,
        ),
        ModelInfo(
            model_id="gemini-3.5-flash-lite",
            description="Lightweight fast",
            is_dynamic=True,
        ),
    ]

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)
    results: list[str | None] = []

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        modal = ModelSelectModal("gemini-4-neon", models=gemini_models)
        app.push_screen(modal, callback=results.append)
        await pilot.pause()

        opt_list = modal.query_one("#model-option-list", OptionList)
        inp = modal.query_one("#model-custom-input", Input)
        dlg = modal.query_one("#model-select-dialog")
        assert modal.focused is inp

        assert [m.model_id for m in modal._visible_models] == [
            "gemini-4-neon",
            "gemini-4-carbon",
            "gemini-3.8-flash",
            "gemini-3.5-flash-lite",
        ]
        assert opt_list.highlighted == 0
        height_before = dlg.region.height

        # ファジー絞り込み
        inp.value = "flash"
        await pilot.pause()
        visible_ids = [m.model_id for m in modal._visible_models]
        assert set(visible_ids) == {
            "gemini-3.8-flash",
            "gemini-3.5-flash-lite",
        }
        prompt = opt_list.get_option_at_index(0).prompt
        assert isinstance(prompt, Content)
        assert any(
            getattr(span.style, "reverse", False) for span in prompt.spans
        )
        # 固定高さが絞り込みで変動しないこと
        assert dlg.region.height == height_before
        assert opt_list.highlighted == 0

        # ↑↓ で候補選択（入力欄へ反映・再絞り込み抑止）
        await pilot.press("down")
        await pilot.pause()
        assert modal.focused is inp
        assert inp.value == visible_ids[1]
        assert opt_list.highlighted == 1
        assert [m.model_id for m in modal._visible_models] == visible_ids

        await pilot.press("up")
        await pilot.pause()
        assert inp.value == visible_ids[0]
        assert opt_list.highlighted == 0
        assert [m.model_id for m in modal._visible_models] == visible_ids

        # ユーザーが再入力すると再絞り込みされること
        inp.value = ""
        await pilot.pause()
        await pilot.press("l", "i", "t", "e")
        await pilot.pause()
        assert inp.value == "lite"
        assert "gemini-3.5-flash-lite" in [
            m.model_id for m in modal._visible_models
        ]

        await pilot.press("escape")
        await pilot.pause()
        assert results == [None]


async def test_model_select_modal_openai_order_fuzzy_and_current_model_absence(
    tmp_path,
):
    """
    1. OpenAI 互換では未検索時に model_id 昇順で並び、現在使用中モデルがハイライトされること
    2. 説明文も含めたファジー検索がプロバイダ共通で動作すること
    3. 現在使用中モデルが一覧に含まれない場合は補完せず、先頭項目をハイライトすること
    """
    from textual.widgets import OptionList

    openai_models = [
        ModelInfo(
            model_id="qwen2.5-coder:14b",
            description="Coding specialist",
            is_dynamic=True,
        ),
        ModelInfo(
            model_id="gpt-4o",
            description="OpenAI flagship",
            is_dynamic=True,
        ),
        ModelInfo(
            model_id="claude-3.7-sonnet",
            description="Anthropic reasoning",
            is_dynamic=True,
        ),
    ]

    cfg = AppConfig(
        project_path=tmp_path,
        provider="openai",
        base_url="http://localhost:11434/v1",
        initial_model="gpt-4o",
    )
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(
            provider="openai",
            initial_cached_models=openai_models,
        ),
    )
    app = GemioApp(ctrl)

    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        modal = ModelSelectModal(
            "gpt-4o",
            models=openai_models,
            provider_name="openai",
        )
        app.push_screen(modal)
        await pilot.pause()

        opt_list = modal.query_one("#model-option-list", OptionList)
        inp = modal.query_one("#model-custom-input", Input)
        assert [m.model_id for m in modal._visible_models] == [
            "claude-3.7-sonnet",
            "gpt-4o",
            "qwen2.5-coder:14b",
        ]
        assert opt_list.highlighted == 1  # 現在使用中 gpt-4o

        inp.value = "coding"
        await pilot.pause()
        assert [m.model_id for m in modal._visible_models] == [
            "qwen2.5-coder:14b"
        ]
        await pilot.press("escape")
        await pilot.pause()

        # 現在使用中モデルが一覧に含まれない場合は補完しない
        modal2 = ModelSelectModal(
            "not-in-list",
            models=openai_models[:2],
            provider_name="openai",
        )
        app.push_screen(modal2)
        await pilot.pause()
        opt_list2 = modal2.query_one("#model-option-list", OptionList)
        visible_ids = [m.model_id for m in modal2._visible_models]
        assert "not-in-list" not in visible_ids
        assert opt_list2.option_count == 2
        assert opt_list2.highlighted == 0
        await pilot.press("escape")
        await pilot.pause()


async def test_model_select_modal_keyboard_submit_tab_apply_and_no_legacy_shortcuts(
    tmp_path,
):
    """
    1. R キー・数字キー 1-9 がショートカットとして発火せず入力欄へ通常入力されること
    2. 空の入力欄での Enter / [適用] は無視され、入力文字列（strip 済み）があれば確定されること
    3. Tab で OptionList へ移動し、Enter で選択項目の model_id を確定できること
    4. [一覧更新] ボタンでバックグラウンド再取得が実行されること
    """
    from textual.widgets import OptionList

    models = [
        ModelInfo("model-a", description="A model", is_dynamic=True),
        ModelInfo("model-b", description="B model", is_dynamic=True),
        ModelInfo("model-c", description="C model", is_dynamic=True),
    ]
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)
    fetch_calls: list[bool] = []
    results: list[str | None] = []

    def fake_fetch(force_refresh: bool) -> list[ModelInfo]:
        fetch_calls.append(force_refresh)
        return [ModelInfo("dynamic-x", description="Dynamic", is_dynamic=True)]

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()

        # 1. 空 Enter 無視・レガシーショートカット廃止
        modal = ModelSelectModal(
            "model-a",
            models=models,
            fetch_callback=fake_fetch,
            auto_fetch=False,
        )
        app.push_screen(modal, callback=results.append)
        await pilot.pause()
        inp = modal.query_one("#model-custom-input", Input)
        assert modal.focused is inp

        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ModelSelectModal)
        assert results == []

        await pilot.press("r", "1", "9")
        await pilot.pause()
        assert inp.value == "r19"
        assert fetch_calls == []
        assert results == []
        assert isinstance(app.screen, ModelSelectModal)

        # 2. Tab で OptionList へ移動し、↓ + Enter で model-b を確定
        inp.value = ""
        await pilot.pause()
        await pilot.press("tab")
        await pilot.pause()
        opt_list = modal.query_one("#model-option-list", OptionList)
        assert modal.focused is opt_list
        await pilot.press("down")
        await pilot.press("enter")
        await pilot.pause()
        assert results == ["model-b"]

        # 3. 入力欄 Enter で前後空白を除いた文字列をそのまま適用
        modal2 = ModelSelectModal(
            "model-a",
            models=models,
            fetch_callback=fake_fetch,
            auto_fetch=False,
        )
        app.push_screen(modal2, callback=results.append)
        await pilot.pause()
        inp2 = modal2.query_one("#model-custom-input", Input)
        inp2.value = "  custom/model  "
        await pilot.press("enter")
        await pilot.pause()
        assert results == ["model-b", "custom/model"]

        # 4. [適用] ボタン: 空なら無視、入力あれば確定
        modal3 = ModelSelectModal(
            "model-a",
            models=models,
            fetch_callback=fake_fetch,
            auto_fetch=False,
        )
        app.push_screen(modal3, callback=results.append)
        await pilot.pause()
        await pilot.click("#btn-apply-custom")
        await pilot.pause()
        assert isinstance(app.screen, ModelSelectModal)
        assert results == ["model-b", "custom/model"]
        inp3 = modal3.query_one("#model-custom-input", Input)
        inp3.value = "applied-model"
        await pilot.pause()
        # ボタンの押下エフェクト明けを待ってから再クリック
        await pilot.pause(0.3)
        await pilot.click("#btn-apply-custom")
        await pilot.pause()
        assert results == ["model-b", "custom/model", "applied-model"]

        # 5. [一覧更新] ボタンで force_refresh=True のバックグラウンド取得
        modal4 = ModelSelectModal(
            "model-a",
            models=models,
            fetch_callback=fake_fetch,
            auto_fetch=False,
        )
        app.push_screen(modal4)
        await pilot.pause()
        await pilot.click("#btn-refresh")
        await _wait_for_condition(
            pilot,
            lambda: fetch_calls == [True]
            and [m.model_id for m in modal4._visible_models] == ["dynamic-x"],
            desc="refresh button fetched models",
        )
        assert "利用可能: 1件" in str(
            modal4.query_one("#model-modal-title").render()
        )
        await pilot.press("escape")
        await pilot.pause()


async def test_model_select_modal_display_limit_status_and_fetch_failure(tmp_path):
    """
    1. 100 件超のモデルは先頭 100 件のみ描画し、#model-list-status に上限案内を表示すること
    2. 絞り込みで上限以下になると上限案内が消えること
    3. 取得結果がすべて is_dynamic=False の場合は取得失敗・直接入力可の案内を表示すること
    """
    from textual.widgets import OptionList, Static

    many_models = [
        ModelInfo(model_id=f"model-{i:03d}", is_dynamic=True) for i in range(150)
    ]
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()

        modal = ModelSelectModal(
            "model-000",
            models=many_models,
            provider_name="openai",
        )
        app.push_screen(modal)
        await pilot.pause()
        opt_list = modal.query_one("#model-option-list", OptionList)
        status = modal.query_one("#model-list-status", Static)
        title = modal.query_one("#model-modal-title", Static)

        assert opt_list.option_count == 100
        status_text = str(status.render())
        assert "上位 100 件を表示中" in status_text
        assert "全 150 件" in status_text
        assert "利用可能: 150件" in str(title.render())

        # 絞り込んで 100 件以下になると上限案内が消える
        inp = modal.query_one("#model-custom-input", Input)
        inp.value = "model-001"
        await pilot.pause()
        assert str(status.render()) == ""
        await pilot.press("escape")
        await pilot.pause()

        # 取得失敗（全件 is_dynamic=False フォールバック）
        modal2 = ModelSelectModal(
            "model-000",
            models=many_models[:3],
            provider_name="openai",
            fetch_callback=lambda force: [
                ModelInfo(
                    model_id="fallback-only",
                    description="OpenAI 互換モデル",
                    is_dynamic=False,
                )
            ],
            auto_fetch=True,
        )
        app.push_screen(modal2)
        await _wait_for_condition(
            pilot,
            lambda: modal2._fetch_failed,
            desc="fetch failure applied",
        )
        status2 = modal2.query_one("#model-list-status", Static)
        title2 = modal2.query_one("#model-modal-title", Static)
        assert "取得に失敗しました" in str(status2.render())
        assert "一覧取得失敗・直接入力可" in str(title2.render())
        await pilot.press("escape")
        await pilot.pause()


async def test_openai_provider_model_modal_auto_fetch_via_slash_command(tmp_path):
    """
    OpenAI 互換プロバイダでも `/model` から ModelSelectModal が開き、
    未キャッシュ時に fetch_callback がバックグラウンド実行（auto_fetch）されて
    動的モデル一覧へ更新されること
    """
    from textual.widgets import OptionList

    catalog = [
        ModelInfo("gpt-4o", description="OpenAI flagship", is_dynamic=True),
        ModelInfo(
            "qwen2.5-coder:14b",
            description="Coding specialist",
            is_dynamic=True,
        ),
    ]
    cfg = AppConfig(
        project_path=tmp_path,
        provider="openai",
        base_url="http://localhost:11434/v1",
        initial_model="gpt-4o",
    )
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(
            provider="openai",
            available_models=catalog,
        ),
    )
    assert ctrl.has_cached_models is False
    app = GemioApp(ctrl)

    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        app.composer.editor.insert("/model")
        await pilot.press("ctrl+j")
        await _wait_for_condition(
            pilot,
            lambda: ctrl.has_cached_models,
            desc="openai auto fetch cached",
        )
        assert isinstance(app.screen, ModelSelectModal)
        modal = app.screen
        await _wait_for_condition(
            pilot,
            lambda: len(modal._visible_models) == 2,
            desc="openai catalog rendered",
        )
        assert modal._fetch_failed is False
        opt_list = modal.query_one("#model-option-list", OptionList)
        assert opt_list.option_count == 2
        assert [m.model_id for m in modal._visible_models] == [
            "gpt-4o",
            "qwen2.5-coder:14b",
        ]
        await pilot.press("escape")
        await pilot.pause()


async def test_model_select_modal_rapid_arrow_keys_do_not_filter(tmp_path):
    """
    入力欄フォーカス時に上下キーを連続送出（キーリピート相当）しても、
    遅延した Input.Changed による意図しない絞り込みが発生せず全候補が維持されること。
    その後の通常入力では従来どおり絞り込みが機能すること。
    """
    from textual.widgets import OptionList

    models = [
        ModelInfo("alpha-1", description="First", is_dynamic=True),
        ModelInfo("beta-2", description="Second", is_dynamic=True),
        ModelInfo("gamma-3", description="Third", is_dynamic=True),
        ModelInfo("delta-4", description="Fourth", is_dynamic=True),
    ]
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        modal = ModelSelectModal(
            "alpha-1",
            models=models,
            provider_name="openai",
            auto_fetch=False,
        )
        app.push_screen(modal)
        await pilot.pause()

        inp = modal.query_one("#model-custom-input", Input)
        opt_list = modal.query_one("#model-option-list", OptionList)
        assert modal.focused is inp
        assert opt_list.option_count == 4

        # 描画待ちなしで上下キーを連続送出（旧実装では遅延 Changed で絞り込み誤爆が発生していた）
        modal._move_highlight_from_input("down")
        modal._move_highlight_from_input("down")
        modal._move_highlight_from_input("down")
        modal._move_highlight_from_input("up")
        await pilot.pause()

        assert modal._filter_query == ""
        assert opt_list.option_count == 4
        assert [m.model_id for m in modal._visible_models] == [
            "alpha-1",
            "beta-2",
            "delta-4",
            "gamma-3",
        ]
        # 初期ハイライト alpha-1(0) -> +1(1:beta-2) -> +1(2:delta-4) -> +1(3:gamma-3) -> -1(2:delta-4)
        assert inp.value == "delta-4"

        # 連続 pilot.press でも同様に全候補が維持されること
        await pilot.press("down", "down", "up", "up", "up")
        await pilot.pause()
        assert modal._filter_query == ""
        assert opt_list.option_count == 4

        # 通常の文字入力では引き続き絞り込みが動作すること
        inp.value = ""
        await pilot.pause()
        await pilot.press("g", "a", "m")
        await pilot.pause()
        assert modal._filter_query == "gam"
        assert [m.model_id for m in modal._visible_models] == ["gamma-3"]
        await pilot.press("escape")
        await pilot.pause()


async def test_approval_modal_default_focus_and_enter_behavior(tmp_path):
    """
    ApprovalModal は初期フォーカスを「許可 (Y)」ボタンに置き、
    表示直後の Enter で 'y'、Tab で「拒否 (N)」へ移動して Enter で 'n' が返ること
    """
    from tests.helpers.fake_client import FakeLLMClient

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    results: list[str] = []
    async with app.run_test(size=(80, 24)) as pilot:
        # 1. 表示直後は #btn-approve にフォーカス -> Enter で 'y'
        modal1 = ApprovalModal("write_file: sample.txt")
        app.push_screen(modal1, callback=lambda r: results.append(str(r)))
        await pilot.pause()

        assert app.screen.focused is not None
        assert app.screen.focused.id == "btn-approve"
        await pilot.press("enter")
        await pilot.pause()

        # 2. Tab で #btn-reject へ移動 -> Enter で 'n'
        modal2 = ApprovalModal("write_file: sample.txt")
        app.push_screen(modal2, callback=lambda r: results.append(str(r)))
        await pilot.pause()

        await pilot.press("tab")
        await pilot.pause()
        assert app.screen.focused is not None
        assert app.screen.focused.id == "btn-reject"
        await pilot.press("enter")
        await pilot.pause()

    assert results == ["y", "n"]


# =========================================================================
# マルチモーダル入力（#028 Phase 3） - AttachModal（ファイルピッカー）
# =========================================================================


async def test_attach_modal_navigation_metadata_filter_and_attach_80x24(tmp_path):
    """
    `/attach`（引数なし）で AttachModal が開き、80×24 画面でフッターボタンが見切れず収まること。
    ディレクトリ移動（選択確定・[↑ 上へ]・[Project]・パス直接入力）、機密ディレクトリのブロック、
    絞り込み、選択ファイルのメタデータ表示、[添付] によるステージング追加を検証します。
    """
    from textual.widgets import Button, Input, OptionList, Static

    from gemio.tui import AttachModal
    from tests.helpers.media_fixtures import make_pdf_bytes, make_png_bytes

    proj = tmp_path / "proj"
    proj.mkdir()
    sub = proj / "sub"
    sub.mkdir()
    root_png = proj / "screen.png"
    root_png.write_bytes(make_png_bytes(1280, 720))
    (sub / "inner.png").write_bytes(make_png_bytes(64, 32))
    (proj / "spec.pdf").write_bytes(make_pdf_bytes())
    (proj / ".env").write_text("SECRET=DUMMY_VALUE", encoding="utf-8")
    ssh_dir = proj / ".ssh"
    ssh_dir.mkdir()
    (ssh_dir / "key.png").write_bytes(make_png_bytes(4, 4))
    (proj / "notes.txt").write_text("unsupported extension", encoding="utf-8")

    cfg = AppConfig(project_path=proj)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        app.composer.editor.insert("/attach")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert isinstance(app.screen, AttachModal)
        modal = app.screen

        # 80×24 でダイアログ・フッターボタンが見切れないこと
        dlg = modal.query_one("#attach-dialog")
        btns = modal.query_one(".modal-buttons")
        assert dlg.region.contains_region(btns.region)
        for btn_id, expected_label in (
            ("#btn-attach-up", "↑ 上へ"),
            ("#btn-attach-project", "Project"),
            ("#btn-attach-home", "Home"),
            ("#btn-attach-confirm", "添付"),
            ("#btn-attach-preview", "外部プレビュー"),
            ("#btn-attach-close", "閉じる (Esc)"),
        ):
            btn = modal.query_one(btn_id, Button)
            assert btn.region.width > 0
            assert dlg.region.contains_region(btn.region)
            # Rich/Textual マークアップで [Project] / [Home] 等が消えないよう描画結果を確認
            rendered_label = str(btn.render()).strip()
            assert expected_label in rendered_label

        current_dir = modal.query_one("#attach-current-dir", Static)
        assert str(current_dir.render()) == str(proj.resolve())

        opt_list = modal.query_one("#attach-option-list", OptionList)
        option_texts = [
            str(opt_list.get_option_at_index(i).prompt)
            for i in range(opt_list.option_count)
        ]
        assert any("[DIR] sub/" in text for text in option_texts)
        assert any("[IMG] screen.png" in text for text in option_texts)
        assert any("[PDF] spec.pdf" in text for text in option_texts)
        assert not any(".env" in text for text in option_texts)
        assert not any(".ssh" in text for text in option_texts)
        assert not any("notes.txt" in text for text in option_texts)

        # ディレクトリを選択・確定して移動
        dir_idx = next(
            i for i, text in enumerate(option_texts) if "[DIR] sub/" in text
        )
        opt_list.focus()
        opt_list.highlighted = dir_idx
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert str(current_dir.render()) == str(sub.resolve())
        sub_texts = [
            str(opt_list.get_option_at_index(i).prompt)
            for i in range(opt_list.option_count)
        ]
        assert any("inner.png" in text for text in sub_texts)

        # [↑ 上へ] で親ディレクトリへ移動
        await pilot.click("#btn-attach-up")
        await pilot.pause()
        assert str(current_dir.render()) == str(proj.resolve())

        # パス直接入力（相対パス）で Enter 移動
        path_input = modal.query_one("#attach-path-input", Input)
        path_input.focus()
        path_input.value = "sub"
        await pilot.press("enter")
        await pilot.pause()
        assert str(current_dir.render()) == str(sub.resolve())

        # 機密ディレクトリはブロックされ移動しないこと
        path_input.focus()
        path_input.value = str(ssh_dir)
        await pilot.press("enter")
        await pilot.pause()
        assert str(current_dir.render()) == str(sub.resolve())
        status_text = str(modal.query_one("#attach-status", Static).render())
        assert "セキュリティ" in status_text or "表示できません" in status_text

        # [Project] でプロジェクトルートへ復帰
        await pilot.click("#btn-attach-project")
        await pilot.pause()
        assert str(current_dir.render()) == str(proj.resolve())

        # リアルタイム絞り込み
        path_input.focus()
        path_input.value = "screen"
        await pilot.pause()
        assert opt_list.option_count == 1
        assert "screen.png" in str(opt_list.get_option_at_index(0).prompt)

        # 選択中ファイルのメタデータ表示（種別・サイズ・解像度）
        opt_list.focus()
        opt_list.highlighted = 0
        await pilot.pause()
        meta_text = str(modal.query_one("#attach-metadata", Static).render())
        assert "screen.png" in meta_text
        assert "image/png" in meta_text
        assert "1280×720" in meta_text

        # [添付] で選択 Path を返してモーダルを閉じ、App 側でステージングへ追加されること
        await pilot.click("#btn-attach-confirm")
        await pilot.pause()
        assert not isinstance(app.screen, AttachModal)
        staged = ctrl.get_staged_attachments()
        assert len(staged) == 1
        assert staged[0].media.display_name == "screen.png"
        assert staged[0].local_path == root_png.resolve()
        assert app.composer.attachment_bar.display is True


async def test_attach_modal_external_preview_failure_home_esc_and_command_palette(
    tmp_path,
):
    """
    1. コマンドパレット項目 `Attach: ファイル（画像・PDF）を添付 (/attach)` から AttachModal が開くこと
    2. [外部プレビュー] が open_local_file_externally() をモック検証どおり呼び出すこと
    3. 外部プレビュー失敗時（GUI なし等）も例外を出さず警告案内すること
    4. Esc でキャンセルされステージングに追加されないこと
    5. [Home] ボタンでユーザーホームへ移動できること
    """
    from pathlib import Path

    from textual.widgets import OptionList, Static

    from gemio.tui import AttachModal
    from gemio.tui.commands_palette import GemioCommandProvider
    from tests.helpers.media_fixtures import make_png_bytes

    proj = tmp_path / "proj"
    proj.mkdir()
    png_path = proj / "screen.png"
    png_path.write_bytes(make_png_bytes(1280, 720))

    cfg = AppConfig(project_path=proj)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        provider = GemioCommandProvider(app.screen)
        commands = provider._collect_commands()
        titles = [title for title, _, _ in commands]
        attach_title = "Attach: ファイル（画像・PDF）を添付 (/attach)"
        assert attach_title in titles

        attach_cb = next(
            cb for title, _, cb in commands if title == attach_title
        )
        attach_cb()
        await pilot.pause()
        assert isinstance(app.screen, AttachModal)
        modal = app.screen

        # 外部プレビュー成功
        with patch(
            "gemio.tui.screens.attach.open_local_file_externally",
            return_value=(True, "外部アプリで開きました。"),
        ) as mock_open, patch.object(app, "notify") as mock_notify:
            await pilot.click("#btn-attach-preview")
            await pilot.pause()
        mock_open.assert_called_once()
        assert mock_open.call_args.args[0] == png_path.resolve()
        assert "suspend_cm" in mock_open.call_args.kwargs
        assert mock_open.call_args.kwargs.get("allow_cli_editor") is False
        mock_notify.assert_called_with(
            "外部アプリで開きました。",
            severity="information",
        )
        assert isinstance(app.screen, AttachModal)

        # 外部プレビュー失敗時もクラッシュせず警告案内
        await pilot.pause(0.3)
        with patch(
            "gemio.tui.screens.attach.open_local_file_externally",
            return_value=(
                False,
                "開ける外部アプリまたはエディタが見つかりません。",
            ),
        ) as mock_open_fail, patch.object(app, "notify") as mock_notify_fail:
            await pilot.click("#btn-attach-preview")
            await pilot.pause()
        mock_open_fail.assert_called_once()
        mock_notify_fail.assert_called_with(
            "開ける外部アプリまたはエディタが見つかりません。",
            severity="warning",
        )
        assert "見つかりません" in str(
            modal.query_one("#attach-status", Static).render()
        )
        assert isinstance(app.screen, AttachModal)

        # Esc で閉じる（キャンセル時はステージングされない）
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, AttachModal)
        assert ctrl.get_staged_attachments() == []
        assert app.composer.attachment_bar.display is False

        # [Home] ボタンでホームディレクトリへ移動
        app.composer.editor.insert("/attach")
        await pilot.press("ctrl+j")
        await pilot.pause()
        modal2 = app.screen
        assert isinstance(modal2, AttachModal)

        fake_home = tmp_path / "fake_home"
        fake_home.mkdir()
        (fake_home / "homepic.png").write_bytes(make_png_bytes(8, 8))
        with patch.object(Path, "home", return_value=fake_home):
            await pilot.click("#btn-attach-home")
            await pilot.pause()
        assert str(
            modal2.query_one("#attach-current-dir", Static).render()
        ) == str(fake_home.resolve())
        opt_list = modal2.query_one("#attach-option-list", OptionList)
        home_texts = [
            str(opt_list.get_option_at_index(i).prompt)
            for i in range(opt_list.option_count)
        ]
        assert any("homepic.png" in text for text in home_texts)
        await pilot.press("escape")
        await pilot.pause()


# =========================================================================
# #029 MCP クライアント MVP - ToolsModal 統合（80x24 Pilot 検証）
# =========================================================================


class _FakeMcpSession(McpSessionClient):
    """実プロセスを起動しない TUI テスト用の MCP セッション実装。"""

    def __init__(
        self,
        config: McpServerConfig,
        env: dict[str, str],
        *,
        descriptors: list[McpToolDescriptor] | None = None,
        connect_error: Exception | None = None,
    ) -> None:
        self.config = config
        self.env = dict(env)
        self.descriptors = list(descriptors or [])
        self.connect_error = connect_error
        self.connect_calls = 0
        self.close_calls = 0
        self.created_thread_id = threading.get_ident()

    def connect(self) -> None:
        self.connect_calls += 1
        if self.connect_error is not None:
            raise self.connect_error

    def list_tools(self) -> list[McpToolDescriptor]:
        return list(self.descriptors)

    def call_tool(
        self,
        raw_tool_name: str,
        arguments: dict[str, object],
        *,
        timeout_seconds: float,
        cancel_event: threading.Event | None = None,
    ) -> McpToolCallResult:
        return McpToolCallResult(text="ok")

    def close(self) -> None:
        self.close_calls += 1


def _mcp_descriptor(raw_name: str, description: str = "demo tool") -> McpToolDescriptor:
    return McpToolDescriptor(
        raw_name=raw_name,
        registered_name="",
        description=description,
        input_schema={"type": "object", "properties": {}},
    )


async def test_tools_modal_mcp_states_detail_and_80x24_buttons(tmp_path, monkeypatch):
    """
    1. 80x24 Pilot で ToolsModal を開き、MCP ツールセットの由来が "MCP"、状態列が
       ON / OFF / ERR / 未接続 / 無効 と表示されること
    2. 詳細パネルに接続状態・失敗理由（物理パス秘匿済み）・未設定シークレット案内・
       公開ツール一覧が表示されること
    3. 非 MCP 選択時は `#btn-tool-reconnect` が無効、MCP 選択時は有効であり、
       未接続 MCP では `#btn-tool-toggle` が無効になること
    4. 80x24 画面で操作行の全ボタンがダイアログ内に収まりはみ出さないこと
    """
    from textual.widgets import Button, Static

    monkeypatch.delenv("MCP_MISSING_KEY", raising=False)
    secret_path = "/home/private_user/mcp_bin/server"

    def factory(cfg: McpServerConfig, env: dict[str, str]) -> _FakeMcpSession:
        if cfg.name == "bad":
            return _FakeMcpSession(
                cfg,
                env,
                connect_error=RuntimeError(f"boom at {secret_path}"),
            )
        if cfg.name == "missing":
            return _FakeMcpSession(
                cfg,
                env,
                descriptors=[_mcp_descriptor("secret_tool", "secret tool")],
            )
        return _FakeMcpSession(
            cfg,
            env,
            descriptors=[_mcp_descriptor("ping", "ping tool")],
        )

    cfg = AppConfig(
        project_path=tmp_path,
        mcp_servers=(
            McpServerConfig(name="ok", command="uvx"),
            McpServerConfig(name="off", command="uvx"),
            McpServerConfig(name="bad", command="uvx"),
            McpServerConfig(
                name="missing",
                command="uvx",
                required_secrets=("MCP_MISSING_KEY",),
            ),
            McpServerConfig(name="disabled", command="uvx", enabled=False),
        ),
    )
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(),
        mcp_session_factory=factory,
    )
    assert ctrl.set_toolset_enabled("mcp:off", False) is True

    app = GemioApp(ctrl)
    try:
        async with app.run_test(size=(80, 24)) as pilot:
            app.composer.editor.insert("/tools")
            await pilot.press("ctrl+j")
            await pilot.pause()
            assert isinstance(app.screen, ToolsModal)
            modal = app.screen

            table = modal.query_one("#tools-table", DataTable)
            row_indices = {
                str(rk.value): i for i, rk in enumerate(table.rows.keys())
            }

            def cell(server_name: str, col: int) -> str:
                idx = row_indices[f"mcp:{server_name}"]
                return str(table.get_row_at(idx)[col])

            assert cell("ok", 0) == "ON"
            assert cell("off", 0) == "OFF"
            assert cell("bad", 0) == "ERR"
            assert cell("missing", 0) == "未接続"
            assert cell("disabled", 0) == "無効"
            for server_name in ("ok", "off", "bad", "missing", "disabled"):
                assert cell(server_name, 2) == "MCP"

            # 失敗サーバー詳細（物理パス秘匿済み）
            table.move_cursor(row=row_indices["mcp:bad"])
            await pilot.pause()
            detail = str(modal.query_one("#tools-detail", Static).render())
            assert "接続失敗" in detail
            assert "boom" in detail
            assert secret_path not in detail
            assert "(物理パス省略)" in detail
            assert "mcp__bad__" not in detail

            # 未設定シークレットサーバー詳細
            table.move_cursor(row=row_indices["mcp:missing"])
            await pilot.pause()
            detail = str(modal.query_one("#tools-detail", Static).render())
            assert "未接続" in detail
            assert "未設定シークレット" in detail
            assert "MCP_MISSING_KEY" in detail

            # 接続済みサーバー詳細（公開ツール一覧）
            table.move_cursor(row=row_indices["mcp:ok"])
            await pilot.pause()
            detail = str(modal.query_one("#tools-detail", Static).render())
            assert "接続済み" in detail
            assert "mcp__ok__ping" in detail
            assert modal.query_one("#btn-tool-reconnect", Button).disabled is False
            assert modal.query_one("#btn-tool-toggle", Button).disabled is False

            # 未接続 MCP ではトグル無効・再接続有効
            table.move_cursor(row=row_indices["mcp:bad"])
            await pilot.pause()
            assert modal.query_one("#btn-tool-reconnect", Button).disabled is False
            assert modal.query_one("#btn-tool-toggle", Button).disabled is True

            # 非 MCP 選択時は再接続無効
            non_mcp_idx = next(
                i
                for i, rk in enumerate(table.rows.keys())
                if not str(rk.value).startswith("mcp:")
            )
            table.move_cursor(row=non_mcp_idx)
            await pilot.pause()
            assert modal.query_one("#btn-tool-reconnect", Button).disabled is True

            # 80x24 で操作行の表示中ボタンがはみ出さず収まる
            dlg = modal.query_one(".tools-dialog")
            actions_row = modal.query_one(".tools-actions-row")
            buttons = list(actions_row.query(Button))
            assert len(buttons) == 6
            assert modal.query_one("#btn-tool-reconnect", Button) in buttons
            visible_buttons = [btn for btn in buttons if btn.display]
            assert len(visible_buttons) >= 5
            for btn in visible_buttons:
                assert btn.region.width > 0
                assert actions_row.region.contains_region(btn.region), (
                    f"{btn.id} が操作行からはみ出しています"
                )
                assert dlg.region.contains_region(btn.region), (
                    f"{btn.id} がダイアログからはみ出しています"
                )

            await pilot.press("escape")
            await pilot.pause()
    finally:
        ctrl.close()


async def test_tools_modal_mcp_reconnect_worker_notification_and_dev_note(tmp_path):
    """
    1. --dev モード時の MCP 詳細パネルにホスト側プロセス実行の注記が表示されること
    2. 失敗状態の MCP サーバーで [再接続] を押下すると、@work(thread=True) により
       別スレッドで再接続コールバックが実行され、通知表示とテーブル更新が行われること
    """
    from textual.widgets import Button, Static

    thread_ids: list[int] = []
    attempts: list[str] = []

    def factory(cfg: McpServerConfig, env: dict[str, str]) -> _FakeMcpSession:
        attempts.append(cfg.name)
        thread_ids.append(threading.get_ident())
        if len(attempts) == 1:
            return _FakeMcpSession(
                cfg,
                env,
                connect_error=RuntimeError("initial failure"),
            )
        return _FakeMcpSession(
            cfg,
            env,
            descriptors=[_mcp_descriptor("ping", "ping tool")],
        )

    cfg = AppConfig(
        project_path=tmp_path,
        dev_mode=True,
        mcp_servers=(McpServerConfig(name="demo", command="uvx"),),
    )
    with patch.object(DeveloperProject, "_verify_and_setup_sandbox"):
        ctrl = GemioController(
            cfg,
            client_factory=FakeLLMClient.make_factory(),
            mcp_session_factory=factory,
        )
        app = GemioApp(ctrl)
        try:
            async with app.run_test(size=(80, 24)) as pilot:
                app.composer.editor.insert("/tools")
                await pilot.press("ctrl+j")
                await pilot.pause()
                assert isinstance(app.screen, ToolsModal)
                modal = app.screen
                table = modal.query_one("#tools-table", DataTable)
                row_idx = next(
                    i
                    for i, rk in enumerate(table.rows.keys())
                    if rk.value == "mcp:demo"
                )
                table.move_cursor(row=row_idx)
                await pilot.pause()

                detail = str(modal.query_one("#tools-detail", Static).render())
                assert "接続失敗" in detail
                assert "ホスト側プロセスとして実行されます" in detail
                assert "Docker コンテナ隔離対象外" in detail
                assert modal.query_one("#btn-tool-reconnect", Button).disabled is False
                assert modal.query_one("#btn-tool-toggle", Button).disabled is True

                main_thread_id = threading.get_ident()
                with patch.object(app, "notify", wraps=app.notify) as spy:
                    await pilot.click("#btn-tool-reconnect")
                    await _wait_for_condition(
                        pilot,
                        lambda: str(table.get_row_at(row_idx)[0]) == "ON",
                        desc="mcp reconnect completed",
                    )
                    await pilot.pause()

                records = _notify_records(spy)
                assert any(
                    "再接続" in msg and sev == "information"
                    for msg, sev in records
                )
                # 2回目のセッション生成はワーカースレッド上で実行されている
                assert len(thread_ids) == 2
                assert thread_ids[1] != main_thread_id
                assert modal.query_one("#btn-tool-reconnect", Button).disabled is False
                assert modal.query_one("#btn-tool-toggle", Button).disabled is False

                await pilot.press("escape")
                await pilot.pause()
        finally:
            ctrl.close()


async def test_tools_modal_mcp_reconnect_prevents_double_press(tmp_path):
    """
    [再接続] 実行中はボタンが無効化され、二重押下しても再接続コールバックが
    1 回しか呼ばれないこと（ワーカー完了後にテーブルと状態が更新されること）
    """
    from textual.widgets import Button

    started = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    item: dict[str, object] = {
        "name": "mcp:demo",
        "description": "MCP demo",
        "enabled": False,
        "always_active": False,
        "self_managed_guard": False,
        "trust_origin": "mcp",
        "primary_approval": "high_risk",
        "required_secrets": [],
        "missing_secrets": [],
        "tools": [],
        "is_mcp": True,
        "mcp_server_name": "demo",
        "mcp_state": "failed",
        "mcp_error": "boom",
        "host_side_process": True,
        "dev_mode": False,
    }

    def reconnect(server_name: str) -> dict[str, object]:
        calls.append(server_name)
        started.set()
        release.wait(timeout=5)
        item["mcp_state"] = "connected"
        item["enabled"] = True
        return {"state": "connected"}

    ctrl = GemioController(
        AppConfig(project_path=tmp_path),
        client_factory=FakeLLMClient.make_factory(),
    )
    app = GemioApp(ctrl)
    try:
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            modal = ToolsModal(
                list_toolsets_callback=lambda: [dict(item)],
                toggle_toolset_callback=lambda name, enabled: True,
                set_secret_callback=lambda name, value: None,
                clear_secret_callback=lambda name: False,
                set_quota_callback=lambda name, t, s: None,
                clear_quota_callback=lambda name: None,
                get_skipped_tools_callback=lambda: [
                    (MagicMock(module_name="demo"), "new")
                ],
                reconnect_mcp_callback=reconnect,
            )
            app.push_screen(modal)
            await pilot.pause()

            # 未承認読込ボタンを含む 6 ボタンすべてが 80x24 で収まる
            actions_row = modal.query_one(".tools-actions-row")
            dlg = modal.query_one(".tools-dialog")
            visible_buttons = [
                btn for btn in actions_row.query(Button) if btn.display
            ]
            assert len(visible_buttons) == 6
            for btn in visible_buttons:
                assert btn.region.width > 0
                assert actions_row.region.contains_region(btn.region), (
                    f"{btn.id} が操作行からはみ出しています"
                )
                assert dlg.region.contains_region(btn.region), (
                    f"{btn.id} がダイアログからはみ出しています"
                )

            reconnect_btn = modal.query_one("#btn-tool-reconnect", Button)
            assert reconnect_btn.disabled is False

            await pilot.click("#btn-tool-reconnect")
            await _wait_for_condition(
                pilot, started.is_set, desc="reconnect worker started"
            )
            assert reconnect_btn.disabled is True
            # 実行中の二重押下
            await pilot.click("#btn-tool-reconnect")
            await pilot.pause()
            assert calls == ["demo"]

            release.set()
            await _wait_for_condition(
                pilot,
                lambda: str(
                    modal.query_one("#tools-table", DataTable).get_row_at(0)[0]
                )
                == "ON",
                desc="reconnect result reflected",
            )
            await pilot.pause()
            assert calls == ["demo"]
            assert reconnect_btn.disabled is False

            await pilot.press("escape")
            await pilot.pause()
    finally:
        ctrl.close()
