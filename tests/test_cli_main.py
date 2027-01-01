import ast
from contextlib import contextmanager
import io
from pathlib import Path
import tomllib
from unittest.mock import MagicMock, patch

import pytest

from gemio.app import GemioController
from gemio.cli import (
    check_tty_available,
    create_controller_from_args,
    main,
    parse_args,
    run_cli,
)
from gemio.project import DeveloperProject, SandboxSecurityError
from tests.helpers.fake_client import FakeLLMClient


class _FakeTTYStream(io.StringIO):
    def __init__(self, is_tty: bool = True) -> None:
        super().__init__()
        self._is_tty = is_tty

    def isatty(self) -> bool:
        return self._is_tty


@contextmanager
def _patch_cli_fake_controller(
    created_clients: list[FakeLLMClient] | None = None,
):
    orig_ctrl_cls = GemioController
    factory = FakeLLMClient.make_factory(created_clients=created_clients)

    def _fake_ctrl(cfg, **kwargs):
        kwargs.setdefault("client_factory", factory)
        return orig_ctrl_cls(cfg, **kwargs)

    with patch("gemio.cli.main.GemioController", side_effect=_fake_ctrl):
        yield


def test_no_prompt_toolkit_dependency_in_codebase_and_top_level_gemio_is_ui_free():
    """
    1. src/gemio/ 配下の全モジュールおよび pyproject.toml から prompt_toolkit 依存が完全撤去されていること
    2. src/gemio/__init__.py が textual をインポートせず軽量ライブラリファサードを維持していること
    """
    repo_root = Path(__file__).resolve().parent.parent
    pyproject_data = tomllib.loads(
        (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    )
    deps = pyproject_data["project"]["dependencies"]
    assert "textual" in deps
    assert "prompt_toolkit" not in deps

    src_dir = repo_root / "src" / "gemio"
    for py_file in src_dir.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        imported_roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_roots.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".")[0])
        assert "prompt_toolkit" not in imported_roots, (
            f"{py_file} に旧 prompt_toolkit の import が残っています"
        )

    top_init_tree = ast.parse(
        (src_dir / "__init__.py").read_text(encoding="utf-8")
    )
    top_imports = {
        node.module.split(".")[1]
        for node in ast.walk(top_init_tree)
        if isinstance(node, ast.ImportFrom)
        and node.module
        and node.module.startswith("gemio.")
    }
    assert "tui" not in top_imports
    assert "cli" not in top_imports


def test_parse_args_all_options(tmp_path):
    """コマンドライン引数の解析（デフォルト値、--model、--dev、--container、--edit、--trust/--auto、--dynamic-tools）が正確であること"""
    default_args = parse_args([])
    assert default_args.project_dir == "."
    assert default_args.provider is None
    assert default_args.base_url is None
    assert default_args.model is None
    assert default_args.dev is False
    assert default_args.edit is False
    assert default_args.trust is False
    assert default_args.dynamic_tools is False

    custom_args = parse_args(
        [
            str(tmp_path),
            "--provider",
            "openai",
            "--base-url",
            "http://localhost:11434/v1",
            "-m",
            "qwen2.5-coder:14b",
            "--dev",
            "--container",
            "my-box",
            "--edit",
            "--auto",
            "--dynamic-tools",
        ]
    )
    assert custom_args.project_dir == str(tmp_path)
    assert custom_args.provider == "openai"
    assert custom_args.base_url == "http://localhost:11434/v1"
    assert custom_args.model == "qwen2.5-coder:14b"
    assert custom_args.dev is True
    assert custom_args.container == "my-box"
    assert custom_args.edit is True
    assert custom_args.trust is True
    assert custom_args.dynamic_tools is True


def test_cli_preflight_rejects_non_tty_invalid_dir_security_error_and_missing_api_key(
    tmp_path,
    capsys,
):
    """
    プリフライト検証:
    1. 非TTY環境ではエラー案内を stderr に出して終了コード 1 を返すこと
    2. 存在しないディレクトリ指定時は終了コード 1 を返すこと
    3. SandboxSecurityError 発生時は終了コード 1 を返すこと
    4. APIキー未設定による ValueError 時は親切な案内を stderr に出して終了コード 1 を返すこと
    """
    # 1. 非TTY
    with patch("sys.stdin", _FakeTTYStream(False)), \
         patch("sys.stdout", _FakeTTYStream(True)), \
         patch("gemio.tui.GemioApp") as mock_app:
        assert run_cli([str(tmp_path)], user_home_dir=tmp_path) == 1
        mock_app.assert_not_called()
        err_out = capsys.readouterr().err
        assert "TTY" in err_out

    # 2. 存在しないディレクトリ
    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)), \
         patch("gemio.tui.GemioApp") as mock_app:
        assert run_cli([str(tmp_path / "no_such_dir")], user_home_dir=tmp_path) == 1
        mock_app.assert_not_called()
        err_out = capsys.readouterr().err
        assert "ディレクトリが存在しません" in err_out

    # 3. SandboxSecurityError
    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)), \
         patch("gemio.tui.GemioApp") as mock_app, \
         patch.object(
             DeveloperProject,
             "_verify_and_setup_sandbox",
             side_effect=SandboxSecurityError("docker.sock detected"),
         ):
        assert run_cli([str(tmp_path), "--dev"], user_home_dir=tmp_path) == 1
        mock_app.assert_not_called()
        err_out = capsys.readouterr().err
        assert "docker.sock detected" in err_out

    # 4. ホスト環境での APIキー未設定エラー（Gemini 時）
    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)), \
         patch("gemio.tui.GemioApp") as mock_app, \
         patch(
             "gemio.cli.main.create_controller_from_args",
             side_effect=ValueError("Missing key inputs argument!"),
         ):
        assert run_cli([str(tmp_path)], user_home_dir=tmp_path) == 1
        mock_app.assert_not_called()
        err_out = capsys.readouterr().err
        assert "GEMINI_API_KEY" in err_out

    # 5. --base-url のみ指定して --model を省略した場合は AppStartupError で終了コード 1 になること
    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)), \
         patch("gemio.tui.GemioApp") as mock_app:
        assert (
            run_cli(
                [str(tmp_path), "--base-url", "http://localhost:11434/v1"],
                user_home_dir=tmp_path,
            )
            == 1
        )
        mock_app.assert_not_called()
        err_out = capsys.readouterr().err
        assert "--model" in err_out


def test_cli_runs_gemio_app_propagates_exit_code_and_closes_controller(tmp_path):
    """
    TTY環境で GemioApp が起動され、終了コード伝播および controller.close() の確実な実行が行われること
    """
    mock_app = MagicMock()
    mock_app.run.return_value = 0
    mock_app.return_code = 0
    created_ok: list[FakeLLMClient] = []

    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)), \
         _patch_cli_fake_controller(created_ok), \
         patch("gemio.tui.GemioApp", return_value=mock_app) as mock_app_cls:
        code = run_cli([str(tmp_path), "-m", "3.8", "--edit"], user_home_dir=tmp_path)
        assert code == 0
        mock_app_cls.assert_called_once()
        injected_ctrl = mock_app_cls.call_args.args[0]
        assert injected_ctrl.current_model == "gemini-3.8-flash"
        assert injected_ctrl.project.edit_mode is True
        assert len(created_ok) == 1
        assert created_ok[0].closed is True

    # 異常終了コード (1) 時は main() が SystemExit(1) を送出すること
    mock_app_fail = MagicMock()
    mock_app_fail.run.return_value = 1
    mock_app_fail.return_code = 1
    created_fail: list[FakeLLMClient] = []

    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)), \
         _patch_cli_fake_controller(created_fail), \
         patch("gemio.tui.GemioApp", return_value=mock_app_fail):
        with pytest.raises(SystemExit) as exc_info:
            main([str(tmp_path)])
        assert exc_info.value.code == 1
        assert len(created_fail) == 1
        assert created_fail[0].closed is True


def test_controller_from_args_composes_system_instructions(tmp_path):
    """
    create_controller_from_args が core 基本指示と Project/DeveloperProject 指示を適切に合成すること
    """
    with _patch_cli_fake_controller():
        ctrl_std = create_controller_from_args(
            parse_args([str(tmp_path)]),
            user_home_dir=tmp_path,
        )
        assert ctrl_std.chat_agent is not None
        std_inst = ctrl_std.chat_agent.instruction
        assert "【外部情報および不確実な事実に関するルール】" in std_inst
        assert "【ユーザーへの確認・質問（ask_userツール）に関するルール】" in std_inst
        assert "run_sandbox_command" not in std_inst
        ctrl_std.close()

    with patch.object(DeveloperProject, "_verify_and_setup_sandbox"), \
         _patch_cli_fake_controller():
        ctrl_dev = create_controller_from_args(
            parse_args([str(tmp_path), "--dev", "--container", "safe-dev"]),
            user_home_dir=tmp_path,
        )
        assert ctrl_dev.chat_agent is not None
        dev_inst = ctrl_dev.chat_agent.instruction
        assert "【外部情報および不確実な事実に関するルール】" in dev_inst
        assert "run_sandbox_command" in dev_inst
        ctrl_dev.close()


# =========================================================================
# Stage 3: --key-name / -p (--profile) / --list-profiles の CLI テスト
# =========================================================================

DUMMY_KEY_VALUE = "DUMMY_SECRET_VALUE_SHOULD_NEVER_LEAK"

PROFILES_TOML_FOR_CLI = """
default_profile = "openrouter"

[profiles.openrouter]
provider = "openai"
base_url = "https://openrouter.ai/api/v1"
model = "anthropic/claude-3.7-sonnet"
key_name = "openrouter"
description = "OpenRouter 経由 Claude"

[profiles.gemini-work]
provider = "gemini"
model = "default"
"""


def _write_profiles(home_dir: Path, content: str = PROFILES_TOML_FOR_CLI) -> Path:
    """`<home_dir>/.gemio/profiles.toml` を作成してパスを返すテスト用ヘルパー。"""
    gemio_dir = home_dir / ".gemio"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    path = gemio_dir / "profiles.toml"
    path.write_text(content, encoding="utf-8")
    return path


def test_parse_args_key_name_profile_and_list_profiles():
    """`--key-name` / `-p` / `--profile` / `--list-profiles` の解析が正確であること"""
    default_args = parse_args([])
    assert default_args.key_name is None
    assert default_args.profile is None
    assert default_args.list_profiles is False

    long_args = parse_args(
        [
            "--key-name",
            "openrouter",
            "--profile",
            "openrouter",
            "--list-profiles",
        ]
    )
    assert long_args.key_name == "openrouter"
    assert long_args.profile == "openrouter"
    assert long_args.list_profiles is True

    short_args = parse_args(["-p", "local-ollama", "--key-name", "work"])
    assert short_args.profile == "local-ollama"
    assert short_args.key_name == "work"
    assert short_args.list_profiles is False


def test_list_profiles_works_without_tty_and_never_prints_env_values(
    tmp_path,
    capsys,
    monkeypatch,
):
    """
    1. --list-profiles は非 TTY 環境でも終了コード 0 でプロファイル一覧を stdout 出力すること
    2. 環境変数の「値」を一切出力しないこと（設定有無のみ）
    3. 設定ファイル不在時は案内を出力して終了コード 0 となること
    4. 壊れた profiles.toml では終了コード 1 となること
    """
    monkeypatch.setenv("GEMIO_API_KEY_OPENROUTER", DUMMY_KEY_VALUE)

    def _run_list_profiles_non_tty(home_dir: Path) -> tuple[int, str, str]:
        """非 TTY の stdin/stdout で run_cli を実行し、(終了コード, stdout, stderr) を返す。"""
        fake_out = _FakeTTYStream(False)
        fake_err = _FakeTTYStream(False)
        with patch("sys.stdin", _FakeTTYStream(False)), \
             patch("sys.stdout", fake_out), \
             patch("sys.stderr", fake_err):
            code = run_cli(["--list-profiles"], user_home_dir=home_dir)
        return code, fake_out.getvalue(), fake_err.getvalue()

    # 1 & 2. 非 TTY 環境でも一覧表示できること
    home = tmp_path / "home"
    home.mkdir()
    _write_profiles(home)
    code, out, _err = _run_list_profiles_non_tty(home)
    assert code == 0
    assert "openrouter" in out
    assert "GEMIO_API_KEY_OPENROUTER" in out
    assert "設定済" in out
    assert DUMMY_KEY_VALUE not in out

    # 3. 設定ファイル不在時は案内を出して 0
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    code_missing, out_missing, _err_missing = _run_list_profiles_non_tty(empty_home)
    assert code_missing == 0
    assert "profiles.toml" in out_missing
    assert DUMMY_KEY_VALUE not in out_missing

    # 4. 壊れた profiles.toml は終了コード 1（stderr へエラー出力）
    broken_home = tmp_path / "broken-home"
    broken_home.mkdir()
    _write_profiles(broken_home, "this is not toml [[[")
    code_broken, _out_broken, err_broken = _run_list_profiles_non_tty(broken_home)
    assert code_broken == 1
    assert "プロファイル設定の読み込みに失敗しました" in err_broken


def test_cli_preflight_failures_for_key_name_and_profile(
    tmp_path,
    capsys,
    monkeypatch,
):
    """
    `--key-name` / `--profile` 指定時のプリフライト失敗（未設定環境変数・形式不正・
    未定義プロファイル）が終了コード 1 となり、GEMINI_API_KEY の誤案内をしないこと
    """
    monkeypatch.delenv("GEMIO_API_KEY_OPENROUTER", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", DUMMY_KEY_VALUE)

    # 1. --key-name の対応環境変数が未設定
    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)):
        assert run_cli([str(tmp_path), "--key-name", "openrouter"], user_home_dir=tmp_path) == 1
    err_key = capsys.readouterr().err
    assert "GEMIO_API_KEY_OPENROUTER" in err_key
    assert "GEMINI_API_KEY にAPIキーを設定してください" not in err_key
    assert DUMMY_KEY_VALUE not in err_key

    # 2. --key-name の形式不正（生キー誤入力）
    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)):
        assert run_cli([str(tmp_path), "--key-name", "sk-proj-leaked"], user_home_dir=tmp_path) == 1
    err_invalid = capsys.readouterr().err
    assert "sk-proj" not in err_invalid
    assert "GEMINI_API_KEY にAPIキーを設定してください" not in err_invalid

    # 3. 未定義プロファイル
    home = tmp_path / "home"
    home.mkdir()
    _write_profiles(home)
    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)):
        assert run_cli([str(tmp_path), "-p", "no-such-profile"], user_home_dir=home) == 1
    err_profile = capsys.readouterr().err
    assert "no-such-profile" in err_profile
    assert "GEMINI_API_KEY にAPIキーを設定してください" not in err_profile


def test_parse_args_thinking_option():
    """`--thinking` の既定値（None）と指定時の解析が正確であること"""
    assert parse_args([]).thinking is None
    assert parse_args(["--thinking", "high"]).thinking == "high"
    assert parse_args(["--thinking", "none"]).thinking == "none"
    assert parse_args(["--thinking", "  minimal  "]).thinking == "  minimal  "


def test_cli_invalid_thinking_returns_exit_code_1(tmp_path, capsys):
    """
    不正な `--thinking`（プリセット外・数値文字列・空文字）および
    Gemini での `none` / `max` 指定時に終了コード 1 とエラー案内を返すこと
    """
    for bad_args in (
        ["--thinking", "turbo"],
        ["--thinking", "1024"],
        ["--thinking", ""],
        ["--thinking", "none"],
        ["--thinking", "max"],
    ):
        with patch("sys.stdin", _FakeTTYStream(True)), \
             patch("sys.stdout", _FakeTTYStream(True)), \
             patch("gemio.tui.GemioApp") as mock_app:
            assert run_cli([str(tmp_path), *bad_args], user_home_dir=tmp_path) == 1
            mock_app.assert_not_called()
        err_out = capsys.readouterr().err
        assert "思考の深度" in err_out


def test_cli_passes_thinking_level_to_controller_for_openai(tmp_path):
    """OpenAI 互換（--base-url 併用）では none を含む指定が受理され controller へ引き渡されること"""
    created: list[FakeLLMClient] = []
    mock_app = MagicMock()
    mock_app.run.return_value = 0
    mock_app.return_code = 0

    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)), \
         _patch_cli_fake_controller(created), \
         patch("gemio.tui.GemioApp", return_value=mock_app) as mock_app_cls:
        code = run_cli(
            [
                str(tmp_path),
                "--provider",
                "openai",
                "--base-url",
                "http://localhost:11434/v1",
                "--model",
                "qwen2.5-coder:14b",
                "--thinking",
                "none",
            ],
            user_home_dir=tmp_path,
        )
        assert code == 0
        injected = mock_app_cls.call_args.args[0]
        assert injected.config.provider == "openai"
        assert injected.thinking_level == "none"
        assert injected.chat_agent.thinking_level == "none"
        assert injected.get_snapshot().thinking_level == "none"


def test_cli_passes_thinking_level_to_controller_for_gemini_supported_model(tmp_path):
    """Gemini の Thinking 対応モデルでは指定値が維持されたまま controller へ引き渡されること"""
    created: list[FakeLLMClient] = []
    factory = FakeLLMClient.make_factory(
        created_clients=created,
        thinking_models=["gemini-4-carbon"],
    )
    orig_ctrl_cls = GemioController

    def _fake_ctrl(cfg, **kwargs):
        kwargs.setdefault("client_factory", factory)
        return orig_ctrl_cls(cfg, **kwargs)

    mock_app = MagicMock()
    mock_app.run.return_value = 0
    mock_app.return_code = 0

    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)), \
         patch("gemio.cli.main.GemioController", side_effect=_fake_ctrl), \
         patch("gemio.tui.GemioApp", return_value=mock_app) as mock_app_cls:
        code = run_cli(
            [str(tmp_path), "-m", "carbon", "--thinking", "high"],
            user_home_dir=tmp_path,
        )
        assert code == 0
        injected = mock_app_cls.call_args.args[0]
        assert injected.current_model == "gemini-4-carbon"
        assert injected.thinking_level == "high"
        assert injected.chat_agent.thinking_level == "high"


def test_cli_value_error_does_not_misguide_gemini_key_for_key_name_or_profile(
    tmp_path,
    capsys,
):
    """
    `--key-name` / `--profile` 経由の ValueError では GEMINI_API_KEY の設定案内を出さないこと
    """
    for extra_args in (["--key-name", "openrouter"], ["-p", "openrouter"]):
        with patch("sys.stdin", _FakeTTYStream(True)), \
             patch("sys.stdout", _FakeTTYStream(True)), \
             patch("gemio.tui.GemioApp") as mock_app, \
             patch(
                 "gemio.cli.main.create_controller_from_args",
                 side_effect=ValueError("Missing key inputs argument!"),
             ):
            assert run_cli([str(tmp_path), *extra_args], user_home_dir=tmp_path) == 1
            mock_app.assert_not_called()
        err_out = capsys.readouterr().err
        assert "GEMINI_API_KEY にAPIキーを設定してください" not in err_out
        assert "初期化に失敗しました" in err_out


# =========================================================================
# #029 MCP クライアント MVP - CLI オプション統合
# =========================================================================


def test_parse_args_no_mcp_and_mcp_config_options():
    """`--no-mcp` と `--mcp-config PATH` の既定値・明示指定の解析が正確であること"""
    default_args = parse_args([])
    assert default_args.no_mcp is False
    assert default_args.mcp_config is None

    parsed = parse_args(["--no-mcp", "--mcp-config", "/tmp/custom-mcp.toml"])
    assert parsed.no_mcp is True
    assert parsed.mcp_config == "/tmp/custom-mcp.toml"


def test_cli_invalid_mcp_config_and_no_mcp_skips_broken_config(tmp_path, capsys):
    """
    1. 既定 `~/.gemio/mcp.toml` が壊れている場合、`run_cli()` は終了コード 1 ＋ stderr 出力となること
    2. 存在しない `--mcp-config PATH` 指定時も終了コード 1 ＋ stderr 出力となること
    3. `--no-mcp` 指定時は壊れた `mcp.toml` を無視して起動し、MCP 設定が無効化されること
    """
    home = tmp_path / "home"
    gemio_dir = home / ".gemio"
    gemio_dir.mkdir(parents=True)
    (gemio_dir / "mcp.toml").write_text("broken [[[ toml", encoding="utf-8")

    # 1. 壊れた既定 mcp.toml（--no-mcp なし）
    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)), \
         patch("gemio.tui.GemioApp") as mock_app:
        assert run_cli([str(tmp_path)], user_home_dir=home) == 1
        mock_app.assert_not_called()
    err_broken = capsys.readouterr().err
    assert "mcp.toml" in err_broken

    # 2. 存在しない --mcp-config パス
    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)), \
         patch("gemio.tui.GemioApp") as mock_app:
        assert (
            run_cli(
                [str(tmp_path), "--mcp-config", str(tmp_path / "missing.toml")],
                user_home_dir=home,
            )
            == 1
        )
        mock_app.assert_not_called()
    err_missing = capsys.readouterr().err
    assert "mcp.toml" in err_missing

    # 3. --no-mcp で壊れた mcp.toml を無視して起動できる
    created: list[FakeLLMClient] = []
    mock_app_ok = MagicMock()
    mock_app_ok.run.return_value = 0
    mock_app_ok.return_code = 0
    with patch("sys.stdin", _FakeTTYStream(True)), \
         patch("sys.stdout", _FakeTTYStream(True)), \
         _patch_cli_fake_controller(created), \
         patch("gemio.tui.GemioApp", return_value=mock_app_ok) as mock_app_cls:
        code = run_cli([str(tmp_path), "--no-mcp"], user_home_dir=home)
        assert code == 0
        mock_app_cls.assert_called_once()
        injected = mock_app_cls.call_args.args[0]
        assert injected.config.mcp_enabled is False
        assert injected.config.mcp_config_path is None
        assert injected.config.mcp_servers == ()
