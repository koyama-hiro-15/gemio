"""
テストスイート共通フィクスチャおよび pytest フック。

- 全テスト実行時にホームディレクトリ（HOME / USERPROFILE）をテストごとの
  独立した一時ディレクトリへ自動隔離し、ホスト側の実 `~/.gemio/`
  （profiles.toml, tools/, skills/, trusted_project_tools.json 等）が
  テスト結果や並列実行時の挙動に影響しないようにします。
- `pytest-xdist` の `-n auto` 実行時、Linux コンテナ（Docker 等）の
  cgroup v2 / v1 CPU quota 制限を自動検出し、ワーカー数をコンテナの
  割り当てコア数に合わせます。
"""

import os
from pathlib import Path

import pytest

_CGROUP_V2_CPU_MAX = Path("/sys/fs/cgroup/cpu.max")
_CGROUP_V1_QUOTA = Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
_CGROUP_V1_PERIOD = Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us")


def _detect_cgroup_cpu_limit() -> int | None:
    """Linux cgroup v2 / v1 の CPU quota から利用可能コア数（切り捨て）を取得する。"""
    # cgroup v2: "<quota> <period>" または "max <period>"
    if _CGROUP_V2_CPU_MAX.is_file():
        try:
            parts = _CGROUP_V2_CPU_MAX.read_text(encoding="utf-8").strip().split()
            if len(parts) == 2 and parts[0] != "max":
                quota, period = int(parts[0]), int(parts[1])
                if quota > 0 and period > 0:
                    return max(1, quota // period)
        except (OSError, ValueError):
            pass

    # cgroup v1: cpu.cfs_quota_us / cpu.cfs_period_us
    if _CGROUP_V1_QUOTA.is_file() and _CGROUP_V1_PERIOD.is_file():
        try:
            quota = int(_CGROUP_V1_QUOTA.read_text(encoding="utf-8").strip())
            period = int(_CGROUP_V1_PERIOD.read_text(encoding="utf-8").strip())
            if quota > 0 and period > 0:
                return max(1, quota // period)
        except (OSError, ValueError):
            pass

    return None


@pytest.hookimpl(optionalhook=True, tryfirst=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int | None:
    """コンテナの cgroup CPU 制限を考慮して `-n auto` のワーカー数を決定する。"""
    # 環境変数による明示指定があれば pytest-xdist 標準の優先処理へ委ねる
    if os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS"):
        return None
    cgroup_limit = _detect_cgroup_cpu_limit()
    if cgroup_limit is None:
        return None
    host_cpus = os.cpu_count() or cgroup_limit
    return min(cgroup_limit, host_cpus)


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
