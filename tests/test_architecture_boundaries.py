"""
プロジェクト全体のモジュール境界・依存方向・SDK局所化を AST 静的解析で機械的に強制するガードテスト。
"""

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_GEMIO_DIR = REPO_ROOT / "src" / "gemio"
TESTS_DIR = REPO_ROOT / "tests"

EXTERNAL_LLM_SDK_ROOTS = {"google", "openai", "anthropic", "mcp"}
UI_FRAMEWORK_ROOTS = {"textual", "rich", "prompt_toolkit"}

ALLOWED_PROD_SDK_IMPORTS: dict[str, set[str]] = {
    "google": {"src/gemio/core/client.py"},
    "openai": {"src/gemio/core/openai_client.py"},
    "mcp": {"src/gemio/core/mcp/sdk_client.py"},
}
ALLOWED_TEST_SDK_IMPORTS: dict[str, set[str]] = {
    "google": {"tests/test_core_client_and_models.py"},
    "openai": {"tests/test_core_openai_client.py"},
    "mcp": {"tests/test_core_mcp_sdk_client.py"},
}


def _rel_posix(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _resolve_import_from_module(
    file_path: Path,
    module: str | None,
    level: int,
) -> str | None:
    """絶対・相対 ImportFrom ノードから完全修飾モジュール名を解決します。"""
    if level == 0:
        return module

    rel_parts = file_path.relative_to(REPO_ROOT).parts
    # src/gemio/... の場合は "src" プレフィックスを除いたパッケージ相対パスから基準を求める
    if len(rel_parts) >= 2 and rel_parts[0] == "src":
        pkg_parts = list(rel_parts[1:-1])
    else:
        pkg_parts = list(rel_parts[:-1])

    if file_path.name == "__init__.py":
        base_parts = pkg_parts
    else:
        base_parts = pkg_parts

    up = level - 1
    if up > len(base_parts):
        return module
    anchor = base_parts[: len(base_parts) - up]
    if module:
        return ".".join([*anchor, module])
    return ".".join(anchor) if anchor else None


def _collect_imported_modules(file_path: Path) -> set[str]:
    """指定 Python ファイル内で import / from ... import されている全モジュール名（完全修飾）を収集します。"""
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            resolved = _resolve_import_from_module(file_path, node.module, node.level)
            if resolved:
                modules.add(resolved)
                if node.module is None:
                    for alias in node.names:
                        if alias.name != "*":
                            modules.add(f"{resolved}.{alias.name}")
    return modules


def _collect_imported_roots(file_path: Path) -> set[str]:
    return {mod.split(".")[0] for mod in _collect_imported_modules(file_path)}


def _collect_gemio_subpackages(file_path: Path) -> set[str]:
    subpkgs: set[str] = set()
    for mod in _collect_imported_modules(file_path):
        parts = mod.split(".")
        if len(parts) >= 2 and parts[0] == "gemio":
            subpkgs.add(parts[1])
    return subpkgs


def _is_patch_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "patch"
    if isinstance(func, ast.Attribute):
        return func.attr == "patch"
    return False


def _collect_patch_targets(file_path: Path) -> list[str]:
    """unittest.mock.patch(...) へ渡された文字列ターゲットを収集します。"""
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    targets: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not _is_patch_call(node):
            continue
        if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            targets.append(node.args[0].value)
        for kw in node.keywords:
            if kw.arg == "target" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                targets.append(kw.value.value)
    return targets


def test_production_sdk_dependencies_are_isolated_to_boundary_clients():
    """
    プロダクションコード（src/gemio/）内で外部 SDK を import しているファイルが
    許可境界モジュール（google -> core/client.py, openai -> core/openai_client.py,
    mcp -> core/mcp/sdk_client.py）のみであり、未許可 SDK も混入していないこと
    """
    sdk_importing_files: dict[str, set[str]] = {sdk: set() for sdk in ALLOWED_PROD_SDK_IMPORTS}
    unallowed_sdk_violations: dict[str, set[str]] = {}
    unregistered_sdks = EXTERNAL_LLM_SDK_ROOTS - set(ALLOWED_PROD_SDK_IMPORTS.keys())

    for py_file in sorted(SRC_GEMIO_DIR.rglob("*.py")):
        rel = _rel_posix(py_file)
        roots = _collect_imported_roots(py_file)
        for sdk in ALLOWED_PROD_SDK_IMPORTS:
            if sdk in roots:
                sdk_importing_files[sdk].add(rel)
        other_sdks = roots & unregistered_sdks
        if other_sdks:
            unallowed_sdk_violations[rel] = other_sdks

    for sdk, allowed_files in ALLOWED_PROD_SDK_IMPORTS.items():
        assert sdk_importing_files[sdk] == allowed_files, (
            f"{sdk} SDK の import が許可境界外に存在または不足しています: {sdk_importing_files[sdk]}"
        )
    assert unallowed_sdk_violations == {}, (
        f"未許可の外部 LLM SDK が import されています: {unallowed_sdk_violations}"
    )


def test_core_neutral_modules_have_no_external_sdk_or_ui_dependencies():
    """
    core 層の中立モジュール群が外部 LLM SDK および UI フレームワークに一切依存しないこと
    """
    forbidden = EXTERNAL_LLM_SDK_ROOTS | UI_FRAMEWORK_ROOTS
    neutral_files = (
        "src/gemio/core/exceptions.py",
        "src/gemio/core/models.py",
        "src/gemio/core/llm_types.py",
        "src/gemio/core/llm_client.py",
        "src/gemio/core/utils.py",
        "src/gemio/core/tools/schema.py",
        "src/gemio/core/mcp/__init__.py",
        "src/gemio/core/mcp/types.py",
        "src/gemio/core/mcp/session.py",
        "src/gemio/core/mcp/manager.py",
        "src/gemio/app/mcp_config.py",
    )
    for rel in neutral_files:
        roots = _collect_imported_roots(REPO_ROOT / rel)
        violations = roots & forbidden
        assert not violations, f"{rel} に禁止依存が含まれています: {violations}"


def test_layered_unidirectional_dependencies_and_ui_isolation():
    """
    4層単方向アーキテクチャ（cli -> tui -> app -> project -> core）および
    公開ファサード gemio/__init__.py の UI/CLI 非依存が保たれていること
    """
    layer_forbidden_subpackages: list[tuple[Path, set[str], set[str]]] = [
        (SRC_GEMIO_DIR / "core", {"app", "project", "tui", "cli"}, UI_FRAMEWORK_ROOTS),
        (SRC_GEMIO_DIR / "project", {"app", "tui", "cli"}, UI_FRAMEWORK_ROOTS),
        (SRC_GEMIO_DIR / "app", {"tui", "cli"}, UI_FRAMEWORK_ROOTS),
        (SRC_GEMIO_DIR / "tui", {"cli"}, set()),
    ]

    for layer_dir, forbidden_subpkgs, forbidden_roots in layer_forbidden_subpackages:
        for py_file in sorted(layer_dir.rglob("*.py")):
            rel = _rel_posix(py_file)
            subpkgs = _collect_gemio_subpackages(py_file)
            sub_violations = subpkgs & forbidden_subpkgs
            assert not sub_violations, (
                f"{rel} が下位レイヤーから上位レイヤーを参照しています: {sub_violations}"
            )
            if forbidden_roots:
                roots = _collect_imported_roots(py_file)
                root_violations = roots & forbidden_roots
                assert not root_violations, (
                    f"{rel} に禁止された UI 依存が含まれています: {root_violations}"
                )

    top_init = SRC_GEMIO_DIR / "__init__.py"
    assert not (_collect_gemio_subpackages(top_init) & {"tui", "cli"})
    assert not (_collect_imported_roots(top_init) & UI_FRAMEWORK_ROOTS)


def test_tests_sdk_imports_and_mocks_are_restricted_to_boundary_tests():
    """
    tests/ 配下で外部 SDK（google / openai / mcp）を import またはモックを行っているファイルが
    各 SDK の境界テストのみであること
    """
    sdk_importing_tests: dict[str, set[str]] = {sdk: set() for sdk in ALLOWED_TEST_SDK_IMPORTS}
    all_allowed_boundary_tests = set().union(*ALLOWED_TEST_SDK_IMPORTS.values())
    forbidden_patch_violations: dict[str, list[str]] = {}
    forbidden_sdk_literals: set[str] = set()

    self_rel = _rel_posix(Path(__file__).resolve())
    for py_file in sorted(TESTS_DIR.rglob("*.py")):
        rel = _rel_posix(py_file)
        roots = _collect_imported_roots(py_file)
        for sdk in ALLOWED_TEST_SDK_IMPORTS:
            if sdk in roots:
                sdk_importing_tests[sdk].add(rel)

        if rel in all_allowed_boundary_tests or rel == self_rel:
            continue

        bad_targets = [
            tgt
            for tgt in _collect_patch_targets(py_file)
            if tgt.startswith(
                (
                    "google.",
                    "gemio.core.client.genai",
                    "openai.",
                    "gemio.core.openai_client.openai",
                    "mcp.",
                    "gemio.core.mcp.sdk_client.stdio_client",
                    "gemio.core.mcp.sdk_client.ClientSession",
                    "gemio.core.mcp.sdk_client.McpSdkStdioSession",
                )
            )
            or ".genai." in tgt
        ]
        if bad_targets:
            forbidden_patch_violations[rel] = bad_targets

        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if (
                    "gemio.core.client.genai" in node.value
                    or "gemio.core.openai_client.openai" in node.value
                    or "gemio.core.mcp.sdk_client.stdio_client" in node.value
                    or "gemio.core.mcp.sdk_client.ClientSession" in node.value
                    or "gemio.core.mcp.sdk_client.McpSdkStdioSession" in node.value
                ):
                    forbidden_sdk_literals.add(rel)

    for sdk, allowed_files in ALLOWED_TEST_SDK_IMPORTS.items():
        assert sdk_importing_tests[sdk] == allowed_files, (
            f"テスト内の {sdk} SDK import が許可境界外に存在または不足しています: {sdk_importing_tests[sdk]}"
        )
    assert forbidden_patch_violations == {}, (
        f"非境界テストに google/openai/mcp の patch モックが残存しています: {forbidden_patch_violations}"
    )
    assert forbidden_sdk_literals == set(), (
        f"非境界テストに SDK 参照文字列が残存しています: {forbidden_sdk_literals}"
    )

    fake_client_roots = _collect_imported_roots(TESTS_DIR / "helpers" / "fake_client.py")
    assert not (fake_client_roots & (EXTERNAL_LLM_SDK_ROOTS | UI_FRAMEWORK_ROOTS))
