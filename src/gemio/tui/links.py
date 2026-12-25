"""
Markdown リンクの解析、環境判定、ブラウザ起動、および外部アプリ・エディタ起動ヘルパーモジュール。
"""

import base64
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from typing import Callable, Literal
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

LinkKind = Literal["web", "local_file", "anchor", "other"]

_LINE_FRAG_RE = re.compile(r"^L?(\d+)(?:-L?\d+)?$", re.IGNORECASE)
_COLON_LINE_RE = re.compile(r"^(.+?):(\d+)(?::\d+)?$")
_FALLBACK_CLI_EDITORS = ("nvim", "vim", "nano", "vi", "less")
_LINE_PLUS_EDITORS = {"nvim", "vim", "nano", "vi", "less", "emacs"}


@dataclass(frozen=True)
class ParsedLink:
    """Markdown 内のクリックされたリンクを種別・パス・コピー対象ごとに構造化したデータ。"""

    raw_href: str
    kind: LinkKind
    display_address: str
    copy_text: str
    resolved_path: Path | None = None
    display_path: str = ""
    line_number: int | None = None


def _parse_line_fragment(fragment: str) -> int | None:
    cleaned = fragment.strip()
    if not cleaned:
        return None
    m = _LINE_FRAG_RE.match(cleaned)
    if m:
        num = int(m.group(1))
        return num if num > 0 else None
    return None


def _format_display_path(resolved_path: Path, project_path: Path) -> str:
    try:
        rel = resolved_path.relative_to(project_path)
        return rel.as_posix() if rel.parts else "."
    except ValueError:
        return str(resolved_path)


def parse_markdown_link(href: str, *, project_path: Path) -> ParsedLink:
    """
    Markdown リンクの `href` を解析し、Web URL / ローカルファイル / アンカー / その他に分類します。
    """
    raw = (href or "").strip()
    if not raw:
        return ParsedLink(
            raw_href=raw,
            kind="other",
            display_address="",
            copy_text="",
        )

    if raw.startswith("#"):
        return ParsedLink(
            raw_href=raw,
            kind="anchor",
            display_address=raw,
            copy_text=raw,
        )

    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()

    if scheme in {"http", "https"}:
        return ParsedLink(
            raw_href=raw,
            kind="web",
            display_address=raw,
            copy_text=raw,
        )

    # Windows ドライブレター (C:\... または C:/...) はローカルパスとして扱う
    is_windows_drive = len(scheme) == 1 and scheme.isalpha() and len(raw) >= 2 and raw[1] == ":"

    if scheme == "file":
        line_num = _parse_line_fragment(parsed.fragment)
        raw_path_part = unquote(parsed.path or "")
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            if len(parsed.netloc) == 2 and parsed.netloc[1] == ":":
                raw_path_part = f"{parsed.netloc}{raw_path_part}"
            else:
                raw_path_part = f"//{parsed.netloc}{raw_path_part}"
        local_str = url2pathname(raw_path_part)
        if not local_str:
            return ParsedLink(
                raw_href=raw,
                kind="other",
                display_address=raw,
                copy_text=raw,
            )
        cand = Path(local_str)
        if not cand.is_absolute():
            cand = project_path / cand
        try:
            resolved = cand.resolve()
        except Exception:
            resolved = cand
        disp_path = _format_display_path(resolved, project_path)
        return ParsedLink(
            raw_href=raw,
            kind="local_file",
            display_address=raw,
            copy_text=disp_path,
            resolved_path=resolved,
            display_path=disp_path,
            line_number=line_num,
        )

    if scheme and not is_windows_drive:
        return ParsedLink(
            raw_href=raw,
            kind="other",
            display_address=raw,
            copy_text=raw,
        )

    # スキームなし（相対パス・POSIX絶対パス）または Windows ドライブレターパス
    line_num = _parse_line_fragment(parsed.fragment)
    if "#" in raw:
        path_only, frag_part = raw.split("#", 1)
        if line_num is None:
            line_num = _parse_line_fragment(frag_part)
    else:
        path_only = raw

    path_only = unquote(path_only)
    cand = Path(path_only)
    if not cand.is_absolute():
        cand = project_path / cand

    # :行番号 表記（src/app.py:42）の補完（元のパスが存在しない場合のみ分離）
    if line_num is None and not cand.exists():
        m_colon = _COLON_LINE_RE.match(path_only)
        if m_colon and len(m_colon.group(1)) > 1:
            trimmed_path = m_colon.group(1)
            line_candidate = int(m_colon.group(2))
            if line_candidate > 0:
                path_only = trimmed_path
                line_num = line_candidate
                cand = Path(path_only)
                if not cand.is_absolute():
                    cand = project_path / cand

    try:
        resolved = cand.resolve()
    except Exception:
        resolved = cand

    disp_path = _format_display_path(resolved, project_path)
    return ParsedLink(
        raw_href=raw,
        kind="local_file",
        display_address=raw,
        copy_text=disp_path,
        resolved_path=resolved,
        display_path=disp_path,
        line_number=line_num,
    )


def is_wsl() -> bool:
    """現在 WSL（Windows Subsystem for Linux）環境で動作しているかを判定します。"""
    if os.name != "posix":
        return False
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    try:
        proc_ver = Path("/proc/version").read_text(encoding="utf-8", errors="ignore").lower()
        return "microsoft" in proc_ver or "wsl" in proc_ver
    except Exception:
        return False


def has_gui_environment() -> bool:
    """OS 上で GUI アプリケーション（ブラウザ・既定アプリ）を起動可能かを判定します。"""
    if os.name == "nt" or sys.platform == "win32" or sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def can_open_browser() -> bool:
    """現在 Web ブラウザ起動が利用可能かを判定します。"""
    if os.name == "nt" or sys.platform in {"win32", "darwin"}:
        return True
    if has_gui_environment() and (
        shutil.which("xdg-open") is not None or shutil.which("gio") is not None
    ):
        return True
    if is_wsl() and (
        shutil.which("wslview") is not None
        or shutil.which("powershell.exe") is not None
        or shutil.which("explorer.exe") is not None
    ):
        return True
    return False


def _spawn_detached(cmd: list[str], *, cwd: Path | None = None) -> None:
    """標準入出力を完全に切り離してバックグラウンドプロセスを起動します（TUI崩れ防止）。"""
    kwargs: dict[str, object] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "start_new_session": True,
    }
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    subprocess.Popen(cmd, **kwargs)  # type: ignore[arg-type]


def _build_wsl_powershell_start_process_command(target: str) -> list[str]:
    """
    WSL から powershell.exe の Start-Process 経由で URL または Windows パスを開く
    安全なコマンド配列を構築します。シングルクォートエスケープと UTF-16LE Base64
    (-EncodedCommand) により、特殊文字の解釈崩れおよびコマンドインジェクションを防ぎます。
    """
    escaped = target.replace("'", "''")
    ps_script = f"Start-Process -FilePath '{escaped}'"
    encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    return [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-EncodedCommand",
        encoded,
    ]


def _build_wsl_powershell_url_command(url: str) -> list[str]:
    """WSL から powershell.exe 経由で URL を開くための安全なコマンド配列を構築します。"""
    return _build_wsl_powershell_start_process_command(url)


def _convert_path_to_windows_wsl(path: Path) -> str | None:
    """WSL 環境で Linux パスを `wslpath -w` により Windows パスへ変換します。"""
    if shutil.which("wslpath") is None:
        return None
    try:
        proc = subprocess.run(
            ["wslpath", "-w", "--", str(path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    win_path = proc.stdout.strip()
    if not win_path or any(ord(ch) < 32 or ord(ch) == 127 for ch in win_path):
        return None
    return win_path


def _can_open_local_file_on_wsl() -> bool:
    """WSL 環境で Windows 側ランチャー経由のファイル起動が利用可能かを判定します。"""
    return (
        shutil.which("wslview") is not None
        or shutil.which("explorer.exe") is not None
        or (
            shutil.which("powershell.exe") is not None
            and shutil.which("wslpath") is not None
        )
    )


def _open_local_file_on_wsl(path: Path) -> tuple[bool, str] | None:
    """
    WSL 環境で Windows 側既定アプリを用いてローカルファイルを開きます。
    利用可能なランチャーが無い場合は None を返します。
    """
    target_str = str(path)
    if shutil.which("wslview") is not None:
        _spawn_detached(["wslview", target_str])
        return True, "外部アプリで開きました。"
    if shutil.which("explorer.exe") is not None:
        win_path = _convert_path_to_windows_wsl(path)
        if win_path is not None:
            _spawn_detached(["explorer.exe", win_path])
        elif path.name:
            # wslpath が利用できない環境では親ディレクトリを cwd にし、名前のみ渡す
            _spawn_detached(["explorer.exe", path.name], cwd=path.parent)
        else:
            _spawn_detached(["explorer.exe", "."], cwd=path)
        return True, "外部アプリで開きました。"
    if shutil.which("powershell.exe") is not None:
        win_path = _convert_path_to_windows_wsl(path)
        if win_path is not None:
            _spawn_detached(_build_wsl_powershell_start_process_command(win_path))
            return True, "外部アプリで開きました。"
    return None


def open_url_in_browser(url: str) -> tuple[bool, str]:
    """
    指定 URL をブラウザで開きます。TUI 端末を汚さないよう標準入出力を切り離して起動します。
    """
    cleaned_url = url.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned_url):
        return False, "不正な制御文字を含む URL は開けません。"

    parsed = urlparse(cleaned_url)
    if parsed.scheme.lower() not in {"http", "https"}:
        return False, "Web URL 以外はブラウザで開けません。"

    try:
        if os.name == "nt" or sys.platform == "win32":
            os.startfile(cleaned_url)  # type: ignore[attr-defined]
            return True, "ブラウザで開きました。"

        if sys.platform == "darwin":
            if shutil.which("open") is None:
                return False, "ブラウザ起動コマンドが見つかりません。"
            _spawn_detached(["open", cleaned_url])
            return True, "ブラウザで開きました。"

        if is_wsl():
            if shutil.which("wslview") is not None:
                _spawn_detached(["wslview", cleaned_url])
                return True, "ブラウザで開きました。"
            if has_gui_environment() and shutil.which("xdg-open") is not None:
                _spawn_detached(["xdg-open", cleaned_url])
                return True, "ブラウザで開きました。"
            if shutil.which("powershell.exe") is not None:
                _spawn_detached(_build_wsl_powershell_url_command(cleaned_url))
                return True, "ブラウザで開きました。"
            if shutil.which("explorer.exe") is not None:
                _spawn_detached(["explorer.exe", cleaned_url])
                return True, "ブラウザで開きました。"
            return False, "ブラウザを起動できません。"

        if has_gui_environment():
            if shutil.which("xdg-open") is not None:
                _spawn_detached(["xdg-open", url])
                return True, "ブラウザで開きました。"
            if shutil.which("gio") is not None:
                _spawn_detached(["gio", "open", url])
                return True, "ブラウザで開きました。"

        return False, "ブラウザを起動できません。"
    except Exception as err:
        return False, f"ブラウザの起動に失敗しました: {err}"


def _find_cli_editor_command() -> list[str] | None:
    """$VISUAL / $EDITOR または標準的な CLI エディタコマンドを探索して返します。"""
    for env_key in ("VISUAL", "EDITOR"):
        raw = os.environ.get(env_key, "").strip()
        if not raw:
            continue
        try:
            parts = shlex.split(raw)
        except ValueError:
            parts = raw.split()
        if parts and shutil.which(parts[0]) is not None:
            return parts

    for candidate in _FALLBACK_CLI_EDITORS:
        found = shutil.which(candidate)
        if found is not None:
            return [candidate]
    return None


def can_open_local_file_externally(
    path: Path | None,
    *,
    allow_cli_editor: bool = True,
) -> bool:
    """ローカルパスに対して外部アプリまたは外部エディタを起動する手段があるか判定します。"""
    if path is None or not path.exists():
        return False
    if os.name == "nt" or sys.platform in {"win32", "darwin"}:
        return True
    if is_wsl() and _can_open_local_file_on_wsl():
        return True
    if has_gui_environment() and (
        shutil.which("xdg-open") is not None or shutil.which("gio") is not None
    ):
        return True
    if allow_cli_editor and _find_cli_editor_command() is not None:
        return True
    return False


def open_local_file_externally(
    path: Path,
    *,
    line_number: int | None = None,
    suspend_cm: Callable[[], AbstractContextManager[None]] | None = None,
    allow_cli_editor: bool = True,
) -> tuple[bool, str]:
    """
    ローカルファイルを外部アプリ（GUI環境・WSL）または外部エディタ（非GUI環境）で開きます。
    画像・PDF 等のバイナリプレビューでは `allow_cli_editor=False` を指定することで、
    CLI エディタへの誤フォールバックを防止し、WSL 環境では Windows 側既定アプリを優先します。
    CLI エディタを起動する場合は `suspend_cm`（app.suspend）経由で端末を安全に退避します。
    """
    if not path.exists():
        return False, "対象のファイルまたはディレクトリが見つかりません。"

    target_str = str(path)

    try:
        # 1. Windows / macOS ネイティブ GUI 環境では既定アプリで開く
        if os.name == "nt" or sys.platform == "win32":
            os.startfile(target_str)  # type: ignore[attr-defined]
            return True, "外部アプリで開きました。"

        if sys.platform == "darwin":
            if shutil.which("open") is not None:
                _spawn_detached(["open", target_str])
                return True, "外部アプリで開きました。"

        # 2. WSL 環境では Windows 側既定アプリを優先
        #    （WSLg 有効時の xdg-open 未対応・CLI エディタ誤起動を防ぐ）
        #    allow_cli_editor=True かつ行番号指定があるテキストファイルは後段へ回す。
        if is_wsl() and (not allow_cli_editor or line_number is None):
            wsl_result = _open_local_file_on_wsl(path)
            if wsl_result is not None:
                return wsl_result

        # 3. Linux GUI 環境（非 WSL、または WSL で上記未使用時）では既定アプリで開く
        if has_gui_environment():
            if shutil.which("xdg-open") is not None:
                _spawn_detached(["xdg-open", target_str])
                return True, "外部アプリで開きました。"
            if shutil.which("gio") is not None:
                _spawn_detached(["gio", "open", target_str])
                return True, "外部アプリで開きました。"

        # 4. 非 GUI 環境（SSH / コンテナ等）では許可時に CLI エディタを優先
        editor_cmd = (
            _find_cli_editor_command()
            if allow_cli_editor and path.is_file()
            else None
        )
        if editor_cmd is not None:
            cmd = list(editor_cmd)
            exe_name = Path(cmd[0]).name.lower()
            if line_number is not None and line_number > 0 and exe_name in _LINE_PLUS_EDITORS:
                cmd.append(f"+{line_number}")
            cmd.append(target_str)

            cm = suspend_cm() if suspend_cm is not None else nullcontext()
            with cm:
                subprocess.run(cmd, check=False)
            return True, "外部エディタで開きました。"

        # 5. WSL で CLI エディタが無い場合（または行番号ありで未使用だった場合）のフォールバック
        if is_wsl():
            wsl_result = _open_local_file_on_wsl(path)
            if wsl_result is not None:
                return wsl_result

        return False, "開ける外部アプリまたはエディタが見つかりません。"
    except Exception as err:
        return False, f"外部アプリ/エディタの起動に失敗しました: {err}"


__all__ = [
    "LinkKind",
    "ParsedLink",
    "can_open_browser",
    "can_open_local_file_externally",
    "has_gui_environment",
    "is_wsl",
    "open_local_file_externally",
    "open_url_in_browser",
    "parse_markdown_link",
]
