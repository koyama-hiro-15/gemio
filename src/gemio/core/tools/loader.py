"""
拡張ツールローダーモジュール（ユーザー共通 `~/.gemio/tools/` およびプロジェクト固有 `<project_root>/.gemio/tools/`）。

ローカル環境情報の露出と冗長な探索処理を排除するため、読み込み対象を固定1階層のみに限定し、
シンボリックリンクの追跡や物理ファイルパスの外部公開を一切行いません。
また、プロジェクト固有ツールは `exec_module()` を行わない事前スキャン（SHA-256 算出とプレビュー抽出）に対応し、
初回・改変時の信頼検証（TOFU）をサポートします。
"""

from dataclasses import dataclass, field
import hashlib
import importlib.util
from pathlib import Path
from typing import Callable

from gemio.core.tools.registry import Toolset, TrustOrigin

MAX_TOOL_MODULE_BYTES = 512 * 1024  # 512 KB 上限
MAX_PREVIEW_LINES = 30
MAX_PREVIEW_CHARS = 2000


def get_user_tools_dir(home_dir: str | Path | None = None) -> Path:
    """ユーザー共通の拡張ツールディレクトリ (`~/.gemio/tools`) を返します。"""
    base_home = Path(home_dir).resolve() if home_dir is not None else Path.home().resolve()
    return base_home / ".gemio" / "tools"


def _build_code_preview(raw_text: str) -> str:
    """TOFU 確認画面表示用のコード先頭プレビュー文字列を生成します（物理パス非含有）。"""
    lines = raw_text.splitlines()
    selected = lines[:MAX_PREVIEW_LINES]
    preview = "\n".join(selected)
    if len(preview) > MAX_PREVIEW_CHARS:
        preview = preview[:MAX_PREVIEW_CHARS] + "\n... (以下省略)"
    elif len(lines) > MAX_PREVIEW_LINES:
        preview += f"\n... (全 {len(lines)} 行中 先頭 {MAX_PREVIEW_LINES} 行を表示)"
    return preview


@dataclass(frozen=True)
class ProjectToolCandidate:
    """
    未実行（import 前）の拡張ツールモジュール候補を表す不変データクラス。
    物理パスは `_module_path` に隠蔽され、`repr()` 等では一切公開されません。
    """

    module_name: str
    sha256: str
    preview_lines: str
    byte_size: int
    _module_path: Path = field(repr=False, compare=False)
    _namespace_prefix: str = field(default="project", repr=False, compare=False)

    @property
    def short_hash(self) -> str:
        """表示用の短縮 SHA-256 ハッシュ文字列（先頭12文字）を返します。"""
        return self.sha256[:12]


def _scan_tool_candidates_in_dir(
    tools_dir: Path,
    boundary_root: Path,
    *,
    on_warning: Callable[[str], None] | None = None,
    namespace_prefix: str = "project",
) -> list[ProjectToolCandidate]:
    """
    指定された固定ディレクトリ配下の `*.py` を（exec_module を行わずに）走査し、
    `ProjectToolCandidate` のリストを返します。
    """
    if not tools_dir.exists() or tools_dir.is_symlink() or not tools_dir.is_dir():
        return []

    try:
        resolved_tools_dir = tools_dir.resolve()
        resolved_boundary = boundary_root.resolve()
        if not resolved_tools_dir.is_relative_to(resolved_boundary):
            return []
        entries = sorted(resolved_tools_dir.iterdir(), key=lambda p: p.name)
    except Exception:
        return []

    candidates: list[ProjectToolCandidate] = []
    for entry in entries:
        name = entry.name
        if name.startswith("_") or not name.endswith(".py"):
            continue
        if entry.is_symlink() or not entry.is_file():
            continue

        try:
            resolved_entry = entry.resolve()
            if resolved_entry.parent != resolved_tools_dir:
                continue
            raw_bytes = resolved_entry.read_bytes()
            if len(raw_bytes) > MAX_TOOL_MODULE_BYTES:
                if on_warning:
                    on_warning(
                        f"拡張ツール '{entry.stem}' はサイズ上限を超えているためスキップしました。"
                    )
                continue

            sha = hashlib.sha256(raw_bytes).hexdigest()
            raw_text = raw_bytes.decode("utf-8", errors="replace")
            preview = _build_code_preview(raw_text)
            candidates.append(
                ProjectToolCandidate(
                    module_name=entry.stem,
                    sha256=sha,
                    preview_lines=preview,
                    byte_size=len(raw_bytes),
                    _module_path=resolved_entry,
                    _namespace_prefix=namespace_prefix,
                )
            )
        except Exception:
            if on_warning:
                on_warning(
                    f"拡張ツール '{entry.stem}' の事前スキャンに失敗したためスキップしました。"
                )
            continue

    return candidates


def load_tool_candidate(
    candidate: ProjectToolCandidate,
    *,
    trust_origin: TrustOrigin = "project_local",
    on_warning: Callable[[str], None] | None = None,
) -> list[Toolset]:
    """
    検証済みの `ProjectToolCandidate` 1件をインポート・ロードして Toolset リストを返します。
    ロード直前にファイル改変（TOCTOU）とサイズ上限を再検査します。
    """
    target_path = candidate._module_path
    try:
        if target_path.is_symlink() or not target_path.is_file():
            if on_warning:
                on_warning(
                    f"拡張ツール '{candidate.module_name}' は利用不可のためスキップしました。"
                )
            return []

        raw_bytes = target_path.read_bytes()
        if len(raw_bytes) > MAX_TOOL_MODULE_BYTES:
            if on_warning:
                on_warning(
                    f"拡張ツール '{candidate.module_name}' はサイズ上限を超えているためスキップしました。"
                )
            return []

        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha != candidate.sha256:
            if on_warning:
                on_warning(
                    f"拡張ツール '{candidate.module_name}' は検証後に変更されたため安全のためスキップしました。"
                )
            return []

        logical_mod_name = f"_gemio_{candidate._namespace_prefix}_tool_{candidate.module_name}"
        spec = importlib.util.spec_from_file_location(logical_mod_name, target_path)
        if spec is None or spec.loader is None:
            return []

        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        loaded: list[Toolset] = []
        if hasattr(module, "TOOLSETS") and isinstance(module.TOOLSETS, list):
            for item in module.TOOLSETS:
                if isinstance(item, Toolset):
                    item.trust_origin = trust_origin
                    loaded.append(item)
        elif hasattr(module, "TOOLSET") and isinstance(module.TOOLSET, Toolset):
            module.TOOLSET.trust_origin = trust_origin
            loaded.append(module.TOOLSET)
        elif hasattr(module, "agent_tools") and isinstance(module.agent_tools, list):
            callables = [fn for fn in module.agent_tools if callable(fn)]
            if callables:
                mod_doc = (getattr(module, "__doc__", "") or "").strip().splitlines()
                desc = (
                    mod_doc[0].strip()
                    if mod_doc
                    else f"拡張ツールセット ({candidate.module_name})"
                )
                loaded.append(
                    Toolset.from_callables(
                        name=f"ext_{candidate.module_name}",
                        description=desc,
                        funcs=callables,
                        always_active=False,
                        trust_origin=trust_origin,
                    )
                )
        return loaded
    except ModuleNotFoundError as mod_err:
        if on_warning:
            missing = getattr(mod_err, "name", "") or "不明なパッケージ"
            on_warning(
                f"拡張ツール '{candidate.module_name}' の読み込みに失敗しました"
                f"（必要なパッケージ '{missing}' が不足している可能性があります）。"
            )
        return []
    except Exception:
        if on_warning:
            on_warning(
                f"拡張ツール '{candidate.module_name}' の読み込みに失敗したためスキップしました。"
            )
        return []


def scan_project_tool_candidates(
    project_root: str | Path,
    on_warning: Callable[[str], None] | None = None,
) -> list[ProjectToolCandidate]:
    """
    `<project_root>/.gemio/tools/*.py` を実行せずに事前スキャンし、候補リストを返します。
    """
    try:
        resolved_root = Path(project_root).resolve()
    except Exception:
        return []

    tools_dir = resolved_root / ".gemio" / "tools"
    return _scan_tool_candidates_in_dir(
        tools_dir,
        resolved_root,
        on_warning=on_warning,
        namespace_prefix="project",
    )


def load_user_toolsets(
    home_dir: str | Path | None = None,
    on_warning: Callable[[str], None] | None = None,
) -> list[Toolset]:
    """
    ユーザー共通ディレクトリ `~/.gemio/tools/*.py` から拡張ツールセットを読み込みます。
    """
    try:
        tools_dir = get_user_tools_dir(home_dir)
        base_home = tools_dir.parent.parent
    except Exception:
        return []

    candidates = _scan_tool_candidates_in_dir(
        tools_dir,
        base_home,
        on_warning=on_warning,
        namespace_prefix="user",
    )
    loaded_toolsets: list[Toolset] = []
    for candidate in candidates:
        loaded_toolsets.extend(
            load_tool_candidate(
                candidate,
                trust_origin="user_global",
                on_warning=on_warning,
            )
        )
    return loaded_toolsets


def load_project_toolsets(
    project_root: str | Path,
    on_warning: Callable[[str], None] | None = None,
    *,
    trust_verifier: Callable[[ProjectToolCandidate], bool] | None = None,
) -> list[Toolset]:
    """
    プロジェクト直下の固定ディレクトリ `<project_root>/.gemio/tools/*.py` から
    公開されている拡張ツールセット（`TOOLSETS`, `TOOLSET`, または `agent_tools`）を読み込みます。

    `trust_verifier` が指定された場合は、`exec_module()` 前に各候補の信頼判定を行い、
    True を返したモジュールのみを読み込みます。
    """
    candidates = scan_project_tool_candidates(project_root, on_warning=on_warning)
    loaded_toolsets: list[Toolset] = []

    for candidate in candidates:
        if trust_verifier is not None and not trust_verifier(candidate):
            continue
        loaded_toolsets.extend(
            load_tool_candidate(
                candidate,
                trust_origin="project_local",
                on_warning=on_warning,
            )
        )

    return loaded_toolsets


__all__ = [
    "MAX_PREVIEW_CHARS",
    "MAX_PREVIEW_LINES",
    "MAX_TOOL_MODULE_BYTES",
    "ProjectToolCandidate",
    "get_user_tools_dir",
    "load_project_toolsets",
    "load_tool_candidate",
    "load_user_toolsets",
    "scan_project_tool_candidates",
]
