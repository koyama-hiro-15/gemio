# #022 `in_container` モード廃止・`host_docker` 一本化 設計書

**作成日:** 2026年12月07日  
**最終更新日:** 2026年12月07日  
**ステータス:** 実装完了（現行）  
**対象システム:** `src/gemio/project/developer.py`, `src/gemio/app/{controller,state}.py`, `src/gemio/tui/{app,links,__init__}.py`, `src/gemio/tui/screens/{api_key.py,sandbox.py,__init__.py}`, `src/gemio/tui/styles/app.tcss`, `tests/`, `manuals/`, `docs/`  

### 【要約】
後続の OpenAI 互換クライアント実装（[`#023`](./023_openai_compat_mvp/README.md)）に先立ち、開発者モード（`--dev`）のコンテナ内直接起動機能（`in_container`）を全面廃止し、ホスト OS 起動 ➔ `docker exec` 委譲（従来の `host_docker` 方式）へ一本化する設計書です。`_is_running_in_container()`、`execution_mode`、`ApiKeyModal`、遅延クライアント初期化、`prctl(PR_SET_DUMPABLE, 0)`、`/proc/1/environ` 走査を完全撤去し、マルチプロバイダ対応に向けた構造簡素化と安全性の明確化を行います。

---

## 1. 背景と設計判断（ADR）

### 1.1 課題
1. **`in_container` は Gemio 推奨の完全オフラインサンドボックスと構造的に相反する**:
   * Gemio の推奨構成（`compose.yaml`）は `network_mode: none` によるコンテナ外部通信遮断だが、`in_container` はコンテナ内部から LLM API へ通信する必要があるためネットワーク隔離を適用できない。
   * ローカル LLM（Ollama / LM Studio 等）利用時も、ホスト OS 起動なら `http://localhost:...` へ直接接続できるが、`in_container` ではコンテナからホスト側への通信経路開放が必要になり隔離性と衝突する。
2. **全 4 層に跨る高い実装・保守コスト**:
   * `in_container` のためだけに、ローカルシェル直接実行分岐・コンテナ内実体判定（`_is_running_in_container`）・`prctl(PR_SET_DUMPABLE, 0)`・`/proc/1/environ` 検査・`GemioController` の遅延クライアント初期化（`ai_client: LLMClient | None`）・`ApiKeyModal`・ブラウザ起動の `in_container` 分岐が分散している。
   * マルチプロバイダ導入（`#023`）時に `ApiKeyModal` や遅延初期化がプロバイダ種別・ローカル LLM（API キー任意）と組み合わさり、不要な複雑さがさらに増大する。

### 1.2 決定仕様（案 1 採用）
| 項目 | 決定仕様 |
| :--- | :--- |
| **開発者モード（`--dev`）の実行方式** | **ホスト OS からの `docker exec` 委譲のみに一本化**する。ローカルシェルを直接起動するコードパスは完全に削除する。 |
| **`_is_running_in_container()` ＆ `execution_mode`** | **完全削除**する。ローカルシェル実行コード自体が消滅するためホスト誤実行防止用のコンテナ内判定は不要となり、動作モードは `is_dev_mode`（基本モード `Project` vs 開発者モード `DeveloperProject`）の 2 値へ単純化される。 |
| **コンテナ内環境での起動時の振る舞い** | ・`--dev` なし: 通常モード（`Project`：外部プロセス起動なし）でそのまま動作する。<br>・`--dev` あり: 通常の Docker コンテナ検出・検証が実行され、`docker` コマンド不在またはコンテナ未検出により通常の `SandboxSecurityError` で終了する（専用フォールバックや専用判定は設けない）。 |
| **クライアント初期化** | `GemioController` における遅延初期化（`needs_api_key_input` / `set_api_key()`）および `ApiKeyModal` を完全撤去し、起動時に必ず `ai_client` / `chat_agent` を初期化する。 |

---

## 2. 影響範囲とモジュール別対応一覧

### 2.1 `src/gemio/project/developer.py`（`DeveloperProject`）
| 対象シンボル・箇所 | 対応内容 |
| :--- | :--- |
| `self.execution_mode` | **削除**（`__init__`・`_verify_and_setup_sandbox`・`_detect_container_sensitive_env_keys`・`inspect_sandbox_status`・`run_sandbox_command` の全参照を撤去）。 |
| `_is_running_in_container()` | **削除**。 |
| `_disable_process_dumpable()` | **削除**（`ctypes` / `prctl(PR_SET_DUMPABLE, 0)`）。 |
| `_validate_in_container_security()` | **削除**（`/var/run/docker.sock`・`/proc/1/status` のコンテナ内自己検査。ホスト側からの `docker inspect` 検査 `_validate_and_configure_docker_container()` は維持）。 |
| `_verify_and_setup_sandbox()` | 常に `target = self.container_name or self._discover_container_for_workspace()` ➔ `self._validate_and_configure_docker_container(target)` を実行するよう一本化。 |
| `_detect_container_sensitive_env_keys()` | `in_container` 分岐（`os.environ`・`/proc/1/environ` 走査）を削除し、サニタイズ済み `docker inspect` の `Config.Env` ＆ `docker exec` プローブ結果の検査のみに一本化。 |
| `inspect_sandbox_status()` | `if self.execution_mode == "host_docker": ... else: ...` の `else` ブロック（コンテナ内直接検査・`/proc/self/mountinfo`・`/proc/net/dev`）を削除し、`docker inspect` + `docker exec` プローブに一本化。<br>※戻り値辞書から `"execution_mode"` キーを削除（`"container_name"` は `self.container_name or ""`）。<br>※`_collect_local_workspace_raw_entries()` は `probe_entries is None` 時のフォールバックとして引き続き維持する。 |
| `run_sandbox_command()` | `in_container` のローカル `/bin/bash`・`/bin/sh` 直接実行分岐を削除し、`docker exec -w <container_cwd> <container_name> /bin/sh -c <command>` のみに一本化。`env_label` は `f"Docker Container ({self.container_name})"` に統一。 |
| `shutil` import | `run_sandbox_command()` の `shutil.which("/bin/bash")` 撤去後に未使用となる場合は整理する。 |

### 2.2 `src/gemio/app/`（`controller.py`, `state.py`）
| ファイル | 対象シンボル・箇所 | 対応内容 |
| :--- | :--- | :--- |
| `src/gemio/app/controller.py` | `_has_env_gemini_api_key()` | **削除**（API キー未設定時のエラーは従来通り `GenAIClient()` 初期化時の `ValueError` を `cli/main.py` が捕捉する）。 |
| `src/gemio/app/controller.py` | `needs_api_key_input`, `is_in_container`, `set_api_key()`, `_needs_api_key_input` | **削除**。コンストラクタ内で無条件に `self._init_ai_agents(api_key=api_key)` を呼び出す。 |
| `src/gemio/app/controller.py` | `self.ai_client`, `self.chat_agent`, `is_client_ready`, `_ensure_client_ready()` | `self.ai_client: LLMClient`・`self.chat_agent: ChatAgent` として常に初期化済み状態にする（`is_client_ready` は後方互換プロパティとして `True` 相当を返すか、呼び出し箇所整理後に不要な `None` ガードを簡素化）。 |
| `src/gemio/app/controller.py` | `get_snapshot()` | `SessionSnapshot` 生成時の `execution_mode` 引数を削除。 |
| `src/gemio/app/state.py` | `SessionSnapshot` | `execution_mode: str` フィールドを削除。`mode_badge_text` は `DEV:{container_name or 'docker'}`、`mode_display_label` は `開発者モード (Docker: {container_name})` に一本化。 |

### 2.3 `src/gemio/tui/`（`app.py`, `links.py`, `screens/`, `styles/app.tcss`, `__init__.py`）
| ファイル | 対応内容 |
| :--- | :--- |
| `src/gemio/tui/screens/api_key.py` | **ファイル削除**（`ApiKeyModal` 撤去）。 |
| `src/gemio/tui/screens/__init__.py`<br>`src/gemio/tui/__init__.py` | `ApiKeyModal` の import および `__all__` エントリを削除。 |
| `src/gemio/tui/styles/app.tcss` | `ApiKeyModal` のスタイルセレクタを削除。 |
| `src/gemio/tui/app.py` | ・`ApiKeyModal` import、`_run_startup_onboarding()` の `needs_api_key_input` 分岐、および `_on_startup_api_key_entered()` を削除（オンボーディングは `TrustConsentModal` ➔ 拡張ツール TOFU 確認 ➔ サンドボックス危険警告の順へ単純化）。<br>・`can_open_browser()` / `open_url_in_browser()` 呼び出しから `in_container=self.controller.is_in_container` 引数を削除。<br>・`action_select_model()` の `auto_fetch` 条件から `is_client_ready` チェックを簡素化。 |
| `src/gemio/tui/links.py` | `can_open_browser()` および `open_url_in_browser()` から `in_container: bool = False` 引数・分岐を削除（Linux の非 GUI 環境では既存の `has_gui_environment()` 判定により引き続き安全に `False` となる）。 |
| `src/gemio/tui/screens/sandbox.py` | `_populate_developer_mode()` から `execution_mode` 分岐と `"In-Container (Dev Container内直接実行)"` 表記を削除し、`f"Docker Sandbox ({st.get('container_name', '')})"` 等へ一本化。 |

---

## 3. テスト移行方針（`tests/`）

現行テストのうち、`DeveloperProject` の簡易スタブとして `patch.object(DeveloperProject, "_is_running_in_container", return_value=True)` を流用している箇所が 6 ファイルに存在する。これらを以下のように整理・移行する。

| テストファイル | 移行内容 |
| :--- | :--- |
| `tests/test_project_developer.py` | ・`in_container` 専用テスト（`test_is_running_in_container_strict_check`, `test_in_container_initialization_and_command_execution`, `test_in_container_rejects_docker_sock`, `test_in_container_allows_startup_and_warns_when_api_keys_in_environ`, `test_in_container_security_passes_when_clean`）を削除。<br>・`host_docker` 側の起動検証・コマンド実行・承認・タイムアウト・キャンセル・`inspect_sandbox_status`・機密環境変数警告テストで同等の安全検証を網羅する（`_verify_and_setup_sandbox` または `docker inspect` モックへ整理）。 |
| `tests/test_app_controller_and_commands.py` | ・`test_controller_deferred_api_key_and_trust_consent_lifecycle` から `in_container` / `set_api_key` 検証を削除し、`--trust` 初期同意ライフサイクル検証へ整理。<br>・`test_controller_client_factory_with_deferred_api_key` は削除（`test_controller_client_factory_di_lifecycle` で `client_factory` の `api_key` 受け渡しを検証）。 |
| `tests/test_cli_main.py` | `DeveloperProject._is_running_in_container` パッチ箇所を `docker inspect` ベースのモック（または `_validate_and_configure_docker_container` モック）へ更新。 |
| `tests/test_core_tools_and_prompts.py` | 同上（`DeveloperProject` 初期化モックを `docker` 委譲前提へ更新）。 |
| `tests/test_tui_modals.py` | ・`ApiKeyModal` の import・オンボーディング Step 1 検証・高さフィット一覧からの除外。<br>・`TrustConsentModal` ➔ `SandboxStatusModal`（danger 警告）のオンボーディング連鎖検証は `host_docker` 構成で維持。 |
| `tests/test_tui_links_and_redraw.py` | `in_container=True` ブラウザ無効化テストを削除し、通常環境（および非 GUI 環境）でのリンク操作・コピー・ローカルプレビュー検証を維持。 |

---

## 4. 作業計画（2 ステージ）

| Stage | 作業内容 | 対象ファイル | 完了基準（Exit Criteria） |
| :---: | :--- | :--- | :--- |
| **Stage A-1** | **プロダクションコードからの `in_container` 完全撤去** | `src/gemio/project/developer.py`<br>`src/gemio/app/{controller,state}.py`<br>`src/gemio/tui/{app,links,__init__}.py`<br>`src/gemio/tui/screens/{api_key.py(削除),sandbox.py,__init__.py}`<br>`src/gemio/tui/styles/app.tcss` | ・`src/gemio/` 配下に `in_container`・`execution_mode`・`ApiKeyModal`・`_is_running_in_container`・`PR_SET_DUMPABLE` の参照が 0 件であること<br>・変更した全 Python ファイルの `syntax_check` PASS |
| **Stage A-2** | **テスト移行・検証・ドキュメント同期（`#022` 完了）** | `tests/test_project_developer.py`<br>`tests/test_app_controller_and_commands.py`<br>`tests/test_cli_main.py`<br>`tests/test_core_tools_and_prompts.py`<br>`tests/test_tui_{modals,links_and_redraw}.py`<br>`docs/design/005_*.md` (注記), `docs/README.md`, `docs/PROJECT_SUMMARY.md`, `manuals/{02,06,07,08}_*.md`, `CHANGELOG.md` | ・全テスト（AST 境界ガード含む）100% PASS<br>・`manuals/07_ARCHITECTURE_REFERENCE.md` 等のドキュメントが `host_docker` 一本化へ同期済みであること |

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-12-07 | AI Agent | 設計完了（実装準備中） | 初版作成。案 1（`in_container`・`_is_running_in_container()`・`execution_mode`・`ApiKeyModal`・遅延初期化の完全撤去）に基づく影響範囲・テスト移行方針・作業計画を策定。 |
| 2026-12-07 | AI Agent | 実装完了（現行） | Stage A-1（プロダクションコードからの完全撤去）・Stage A-2（テスト移行・全153件テスト合格・ドキュメント同期）を完了。 |
