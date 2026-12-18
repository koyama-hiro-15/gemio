"""
テストスイート共通フィクスチャ。

全テスト実行時にホームディレクトリ（HOME / USERPROFILE）をテストごとの
独立した一時ディレクトリへ自動隔離し、ホスト側の実 `~/.gemio/`
（profiles.toml, tools/, skills/, trusted_project_tools.json 等）が
テスト結果や並列実行時の挙動に影響しないようにします。
"""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_user_home(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """各テストの `Path.home()` を `tmp_path` とは別の一時ディレクトリへ隔離します。"""
    isolated_home = tmp_path_factory.mktemp("gemio_home")
    monkeypatch.setenv("HOME", str(isolated_home))
    monkeypatch.setenv("USERPROFILE", str(isolated_home))
    monkeypatch.delenv("HOMEDRIVE", raising=False)
    monkeypatch.delenv("HOMEPATH", raising=False)
    return isolated_home
