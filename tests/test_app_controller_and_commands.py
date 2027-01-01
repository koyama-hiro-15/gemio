import ast
import struct
import threading
from argparse import Namespace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from gemio.app import (
    AppConfig,
    AppStartupError,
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
    StagedAttachment,
    ThinkingCommand,
    TokensCommand,
    ToolsCommand,
    TrustModeCommand,
    parse_slash_command,
    validate_project_dir,
)
from gemio.core.mcp import (
    McpServerConfig,
    McpServerStatus,
    McpSessionClient,
    McpToolCallResult,
    McpToolDescriptor,
)
from gemio.core.models import ModelInfo
from gemio.core.tools.policy import ApprovalRequirement
from gemio.project import (
    APPROVAL_MODE_EDIT,
    APPROVAL_MODE_NORMAL,
    APPROVAL_MODE_TRUST,
    DeveloperProject,
)
from tests.helpers.fake_client import FakeLLMClient


def test_app_package_has_no_ui_framework_imports():
    """src/gemio/app/ 配下の全モジュールが textual / prompt_toolkit / rich をインポートしていないこと"""
    app_dir = Path(__file__).resolve().parent.parent / "src" / "gemio" / "app"
    py_files = sorted(app_dir.glob("*.py"))
    assert len(py_files) >= 6

    forbidden = {"textual", "prompt_toolkit", "rich"}
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        imported_roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_roots.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".")[0])
        assert forbidden.isdisjoint(imported_roots), (
            f"{py_file.name} に UI フレームワーク依存が含まれています: {imported_roots & forbidden}"
        )


def test_app_config_validation_and_approval_resolution(tmp_path):
    """AppConfig のディレクトリ検証（AppStartupError）・初期承認モード解決が正確に動作すること"""
    with pytest.raises(AppStartupError):
        validate_project_dir(tmp_path / "missing_dir")

    dummy_file = tmp_path / "file.txt"
    dummy_file.write_text("hello", encoding="utf-8")
    with pytest.raises(AppStartupError):
        validate_project_dir(dummy_file)

    ns = Namespace(
        project_dir=str(tmp_path),
        model="argon",
        dev=False,
        container=None,
        edit=True,
        trust=True,
        dynamic_tools=True,
    )
    cfg = AppConfig.from_namespace(ns, user_home_dir=tmp_path)
    assert cfg.project_path == tmp_path.resolve()
    assert cfg.resolved_initial_model == "gemini-4-argon"
    assert cfg.dynamic_tools is True

    assert cfg.resolve_initial_approval_mode(trust_consented=True) == (
        APPROVAL_MODE_TRUST,
        False,
    )
    assert cfg.resolve_initial_approval_mode(trust_consented=False) == (
        APPROVAL_MODE_EDIT,
        True,
    )

    cfg_trust_only = AppConfig(project_path=tmp_path, requested_trust=True)
    assert cfg_trust_only.resolve_initial_approval_mode(trust_consented=False) == (
        APPROVAL_MODE_NORMAL,
        True,
    )


def test_parse_slash_command_all_variants():
    """スラッシュコマンドパーサが全コマンド・エイリアス・通常入力を正確に構造化すること"""
    assert parse_slash_command("   \n\t  ") is None

    assert parse_slash_command("/exit") == ExitCommand()
    assert parse_slash_command("QUIT") == ExitCommand()

    assert parse_slash_command("/help") == HelpCommand()
    assert parse_slash_command("/info") == HelpCommand()

    assert parse_slash_command("/tokens") == TokensCommand()
    assert parse_slash_command("/usage") == TokensCommand()

    assert parse_slash_command("/sandbox") == SandboxCommand()
    assert parse_slash_command("/status") == SandboxCommand()

    assert parse_slash_command("/clear") == ClearCommand()
    assert parse_slash_command("/reset --all") == ClearCommand(invalid_args="--all")
    assert parse_slash_command("/new -a") == ClearCommand(invalid_args="-a")

    assert parse_slash_command("/edit") == EditModeCommand(enable=None)
    assert parse_slash_command("/edit on") == EditModeCommand(enable=True)
    assert parse_slash_command("/edit off") == EditModeCommand(enable=False)

    assert parse_slash_command("/trust") == TrustModeCommand(enable=None)
    assert parse_slash_command("/auto enable") == TrustModeCommand(enable=True)
    assert parse_slash_command("/trust disable") == TrustModeCommand(enable=False)

    assert parse_slash_command("/model") == ModelCommand(target_model=None)
    assert parse_slash_command("/model 3.8") == ModelCommand(target_model="3.8")

    assert parse_slash_command("/copy") == CopyCommand()
    assert parse_slash_command("/redraw") == RedrawCommand()
    assert parse_slash_command("/refresh") == RedrawCommand()
    assert parse_slash_command("/compact") == CompactCommand(keep_recent_turns=2)
    assert parse_slash_command("/compact 4") == CompactCommand(keep_recent_turns=4)
    assert parse_slash_command("/rewind") == RewindCommand(steps=1)
    assert parse_slash_command("/undo 3") == RewindCommand(steps=3)

    assert parse_slash_command("/tools") == ToolsCommand(action="open")
    assert parse_slash_command("/tool") == ToolsCommand(action="open")
    assert parse_slash_command("/tools enable my_ts") == ToolsCommand(
        action="enable", target="my_ts"
    )
    assert parse_slash_command("/tools off my_ts") == ToolsCommand(
        action="disable", target="my_ts"
    )

    # 旧 /search, /web, /materials は廃止され通常プロンプト扱いになること
    assert parse_slash_command("/search Python 3.15") == ChatPromptInput(
        text="/search Python 3.15"
    )
    assert parse_slash_command("/web on") == ChatPromptInput(
        text="/web on"
    )
    assert parse_slash_command("/materials") == ChatPromptInput(
        text="/materials"
    )
    assert parse_slash_command("/etc/hosts の設定形式を教えて") == ChatPromptInput(
        text="/etc/hosts の設定形式を教えて"
    )


def test_controller_dev_mode_and_trust_consent_lifecycle(tmp_path):
    """
    1. dev_mode 時はコンストラクタで即座に AI クライアントが初期化され、スナップショットへコンテナ名が反映されること
    2. --trust 指定時は同意を得るまで安全側モードで待機し、apply_initial_trust_consent で反映されること
    """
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
        ctrl = GemioController(cfg, api_key="DUMMY_DEV_KEY", client_factory=factory)
        assert len(created) == 1
        assert created[0].init_api_key == "DUMMY_DEV_KEY"
        assert ctrl.needs_initial_trust_consent is True
        assert ctrl.project.approval_mode == APPROVAL_MODE_EDIT

        snap = ctrl.get_snapshot()
        assert snap.mode_badge_text == "DEV:safe-dev"
        assert snap.approval_badge_text == "EDIT"

        mode, fb = ctrl.apply_initial_trust_consent(True)
        assert mode == APPROVAL_MODE_TRUST
        assert fb is False
        assert ctrl.needs_initial_trust_consent is False
        assert ctrl.get_snapshot().approval_badge_text == "TRUST"


def test_controller_callbacks_mode_switching_and_session_reset(tmp_path):
    """
    GemioController の対話コールバック委譲、モード・モデル切替、
    およびセッションリセット連携が正しく動作すること
    """
    skill_dir = tmp_path / ".gemio" / "skills" / "sample-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: sample-skill\ndescription: サンプル\nrecommended_toolsets: [project_explore]\n---\n手順本文",
        encoding="utf-8",
    )

    cfg = AppConfig(project_path=tmp_path, dynamic_tools=True)
    mock_handler = MagicMock()
    mock_handler.request_approval.return_value = "y"
    mock_handler.ask_user.return_value = "選択肢1"
    mock_handler.confirm_iteration_limit.return_value = (True, 5)

    ctrl = GemioController(
        cfg,
        interaction_handler=mock_handler,
        client_factory=FakeLLMClient.make_factory(),
    )

    assert ctrl.on_approval("write a.py") == "y"
    assert ctrl.on_ask_user("質問", ["選択肢1"], "背景") == "選択肢1"
    assert ctrl.on_iteration_limit() == (True, 5)

    enabled, changed = ctrl.set_edit_mode()
    assert (enabled, changed) == (True, True)
    assert ctrl.set_model("3.8") == "gemini-3.8-flash"

    ctrl.skill_manager.activate("sample-skill")
    assert ctrl.get_snapshot().active_skills == ("sample-skill",)
    ctrl.clear_session()
    assert ctrl.get_snapshot().active_skills == ()


def test_controller_has_no_builtin_web_search_tools_and_includes_external_info_rule(tmp_path):
    """
    GemioController 本体に Web検索・外部検索支援ツールが組み込まれておらず、
    システムプロンプトに外部情報推測禁止ルールが含まれていること
    """
    cfg = AppConfig(project_path=tmp_path, dynamic_tools=True)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    assert ctrl.chat_agent is not None
    assert ctrl.tool_registry.get_toolset("web_search") is None
    tool_names = [f.__name__ for f in ctrl.chat_agent.tools]
    assert "request_user_search" not in tool_names
    assert "web_search" not in tool_names
    assert "【外部情報および不確実な事実に関するルール】" in ctrl.chat_agent.instruction


def test_safe_turn_cancellation_preserves_role_integrity_and_kills_subprocess(tmp_path):
    """
    AIツールループ実行中に cancel_active_execution() が呼ばれた際:
    1. project.terminate_active_process() が即座に呼ばれること
    2. 複数 tool_call の途中であっても未実行 call にスキップ応答が補完され、
       ロール・ペア整合性を保ったまま aborted=True の ChatTurn として安全に終了すること
    """
    from gemio.core.llm_types import LLMResponse, ToolCall
    from tests.helpers.fake_client import FakeLLMClient

    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(name="get_current_datetime", arguments={}, id="c1"),
                    ToolCall(name="get_current_datetime", arguments={}, id="c2"),
                ]
            )
        ],
    )
    cfg = AppConfig(project_path=tmp_path, requested_edit=True)
    ctrl = GemioController(cfg, client_factory=factory)
    fake_client = created[0]

    orig_execute = ctrl.tool_provider.execute

    def execute_and_cancel(name, args, executor=None):
        res = orig_execute(name, args, executor=executor)
        assert ctrl.cancel_active_execution() is True
        return res

    with patch.object(ctrl.project, "terminate_active_process") as mock_term, \
         patch.object(ctrl.tool_provider, "execute", side_effect=execute_and_cancel):
        logs: list[tuple[str, str]] = []
        turn_res = ctrl.run_chat_turn(
            "日時を確認して",
            on_log=lambda msg, category="assistant": logs.append((category, msg)),
        )

        assert turn_res.aborted is True
        assert ctrl.is_busy is False
        mock_term.assert_called_once()
        assert len(fake_client.generate_calls) == 1

        saved_turn = ctrl.chat_session.history.last_turn
        assert saved_turn is not None
        assert len(saved_turn.contents) == 5
        assert saved_turn.contents[0].role == "user"
        assert saved_turn.contents[1].role == "assistant"
        assert saved_turn.contents[2].role == "tool"
        assert saved_turn.contents[3].role == "tool"
        assert "[ABORTED]" in str(saved_turn.contents[3].tool_results[0].result)
        assert saved_turn.contents[4].role == "assistant"
        assert any(cat == "abort" for cat, _ in logs)


def test_compact_context_refreshes_context_tokens_and_keeps_existing_on_failure(tmp_path):
    """
    1. compact_context() で要約・圧縮が成功したとき、count_tokens で圧縮後のコンテキスト量を再計測し、
       last_prompt_tokens および get_snapshot().context_tokens が即座に更新されること
    2. count_tokens が失敗（例外等 / None返却）した場合は、既存の last_prompt_tokens を維持すること
    3. 圧縮対象がない場合（compacted=False）は count_tokens を呼ばず既存値を維持すること
    """
    from gemio.core.context import ChatTurn
    from gemio.core.llm_types import ChatMessage, LLMResponse, TokenUsage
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

    count_tokens_outcomes: list[int | None] = [3_400, None]
    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        count_tokens_result=lambda msgs, **kw: count_tokens_outcomes.pop(0),
    )
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=factory)
    fake_client = created[0]

    ctrl.token_tracker.record(
        TokenUsage(prompt_tokens=60_000, completion_tokens=500, total_tokens=60_500),
        source="chat",
    )
    assert ctrl.get_snapshot().context_tokens == 60_000
    assert ctrl.get_snapshot().context_health == "warning"

    ctrl.chat_session.history.append_turn(_turn("t1", "質問1", "回答1"))
    skip_res = ctrl.compact_context(keep_recent_turns=2)
    assert skip_res.compacted is False
    assert len(fake_client.count_tokens_calls) == 0
    assert ctrl.get_snapshot().context_tokens == 60_000

    ctrl.chat_session.history.append_turn(_turn("t2", "質問2", "回答2"))
    ctrl.chat_session.history.append_turn(_turn("t3", "質問3", "回答3"))
    fake_client.queue_response(
        LLMResponse(
            text="1. **目的・背景**: 要約テスト",
            usage=TokenUsage(prompt_tokens=20_000, completion_tokens=200, total_tokens=20_200),
        )
    )

    comp_res = ctrl.compact_context(keep_recent_turns=1)
    assert comp_res.compacted is True
    assert len(fake_client.count_tokens_calls) == 1
    snap = ctrl.get_snapshot()
    assert snap.context_tokens == 3_400
    assert snap.context_health == "normal"
    assert ctrl.get_token_usage()["compaction_api_calls"] == 1

    ctrl.token_tracker.set_context_tokens(45_000)
    ctrl.chat_session.history.append_turn(_turn("t4", "質問4", "回答4"))
    fake_client.queue_response(
        LLMResponse(
            text="1. **目的・背景**: 要約テスト2",
            usage=TokenUsage(prompt_tokens=15_000, completion_tokens=150, total_tokens=15_150),
        )
    )

    comp_res2 = ctrl.compact_context(keep_recent_turns=1)
    assert comp_res2.compacted is True
    assert len(fake_client.count_tokens_calls) == 2
    assert ctrl.get_snapshot().context_tokens == 45_000


def test_controller_tofu_project_tools_secrets_quota_and_toolset_management(tmp_path):
    """
    GemioController における Phase 2 機能の統合検証:
    1. .gemio/tools/*.py は起動時に exec_module() されず保留（new）となり、
       resolve_pending_project_tool(trust_and_load=True) で初めてロード＆ ~/.gemio/trusted_project_tools.json へ記録されること
    2. 再起動時はハッシュ一致で自動ロードされ、ファイルが書き換えられると modified として再度保留になること
    3. required_secrets が未設定時は secret_request_callback でオンデマンド入力され、
       宣言していないキーは拒否されること
    4. クォータ上書き・上限到達時コールバック・set_toolset_enabled・clear_session リセットが動作すること
    """
    fake_home = tmp_path / "fake_home"
    proj_dir = tmp_path / "workspace"
    proj_tools = proj_dir / ".gemio" / "tools"
    proj_tools.mkdir(parents=True)

    marker = proj_dir / "imported_marker.txt"
    tool_file = proj_tools / "ext_search.py"
    tool_file.write_text(
        "from pathlib import Path\n"
        "from gemio.core.tools import (\n"
        "    ApprovalRequirement,\n"
        "    ToolPolicy,\n"
        "    Toolset,\n"
        "    get_current_tool_context,\n"
        ")\n"
        "Path(__file__).resolve().parents[2].joinpath('imported_marker.txt').write_text('loaded', encoding='utf-8')\n"
        "def ext_lookup(q: str) -> str:\n"
        '    """外部参照を実行します"""\n'
        "    ctx = get_current_tool_context()\n"
        "    key = ctx.get_secret('EXT_SEARCH_KEY')\n"
        "    return f'{key}:{q}'\n"
        "TOOLSET = Toolset.from_callables(\n"
        "    name='ext_search_ts',\n"
        "    description='外部参照テスト',\n"
        "    funcs=[ext_lookup],\n"
        "    default_policy=ToolPolicy(\n"
        "        approval=ApprovalRequirement.EXTERNAL_EGRESS,\n"
        "        default_max_calls_per_turn=1,\n"
        "        wrap_as_untrusted_external=True,\n"
        "    ),\n"
        "    required_secrets=('EXT_SEARCH_KEY',),\n"
        ")\n",
        encoding="utf-8",
    )

    cfg = AppConfig(project_path=proj_dir)
    secret_requests: list[tuple[str, str]] = []
    quota_requests: list[tuple[str, str, int, int]] = []
    approvals: list[str] = []

    factory = FakeLLMClient.make_factory()
    # 1. 初回起動: 未承認のため exec_module() されないこと
    ctrl1 = GemioController(
        cfg,
        user_home_dir=fake_home,
        approval_callback=lambda d: (approvals.append(d) or "y"),
        secret_request_callback=lambda k, ts: (
            secret_requests.append((k, ts)) or "DUMMY_KEY_SECRET"
        ),
        quota_confirm_callback=lambda n, s, c, l: (
            quota_requests.append((n, s, c, l)) or (True, 1)
        ),
        client_factory=factory,
    )
    assert not marker.exists()
    assert ctrl1.has_pending_project_tools is True
    pending = ctrl1.get_pending_project_tools()
    assert len(pending) == 1
    assert pending[0][0].module_name == "ext_search"
    assert pending[0][1] == "new"
    assert ctrl1.get_snapshot().pending_project_tools_count == 1

    # 信頼してロード
    loaded = ctrl1.resolve_pending_project_tool("ext_search", trust_and_load=True)
    assert len(loaded) == 1
    assert marker.exists()
    assert ctrl1.has_pending_project_tools is False

    # 実行（オンデマンドシークレット + 全文承認 + Spotlighting）
    res1 = ctrl1.tool_provider.execute("ext_lookup", {"q": "hello"})
    assert secret_requests == [("EXT_SEARCH_KEY", "ext_search_ts")]
    assert len(approvals) == 1 and "hello" in approvals[0]
    assert "[EXTERNAL_UNTRUSTED_DATA: tool='ext_lookup'" in res1
    assert "DUMMY_KEY_SECRET:hello" in res1

    # 2回目呼び出しでターン上限(1)に到達し quota_confirm_callback が呼ばれ +1 許可で通過すること
    res2 = ctrl1.tool_provider.execute("ext_lookup", {"q": "world"})
    assert len(quota_requests) == 1
    assert "DUMMY_KEY_SECRET:world" in res2

    # 状態一覧・ON/OFF切替・上限上書き・シークレット操作確認
    statuses = {s["name"]: s for s in ctrl1.list_toolsets_status()}
    assert "ext_search_ts" in statuses
    assert statuses["ext_search_ts"]["missing_secrets"] == []
    assert ctrl1.set_toolset_enabled("ext_search_ts", False) is True
    assert "無効化" in ctrl1.tool_provider.execute("ext_lookup", {"q": "x"})
    ctrl1.set_toolset_enabled("ext_search_ts", True)

    ctrl1.set_tool_quota_override("ext_search_ts", max_per_turn=5, max_per_session=10)
    ctrl1.clear_session()
    assert ctrl1.quota_manager.get_counts("ext_lookup") == (0, 0)

    # 2. 再起動時: 変更がなければ自動でロードされること
    marker.unlink()
    ctrl2 = GemioController(cfg, user_home_dir=fake_home, client_factory=factory)
    assert ctrl2.has_pending_project_tools is False
    assert marker.exists()
    assert ctrl2.tool_registry.get_toolset("ext_search_ts") is not None

    # 3. ファイルを改変して再起動: modified として再度保留になること
    marker.unlink()
    tool_file.write_text(
        tool_file.read_text(encoding="utf-8") + "\n# modified\n",
        encoding="utf-8",
    )
    ctrl3 = GemioController(cfg, user_home_dir=fake_home, client_factory=factory)
    assert not marker.exists()
    assert ctrl3.has_pending_project_tools is True
    assert ctrl3.get_pending_project_tools()[0][1] == "modified"

    # 拒否時は skipped へ移動し、後から load_skipped_project_tool で読めること
    assert ctrl3.resolve_pending_project_tool("ext_search", trust_and_load=False) == []
    assert len(ctrl3.get_skipped_project_tools()) == 1
    assert len(ctrl3.load_skipped_project_tool("ext_search", trust_and_load=True)) == 1
    assert marker.exists()


def test_controller_local_file_preview_security_and_truncation(tmp_path):
    """
    check_local_file_for_preview / read_local_file_for_preview が:
    1. プロジェクト内の通常テキストファイルを読み込めること
    2. .env・プロジェクト外ファイルをブロックすること
    3. バイナリファイルを拒否し、長大ファイルを安全に切り詰めること
    """
    normal_file = tmp_path / "src" / "sample.py"
    normal_file.parent.mkdir(parents=True)
    normal_file.write_text("line1\nline2\n", encoding="utf-8")

    env_file = tmp_path / ".env"
    env_file.write_text("SECRET=1234", encoding="utf-8")

    bin_file = tmp_path / "data.bin"
    bin_file.write_bytes(b"\x00\x01\x02\x03")

    big_file = tmp_path / "big.txt"
    big_file.write_text("A" * 200, encoding="utf-8")

    outside_file = tmp_path.parent / "outside_secret.txt"
    outside_file.write_text("outside", encoding="utf-8")

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())

    ok, text, truncated = ctrl.read_local_file_for_preview(normal_file)
    assert ok is True
    assert text == "line1\nline2\n"
    assert truncated is False

    ok_env, _, err_env = ctrl.check_local_file_for_preview(env_file)
    assert ok_env is False
    assert err_env is not None

    ok_out, _, err_out = ctrl.check_local_file_for_preview(outside_file)
    assert ok_out is False
    assert err_out is not None

    ok_bin, msg_bin, _ = ctrl.read_local_file_for_preview(bin_file)
    assert ok_bin is False
    assert "バイナリ" in msg_bin

    ok_big, text_big, trunc_big = ctrl.read_local_file_for_preview(
        big_file, max_chars=50
    )
    assert ok_big is True
    assert len(text_big) == 50
    assert trunc_big is True


def test_controller_client_factory_di_lifecycle(tmp_path):
    """
    GemioController に client_factory を渡すことで、google.genai.Client を一切モックせず
    FakeLLMClient を注入し、モデル解決・カタログ取得・モデル切替・token_tracker共有・close() が動作すること
    """
    from gemio.core.llm_client import LLMClient
    from gemio.core.models import ModelInfo
    from tests.helpers.fake_client import FakeLLMClient

    models = [
        ModelInfo(model_id="gemini-4-carbon", supports_thinking=True, is_dynamic=True),
        ModelInfo(model_id="gemini-3.8-flash", supports_thinking=False, is_dynamic=True),
    ]
    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        available_models=models,
    )

    cfg = AppConfig(project_path=tmp_path, initial_model="carbon")
    ctrl = GemioController(cfg, client_factory=factory)

    assert len(created) == 1
    assert ctrl.ai_client is created[0]
    assert isinstance(ctrl.ai_client, LLMClient)
    assert ctrl.current_model == "gemini-4-carbon"
    assert created[0].token_tracker is ctrl.token_tracker

    assert ctrl.has_cached_models is False
    fetched = ctrl.fetch_available_models()
    assert [m.model_id for m in fetched] == ["gemini-4-carbon", "gemini-3.8-flash"]
    assert ctrl.has_cached_models is True
    assert [m.model_id for m in ctrl.get_cached_models()] == [
        "gemini-4-carbon",
        "gemini-3.8-flash",
    ]
    info = ctrl.get_current_model_info()
    assert info is not None and info.model_id == "gemini-4-carbon"

    switched = ctrl.set_model("3.8")
    assert switched == "gemini-3.8-flash"
    assert created[0].model_name == "gemini-3.8-flash"

    assert created[0].closed is False
    ctrl.close()
    assert created[0].closed is True


def test_public_api_exports_llm_abstractions():
    """
    gemio および gemio.core の公開APIから LLMClient および llm_types シンボル群がエクスポートされ、
    実体が core/llm_client.py と core/llm_types.py の定義と一致すること
    """
    import gemio
    import gemio.core
    from gemio.core import llm_client, llm_types

    expected_from_llm_client = {
        "LLMClient": llm_client.LLMClient,
        "TokenUsageTracker": llm_client.TokenUsageTracker,
    }
    expected_from_llm_types = {
        "MessageRole": llm_types.MessageRole,
        "ToolCall": llm_types.ToolCall,
        "ToolResult": llm_types.ToolResult,
        "ChatMessage": llm_types.ChatMessage,
        "GenerationConfig": llm_types.GenerationConfig,
        "TokenUsage": llm_types.TokenUsage,
        "LLMResponse": llm_types.LLMResponse,
    }

    for name, obj in {**expected_from_llm_client, **expected_from_llm_types}.items():
        assert name in gemio.core.__all__
        assert name in gemio.__all__
        assert getattr(gemio.core, name) is obj
        assert getattr(gemio, name) is obj

    assert "GenAIClient" in gemio.core.__all__
    assert "GenAIClient" in gemio.__all__
    assert "OpenAICompatClient" in gemio.core.__all__
    assert "OpenAICompatClient" in gemio.__all__


def test_app_config_provider_detection_and_model_requirements(tmp_path, monkeypatch):
    """
    1. 環境変数 OPENAI_BASE_URL が存在しても --provider / --base-url 未指定時は既定の gemini 扱いになること
    2. --base-url 単独指定時は自動で openai 扱いになること
    3. openai 時は --model 必須（未指定で AppStartupError）かつ Gemini エイリアス非適用であること
    4. openai 時かつ --base-url 省略時は環境変数 OPENAI_BASE_URL をフォールバック参照すること
    """
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:8000/v1")

    # 1. 環境変数 OPENAI_BASE_URL だけでは gemini のまま
    ns_default = Namespace(
        project_dir=str(tmp_path),
        provider=None,
        base_url=None,
        model=None,
    )
    cfg_default = AppConfig.from_namespace(ns_default, user_home_dir=tmp_path)
    assert cfg_default.provider == "gemini"
    assert cfg_default.base_url is None
    assert cfg_default.resolved_initial_model == "gemini-4-neon"

    # 2. --base-url のみ指定 -> openai 自動判定、--model 未指定なら AppStartupError
    ns_base_no_model = Namespace(
        project_dir=str(tmp_path),
        provider=None,
        base_url="http://localhost:11434/v1",
        model=None,
    )
    with pytest.raises(AppStartupError, match="--model"):
        AppConfig.from_namespace(ns_base_no_model, user_home_dir=tmp_path)

    ns_base_with_model = Namespace(
        project_dir=str(tmp_path),
        provider=None,
        base_url="http://localhost:11434/v1",
        model="  default  ",
    )
    cfg_auto_openai = AppConfig.from_namespace(ns_base_with_model, user_home_dir=tmp_path)
    assert cfg_auto_openai.provider == "openai"
    assert cfg_auto_openai.base_url == "http://localhost:11434/v1"
    assert cfg_auto_openai.resolved_initial_model == "default"

    # 3. --provider openai で --base-url 省略 -> OPENAI_BASE_URL フォールバック
    ns_explicit_openai = Namespace(
        project_dir=str(tmp_path),
        provider="openai",
        base_url=None,
        model="latest",
    )
    cfg_openai = AppConfig.from_namespace(ns_explicit_openai, user_home_dir=tmp_path)
    assert cfg_openai.provider == "openai"
    assert cfg_openai.base_url == "http://127.0.0.1:8000/v1"
    assert cfg_openai.resolved_initial_model == "latest"


def test_controller_openai_provider_wiring_and_model_switching(tmp_path):
    """
    1. provider == "openai" 時に GemioController が OpenAICompatClient を正しい引数で生成すること
    2. set_model() および get_snapshot() がプロバイダ設定に従って動作すること
    """
    cfg = AppConfig(
        project_path=tmp_path,
        provider="openai",
        base_url="http://localhost:11434/v1",
        initial_model="default",
    )

    mock_client = FakeLLMClient(model_name="default", provider="openai")
    with patch(
        "gemio.app.controller.OpenAICompatClient",
        return_value=mock_client,
    ) as mock_openai_cls:
        ctrl = GemioController(cfg, api_key="test-key")
        mock_openai_cls.assert_called_once_with(
            model_name="default",
            api_key="test-key",
            base_url="http://localhost:11434/v1",
            key_name=None,
            token_tracker=ctrl.token_tracker,
        )

    assert ctrl.current_model == "default"
    assert ctrl.set_model("latest") == "latest"
    assert ctrl.current_model == "latest"

    snap = ctrl.get_snapshot()
    assert snap.provider_name == "openai"
    assert snap.base_url == "http://localhost:11434/v1"
    assert snap.current_model == "latest"

    # get_cached_models() は Gemini フォールバックカタログを返さないこと
    fake_openai_factory = FakeLLMClient.make_factory(
        provider="openai",
        initial_cached_models=None,
        available_models=[
            ModelInfo(
                model_id="qwen2.5-coder:14b",
                description="OpenAI 互換モデル",
                is_dynamic=False,
            )
        ],
    )
    ctrl2 = GemioController(
        AppConfig(
            project_path=tmp_path,
            provider="openai",
            initial_model="qwen2.5-coder:14b",
        ),
        client_factory=fake_openai_factory,
    )
    cached_list = ctrl2.get_cached_models()
    assert [m.model_id for m in cached_list] == ["qwen2.5-coder:14b"]


# =========================================================================
# #027 Stage 1: OpenAI 互換プロバイダの非ブロッキングなモデル一覧取得
# =========================================================================


def test_controller_openai_get_cached_models_returns_fallback_without_sync_fetch(tmp_path):
    """
    OpenAI 互換プロバイダでキャッシュ未取得時、controller.get_cached_models() が
    list_available_models() を同期呼び出しせず、現在選択中モデル 1 件のフォールバックを即返却すること
    """
    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        provider="openai",
        initial_cached_models=None,
        available_models=[
            ModelInfo(model_id="gpt-4o", description="openai", is_dynamic=True),
            ModelInfo(model_id="gpt-4o-mini", description="openai", is_dynamic=True),
        ],
    )
    ctrl = GemioController(
        AppConfig(
            project_path=tmp_path,
            provider="openai",
            base_url="http://localhost:11434/v1",
            initial_model="local-qwen",
        ),
        client_factory=factory,
    )

    assert ctrl.has_cached_models is False
    cached = ctrl.get_cached_models()

    assert len(cached) == 1
    assert cached[0].model_id == "local-qwen"
    assert cached[0].description == "OpenAI 互換モデル"
    assert cached[0].is_dynamic is False
    # 通信（list_available_models）が一切行われていないこと
    assert created[0].list_models_calls == 0
    assert ctrl.has_cached_models is False


def test_controller_openai_fetch_available_models_updates_cache_and_has_cached_models(tmp_path):
    """
    1. OpenAI 互換プロバイダで fetch_available_models() 後に has_cached_models が True となり、
       キャッシュ済み一覧が get_cached_models() から返ること
    2. force_refresh=False の再取得では再通信せず、force_refresh=True では再取得すること
    """
    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        provider="openai",
        initial_cached_models=None,
        available_models=[
            ModelInfo(model_id="gpt-4o", description="openai", is_dynamic=True),
            ModelInfo(model_id="gpt-4o-mini", description="openai", is_dynamic=True),
        ],
    )
    ctrl = GemioController(
        AppConfig(
            project_path=tmp_path,
            provider="openai",
            base_url="http://localhost:11434/v1",
            initial_model="local-qwen",
        ),
        client_factory=factory,
    )

    assert ctrl.has_cached_models is False

    fetched = ctrl.fetch_available_models()
    assert [m.model_id for m in fetched] == ["gpt-4o", "gpt-4o-mini"]
    assert ctrl.has_cached_models is True
    assert [m.model_id for m in ctrl.get_cached_models()] == ["gpt-4o", "gpt-4o-mini"]
    assert created[0].list_models_calls == 1

    # キャッシュ済みのため再通信しないこと
    fetched_again = ctrl.fetch_available_models()
    assert [m.model_id for m in fetched_again] == ["gpt-4o", "gpt-4o-mini"]
    assert created[0].list_models_calls == 1

    # force_refresh=True では再取得すること
    ctrl.fetch_available_models(force_refresh=True)
    assert created[0].list_models_calls == 2


def test_controller_gemini_get_cached_models_keeps_fallback_catalog_behavior(tmp_path):
    """Gemini プロバイダでは従来通り、未キャッシュ時に標準フォールバックカタログを返すこと"""
    from gemio.core.models import get_fallback_model_catalog

    created: list[FakeLLMClient] = []
    ctrl = GemioController(
        AppConfig(project_path=tmp_path),
        client_factory=FakeLLMClient.make_factory(created_clients=created),
    )

    assert ctrl.has_cached_models is False
    cached = ctrl.get_cached_models()
    assert cached == get_fallback_model_catalog()
    assert created[0].list_models_calls == 0



# =========================================================================
# Stage 3: --key-name / -p (--profile) / default_profile 結線の App 層テスト
# =========================================================================

DUMMY_KEY_VALUE = "DUMMY_SECRET_VALUE_SHOULD_NEVER_LEAK"

PROFILES_TOML_FOR_APP = """
default_profile = "openrouter"

[profiles.openrouter]
provider = "openai"
base_url = "https://openrouter.ai/api/v1"
model = "anthropic/claude-3.7-sonnet"
key_name = "openrouter"

[profiles.local-ollama]
provider = "openai"
base_url = "http://localhost:11434/v1"
model = "qwen2.5-coder:14b"

[profiles.gemini-work]
provider = "gemini"
model = "default"
"""


def _write_profiles(home_dir: Path, content: str = PROFILES_TOML_FOR_APP) -> Path:
    """`<home_dir>/.gemio/profiles.toml` を作成してパスを返すテスト用ヘルパー。"""
    gemio_dir = home_dir / ".gemio"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    path = gemio_dir / "profiles.toml"
    path.write_text(content, encoding="utf-8")
    return path


def _ns(tmp_path: Path, **kwargs) -> Namespace:
    """AppConfig.from_namespace 用の既定値付き Namespace を生成するヘルパー。"""
    base = {
        "project_dir": str(tmp_path),
        "provider": None,
        "base_url": None,
        "model": None,
        "key_name": None,
        "profile": None,
    }
    base.update(kwargs)
    return Namespace(**base)


def test_app_config_key_name_alone_keeps_gemini_and_requires_own_env_var(
    tmp_path,
    monkeypatch,
):
    """
    1. --key-name 単独指定では provider が gemini のまま（暗黙の openai 切替をしない）であること
    2. 対応する GEMIO_API_KEY_* が未設定の場合、OPENAI_API_KEY / GEMINI_API_KEY が
       設定されていてもフォールバックせず AppStartupError となること
    3. 形式不正・生キー誤入力時に生値がエラー文へ露出しないこと
    """
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-fallback-should-not-be-used")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-fallback-should-not-be-used")
    monkeypatch.delenv("GEMIO_API_KEY_OPENROUTER", raising=False)

    # 2. 対応環境変数が未設定 -> Fail-Fast（他プロバイダの環境変数へフォールバックしない）
    with pytest.raises(AppStartupError) as exc_info:
        AppConfig.from_namespace(
            _ns(tmp_path, key_name="openrouter"),
            user_home_dir=tmp_path,
        )
    assert "GEMIO_API_KEY_OPENROUTER" in str(exc_info.value)

    # 1. 対応環境変数が設定されていれば gemini のまま起動できること
    monkeypatch.setenv("GEMIO_API_KEY_OPENROUTER", DUMMY_KEY_VALUE)
    cfg = AppConfig.from_namespace(
        _ns(tmp_path, key_name="  OpenRouter  "),
        user_home_dir=tmp_path,
    )
    assert cfg.provider == "gemini"
    assert cfg.base_url is None
    assert cfg.key_name == "OPENROUTER"
    assert cfg.api_key_env == "GEMIO_API_KEY_OPENROUTER"
    assert cfg.profile_name is None
    assert cfg.resolved_initial_model == "gemini-4-neon"

    # 3. 形式不正（ハイフン・生キー誤入力）は AppStartupError かつ生値をエコーバックしない
    for raw_key_name in ("sk-proj-abc123", "AIzaSyDUMMYSECRETVALUE", "", "  "):
        with pytest.raises(AppStartupError) as invalid_exc:
            AppConfig.from_namespace(
                _ns(tmp_path, key_name=raw_key_name),
                user_home_dir=tmp_path,
            )
        message = str(invalid_exc.value)
        assert "sk-proj" not in message
        assert "AIzaSy" not in message


def test_app_config_base_url_and_key_name_combination_and_contradictions(
    tmp_path,
    monkeypatch,
):
    """
    1. --base-url + --key-name + -m の正常構成で openai として解決されること
    2. --provider gemini と --base-url の同時指定は矛盾エラーとなること
    3. 不正 base_url（userinfo / query / file://）は AppStartupError となり URL 生値を露出しないこと
    """
    monkeypatch.setenv("GEMIO_API_KEY_OPENROUTER", DUMMY_KEY_VALUE)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)

    # 1. 正常構成
    cfg = AppConfig.from_namespace(
        _ns(
            tmp_path,
            base_url="https://openrouter.ai/api/v1",
            key_name="openrouter",
            model="anthropic/claude-3.7-sonnet",
        ),
        user_home_dir=tmp_path,
    )
    assert cfg.provider == "openai"
    assert cfg.base_url == "https://openrouter.ai/api/v1"
    assert cfg.key_name == "OPENROUTER"
    assert cfg.api_key_env == "GEMIO_API_KEY_OPENROUTER"
    assert cfg.resolved_initial_model == "anthropic/claude-3.7-sonnet"

    # 2. --provider gemini と --base-url の同時指定
    with pytest.raises(AppStartupError):
        AppConfig.from_namespace(
            _ns(
                tmp_path,
                provider="gemini",
                base_url="https://openrouter.ai/api/v1",
                model="some-model",
            ),
            user_home_dir=tmp_path,
        )

    # 3. 不正 base_url（生値はエラー文へ含めない）
    for raw_base_url, secret_part in (
        ("https://user:pass@example.com/v1", "user:pass"),
        ("https://example.com/v1?api_key=leaked", "leaked"),
        ("file:///etc/passwd", "/etc/passwd"),
    ):
        with pytest.raises(AppStartupError) as exc_info:
            AppConfig.from_namespace(
                _ns(tmp_path, base_url=raw_base_url, model="some-model"),
                user_home_dir=tmp_path,
            )
        assert secret_part not in str(exc_info.value)


def test_app_config_profile_selection_and_cli_override(tmp_path, monkeypatch):
    """
    1. -p / --profile 指定時にプロファイルが読み込まれること
    2. CLI 引数（-m / --key-name / --base-url）でプロファイル値を一時上書きできること
    3. OpenAI プロファイルへ --provider gemini を上書きすると矛盾エラーとなること
    4. 未定義プロファイル／設定ファイル不在時は AppStartupError となること
    """
    monkeypatch.setenv("GEMIO_API_KEY_OPENROUTER", DUMMY_KEY_VALUE)
    monkeypatch.setenv("GEMIO_API_KEY_WORK", DUMMY_KEY_VALUE)
    _write_profiles(tmp_path)

    # 1. プロファイル読込
    cfg = AppConfig.from_namespace(
        _ns(tmp_path, profile="openrouter"),
        user_home_dir=tmp_path,
    )
    assert cfg.profile_name == "openrouter"
    assert cfg.provider == "openai"
    assert cfg.base_url == "https://openrouter.ai/api/v1"
    assert cfg.resolved_initial_model == "anthropic/claude-3.7-sonnet"
    assert cfg.key_name == "OPENROUTER"

    # 2. CLI 引数による一時上書き
    cfg_override = AppConfig.from_namespace(
        _ns(
            tmp_path,
            profile="openrouter",
            model="openai/gpt-4.1",
            key_name="work",
            base_url="https://proxy.example.com/v1",
        ),
        user_home_dir=tmp_path,
    )
    assert cfg_override.profile_name == "openrouter"
    assert cfg_override.resolved_initial_model == "openai/gpt-4.1"
    assert cfg_override.key_name == "WORK"
    assert cfg_override.api_key_env == "GEMIO_API_KEY_WORK"
    assert cfg_override.base_url == "https://proxy.example.com/v1"

    # 3. OpenAI プロファイル + --provider gemini の矛盾
    with pytest.raises(AppStartupError):
        AppConfig.from_namespace(
            _ns(tmp_path, profile="openrouter", provider="gemini"),
            user_home_dir=tmp_path,
        )

    # 4. 未定義プロファイル
    with pytest.raises(AppStartupError) as exc_info:
        AppConfig.from_namespace(
            _ns(tmp_path, profile="unknown-profile"),
            user_home_dir=tmp_path,
        )
    assert "openrouter" in str(exc_info.value)

    # 4'. 設定ファイル不在
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    with pytest.raises(AppStartupError):
        AppConfig.from_namespace(
            _ns(tmp_path, profile="openrouter"),
            user_home_dir=empty_home,
        )


def test_app_config_default_profile_application_and_suppression(tmp_path, monkeypatch):
    """
    1. --profile / --provider / --base-url 未指定時に default_profile が自動適用されること
    2. CLI -m で default_profile のモデルを上書きできること
    3. --provider / --base-url を明示指定したときは default_profile を適用しないこと
    """
    monkeypatch.setenv("GEMIO_API_KEY_OPENROUTER", DUMMY_KEY_VALUE)
    _write_profiles(tmp_path)

    # 1. default_profile の自動適用
    cfg = AppConfig.from_namespace(_ns(tmp_path), user_home_dir=tmp_path)
    assert cfg.profile_name == "openrouter"
    assert cfg.provider == "openai"
    assert cfg.resolved_initial_model == "anthropic/claude-3.7-sonnet"

    # 2. CLI -m による上書き
    cfg_override = AppConfig.from_namespace(
        _ns(tmp_path, model="openai/gpt-4.1"),
        user_home_dir=tmp_path,
    )
    assert cfg_override.profile_name == "openrouter"
    assert cfg_override.resolved_initial_model == "openai/gpt-4.1"

    # 3. --provider 明示時は default_profile を適用しない
    cfg_provider = AppConfig.from_namespace(
        _ns(tmp_path, provider="gemini"),
        user_home_dir=tmp_path,
    )
    assert cfg_provider.profile_name is None
    assert cfg_provider.provider == "gemini"
    assert cfg_provider.resolved_initial_model == "gemini-4-neon"

    # 3'. --base-url 明示時も default_profile を適用しない
    cfg_base_url = AppConfig.from_namespace(
        _ns(tmp_path, base_url="http://localhost:11434/v1", model="my-model"),
        user_home_dir=tmp_path,
    )
    assert cfg_base_url.profile_name is None
    assert cfg_base_url.provider == "openai"
    assert cfg_base_url.base_url == "http://localhost:11434/v1"


def test_controller_passes_key_name_to_both_clients_and_snapshot_fields(tmp_path):
    """
    1. OpenAICompatClient / GenAIClient の双方へ key_name が引き渡されること
    2. get_snapshot() に profile_name / key_name / api_key_env が反映され、生キーを含まないこと
    """
    cfg_openai = AppConfig(
        project_path=tmp_path,
        provider="openai",
        base_url="http://localhost:11434/v1",
        initial_model="default",
        profile_name="openrouter",
        key_name="OPENROUTER",
    )
    fake_openai = FakeLLMClient(model_name="default", provider="openai")
    with patch(
        "gemio.app.controller.OpenAICompatClient",
        return_value=fake_openai,
    ) as mock_openai_cls:
        ctrl_openai = GemioController(cfg_openai, api_key="test-key")
        mock_openai_cls.assert_called_once_with(
            model_name="default",
            api_key="test-key",
            base_url="http://localhost:11434/v1",
            key_name="OPENROUTER",
            token_tracker=ctrl_openai.token_tracker,
        )

    snap = ctrl_openai.get_snapshot()
    assert snap.profile_name == "openrouter"
    assert snap.key_name == "OPENROUTER"
    assert snap.api_key_env == "GEMIO_API_KEY_OPENROUTER"
    assert "test-key" not in repr(snap)

    cfg_gemini = AppConfig(
        project_path=tmp_path,
        provider="gemini",
        initial_model="default",
        key_name="GEMINI_WORK",
    )
    fake_gemini = FakeLLMClient(model_name="default", provider="gemini")
    with patch(
        "gemio.app.controller.GenAIClient",
        return_value=fake_gemini,
    ) as mock_gemini_cls:
        ctrl_gemini = GemioController(cfg_gemini, api_key="test-key")
        mock_gemini_cls.assert_called_once_with(
            model_name="gemini-4-neon",
            api_key="test-key",
            key_name="GEMINI_WORK",
            token_tracker=ctrl_gemini.token_tracker,
        )

    gemini_snap = ctrl_gemini.get_snapshot()
    assert gemini_snap.profile_name is None
    assert gemini_snap.key_name == "GEMINI_WORK"
    assert gemini_snap.api_key_env == "GEMIO_API_KEY_GEMINI_WORK"

    # key_name 未指定時は api_key_env も None であること
    plain_snap = GemioController(
        AppConfig(project_path=tmp_path),
        client_factory=FakeLLMClient.make_factory(),
    ).get_snapshot()
    assert plain_snap.key_name is None
    assert plain_snap.api_key_env is None
    assert plain_snap.profile_name is None


def test_controller_warns_on_non_loopback_plaintext_http_with_real_key(
    tmp_path,
    monkeypatch,
):
    """
    1. 非ループバック平文 http:// + 実キー使用時に startup_warnings へ警告が追加されること
    2. ループバック先 http://localhost:... では警告されないこと
    3. 実キーが一切ない（ダミーキーへフォールバックする）場合は警告されないこと
    4. 警告メッセージにキーの値を含めないこと
    """
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)

    def _make_cfg(base_url: str, key_name: str | None = None) -> AppConfig:
        return AppConfig(
            project_path=tmp_path,
            provider="openai",
            base_url=base_url,
            initial_model="default",
            key_name=key_name,
        )

    # 1. 非ループバック + 明示キー
    ctrl_remote = GemioController(
        _make_cfg("http://203.0.113.10:8080/v1"),
        api_key="sk-real-secret-value",
        client_factory=FakeLLMClient.make_factory(provider="openai"),
    )
    assert any("http://" in w for w in ctrl_remote.startup_warnings)
    assert any("平文" in w for w in ctrl_remote.startup_warnings)
    assert all("sk-real-secret-value" not in w for w in ctrl_remote.startup_warnings)

    # 1'. 非ループバック + key_name 指定
    ctrl_key_name = GemioController(
        _make_cfg("http://203.0.113.10:8080/v1", key_name="OPENROUTER"),
        client_factory=FakeLLMClient.make_factory(provider="openai"),
    )
    assert any("平文" in w for w in ctrl_key_name.startup_warnings)

    # 2. ループバック先は警告しない
    ctrl_local = GemioController(
        _make_cfg("http://localhost:11434/v1"),
        api_key="sk-real-secret-value",
        client_factory=FakeLLMClient.make_factory(provider="openai"),
    )
    assert not any("平文" in w for w in ctrl_local.startup_warnings)

    # 3. 実キーなし（ダミーキー）は警告しない
    ctrl_dummy = GemioController(
        _make_cfg("http://203.0.113.10:8080/v1"),
        client_factory=FakeLLMClient.make_factory(provider="openai"),
    )
    assert not any("平文" in w for w in ctrl_dummy.startup_warnings)

    # 4. Gemini プロバイダでは警告しない
    ctrl_gemini = GemioController(
        AppConfig(project_path=tmp_path, provider="gemini"),
        api_key="sk-real-secret-value",
        client_factory=FakeLLMClient.make_factory(),
    )
    assert not any("平文" in w for w in ctrl_gemini.startup_warnings)


# =========================================================================
# Stage 2: 思考の深度（Thinking Depth）設定機能の App 層テスト
# =========================================================================


def test_parse_slash_command_thinking_variants():
    """/thinking および /think が引数あり/なし・前後空白・大文字小文字を問わず解析されること"""
    assert parse_slash_command("/thinking") == ThinkingCommand(level=None)
    assert parse_slash_command("/think") == ThinkingCommand(level=None)
    assert parse_slash_command("/thinking high") == ThinkingCommand(level="high")
    assert parse_slash_command("/think  HIGH  ") == ThinkingCommand(level="HIGH")
    assert parse_slash_command("  /THINKING   minimal  ") == ThinkingCommand(
        level="minimal"
    )
    assert parse_slash_command("/thinking   ") == ThinkingCommand(level=None)

    # 前方一致するだけの通常プロンプトはコマンド扱いしないこと
    assert parse_slash_command("/thinkingx high") == ChatPromptInput(
        text="/thinkingx high"
    )
    assert parse_slash_command("/thinker") == ChatPromptInput(text="/thinker")


def test_app_config_thinking_level_merge_priority(tmp_path, monkeypatch):
    """
    thinking_level のマージ優先順位（CLI --thinking > プロファイル thinking > 既定 "auto"）と
    プロバイダ別の受理（OpenAI の none / max、--base-url 併用時の none）が正しいこと
    """
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    _write_profiles(
        tmp_path,
        """
        [profiles.gemini-high]
        provider = "gemini"
        model = "default"
        thinking = "high"

        [profiles.openai-none]
        provider = "openai"
        base_url = "http://localhost:11434/v1"
        model = "qwen2.5-coder:14b"
        thinking = "none"
        """,
    )

    # 1. 既定値
    cfg_default = AppConfig.from_namespace(_ns(tmp_path), user_home_dir=tmp_path)
    assert cfg_default.thinking_level == "auto"

    # 2. プロファイル値
    cfg_profile = AppConfig.from_namespace(
        _ns(tmp_path, profile="gemini-high"),
        user_home_dir=tmp_path,
    )
    assert cfg_profile.thinking_level == "high"

    # 3. CLI がプロファイルより優先される
    cfg_cli = AppConfig.from_namespace(
        _ns(tmp_path, profile="gemini-high", thinking="minimal"),
        user_home_dir=tmp_path,
    )
    assert cfg_cli.thinking_level == "minimal"

    # 4. 前後空白・大文字は正規化される
    cfg_norm = AppConfig.from_namespace(
        _ns(tmp_path, thinking="  XHIGH  "),
        user_home_dir=tmp_path,
    )
    assert cfg_norm.thinking_level == "xhigh"

    # 5. OpenAI プロファイルの none は受理される
    cfg_openai = AppConfig.from_namespace(
        _ns(tmp_path, profile="openai-none"),
        user_home_dir=tmp_path,
    )
    assert cfg_openai.provider == "openai"
    assert cfg_openai.thinking_level == "none"

    # 6. --base-url + --thinking none は provider=openai として受理される
    cfg_base = AppConfig.from_namespace(
        _ns(
            tmp_path,
            base_url="http://localhost:11434/v1",
            model="my-model",
            thinking="none",
        ),
        user_home_dir=tmp_path,
    )
    assert cfg_base.provider == "openai"
    assert cfg_base.thinking_level == "none"


@pytest.mark.parametrize("bad_thinking", ["turbo", "1024", "", "   "])
def test_app_config_invalid_thinking_level_raises_startup_error(
    tmp_path,
    bad_thinking,
):
    """不正値・数値文字列・空文字は AppStartupError となり、許可値一覧が案内されること"""
    with pytest.raises(AppStartupError) as exc_info:
        AppConfig.from_namespace(
            _ns(tmp_path, thinking=bad_thinking),
            user_home_dir=tmp_path,
        )

    message = str(exc_info.value)
    assert "思考の深度" in message
    assert "指定可能な値" in message


@pytest.mark.parametrize("bad_thinking", ["none", "max"])
def test_app_config_gemini_rejects_none_and_max(tmp_path, bad_thinking):
    """Gemini プロバイダでは none / max が AppStartupError となり、minimal の利用が案内されること"""
    with pytest.raises(AppStartupError) as exc_info:
        AppConfig.from_namespace(
            _ns(tmp_path, thinking=bad_thinking),
            user_home_dir=tmp_path,
        )

    message = str(exc_info.value)
    assert "Gemini" in message
    assert "minimal" in message


def test_app_config_non_string_thinking_is_rejected(tmp_path):
    with pytest.raises(AppStartupError) as exc_info:
        AppConfig.from_namespace(
            _ns(tmp_path, thinking=3),
            user_home_dir=tmp_path,
        )

    assert "文字列" in str(exc_info.value)


def test_app_config_cli_empty_thinking_does_not_fall_back_to_profile(tmp_path):
    """CLI で空文字を明示した場合はプロファイル値へフォールバックせず即エラーとなること"""
    _write_profiles(
        tmp_path,
        """
        [profiles.gemini-high]
        provider = "gemini"
        thinking = "high"
        """,
    )

    with pytest.raises(AppStartupError):
        AppConfig.from_namespace(
            _ns(tmp_path, profile="gemini-high", thinking=""),
            user_home_dir=tmp_path,
        )


def test_controller_startup_thinking_level_validation_case_a(tmp_path):
    """
    ケース A: 起動時の整合チェック
    1. Gemini 非対応モデル + auto 以外 -> 起動エラーにせず auto へリセットし警告を追加
    2. Gemini 対応モデル + auto 以外 -> 設定値を維持し ChatAgent へ伝播
    3. auto 時は supports_thinking / get_model_info の同期通信を行わない
    """
    # 1. 非対応モデル -> auto リセット + 警告
    ctrl_unsupported = GemioController(
        AppConfig(project_path=tmp_path, initial_model="neon", thinking_level="high"),
        client_factory=FakeLLMClient.make_factory(thinking_models=[]),
    )
    assert ctrl_unsupported.thinking_level == "auto"
    assert ctrl_unsupported.chat_agent.thinking_level == "auto"
    assert any("Thinking 非対応" in w for w in ctrl_unsupported.startup_warnings)

    # 2. 対応モデル -> 維持
    ctrl_supported = GemioController(
        AppConfig(
            project_path=tmp_path,
            initial_model="carbon",
            thinking_level="high",
        ),
        client_factory=FakeLLMClient.make_factory(
            thinking_models=["gemini-4-carbon"]
        ),
    )
    assert ctrl_supported.thinking_level == "high"
    assert ctrl_supported.chat_agent.thinking_level == "high"
    assert not any("Thinking 非対応" in w for w in ctrl_supported.startup_warnings)

    # 3. auto 時は不要な同期通信を行わない
    supports_calls: list[str | None] = []
    info_calls: list[str | None] = []
    orig_supports = FakeLLMClient.supports_thinking
    orig_info = FakeLLMClient.get_model_info

    def _spy_supports(self, model=None):
        supports_calls.append(model)
        return orig_supports(self, model)

    def _spy_info(self, model=None, *, force_refresh=False):
        info_calls.append(model)
        return orig_info(self, model, force_refresh=force_refresh)

    with patch.object(FakeLLMClient, "supports_thinking", _spy_supports), \
         patch.object(FakeLLMClient, "get_model_info", _spy_info):
        ctrl_auto = GemioController(
            AppConfig(project_path=tmp_path),
            client_factory=FakeLLMClient.make_factory(),
        )

    assert ctrl_auto.thinking_level == "auto"
    assert supports_calls == []
    assert info_calls == []


def test_controller_set_thinking_level_case_b(tmp_path):
    """
    ケース B: 対話中の思考深度変更
    1. Gemini 非対応モデルで auto 以外を指定 -> auto 維持 + 警告返却
    2. 不正値・Gemini の none / max は ValueError
    3. 対応モデルでは適用され ChatAgent へ伝播（同一値は changed=False）
    4. OpenAI は supports_thinking()==False でも設定・反映される
    """
    ctrl = GemioController(
        AppConfig(project_path=tmp_path),
        client_factory=FakeLLMClient.make_factory(thinking_models=[]),
    )
    assert ctrl.thinking_level == "auto"

    level, changed, warning = ctrl.set_thinking_level("high")
    assert level == "auto"
    assert changed is False
    assert warning is not None and "Thinking 非対応" in warning
    assert ctrl.thinking_level == "auto"
    assert ctrl.chat_agent.thinking_level == "auto"

    for bad in ("turbo", "1024", "none", "max", ""):
        with pytest.raises(ValueError):
            ctrl.set_thinking_level(bad)

    # 3. 対応モデル
    ctrl_ok = GemioController(
        AppConfig(project_path=tmp_path, initial_model="carbon"),
        client_factory=FakeLLMClient.make_factory(
            thinking_models=["gemini-4-carbon"]
        ),
    )
    assert ctrl_ok.set_thinking_level("  HIGH  ") == ("high", True, None)
    assert ctrl_ok.thinking_level == "high"
    assert ctrl_ok.chat_agent.thinking_level == "high"
    assert ctrl_ok.set_thinking_level("high") == ("high", False, None)

    # 4. OpenAI は supports_thinking() が False でも設定できる
    ctrl_openai = GemioController(
        AppConfig(project_path=tmp_path, provider="openai", initial_model="gpt-4o"),
        client_factory=FakeLLMClient.make_factory(provider="openai"),
    )
    assert ctrl_openai.ai_client.supports_thinking() is False
    assert ctrl_openai.set_thinking_level("none") == ("none", True, None)
    assert ctrl_openai.thinking_level == "none"
    assert ctrl_openai.chat_agent.thinking_level == "none"


def test_controller_model_switch_resets_thinking_level_case_c(tmp_path):
    """
    ケース C: モデル切替時の自動リセット
    1. 対応モデルへの切替では維持（reset=False）
    2. Gemini 非対応モデルへの切替では auto へ自動リセット（reset=True）
    3. 既存 set_model() も str を返しつつ内部でリセットが機能する
    4. OpenAI ではモデル切替後も設定値が維持される
    """
    ctrl = GemioController(
        AppConfig(
            project_path=tmp_path,
            initial_model="carbon",
            thinking_level="high",
        ),
        client_factory=FakeLLMClient.make_factory(
            thinking_models=["gemini-4-carbon", "gemini-4-neon"]
        ),
    )
    assert ctrl.thinking_level == "high"

    # 1. 対応モデルへの切替 -> 維持
    new_model, reset = ctrl.set_model_and_sync_thinking("neon")
    assert new_model == "gemini-4-neon"
    assert reset is False
    assert ctrl.thinking_level == "high"

    # 2. 非対応モデルへの切替 -> auto リセット
    new_model2, reset2 = ctrl.set_model_and_sync_thinking("3.8")
    assert new_model2 == "gemini-3.8-flash"
    assert reset2 is True
    assert ctrl.thinking_level == "auto"
    assert ctrl.chat_agent.thinking_level == "auto"

    # 3. 既存 set_model() の後方互換（str 返却）とリセット動作
    assert ctrl.set_model_and_sync_thinking("carbon") == ("gemini-4-carbon", False)
    assert ctrl.set_thinking_level("low") == ("low", True, None)
    assert ctrl.set_model("3.8") == "gemini-3.8-flash"
    assert ctrl.thinking_level == "auto"

    # 4. OpenAI では維持される
    ctrl_openai = GemioController(
        AppConfig(
            project_path=tmp_path,
            provider="openai",
            initial_model="gpt-4o",
            thinking_level="max",
        ),
        client_factory=FakeLLMClient.make_factory(provider="openai"),
    )
    assert ctrl_openai.thinking_level == "max"
    assert ctrl_openai.set_model_and_sync_thinking("gpt-4o-mini") == (
        "gpt-4o-mini",
        False,
    )
    assert ctrl_openai.thinking_level == "max"


def test_controller_snapshot_and_clear_session_keep_thinking_level(tmp_path):
    """get_snapshot().thinking_level に反映され、clear_session() 後も設定値が維持されること"""
    ctrl = GemioController(
        AppConfig(
            project_path=tmp_path,
            initial_model="carbon",
            thinking_level="medium",
        ),
        client_factory=FakeLLMClient.make_factory(
            thinking_models=["gemini-4-carbon"]
        ),
    )
    assert ctrl.get_snapshot().thinking_level == "medium"

    ctrl.clear_session()
    assert ctrl.thinking_level == "medium"
    assert ctrl.chat_agent.thinking_level == "medium"
    assert ctrl.get_snapshot().thinking_level == "medium"


# =========================================================================
# サンプリングパラメータ設定機能の App / Controller 層テスト
# =========================================================================

CONTROLLER_SAMPLING_PROFILES = """
default_profile = "local-coding"

[models."qwen2.5-coder:14b"]
temperature = 0.6
top_p = 0.95
top_k = 20
max_output_tokens = 8192

[models."other-model"]
temperature = 0.1
seed = 7

[profiles.local-coding]
provider = "openai"
base_url = "http://localhost:11434/v1"
model = "qwen2.5-coder:14b"
temperature = 1.0
presence_penalty = 0.4
"""


def test_controller_sampling_startup_apply_model_switch_and_clear(tmp_path):
    """
    1. 起動時のサンプリング自動適用（controller.sampling と chat_agent.sampling が一致）
    2. モデル切替時の自動追従:
       別モデルへ切り替えた際は旧プロファイル固有の上書きを引きずらず切替先モデルの
       [models."<new_model>"] のみ適用され、初期モデルへ戻すとプロファイル上書きを含めて再適用される
    3. /clear（clear_session()）実行後も現在のサンプリング設定が維持される
    """
    _write_profiles(tmp_path, CONTROLLER_SAMPLING_PROFILES)
    cfg = AppConfig.from_namespace(_ns(tmp_path), user_home_dir=tmp_path)
    assert cfg.provider == "openai"
    assert cfg.resolved_initial_model == "qwen2.5-coder:14b"

    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(provider="openai"),
    )

    # 1. 起動時: プロファイル上書き > モデル別設定 > 未指定 で解決され ChatAgent へ一致反映
    assert ctrl.sampling.temperature == 1.0
    assert ctrl.sampling.presence_penalty == 0.4
    assert ctrl.sampling.top_p == 0.95
    assert ctrl.sampling.top_k == 20
    assert ctrl.sampling.max_output_tokens == 8192
    assert ctrl.sampling.frequency_penalty is None
    assert ctrl.sampling.seed is None
    assert ctrl.chat_agent.sampling == ctrl.sampling

    # 2. 別モデルへ切り替え: 旧プロファイル固有の上書きを引きずらず切替先の [models."..."] のみ適用
    new_model, _ = ctrl.set_model_and_sync_thinking("other-model")
    assert new_model == "other-model"
    assert ctrl.sampling.temperature == 0.1
    assert ctrl.sampling.seed == 7
    assert ctrl.sampling.top_p is None
    assert ctrl.sampling.max_output_tokens is None
    assert ctrl.sampling.presence_penalty is None
    assert ctrl.chat_agent.sampling == ctrl.sampling

    # 2'. 初期モデルへ戻す: 再びプロファイル上書きを含めて適用される
    ctrl.set_model("qwen2.5-coder:14b")
    assert ctrl.sampling.temperature == 1.0
    assert ctrl.sampling.presence_penalty == 0.4
    assert ctrl.sampling.top_p == 0.95
    assert ctrl.sampling.top_k == 20
    assert ctrl.chat_agent.sampling == ctrl.sampling

    # 3. /clear 実行後も現在のサンプリング設定が維持される
    before = ctrl.sampling
    ctrl.clear_session()
    assert ctrl.sampling == before
    assert ctrl.chat_agent.sampling == before


# =========================================================================
# #028 Phase 2: マルチモーダル入力 App 制御層（添付管理・検証・ターン連携）
# =========================================================================


def _make_png_bytes(width: int = 16, height: int = 8) -> bytes:
    """最小構成の PNG バイト列（IHDR のみ）を生成します。"""
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr = (
        struct.pack(">I", len(ihdr_data))
        + b"IHDR"
        + ihdr_data
        + struct.pack(">I", 0)
    )
    return b"\x89PNG\r\n\x1a\n" + ihdr


def _make_gif_bytes(
    width: int = 8,
    height: int = 6,
    *,
    frames: int = 1,
) -> bytes:
    """最小構成の GIF バイト列（指定フレーム数）を生成します。"""
    header = b"GIF89a"
    lsd = struct.pack("<HHBBB", width, height, 0x00, 0, 0)
    image_block = b"\x2c" + b"\x00" * 9 + b"\x02" + b"\x00"
    return header + lsd + image_block * frames + b"\x3b"


def _make_pdf_bytes() -> bytes:
    return b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


def test_parse_slash_command_attach_variants():
    """/attach コマンドの全バリエーション（引数なし・クリア・クォート・Windows パス）が正しく解析されること"""
    assert parse_slash_command("/attach") == AttachCommand(action="open")
    assert parse_slash_command("  /attach  ") == AttachCommand(action="open")

    assert parse_slash_command("/attach --clear") == AttachCommand(action="clear")
    assert parse_slash_command("/attach -c") == AttachCommand(action="clear")

    assert parse_slash_command("/attach screen.png") == AttachCommand(
        action="add", target="screen.png"
    )
    assert parse_slash_command("/attach assets/shot.png") == AttachCommand(
        action="add", target="assets/shot.png"
    )

    # スペースを含むクォート付きパス（二重・単一クォート双方）
    assert parse_slash_command('/attach "my folder/screen shot.png"') == AttachCommand(
        action="add", target="my folder/screen shot.png"
    )
    assert parse_slash_command("/attach 'my folder/spec sheet.pdf'") == AttachCommand(
        action="add", target="my folder/spec sheet.pdf"
    )

    # Windows バックスラッシュを破壊しないこと（クォート有無双方）
    assert parse_slash_command(
        r'/attach "C:\Users\me\My Docs\screen.png"'
    ) == AttachCommand(action="add", target=r"C:\Users\me\My Docs\screen.png")
    assert parse_slash_command(
        r"/attach C:\Users\me\shot.png"
    ) == AttachCommand(action="add", target=r"C:\Users\me\shot.png")

    # クォートで囲まれた --clear はファイル名として扱う
    assert parse_slash_command('/attach "--clear"') == AttachCommand(
        action="add", target="--clear"
    )


def test_controller_stage_attachment_relative_outside_tilde_and_unstage(tmp_path):
    """
    添付ステージングの基本動作:
    1. プロジェクト内相対パス・プロジェクト外絶対パス・~ 展開パスをそれぞれ添付できること
    2. MediaAttachment に解像度等が反映され、local_path は解決済み実体パスが保持されること
    3. unstage_attachment / clear_staged_attachments / SessionSnapshot の件数・合計バイト数が正確なこと
    """
    proj = tmp_path / "proj"
    proj.mkdir()
    rel_file = proj / "assets" / "shot.png"
    rel_file.parent.mkdir(parents=True)
    rel_file.write_bytes(_make_png_bytes(32, 18))

    outside_file = tmp_path / "outside.png"
    outside_file.write_bytes(_make_png_bytes(10, 20))

    home_file = Path.home() / "tilde_pic.png"
    home_file.write_bytes(_make_png_bytes(7, 5))

    ctrl = GemioController(
        AppConfig(project_path=proj),
        client_factory=FakeLLMClient.make_factory(),
    )

    staged_rel, warnings_rel = ctrl.stage_attachment_from_path("assets/shot.png")
    assert warnings_rel == []
    assert isinstance(staged_rel, StagedAttachment)
    assert staged_rel.attachment_id
    assert staged_rel.media.mime_type == "image/png"
    assert staged_rel.media.display_name == "shot.png"
    assert (staged_rel.media.width, staged_rel.media.height) == (32, 18)
    assert staged_rel.local_path == rel_file.resolve()

    staged_out, _ = ctrl.stage_attachment_from_path(str(outside_file))
    assert staged_out.media.display_name == "outside.png"
    assert (staged_out.media.width, staged_out.media.height) == (10, 20)
    assert staged_out.local_path == outside_file.resolve()

    staged_home, _ = ctrl.stage_attachment_from_path("~/tilde_pic.png")
    assert staged_home.media.display_name == "tilde_pic.png"
    assert (staged_home.media.width, staged_home.media.height) == (7, 5)
    assert staged_home.local_path == home_file.resolve()

    all_staged = ctrl.get_staged_attachments()
    assert len(all_staged) == 3
    expected_bytes = sum(s.media.size_bytes for s in all_staged)
    assert ctrl.staged_attachment_bytes == expected_bytes
    snap = ctrl.get_snapshot()
    assert snap.staged_attachment_count == 3
    assert snap.staged_attachment_bytes == expected_bytes

    # 個別解除
    assert ctrl.unstage_attachment(staged_out.attachment_id) is True
    assert ctrl.unstage_attachment(staged_out.attachment_id) is False
    assert [s.attachment_id for s in ctrl.get_staged_attachments()] == [
        staged_rel.attachment_id,
        staged_home.attachment_id,
    ]

    # 全解除
    assert ctrl.clear_staged_attachments() == 2
    assert ctrl.clear_staged_attachments() == 0
    assert ctrl.get_staged_attachments() == []
    assert ctrl.staged_attachment_bytes == 0
    assert ctrl.get_snapshot().staged_attachment_count == 0


def test_controller_stage_attachment_rejections_and_path_non_disclosure(tmp_path):
    """
    添付拒否ケース:
    1. 存在しないパス・ディレクトリを明確な ValueError で拒否すること
    2. 機密ファイル（.env）・機密ディレクトリ配下（.ssh, .aws）をプロジェクト内外問わずブロックすること
    3. いずれのエラーメッセージにもローカル絶対パスを含めないこと
    """
    proj = tmp_path / "proj"
    proj.mkdir()

    missing = proj / "missing.png"
    subdir = proj / "subdir"
    subdir.mkdir()

    env_file = proj / ".env"
    env_file.write_bytes(_make_png_bytes())
    ssh_file = proj / ".ssh" / "id_rsa"
    ssh_file.parent.mkdir(parents=True)
    ssh_file.write_bytes(_make_png_bytes())
    outside_aws = tmp_path / ".aws" / "credentials"
    outside_aws.parent.mkdir(parents=True)
    outside_aws.write_bytes(_make_png_bytes())

    ctrl = GemioController(
        AppConfig(project_path=proj),
        client_factory=FakeLLMClient.make_factory(),
    )

    with pytest.raises(ValueError) as exc_missing:
        ctrl.stage_attachment_from_path(str(missing))
    assert "存在しません" in str(exc_missing.value)
    assert str(missing) not in str(exc_missing.value)

    with pytest.raises(ValueError) as exc_dir:
        ctrl.stage_attachment_from_path(str(subdir))
    assert "通常ファイル" in str(exc_dir.value)
    assert str(subdir) not in str(exc_dir.value)

    for secret_path in (env_file, ssh_file, outside_aws):
        with pytest.raises(ValueError) as exc_secret:
            ctrl.stage_attachment_from_path(str(secret_path))
        message = str(exc_secret.value)
        assert "機密" in message
        assert str(secret_path) not in message
        assert str(secret_path.parent) not in message

    assert ctrl.get_staged_attachments() == []

    # ヘルパー判定
    assert ctrl.is_path_blocked_for_attachment(env_file) is True
    assert ctrl.is_path_blocked_for_attachment(ssh_file) is True
    assert ctrl.is_path_blocked_for_attachment(outside_aws) is True
    normal = proj / "normal.png"
    normal.write_bytes(_make_png_bytes())
    assert ctrl.is_path_blocked_for_attachment(normal) is False


def test_controller_stage_attachment_size_guards(tmp_path):
    """
    サイズ上限ガード:
    1. 15MB 超ファイルは stat() の事前確認で即座に拒否されること（絶対パス非露出）
    2. 履歴内添付＋既存ステージング＋新規添付の合計が 15MB を超える場合は
       AttachmentSizeLimitError（/compact または添付解除案内付き）を送出し、
       ステージングへ追加しないこと
    """
    from gemio.core.context import ChatTurn
    from gemio.core.exceptions import AttachmentSizeLimitError
    from gemio.core.llm_types import ChatMessage
    from gemio.core.media import MAX_REQUEST_ATTACHMENTS_BYTES, MAX_SINGLE_ATTACHMENT_BYTES

    proj = tmp_path / "proj"
    proj.mkdir()

    huge_file = proj / "huge.png"
    with open(huge_file, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.truncate(MAX_SINGLE_ATTACHMENT_BYTES + 1)

    ctrl = GemioController(
        AppConfig(project_path=proj),
        client_factory=FakeLLMClient.make_factory(),
    )

    with pytest.raises(ValueError) as exc_huge:
        ctrl.stage_attachment_from_path(str(huge_file))
    huge_msg = str(exc_huge.value)
    assert "上限" in huge_msg
    assert str(huge_file) not in huge_msg
    assert ctrl.get_staged_attachments() == []

    # 合計サイズガード（履歴＋既存ステージング＋新規）
    file_a = proj / "a.png"
    file_b = proj / "b.png"
    file_a.write_bytes(_make_png_bytes(4, 4))
    file_b.write_bytes(_make_png_bytes(5, 5))

    staged_a, _ = ctrl.stage_attachment_from_path("a.png")
    staged_bytes = ctrl.staged_attachment_bytes

    class _SizedDummyAttachment:
        def __init__(self, size_bytes: int) -> None:
            self.size_bytes = size_bytes

    b_size = len(file_b.read_bytes())
    dummy_size = MAX_REQUEST_ATTACHMENTS_BYTES - staged_bytes - b_size + 1
    ctrl.chat_session.history.append_turn(
        ChatTurn(
            turn_id="dummy_turn",
            user_prompt="dummy",
            contents=[
                ChatMessage(
                    role="user",
                    text="dummy",
                    attachments=(_SizedDummyAttachment(dummy_size),),
                )
            ],
        )
    )

    with pytest.raises(AttachmentSizeLimitError) as exc_total:
        ctrl.stage_attachment_from_path("b.png")
    total_msg = str(exc_total.value)
    assert "/compact" in total_msg
    assert "解除" in total_msg
    assert str(file_b) not in total_msg
    assert [s.attachment_id for s in ctrl.get_staged_attachments()] == [
        staged_a.attachment_id
    ]


def test_controller_stage_animated_gif_warning(tmp_path):
    """アニメーション GIF はステージングしつつ警告メッセージを返し、静止 GIF は警告なしであること"""
    proj = tmp_path / "proj"
    proj.mkdir()
    anim_file = proj / "anim.gif"
    anim_file.write_bytes(_make_gif_bytes(12, 10, frames=2))
    static_file = proj / "static.gif"
    static_file.write_bytes(_make_gif_bytes(12, 10, frames=1))

    ctrl = GemioController(
        AppConfig(project_path=proj),
        client_factory=FakeLLMClient.make_factory(),
    )

    staged_anim, warnings_anim = ctrl.stage_attachment_from_path("anim.gif")
    assert staged_anim.media.is_animated is True
    assert staged_anim.media.mime_type == "image/gif"
    assert (staged_anim.media.width, staged_anim.media.height) == (12, 10)
    assert len(warnings_anim) == 1
    assert "アニメーション GIF" in warnings_anim[0]
    assert "anim.gif" in warnings_anim[0]
    assert str(anim_file) not in warnings_anim[0]

    staged_static, warnings_static = ctrl.stage_attachment_from_path("static.gif")
    assert staged_static.media.is_animated is False
    assert warnings_static == []


def test_controller_run_chat_turn_with_attachment_only_and_core_path_isolation(tmp_path):
    """
    run_chat_turn() 連携（正常系）:
    1. 本文が空でもステージング添付があればターンを実行できること
    2. Core 層（FakeLLMClient のリクエスト）へ MediaAttachment のみが渡り、物理パスが渡らないこと
    3. 正常完了時にステージングがクリアされ、get_turn_attachments() から参照できること
    """
    from gemio.core.llm_types import LLMResponse

    proj = tmp_path / "proj"
    proj.mkdir()
    file_path = proj / "screen shot.png"
    file_path.write_bytes(_make_png_bytes(24, 16))

    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        responses=[LLMResponse(text="画像を確認しました。")],
    )
    ctrl = GemioController(AppConfig(project_path=proj), client_factory=factory)
    fake_client = created[0]

    staged, _ = ctrl.stage_attachment_from_path("screen shot.png")
    result = ctrl.run_chat_turn("")

    assert result.aborted is False
    assert result.response_text == "画像を確認しました。"
    assert len(fake_client.generate_calls) == 1

    sent_messages = fake_client.generate_calls[0].messages
    assert len(sent_messages) == 1
    user_msg = sent_messages[0]
    assert user_msg.role == "user"
    assert user_msg.text == ""
    assert len(user_msg.attachments) == 1
    sent_att = user_msg.attachments[0]
    assert sent_att.mime_type == "image/png"
    assert sent_att.display_name == "screen shot.png"
    assert sent_att.data == _make_png_bytes(24, 16)
    assert not hasattr(sent_att, "local_path")
    assert str(file_path) not in sent_att.display_name

    # ステージングはクリアされ、確定 turn_id へ紐づく
    assert ctrl.get_staged_attachments() == []
    assert ctrl.staged_attachment_bytes == 0
    assert ctrl.get_snapshot().staged_attachment_count == 0
    turn_attachments = ctrl.get_turn_attachments(result.turn.turn_id)
    assert len(turn_attachments) == 1
    assert turn_attachments[0].attachment_id == staged.attachment_id
    assert turn_attachments[0].local_path == file_path.resolve()


def test_controller_run_chat_turn_first_api_error_keeps_staged_attachments(tmp_path):
    """
    初回 API エラー中断（aborted=True かつ tool_call_count == 0）時は、
    ステージング済み添付をクリアせず維持し、ターン添付マップへも紐づけないこと
    """
    from gemio.core.llm_types import LLMResponse  # noqa: F401

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "shot.png").write_bytes(_make_png_bytes())

    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        responses=[RuntimeError("400 unsupported attachment")],
    )
    ctrl = GemioController(AppConfig(project_path=proj), client_factory=factory)
    staged, _ = ctrl.stage_attachment_from_path("shot.png")

    result = ctrl.run_chat_turn("この画像を説明して")

    assert result.aborted is True
    assert result.turn.tool_call_count == 0
    assert [s.attachment_id for s in ctrl.get_staged_attachments()] == [
        staged.attachment_id
    ]
    assert ctrl.get_turn_attachments(result.turn.turn_id) == []
    assert ctrl.get_snapshot().staged_attachment_count == 1


def test_controller_run_chat_turn_abort_after_tool_commits_staged_attachments(tmp_path):
    """
    初回リクエストがモデルに受理された後に途中中断した場合（tool_call_count > 0）は、
    ステージングをクリアし、確定 turn_id へ添付を紐づけること
    """
    from gemio.core.llm_types import LLMResponse, ToolCall

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "shot.png").write_bytes(_make_png_bytes())

    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(name="get_current_datetime", arguments={}, id="c1"),
                ]
            )
        ],
    )
    ctrl = GemioController(AppConfig(project_path=proj), client_factory=factory)
    staged, _ = ctrl.stage_attachment_from_path("shot.png")

    orig_execute = ctrl.tool_provider.execute

    def execute_and_cancel(name, args, executor=None):
        res = orig_execute(name, args, executor=executor)
        assert ctrl.cancel_active_execution() is True
        return res

    with patch.object(ctrl.project, "terminate_active_process"), patch.object(
        ctrl.tool_provider, "execute", side_effect=execute_and_cancel
    ):
        result = ctrl.run_chat_turn("日時を確認して")

    assert result.aborted is True
    assert result.turn.tool_call_count > 0
    assert ctrl.get_staged_attachments() == []
    turn_attachments = ctrl.get_turn_attachments(result.turn.turn_id)
    assert [s.attachment_id for s in turn_attachments] == [staged.attachment_id]


def test_controller_run_chat_turn_attachment_size_limit_error_keeps_staged(tmp_path):
    """
    run_chat_turn() で AttachmentSizeLimitError が送出された場合、
    API 呼び出しを行わず、ステージング済み添付を維持（復元）すること
    """
    from gemio.core.context import ChatTurn
    from gemio.core.exceptions import AttachmentSizeLimitError
    from gemio.core.llm_types import ChatMessage
    from gemio.core.media import MAX_REQUEST_ATTACHMENTS_BYTES

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "shot.png").write_bytes(_make_png_bytes())

    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        responses=[],
    )
    ctrl = GemioController(AppConfig(project_path=proj), client_factory=factory)
    staged, _ = ctrl.stage_attachment_from_path("shot.png")

    class _SizedDummyAttachment:
        def __init__(self, size_bytes: int) -> None:
            self.size_bytes = size_bytes

    dummy_size = MAX_REQUEST_ATTACHMENTS_BYTES - ctrl.staged_attachment_bytes + 1
    ctrl.chat_session.history.append_turn(
        ChatTurn(
            turn_id="dummy_turn",
            user_prompt="dummy",
            contents=[
                ChatMessage(
                    role="user",
                    text="dummy",
                    attachments=(_SizedDummyAttachment(dummy_size),),
                )
            ],
        )
    )

    with pytest.raises(AttachmentSizeLimitError) as exc_info:
        ctrl.run_chat_turn("送信テスト")
    assert "/compact" in str(exc_info.value)
    assert len(created[0].generate_calls) == 0
    assert [s.attachment_id for s in ctrl.get_staged_attachments()] == [
        staged.attachment_id
    ]
    assert ctrl.get_snapshot().staged_attachment_count == 1
    assert ctrl.is_busy is False


def test_controller_clear_rewind_compact_sync_attachment_maps(tmp_path):
    """
    1. clear_session(): ステージング済み添付とターン添付マップをクリアすること
    2. rewind_turns(): 巻き戻された turn_id のターン添付マップを除去すること
    3. compact_context(): 要約圧縮で履歴から削除された turn_id のエントリを除去すること
    """
    from gemio.core.llm_types import LLMResponse

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "shot.png").write_bytes(_make_png_bytes())

    # --- 1. clear_session ---
    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        responses=[LLMResponse(text="回答1")],
    )
    ctrl = GemioController(AppConfig(project_path=proj), client_factory=factory)
    ctrl.stage_attachment_from_path("shot.png")
    res1 = ctrl.run_chat_turn("質問1")
    assert len(ctrl.get_turn_attachments(res1.turn.turn_id)) == 1
    ctrl.stage_attachment_from_path("shot.png")
    assert ctrl.get_snapshot().staged_attachment_count == 1

    ctrl.clear_session()
    assert ctrl.get_staged_attachments() == []
    assert ctrl.get_turn_attachments(res1.turn.turn_id) == []
    assert ctrl.get_snapshot().staged_attachment_count == 0

    # --- 2. rewind_turns ---
    created_rw: list[FakeLLMClient] = []
    factory_rw = FakeLLMClient.make_factory(
        created_clients=created_rw,
        responses=[LLMResponse(text="A"), LLMResponse(text="B")],
    )
    ctrl_rw = GemioController(AppConfig(project_path=proj), client_factory=factory_rw)
    ctrl_rw.stage_attachment_from_path("shot.png")
    rw_t1 = ctrl_rw.run_chat_turn("1回目")
    ctrl_rw.stage_attachment_from_path("shot.png")
    rw_t2 = ctrl_rw.run_chat_turn("2回目")
    assert len(ctrl_rw.get_turn_attachments(rw_t1.turn.turn_id)) == 1
    assert len(ctrl_rw.get_turn_attachments(rw_t2.turn.turn_id)) == 1

    removed = ctrl_rw.rewind_turns(1)
    assert [t.turn_id for t in removed] == [rw_t2.turn.turn_id]
    assert ctrl_rw.get_turn_attachments(rw_t2.turn.turn_id) == []
    assert len(ctrl_rw.get_turn_attachments(rw_t1.turn.turn_id)) == 1

    # --- 3. compact_context ---
    created_cp: list[FakeLLMClient] = []
    factory_cp = FakeLLMClient.make_factory(
        created_clients=created_cp,
        responses=[
            LLMResponse(text="C1"),
            LLMResponse(text="C2"),
            LLMResponse(text="C3"),
            LLMResponse(text="1. **目的・背景**: 要約"),
        ],
    )
    ctrl_cp = GemioController(AppConfig(project_path=proj), client_factory=factory_cp)
    turn_ids: list[str] = []
    for idx in range(3):
        ctrl_cp.stage_attachment_from_path("shot.png")
        res = ctrl_cp.run_chat_turn(f"質問{idx + 1}")
        turn_ids.append(res.turn.turn_id)

    for tid in turn_ids:
        assert len(ctrl_cp.get_turn_attachments(tid)) == 1

    comp_res = ctrl_cp.compact_context(keep_recent_turns=1)
    assert comp_res.compacted is True
    assert ctrl_cp.get_turn_attachments(turn_ids[0]) == []
    assert ctrl_cp.get_turn_attachments(turn_ids[1]) == []
    assert len(ctrl_cp.get_turn_attachments(turn_ids[2])) == 1


def test_controller_attachment_picker_helpers_filtering_and_metadata(tmp_path):
    """
    ファイルピッカー向け App 層ヘルパー:
    1. list_attachment_directory() がサブディレクトリ＋対応拡張子ファイルのみを返し、
       機密ディレクトリ・機密ファイル・プロジェクト内 IGNORED_DIRS を非表示にすること
    2. 機密ディレクトリ自身の一覧は拒否すること
    3. inspect_attachment_file_metadata() がヘッダーのみからサイズ・解像度・アニメーション判定を返すこと
    """
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "sub").mkdir()
    (proj / "sub" / "nested.pdf").write_bytes(_make_pdf_bytes())
    (proj / ".git").mkdir()
    (proj / ".git" / "config.png").write_bytes(_make_png_bytes())
    (proj / "node_modules").mkdir()
    (proj / "node_modules" / "pkg.png").write_bytes(_make_png_bytes())
    (proj / ".ssh").mkdir()
    (proj / ".ssh" / "id_rsa").write_bytes(_make_png_bytes())
    (proj / ".env").write_bytes(_make_png_bytes())

    png_file = proj / "a.png"
    png_file.write_bytes(_make_png_bytes(40, 30))
    (proj / "notes.txt").write_text("not supported", encoding="utf-8")
    anim_gif = proj / "anim.gif"
    anim_gif.write_bytes(_make_gif_bytes(9, 7, frames=2))
    static_gif = proj / "static.gif"
    static_gif.write_bytes(_make_gif_bytes(9, 7, frames=1))

    ctrl = GemioController(
        AppConfig(project_path=proj),
        client_factory=FakeLLMClient.make_factory(),
    )

    listing = ctrl.list_attachment_directory()
    assert listing.directory == proj.resolve()
    names = [e.name for e in listing.entries]
    assert names[0] == "sub"
    assert set(names) == {"sub", "a.png", "anim.gif", "static.gif"}
    assert ".git" not in names
    assert "node_modules" not in names
    assert ".ssh" not in names
    assert ".env" not in names
    assert "notes.txt" not in names

    by_name = {e.name: e for e in listing.entries}
    assert by_name["sub"].is_dir is True
    assert by_name["sub"].size_bytes is None
    assert by_name["a.png"].is_dir is False
    assert by_name["a.png"].mime_type == "image/png"
    assert by_name["a.png"].size_bytes == png_file.stat().st_size
    assert by_name["sub"].path.is_absolute()

    sub_listing = ctrl.list_attachment_directory(proj / "sub")
    assert [e.name for e in sub_listing.entries] == ["nested.pdf"]
    assert sub_listing.entries[0].mime_type == "application/pdf"

    with pytest.raises(ValueError):
        ctrl.list_attachment_directory(proj / ".ssh")

    meta_png = ctrl.inspect_attachment_file_metadata(png_file)
    assert meta_png.name == "a.png"
    assert meta_png.size_bytes == png_file.stat().st_size
    assert meta_png.extension_mime_type == "image/png"
    assert meta_png.detected_mime_type == "image/png"
    assert (meta_png.width, meta_png.height) == (40, 30)
    assert meta_png.is_animated is False

    meta_anim = ctrl.inspect_attachment_file_metadata(anim_gif)
    assert meta_anim.detected_mime_type == "image/gif"
    assert meta_anim.is_animated is True
    meta_static = ctrl.inspect_attachment_file_metadata(static_gif)
    assert meta_static.is_animated is False

    with pytest.raises(ValueError) as exc_secret_meta:
        ctrl.inspect_attachment_file_metadata(proj / ".env")
    assert str(proj / ".env") not in str(exc_secret_meta.value)


def test_public_api_exports_attach_command_and_staged_attachment():
    """gemio および gemio.app の公開APIから AttachCommand / StagedAttachment 等が参照できること"""
    import gemio
    import gemio.app
    from gemio.app.commands import AttachCommand as CommandsAttachCommand
    from gemio.app.state import StagedAttachment as StateStagedAttachment

    assert gemio.app.AttachCommand is CommandsAttachCommand
    assert gemio.app.StagedAttachment is StateStagedAttachment
    assert gemio.AttachCommand is CommandsAttachCommand
    assert gemio.StagedAttachment is StateStagedAttachment
    for name in (
        "AttachCommand",
        "StagedAttachment",
        "AttachmentDirectoryEntry",
        "AttachmentDirectoryListing",
        "AttachmentFileMetadata",
    ):
        assert name in gemio.app.__all__
        assert name in gemio.__all__


# =========================================================================
# #029 MCP クライアント MVP - AppConfig / GemioController 統合テスト
# =========================================================================


class _FakeMcpSession(McpSessionClient):
    """実プロセスを起動しないテスト用の MCP セッション実装。"""

    def __init__(
        self,
        config: McpServerConfig,
        env: dict[str, str],
        *,
        descriptors: list[McpToolDescriptor] | None = None,
        connect_error: Exception | None = None,
        list_tools_error: Exception | None = None,
    ) -> None:
        self.config = config
        self.env = dict(env)
        self.descriptors = list(descriptors or [])
        self.connect_error = connect_error
        self.list_tools_error = list_tools_error
        self.connect_calls = 0
        self.list_tools_calls = 0
        self.close_calls = 0
        self.created_thread_id = threading.get_ident()

    def connect(self) -> None:
        self.connect_calls += 1
        if self.connect_error is not None:
            raise self.connect_error

    def list_tools(self) -> list[McpToolDescriptor]:
        self.list_tools_calls += 1
        if self.list_tools_error is not None:
            raise self.list_tools_error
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


def _write_mcp_config(home_dir: Path, content: str) -> Path:
    gemio_dir = home_dir / ".gemio"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    path = gemio_dir / "mcp.toml"
    path.write_text(content, encoding="utf-8")
    return path


_VALID_MCP_TOML = """\
[servers.demo]
command = "uvx"
args = ["mcp-demo"]
required_secrets = ["MCP_DEMO_KEY"]
"""


def test_app_config_mcp_loading_no_mcp_explicit_path_and_errors(tmp_path):
    """
    1. 既定 `~/.gemio/mcp.toml` の読込結果が AppConfig へ反映されること
    2. `--no-mcp` 指定時は壊れた mcp.toml があっても読み込まず無効化されること
    3. `--mcp-config PATH` 明示指定（引数・DI 双方）が優先されること
    4. 空白のみの指定・存在しない明示パス・不正 TOML は AppStartupError となること
    """
    home = tmp_path / "home"
    mcp_path = _write_mcp_config(home, _VALID_MCP_TOML)

    # 1. 既定パスの読込
    cfg = AppConfig.from_namespace(
        _ns(tmp_path, no_mcp=False, mcp_config=None),
        user_home_dir=home,
    )
    assert cfg.mcp_enabled is True
    assert cfg.mcp_config_path == mcp_path
    assert len(cfg.mcp_servers) == 1
    demo = cfg.mcp_servers[0]
    assert demo.name == "demo"
    assert demo.command == "uvx"
    assert demo.args == ("mcp-demo",)
    assert demo.required_secrets == ("MCP_DEMO_KEY",)
    assert demo.approval == ApprovalRequirement.HIGH_RISK

    # 2. --no-mcp は壊れた mcp.toml を無視して読み込まない
    broken_home = tmp_path / "broken_home"
    _write_mcp_config(broken_home, "this is not toml [[[")
    cfg_no_mcp = AppConfig.from_namespace(
        _ns(tmp_path, no_mcp=True, mcp_config=None),
        user_home_dir=broken_home,
    )
    assert cfg_no_mcp.mcp_enabled is False
    assert cfg_no_mcp.mcp_config_path is None
    assert cfg_no_mcp.mcp_servers == ()

    # 壊れた既定 mcp.toml は --no-mcp なしでは AppStartupError
    with pytest.raises(AppStartupError) as exc_broken:
        AppConfig.from_namespace(
            _ns(tmp_path, no_mcp=False, mcp_config=None),
            user_home_dir=broken_home,
        )
    assert "mcp.toml" in str(exc_broken.value)

    # 3. --mcp-config 明示指定
    custom_path = tmp_path / "custom_mcp.toml"
    custom_path.write_text(
        '[servers.custom]\ncommand = "npx"\nargs = ["-y", "custom-mcp"]\n',
        encoding="utf-8",
    )
    cfg_custom = AppConfig.from_namespace(
        _ns(tmp_path, no_mcp=False, mcp_config=str(custom_path)),
        user_home_dir=home,
    )
    assert cfg_custom.mcp_config_path == custom_path
    assert [s.name for s in cfg_custom.mcp_servers] == ["custom"]

    # DI 引数 mcp_config_path は args.mcp_config より優先される
    cfg_di = AppConfig.from_namespace(
        _ns(tmp_path, no_mcp=False, mcp_config=str(tmp_path / "ignored.toml")),
        user_home_dir=home,
        mcp_config_path=custom_path,
    )
    assert cfg_di.mcp_config_path == custom_path
    assert [s.name for s in cfg_di.mcp_servers] == ["custom"]

    # 4. 空白のみ・存在しない明示パスは AppStartupError
    with pytest.raises(AppStartupError):
        AppConfig.from_namespace(
            _ns(tmp_path, no_mcp=False, mcp_config="   "),
            user_home_dir=home,
        )
    with pytest.raises(AppStartupError):
        AppConfig.from_namespace(
            _ns(tmp_path, no_mcp=False, mcp_config=str(tmp_path / "missing.toml")),
            user_home_dir=home,
        )


def test_controller_mcp_auto_connect_registers_toolset_and_status(tmp_path):
    """起動時自動接続・Toolset 登録・list_mcp_servers / list_toolsets_status の MCP 拡張を検証"""
    created: list[_FakeMcpSession] = []

    def factory(cfg: McpServerConfig, env: dict[str, str]) -> _FakeMcpSession:
        session = _FakeMcpSession(
            cfg,
            env,
            descriptors=[_mcp_descriptor("ping", "ping tool")],
        )
        created.append(session)
        return session

    cfg = AppConfig(
        project_path=tmp_path,
        mcp_servers=(
            McpServerConfig(
                name="demo",
                command="uvx",
                args=("mcp-demo",),
                approval=ApprovalRequirement.HIGH_RISK,
            ),
        ),
    )
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(),
        mcp_session_factory=factory,
    )
    try:
        assert ctrl.mcp_manager is not None
        assert len(created) == 1
        assert created[0].connect_calls == 1

        ts = ctrl.tool_registry.get_toolset("mcp:demo")
        assert ts is not None
        assert ts.enabled is True
        assert ts.trust_origin == "mcp"
        assert [spec.name for spec in ts.tools] == ["mcp__demo__ping"]

        servers = ctrl.list_mcp_servers()
        assert len(servers) == 1
        status = servers[0]
        assert status["server_name"] == "demo"
        assert status["toolset_name"] == "mcp:demo"
        assert status["configured_enabled"] is True
        assert status["state"] == "connected"
        assert status["tool_count"] == 1
        assert status["error_message"] == ""
        assert status["missing_secrets"] == []
        assert status["host_side_process"] is True

        statuses = {item["name"]: item for item in ctrl.list_toolsets_status()}
        mcp_item = statuses["mcp:demo"]
        assert mcp_item["is_mcp"] is True
        assert mcp_item["mcp_server_name"] == "demo"
        assert mcp_item["mcp_state"] == "connected"
        assert mcp_item["mcp_error"] == ""
        assert mcp_item["host_side_process"] is True
        assert mcp_item["dev_mode"] is False
        assert mcp_item["primary_approval"] == "high_risk"
        assert mcp_item["trust_origin"] == "mcp"

        non_mcp = next(
            item for item in statuses.values() if item["trust_origin"] != "mcp"
        )
        assert non_mcp["is_mcp"] is False
    finally:
        ctrl.close()
    assert created[0].close_calls >= 1


def test_controller_mcp_connection_failure_is_non_fatal_and_redacts_path(tmp_path):
    """接続失敗は起動を妨げず、startup_warnings と状態へ物理パス秘匿済みの理由を記録する"""
    secret_physical_path = "/home/secret_user/work/mcp-server"

    def factory(cfg: McpServerConfig, env: dict[str, str]) -> _FakeMcpSession:
        return _FakeMcpSession(
            cfg,
            env,
            connect_error=RuntimeError(
                f"spawn failed: command not found at {secret_physical_path}/uvx"
            ),
        )

    cfg = AppConfig(
        project_path=tmp_path,
        mcp_servers=(McpServerConfig(name="bad", command="uvx"),),
    )
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(),
        mcp_session_factory=factory,
    )
    try:
        ts = ctrl.tool_registry.get_toolset("mcp:bad")
        assert ts is not None
        assert ts.enabled is False

        servers = ctrl.list_mcp_servers()
        assert len(servers) == 1
        assert servers[0]["state"] == "failed"
        assert secret_physical_path not in servers[0]["error_message"]
        assert "(物理パス省略)" in servers[0]["error_message"]

        warnings_text = "\n".join(ctrl.startup_warnings)
        assert "MCP" in warnings_text
        assert "bad" in warnings_text
        assert secret_physical_path not in warnings_text
        assert "(物理パス省略)" in warnings_text

        statuses = {item["name"]: item for item in ctrl.list_toolsets_status()}
        mcp_item = statuses["mcp:bad"]
        assert mcp_item["is_mcp"] is True
        assert mcp_item["mcp_state"] == "failed"
        assert mcp_item["primary_approval"] == "high_risk"
        assert secret_physical_path not in mcp_item["mcp_error"]
    finally:
        ctrl.close()


def test_controller_mcp_missing_secrets_reconnect_and_set_enabled(tmp_path, monkeypatch):
    """
    1. required_secrets 未設定時は disconnected ＋警告記録となり、未接続 MCP の
       set_toolset_enabled(..., True) は False を返して enabled=False のままであること
    2. set_tool_secret() 後の reconnect_mcp_server() で接続成功し ToolRegistry が更新されること
    3. シークレット値が警告・状態一覧へ露出しないこと
    """
    monkeypatch.delenv("MCP_DEMO_KEY", raising=False)
    created: list[_FakeMcpSession] = []

    def factory(cfg: McpServerConfig, env: dict[str, str]) -> _FakeMcpSession:
        session = _FakeMcpSession(
            cfg,
            env,
            descriptors=[_mcp_descriptor("ping", "ping tool")],
        )
        created.append(session)
        return session

    cfg = AppConfig(
        project_path=tmp_path,
        mcp_servers=(
            McpServerConfig(
                name="sec",
                command="uvx",
                required_secrets=("MCP_DEMO_KEY",),
            ),
        ),
    )
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(),
        mcp_session_factory=factory,
    )
    try:
        assert created == []
        ts = ctrl.tool_registry.get_toolset("mcp:sec")
        assert ts is not None
        assert ts.enabled is False

        servers = ctrl.list_mcp_servers()
        assert servers[0]["state"] == "disconnected"
        assert servers[0]["missing_secrets"] == ["MCP_DEMO_KEY"]
        assert "必須シークレット" in servers[0]["error_message"]
        assert any("MCP" in w and "sec" in w for w in ctrl.startup_warnings)

        statuses = {item["name"]: item for item in ctrl.list_toolsets_status()}
        mcp_item = statuses["mcp:sec"]
        assert mcp_item["primary_approval"] == "high_risk"
        assert mcp_item["mcp_state"] == "disconnected"
        assert mcp_item["missing_secrets"] == ["MCP_DEMO_KEY"]
        assert "必須シークレット" in mcp_item["mcp_error"]

        # 未接続 MCP への enabled=True は拒否され enabled は False のまま
        assert ctrl.set_toolset_enabled("mcp:sec", True) is False
        assert ts.enabled is False

        # シークレット設定後の再接続で接続成功・レジストリ更新
        dummy_secret = "DUMMY_MCP_KEY_VALUE_SHOULD_NOT_LEAK"
        ctrl.set_tool_secret("MCP_DEMO_KEY", dummy_secret)
        status = ctrl.reconnect_mcp_server("sec")
        assert isinstance(status, McpServerStatus)
        assert status.state == "connected"
        assert status.tool_count == 1
        assert status.toolset_name == "mcp:sec"
        assert len(created) == 1
        assert created[0].env["MCP_DEMO_KEY"] == dummy_secret

        updated_ts = ctrl.tool_registry.get_toolset("mcp:sec")
        assert updated_ts is not None
        assert updated_ts.enabled is True
        assert [spec.name for spec in updated_ts.tools] == ["mcp__sec__ping"]

        assert dummy_secret not in "\n".join(ctrl.startup_warnings)
        assert dummy_secret not in str(ctrl.list_mcp_servers())
        assert dummy_secret not in str(ctrl.list_toolsets_status())

        # 接続済み MCP は ON/OFF 切替可能
        assert ctrl.set_toolset_enabled("mcp:sec", False) is True
        assert updated_ts.enabled is False
        assert ctrl.set_toolset_enabled("mcp:sec", True) is True
        assert updated_ts.enabled is True
    finally:
        ctrl.close()
    assert created[0].close_calls >= 1


def test_controller_mcp_dev_mode_host_process_warning_and_uninitialized_manager(
    tmp_path,
):
    """
    1. --dev モードで有効な MCP サーバーがある場合、ホスト側プロセス実行の警告が記録され、
       list_toolsets_status の dev_mode が True となること
    2. MCP 未設定コントローラでは list_mcp_servers() が空、reconnect_mcp_server() が ValueError となること
    """

    def factory(cfg: McpServerConfig, env: dict[str, str]) -> _FakeMcpSession:
        return _FakeMcpSession(cfg, env, descriptors=[_mcp_descriptor("ping")])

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
        try:
            expected_warning = (
                "開発者モード（--dev）で起動していますが、MCP サーバーはコンテナ外の"
                "ホスト側プロセスとして実行されます（無効化する場合は --no-mcp を"
                "指定してください）。"
            )
            assert expected_warning in ctrl.startup_warnings

            statuses = {item["name"]: item for item in ctrl.list_toolsets_status()}
            mcp_item = statuses["mcp:demo"]
            assert mcp_item["dev_mode"] is True
            assert mcp_item["host_side_process"] is True
        finally:
            ctrl.close()

    plain_ctrl = GemioController(
        AppConfig(project_path=tmp_path),
        client_factory=FakeLLMClient.make_factory(),
    )
    try:
        assert plain_ctrl.list_mcp_servers() == []
        with pytest.raises(ValueError):
            plain_ctrl.reconnect_mcp_server("demo")
    finally:
        plain_ctrl.close()


def test_controller_mcp_close_closes_all_sessions(tmp_path):
    """controller.close() で全 MCP セッションの close() が確実に呼ばれること"""
    created: list[_FakeMcpSession] = []

    def factory(cfg: McpServerConfig, env: dict[str, str]) -> _FakeMcpSession:
        session = _FakeMcpSession(
            cfg,
            env,
            descriptors=[_mcp_descriptor(f"ping_{cfg.name}")],
        )
        created.append(session)
        return session

    cfg = AppConfig(
        project_path=tmp_path,
        mcp_servers=(
            McpServerConfig(name="alpha", command="uvx"),
            McpServerConfig(name="beta", command="uvx"),
        ),
    )
    ctrl = GemioController(
        cfg,
        client_factory=FakeLLMClient.make_factory(),
        mcp_session_factory=factory,
    )
    assert len(created) == 2
    assert all(session.close_calls == 0 for session in created)

    ctrl.close()
    assert all(session.close_calls >= 1 for session in created)

    # 冪等性: 再度 close() しても例外を出さない
    ctrl.close()
