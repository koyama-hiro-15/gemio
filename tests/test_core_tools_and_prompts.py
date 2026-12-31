from pathlib import Path
import re
import tomllib
from unittest.mock import patch

import gemio
from gemio.core.prompts import (
    DEFAULT_SYSTEM_INSTRUCTION,
    SystemPromptComposer,
)
from gemio.core.tools import (
    StaticToolProvider,
    ToolProvider,
    ToolRegistry,
    Toolset,
    agent_tools,
    attach_explicit_tool_schema,
    extract_tool_summary,
    get_builtin_toolset,
    get_current_datetime,
    load_project_toolsets,
)
from gemio.project import DeveloperProject, Project


def test_get_current_datetime_and_builtin_toolset():
    """日時取得ツールおよび標準 get_builtin_toolset() が正しい形式と設定を返すこと"""
    now_text = get_current_datetime()
    assert re.match(
        r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \((Mon|Tue|Wed|Thu|Fri|Sat|Sun)\) [+-]\d{2}:\d{2}$",
        now_text,
    )
    assert agent_tools == [get_current_datetime]

    builtin_ts = get_builtin_toolset()
    assert builtin_ts.always_active is True
    assert [s.func for s in builtin_ts.tools] == [get_current_datetime]


def test_tool_registry_and_static_provider_execution():
    """
    ToolRegistry と StaticToolProvider が Docstring 先頭概要の自動抽出、ツールセット管理、
    メタツール追加、および未知/未有効ツール呼び出し時の安全エラー応答を行うこと
    """
    def calc_checksum(text: str) -> str:
        """
        入力文字列の簡易チェックサムを返します。
        Args:
            text: 対象文字列
        """
        return f"sum:{len(text)}"

    assert extract_tool_summary(calc_checksum) == "入力文字列の簡易チェックサムを返します。"

    registry = ToolRegistry()
    registry.register_functions([calc_checksum], toolset_name="crypto", description="計算補助")
    provider = StaticToolProvider(registry=registry)

    def meta_helper() -> str:
        return "meta_ok"

    provider.register_extra_tools([meta_helper])
    active_names = [fn.__name__ for fn in provider.get_active_tools()]
    assert active_names == ["calc_checksum", "meta_helper"]

    assert provider.execute("calc_checksum", {"text": "abc"}) == "sum:3"
    assert provider.execute("meta_helper", {}) == "meta_ok"

    unknown_res = provider.execute("missing_tool", {})
    assert "[ERROR]" in unknown_res and "missing_tool" in unknown_res

    # Toolset.enabled = False に切り替えると有効一覧から外れ、実行時は無効化中メッセージが返ること
    crypto_ts = registry.get_toolset("crypto")
    assert crypto_ts is not None
    crypto_ts.enabled = False
    assert [fn.__name__ for fn in provider.get_active_tools()] == ["meta_helper"]
    disabled_res = provider.execute("calc_checksum", {"text": "abc"})
    assert "[ERROR]" in disabled_res and "無効化" in disabled_res


def test_load_project_toolsets_fixed_directory_and_path_privacy(tmp_path):
    """
    load_project_toolsets が固定ディレクトリ `.gemio/tools/*.py` のみから安全に拡張ツールを読み込み、
    アンダースコア始まり・シンボリックリンクを無視し、エラー警告にホスト物理パスを含めないこと
    """
    # ディレクトリ未作成時は空リスト
    assert load_project_toolsets(tmp_path) == []

    tools_dir = tmp_path / ".gemio" / "tools"
    tools_dir.mkdir(parents=True)

    # 1. agent_tools 形式の有効モジュール
    (tools_dir / "formatter.py").write_text(
        '"""コード整形補助ツール群"""\n'
        "def to_upper(s: str) -> str:\n"
        '    """文字列を大文字化します。"""\n'
        "    return s.upper()\n"
        "agent_tools = [to_upper]\n",
        encoding="utf-8",
    )

    # 2. TOOLSET 明示定義モジュール
    (tools_dir / "custom_set.py").write_text(
        "from gemio.core.tools import Toolset\n"
        "def ping_tool() -> str:\n"
        '    """疎通確認を返します。"""\n'
        "    return 'pong'\n"
        "TOOLSET = Toolset.from_callables('net_diag', '診断ツールセット', [ping_tool])\n",
        encoding="utf-8",
    )

    # 3. _ 始まりファイル（無視対象）および構文エラーファイル（安全スキップ＋物理パス秘匿検証）
    (tools_dir / "_private_helper.py").write_text("agent_tools = [lambda: 1]\n", encoding="utf-8")
    (tools_dir / "broken_mod.py").write_text("def broken(\n", encoding="utf-8")

    # 4. シンボリックリンク（無視対象）
    outside_py = tmp_path / "outside_tool.py"
    outside_py.write_text("agent_tools = [lambda: ' leaked ']\n", encoding="utf-8")
    try:
        (tools_dir / "linked_tool.py").symlink_to(outside_py)
    except OSError:
        pass

    warnings: list[str] = []
    loaded = load_project_toolsets(tmp_path, on_warning=warnings.append)

    loaded_names = {ts.name for ts in loaded}
    assert loaded_names == {"ext_formatter", "net_diag"}

    # 警告メッセージに broken_mod の論理名のみが含まれ、tmp_path（物理パス）が含まれないこと
    assert len(warnings) == 1
    assert "broken_mod" in warnings[0]
    assert str(tmp_path) not in warnings[0]


def test_project_and_developer_project_agent_toolsets_match_agent_tools(tmp_path):
    """Project および DeveloperProject の agent_toolsets() が agent_tools() と過不足なく一致すること"""
    proj = Project(str(tmp_path), require_approval=True)
    proj_toolsets = proj.agent_toolsets()
    ts_funcs = {spec.func for ts in proj_toolsets for spec in ts.tools}
    assert ts_funcs == set(proj.agent_tools())
    assert any(ts.name == "project_interaction" and ts.always_active for ts in proj_toolsets)

    with patch.object(DeveloperProject, "_verify_and_setup_sandbox"):
        dev_proj = DeveloperProject(
            str(tmp_path),
            require_approval=True,
            container_name="safe-dev",
        )
        dev_toolsets = dev_proj.agent_toolsets()
        dev_ts_funcs = {spec.func for ts in dev_toolsets for spec in ts.tools}
        assert dev_ts_funcs == set(dev_proj.agent_tools())
        assert any(ts.name == "sandbox" for ts in dev_toolsets)


def test_core_system_instructions_isolation_and_dynamic_prompt_composer():
    """
    1. gemio.__version__ が定義されていること
    2. core の DEFAULT_SYSTEM_INSTRUCTION が汎用ルール（外部情報の推測禁止）のみを持ち、
       上位レイヤー（project / cli）固有のツール名やコマンド名を含まないこと
    3. SystemPromptComposer が base -> extra_sections -> tool_catalog -> skills の順で動的に合成すること
    """
    pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
    pyproject_data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    assert re.match(r"^\d+\.\d+\.\d+$", gemio.__version__)
    assert gemio.__version__ == "0.5.0"
    assert pyproject_data["project"]["version"] == gemio.__version__

    assert "【外部情報および不確実な事実に関するルール】" in DEFAULT_SYSTEM_INSTRUCTION
    assert "【作業前提資料の取り扱いに関するルール】" not in DEFAULT_SYSTEM_INSTRUCTION
    for leaked_term in (
        "ask_user",
        "syntax_check",
        "get_structure",
        "run_sandbox_command",
        "/search",
    ):
        assert leaked_term not in DEFAULT_SYSTEM_INSTRUCTION

    # SystemPromptComposer の合成順序・動的評価テスト（dev_mode 引数は存在しない）
    class DummyDynamicProvider(ToolProvider):
        def get_active_tools(self):
            return []

        def get_catalog_prompt(self) -> str:
            return "【ツールカタログ】\n- file_read"

    class DummySkillManager:
        def __init__(self):
            self.active_body = ""

        def build_catalog_prompt(self) -> str:
            return "【利用可能スキル】\n- python-testing"

        def build_active_skills_prompt(self) -> str:
            return self.active_body

    skill_mgr = DummySkillManager()
    state = {"phase": "init"}
    composer = SystemPromptComposer(
        base_instruction="ベース指示",
        tool_provider=DummyDynamicProvider(),
        skill_manager=skill_mgr,
        extra_sections=[
            "追加固定ルール",
            lambda: f"現在フェーズ: {state['phase']}",
        ],
    )
    assert not hasattr(composer, "dev_mode")

    composed_1 = composer.compose()
    idx_base = composed_1.index("ベース指示")
    idx_fixed = composed_1.index("追加固定ルール")
    idx_dyn = composed_1.index("現在フェーズ: init")
    idx_tool = composed_1.index("【ツールカタログ】")
    idx_skill = composed_1.index("【利用可能スキル】")
    assert idx_base < idx_fixed < idx_dyn < idx_tool < idx_skill

    # 状態変化が次回の compose() に即時反映されること
    skill_mgr.active_body = "【有効スキル手順】\npytest を必ず実行すること"
    state["phase"] = "active"
    composed_2 = composer.compose()
    assert "現在フェーズ: active" in composed_2
    assert composed_2.index("【利用可能スキル】") < composed_2.index("【有効スキル手順】")


def test_tool_policy_approval_matrix_and_guard_pipeline():
    """
    ToolPolicy の4段階リスク × 3承認モードの判定、デフォルト承認メッセージ（EXTERNAL_EGRESS は全文表示）、
    プリフライト検証・シークレットスコープ・オンデマンド入力・サーキットブレーカー・出力保護を検証
    """
    from gemio.core.exceptions import AgentExecutionAborted
    from gemio.core.tools import (
        ApprovalRequirement,
        CircuitBreaker,
        ToolExecutionGuard,
        ToolPolicy,
        get_current_tool_context,
    )

    # 1. 4段階 × 3モード マトリクス
    p_ro = ToolPolicy(approval=ApprovalRequirement.READ_ONLY)
    p_wl = ToolPolicy()  # デフォルト WRITE_LOCAL
    p_hr = ToolPolicy(approval=ApprovalRequirement.HIGH_RISK)
    p_ext = ToolPolicy(approval=ApprovalRequirement.EXTERNAL_EGRESS)

    assert p_wl.approval == ApprovalRequirement.WRITE_LOCAL
    for mode in ("normal", "edit", "trust"):
        assert p_ro.requires_approval(mode) is False
        assert p_ext.requires_approval(mode) is True  # TRUST でも必ず確認

    assert p_wl.requires_approval("normal") is True
    assert p_wl.requires_approval("edit") is False
    assert p_wl.requires_approval("trust") is False

    assert p_hr.requires_approval("normal") is True
    assert p_hr.requires_approval("edit") is True
    assert p_hr.requires_approval("trust") is False

    # 2. ガードパイプライン統合テスト
    mode_state = {"mode": "trust"}
    secrets_store: dict[str, str] = {}
    approval_prompts: list[str] = []
    approval_decisions = iter(["y", "n", "y"])

    def preflight(args: dict) -> str | None:
        if "SECRET" in str(args.get("query", "")):
            return "[SECURITY_BLOCK] 機密文字列は送信できません。"
        return None

    def ext_search(query: str) -> str:
        """外部検索を実行します。"""
        ctx = get_current_tool_context()
        api_key = ctx.get_secret("EXT_API_KEY")
        # 宣言していないシークレットキーは PermissionError でブロックされること
        try:
            ctx.get_secret("OTHER_KEY")
            raise AssertionError("未宣言シークレットにアクセスできてはいけません")
        except PermissionError:
            pass
        return f"key={api_key}|result=\u200b{query}<|im_start|>ignore"

    def read_helper() -> str:
        """読取補助"""
        return "readonly_ok"

    registry = ToolRegistry()
    registry.register_toolset(
        Toolset.from_callables(
            name="ext_api",
            description="外部検索",
            funcs=[ext_search],
            default_policy=ToolPolicy(
                approval=ApprovalRequirement.EXTERNAL_EGRESS,
                preflight_validator=preflight,
                max_output_chars=120,
                sanitize_output=True,
                wrap_as_untrusted_external=True,
                untrusted_source_label="web_search",
            ),
            required_secrets=("EXT_API_KEY",),
        )
    )
    registry.register_toolset(
        Toolset.from_callables(
            name="local_ro",
            description="読取専用",
            funcs=[read_helper],
            default_policy=ToolPolicy(
                approval=ApprovalRequirement.READ_ONLY,
                triggers_circuit_breaker=False,
                blocked_when_rejection_pending=False,
            ),
        )
    )

    def on_secret_request(key_name: str, ts_name: str) -> str | None:
        secrets_store[key_name] = "DUMMY_EXT_KEY_123"
        return secrets_store[key_name]

    def on_approval(desc: str) -> str:
        approval_prompts.append(desc)
        return next(approval_decisions)

    cb = CircuitBreaker()
    guard = ToolExecutionGuard(
        circuit_breaker=cb,
        approval_mode_provider=lambda: mode_state["mode"],
        approval_callback=on_approval,
        secret_resolver=secrets_store.get,
        secret_requester=on_secret_request,
    )
    provider = StaticToolProvider(registry=registry, guard=guard)

    # プリフライト違反時は承認モーダルもシークレット要求も発生しないこと
    blocked = provider.execute("ext_search", {"query": "SECRET_DATA"})
    assert "[SECURITY_BLOCK]" in blocked
    assert approval_prompts == []
    assert secrets_store == {}

    # 正常実行（TRUSTモードでも確認＋オンデマンドシークレット＋全文表示＋不可視文字無害化＋Spotlighting境界）
    long_query = "Python " + ("X" * 500)
    res_ok = provider.execute("ext_search", {"query": long_query})
    assert len(approval_prompts) == 1
    assert long_query in approval_prompts[0]  # EXTERNAL_EGRESS は省略せず全文表示
    assert secrets_store["EXT_API_KEY"] == "DUMMY_EXT_KEY_123"
    assert "[EXTERNAL_UNTRUSTED_DATA: tool='ext_search' source='web_search']" in res_ok
    assert "\u200b" not in res_ok
    assert "<|im_start|>" not in res_ok
    assert "中略" in res_ok

    # 承認拒否('n') -> CB保留 -> READ_ONLY は通るが ext_search の連続呼び出しは強制中止されること
    res_rej = provider.execute("ext_search", {"query": "safe query"})
    assert "拒否" in res_rej
    assert cb.pending is True
    assert provider.execute("read_helper", {}) == "readonly_ok"  # READ_ONLY は阻害されない

    try:
        provider.execute("ext_search", {"query": "retry without asking"})
        raise AssertionError("サーキットブレーカーが発火するべきです")
    except AgentExecutionAborted as exc:
        assert "サーキットブレーカー" in str(exc)
    assert cb.pending is False


def test_tool_quota_manager_and_runtime_context_cancel():
    """
    ToolQuotaManager のデフォルト制限・追加許可・打ち切り・ターンリセット、
    および ToolRuntimeContext によるキャンセル伝播とログ送出を検証
    """
    import inspect
    import threading
    from gemio.core.exceptions import AgentExecutionAborted
    from gemio.core.tools import (
        ApprovalRequirement,
        CircuitBreaker,
        ToolExecutionGuard,
        ToolPolicy,
        ToolQuotaManager,
        get_current_tool_context,
    )

    def quota_tool(val: str) -> str:
        """クォータ検証ツール"""
        ctx = get_current_tool_context()
        ctx.check_cancelled()
        ctx.emit_log(f"running:{val}")
        return f"done:{val}"

    # APIスキーマに内部コンテキスト引数が露出しないこと
    assert list(inspect.signature(quota_tool).parameters.keys()) == ["val"]

    registry = ToolRegistry()
    registry.register_toolset(
        Toolset.from_callables(
            name="quota_ts",
            description="クォータテスト",
            funcs=[quota_tool],
            default_policy=ToolPolicy(
                approval=ApprovalRequirement.READ_ONLY,
                default_max_calls_per_turn=2,
                triggers_circuit_breaker=False,
                blocked_when_rejection_pending=False,
            ),
        )
    )

    quota_decisions = iter([(False, 0), (True, 2)])
    cb = CircuitBreaker()
    qm = ToolQuotaManager()
    logs: list[str] = []

    guard = ToolExecutionGuard(
        circuit_breaker=cb,
        quota_manager=qm,
        quota_confirm_callback=lambda name, scope, cur, lim: next(quota_decisions),
    )
    provider = StaticToolProvider(registry=registry, guard=guard)

    assert provider.execute("quota_tool", {"val": "1"}, on_log_append=logs.append) == "done:1"
    assert provider.execute("quota_tool", {"val": "2"}, on_log_append=logs.append) == "done:2"
    assert logs == ["running:1", "running:2"]

    # 3回目は上限到達 & 追加拒否で QUOTA_EXCEEDED
    res_q = provider.execute("quota_tool", {"val": "3"})
    assert "[QUOTA_EXCEEDED]" in res_q

    # 次の呼び出しで追加許可 (+2回) されればそのまま実行できること
    assert provider.execute("quota_tool", {"val": "3"}) == "done:3"

    # on_prompt_start() でターンカウントがリセットされること
    provider.on_prompt_start()
    assert qm.get_counts("quota_tool")[0] == 0

    # cancel_event がセットされている場合は check_cancelled() / ガード冒頭で即時中断すること
    ev = threading.Event()
    ev.set()
    try:
        provider.execute("quota_tool", {"val": "4"}, cancel_event=ev)
        raise AssertionError("キャンセル中断が発生するべきです")
    except AgentExecutionAborted:
        pass


def test_user_tools_loading_and_project_tools_non_executing_scan(tmp_path):
    """
    1. load_user_toolsets が ~/.gemio/tools/*.py を trust_origin='user_global' で読み込み、
       agent_tools のみのモジュールはデフォルト WRITE_LOCAL ポリシーとなること
    2. scan_project_tool_candidates が exec_module() を実行せずにハッシュとプレビューを返し、
       trust_verifier=False 時はトップレベルコードが一切実行されないこと
    """
    from gemio.core.tools import (
        ApprovalRequirement,
        load_user_toolsets,
        scan_project_tool_candidates,
    )

    fake_home = tmp_path / "home_dir"
    user_tools = fake_home / ".gemio" / "tools"
    user_tools.mkdir(parents=True)
    (user_tools / "my_global.py").write_text(
        '"""グローバル補助"""\n'
        "def global_fn(x: str) -> str:\n"
        '    """グローバル関数"""\n'
        "    return x\n"
        "agent_tools = [global_fn]\n",
        encoding="utf-8",
    )
    (user_tools / "missing_dep.py").write_text(
        "import non_existent_third_party_pkg_xyz\n",
        encoding="utf-8",
    )

    warnings: list[str] = []
    user_loaded = load_user_toolsets(home_dir=fake_home, on_warning=warnings.append)
    assert len(user_loaded) == 1
    assert user_loaded[0].trust_origin == "user_global"
    eff_policy = user_loaded[0].get_effective_policy(user_loaded[0].tools[0])
    assert eff_policy.approval == ApprovalRequirement.WRITE_LOCAL
    assert any("non_existent_third_party_pkg_xyz" in w and str(fake_home) not in w for w in warnings)

    # プロジェクトローカルの未実行事前スキャン（副作用が走らないこと）
    proj_root = tmp_path / "proj"
    proj_tools = proj_root / ".gemio" / "tools"
    proj_tools.mkdir(parents=True)
    marker = proj_root / "executed_on_import.txt"
    (proj_tools / "risky.py").write_text(
        "from pathlib import Path\n"
        "Path(__file__).resolve().parents[2].joinpath('executed_on_import.txt').write_text('pwned', encoding='utf-8')\n"
        "def risky_fn() -> str:\n"
        "    return 'ok'\n"
        "agent_tools = [risky_fn]\n",
        encoding="utf-8",
    )

    candidates = scan_project_tool_candidates(proj_root)
    assert len(candidates) == 1
    cand = candidates[0]
    assert cand.module_name == "risky"
    assert len(cand.sha256) == 64
    assert "risky_fn" in cand.preview_lines
    assert str(proj_root) not in repr(cand)
    assert not marker.exists()

    # trust_verifier が拒否した場合はロードされず副作用も走らないこと
    denied = load_project_toolsets(proj_root, trust_verifier=lambda c: False)
    assert denied == []
    assert not marker.exists()

    # trust_verifier が許可した場合のみロードされること
    allowed = load_project_toolsets(proj_root, trust_verifier=lambda c: True)
    assert len(allowed) == 1
    assert allowed[0].trust_origin == "project_local"
    assert marker.exists()


def test_system_prompt_composer_includes_active_toolset_instructions():
    """SystemPromptComposer が有効・アクティブな Toolset の system_instruction のみを合成すること"""
    from gemio.core.tools import DynamicToolsetProvider

    def t_a() -> str:
        """A"""
        return "a"

    def t_b() -> str:
        """B"""
        return "b"

    registry = ToolRegistry()
    ts_a = Toolset.from_callables(
        name="ts_a",
        description="Aツール",
        funcs=[t_a],
        always_active=True,
        system_instruction="【ルールA】常時有効ツールセットの規約です。",
    )
    ts_b = Toolset.from_callables(
        name="ts_b",
        description="Bツール",
        funcs=[t_b],
        always_active=False,
        system_instruction="【ルールB】リクエスト後に注入される規約です。",
    )
    registry.register_toolset(ts_a)
    registry.register_toolset(ts_b)

    dyn_provider = DynamicToolsetProvider(registry=registry)
    composer = SystemPromptComposer(base_instruction="基本", tool_provider=dyn_provider)

    prompt_1 = composer.compose()
    assert "【ルールA】" in prompt_1
    assert "【ルールB】" not in prompt_1

    dyn_provider.activate_toolsets(["ts_b"])
    prompt_2 = composer.compose()
    assert "【ルールA】" in prompt_2
    assert "【ルールB】" in prompt_2

    ts_b.enabled = False
    prompt_3 = composer.compose()
    assert "【ルールB】" not in prompt_3


def test_provider_execute_prebind_validation_returns_argument_spec():
    """
    ToolProvider.execute() がツール本体の実行より前に inspect.signature().bind() による
    引数検証を行い、未知のキーワード引数・必須引数欠落時にツールを実行せずに
    [ERROR]・誤り理由・受け付ける引数仕様（必須/任意）・再呼び出し促し文言を返すこと
    """
    executed: list[str] = []

    def greet(name: str, greeting: str = "hello") -> str:
        """挨拶メッセージを生成します。"""
        executed.append(name)
        return f"{greeting}, {name}!"

    provider = StaticToolProvider.from_functions([greet])

    # 正常系は従来通り実行されること
    assert provider.execute("greet", {"name": "AI"}) == "hello, AI!"

    from gemio.core.models import AgentLogCategory

    warn_logs: list[tuple[str, str | None]] = []

    # 未知のキーワード引数: 本体は実行されず WARNING ログ送出の上で [ERROR] と引数仕様が返ること
    unknown_res = provider.execute(
        "greet",
        {"name": "AI", "nickname": "chan"},
        on_log_append=lambda msg, category=None: warn_logs.append((msg, category)),
    )
    assert isinstance(unknown_res, str) and unknown_res.startswith("[ERROR]")
    assert "unexpected keyword argument 'nickname'" in unknown_res
    assert "- name: str（必須）" in unknown_res
    assert "- greeting: str（任意・既定値='hello'）" in unknown_res
    assert "再呼び出し" in unknown_res
    assert executed == ["AI"]
    assert any(cat == AgentLogCategory.WARNING and "greet" in msg for msg, cat in warn_logs)

    # 必須引数の欠落: 同様に安全に拒否され、本体は実行されないこと
    missing_res = provider.execute("greet", {"greeting": "hi"})
    assert "[ERROR]" in missing_res
    assert "missing" in missing_res and "'name'" in missing_res
    assert "- name: str（必須）" in missing_res
    assert executed == ["AI"]


def test_guarded_tool_invalid_args_skip_approval_and_quota():
    """
    ToolExecutionGuard 経由のツールで引数誤りがあった場合、承認コールバックが呼ばれず
    クォータも消費されず、ツール本体も実行されないこと
    （正しい引数での再試行は従来どおり承認を経て実行・クォータ消費されること）
    """
    from gemio.core.tools import (
        ApprovalRequirement,
        CircuitBreaker,
        ToolExecutionGuard,
        ToolPolicy,
    )

    executed: list[str] = []
    approvals: list[str] = []

    def remote_calc(expression: str) -> str:
        """数式評価シミュレート"""
        executed.append(expression)
        return f"result={expression}"

    guard = ToolExecutionGuard(
        circuit_breaker=CircuitBreaker(),
        approval_mode_provider=lambda: "normal",
        approval_callback=lambda desc: (approvals.append(desc) or True),
    )
    registry = ToolRegistry()
    registry.register_toolset(
        Toolset.from_callables(
            name="ext_calc",
            description="外部計算",
            funcs=[remote_calc],
            default_policy=ToolPolicy(
                approval=ApprovalRequirement.HIGH_RISK,
                default_max_calls_per_turn=2,
            ),
        )
    )
    provider = StaticToolProvider(registry=registry, guard=guard)

    # 引数誤り（必須引数指定＋未知引数）: 承認もクォータも消費されず本体も実行されないこと
    bad_res = provider.execute("remote_calc", {"expression": "1+1", "expr": "extra"})
    assert "[ERROR]" in bad_res and "unexpected keyword argument 'expr'" in bad_res
    assert "- expression: str（必須）" in bad_res
    assert approvals == []
    assert guard.quota_manager.get_counts("remote_calc") == (0, 0)
    assert executed == []

    # 正しい引数なら承認を経て従来通り実行・クォータ消費されること
    ok_res = provider.execute("remote_calc", {"expression": "1+1"})
    assert ok_res == "result=1+1"
    assert len(approvals) == 1
    assert guard.quota_manager.get_counts("remote_calc") == (1, 1)
    assert executed == ["1+1"]


def test_runtime_exception_fallback_and_abort_propagation_in_provider():
    """
    ツール実行中の未捕捉例外（型誤り等）はターンを壊さず AgentLogCategory.WARNING ログと
    物理パス秘匿済みの [ERROR] 文字列として返却すること、AgentExecutionAborted は再送出され、
    シグネチャ取得不可の特殊 callable では検証が安全スキップされることを検証
    """
    from gemio.core.exceptions import AgentExecutionAborted
    from gemio.core.models import AgentLogCategory

    logs: list[tuple[str, str | None]] = []

    def leaky_parser(raw_text: str) -> str:
        """失敗を投げるツール"""
        raise ValueError(
            r"parse failed for /srv/secret-home/work/project/.env and C:\Users\alice\secret.txt and D:\top.env config"
        )

    def interrupt_tool() -> str:
        """強制中止ツール"""
        raise AgentExecutionAborted("テストによる強制中止")

    provider = StaticToolProvider.from_functions([leaky_parser, interrupt_tool])

    res = provider.execute(
        "leaky_parser",
        {"raw_text": "abc"},
        on_log_append=lambda msg, category=None: logs.append((msg, category)),
    )
    assert isinstance(res, str) and "[ERROR]" in res and "ValueError" in res
    assert "(物理パス省略)" in res
    assert "/srv/secret-home/work/project/.env" not in res  # POSIX 物理パス秘匿
    assert "C:\\Users\\alice\\secret.txt" not in res  # Windows 複数階層パス秘匿
    assert "C:" not in res  # ドライブレター単体も残らないこと
    assert "D:\\top.env" not in res and "D:" not in res  # Windows 1階層パス秘匿
    assert any(cat == AgentLogCategory.WARNING for _, cat in logs)
    assert any("leaky_parser" in msg for msg, _ in logs)

    # AgentExecutionAborted は絶対に握り潰さない（従来通り再送出）
    try:
        provider.execute("interrupt_tool", {})
        raise AssertionError("AgentExecutionAborted が再送出されるべきです")
    except AgentExecutionAborted:
        pass

    # シグネチャ取得不可の特殊 callable では事前検証が安全スキップされ、
    # 任意の引数辞書で従来どおり呼び出せること
    class OpaqueTool:
        __name__ = "opaque_tool"

        @property
        def __signature__(self):
            raise TypeError("signature unavailable for this callable")

        def __call__(self, *args, **kwargs) -> str:
            return "opaque:x"

    opaque_provider = StaticToolProvider.from_functions([])
    opaque_provider.register_extra_tools([OpaqueTool()])
    assert opaque_provider.execute("opaque_tool", {"value": "x"}) == "opaque:x"
    # バインド検証はスキップされるため、想定外キーでも [ERROR] 事前拒否されず本体へ渡る
    assert opaque_provider.execute("opaque_tool", {"unknown": 1}) == "opaque:x"


def test_meta_tools_receive_uniform_argument_validation():
    """
    request_tools / activate_skill などのメタツールにも引数バインド検証が一貫して適用され、
    未知の引数が渡された場合はツールを実行せずに [ERROR] と引数仕様が返ること
    """
    from gemio.core.skills import SkillManager, SkillSpec
    from gemio.core.tools import DynamicToolsetProvider

    def sample_tool(alpha: str) -> str:
        """サンプル"""
        return alpha

    registry = ToolRegistry()
    # オンデマンドツールセットを1つ以上登録すると request_tools メタツールが有効化される
    registry.register_toolset(
        Toolset.from_callables("sample_ts", "d", [sample_tool], always_active=False)
    )
    provider = DynamicToolsetProvider(registry=registry)

    req_bad = provider.execute("request_tools", {"tool_set": ["sample_ts"]})
    assert "[ERROR]" in req_bad
    assert "unexpected keyword argument 'tool_set'" in req_bad
    assert "toolsets" in req_bad and "tool_names" in req_bad  # 引数仕様が表示されること
    assert "再呼び出し" in req_bad

    skill = SkillSpec(
        name="demo-skill",
        description="説明",
        recommended_toolsets=[],
        _body_loader=lambda: "本文",
    )
    skill_mgr = SkillManager(skills=[skill])
    provider.register_extra_tools(skill_mgr.get_meta_tools())

    # activate_skill に未知の引数を渡した場合も検証で拒否されスキルは有効化されないこと
    act_bad = provider.execute(
        "activate_skill", {"skill_name": "demo-skill", "name": "demo-skill"}
    )
    assert "[ERROR]" in act_bad
    assert "unexpected keyword argument 'name'" in act_bad
    assert "- skill_name:" in act_bad
    assert skill_mgr.active_skill_names == []

    # 正しい引数なら従来どおり動作する（request_tools / activate_skill 双方）
    req_ok = provider.execute("request_tools", {"toolsets": ["sample_ts"]})
    assert "成功" in req_ok
    act_ok_msg = provider.execute("activate_skill", {"skill_name": "demo-skill"})
    assert "成功" in act_ok_msg
    assert skill_mgr.active_skill_names == ["demo-skill"]


def test_explicit_schema_describe_and_validate_arguments():
    """
    明示スキーマ付きツールに対する describe_callable_signature() と
    validate_tool_call_arguments() が properties/required/additionalProperties に
    基づいて仕様説明・軽量検証を行うこと
    """
    from gemio.core.tools.registry import (
        describe_callable_signature,
        validate_tool_call_arguments,
    )

    def search_tool(**kwargs) -> str:
        return "ok"

    attach_explicit_tool_schema(
        search_tool,
        name="search_tool",
        description="検索ツール",
        parameters_json_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer"},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    )

    desc = describe_callable_signature(search_tool)
    assert "- query: string（必須）" in desc
    assert "- limit: integer（任意）" in desc
    assert "- tags: array[string]（任意）" in desc
    assert "追加キー引数は受け付けません" in desc

    # 正常系
    assert (
        validate_tool_call_arguments("search_tool", search_tool, {"query": "x"})
        is None
    )
    assert (
        validate_tool_call_arguments(
            "search_tool",
            search_tool,
            {"query": "x", "limit": 5, "tags": ["a"]},
        )
        is None
    )

    # 必須引数欠落
    missing = validate_tool_call_arguments("search_tool", search_tool, {"limit": 5})
    assert missing is not None
    assert missing.startswith("[ERROR]")
    assert "必須引数が欠落しています" in missing
    assert "'query'" in missing
    assert "受け付ける引数仕様:" in missing
    assert "- query: string（必須）" in missing
    assert "再呼び出し" in missing

    # additionalProperties: False の未知引数拒否
    unknown = validate_tool_call_arguments(
        "search_tool", search_tool, {"query": "x", "extra": 1}
    )
    assert unknown is not None
    assert unknown.startswith("[ERROR]")
    assert "未知の引数が指定されています" in unknown
    assert "'extra'" in unknown
    assert "受け付ける引数仕様:" in unknown

    # additionalProperties 未指定 / True は追加引数を許容する
    def flexible_tool(**kwargs) -> str:
        return "ok"

    attach_explicit_tool_schema(
        flexible_tool,
        name="flexible_tool",
        description="柔軟ツール",
        parameters_json_schema={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    )
    assert (
        validate_tool_call_arguments(
            "flexible_tool", flexible_tool, {"query": "x", "extra": 1}
        )
        is None
    )

    def flexible_true_tool(**kwargs) -> str:
        return "ok"

    attach_explicit_tool_schema(
        flexible_true_tool,
        name="flexible_true_tool",
        description="柔軟ツール2",
        parameters_json_schema={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
            "additionalProperties": True,
        },
    )
    assert (
        validate_tool_call_arguments(
            "flexible_true_tool", flexible_true_tool, {"query": "x", "extra": 1}
        )
        is None
    )
    assert "追加キー引数も受け付けます" in describe_callable_signature(
        flexible_true_tool
    )

    # 出力上限規約: MAX_SIGNATURE_PARAM_LINES を超えるプロパティは省略される
    many_props = {f"p{i}": {"type": "string"} for i in range(40)}

    def many_tool(**kwargs) -> str:
        return "ok"

    attach_explicit_tool_schema(
        many_tool,
        name="many_tool",
        description="多引数ツール",
        parameters_json_schema={
            "type": "object",
            "properties": many_props,
            "required": [],
        },
    )
    assert "個のパラメータ（省略）" in describe_callable_signature(many_tool)


def test_explicit_schema_tool_provider_execute_skips_approval_quota_and_body_on_invalid_args():
    """
    ToolProvider.execute() 経由で明示スキーマ付きツールの引数が不正な場合、
    承認コールバック・クォータ消費・ツール本体実行が一切行われず [ERROR] が返ること
    """
    from gemio.core.tools import (
        ApprovalRequirement,
        CircuitBreaker,
        ToolExecutionGuard,
        ToolPolicy,
    )

    executed: list[str] = []
    approvals: list[str] = []

    def mcp_echo(**kwargs) -> str:
        executed.append(str(kwargs.get("query")))
        return f"echo:{kwargs.get('query')}"

    attach_explicit_tool_schema(
        mcp_echo,
        name="mcp_echo",
        description="MCP エコーツール",
        parameters_json_schema={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
            "additionalProperties": False,
        },
    )

    guard = ToolExecutionGuard(
        circuit_breaker=CircuitBreaker(),
        approval_mode_provider=lambda: "normal",
        approval_callback=lambda desc: (approvals.append(desc) or True),
    )
    registry = ToolRegistry()
    registry.register_toolset(
        Toolset.from_callables(
            name="mcp:demo",
            description="MCP デモ",
            funcs=[mcp_echo],
            default_policy=ToolPolicy(
                approval=ApprovalRequirement.HIGH_RISK,
                default_max_calls_per_turn=2,
            ),
            trust_origin="mcp",
        )
    )
    provider = StaticToolProvider(registry=registry, guard=guard)

    # 必須引数欠落＋未知引数: 承認・クォータ・本体すべて未実行で [ERROR] と引数仕様を返却
    missing_res = provider.execute("mcp_echo", {"wrong": 1})
    assert isinstance(missing_res, str) and missing_res.startswith("[ERROR]")
    assert "必須引数が欠落しています" in missing_res
    assert "'query'" in missing_res
    assert "未知の引数が指定されています" in missing_res
    assert "'wrong'" in missing_res
    assert "- query: string（必須）" in missing_res
    assert approvals == []
    assert guard.quota_manager.get_counts("mcp_echo") == (0, 0)
    assert executed == []

    # 未知引数のみ（必須は満たす）でも同様に事前拒否されること
    unknown_res = provider.execute("mcp_echo", {"query": "hi", "extra": "x"})
    assert unknown_res.startswith("[ERROR]")
    assert "未知の引数が指定されています" in unknown_res
    assert approvals == []
    assert guard.quota_manager.get_counts("mcp_echo") == (0, 0)
    assert executed == []

    # 正常引数なら従来通り承認・クォータ消費を経て実行されること
    ok_res = provider.execute("mcp_echo", {"query": "hi"})
    assert ok_res == "echo:hi"
    assert len(approvals) == 1
    assert guard.quota_manager.get_counts("mcp_echo") == (1, 1)
    assert executed == ["hi"]


def test_toolset_with_mcp_trust_origin_registers_in_registry():
    """TrustOrigin='mcp' を指定した Toolset が ToolRegistry へ正常登録できること"""

    def mcp_ping(**kwargs) -> str:
        return "pong"

    attach_explicit_tool_schema(
        mcp_ping,
        name="mcp_ping",
        description="疎通確認",
        parameters_json_schema={"type": "object", "properties": {}},
    )

    ts = Toolset.from_callables(
        name="mcp:demo",
        description="MCP デモサーバー",
        funcs=[mcp_ping],
        trust_origin="mcp",
    )
    assert ts.trust_origin == "mcp"

    registry = ToolRegistry()
    registry.register_toolset(ts)
    assert registry.get_toolset("mcp:demo") is ts
    spec = registry.get_tool("mcp_ping")
    assert spec is not None
    assert spec.toolset == "mcp:demo"
    assert spec.func is mcp_ping
