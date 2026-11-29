from unittest.mock import MagicMock, patch

from google.genai import types
from textual.command import CommandPalette
from textual.widgets import DataTable, Input

from gemio.app import AppConfig, GemioController
from gemio.project import (
    APPROVAL_MODE_EDIT,
    APPROVAL_MODE_TRUST,
    DeveloperProject,
)
from gemio.tui import (
    ApiKeyModal,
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


async def test_production_approval_ask_user_and_iteration_limit_modals(tmp_path):
    """
    デフォルト結線された ApprovalModal, AskUserModal, IterationLimitModal が
    ワーカースレッドからの呼び出しに対して 80x24 画面上で正確に往復動作すること
    """
    # max_iterations=1 に設定し、ツール2回連続時に IterationLimitModal が開くことも合わせて検証
    cfg = AppConfig(project_path=tmp_path, max_iterations=1)
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
        assert ctrl.ai_client is not None

        # Step 1: ask_user ツール呼び出し -> Step 2 (上限到達確認で継続) -> write_file 呼び出し -> 最終回答
        fc_ask = types.Content(
            role="model",
            parts=[
                types.Part.from_function_call(
                    name="ask_user",
                    args={
                        "question": "どちらのファイル名にしますか？",
                        "options": ["alpha.txt", "beta.txt"],
                        "context": "**出力先** の確認",
                    },
                )
            ],
        )
        r_ask = MagicMock(
            candidates=[MagicMock(content=fc_ask)],
            function_calls=[fc_ask.parts[0].function_call],
            text="",
        )

        fc_write = types.Content(
            role="model",
            parts=[
                types.Part.from_function_call(
                    name="write_file",
                    args={"file_path": "beta.txt", "content": "beta content"},
                )
            ],
        )
        r_write = MagicMock(
            candidates=[MagicMock(content=fc_write)],
            function_calls=[fc_write.parts[0].function_call],
            text="",
        )

        r_done = MagicMock(candidates=[], function_calls=None, text="作成完了しました。")

        with patch.object(
            ctrl.ai_client,
            "generate_content",
            side_effect=[r_ask, r_write, r_done],
        ):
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
    cfg = AppConfig(project_path=tmp_path)
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
        assert ctrl.ai_client is not None

        fc_ask = types.Content(
            role="model",
            parts=[
                types.Part.from_function_call(
                    name="ask_user",
                    args={"question": "方針は？", "options": ["案A"]},
                )
            ],
        )
        r_ask = MagicMock(
            candidates=[MagicMock(content=fc_ask)],
            function_calls=[fc_ask.parts[0].function_call],
            text="",
        )
        fc_write = types.Content(
            role="model",
            parts=[
                types.Part.from_function_call(
                    name="write_file",
                    args={"file_path": "kill_test.txt", "content": "x"},
                )
            ],
        )
        r_write = MagicMock(
            candidates=[MagicMock(content=fc_write)],
            function_calls=[fc_write.parts[0].function_call],
            text="",
        )

        with patch.object(
            ctrl.ai_client,
            "generate_content",
            side_effect=[r_ask, r_write],
        ):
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


async def test_startup_onboarding_chain_api_key_trust_and_sandbox_danger_alert(tmp_path):
    """
    in_container (APIキー未設定) + --trust + --edit 起動時に:
    1. ApiKeyModal が最初に開き、空Enterでは閉じず、キー入力で確定すること
    2. 続けて TrustConsentModal が開き、Escキャンセル時は EDIT モードへフォールバックすること
    3. サンドボックス診断で danger 警告がある場合は自動で SandboxStatusModal が開くこと
    """
    danger_status = {
        "execution_mode": "in_container",
        "container_name": None,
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
        requested_edit=True,
        requested_trust=True,
    )
    with patch.object(DeveloperProject, "_is_running_in_container", return_value=True), \
         patch.object(DeveloperProject, "_validate_in_container_security"), \
         patch.dict("os.environ", {"PATH": "/usr/bin"}, clear=True), \
         patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
        with patch.object(
            ctrl.project,
            "inspect_sandbox_status",
            return_value=danger_status,
        ):
            app = GemioApp(ctrl)
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                # Step 1: ApiKeyModal
                assert isinstance(app.screen, ApiKeyModal)
                await pilot.press("enter")
                await pilot.pause()
                # 空入力では閉じないこと
                assert isinstance(app.screen, ApiKeyModal)

                key_input = app.screen.query_one("#api-key-input", Input)
                key_input.value = "DUMMY_ENTERED_API_KEY"
                await pilot.press("enter")
                await pilot.pause()
                assert ctrl.is_client_ready is True

                # Step 2: TrustConsentModal -> Esc で拒否 -> EDIT にフォールバック
                assert isinstance(app.screen, TrustConsentModal)
                await pilot.press("escape")
                await app.workers.wait_for_complete()
                await pilot.pause()
                assert ctrl.project.approval_mode == APPROVAL_MODE_EDIT

                # Step 3: danger 警告により SandboxStatusModal が自動で開いていること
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
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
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
        "execution_mode": "in_container",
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
        with patch("gemio.core.client.genai.Client"):
            ctrl = GemioController(cfg)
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
                    ApiKeyModal(),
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
    F2 (ModelSelectModal) が API の models.list() から gemini-3 以上のテキスト生成モデルのみを動的取得して
    バージョン降順で更新し、ダイアログ下部に不要な空白を残さず1行ずつ整列表示して選択適用できること
    """
    from textual.widgets import OptionList

    cfg = AppConfig(project_path=tmp_path)
    with patch("gemio.core.client.genai.Client") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk_cls.return_value = mock_sdk
        mock_sdk.models.list.return_value = [
            types.Model(
                name="models/gemini-3.8-flash",
                display_name="Gemini 3.8 Flash",
                description="Fast standard model",
                supported_actions=["generateContent"],
                thinking=False,
                input_token_limit=1_048_576,
            ),
            types.Model(
                name="models/gemini-4-carbon",
                display_name="Gemini 4 Carbon",
                description="Most capable frontier reasoning model for complex engineering tasks",
                supported_actions=["generateContent"],
                thinking=True,
                input_token_limit=2_097_152,
            ),
            types.Model(
                name="models/gemini-4-neon",
                display_name="Gemini 4 Neon",
                description="Balanced flagship model for daily engineering tasks",
                supported_actions=["generateContent"],
                thinking=True,
                input_token_limit=1_048_576,
            ),
            # 以下は除外対象（gemini-2系、live、tts、nano-banana 等）
            types.Model(
                name="models/gemini-2.5-pro",
                supported_actions=["generateContent"],
                thinking=True,
            ),
            types.Model(
                name="models/gemini-4-live-preview",
                supported_actions=["generateContent"],
                thinking=False,
            ),
            types.Model(
                name="models/gemini-4-tts-preview",
                supported_actions=["generateContent"],
                thinking=False,
            ),
            types.Model(
                name="models/nano-banana-pro-preview",
                supported_actions=["generateContent"],
                thinking=False,
            ),
        ]

        ctrl = GemioController(cfg)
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
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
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

    cfg = AppConfig(project_path=proj_dir, requested_trust=False)
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg, user_home_dir=fake_home)
        assert ctrl.ai_client is not None

        fc1 = types.Content(
            role="model",
            parts=[
                types.Part.from_function_call(
                    name="web_ext_query",
                    args={"query": "first q"},
                )
            ],
        )
        fc2 = types.Content(
            role="model",
            parts=[
                types.Part.from_function_call(
                    name="web_ext_query",
                    args={"query": "second q"},
                )
            ],
        )
        r1 = MagicMock(candidates=[MagicMock(content=fc1)], function_calls=[fc1.parts[0].function_call], text="")
        r2 = MagicMock(candidates=[MagicMock(content=fc2)], function_calls=[fc2.parts[0].function_call], text="")
        r3 = MagicMock(candidates=[], function_calls=None, text="調査を完了しました。")

        with patch.object(ctrl.ai_client, "generate_content", side_effect=[r1, r2, r3]):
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
    with patch("gemio.core.client.genai.Client"):
        ctrl = GemioController(cfg)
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
