from contextlib import contextmanager
import time
from unittest.mock import MagicMock, patch

import pytest
from rich.console import Console
from textual.widgets import Button, Footer, Markdown, Static

from gemio.app import AppConfig, GemioController
from gemio.tui import (
    AskUserModal,
    FilePreviewModal,
    GemioApp,
    HelpModal,
    LinkActionModal,
)
from gemio.tui.links import (
    can_open_local_file_externally,
    open_local_file_externally,
    open_url_in_browser,
    parse_markdown_link,
)
from gemio.tui.widgets import TurnWidget
from tests.helpers.fake_client import FakeLLMClient

pytestmark = pytest.mark.tui


def _render_plain(widget, width: int = 80) -> str:
    console = Console(width=width, record=True)
    console.print(widget.render())
    return console.export_text()


def test_parse_markdown_link_variants(tmp_path):
    """Web URL, 相対パス(+行番号), file:// URI, アンカー, mailto の種別判定を検証する。"""
    target = tmp_path / "src" / "demo.py"
    target.parent.mkdir(parents=True)
    target.write_text("a\nb\nc\n", encoding="utf-8")

    web = parse_markdown_link("https://example.com/docs?q=1", project_path=tmp_path)
    assert web.kind == "web"
    assert web.copy_text == "https://example.com/docs?q=1"

    rel_frag = parse_markdown_link("src/demo.py#L2-L3", project_path=tmp_path)
    assert rel_frag.kind == "local_file"
    assert rel_frag.resolved_path == target.resolve()
    assert rel_frag.display_path == "src/demo.py"
    assert rel_frag.copy_text == "src/demo.py"
    assert rel_frag.line_number == 2

    rel_colon = parse_markdown_link("src/demo.py:3", project_path=tmp_path)
    assert rel_colon.kind == "local_file"
    assert rel_colon.resolved_path == target.resolve()
    assert rel_colon.line_number == 3

    file_uri = parse_markdown_link(f"{target.as_uri()}#L2", project_path=tmp_path)
    assert file_uri.kind == "local_file"
    assert file_uri.resolved_path == target.resolve()
    assert file_uri.display_path == "src/demo.py"
    assert file_uri.line_number == 2

    anchor = parse_markdown_link("#section-1", project_path=tmp_path)
    assert anchor.kind == "anchor"
    assert anchor.copy_text == "#section-1"

    mailto = parse_markdown_link("mailto:user@example.com", project_path=tmp_path)
    assert mailto.kind == "other"


def test_open_url_in_browser_detached_and_non_gui_safety():
    """
    1. http/https 以外の危険なスキームや制御文字は拒否すること
    2. GUI Linux や WSL では標準入出力を切り離して Popen 起動しシンプル文言を返すこと
    3. 非GUI素のLinuxでは CLI ブラウザを誤起動せず失敗を返すこと
    """
    ok_bad, _ = open_url_in_browser("javascript:alert(1)")
    assert ok_bad is False

    # GUI Linux
    with patch("gemio.tui.links.sys.platform", "linux"), \
         patch("gemio.tui.links.os.name", "posix"), \
         patch("gemio.tui.links.is_wsl", return_value=False), \
         patch("gemio.tui.links.has_gui_environment", return_value=True), \
         patch("gemio.tui.links.shutil.which", side_effect=lambda c: "/usr/bin/xdg-open" if c == "xdg-open" else None), \
         patch("gemio.tui.links.subprocess.Popen") as mock_popen:
        ok_gui, msg_gui = open_url_in_browser("https://example.com")
        assert ok_gui is True
        assert msg_gui == "ブラウザで開きました。"
        assert mock_popen.call_args.args[0] == ["xdg-open", "https://example.com"]
        assert mock_popen.call_args.kwargs["start_new_session"] is True

    # 非GUI Linux (CLIブラウザを起動させない)
    with patch("gemio.tui.links.sys.platform", "linux"), \
         patch("gemio.tui.links.os.name", "posix"), \
         patch("gemio.tui.links.is_wsl", return_value=False), \
         patch("gemio.tui.links.has_gui_environment", return_value=False):
        ok_headless, _ = open_url_in_browser("https://example.com")
        assert ok_headless is False

    # 制御文字を含む URL は拒否されること
    ok_ctrl, _ = open_url_in_browser("https://example.com/\ncalc.exe")
    assert ok_ctrl is False

    # WSL 非GUI -> powershell.exe (-EncodedCommand) でクエリや特殊文字を安全に開くこと
    import base64

    query_url = "https://example.com/path?foo=1&bar=2&q='$(calc)'"
    with patch("gemio.tui.links.sys.platform", "linux"), \
         patch("gemio.tui.links.os.name", "posix"), \
         patch("gemio.tui.links.is_wsl", return_value=True), \
         patch("gemio.tui.links.has_gui_environment", return_value=False), \
         patch("gemio.tui.links.shutil.which", side_effect=lambda c: "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe" if c in {"powershell.exe", "explorer.exe"} else None), \
         patch("gemio.tui.links.subprocess.Popen") as mock_popen:
        ok_wsl_ps, msg_wsl_ps = open_url_in_browser(query_url)
        assert ok_wsl_ps is True
        assert msg_wsl_ps == "ブラウザで開きました。"
        cmd = mock_popen.call_args.args[0]
        assert cmd[:4] == [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
        ]
        decoded_script = base64.b64decode(cmd[4]).decode("utf-16-le")
        assert decoded_script == (
            "Start-Process -FilePath 'https://example.com/path?foo=1&bar=2&q=''$(calc)'''"
        )

    # WSL 非GUI (powershell.exe も無い場合) -> explorer.exe フォールバック
    with patch("gemio.tui.links.sys.platform", "linux"), \
         patch("gemio.tui.links.os.name", "posix"), \
         patch("gemio.tui.links.is_wsl", return_value=True), \
         patch("gemio.tui.links.has_gui_environment", return_value=False), \
         patch("gemio.tui.links.shutil.which", side_effect=lambda c: "/mnt/c/Windows/explorer.exe" if c == "explorer.exe" else None), \
         patch("gemio.tui.links.subprocess.Popen") as mock_popen:
        ok_wsl, msg_wsl = open_url_in_browser("https://example.com")
        assert ok_wsl is True
        assert msg_wsl == "ブラウザで開きました。"
        assert mock_popen.call_args.args[0] == ["explorer.exe", "https://example.com"]


def test_open_local_file_externally_gui_and_non_gui_editor(tmp_path):
    """
    1. GUI 環境では既定アプリで非同期起動すること
    2. 非 GUI 環境では suspend_cm 内で $EDITOR (+行番号) を同期実行すること
    """
    sample = tmp_path / "note.py"
    sample.write_text("print('hi')\n", encoding="utf-8")

    # GUI Linux
    with patch("gemio.tui.links.sys.platform", "linux"), \
         patch("gemio.tui.links.os.name", "posix"), \
         patch("gemio.tui.links.is_wsl", return_value=False), \
         patch("gemio.tui.links.has_gui_environment", return_value=True), \
         patch("gemio.tui.links.shutil.which", side_effect=lambda c: "/usr/bin/xdg-open" if c == "xdg-open" else None), \
         patch("gemio.tui.links.subprocess.Popen") as mock_popen:
        ok, msg = open_local_file_externally(sample, line_number=12)
        assert ok is True
        assert msg == "外部アプリで開きました。"
        assert mock_popen.call_args.args[0] == ["xdg-open", str(sample)]

    # 非 GUI + $EDITOR + suspend_cm
    suspend_events: list[str] = []

    @contextmanager
    def fake_suspend():
        suspend_events.append("enter")
        try:
            yield
        finally:
            suspend_events.append("exit")

    with patch("gemio.tui.links.sys.platform", "linux"), \
         patch("gemio.tui.links.os.name", "posix"), \
         patch("gemio.tui.links.is_wsl", return_value=False), \
         patch("gemio.tui.links.has_gui_environment", return_value=False), \
         patch.dict("os.environ", {"EDITOR": "vim"}, clear=True), \
         patch("gemio.tui.links.shutil.which", side_effect=lambda c: "/usr/bin/vim" if c == "vim" else None), \
         patch("gemio.tui.links.subprocess.run") as mock_run:
        ok_ed, msg_ed = open_local_file_externally(
            sample,
            line_number=12,
            suspend_cm=fake_suspend,
        )
        assert ok_ed is True
        assert msg_ed == "外部エディタで開きました。"
        assert suspend_events == ["enter", "exit"]
        mock_run.assert_called_once_with(["vim", "+12", str(sample)], check=False)


def test_open_local_file_externally_wsl_and_no_cli_editor(tmp_path):
    """
    1. WSLg 有効（xdg-open / vim あり）でも allow_cli_editor=False の場合は
       wslpath -w 変換後の Windows パスで explorer.exe を起動すること
    2. wslview がある場合は wslview を優先すること
    3. wslpath が無い環境では cwd=parent かつファイル名のみで explorer.exe を起動すること
    4. 非 GUI・非 WSL で allow_cli_editor=False の場合は CLI エディタを起動せず失敗すること
    5. can_open_local_file_externally も allow_cli_editor=False を考慮すること
    """
    import base64

    image = tmp_path / "preview.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    fake_win_path = r"\\wsl.localhost\Ubuntu\tmp\preview.png"

    # 1. WSLg 有効 + xdg-open + vim + explorer.exe + wslpath
    def _which_explorer(cmd: str) -> str | None:
        return {
            "xdg-open": "/usr/bin/xdg-open",
            "vim": "/usr/bin/vim",
            "explorer.exe": "/mnt/c/Windows/explorer.exe",
            "wslpath": "/usr/bin/wslpath",
        }.get(cmd)

    completed = MagicMock(returncode=0, stdout=f"{fake_win_path}\n")
    with patch("gemio.tui.links.sys.platform", "linux"), \
         patch("gemio.tui.links.os.name", "posix"), \
         patch("gemio.tui.links.is_wsl", return_value=True), \
         patch("gemio.tui.links.has_gui_environment", return_value=True), \
         patch.dict("os.environ", {"EDITOR": "vim"}, clear=True), \
         patch("gemio.tui.links.shutil.which", side_effect=_which_explorer), \
         patch("gemio.tui.links.subprocess.run", return_value=completed) as mock_run, \
         patch("gemio.tui.links.subprocess.Popen") as mock_popen:
        ok, msg = open_local_file_externally(image, allow_cli_editor=False)
        assert ok is True
        assert msg == "外部アプリで開きました。"
        mock_run.assert_called_once_with(
            ["wslpath", "-w", "--", str(image)],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        assert mock_popen.call_args.args[0] == ["explorer.exe", fake_win_path]
        assert mock_popen.call_args.kwargs["start_new_session"] is True

    # 2. WSL + wslview 優先
    def _which_wslview(cmd: str) -> str | None:
        return {
            "wslview": "/usr/bin/wslview",
            "explorer.exe": "/mnt/c/Windows/explorer.exe",
            "xdg-open": "/usr/bin/xdg-open",
        }.get(cmd)

    with patch("gemio.tui.links.sys.platform", "linux"), \
         patch("gemio.tui.links.os.name", "posix"), \
         patch("gemio.tui.links.is_wsl", return_value=True), \
         patch("gemio.tui.links.has_gui_environment", return_value=True), \
         patch("gemio.tui.links.shutil.which", side_effect=_which_wslview), \
         patch("gemio.tui.links.subprocess.Popen") as mock_popen:
        ok, msg = open_local_file_externally(image, allow_cli_editor=False)
        assert ok is True
        assert msg == "外部アプリで開きました。"
        assert mock_popen.call_args.args[0] == ["wslview", str(image)]

    # 3. WSL + wslpath なし -> cwd=parent + ファイル名のみで explorer.exe 起動
    with patch("gemio.tui.links.sys.platform", "linux"), \
         patch("gemio.tui.links.os.name", "posix"), \
         patch("gemio.tui.links.is_wsl", return_value=True), \
         patch("gemio.tui.links.has_gui_environment", return_value=False), \
         patch("gemio.tui.links.shutil.which", side_effect=lambda c: "/mnt/c/Windows/explorer.exe" if c == "explorer.exe" else None), \
         patch("gemio.tui.links.subprocess.Popen") as mock_popen:
        ok, msg = open_local_file_externally(image, allow_cli_editor=False)
        assert ok is True
        assert msg == "外部アプリで開きました。"
        assert mock_popen.call_args.args[0] == ["explorer.exe", image.name]
        assert mock_popen.call_args.kwargs["cwd"] == str(image.parent)

    # 3b. WSL + explorer.exe なし + powershell.exe + wslpath
    with patch("gemio.tui.links.sys.platform", "linux"), \
         patch("gemio.tui.links.os.name", "posix"), \
         patch("gemio.tui.links.is_wsl", return_value=True), \
         patch("gemio.tui.links.has_gui_environment", return_value=False), \
         patch("gemio.tui.links.shutil.which", side_effect=lambda c: f"/bin/{c}" if c in {"powershell.exe", "wslpath"} else None), \
         patch("gemio.tui.links.subprocess.run", return_value=completed), \
         patch("gemio.tui.links.subprocess.Popen") as mock_popen:
        ok, msg = open_local_file_externally(image, allow_cli_editor=False)
        assert ok is True
        assert msg == "外部アプリで開きました。"
        cmd = mock_popen.call_args.args[0]
        assert cmd[:4] == [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
        ]
        decoded = base64.b64decode(cmd[4]).decode("utf-16-le")
        assert decoded == f"Start-Process -FilePath '{fake_win_path}'"

    # 4 & 5. 非 GUI・非 WSL で vim のみある場合、allow_cli_editor=False は起動不可
    with patch("gemio.tui.links.sys.platform", "linux"), \
         patch("gemio.tui.links.os.name", "posix"), \
         patch("gemio.tui.links.is_wsl", return_value=False), \
         patch("gemio.tui.links.has_gui_environment", return_value=False), \
         patch.dict("os.environ", {"EDITOR": "vim"}, clear=True), \
         patch("gemio.tui.links.shutil.which", side_effect=lambda c: "/usr/bin/vim" if c == "vim" else None), \
         patch("gemio.tui.links.subprocess.run") as mock_run:
        assert can_open_local_file_externally(image, allow_cli_editor=False) is False
        assert can_open_local_file_externally(image, allow_cli_editor=True) is True
        ok, _ = open_local_file_externally(image, allow_cli_editor=False)
        assert ok is False
        mock_run.assert_not_called()

    # 6. WSL で line_number=None かつ allow_cli_editor=True の場合も Windows 側ランチャー優先
    with patch("gemio.tui.links.sys.platform", "linux"), \
         patch("gemio.tui.links.os.name", "posix"), \
         patch("gemio.tui.links.is_wsl", return_value=True), \
         patch("gemio.tui.links.has_gui_environment", return_value=True), \
         patch.dict("os.environ", {"EDITOR": "vim"}, clear=True), \
         patch("gemio.tui.links.shutil.which", side_effect=_which_explorer), \
         patch("gemio.tui.links.subprocess.run", return_value=completed), \
         patch("gemio.tui.links.subprocess.Popen") as mock_popen:
        ok, _ = open_local_file_externally(image)
        assert ok is True
        assert mock_popen.call_args.args[0] == ["explorer.exe", fake_win_path]


async def test_tui_web_link_click_copy_and_browser_open(tmp_path):
    """
    1. AssistantMessageCard 内の Web リンククリックで LinkActionModal が開き、
       app.open_url が自動呼び出しされないこと
    2. [コピー] で copy_to_clipboard とシンプル通知が呼ばれること
    3. [ブラウザで開く] が can_open_browser=False では無効化され、利用可能環境では起動・通知されること
    """
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        tw = TurnWidget("検索して")
        app.timeline.mount_entry(tw, force_scroll=True)
        tw.assistant_card.set_response(
            "詳細は [公式ドキュメント](https://example.com/docs) を参照してください。"
        )
        await pilot.pause()

        md = tw.assistant_card.query_one(Markdown)
        assert md._open_links is False

        with patch.object(app, "open_url") as mock_auto_open, \
             patch.object(app, "copy_to_clipboard") as mock_copy, \
             patch.object(app, "notify") as mock_notify, \
             patch("gemio.tui.app.can_open_browser", return_value=True):
            md.post_message(Markdown.LinkClicked(md, "https://example.com/docs"))
            await pilot.pause()

            mock_auto_open.assert_not_called()
            assert isinstance(app.screen, LinkActionModal)
            addr_text = _render_plain(app.screen.query_one("#link-address-box", Static))
            assert "https://example.com/docs" in addr_text

            await pilot.click("#btn-link-copy")
            await pilot.pause()
            mock_copy.assert_called_once_with("https://example.com/docs")
            mock_notify.assert_called_with("クリップボードにコピーしました。")

        # 再度クリックして [ブラウザで開く]
        with patch("gemio.tui.app.can_open_browser", return_value=True), \
             patch("gemio.tui.app.open_url_in_browser", return_value=(True, "ブラウザで開きました。")) as mock_open_br, \
             patch.object(app, "notify") as mock_notify:
            md.post_message(Markdown.LinkClicked(md, "https://example.com/docs"))
            await pilot.pause()
            assert isinstance(app.screen, LinkActionModal)
            await pilot.click("#btn-link-open-browser")
            await pilot.pause()
            mock_open_br.assert_called_once_with("https://example.com/docs")
            mock_notify.assert_called_with("ブラウザで開きました。", severity="information")

        # can_open_browser() == False の環境ではブラウザ起動ボタンが無効化されること
        with patch("gemio.tui.app.can_open_browser", return_value=False):
            md.post_message(Markdown.LinkClicked(md, "https://example.com/docs"))
            await pilot.pause()
            assert isinstance(app.screen, LinkActionModal)
            assert app.screen.query_one("#btn-link-open-browser", Button).disabled is True
            await pilot.press("escape")
            await pilot.pause()


async def test_tui_local_file_link_preview_external_and_secret_block(tmp_path):
    """
    1. プロジェクト内ローカルファイルリンク (#L2) で LinkActionModal -> FilePreviewModal が開き、
       本文・指定行表示・モーダル内コピー・外部起動が動作すること
    2. .env リンクではプレビューボタンが無効化されること
    """
    target = tmp_path / "src" / "hello.py"
    target.parent.mkdir(parents=True)
    target.write_text("line_one = 1\nline_two = 2\nline_three = 3\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=abc", encoding="utf-8")

    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        tw = TurnWidget("file")
        app.timeline.mount_entry(tw, force_scroll=True)
        tw.assistant_card.set_response("[hello.py](src/hello.py#L2)")
        await pilot.pause()
        md = tw.assistant_card.query_one(Markdown)

        with patch("gemio.tui.app.can_open_local_file_externally", return_value=True), \
             patch("gemio.tui.app.open_local_file_externally", return_value=(True, "外部エディタで開きました。")) as mock_ext, \
             patch.object(app, "copy_to_clipboard") as mock_copy, \
             patch.object(app, "notify") as mock_notify:
            md.post_message(Markdown.LinkClicked(md, "src/hello.py#L2"))
            await pilot.pause()
            assert isinstance(app.screen, LinkActionModal)
            assert app.screen.query_one("#btn-link-preview", Button).disabled is False
            assert app.screen.query_one("#btn-link-open-external", Button).disabled is False

            await pilot.click("#btn-link-preview")
            await pilot.pause()
            assert isinstance(app.screen, FilePreviewModal)
            preview_text = _render_plain(app.screen.query_one("#file-preview-body", Static))
            assert "line_two = 2" in preview_text

            await pilot.click("#btn-preview-copy")
            await pilot.pause()
            mock_copy.assert_called_once_with("src/hello.py")
            mock_notify.assert_called_with("クリップボードにコピーしました。")

            await pilot.click("#btn-preview-open-external")
            await pilot.pause()
            mock_ext.assert_called_once()
            assert mock_ext.call_args.args[0] == target.resolve()
            assert mock_ext.call_args.kwargs["line_number"] == 2
            mock_notify.assert_called_with("外部エディタで開きました。", severity="information")

        # .env リンクはプレビュー不可（disabled=True）
        md.post_message(Markdown.LinkClicked(md, ".env"))
        await pilot.pause()
        assert isinstance(app.screen, LinkActionModal)
        assert app.screen.query_one("#btn-link-preview", Button).disabled is True
        await pilot.press("escape")
        await pilot.pause()


async def test_modals_markdown_links_are_intercepted_by_gemio_app(tmp_path):
    """
    HelpModal や AskUserModal 内の Markdown も open_links=False となっており、
    リンククリック時に app.open_url ではなく LinkActionModal が開くこと
    """
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        # HelpModal
        await pilot.press("f1")
        await pilot.pause()
        assert isinstance(app.screen, HelpModal)
        help_mds = list(app.screen.query(Markdown))
        assert help_mds and all(m._open_links is False for m in help_mds)

        with patch.object(app, "open_url") as mock_auto_open:
            help_mds[0].post_message(Markdown.LinkClicked(help_mds[0], "https://example.com/help"))
            await pilot.pause()
            mock_auto_open.assert_not_called()
            assert isinstance(app.screen, LinkActionModal)
            await pilot.press("escape")
            await pilot.pause()
            assert isinstance(app.screen, HelpModal)
        await pilot.press("escape")
        await pilot.pause()

        # AskUserModal
        ask_modal = AskUserModal("確認: [リンク](https://example.com/ask)", context="背景")
        app.push_screen(ask_modal)
        await pilot.pause()
        ask_mds = list(app.screen.query(Markdown))
        assert ask_mds and all(m._open_links is False for m in ask_mds)
        ask_mds[-1].post_message(Markdown.LinkClicked(ask_mds[-1], "https://example.com/ask"))
        await pilot.pause()
        assert isinstance(app.screen, LinkActionModal)
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, AskUserModal)
        await pilot.press("escape")
        await pilot.pause()


async def test_redraw_screen_four_entry_points_and_footer_layout_80x24(tmp_path):
    """
    画面復旧機能が 4 経路 (Ctrl+L / F8 / /redraw・/refresh / Footer表示 & コマンドパレット)
    すべてから実行でき、80x24 の Footer 1行内に収まること
    """
    cfg = AppConfig(project_path=tmp_path)
    ctrl = GemioController(cfg, client_factory=FakeLLMClient.make_factory())
    app = GemioApp(ctrl)

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        footer = app.query_one(Footer)
        # 高負荷並列実行時でも FooterKey の初期レイアウト確定を待機してから検証する
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if footer.children and all(c.region.width > 0 for c in footer.children):
                break
            await pilot.pause(0.02)
        assert footer.region.height == 1
        assert len(footer.children) > 0
        for child in footer.children:
            assert footer.region.contains_region(child.region)

        with patch.object(app, "action_redraw_screen", wraps=app.action_redraw_screen) as spy_redraw:
            # 1. Ctrl+L
            await pilot.press("ctrl+l")
            await pilot.pause()
            assert spy_redraw.call_count == 1

            # 2. F8
            await pilot.press("f8")
            await pilot.pause()
            assert spy_redraw.call_count == 2

            # 3. /redraw と /refresh (AI処理中でも実行可能)
            with patch.object(GemioController, "is_busy", new_callable=lambda: property(lambda self: True)):
                app.composer.editor.insert("/redraw")
                await pilot.press("ctrl+j")
                await pilot.pause()
                assert spy_redraw.call_count == 3

                app.composer.editor.insert("/refresh")
                await pilot.press("ctrl+j")
                await pilot.pause()
                assert spy_redraw.call_count == 4

            # 4. コマンドパレット項目に含まれていること
            from gemio.tui.commands_palette import GemioCommandProvider

            provider = GemioCommandProvider(app.screen)
            cmds = [title for title, _, _ in provider._collect_commands()]
            assert any("/redraw" in t for t in cmds)
