"""
拡張ツール用シークレットのメモリ内保持（SecretStore）および
プロジェクトローカル拡張ツール信頼レコード（TrustedProjectToolsStore / TOFU）管理モジュール。
"""

import json
import os
from pathlib import Path
import threading
from typing import Iterable, Literal

from gemio.core.context.materials import compute_sha256
from gemio.core.tools.loader import ProjectToolCandidate

TrustStatus = Literal["trusted", "new", "modified"]


def get_default_trust_store_path(home_dir: str | Path | None = None) -> Path:
    """ユーザーホーム配下の信頼済みプロジェクトツール記録ファイルパスを返します。"""
    base_home = Path(home_dir).resolve() if home_dir is not None else Path.home().resolve()
    return base_home / ".gemio" / "trusted_project_tools.json"


class SecretStore:
    """
    拡張ツール（Tavily / Parallel 等）が要求する API キー等のシークレットを
    メモリ内のみに安全に保持するストア。ディスクへの永続化や子プロセス環境変数への公開は行いません。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._secrets: dict[str, str] = {}

    def load_from_env(self, keys: Iterable[str]) -> list[str]:
        """
        指定されたキー名のうち `os.environ` に非空値が存在するものを取り込み、
        読み込んだキー名リストを返します（すでにストア内に値があるキーは上書きしません）。
        """
        loaded: list[str] = []
        with self._lock:
            for raw_key in keys:
                key = (raw_key or "").strip()
                if not key or key in self._secrets:
                    continue
                env_val = os.environ.get(key, "").strip()
                if env_val:
                    self._secrets[key] = env_val
                    loaded.append(key)
        return loaded

    def get(self, key: str) -> str | None:
        clean_key = (key or "").strip()
        if not clean_key:
            return None
        with self._lock:
            return self._secrets.get(clean_key)

    def set(self, key: str, value: str) -> None:
        clean_key = (key or "").strip()
        clean_val = (value or "").strip()
        if not clean_key:
            raise ValueError("シークレットキー名が空です。")
        if not clean_val:
            raise ValueError("シークレット値が空です。")
        with self._lock:
            self._secrets[clean_key] = clean_val

    def remove(self, key: str) -> bool:
        clean_key = (key or "").strip()
        with self._lock:
            return self._secrets.pop(clean_key, None) is not None

    def has(self, key: str) -> bool:
        val = self.get(key)
        return bool(val and val.strip())

    def list_keys(self) -> list[str]:
        with self._lock:
            return sorted(self._secrets.keys())


class TrustedProjectToolsStore:
    """
    `<project_root>/.gemio/tools/*.py` の SHA-256 信頼済みハッシュを
    ユーザーホーム領域（`~/.gemio/trusted_project_tools.json`）へ保存・検証するストア。
    """

    def __init__(self, store_path: str | Path | None = None) -> None:
        self.store_path: Path = (
            Path(store_path)
            if store_path is not None
            else get_default_trust_store_path()
        )
        self._lock = threading.Lock()
        self._records: dict[str, str] = {}
        self._load()

    @staticmethod
    def _make_record_key(project_path: Path, module_name: str) -> str:
        proj_digest = compute_sha256(str(project_path.resolve()))[:24]
        return f"{proj_digest}::{module_name.strip()}"

    def _load(self) -> None:
        with self._lock:
            if not self.store_path.exists() or self.store_path.is_symlink():
                self._records = {}
                return
            try:
                data = json.loads(self.store_path.read_text(encoding="utf-8"))
                trusted = data.get("trusted") if isinstance(data, dict) else None
                if isinstance(trusted, dict):
                    self._records = {
                        str(k): str(v)
                        for k, v in trusted.items()
                        if isinstance(k, str) and isinstance(v, str)
                    }
                else:
                    self._records = {}
            except Exception:
                self._records = {}

    def _save(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "trusted": dict(sorted(self._records.items()))}
        self.store_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def check_status(
        self,
        project_path: Path,
        candidate: ProjectToolCandidate,
    ) -> TrustStatus:
        """候補モジュールの信頼状態 ('trusted' | 'new' | 'modified') を判定します。"""
        key = self._make_record_key(project_path, candidate.module_name)
        with self._lock:
            recorded = self._records.get(key)
        if recorded is None:
            return "new"
        if recorded == candidate.sha256:
            return "trusted"
        return "modified"

    def mark_trusted(
        self,
        project_path: Path,
        candidate: ProjectToolCandidate,
    ) -> None:
        """候補モジュールの現在の SHA-256 を信頼済みとして記録・保存します。"""
        key = self._make_record_key(project_path, candidate.module_name)
        with self._lock:
            self._records[key] = candidate.sha256
            try:
                self._save()
            except Exception:
                pass


__all__ = [
    "SecretStore",
    "TrustStatus",
    "TrustedProjectToolsStore",
    "get_default_trust_store_path",
]
