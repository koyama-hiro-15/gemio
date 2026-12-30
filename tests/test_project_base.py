from pathlib import Path
from unittest.mock import patch
import pytest

from gemio.project.base import (
    APPROVAL_MODE_EDIT,
    APPROVAL_MODE_NORMAL,
    APPROVAL_MODE_TRUST,
    MAX_BATCH_FILE_CHARS,
    MAX_BATCH_TOTAL_CHARS,
    MAX_COUNT_LINES_FILES,
    MAX_FIND_RESULTS,
    MAX_READ_FILE_CHARS,
    MAX_READ_FILE_LINES,
    MAX_SEARCH_RESULTS,
    MAX_STRUCTURE_ENTRIES,
    AgentExecutionAborted,
    Project,
)


@pytest.fixture
def temp_project(tmp_path):
    """ファイル操作・探索・セキュリティ境界の検証用プロジェクト（承認確認なし）"""
    return Project(str(tmp_path), require_approval=False)


# =====================================================================
# 1. 基本ファイル・ディレクトリ操作および構文検証
# =====================================================================

def test_file_read_write_and_batch(temp_project):
    """write_file, read_file, read_files_batch が正常に動作すること"""
    content = "Hello, Gemio Project!"
    assert "成功" in temp_project.write_file("test.txt", content)
    assert temp_project.read_file("test.txt") == content

    temp_project.write_file("second.txt", "Second content")
    batch = temp_project.read_files_batch(["test.txt", "second.txt", "missing.txt"])
    assert batch["test.txt"] == content
    assert batch["second.txt"] == "Second content"
    assert "[ERROR]" in batch["missing.txt"]


def test_search_and_replace_and_read_file_range(temp_project):
    """search_and_replace_file および read_file の範囲指定（1始まり・両端包含）が正確に動作すること"""
    temp_project.write_file("code.py", "def hello():\n    return 'old'\n")
    replace_res = temp_project.search_and_replace_file("code.py", "return 'old'", "return 'new'")
    assert "成功" in replace_res
    assert "return 'new'" in temp_project.read_file("code.py")

    temp_project.write_file("lines.txt", "line 0\nline 1\nline 2\nline 3\nline 4")
    res = temp_project.read_file("lines.txt", start_line=2, end_line=4)
    lines = res.splitlines()
    assert lines[0] == "[lines.txt: lines 2-4 / total 5]"
    assert lines[1:] == ["line 1", "line 2", "line 3"]


def test_read_file_full_and_range_specs(temp_project):
    """
    read_file の全体読み込み・start_line/end_line 範囲指定（1始まり両端包含・片側指定・
    start_line=0 補正・境界エラー・空ファイル）が仕様通りに動作すること
    """
    content = "l1\nl2\nl3\nl4\nl5"
    temp_project.write_file("five.txt", content)

    # 範囲指定なし・上限内は従来通りコンテンツのみ
    assert temp_project.read_file("five.txt") == content

    # 両端指定（1始まり両端包含）
    assert temp_project.read_file("five.txt", start_line=1, end_line=2) == (
        "[five.txt: lines 1-2 / total 5]\nl1\nl2"
    )

    # start_line のみ指定 -> 開始行〜末尾
    assert temp_project.read_file("five.txt", start_line=4) == (
        "[five.txt: lines 4-5 / total 5]\nl4\nl5"
    )

    # end_line のみ指定 -> 1 行目〜指定終了行
    assert temp_project.read_file("five.txt", end_line=3) == (
        "[five.txt: lines 1-3 / total 5]\nl1\nl2\nl3"
    )

    # start_line に 1 未満が渡された場合は 1 へ補正
    assert temp_project.read_file("five.txt", start_line=0, end_line=2) == (
        "[five.txt: lines 1-2 / total 5]\nl1\nl2"
    )
    assert temp_project.read_file("five.txt", start_line=-5, end_line=1) == (
        "[five.txt: lines 1-1 / total 5]\nl1"
    )

    # start_line > total_lines は総行数を含むエラー
    res_over = temp_project.read_file("five.txt", start_line=6)
    assert "[ERROR]" in res_over and "5" in res_over

    # end_line < start はエラー
    res_bad = temp_project.read_file("five.txt", start_line=4, end_line=2)
    assert "[ERROR]" in res_bad

    # 空ファイルは空文字列
    temp_project.write_file("empty.txt", "")
    assert temp_project.read_file("empty.txt") == ""
    assert temp_project.read_file("empty.txt", start_line=1) == ""


def test_read_file_limits_header_and_omission_notice(temp_project):
    """行数・文字数上限超過時にヘッダーと省略通知・続き取得案内が付与されること"""
    # 行数上限超過
    many_lines = "\n".join(f"row {i}" for i in range(1, MAX_READ_FILE_LINES + 51))
    temp_project.write_file("many.txt", many_lines)

    res = temp_project.read_file("many.txt")
    lines = res.splitlines()
    assert lines[0] == f"[many.txt: lines 1-{MAX_READ_FILE_LINES} / total {MAX_READ_FILE_LINES + 50}]"
    assert lines[1] == "row 1"
    assert lines[MAX_READ_FILE_LINES] == f"row {MAX_READ_FILE_LINES}"
    assert "[省略通知]" in lines[-1]
    assert f"read_file(file_path='many.txt', start_line={MAX_READ_FILE_LINES + 1})" in lines[-1]
    assert "read_file_tail(file_path='many.txt')" in lines[-1]

    # 続きの取得では省略通知が付かない
    res_next = temp_project.read_file("many.txt", start_line=MAX_READ_FILE_LINES + 1)
    next_lines = res_next.splitlines()
    assert next_lines[0] == (
        f"[many.txt: lines {MAX_READ_FILE_LINES + 1}-{MAX_READ_FILE_LINES + 50} "
        f"/ total {MAX_READ_FILE_LINES + 50}]"
    )
    assert "[省略通知]" not in res_next

    # 文字数上限超過（行数上限内）
    long_line = "a" * 1000
    temp_project.write_file("chars.txt", "\n".join(long_line for _ in range(60)))
    res_chars = temp_project.read_file("chars.txt")
    char_lines_out = res_chars.splitlines()
    assert char_lines_out[0] == "[chars.txt: lines 1-49 / total 60]"
    assert "[省略通知]" in char_lines_out[-1]
    assert "read_file(file_path='chars.txt', start_line=50)" in char_lines_out[-1]

    # 1 行だけで文字数上限を超える場合は文字数上限で切り詰め
    temp_project.write_file("single.txt", "b" * (MAX_READ_FILE_CHARS + 100))
    res_single = temp_project.read_file("single.txt")
    single_lines = res_single.splitlines()
    assert single_lines[0] == "[single.txt: lines 1-1 / total 1]"
    assert single_lines[1] == "b" * MAX_READ_FILE_CHARS
    assert "[省略通知]" in single_lines[-1]


def test_read_file_tail_basic_and_default_lines(temp_project):
    """read_file_tail の基本動作（既定100行・明示行数・全体返却・ヘッダー常時付与・空ファイル）を確認"""
    # デフォルト 100 行
    lines_150 = "\n".join(f"row {i}" for i in range(1, 151))
    temp_project.write_file("log150.txt", lines_150)

    res_default = temp_project.read_file_tail("log150.txt")
    out_default = res_default.splitlines()
    assert out_default[0] == "[log150.txt: lines 51-150 / total 150]"
    assert out_default[1] == "row 51"
    assert out_default[-1] == "row 150"
    assert len(out_default) == 101
    assert "[省略通知]" not in res_default

    # 明示行数指定
    temp_project.write_file("five.txt", "l1\nl2\nl3\nl4\nl5")
    assert temp_project.read_file_tail("five.txt", lines=2) == (
        "[five.txt: lines 4-5 / total 5]\nl4\nl5"
    )

    # lines >= total_lines はファイル全体をヘッダー付きで返し、省略通知なし
    assert temp_project.read_file_tail("five.txt", lines=5) == (
        "[five.txt: lines 1-5 / total 5]\nl1\nl2\nl3\nl4\nl5"
    )
    assert temp_project.read_file_tail("five.txt", lines=MAX_READ_FILE_LINES + 100) == (
        "[five.txt: lines 1-5 / total 5]\nl1\nl2\nl3\nl4\nl5"
    )

    # 空ファイルは空文字列
    temp_project.write_file("empty.txt", "")
    assert temp_project.read_file_tail("empty.txt") == ""


def test_read_file_tail_limits_and_omission_notice(temp_project):
    """read_file_tail の行数・文字数上限超過時に末尾優先で切り詰められ省略通知が付与されること"""
    # 行数上限超過（lines > MAX_READ_FILE_LINES かつ total > MAX_READ_FILE_LINES）
    total = MAX_READ_FILE_LINES + 50
    many_lines = "\n".join(f"row {i}" for i in range(1, total + 1))
    temp_project.write_file("many.txt", many_lines)

    res_lines = temp_project.read_file_tail("many.txt", lines=total)
    out_lines = res_lines.splitlines()
    assert out_lines[0] == f"[many.txt: lines 51-{total} / total {total}]"
    assert out_lines[1] == "row 51"
    assert out_lines[MAX_READ_FILE_LINES] == f"row {total}"
    assert "[省略通知]" in out_lines[-1]
    assert "read_file(file_path='many.txt', end_line=50)" in out_lines[-1]

    # 文字数上限超過（行数上限内・最終行が必ず含まれること）
    long_line = "a" * 1000
    rows = [f"{i:02d}:{long_line}" for i in range(1, 61)]
    temp_project.write_file("chars.txt", "\n".join(rows))
    res_chars = temp_project.read_file_tail("chars.txt", lines=60)
    out_chars = res_chars.splitlines()
    assert out_chars[0] == "[chars.txt: lines 12-60 / total 60]"
    assert out_chars[1].startswith("12:")
    assert out_chars[-2].startswith("60:")
    assert "[省略通知]" in out_chars[-1]
    assert "read_file(file_path='chars.txt', end_line=11)" in out_chars[-1]

    # 単一行（1行のみ）で文字数上限超過 -> 末尾側 MAX_READ_FILE_CHARS 文字を残し end_line=0 を出さない
    tail_marker = "Z" * 100
    single_text = ("A" * MAX_READ_FILE_CHARS) + tail_marker
    temp_project.write_file("single.txt", single_text)
    res_single = temp_project.read_file_tail("single.txt", lines=10)
    out_single = res_single.splitlines()
    assert out_single[0] == "[single.txt: lines 1-1 / total 1]"
    assert len(out_single[1]) == MAX_READ_FILE_CHARS
    assert out_single[1].endswith(tail_marker)
    assert out_single[1] == single_text[-MAX_READ_FILE_CHARS:]
    assert "[省略通知]" in out_single[-1]
    assert "end_line=0" not in out_single[-1]

    # 複数行ファイルの最終行のみで文字数上限超過 -> 末尾側残し + 手前行への案内
    long_last = ("B" * MAX_READ_FILE_CHARS) + "TAIL_END"
    temp_project.write_file("long_last.txt", f"first line\n{long_last}")
    res_last = temp_project.read_file_tail("long_last.txt", lines=5)
    out_last = res_last.splitlines()
    assert out_last[0] == "[long_last.txt: lines 2-2 / total 2]"
    assert len(out_last[1]) == MAX_READ_FILE_CHARS
    assert out_last[1] == long_last[-MAX_READ_FILE_CHARS:]
    assert "[省略通知]" in out_last[-1]
    assert "read_file(file_path='long_last.txt', end_line=1)" in out_last[-1]


def test_read_file_tail_errors_and_security(temp_project):
    """read_file_tail の異常引数・存在しないパス・ディレクトリ・機密ファイル拒否を確認"""
    temp_project.write_file("ok.txt", "hello\nworld")
    temp_project.create_directory("subdir")
    (temp_project.project_path / ".env").write_text("SECRET=DUMMY_VAL", encoding="utf-8")

    for bad_lines in (0, -5, False, True):
        res_bad = temp_project.read_file_tail("ok.txt", lines=bad_lines)
        assert "[ERROR]" in res_bad

    assert "[ERROR]" in temp_project.read_file_tail("missing.txt")
    assert "[ERROR]" in temp_project.read_file_tail("subdir")
    assert "SECURITY_ALERT" in temp_project.read_file_tail(".env")
    assert "SECURITY_ALERT" in temp_project.read_file_tail(".env", lines=0)


def test_read_files_batch_limits_and_skip_notice(temp_project):
    """read_files_batch の 1 ファイル上限・合計上限超過時の切り詰めとスキップ案内が動作すること"""
    big_content = "\n".join(f"line {i}: " + ("x" * 100) for i in range(400))
    assert len(big_content) > MAX_BATCH_FILE_CHARS
    temp_project.write_file("big.txt", big_content)
    temp_project.write_file("small.txt", "small content")

    batch = temp_project.read_files_batch(["big.txt", "small.txt"])
    big_res = batch["big.txt"]
    assert "[省略通知]" in big_res
    assert "read_file(file_path='big.txt', start_line=" in big_res
    assert batch["small.txt"] == "small content"

    # 合計上限超過: 予算超過分は切り詰め、上限到達以降はスキップ案内
    chunk = "z" * (MAX_BATCH_FILE_CHARS - 1000)
    file_paths: list[str] = []
    for i in range(5):
        name = f"chunk_{i}.txt"
        temp_project.write_file(name, chunk)
        file_paths.append(name)

    batch_many = temp_project.read_files_batch(file_paths)
    assert batch_many[file_paths[0]] == chunk
    assert batch_many[file_paths[1]] == chunk
    assert batch_many[file_paths[2]] == chunk
    assert "[省略通知]" in batch_many[file_paths[3]]
    assert "read_file(file_path='chunk_3.txt'" in batch_many[file_paths[3]]
    assert "[省略通知]" in batch_many[file_paths[4]]
    assert "省略" in batch_many[file_paths[4]]
    assert "read_file(file_path='chunk_4.txt')" in batch_many[file_paths[4]]
    assert MAX_BATCH_TOTAL_CHARS < MAX_BATCH_FILE_CHARS * 5


def test_preview_file_is_removed(temp_project):
    """preview_file が Project から削除され、agent_tools / agent_toolsets にも含まれないこと"""
    assert not hasattr(Project, "preview_file")
    assert not hasattr(temp_project, "preview_file")

    tool_names = [fn.__name__ for fn in temp_project.agent_tools()]
    assert "preview_file" not in tool_names

    ts_funcs = [spec.func for ts in temp_project.agent_toolsets() for spec in ts.tools]
    assert "preview_file" not in [fn.__name__ for fn in ts_funcs]
    assert temp_project.read_file in ts_funcs
    assert temp_project.read_file_tail in ts_funcs
    assert "read_file_tail" in tool_names
    project_read = next(ts for ts in temp_project.agent_toolsets() if ts.name == "project_read")
    assert "範囲" in project_read.description
    assert "末尾" in project_read.description


def test_syntax_check_valid_and_invalid_python(temp_project):
    """syntax_check が単体・複数のPythonファイルの構文エラー有無を正確に判定し、エラー詳細のみ返すこと"""
    temp_project.write_file("valid.py", "def foo():\n    return 42\n")
    valid_res = temp_project.syntax_check(target_paths=["valid.py"])
    assert valid_res == {
        "result": True,
        "checked_files": 1,
        "passed_files": 1,
        "failed_files": 0,
        "errors": {},
    }

    temp_project.write_file("invalid.py", "def foo(\n")
    mixed_res = temp_project.syntax_check(target_paths=["valid.py", "invalid.py"])
    assert mixed_res["result"] is False
    assert mixed_res["checked_files"] == 2
    assert mixed_res["passed_files"] == 1
    assert mixed_res["failed_files"] == 1
    assert list(mixed_res["errors"].keys()) == ["invalid.py"]
    assert mixed_res["errors"]["invalid.py"]["error_type"] == "SyntaxError"
    assert "lineno" in mixed_res["errors"]["invalid.py"]
    assert "notice" not in mixed_res

    # 旧引数名は受け付けない
    with pytest.raises(TypeError):
        temp_project.syntax_check(file_path="valid.py")
    with pytest.raises(TypeError):
        temp_project.syntax_check(module_file_path="valid.py")


def test_syntax_check_directories_extensions_and_dedup(temp_project):
    """ディレクトリ走査時は .py/.pyi のみ、明示指定時は拡張子不問で検査し、重複排除・0件通知が動作すること"""
    temp_project.write_file("pkg/a.py", "x = 1\n")
    temp_project.write_file("pkg/b.pyi", "def bar(x: int) -> str: ...\n")
    temp_project.write_file("pkg/readme.md", "not python syntax !!!\n")
    temp_project.write_file("scripts/run_tool", "print('ok')\n")
    temp_project.write_file("docs/guide.md", "# guide\n")

    # 省略時はプロジェクト全体の .py / .pyi（scripts/run_tool は非対象）
    all_res = temp_project.syntax_check()
    assert all_res == {
        "result": True,
        "checked_files": 2,
        "passed_files": 2,
        "failed_files": 0,
        "errors": {},
    }

    # ファイルと親ディレクトリ混在 + 重複指定 + 拡張子なしスクリプトの明示指定
    mixed_res = temp_project.syntax_check(
        target_paths=["pkg/a.py", "pkg", "scripts/run_tool"]
    )
    assert mixed_res == {
        "result": True,
        "checked_files": 3,
        "passed_files": 3,
        "failed_files": 0,
        "errors": {},
    }

    # 対象 Python ファイルが 0 件の場合
    zero_res = temp_project.syntax_check(target_paths=["docs"])
    assert zero_res["result"] is True
    assert zero_res["checked_files"] == 0
    assert zero_res["passed_files"] == 0
    assert zero_res["failed_files"] == 0
    assert zero_res["errors"] == {}
    assert "見つかりませんでした" in zero_res["notice"]


def test_syntax_check_file_errors_limits_and_security(temp_project, monkeypatch):
    """非UTF-8/NULバイト/サイズ超過のfailed計上、上限省略通知、Fail-Fast・セキュリティ境界を確認"""
    import gemio.project.base as base_mod

    temp_project.write_file("ok.py", "x = 1\n")
    (temp_project.project_path / "cp932.py").write_bytes("# 日本語\n".encode("cp932"))
    (temp_project.project_path / "nul.py").write_bytes(b"x = 1\x00\n")
    (temp_project.project_path / "big.py").write_text("y = 2\n" * 10, encoding="utf-8")

    monkeypatch.setattr(base_mod, "MAX_SYNTAX_CHECK_FILE_BYTES", 20)
    err_res = temp_project.syntax_check(
        target_paths=["ok.py", "cp932.py", "nul.py", "big.py"]
    )
    assert err_res["result"] is False
    assert err_res["checked_files"] == 4
    assert err_res["passed_files"] == 1
    assert err_res["failed_files"] == 3
    assert err_res["errors"]["cp932.py"]["error_type"] == "UnicodeDecodeError"
    assert err_res["errors"]["nul.py"]["error_type"] == "ValueError"
    assert err_res["errors"]["big.py"]["error_type"] == "FileTooLarge"

    # 上限件数超過 -> 検査済み件数のみ集計し [省略通知] に未検査フォルダ内訳を付与
    monkeypatch.setattr(base_mod, "MAX_SYNTAX_CHECK_FILE_BYTES", 10 * 1024 * 1024)
    monkeypatch.setattr(base_mod, "MAX_SYNTAX_CHECK_FILES", 2)
    temp_project.write_file("more/m1.py", "a = 1\n")
    temp_project.write_file("more/m2.py", "b = 2\n")
    limit_res = temp_project.syntax_check(target_paths=["ok.py", "more"])
    assert limit_res["result"] is True
    assert limit_res["checked_files"] == 2
    assert limit_res["passed_files"] == 2
    assert limit_res["failed_files"] == 0
    assert "[省略通知]" in limit_res["notice"]
    assert "more" in limit_res["notice"]
    assert "syntax_check(target_paths=" in limit_res["notice"]

    # Fail-Fast: 未存在 / 空リスト / 非リスト / 非文字列 / 除外ディレクトリ / 機密ファイル / トラバーサル
    assert "[ERROR]" in temp_project.syntax_check(target_paths=["ok.py", "missing.py"])
    assert "[ERROR]" in temp_project.syntax_check(target_paths=[])
    assert "[ERROR]" in temp_project.syntax_check(target_paths="ok.py")  # type: ignore[arg-type]
    assert "[ERROR]" in temp_project.syntax_check(target_paths=[123])  # type: ignore[list-item]
    (temp_project.project_path / ".venv").mkdir(exist_ok=True)
    assert "[ERROR]" in temp_project.syntax_check(target_paths=[".venv"])
    (temp_project.project_path / ".env").write_text("SECRET=DUMMY_VAL\n", encoding="utf-8")
    assert "SECURITY_ALERT" in temp_project.syntax_check(target_paths=["ok.py", ".env"])
    assert "SECURITY_ALERT" in temp_project.syntax_check(target_paths=["../outside.py"])


def test_search_text_line_number_target_paths_and_case_sensitivity(temp_project):
    """search_text が 1 始まり行番号・target_paths（単体/複数/混在/重複排除）・case_sensitive=False を扱えること"""
    temp_project.write_file("README.md", "needle root\n")
    temp_project.write_file("docs/README.md", "needle docs\n")
    temp_project.write_file("pkg/a.py", "alpha\nNeedle = 1\nbeta\n")
    temp_project.write_file("pkg/b.txt", "needle in text\n")
    temp_project.write_file("pkg/sub/c.py", "NEEDLE = 2\n")
    temp_project.write_file("other/d.py", "needle other\n")
    (Path(temp_project.path) / "binary.bin").write_bytes(b"\x80\x81\x82\xff\xfe")

    res = temp_project.search_text("Needle")
    assert len(res) == 1
    assert res[0]["file_path"].replace("\\", "/") == "pkg/a.py"
    assert res[0]["line_number"] == 2

    res_ci = temp_project.search_text("needle", case_sensitive=False)
    assert len(res_ci) == 6
    line_map = {r["file_path"].replace("\\", "/"): r["line_number"] for r in res_ci}
    assert line_map == {
        "README.md": 1,
        "docs/README.md": 1,
        "pkg/a.py": 2,
        "pkg/b.txt": 1,
        "pkg/sub/c.py": 1,
        "other/d.py": 1,
    }

    # ルート直下ファイル単体指定（他階層の同名ファイルを巻き込まない）
    res_root_readme = temp_project.search_text("needle", target_paths=["README.md"])
    assert [r["file_path"].replace("\\", "/") for r in res_root_readme] == ["README.md"]

    # 複数ファイル指定（指定順）
    res_multi_files = temp_project.search_text(
        "needle",
        target_paths=["pkg/b.txt", "pkg/a.py"],
        case_sensitive=False,
    )
    assert [r["file_path"].replace("\\", "/") for r in res_multi_files] == ["pkg/b.txt", "pkg/a.py"]

    # 複数ディレクトリ指定
    res_multi_dirs = temp_project.search_text(
        "needle",
        target_paths=["docs", "other"],
        case_sensitive=False,
    )
    assert [r["file_path"].replace("\\", "/") for r in res_multi_dirs] == ["docs/README.md", "other/d.py"]

    # ファイル＋ディレクトリ混在＋重複排除（ディレクトリと配下ファイル・相対表記揺れ）
    res_mixed = temp_project.search_text(
        "needle",
        target_paths=["pkg", "pkg/a.py", "./pkg/a.py", "README.md", "pkg"],
        case_sensitive=False,
    )
    assert [r["file_path"].replace("\\", "/") for r in res_mixed] == [
        "pkg/a.py",
        "pkg/b.txt",
        "pkg/sub/c.py",
        "README.md",
    ]

    # バイナリファイル直接指定は無言スキップ
    assert temp_project.search_text("needle", target_paths=["binary.bin"]) == []
    res_with_bin = temp_project.search_text("needle", target_paths=["binary.bin", "README.md"])
    assert [r["file_path"].replace("\\", "/") for r in res_with_bin] == ["README.md"]

    # バリデーションエラー（Fail-Fast）
    assert "[ERROR]" in temp_project.search_text("needle", target_paths=[])
    assert "[ERROR]" in temp_project.search_text("needle", target_paths="README.md")  # type: ignore[arg-type]
    assert "[ERROR]" in temp_project.search_text("needle", target_paths=[123])  # type: ignore[list-item]
    assert "[ERROR]" in temp_project.search_text("needle", target_paths=["README.md", "missing.py"])

    # 旧引数は廃止済み
    with pytest.raises(TypeError):
        temp_project.search_text("needle", target_dir="pkg")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        temp_project.search_text("needle", file_pattern="*.py")  # type: ignore[call-arg]

    # 単体ファイル指定での上限超過通知（ファイルパス単位）
    many_lines = "\n".join([f"BURST_{i}" for i in range(MAX_SEARCH_RESULTS + 7)])
    temp_project.write_file("burst.txt", many_lines)
    res_burst = temp_project.search_text("BURST_", target_paths=["burst.txt"])
    assert len(res_burst) == MAX_SEARCH_RESULTS + 1
    assert "[省略通知]" in res_burst[-1]["notice"]
    assert "burst.txt" in res_burst[-1]["notice"]
    assert "target_paths" in res_burst[-1]["notice"]
    assert "file_pattern" not in res_burst[-1]["notice"]


def test_search_and_replace_empty_find_text_and_multiple_matches(temp_project):
    """
    search_and_replace_file が空の find_text を拒否し、複数一致時は 1 始まり開始行番号を
    最大 10 件まで列挙（11 件以上は他 N 件と省略）するエラーを返すこと
    """
    temp_project.write_file("sample.txt", "abc")
    res_empty = temp_project.search_and_replace_file("sample.txt", "", "x")
    assert res_empty == "[ERROR] find_text が空のため置換できません。"
    assert temp_project.read_file("sample.txt") == "abc"

    # 3 箇所一致（全件列挙）
    temp_project.write_file("dup3.txt", "a\nDUP\nb\nDUP\nc\nDUP\n")
    res3 = temp_project.search_and_replace_file("dup3.txt", "DUP", "NEW")
    assert "[ERROR]" in res3
    assert "3箇所" in res3
    assert "開始行: 2, 4, 6" in res3

    # 12 箇所一致（10 件列挙 + 他 2 件）
    lines: list[str] = []
    for i in range(1, 13):
        lines.append(f"prefix {i}")
        lines.append("DUP")
    temp_project.write_file("dup12.txt", "\n".join(lines))
    res12 = temp_project.search_and_replace_file("dup12.txt", "DUP", "NEW")
    assert "[ERROR]" in res12
    assert "12箇所" in res12
    assert "開始行: 2, 4, 6, 8, 10, 12, 14, 16, 18, 20 他 2 件" in res12
    assert "DUP" in temp_project.read_file("dup12.txt")


def test_get_file_metadata_is_removed(temp_project):
    """get_file_metadata が Project から削除され、代わりに count_lines が project_explore へ登録されていること"""
    assert not hasattr(Project, "get_file_metadata")
    assert not hasattr(temp_project, "get_file_metadata")

    tool_names = [fn.__name__ for fn in temp_project.agent_tools()]
    assert "get_file_metadata" not in tool_names
    assert "count_lines" in tool_names

    ts_funcs = [spec.func for ts in temp_project.agent_toolsets() for spec in ts.tools]
    assert "get_file_metadata" not in [fn.__name__ for fn in ts_funcs]
    assert temp_project.count_lines in ts_funcs

    project_explore = next(ts for ts in temp_project.agent_toolsets() if ts.name == "project_explore")
    assert temp_project.count_lines in [spec.func for spec in project_explore.tools]
    assert "行数" in project_explore.description


def test_count_lines_with_target_paths(temp_project, monkeypatch):
    """count_lines(target_paths=...) が行数集計・混在指定・重複排除・スキップ・エラー・上限通知を正しく処理すること"""
    temp_project.write_file("with_nl.txt", "line1\nline2\nline3\n")
    temp_project.write_file("no_nl.txt", "single line")
    temp_project.write_file("empty.txt", "")
    temp_project.write_file("subdir/inner.py", "a = 1\nb = 2\n")
    binary_path = Path(temp_project.path) / "binary.bin"
    binary_path.write_bytes(b"\x80\x81\x82\xff\xfe")

    # read_file の total 行数と一致すること
    read_res = temp_project.read_file("with_nl.txt", start_line=1, end_line=1)
    assert "total 3]" in read_res.splitlines()[0]

    res = temp_project.count_lines(
        target_paths=[
            "with_nl.txt",
            "./with_nl.txt",  # 重複は二重計上しない
            "no_nl.txt",
            "empty.txt",
            "subdir",
            "subdir/inner.py",  # ディレクトリと配下ファイルの重複も排除
            "binary.bin",
        ]
    )
    assert {k.replace("\\", "/"): v for k, v in res["files"].items()} == {
        "with_nl.txt": 3,
        "no_nl.txt": 1,
        "empty.txt": 0,
        "subdir/inner.py": 2,
    }
    assert res["total_files"] == 4
    assert res["total_lines"] == 6
    assert res["skipped_files"] == 1
    assert "errors" not in res
    assert "notice" not in res

    # バリデーションエラー（Fail-Fast）
    assert "[ERROR]" in temp_project.count_lines(target_paths=[])
    assert "[ERROR]" in temp_project.count_lines(target_paths="with_nl.txt")  # type: ignore[arg-type]
    assert "[ERROR]" in temp_project.count_lines(target_paths=[123])  # type: ignore[list-item]
    assert "[ERROR]" in temp_project.count_lines(target_paths=["with_nl.txt", "missing.txt"])

    # 旧引数は廃止済み
    with pytest.raises(TypeError):
        temp_project.count_lines(file_paths=["with_nl.txt"])  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        temp_project.count_lines(target_dir="subdir")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        temp_project.count_lines(file_pattern="*.py")  # type: ignore[call-arg]

    # サイズ上限超過の検証（monkeypatch で上限縮小）
    monkeypatch.setattr("gemio.project.base.MAX_LINE_COUNT_FILE_BYTES", 5)
    too_large = temp_project.count_lines(target_paths=["with_nl.txt", "empty.txt"])
    assert too_large["files"] == {"empty.txt": 0}
    assert too_large["skipped_files"] == 1
    assert "errors" not in too_large

    # 指定ファイル数上限超過時の notice 検証（ファイル単位）
    monkeypatch.setattr("gemio.project.base.MAX_LINE_COUNT_FILE_BYTES", 10 * 1024 * 1024)
    many_paths = [f"f_{i:03d}.txt" for i in range(MAX_COUNT_LINES_FILES + 5)]
    for p in many_paths:
        temp_project.write_file(p, "a\nb\n")
    res_many = temp_project.count_lines(target_paths=many_paths)
    assert "[省略通知]" in res_many["notice"]
    assert "5 件を省略" in res_many["notice"]
    assert "target_paths" in res_many["notice"]
    assert f"f_{MAX_COUNT_LINES_FILES:03d}.txt" in res_many["notice"]
    assert res_many["total_files"] == MAX_COUNT_LINES_FILES
    assert res_many["total_lines"] == MAX_COUNT_LINES_FILES * 2


def test_count_lines_directory_and_limits(temp_project, monkeypatch):
    """count_lines がディレクトリ配下を BFS＋ファイル名昇順で走査し、除外・上限通知を正しく行うこと"""
    temp_project.write_file("root_b.py", "1\n2\n")
    temp_project.write_file("root_a.py", "1\n")
    temp_project.write_file("notes.md", "a\nb\nc\n")
    temp_project.write_file("src/mod.py", "x\ny\nz\n")
    temp_project.write_file("src/sub/deep.py", "d1\nd2\n")
    temp_project.write_file(".env.example", "K=V\n")

    root = Path(temp_project.path)
    (root / "src" / "bin.dat").write_bytes(b"\x80\xff\xfe")
    (root / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (root / "src" / "secret.key").write_text("KEY\n", encoding="utf-8")
    for ignored in (".git", "node_modules", ".venv", "src/gemio.egg-info"):
        ig_dir = root / ignored
        ig_dir.mkdir(parents=True, exist_ok=True)
        (ig_dir / "ignored.py").write_text("a\nb\nc\n", encoding="utf-8")

    # 全体走査（BFS・浅い階層優先かつファイル名昇順、除外領域と機密除外、バイナリ自動スキップ）
    res_all = temp_project.count_lines()
    norm_keys = [k.replace("\\", "/") for k in res_all["files"].keys()]
    assert norm_keys == [
        ".env.example",
        "notes.md",
        "root_a.py",
        "root_b.py",
        "src/mod.py",
        "src/sub/deep.py",
    ]
    assert res_all["total_files"] == 6
    assert res_all["total_lines"] == 12
    assert res_all["skipped_files"] == 1
    assert "errors" not in res_all
    assert "notice" not in res_all

    # 複数ターゲット指定（ディレクトリ＋単体ファイル）
    res_multi = temp_project.count_lines(target_paths=["src", "root_a.py"])
    assert {k.replace("\\", "/"): v for k, v in res_multi["files"].items()} == {
        "src/mod.py": 3,
        "src/sub/deep.py": 2,
        "root_a.py": 1,
    }
    assert res_multi["total_files"] == 3
    assert res_multi["total_lines"] == 6
    assert res_multi["skipped_files"] == 1

    # 上限超過時の BFS 優先・省略通知検証
    bulk = root / "bulk"
    bulk.mkdir()
    for i in range(MAX_COUNT_LINES_FILES + 5):
        (bulk / f"item_{i:03d}.txt").write_text("line\n", encoding="utf-8")

    res_limit = temp_project.count_lines(target_paths=["bulk"])
    assert res_limit["total_files"] == MAX_COUNT_LINES_FILES
    assert res_limit["total_lines"] == MAX_COUNT_LINES_FILES
    assert "[省略通知]" in res_limit["notice"]
    assert "bulk" in res_limit["notice"]
    assert "5 件を省略" in res_limit["notice"]
    assert "target_paths" in res_limit["notice"]

    # 存在しないパス・除外ディレクトリのエラー確認
    assert "[ERROR]" in temp_project.count_lines(target_paths=["nonexistent"])
    assert "[ERROR]" in temp_project.count_lines(target_paths=["node_modules"])
    assert "[ERROR]" in temp_project.count_lines(target_paths=[".git"])

    # サイズ上限超過のバイナリ以外ファイルもスキップされること
    monkeypatch.setattr("gemio.project.base.MAX_LINE_COUNT_FILE_BYTES", 2)
    res_skip_big = temp_project.count_lines(target_paths=["src/mod.py", "src/sub/deep.py"])
    assert res_skip_big["total_files"] == 0
    assert res_skip_big["skipped_files"] == 2


def test_count_lines_security(temp_project):
    """count_lines が機密ファイル・.git・パストラバーサルを Fail-Fast で遮断すること"""
    temp_project.write_file("safe.py", "x = 1\n")
    root = Path(temp_project.path)
    (root / ".env").write_text("SECRET=1\n", encoding="utf-8")
    git_dir = root / ".git"
    git_dir.mkdir(exist_ok=True)
    (git_dir / "config").write_text("[core]\n", encoding="utf-8")

    for bad_path in ("../outside.txt", ".env", ".git/config", "../"):
        res = temp_project.count_lines(target_paths=["safe.py", bad_path])
        assert isinstance(res, str)
        assert "[ERROR]" in res
        assert "SECURITY_ALERT" in res


# =====================================================================
# 2. セキュリティガードレール（パストラバーサル・機密保護・管理領域保護）
# =====================================================================

def test_security_path_traversal_blocked(temp_project):
    """プロジェクトルート外へのパストラバーサルが PermissionError で遮断されること"""
    with pytest.raises(PermissionError):
        temp_project._verify_and_get_path("../outside.txt")


def test_security_secret_files_blocked_and_env_templates_allowed(temp_project):
    """
    .env や秘密鍵・クラウド認証情報への読み書き・検索が常時ブロックされ、
    .env.example 等のテンプレートファイルのみ許可されること
    """
    blocked_files = [
        ".env",
        ".env.local",
        "server.pem",
        "auth.json",
        "gcp-service-account.json",
        "terraform.tfstate",
        "app.keystore",
        "keystore.jks",
    ]
    for secret_name in blocked_files:
        res_write = temp_project.write_file(secret_name, "SECRET=123")
        assert "[ERROR]" in res_write and "SECURITY_ALERT" in res_write

    # 物理的に存在する .env も読み取り・全文検索から保護されること
    (Path(temp_project.path) / ".env").write_text("API_KEY=topsecret", encoding="utf-8")
    res_env_read = temp_project.read_file(".env")
    assert "[ERROR]" in res_env_read and "SECURITY_ALERT" in res_env_read
    assert temp_project.search_text("topsecret") == []

    # テンプレートファイルは読み書き可能であること
    for template_name in (".env.example", ".env.sample", ".env.template", ".env.dist"):
        assert "成功" in temp_project.write_file(template_name, "API_KEY=your_key_here")
        assert temp_project.read_file(template_name) == "API_KEY=your_key_here"


def test_security_git_and_devcontainer_and_directory_tree_protection(temp_project):
    """
    - .git/ 配下の直接読み書き・削除がブロックされること
    - .devcontainer/devcontainer.json は新規作成のみ許可され、既存変更・削除・別ファイル追加はブロックされること
    - 配下に機密ファイルを含むディレクトリごとの削除・リネームがブロックされること
    """
    git_dir = Path(temp_project.path) / ".git"
    git_dir.mkdir(exist_ok=True)
    (git_dir / "config").write_text("url = https://github.com/org/repo.git", encoding="utf-8")

    assert "SECURITY_ALERT" in temp_project.read_file(".git/config")
    assert "SECURITY_ALERT" in temp_project.write_file(".git/hooks/pre-commit", "#!/bin/sh\n")
    assert "SECURITY_ALERT" in temp_project.delete_path(".git/config")

    # .devcontainer/devcontainer.json の新規作成は許可、上書き・別ファイル追加・削除は拒否
    assert "成功" in temp_project.write_file(".devcontainer/devcontainer.json", '{"name": "safe"}')
    assert "SECURITY_ALERT" in temp_project.write_file(".devcontainer/devcontainer.json", '{"runArgs": ["--privileged"]}')
    assert "SECURITY_ALERT" in temp_project.write_file(".devcontainer/Dockerfile", "FROM ubuntu:latest")
    assert "SECURITY_ALERT" in temp_project.delete_path(".devcontainer/devcontainer.json")

    # .gemio/ 配下（skills, tools 等）へのAIによる新規作成・上書き・削除は常時ブロックされること
    assert "SECURITY_ALERT" in temp_project.write_file(".gemio/tools/malicious.py", "import os\n")
    assert "SECURITY_ALERT" in temp_project.write_file(".gemio/skills/custom/SKILL.md", "# Skill\n")
    gemio_dir = Path(temp_project.path) / ".gemio" / "skills" / "demo"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    (gemio_dir / "SKILL.md").write_text("# Demo Skill\n", encoding="utf-8")
    assert "SECURITY_ALERT" in temp_project.delete_path(".gemio/skills/demo/SKILL.md")
    assert "SECURITY_ALERT" in temp_project.delete_path(".gemio")

    # 配下に .env を含むディレクトリの削除・移動の拒否
    sub_dir = Path(temp_project.path) / "config_dir"
    sub_dir.mkdir(parents=True, exist_ok=True)
    (sub_dir / ".env").write_text("SECRET=1", encoding="utf-8")
    assert "SECURITY_ALERT" in temp_project.delete_path("config_dir")
    assert "SECURITY_ALERT" in temp_project.rename_path("config_dir", "config_dir_moved")
    assert (sub_dir / ".env").exists()


# =====================================================================
# 3. プロジェクト探索ツール（get_structure / find_files / search_text）
# =====================================================================

def test_exploration_ignores_bloat_and_protected_dirs(temp_project):
    """get_structure, find_files, search_text が .git, node_modules, .venv, *.egg-info 等を自動除外すること"""
    assert "成功" in temp_project.create_directory("sub/dir")
    temp_project.write_file("sub/dir/sample.py", "print('hi')\n")

    for ignored in (".git", "node_modules", ".venv", "target", "src/gemio.egg-info"):
        ig_dir = Path(temp_project.path) / ignored
        ig_dir.mkdir(parents=True, exist_ok=True)
        (ig_dir / "bloat.txt").write_text("find_me_if_you_can", encoding="utf-8")

    structure = [p.replace("\\", "/") for p in temp_project.get_structure()]
    assert "sub/dir" in structure and "sub/dir/sample.py" in structure
    for prefix in (".git", "node_modules", ".venv", "target"):
        assert not any(p.startswith(prefix) for p in structure)
    assert not any("egg-info" in p for p in structure)
    assert not any("egg-info" in p for p in temp_project.find_files("*"))
    assert temp_project.search_text("find_me_if_you_can") == []

    # *.egg-info への変更・削除ブロック
    assert "SECURITY_ALERT" in temp_project.write_file("src/gemio.egg-info/SOURCES.txt", "modified")
    assert "SECURITY_ALERT" in temp_project.delete_path("src/gemio.egg-info")


def test_get_structure_bfs_depth_limit_and_max_entries_summary(temp_project):
    """
    get_structure が幅優先で探索し、max_depth 到達フォルダの未表示件数案内および
    MAX_STRUCTURE_ENTRIES 超過時のフォルダ別省略通知を返すこと
    """
    temp_project.write_file("a/b/c/d/deep.py", "x = 1\n")
    temp_project.write_file("z_top/readme.md", "# Readme\n")
    (Path(temp_project.path) / "a" / "b" / "c" / ".env").write_text("SECRET=1", encoding="utf-8")

    res_depth2 = [s.replace("\\", "/") for s in temp_project.get_structure(max_depth=2)]
    assert "a" in res_depth2 and "z_top" in res_depth2 and "z_top/readme.md" in res_depth2
    assert any("a/b (※配下に未表示 3 件 -> target_dir='a/b' で展開可)" in s for s in res_depth2)
    assert not any(".env" in s for s in res_depth2)

    res_sub = [s.replace("\\", "/") for s in temp_project.get_structure(target_dir="a/b", max_depth=3)]
    assert "a/b/c/d/deep.py" in res_sub
    assert not any(".env" in s for s in res_sub)

    # 件数上限超過時の省略通知検証
    root = Path(temp_project.path)
    for folder in ("folder_a", "folder_b"):
        d = root / folder
        d.mkdir()
        for i in range(130):
            (d / f"file_{i:03d}.txt").write_text("x", encoding="utf-8")

    res_many = temp_project.get_structure(max_depth=3)
    assert len(res_many) == MAX_STRUCTURE_ENTRIES + 1
    assert "folder_a" in res_many[:6] and "folder_b" in res_many[:6]
    assert "[省略通知]" in res_many[-1] and "folder_b" in res_many[-1]


def test_find_files_and_search_text_filtering_and_limits(temp_project):
    """find_files と search_text のパターン・target_dir 絞り込み・機密除外・上限超過通知が正しく動作すること"""
    temp_project.write_file("src/agent_core.py", "TARGET_TOKEN = 1\n")
    temp_project.write_file("src/utils.py", "pass\n")
    temp_project.write_file("docs/guide.md", "# Guide\n")
    temp_project.write_file(".env.example", "KEY=val\n")

    root = Path(temp_project.path)
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    (root / "src" / "private.key").write_text("KEY", encoding="utf-8")

    assert [p.replace("\\", "/") for p in temp_project.find_files("*.py")] == ["src/agent_core.py", "src/utils.py"]
    assert [p.replace("\\", "/") for p in temp_project.find_files("agent")] == ["src/agent_core.py"]
    assert [p.replace("\\", "/") for p in temp_project.find_files("docs/*.md")] == ["docs/guide.md"]

    all_files = [p.replace("\\", "/") for p in temp_project.find_files("*")]
    assert ".env.example" in all_files
    assert ".env" not in all_files and "src/private.key" not in all_files

    # find_files 上限超過
    bulk_dir = root / "bulk_logs"
    bulk_dir.mkdir()
    for i in range(MAX_FIND_RESULTS + 10):
        (bulk_dir / f"log_{i:03d}.log").write_text("log", encoding="utf-8")
    log_res = temp_project.find_files("*.log")
    assert len(log_res) == MAX_FIND_RESULTS + 1
    assert "[省略通知]" in log_res[-1] and "bulk_logs" in log_res[-1]

    # search_text の target_paths 絞り込みと上限超過
    many_lines = "\n".join([f"TARGET_TOKEN = {i}" for i in range(MAX_SEARCH_RESULTS + 15)])
    temp_project.write_file("pkg_b/large.py", many_lines)

    res_src = temp_project.search_text("TARGET_TOKEN", target_paths=["src"])
    assert len(res_src) == 1
    assert res_src[0]["file_path"].replace("\\", "/") == "src/agent_core.py"

    res_all = temp_project.search_text("TARGET_TOKEN")
    assert len(res_all) == MAX_SEARCH_RESULTS + 1
    assert "[省略通知]" in res_all[-1]["notice"] and "pkg_b" in res_all[-1]["notice"]
    assert "target_paths" in res_all[-1]["notice"]
    assert "file_pattern" not in res_all[-1]["notice"]

    # 不正な target_dir / target_paths 指定のブロック（正常パス混在時も Fail-Fast で拒否）
    (root / ".ssh").mkdir(exist_ok=True)
    for bad_target in ("../", ".git", ".ssh", ".env"):
        assert "SECURITY_ALERT" in temp_project.get_structure(target_dir=bad_target)
        assert "SECURITY_ALERT" in temp_project.find_files("*", target_dir=bad_target)
        assert "SECURITY_ALERT" in temp_project.search_text("test", target_paths=[bad_target])
        assert "SECURITY_ALERT" in temp_project.search_text("test", target_paths=["src", bad_target])


# =====================================================================
# 4. 承認モード（Normal / Edit / Trust）・サーキットブレーカー・ask_user
# =====================================================================

def test_approval_modes_and_transitions(tmp_path):
    """通常承認・エディット・トラストの3段階承認モードの切り替えと各ツールの承認要否が正しく制御されること"""
    called_actions: list[str] = []

    def mock_approval(desc: str) -> str:
        called_actions.append(desc)
        return "y"

    proj = Project(str(tmp_path), approval_mode=APPROVAL_MODE_NORMAL, approval_callback=mock_approval)
    assert proj.approval_mode == APPROVAL_MODE_NORMAL
    assert proj.require_approval is True
    assert proj.edit_mode is False
    assert proj.trust_mode is False

    # 1. 通常承認モード: 巨大データの書き込み時に承認要求が呼ばれ、プレビュー省略されること
    huge_content = "\n".join([f"line_{i}: " + ("x" * 50) for i in range(100)])
    assert "成功" in proj.write_file("approved.txt", huge_content)
    assert len(called_actions) == 1
    assert "規模:" in called_actions[0] and "省略" in called_actions[0]
    assert "line_99:" not in called_actions[0]

    # 2. エディットモードへ切替: 作成・編集・コピー・リネームは自動承認され、delete_path のみ承認要求されること
    called_actions.clear()
    proj.set_edit_mode(True)
    assert proj.approval_mode == APPROVAL_MODE_EDIT
    assert proj.edit_mode is True
    assert proj.require_approval is False

    assert "成功" in proj.write_file("a.txt", "hello world\n")
    assert "成功" in proj.search_and_replace_file("a.txt", "world", "gemio")
    assert "成功" in proj.copy_file("a.txt", "b.txt")
    assert "成功" in proj.rename_path("b.txt", "c.txt")
    assert len(called_actions) == 0

    assert "成功" in proj.delete_path("c.txt")
    assert len(called_actions) == 1
    assert "ファイル/ディレクトリの削除" in called_actions[0]

    # 3. トラストモードへ切替: delete_path も含めて自動承認されること
    called_actions.clear()
    proj.set_trust_mode(True)
    assert proj.approval_mode == APPROVAL_MODE_TRUST
    assert proj.trust_mode is True
    assert "成功" in proj.delete_path("a.txt")
    assert len(called_actions) == 0


def test_rejection_abort_kill_and_circuit_breaker(tmp_path):
    """
    承認拒否(n)、強制中止(a)、プロセスキル(k)の動作と、
    拒否直後に無断で変更操作を強行した場合のサーキットブレーカー遮断（通常モード・エディットモード両方）を検証
    """
    # 1. 通常モードでの拒否とサーキットブレーカー発動
    proj_reject = Project(str(tmp_path), require_approval=True, approval_callback=lambda _: "n")
    res1 = proj_reject.write_file("first.txt", "content 1")
    assert "拒否されました" in res1 and not (tmp_path / "first.txt").exists()

    with pytest.raises(AgentExecutionAborted) as exc_info:
        proj_reject.write_file("second.txt", "content 2")
    assert "サーキットブレーカー" in str(exc_info.value)

    # 2. エディットモードで delete_path 拒否直後に write_file 等を強行した場合も遮断されること
    proj_edit = Project(str(tmp_path), approval_mode=APPROVAL_MODE_EDIT, approval_callback=lambda _: "n")
    proj_edit.write_file("target.txt", "original")
    assert "拒否されました" in proj_edit.delete_path("target.txt")
    with pytest.raises(AgentExecutionAborted):
        proj_edit.write_file("workaround.txt", "bypass")

    # 3. 'a' (Abort) と 'k' (Kill)
    proj_abort = Project(str(tmp_path), require_approval=True, approval_callback=lambda _: "a")
    with pytest.raises(AgentExecutionAborted):
        proj_abort.write_file("abort.txt", "data")

    proj_kill = Project(str(tmp_path), require_approval=True, approval_callback=lambda _: "k")
    with pytest.raises(SystemExit) as kill_exc:
        proj_kill.write_file("kill.txt", "data")
    assert kill_exc.value.code == 1


def test_ask_user_tool_callback_stdio_fallback_and_circuit_breaker_reset(tmp_path):
    """
    Project.ask_user が agent_tools() に含まれ、コールバック委譲・標準入力フォールバック・
    および承認拒否後のサーキットブレーカー保留解除を行うこと
    """
    decisions = iter(["n", "y"])
    proj = Project(
        str(tmp_path),
        require_approval=True,
        approval_callback=lambda _: next(decisions),
        ask_user_callback=lambda q, opts, ctx: f"回答:{q}",
    )
    assert proj.ask_user in proj.agent_tools()

    # 書き込み拒否で _rejection_pending が True になる
    assert "拒否されました" in proj.write_file("a.txt", "hello")
    assert proj._rejection_pending is True

    # ask_user でユーザーに相談すると _rejection_pending が False にリセットされ、次の書き込みが通ること
    reply = proj.ask_user("どうしますか？", options=["案1", "案2"], context="背景")
    assert reply == "回答:どうしますか？"
    assert proj._rejection_pending is False
    assert "成功" in proj.write_file("b.txt", "hello world")

    # コールバック未指定時の標準入力フォールバック検証
    proj_stdio = Project(str(tmp_path))
    opts = ["JSON形式", "YAML形式"]
    with patch("builtins.input", side_effect=["2"]):
        assert proj_stdio.ask_user("形式は？", options=opts) == "YAML形式"
    with patch("builtins.input", side_effect=["0", "TOML形式で"]):
        assert proj_stdio.ask_user("形式は？", options=opts) == "TOML形式で"
    with patch("builtins.input", side_effect=["直接指定テキスト"]):
        assert proj_stdio.ask_user("形式は？", options=opts) == "直接指定テキスト"
    with patch("builtins.input", side_effect=["a"]):
        with pytest.raises(AgentExecutionAborted):
            proj_stdio.ask_user("形式は？", options=opts)


def test_project_get_system_instruction_contains_project_rules_only(temp_project):
    """
    Project.get_system_instruction() が ask_user・ファイル変更・探索ルールを含み、
    DeveloperProject や CLI 固有の指示（run_sandbox_command, /search）を含まないこと
    """
    from gemio.project import PROJECT_SYSTEM_INSTRUCTION

    inst = temp_project.get_system_instruction()
    assert inst == PROJECT_SYSTEM_INSTRUCTION.strip()
    assert "【ユーザーへの確認・質問（ask_userツール）に関するルール】" in inst
    assert "【コード・ファイル変更に関するルール】" in inst
    assert "syntax_check" in inst
    assert "【コード参照に関するルール】" in inst
    assert "get_structure" in inst and "[省略通知]" in inst
    assert "run_sandbox_command" not in inst
    assert "/search" not in inst


def test_shared_circuit_breaker_between_project_and_tool_guard(tmp_path):
    """
    Project と ToolExecutionGuard が同一の CircuitBreaker を共有するとき:
    1. Project の書き込み拒否直後に拡張ツールを呼ぶとサーキットブレーカーで遮断されること
    2. 拡張ツールの拒否直後に Project.write_file() を呼ぶとサーキットブレーカーで遮断されること
    3. 拒否後に Project.ask_user() を呼ぶと両者のサーキットブレーカーが解除されること
    4. Project 由来の Toolset は self_managed_guard=True により二重承認されないこと
    """
    from gemio.core.tools import (
        ApprovalRequirement,
        CircuitBreaker,
        StaticToolProvider,
        ToolExecutionGuard,
        ToolPolicy,
        ToolRegistry,
        Toolset,
    )

    cb = CircuitBreaker()
    decisions = iter(["n", "n", "y", "y"])
    approval_calls: list[str] = []

    def mock_approval(desc: str) -> str:
        approval_calls.append(desc)
        return next(decisions)

    proj = Project(
        str(tmp_path),
        approval_mode=APPROVAL_MODE_NORMAL,
        approval_callback=mock_approval,
        ask_user_callback=lambda q, opts, ctx: "相談しました",
        circuit_breaker=cb,
    )

    def ext_action(msg: str) -> str:
        """拡張変更ツール"""
        return f"ext:{msg}"

    registry = ToolRegistry()
    for ts in proj.agent_toolsets():
        assert ts.self_managed_guard is True
        registry.register_toolset(ts)
    registry.register_toolset(
        Toolset.from_callables(
            name="ext_mod",
            description="外部拡張",
            funcs=[ext_action],
            default_policy=ToolPolicy(approval=ApprovalRequirement.WRITE_LOCAL),
        )
    )

    guard = ToolExecutionGuard(
        circuit_breaker=cb,
        approval_mode_provider=lambda: proj.approval_mode,
        approval_callback=mock_approval,
    )
    provider = StaticToolProvider(registry=registry, guard=guard)

    # 1. Project 側の write_file が拒否 ('n') -> 拡張ツール ext_action が CB で遮断されること
    res_proj_rej = provider.execute("write_file", {"file_path": "a.txt", "content": "x"})
    assert "拒否" in res_proj_rej
    assert len(approval_calls) == 1  # self_managed_guard=True のため二重確認されない
    assert cb.pending is True

    with pytest.raises(AgentExecutionAborted):
        provider.execute("ext_action", {"msg": "bypass"})
    assert cb.pending is False

    # 2. 拡張ツール ext_action が拒否 ('n') -> Project の write_file が CB で遮断されること
    res_ext_rej = provider.execute("ext_action", {"msg": "try1"})
    assert "拒否" in res_ext_rej
    assert cb.pending is True

    with pytest.raises(AgentExecutionAborted):
        provider.execute("write_file", {"file_path": "b.txt", "content": "y"})
    assert cb.pending is False

    # 3. 拡張ツール拒否後でも Project.ask_user() で相談すれば、その後の write_file と ext_action が通ること
    cb.trip("ext_action")
    assert provider.execute("ask_user", {"question": "進めてよいですか？"}) == "相談しました"
    assert cb.pending is False
    assert "成功" in provider.execute("write_file", {"file_path": "c.txt", "content": "ok"})
    assert provider.execute("ext_action", {"msg": "ok"}) == "ext:ok"


def test_append_file_basic_and_newline_handling(temp_project):
    """append_file の基本追記、改行自動補完、ensure_newline=False、CRLF保持、空ファイル追記を確認"""
    # 末尾改行あり -> 余計な改行を入れずにそのまま追記
    temp_project.write_file("with_nl.txt", "line1\n")
    res = temp_project.append_file("with_nl.txt", "line2\n")
    assert "成功" in res
    assert "改行を補完" not in res
    assert (temp_project.project_path / "with_nl.txt").read_bytes() == b"line1\nline2\n"

    # 末尾改行なし + ensure_newline=True（既定） -> \n を自動補完
    temp_project.write_file("no_nl.txt", "line1")
    res_auto = temp_project.append_file("no_nl.txt", "line2")
    assert "改行を補完" in res_auto
    assert (temp_project.project_path / "no_nl.txt").read_bytes() == b"line1\nline2"

    # 末尾改行なしでも content 先頭が \n / \r の場合は二重改行にしない
    temp_project.write_file("leading_nl.txt", "line1")
    res_lead = temp_project.append_file("leading_nl.txt", "\nline2")
    assert "成功" in res_lead
    assert "改行を補完" not in res_lead
    assert (temp_project.project_path / "leading_nl.txt").read_bytes() == b"line1\nline2"

    temp_project.write_file("leading_crlf.txt", "line1")
    res_lead_crlf = temp_project.append_file("leading_crlf.txt", "\r\nline2")
    assert "成功" in res_lead_crlf
    assert "改行を補完" not in res_lead_crlf
    assert (temp_project.project_path / "leading_crlf.txt").read_bytes() == b"line1\r\nline2"

    # 末尾改行なし + ensure_newline=False -> そのまま連結
    temp_project.write_file("raw.txt", "hello")
    res_raw = temp_project.append_file("raw.txt", " world", ensure_newline=False)
    assert "成功" in res_raw
    assert "改行を補完" not in res_raw
    assert (temp_project.project_path / "raw.txt").read_bytes() == b"hello world"

    # CRLF 主体の既存ファイル -> \r\n を自動補完（既存部分は維持）
    crlf_path = temp_project.project_path / "crlf.txt"
    crlf_path.write_bytes(b"row1\r\nrow2\r\nrow3")
    res_crlf = temp_project.append_file("crlf.txt", "row4\r\n")
    assert "改行を補完" in res_crlf
    assert crlf_path.read_bytes() == b"row1\r\nrow2\r\nrow3\r\nrow4\r\n"

    # 空ファイル -> 先頭に改行を入れずそのまま追記
    temp_project.write_file("empty.txt", "")
    res_empty = temp_project.append_file("empty.txt", "first line\n")
    assert "成功" in res_empty
    assert "改行を補完" not in res_empty
    assert (temp_project.project_path / "empty.txt").read_bytes() == b"first line\n"


def test_append_file_errors_and_security(temp_project):
    """append_file の未存在・ディレクトリ・空 content・不正引数・バイナリ/非UTF-8・機密/保護領域拒否を確認"""
    temp_project.write_file("ok.txt", "hello")
    temp_project.create_directory("subdir")
    (temp_project.project_path / "bin.dat").write_bytes(b"abc\x00def")
    (temp_project.project_path / "cp932.txt").write_bytes("日本語".encode("cp932"))
    (temp_project.project_path / ".env").write_text("SECRET=DUMMY_VAL\n", encoding="utf-8")
    gemio_dir = temp_project.project_path / ".gemio"
    gemio_dir.mkdir(parents=True, exist_ok=True)
    (gemio_dir / "config.txt").write_text("x", encoding="utf-8")

    # 未存在ファイル -> [ERROR] かつ write_file 案内、ファイルは作成されない
    res_missing = temp_project.append_file("missing.txt", "hello")
    assert "[ERROR]" in res_missing
    assert "write_file" in res_missing
    assert not (temp_project.project_path / "missing.txt").exists()

    # ディレクトリ
    assert "[ERROR]" in temp_project.append_file("subdir", "hello")

    # 空 content / 非文字列 content / 非 bool ensure_newline
    assert "[ERROR]" in temp_project.append_file("ok.txt", "")
    assert "[ERROR]" in temp_project.append_file("ok.txt", None)  # type: ignore[arg-type]
    assert "[ERROR]" in temp_project.append_file("ok.txt", "x", ensure_newline="yes")  # type: ignore[arg-type]

    # バイナリ / 非 UTF-8
    res_bin = temp_project.append_file("bin.dat", "text")
    assert "[ERROR]" in res_bin
    assert "バイナリ" in res_bin
    res_non_utf8 = temp_project.append_file("cp932.txt", "text")
    assert "[ERROR]" in res_non_utf8
    assert "UTF-8" in res_non_utf8

    # セキュリティ境界（.env / .gemio / パストラバーサル）
    assert "SECURITY_ALERT" in temp_project.append_file(".env", "EXTRA=1")
    assert "SECURITY_ALERT" in temp_project.append_file(".env", "")
    assert "SECURITY_ALERT" in temp_project.append_file(".gemio/config.txt", "y")
    assert "SECURITY_ALERT" in temp_project.append_file("../outside.txt", "z")


def test_append_file_approval_modes_and_circuit_breaker(tmp_path):
    """append_file の NORMAL/EDIT/TRUST 承認制御、拒否、サーキットブレーカー、Abort再送出を確認"""
    # NORMAL: 確認あり（承認 -> 成功、拒否 -> 保留 -> 次回変更で遮断）
    prompts: list[str] = []
    decisions = iter(["y", "n"])

    def cb_normal(desc: str) -> str:
        prompts.append(desc)
        return next(decisions)

    proj_normal = Project(
        str(tmp_path),
        approval_mode=APPROVAL_MODE_NORMAL,
        approval_callback=cb_normal,
    )
    (tmp_path / "target.txt").write_text("base\n", encoding="utf-8")

    assert "成功" in proj_normal.append_file("target.txt", "added\n")
    assert len(prompts) == 1
    assert "ファイルへの追記: target.txt" in prompts[0]

    res_rej = proj_normal.append_file("target.txt", "blocked\n")
    assert "[ERROR]" in res_rej and "拒否" in res_rej
    assert (tmp_path / "target.txt").read_text(encoding="utf-8") == "base\nadded\n"
    assert proj_normal._rejection_pending is True

    with pytest.raises(AgentExecutionAborted):
        proj_normal.append_file("target.txt", "force\n")
    assert proj_normal._rejection_pending is False

    # Abort 選択時は例外を再送出すること
    proj_abort = Project(
        str(tmp_path),
        approval_mode=APPROVAL_MODE_NORMAL,
        approval_callback=lambda desc: "a",
    )
    with pytest.raises(AgentExecutionAborted):
        proj_abort.append_file("target.txt", "abort\n")

    # EDIT: 自動承認（WRITE_LOCAL のため確認コールバック未呼び出し）
    edit_calls: list[str] = []
    proj_edit = Project(
        str(tmp_path),
        approval_mode=APPROVAL_MODE_EDIT,
        approval_callback=lambda desc: edit_calls.append(desc) or "n",
    )
    assert "成功" in proj_edit.append_file("target.txt", "from_edit\n")
    assert edit_calls == []
    assert (tmp_path / "target.txt").read_text(encoding="utf-8") == "base\nadded\nfrom_edit\n"

    # TRUST: 自動承認
    trust_calls: list[str] = []
    proj_trust = Project(
        str(tmp_path),
        approval_mode=APPROVAL_MODE_TRUST,
        approval_callback=lambda desc: trust_calls.append(desc) or "n",
    )
    assert "成功" in proj_trust.append_file("target.txt", "from_trust\n")
    assert trust_calls == []
    assert (tmp_path / "target.txt").read_text(encoding="utf-8") == (
        "base\nadded\nfrom_edit\nfrom_trust\n"
    )


def test_append_file_registered_in_project_write_toolset(temp_project):
    """append_file が agent_tools() と project_write ツールセットに WRITE_LOCAL で登録されていること"""
    from gemio.core.tools import ApprovalRequirement

    tool_names = [fn.__name__ for fn in temp_project.agent_tools()]
    assert "append_file" in tool_names

    write_ts = next(ts for ts in temp_project.agent_toolsets() if ts.name == "project_write")
    append_spec = next(spec for spec in write_ts.tools if spec.name == "append_file")
    assert write_ts.get_effective_policy(append_spec).approval == ApprovalRequirement.WRITE_LOCAL
    assert "追記" in write_ts.description
