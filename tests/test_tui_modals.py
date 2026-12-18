from unittest.mock import MagicMock, patch

from textual.command import CommandPalette
from textual.widgets import DataTable, Input

from gemio.app import AppConfig, GemioController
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
    MaterialsModal,
    ModelSelectModal,
    ProjectToolsTrustModal,
    SandboxStatusModal,
    SecretInputModal,
    TokenUsageModal,
    ToolQuotaEditModal,
    ToolQuotaModal,
    ToolsModal,
    TrustConsentModal,
)
from tests.helpers.fake_client import FakeLLMClient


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
        for _ in range(40):
            await pilot.pause(0.02)
            if isinstance(app.screen, AskUserModal):
                break
        assert isinstance(app.screen, AskUserModal)
        await pilot.press("2")

        # 2. max_iterations=1 に達し IterationLimitModal が開く -> Enter で追加継続
        for _ in range(40):
            await pilot.pause(0.02)
            if isinstance(app.screen, IterationLimitModal):
                break
        assert isinstance(app.screen, IterationLimitModal)
        await pilot.press("enter")

        # 3. ApprovalModal が開く -> 'y' で承認
        for _ in range(40):
            await pilot.pause(0.02)
            if isinstance(app.screen, ApprovalModal):
                break
        assert isinstance(app.screen, ApprovalModal)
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

        for _ in range(40):
            await pilot.pause(0.02)
            if isinstance(app.screen, AskUserModal):
                break
        assert isinstance(app.screen, AskUserModal)

        # '0' で自由記述欄へ移動しテキストを送信
        await pilot.press("0")
        await pilot.pause()
        custom_in = app.screen.query_one("#ask-custom-input", Input)
        custom_in.value = "カスタム方針Z"
        await pilot.press("enter")

        # 次の write_file で ApprovalModal が開く -> 'k' で緊急終了
        for _ in range(40):
            await pilot.pause(0.02)
            if isinstance(app.screen, ApprovalModal):
                break
        assert isinstance(app.screen, ApprovalModal)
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
                for _ in range(30):
                    await pilot.pause(0.02)
                    if isinstance(app.screen, SandboxStatusModal):
                        break
                assert isinstance(app.screen, SandboxStatusModal)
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
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    ctrl.chat_session.materials.add_user_document("q", "content")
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

        # 2. F2 -> ModelSelectModal -> '2' キーで gemini-4-carbon を選択
        await pilot.press("f2")
        await pilot.pause()
        assert isinstance(app.screen, ModelSelectModal)
        await pilot.press("2")
        await pilot.pause()
        assert ctrl.current_model == "gemini-4-carbon"

        # 3. /tokens -> TokenUsageModal -> [資料含め全クリア] ボタン押下
        app.composer.editor.insert("/tokens")
        await pilot.press("ctrl+j")
        await pilot.pause()
        assert isinstance(app.screen, TokenUsageModal)
        await pilot.click("#btn-clear-all")
        await pilot.pause()
        assert len(ctrl.chat_session.materials) == 0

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


async def test_modals_fit_content_height_and_keep_buttons_visible(tmp_path):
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

    for size in ((80, 24), (100, 48)):
        cfg = AppConfig(project_path=tmp_path)
        ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
        app = GemioApp(ctrl)
        async with app.run_test(size=size) as pilot:
            from gemio.tui.links import ParsedLink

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
                ModelSelectModal("gemini-4-neon"),
                SandboxStatusModal(ctrl.inspect_sandbox()),
                SandboxStatusModal(dev_small),
                TokenUsageModal(ctrl.get_token_usage()),
                SecretInputModal("TAVILY_API_KEY", toolset_name="tavily"),
                ToolQuotaModal("tavily_search", "turn", 5, 5),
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
                MaterialsModal(
                    list_callback=ctrl.list_materials,
                    add_callback=ctrl.add_user_material,
                    remove_callback=ctrl.remove_material,
                    clear_callback=ctrl.clear_materials,
                ),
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
                    (HelpModal, MaterialsModal, ToolsModal, FilePreviewModal),
                ):
                    # 内容が少ないダイアログが大画面一杯(92%=44行)に引き伸ばされていないこと
                    assert dlg.region.height <= 26
                modal.dismiss(None)
                await pilot.pause()


async def test_model_select_modal_fetches_dynamic_catalog_and_fills_dialog_without_bottom_gap(
    tmp_path,
):
    """
    F2 (ModelSelectModal) がクライアントの動的カタログを取得して更新し、
    ダイアログ下部に不要な空白を残さず1行ずつ整列表示して選択適用できること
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
        for _ in range(30):
            await pilot.pause(0.02)
            if ctrl.has_cached_models:
                break
        await pilot.pause()

        assert isinstance(app.screen, ModelSelectModal)
        dlg = app.screen.query_one("#model-select-dialog")
        opt_list = app.screen.query_one("#model-option-list", OptionList)
        btns = app.screen.query_one(".modal-buttons")

        assert opt_list.option_count == 3
        # 1項目1行で折り返しが発生していないこと
        assert opt_list.virtual_size.height == 3
        # ダイアログ下枠のすぐ上にボタン行が配置され、下部に無駄な余白がないこと
        assert dlg.region.contains_region(btns.region)
        bottom_gap = (dlg.region.y + dlg.region.height - 1) - (
            btns.region.y + btns.region.height
        )
        assert bottom_gap == 0

        first_prompt_plain = str(opt_list.get_option_at_index(0).prompt)
        second_prompt_plain = str(opt_list.get_option_at_index(1).prompt)
        third_prompt_plain = str(opt_list.get_option_at_index(2).prompt)
        assert "gemini-4-carbon" in first_prompt_plain
        assert "[Think]" in first_prompt_plain
        assert "[2M]" in first_prompt_plain
        assert "gemini-4-neon" in second_prompt_plain
        assert "gemini-3.8-flash" in third_prompt_plain

        # '1' キーで動的取得した gemini-4-carbon へ切り替えられること
        await pilot.press("1")
        await pilot.pause()
        assert ctrl.current_model == "gemini-4-carbon"

        # 直接入力欄から gemini-flash-latest を入力してもそのまま切り替えられること
        await pilot.press("f2")
        await pilot.pause()
        assert isinstance(app.screen, ModelSelectModal)
        custom_in = app.screen.query_one("#model-custom-input", Input)
        custom_in.focus()
        custom_in.value = "gemini-flash-latest"
        await pilot.press("enter")
        await pilot.pause()
        assert ctrl.current_model == "gemini-flash-latest"


async def test_materials_modal_diagnosis_sanitization_add_and_remove(tmp_path):
    """
    MaterialsModal にて:
    1. 機密情報入力時は登録ボタンが無効化されること
    2. ローカルパス入力時は注意表示のみで登録可能であり、不可視文字入力時に [無害化] で除去できること
    3. 手動追加後に一覧テーブルへ反映され、選択削除できること
    """
    from textual.widgets import Button, TabbedContent, TextArea

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(100, 32)) as pilot:
        mat_modal = MaterialsModal(
            list_callback=ctrl.list_materials,
            add_callback=ctrl.add_user_material,
            remove_callback=ctrl.remove_material,
            clear_callback=ctrl.clear_materials,
            forbidden_paths=[str(tmp_path)],
        )
        app.push_screen(mat_modal)
        await pilot.pause()
        mat_modal.query_one("#materials-tabs", TabbedContent).active = "tab-mat-add"
        await pilot.pause()

        ta = mat_modal.query_one("#mat-add-content", TextArea)
        add_btn = mat_modal.query_one("#btn-mat-add-submit", Button)
        sanitize_btn = mat_modal.query_one("#btn-mat-sanitize", Button)

        # 機密情報入力時は登録ボタンがブロック(disabled)されること
        fake_secret = "AI" + "za" + ("K" * 28)
        ta.load_text(f"APIキー: {fake_secret}")
        await pilot.pause()
        assert add_btn.disabled is True

        # ローカルパスと不可視文字のみにすると登録可能になり、無害化ボタンで除去できること
        ta.load_text(f"参照: {tmp_path}/guide.md\u200b の内容")
        await pilot.pause()
        assert add_btn.disabled is False
        assert sanitize_btn.disabled is False

        await pilot.click("#btn-mat-sanitize")
        await pilot.pause()
        assert "\u200b" not in ta.text
        assert sanitize_btn.disabled is True

        mat_modal.query_one("#mat-add-title", Input).value = "手動登録テスト"
        ta.load_text("公式仕様メモ")
        await pilot.pause()
        await pilot.click("#btn-mat-add-submit")
        await pilot.pause()

        assert len(ctrl.list_materials()) == 1
        table = mat_modal.query_one("#materials-table", DataTable)
        assert table.row_count == 1

        await pilot.click("#btn-mat-remove")
        await pilot.pause()
        assert len(ctrl.list_materials()) == 0
        mat_modal.dismiss(True)
        await pilot.pause()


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

        for _ in range(40):
            await pilot.pause(0.02)
            if isinstance(app.screen, SecretInputModal):
                break
        assert isinstance(app.screen, SecretInputModal)
        app.screen.query_one("#secret-value-input", Input).value = "DUMMY_TV_KEY"
        await pilot.press("enter")

        for _ in range(40):
            await pilot.pause(0.02)
            if isinstance(app.screen, ApprovalModal):
                break
        assert isinstance(app.screen, ApprovalModal)
        await pilot.press("y")

        for _ in range(40):
            await pilot.pause(0.02)
            if isinstance(app.screen, ToolQuotaModal):
                break
        assert isinstance(app.screen, ToolQuotaModal)
        await pilot.press("enter")

        for _ in range(40):
            await pilot.pause(0.02)
            if isinstance(app.screen, ApprovalModal):
                break
        assert isinstance(app.screen, ApprovalModal)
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


async def test_materials_modal_multiline_paste_undo_and_redo_without_crash(tmp_path):
    """
    MaterialsModal の本文欄 (#mat-add-content) でも SafeTextArea が使用されており、
    スクロールバーが表示される行数の複数行テキストをペーストした後に Ctrl+Z / Ctrl+Y を行っても
    クラッシュせず正常に復元されること
    """
    from textual import events
    from textual.widgets import TabbedContent, TextArea

    from gemio.tui.widgets import SafeTextArea

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(100, 32)) as pilot:
        mat_modal = MaterialsModal(
            list_callback=ctrl.list_materials,
            add_callback=ctrl.add_user_material,
            remove_callback=ctrl.remove_material,
            clear_callback=ctrl.clear_materials,
        )
        app.push_screen(mat_modal)
        await pilot.pause()
        mat_modal.query_one("#materials-tabs", TabbedContent).active = "tab-mat-add"
        await pilot.pause()

        ta = mat_modal.query_one("#mat-add-content", TextArea)
        assert isinstance(ta, SafeTextArea)
        ta.focus()
        await pilot.pause()

        pasted = "\n".join(f"material line {i}" for i in range(20))
        await ta._on_paste(events.Paste(pasted))
        await pilot.pause()
        assert ta.document.line_count == 20
        assert ta.show_vertical_scrollbar is True

        await pilot.press("ctrl+z")
        await pilot.pause()
        assert ta.text == ""
        assert ta.cursor_location == (0, 0)
        assert ta.show_vertical_scrollbar is False

        await pilot.press("ctrl+y")
        await pilot.pause()
        assert ta.text == pasted
        assert ta.document.line_count == 20

        await pilot.press("ctrl+z")
        await pilot.pause()
        assert ta.text == ""

        mat_modal.dismiss(False)
        await pilot.pause()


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


async def test_model_select_modal_gemini_thinking_presets_note_and_apply_only_thinking(
    tmp_path,
):
    """
    1. Gemini プロバイダでは none / max を除く 6 種の思考深度ボタンのみ表示されること
    2. 注記テキストが常時表示されていること
    3. 思考深度ボタン押下では即座に閉じず、選択状態とハイライトのみ更新されること
    4. モデルを変更せず思考深度だけ変更して [設定を適用] で確定でき、
       controller.thinking_level と StatusHeader が更新されること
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
        assert isinstance(app.screen, ModelSelectModal)
        modal = app.screen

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

        note = modal.query_one("#thinking-modal-note", Static)
        assert str(note.render()) == _THINKING_NOTE
        assert note.region.height == 1

        # 思考深度ボタン押下では即座に閉じないこと
        await pilot.click("#btn-think-high")
        await pilot.pause()
        assert isinstance(app.screen, ModelSelectModal)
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

        # モデルを変更せず深度だけ変更して確定
        await pilot.click("#btn-apply-custom")
        await pilot.pause()
        assert not isinstance(app.screen, ModelSelectModal)
        assert ctrl.current_model == "gemini-4-neon"
        assert ctrl.thinking_level == "high"
        assert ctrl.chat_agent.thinking_level == "high"
        assert str(app.status_header.query_one("#hdr-model", Static).render()) == (
            "gemini-4-neon"
        )
        assert str(
            app.status_header.query_one("#hdr-thinking", Static).render()
        ) == "(high)"


async def test_model_select_modal_openai_shows_all_eight_thinking_presets(tmp_path):
    """
    OpenAI 互換プロバイダでは none / max を含む全 8 種の思考深度ボタンが
    80x24 のダイアログ内に収まって表示され、none を選択して確定できること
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
        await pilot.press("f2")
        await pilot.pause()
        assert isinstance(app.screen, ModelSelectModal)
        modal = app.screen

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
        dlg = modal.query_one("#model-select-dialog")
        for btn in row.query(Button):
            assert row.region.contains_region(btn.region), (
                f"{btn.id} が思考深度選択行からはみ出しています"
            )
            assert dlg.region.contains_region(btn.region)

        await pilot.click("#btn-think-none")
        await pilot.pause()
        assert modal._selected_thinking == "none"
        await pilot.click("#btn-apply-custom")
        await pilot.pause()
        assert ctrl.thinking_level == "none"
        assert ctrl.chat_agent.thinking_level == "none"


async def test_model_select_modal_applies_model_and_thinking_together(tmp_path):
    """
    モデル一覧の選択（数字キー）と思考深度の同時変更が 1 回の確定で反映されること
    """
    from textual.widgets import Static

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

        await pilot.click("#btn-think-medium")
        await pilot.pause()
        assert modal._selected_thinking == "medium"

        # 数字キー '2' で gemini-4-carbon を選択（深度も同時に確定）
        await pilot.press("2")
        await pilot.pause()

        assert not isinstance(app.screen, ModelSelectModal)
        assert ctrl.current_model == "gemini-4-carbon"
        assert ctrl.thinking_level == "medium"
        assert str(app.status_header.query_one("#hdr-model", Static).render()) == (
            "gemini-4-carbon"
        )
        assert str(
            app.status_header.query_one("#hdr-thinking", Static).render()
        ) == "(medium)"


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
            # 5 番目 = gemini-3.8-flash (Thinking 非対応)
            await pilot.press("5")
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
        assert app.status_header.query_one("#hdr-thinking", Static).display is False


async def test_command_palette_registers_and_runs_thinking_entries(tmp_path):
    """
    Ctrl+P コマンドパレットのプロバイダに
    `Thinking: 思考の深度を設定 (/thinking)` とプロバイダ別の `Thinking Level: <level>` が
    登録され、実行できること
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

        # 設定モーダルを思考深度フォーカスで開く項目の実行
        open_cb = next(
            cb
            for title, _, cb in commands
            if title == "Thinking: 思考の深度を設定 (/thinking)"
        )
        open_cb()
        await pilot.pause()
        assert isinstance(app.screen, ModelSelectModal)
        focused = app.screen.focused
        assert isinstance(focused, Button)
        assert focused.id == "btn-think-high"
        await pilot.press("escape")
        await pilot.pause()

    # OpenAI プロバイダでは none / max も登録されること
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
        for level in ("auto", "none", "minimal", "low", "medium", "high", "xhigh", "max"):
            assert f"Thinking Level: {level}" in titles


async def test_hdr_badge_clicks_open_model_modal_with_matching_initial_focus(tmp_path):
    """
    ヘッダーバッジのクリック連携:
    1. `#hdr-thinking` クリック時に ModelSelectModal が思考深度フォーカス
       （initial_focus="thinking"、現在選択中プリセットボタンにフォーカス）で開くこと
    2. `#hdr-model` クリック時は従来通りモデル一覧フォーカスで開くこと
    """
    from textual.widgets import Button, OptionList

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
        assert isinstance(app.screen, ModelSelectModal)
        focused = app.screen.focused
        assert isinstance(focused, Button)
        assert focused.id == "btn-think-medium"
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ModelSelectModal)

        # 2. #hdr-model クリック -> モデル一覧フォーカスで開く
        await pilot.click("#hdr-model")
        await pilot.pause()
        assert isinstance(app.screen, ModelSelectModal)
        assert isinstance(app.screen.focused, OptionList)
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ModelSelectModal)
