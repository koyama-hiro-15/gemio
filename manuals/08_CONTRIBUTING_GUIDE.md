# 🛠️ Gemio コントリビューション & 拡張開発ガイド

**作成日:** 2026年11月14日  
**最終更新日:** 2026年12月25日  
**ステータス:** 運用中  
**対象システム:** Gemio リポジトリ全体 (`src/gemio/`, `examples/`, `tests/`, `manuals/`, `docs/`, `Dockerfile`, `compose.yaml`)  

### 【要約】
本マニュアルは、Gemio本体への機能追加・バグ修正・コードレビューを行うコントリビューター向けの実践開発ガイドです。開発環境の構築、厳守すべきアーキテクチャ制約、よく行う機能拡張（スラッシュコマンド追加、Projectツール追加、標準スキル追加、TUI拡張）の具体的な実装手順、セキュリティ定数変更時の同期チェックリスト、全19モジュール（全 514 テスト）の単体・AST境界テスト設計、およびドキュメント運用ルールを定めます。
（※内部構造や各クラスの仕様詳細については、先に **[`07_ARCHITECTURE_REFERENCE.md`](./07_ARCHITECTURE_REFERENCE.md)** を参照してください。）

---

## 目次
1. [はじめに：開発環境のセットアップと基本ワークフロー](#1-はじめに開発環境のセットアップと基本ワークフロー)
   - [1.1 プロジェクトの運営スタンスについて](#11-プロジェクトの運営スタンスについて)
   - [1.2 開発環境の構築手順](#12-開発環境の構築手順)
   - [1.3 改修作業の標準ステップ](#13-改修作業の標準ステップ)
2. [厳守すべきコーディング・アーキテクチャ規約](#2-厳守すべきコーディングアーキテクチャ規約)
3. [機能拡張レシピ（How-To ガイド）](#3-機能拡張レシピhow-to-ガイド)
   - [3.1 新しいスラッシュコマンドを追加する](#31-新しいスラッシュコマンドを追加する)
   - [3.2 `Project` / `DeveloperProject` に新しいツールを追加する](#32-project--developerproject-に新しいツールを追加する)
   - [3.3 パッケージ標準の組み込みスキル（`builtin/`）を追加する](#33-パッケージ標準の組み込みスキルbuiltinを追加する)
   - [3.4 Textual TUI ウィジェット・モーダル画面を追加・変更する](#34-textual-tui-ウィジェットモーダル画面を追加変更する)
4. [セキュリティ・定数変更時の同期チェックリスト](#4-セキュリティ定数変更時の同期チェックリスト)
5. [単体テストスイート（`pytest`）の構成とテスト作成ガイド](#5-単体テストスイートpytestの構成とテスト作成ガイド)
   - [5.1 全19テストモジュールの責務一覧](#51-全19テストモジュールの責務一覧)
   - [5.2 単体テスト作成時の鉄則（オフライン・Docker不要・FakeLLMClient活用・シークレット非混入）](#52-単体テスト作成時の鉄則オフラインdocker不要fakellmclient活用シークレット非混入)
6. [ドキュメント運用ルール](#6-ドキュメント運用ルール)
   - [6.1 ドキュメント体系の役割分担（`manuals/` vs `docs/`）](#61-ドキュメント体系の役割分担manuals-vs-docs)
   - [6.2 `docs/DOCUMENTATION_RULE.md` 準拠の必須ヘッダーと更新履歴](#62-docsdocumentation_rulemd-準拠の必須ヘッダーと更新履歴)
   - [6.3 `docs/PROJECT_SUMMARY.md` への追記ルール](#63-docsproject_summarymd-への追記ルール)
7. [更新履歴](#7-更新履歴)

---

## 1. はじめに：開発環境のセットアップと基本ワークフロー

### 1.1 プロジェクトの運営スタンスについて
Gemioは現在プロトタイプ版（Apache License 2.0）として公開されており、セキュリティ検証、バグ報告、テスト拡充などのフィードバックを歓迎しています。なお、本プロジェクトは個人主導で無理のないペースで開発・メンテナンスを行っておりますので、IssueやPull Requestへの応答にお時間をいただく場合がある点をご了承ください。

---

### 1.2 開発環境の構築手順

```bash
# 1. クローンと仮想環境の作成・有効化（Python 3.11 以上）
git clone https://github.com/koyama-hiro-15/gemio.git
cd gemio
python -m venv .venv
source .venv/bin/activate  # Windows PowerShell: .venv\Scripts\Activate.ps1

# 2. 依存関係（ランタイム + 開発・テスト依存）と gemio の編集可能インストール
pip install --upgrade pip
pip install -e ".[dev]"

# 3. 単体テストが全件パスすることを確認（APIキー・Docker不要で実行可能）
pytest
# 並列実行で高速化する場合（pytest-xdist を導入済みの場合）
pytest -n auto
# 開発ループ向け：TUI 以外の高速テストのみ実行（約5〜6秒）
pytest -m "not tui"
# TUI テストのみ並列実行
pytest -m tui -n auto
```

開発者モード（`--dev`）や自身の改修をサンドボックス内で検証する場合は、同梱の `compose.yaml`（既定 `cpus: 4.0`）を使用できます：
```bash
docker compose up -d
# ホスト側での並列実行
pytest -n auto
# コンテナ内での並列実行（コンテナの cpus 制限に合わせてワーカー数を指定）
docker exec <container> pytest -n 4
```
（※コンテナ内では `os.cpu_count()` がホスト側の全論理コア数を返すため、`-n auto` ではなくコンテナの `cpus` 設定に合わせたワーカー数（既定 `-n 4`）を指定すると CPU スラッシングを避けて高速に実行できます。）

---

### 1.3 改修作業の標準ステップ
1. **現状コードと設計書の確認**: 関連する `src/gemio/` の最新コード、現行仕様の正である [`07_ARCHITECTURE_REFERENCE.md`](./07_ARCHITECTURE_REFERENCE.md)、および [`docs/README.md`](../docs/README.md) から関連する `docs/design/NNN_*.md` 設計書（ステータス・注記を含む）を確認します（推論や記憶だけで修正しないこと）。
2. **設計書の作成・更新（中規模以上の機能変更時）**: [`docs/DOCUMENTATION_RULE.md`](../docs/DOCUMENTATION_RULE.md) に従い、`docs/design/` に3桁連番（`NNN_*.md`）で設計書を作成して [`docs/README.md`](../docs/README.md) に登録します（後続のリファクタリングで旧設計書を置き換える場合は、旧設計書先頭のステータス・注記を更新します）。
3. **実装と構文検証**: コード修正後、Pythonファイルの構文エラーがないことを確認します。
4. **単体テストの追加と全件実行**: `tests/` の対応モジュールにテストを追加し、`pytest` が全件合格することを確認します。
5. **隔離環境での手動テスト（UI・対話挙動変更時）**: [`09_MANUAL_TEST_GUIDELINE.md`](./09_MANUAL_TEST_GUIDELINE.md) の `git worktree` 手順に従い、メインツリーを汚さずに実機確認を行います。
6. **マニュアルおよび `docs/PROJECT_SUMMARY.md` の同期**: 利用者・開発者への影響に応じてマニュアルとサマリーを更新します。

---

## 2. 厳守すべきコーディング・アーキテクチャ規約

コントリビューション時は、以下のアーキテクチャ制約を必ず守ってください（一部は単体テストで自動検査されています）。

1. **4層レイヤー単方向依存（`cli` ➔ `tui` ➔ `app` ➔ `project` ➔ `core`）の維持**:
   * 下位レイヤーから上位レイヤーをインポートしてはいけません（`tests/test_architecture_boundaries.py` でAST自動検証）。
2. **UIフレームワーク依存の完全隔離**:
   * `core`、`project`、`app`、および `src/gemio/__init__.py` に `textual` や `rich` をインポートさせないでください（`tests/test_architecture_boundaries.py`、`test_app_controller_and_commands.py`、および `test_cli_main.py` でAST自動検証されています）。
   * 旧 `prompt_toolkit` への依存は撤去済みのため、再導入しないでください。
3. **外部SDK依存のプロバイダ別1ファイル局所化と中立モジュールの非依存維持**:
   * プロダクションコード（`src/gemio/`）内で外部LLM SDKをインポートできるのは、プロバイダごとの境界モジュールのみです：`google` ➔ **`src/gemio/core/client.py`**、`openai` ➔ **`src/gemio/core/openai_client.py`**。
   * 特に `src/gemio/core/exceptions.py`、`models.py`、`llm_types.py`、`llm_client.py`、`core/tools/schema.py`、および `agent.py`・`context/` は外部LLM SDKを一切インポートしないでください（`tests/test_architecture_boundaries.py` でAST自動検証）。また、テスト側も各境界テスト（`tests/test_core_client_and_models.py` / `tests/test_core_openai_client.py`）以外で `google` / `openai` をインポート・モックしないでください。
4. **ローカル物理パスの秘匿**:
   * AIに渡るシステムプロンプト、ツール応答、`ReferenceMaterial`、`SkillSpec`、`ToolSpec`、および警告メッセージに、ホストOSの絶対パス（`C:\Users\...` や `/home/...`）や生の `OSError` パス文字列を含めないでください。
5. **設定改ざんによるテスト回避の禁止**:
   * テストが失敗した際、`pyproject.toml` 等を書き換えてテスト対象から除外する行為は厳禁です。

---

## 3. 機能拡張レシピ（How-To ガイド）

### 3.1 新しいスラッシュコマンド・コマンドパレット操作を追加する

例として `/example` コマンドを追加する場合、以下の4ステップで実装します：

1. **コマンド構造体とパーサの追加 (`src/gemio/app/commands.py`)**:
   * `@dataclass(frozen=True) class ExampleCommand:` を定義して `ParsedInput` に加え、`parse_slash_command()` に解析分岐を追加します。
2. **コントローラのユースケース実装 (`src/gemio/app/controller.py`)**:
   * UI非依存の型付きメソッド `GemioController.run_example(...)` を実装します。
3. **TUIアクション・ヘルプ・コマンドパレット連携 (`src/gemio/tui/`)**:
   * `GemioApp.on_prompt_submitted` (`app.py`) で `ExampleCommand` をハンドリングします（重い処理は必ず `@work(thread=True)` で実行）。
   * `GemioCommandProvider` (`commands_palette.py`) にエントリを追加して `Ctrl+P` からも呼び出せるようにし、`HelpModal` (`screens/help.py`) のコマンド一覧に説明を追記します。
4. **単体テスト & ヘッドレスTUIテストの追加**:
   * `tests/test_app_controller_and_commands.py`（コマンド解析・コントローラ検証）および `tests/test_tui_app.py` / `test_tui_modals.py`（`size=(80, 24)` Pilot検証）にテストを追加します。

---

### 3.2 `Project` / `DeveloperProject` に新しいツールを追加する

ファイル操作や探索・検証用の新しいツールメソッドを追加する際は、以下のチェックポイントをすべて満たしてください。

1. **パス境界検証の徹底**:
   * 受け取った相対パスは必ず最初に `resolved = self._verify_and_get_path(file_path, is_write=...)` で解決・検証してください（機密ファイル・パストラバーサル・保護領域が自動検査されます）。
2. **変更系ツールでのサーキットブレーカー＆承認制御**:
   * ファイルを変更・作成・削除・実行するツールでは、冒頭で `self._check_circuit_breaker()` を呼び出し、実行前に `self._confirm(action_desc, force_confirm_in_edit=...)` で承認確認を行ってください。
   * 取り返しのつきにくい破壊的操作（削除や外部コマンド実行相当）の場合は `force_confirm_in_edit=True` を指定し、エディットモードでも確認が入るようにします。
   * **`AgentExecutionAborted` 例外はキャッチして握り潰さず、必ず `except AgentExecutionAborted: raise` で外へ再送出**してください（`ChatAgent` 側でループ強制停止処理を行うため）。それ以外の一般例外は `[ERROR] ...` 文字列として返します。
3. **Docstring の記述**:
   * 先頭1行目に簡潔な機能概要（`extract_tool_summary` で動的カタログに使われます）を書き、`Args:` と `Returns:` を明記します。
4. **`agent_tools()` と `agent_toolsets()` の両方へ登録（必須）**:
   * `agent_tools()` リストに追加すると同時に、`agent_toolsets()` の適切な論理ツールセット（`project_explore`, `project_read`, `project_write`, `sandbox` 等）に `self_managed_guard=True` および対応 `ToolPolicy` と合わせて必ず追加してください。
   * ※ `tests/test_core_tools_and_prompts.py` の `test_project_and_developer_project_agent_toolsets_match_agent_tools` により、両者の関数集合が完全一致していることがテスト強制されています。
   * *(※外部拡張ツールとして追加する場合は `Project` 側ではなく [`06_SKILLS_AND_TOOLS_MANUAL.md`](./06_SKILLS_AND_TOOLS_MANUAL.md) の `ToolPolicy` / `ToolRuntimeContext` 仕様に従って作成してください。)*

---

### 3.3 パッケージ標準の組み込みスキル（`builtin/`）を追加する

全ユーザー・全プロジェクトで共通利用できる標準スキルをGemio本体に同梱する場合：
1. `src/gemio/core/skills/builtin/<スキル名>/SKILL.md` を作成します。
2. 先頭に `---` で囲んだフロントマター（`name`, `description`, `recommended_toolsets`）を記載し、本文に手順を記述します（上限 256 KB）。
3. 追加コード不要で、`SkillLoader.load_all()` によって起動時に自動認識されます（なお、利用者が自身のプロジェクトの `.gemio/skills/<同名>/SKILL.md` を置いた場合はプロジェクト側で上書き可能です）。

---

### 3.4 Textual TUI ウィジェット・モーダル画面を追加・変更する

`src/gemio/tui/` を変更・拡張する際は、以下の設計規約を守ってください：
* **ユーザー入力のプレーンテキスト表示厳守**: ユーザー入力プロンプト（`UserMessageCard`）や検索クエリ表示、ファイルパス表示などの生テキストには必ず `Static(..., markup=False)` または `rich.text.Text` オブジェクトを使用し、Markdown解釈やマークアップ誤認が起きないようにしてください。一方、AIからの回答（`AssistantMessageCard`）は `Markdown` ウィジェットで描画します。
* **環境互換性の維持（`80×24`・256色・特殊フォント非依存）**: 最小 `80×24` 端末で見切れないレスポンシブ設計とし、Nerd Fonts 専用アイコンは使用しないでください。また、すべての `ModalScreen` はキーボード操作のみで完結し `Esc` で安全に閉じられるようにしてください。
* **メインイベントループの非ブロッキング厳守**: API通信や `docker inspect` 等のI/O処理は必ず `@work(thread=True)` で実行し、ワーカースレッドからモーダル確認を行う際は `ThreadModalBridge` (`tui/bridge.py`) を経由してください。

---

## 4. セキュリティ・定数変更時の同期チェックリスト

保護対象ファイルやモデル定義などを更新する際は、漏れを防ぐため以下の関連ファイルをセットで確認・同期してください。

| 変更内容 | 同時に確認・更新すべきファイル一覧 |
| :--- | :--- |
| **機密ファイル・機密ディレクトリパターンの追加**<br>(`SECRET_FILE_PATTERNS`, `SECRET_DIR_NAMES`, `ALLOWED_ENV_FILES`) | 1. `src/gemio/project/base.py`（定数定義）<br>2. `.gitignore` および `.dockerignore`（混入防止リストの同期）<br>3. `tests/test_project_base.py` & `tests/test_project_developer.py`<br>4. `manuals/01_USER_MANUAL.md`, `02_DEVELOPER_MODE_MANUAL.md`, `03_DOCKER_CONTAINER_MANUAL.md` |
| **自動走査除外ディレクトリの追加**<br>(`IGNORED_DIRS`, `IGNORED_DIR_PATTERNS`) | 1. `src/gemio/project/base.py`<br>2. `src/gemio/project/developer.py`（`_collect_local_workspace_raw_entries` 内のスキップ判定確認）<br>3. `tests/test_project_base.py` |
| **管理・仮想環境ディレクトリの追加**<br>(`SENSITIVE_ENV_DIR_NAMES`) | 1. `src/gemio/project/base.py`<br>2. `src/gemio/project/developer.py`（`classify_workspace_entry` の警告文分岐）<br>3. `manuals/02_DEVELOPER_MODE_MANUAL.md`, `04_SANDBOX_PROTECTION_GUIDELINE.md` |
| **子プロセス除去環境変数の追加**<br>(`SCRUBBED_ENV_KEYS`, `SCRUBBED_ENV_SUFFIXES`) | 1. `src/gemio/project/developer.py`<br>2. `tests/test_project_developer.py`<br>3. `manuals/02_DEVELOPER_MODE_MANUAL.md` |
| **AIモデルプリセット・エイリアスの追加・変更**<br>(`DEFAULT_AI_MODEL_NAME`, `MODEL_PRESETS`, `MODEL_ALIASES`) | 1. `src/gemio/core/models.py`<br>2. `src/gemio/tui/screens/help.py`（ヘルプ内の例示）<br>3. `tests/test_core_client_and_models.py`, `tests/test_tui_modals.py` |
| **公開コアAPI（新クラス・定数）の追加** | 1. 各サブパッケージの `__init__.py`<br>2. `src/gemio/core/__init__.py` および `src/gemio/__init__.py` (`__all__`) |
| **バージョン番号の更新（セマンティックバージョニング）** | 1. `pyproject.toml` (`version`)<br>2. `src/gemio/__init__.py` (`__version__`)<br>3. `CHANGELOG.md`（ユーザー向けリリース変更履歴の追記）<br>4. `README.md`（ステータスバッジ・プロトタイプ版表記）<br>5. `tests/test_core_tools_and_prompts.py`（バージョン整合性テスト）<br>6. `docs/PROJECT_SUMMARY.md`（更新履歴へのバージョン記載） |

---

## 5. 単体テストスイート（`pytest`）の構成とテスト作成ガイド

### 5.1 全19テストモジュールの責務一覧

`tests/` 配下は、パッケージ構造・リファレンス拡張ツール・アーキテクチャ境界ガードに対応する19モジュール（＋共通ヘルパ `tests/helpers/fake_client.py` / `tests/helpers/media_fixtures.py`）に整理されています。現在のテストスイートは全 514 テストで構成され、全件 PASS を確認しています。

> **⚡ 高速なテスト実行の使い分け（`pytest-xdist` & `tui` マーカー）**:
> * Textual ヘッドレス TUI テスト 3 モジュール（`test_tui_app.py`, `test_tui_modals.py`, `test_tui_links_and_redraw.py`）には `pytest.mark.tui` が付与されています。
> * ロジック改修中の高速検証には `pytest -m "not tui"`、TUI 改修中は `pytest -m tui -n auto`、コミット前の全件検証には `pytest -n auto`（並列実行）を活用してください（`pyproject.toml` の既定は単一プロセスのため、`pytest -s` や `--pdb` でのデバッグとも干渉しません）。

| レイヤー | テストファイル | 主な検証内容 |
| :--- | :--- | :--- |
| **Core** | `tests/test_core_llm_types.py` | `llm_types.py` / `llm_client.py` の外部SDK非依存検証、中立型ファクトリ・`with_text()` ペイロードクリア、`TokenUsageTracker` 中立型集計、`FakeLLMClient` の単体動作、`GenerationConfig.thinking_level` の既定値（`"auto"`）・明示指定・不変性（`#025`）、および `#026`（`SAMPLING_PARAM_FIELDS` / `SamplingConfig` の正常系・境界値・`bool`/`NaN`/`Inf`/範囲外/型不正拒否・`merge_with()`・`GenerationConfig` 7 項目の既定 `None`）、および `#028`（`ChatMessage.attachments`・`total_attachment_bytes`・`user(..., attachments=...)`・`with_text()` の添付保持） |
| **Core** | `tests/test_core_media.py` | `core/media.py` の定数（`MAX_SINGLE_ATTACHMENT_BYTES` / `MAX_REQUEST_ATTACHMENTS_BYTES` / `SUPPORTED_MEDIA_EXTENSIONS` / `SUPPORTED_MEDIA_MIME_TYPES`）、マジックバイト判定（PNG/JPEG/GIF/WEBP/PDF・不明データ）、画像解像度抽出（PNG/JPEG/GIF/WEBP の VP8/VP8L/VP8X・破損時 `None`）、アニメーション GIF 判定（静止/アニメ/破損）、`build_media_attachment()`（basename 正規化・メタデータ抽出・空/15MB 超/未対応形式/拡張子矛盾拒否）、`MediaAttachment` の不変性・検証・既定名補完・`format_byte_size`、および `media.py` の外部 SDK/UI 非依存 AST 検証（`#028`） |
| **Core (SDK境界)** | `tests/test_core_client_and_models.py` | **唯一の `google.genai` 境界テスト**: `ModelInfo`・判定・エイリアス・プロバイダ別 `resolve_model_name()`、`GenAIClient` の中立型⇄`types.*` 往復・`thought_signature` 保持・動的カタログ・`models.get()` フォールバック・Thinking 400フォールバック・503リトライ・`FunctionDeclaration.from_callable` 互換、`#025`（`normalize_thinking_level` / `get_supported_thinking_levels` のプロバイダ別検証、`_to_genai_config()` の各プリセット変換と `include_thoughts=True` 維持、`auto` 時の 400 フォールバック維持 vs 明示指定時の即時送出・`_thinking_disabled_models` 非汚染）、`#026`（`_to_genai_config()` の 7 パラメータ送信・未指定時キー非送信・明示指定 400 エラー非フォールバック）、および `#028`（`_to_genai_contents()` の添付 `types.Part.from_bytes` 変換・本文空＋添付のみ送信対応） |
| **Core (SDK境界)** | `tests/test_core_openai_client.py` | **唯一の `openai` 境界テスト**: `OpenAICompatClient` の初期化（ダミーキー補完・`OPENAI_BASE_URL`・`max_retries=0`）、Chat Completions メッセージ/ツール/`usage` 正規化、壊れた引数 JSON の `ToolCall.parse_error` 再試行、`openai` 例外リトライ判定、`#025`（`_to_openai_kwargs()` の `auto` 時 `reasoning_effort` 未送信・`none`〜`max` の送信、400 `BadRequestError` の即時送出）、`#026`（`_to_openai_kwargs()` の 7 パラメータ送信・`max_output_tokens` ➔ `max_tokens`・`top_k` の `extra_body` 経由送信・未指定時 `extra_body` 非付与）、および `#027`（`GET /models` 正常取得・`model_id` 昇順ソート・`owned_by` の `description` 反映・重複 ID 排除/空 ID スキップ・`is_dynamic=True`・短タイムアウト指定、独自拡張フィールドの安全取得と不正型/欠損時の無視、キャッシュ動作・`force_refresh=True` 再取得・`get_cached_model_info()` 参照、404/403/500/タイムアウト/空配列時の現在モデル 1 件フォールバックと失敗非キャッシュ）、および `#028`（`_to_openai_messages()` の画像 `image_url`（data URI）/ PDF `file`（basename `filename`）変換・添付なし時の文字列 `content` 維持・未対応 MIME の `ValueError`） |
| **Core** | `tests/test_core_context.py` | `FakeLLMClient` と `ChatMessage` による `ChatTurn` 履歴管理・`rewind`・範囲抽出・Markdown整形、`core/utils.py`（`compute_sha256`・入力テキスト診断・無害化）、`ContextCompactor`（`#025`: `include_thoughts=False` / `thinking_level="auto"` 固定、`#026`: `temperature` を含むサンプリング系 7 項目すべて未指定（`None`）・セッション設定非波及）、`ChatSession`、および `#028`（`ChatTurn` / `ChatHistory.total_attachment_bytes`・Markdown 添付注記・`ContextCompactor` の添付注記化と古いターン除去によるバイナリ解放） |
| **Core** | `tests/test_core_tools_and_prompts.py` | 標準日時ツール、`ToolRegistry` / `StaticToolProvider`、`ToolPolicy` 4×3承認マトリクス・`ToolExecutionGuard` パイプライン・`ToolQuotaManager`・`ToolRuntimeContext`・Spotlighting、実行前引数バインド検証（未知引数・必須引数欠落時の `[ERROR]`＋引数仕様返却、ガード経由でも承認コールバック／クォータ非消費、シグネチャ取得不可 callable の安全スキップ、メタツール一貫適用）、実行時未捕捉例外フォールバック（WARNING ログ＋物理パス秘匿 `[ERROR]`、`AgentExecutionAborted` 再送出）、`~/.gemio/tools/` ロード・`.gemio/tools/` 未実行スキャンと物理パス秘匿、`agent_tools` と `agent_toolsets` の一致検証、`SystemPromptComposer` |
| **Core** | `tests/test_core_tool_schema.py` | Python 関数 ➔ OpenAI JSON Schema 変換（`core/tools/schema.py`）：プリミティブ・コレクション・`Literal`・`Optional`/`Union`・文字列アノテーション・Google スタイル Docstring 解析、および Gemio 全実ツールの変換検証 |
| **Core** | `tests/test_core_skills_and_dynamic_tools.py` | `parse_skill_markdown`、固定3箇所からの `SkillLoader`・優先上書き・遅延ロード例外時のパス秘匿、`DynamicToolsetProvider` (`request_tools`) と `activate_skill` の `FakeLLMClient` ループ途中即時反映 |
| **Core** | `tests/test_core_agent_chat.py` | `FakeLLMClient` による `ChatAgent` のFunction Callingループ、`ask_user` / Abort時の複数 `ToolCall` ペア整合性、引数エラー（未知のキーワード引数・必須引数欠落・実行時型誤り）からのターン非中断リカバリと `AgentExecutionAborted` 即時中断＋残ツール `[ABORTED]` 補完の維持、複数 `ToolCall` 部分エラー時のペア整合性、ループ上限継続とロールバック、エラー中断時のツール結果保持、`MaterialStore` 操作非露出検証、`#025`（`ChatAgent` からの `thinking_level` 伝播・`set_thinking_level()`、明示指定エラー時の中断と実行済みツール結果保持）、`#026`（既定 `sampling` が空・`temperature=0.0` 撤廃・`sampling` 引数と `set_sampling()` の `_build_generation_config()` / `generate()` 反映）、および `#028`（空本文＋添付のみ送信・履歴累積 15MB 送信前ガード・アニメーション GIF 警告ログ・初回 API エラー時の履歴バイナリ除去＋テキスト注記化と再送・ツール実行後中断時のバイナリ保持） |
| **Project** | `tests/test_project_base.py` | ファイル操作一式、パストラバーサル・シンボリックリンク遮断、機密ファイル/ディレクトリ・`.git`・`.devcontainer`・`.gemio`・`*.egg-info` 保護、BFS探索と省略通知、3段階承認、サーキットブレーカー（`ToolExecutionGuard` との共有CB相互遮断含む） |
| **Project** | `tests/test_project_developer.py` | コンテナ実体判定、脱獄構成の `SandboxSecurityError` 拒否、環境変数スクラブ、値非保持の機密キー名検出、`parse_proc_mountinfo` / `classify_workspace_entry` / `inspect_sandbox_status`、`run_sandbox_command` 全文表示・タイムアウト・プロセスキル |
| **App** | `tests/test_app_controller_and_commands.py` | `app/` のUI非依存AST検査、`AppConfig`、全スラッシュコマンド解析（`/tools`, `/clear` 引数エラー, `/thinking` 含む）、`GemioController` の `client_factory` DI・APIキー遅延設定・TOFU 信頼ストア・オンデマンドシークレット・クォータ制御・安全なターン中断、`#025`（`ThinkingCommand` 解析、`AppConfig` の `--thinking` > プロファイル > 既定値マージ、起動時ケース A の `auto` リセット＋警告、対話中ケース B の `auto` 維持＋警告、モデル切替ケース C の `auto` 自動リセット、`/clear` 後の設定維持）、`#026`（起動時サンプリング適用、`/model` 切替時の自動追従（別モデル切替時の旧プロファイル上書き解除・初期モデル復帰時の再適用）、`clear_session()` 後の設定維持）、および `#027`（OpenAI プロバイダ未キャッシュ時の `get_cached_models()` 非ブロッキングフォールバック、`fetch_available_models()` 後の `has_cached_models` / キャッシュ一覧返却）、および `#028`（`AttachCommand` 解析、プロジェクト内外・`~` パス添付、機密ファイル/ディレクトリ拒否と物理パス非露出、15MB 単一/合計ガード、アニメーション GIF 警告、`run_chat_turn()` の添付 Core 隔離・成功時クリア／エラー時維持、`/clear`・`/rewind`・`/compact` の参照マップ同期、ピッカー補助 API の絞り込み・メタデータ、公開 API エクスポート） |
| **App** | `tests/test_app_profiles.py` | `~/.gemio/profiles.toml` の読込・検証（`ConnectionProfile` / `ProfileCatalog` / `load_profile_catalog` / `format_profiles_listing`）、未知キー・平文シークレット・シンボリックリンク・サイズ超過の拒否、`default_profile` 検証、`--list-profiles` 出力、`#025`（`thinking` キーの読込・不正値拒否・Gemini での `none`/`max` 拒否・`thinking=<level>` 表示）、および `#026`（`[models."<model_id>"]` / `[profiles.<name>]` の読込・厳格バリデーション・平文機密キー/未知キー拒否・`AppConfig` のマージ優先順位（プロファイル > モデル別 > 未指定）・`--provider`/`--base-url` 指定時の `[models."..."]` 自動適用） |
| **TUI** | `tests/test_tui_app.py` | `FakeLLMClient` 注入による最小 `80×24` 4ゾーンマウント、`PromptComposer` キー操作・Undo全消去、生テキスト保持描画 vs Markdown描画、`ActivityGroup` / `SummaryCard` 折りたたみ、`/clear` 正常実行と廃止オプション指定時エラー、`Esc` ターン中断、`#025`（`StatusHeader` の独立隣接バッジ `#hdr-model` / `#hdr-thinking`・`auto` 時の `(auto)` 常時表示・80×24／ワイド端末での自動伸縮切り替え・`<モデル名>(<level>)` ツールチップ、`WelcomeBanner` の `Thinking` 行）、および `#027`（OpenAI プロバイダでも `/model` の `auto_fetch` が動作すること、`/thinking`（引数なし）・`#hdr-thinking` クリックで `ThinkingSelectModal` が開くこと、コマンドパレットに `Model Switch:` 項目が含まれないこと（OpenAI / Gemini 双方））、および `#028`（`AttachmentBar` の表示/非表示・個別解除・全解除・`/clear` 連動、`/attach` エラー/機密ブロック/アニメーション GIF 警告、空本文＋添付のみの `Ctrl+J` / Send 送信、15MB 上限・初回 API エラー時のステージング維持とエラー表示、過去ターン添付バッジの外部プレビュー連携） |
| **TUI** | `tests/test_tui_modals.py` | `FakeLLMClient` 注入による全 `ModalScreen`（`ToolsModal`, `ProjectToolsTrustModal`, `ToolQuotaModal`, `SecretInputModal`, `ModelSelectModal`, `ThinkingSelectModal` 等）の80×24表示・TOFU・オンデマンド入力・クォータ・`Ctrl+P` コマンドパレット往復検証、`#025`（`ThinkingSelectModal` のプロバイダ別プリセット表示（Gemini 6 種 / OpenAI 8 種）・注記表示・左右矢印移動・選択適用・`Esc` キャンセル・80×24 ボタン可視性、非対応モデル切替時の `auto` リセット、`#hdr-thinking` クリック時の `ThinkingSelectModal` 起動）、および `#027`（`ModelSelectModal` の初期フォーカス入力欄・リアルタイムファジー絞り込み（OpenAI / Gemini 両方）・未検索時並び順・入力欄 `↑`/`↓` による候補反映と再絞り込み抑止・入力欄 `Enter` 適用・`Tab` 一覧移動・`[一覧更新]` ボタン・`R` キー/数字キー `1-9` 非発火・100 件超上限表示・使用中モデルハイライト/非補完・固定高さ・取得失敗案内）、および `#028`（`AttachModal` の `80×24` 表示・ナビゲーション・メタデータ表示・絞り込み・添付確定、外部プレビュー失敗時の通知・Home/Esc 操作・コマンドパレット連携） |
| **TUI** | `tests/test_tui_links_and_redraw.py` | `FakeLLMClient` 注入による Markdown リンククリック一元処理（Webリンク / ローカルファイルプレビュー / 機密ブロック）および画面復旧（`Ctrl+L` / `F8` / `/redraw` / Footer） |
| **CLI** | `tests/test_cli_main.py` | `prompt_toolkit` 完全撤去＆トップレベルUI非依存AST検査、`parse_args`、非TTY/不正パス/セキュリティ違反/APIキーエラー時のプリフライト検証、`GemioApp` 起動・終了コード伝播・`close()` 呼び出し、および `#025`（`--thinking` 引数パースと不正指定時の終了コード `1`） |
| **Examples** | `tests/test_example_tavily_tools.py` | `examples/tools/tavily_search.py` のローダー互換・`inspect.signature` パラメータ検証、`POST /search`・`POST /extract` モック通信、プリフライト機密/SSRF検証、リダイレクト禁止、2MB上限、シークレットスクラブ、`[TAG_REMOVED]` 無害化、セッションLRUキャッシュ、および `ToolExecutionGuard` 連携 |
| **境界ガード** | `tests/test_architecture_boundaries.py` | AST静的解析によるプロダクション・テスト双方の `google` / `openai` 依存プロバイダ別1ファイル限定、中立モジュール（`tools/schema.py` 含む）のSDK/UI非依存、`FakeLLMClient` の非依存、および4層単方向依存の機械的強制 |

---

### 5.2 単体テスト作成時の鉄則（オフライン・Docker不要・FakeLLMClient活用・シークレット非混入）

1. **実API通信・実Dockerデーモンへの非依存と `FakeLLMClient` の活用**:
   * 単体テストはネットワーク遮断コンテナ（`--network none`）内やCI環境でも100%動作しなければなりません。
   * Core / App / CLI / TUI / ツールテストでは **`google.genai` や `openai` を直接インポート・モックせず**、`tests/helpers/fake_client.py` の **`FakeLLMClient`** と `GemioController(..., client_factory=FakeLLMClient.make_factory(...))` を使用してください（外部SDKのインポートおよびモックが許可されているのは各境界テスト `tests/test_core_client_and_models.py` および `tests/test_core_openai_client.py` のみであり、`tests/test_architecture_boundaries.py` で強制されています）。
   * Docker CLI 呼び出しは `subprocess.run` / `subprocess.Popen` のモック化で行ってください。
2. **ファイル操作テストでの `tmp_path` 使用**:
   * リポジトリ内の実ファイルを汚さないよう、必ず `pytest` 標準の `tmp_path` フィクスチャを使用してください。
3. **シークレットスキャナー誤検知の防止**:
   * テストコードやドキュメント内にダミーのAPIキーやトークンを記述する際は、実在のキー形式（`AIza...`, `sk-...`, `ghp_...` 等）に似せず、必ず **`"DUMMY_..."`** または **`"<YOUR_...>"`** という明示的なダミー文字列を使用してください。

---

## 6. ドキュメント運用ルール

### 6.1 ドキュメント体系の役割分担（`manuals/` vs `docs/`）

| 配置場所 | 目的・対象読者 | 運用方針 |
| :--- | :--- | :--- |
| **`manuals/01`〜`06`** | **エンドユーザー向けマニュアル**<br>（導入、開発者モード、Docker構築、保護基準、Q&A、Skills/Tools） | 現在利用可能な機能の使い方・ベストプラクティスを平易かつ最新に保つ。 |
| **`manuals/07`〜`09`** | **コントリビューター向けリファレンス & ガイド**<br>（現行アーキテクチャ仕様の唯一の正、拡張開発ガイド、手動テスト手順） | コードベース全体の最新構造（Single Source of Truth）・拡張手順・検証手順を常に最新に保つ。 |
| **`docs/README.md`** | **設計書・技術ドキュメント目次インデックス** | `docs/design/` の連番・ステータス一覧および技術資料へのナビゲーションを最新に保つ。 |
| **`docs/design/NNN_*.md`** | **個別機能・改修の設計書（ADR型3桁連番ログ）**<br>（解決課題 As-Is、採用した設計意図 Why / To-Be の記録） | 作成順の3桁連番（`001_...`）で蓄積する。後続のリファクタリング実施時は過去の本文を無理に書き直さず、ヘッダーのステータス（`一部更新` / `置換済み`）と注記ブロックで軽量に管理する。 |
| **`docs/PROJECT_SUMMARY.md`** | **開発履歴サマリー（時系列ログ）** | 改修完了ごとに作業内容の要約を**末尾へ日付付きで追記**する。 |

---

### 6.2 `docs/DOCUMENTATION_RULE.md` 準拠の必須ヘッダー・連番・ステータス管理
`manuals/` および `docs/design/` のドキュメントを新規作成・更新する際は、[`docs/DOCUMENTATION_RULE.md`](../docs/DOCUMENTATION_RULE.md) に従い、タイトル直下に以下のメタデータと【要約】を記載し、更新時は `最終更新日` と末尾の `更新履歴` テーブルを更新してください。

* **`docs/design/` のステータス区分**:
  * `ドラフト` / `設計完了（実装準備中）` / `実装中`
  * `実装完了（現行）`（現行コードの構造・仕様と一致）
  * `一部更新（#NNN 参照）`（基本仕様は有効だが、内部クラス構成等が後続 `#NNN` で刷新済み）
  * `置換済み（Superseded by #NNN）`（設計対象全体が後続 `#NNN` で再設計・置換済み）

```markdown
# #NNN ドキュメントタイトル

**作成日:** YYYY年MM月DD日  
**最終更新日:** YYYY年MM月DD日  
**ステータス:** 運用中（または 実装完了（現行） / 一部更新（#NNN 参照） 等）  
**対象システム:** `src/gemio/...`  

### 【要約】
（2〜4行で目的・対象機能・要点を端的に記載）
```

---

### 6.3 `docs/PROJECT_SUMMARY.md` への追記ルールとバージョン管理
* 2026年11月16日のリポジトリ公開（初版 `v0.1.0`）以降、変更規模に応じてセマンティックバージョニング（機能追加はマイナー、バグ修正・機能変化のない内部リファクタリング等はパッチ）でバージョン番号を更新・管理します。
* 機能追加・リファクタリング・ドキュメント整備などの作業を完了した際は、[`docs/PROJECT_SUMMARY.md`](../docs/PROJECT_SUMMARY.md) の既存履歴を書き換えたり削除したりせず、**必ずファイル末尾の「更新履歴」セクションに作業日付（`YYYY年MM月DD日`）および対応バージョン番号付きで要約を追記**してください。

---

## 7. 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-11-14 | AI Agent | 運用中 | 初版作成。開発環境構築、アーキテクチャ遵守規約、5つの機能拡張レシピ、セキュリティ同期チェックリスト、全12単体テストモジュールの構成・鉄則、およびドキュメント運用ルールを策定。 |
| 2026-11-16 | AI Agent | 運用中 | リポジトリ公開に伴うバージョン番号管理・同期チェックリストおよび `PROJECT_SUMMARY.md` へのバージョン記録ルールを追加。 |
| 2026-11-17 | AI Agent | 運用中 | `docs/design/` のADR型3桁連番管理・新ステータス区分（`実装完了（現行）` / `一部更新` / `置換済み`）および `docs/README.md` インデックス運用ルールを反映。 |
| 2026-11-17 | AI Agent | 運用中 | Textual TUI 一本化・4層パッケージ再編（`#014` / `v0.2.0`）に伴い、4層単方向依存ルール、スラッシュコマンド＆コマンドパレット拡張手順、TUIウィジェット規約（ユーザー生テキスト表示原則）、および新テストモジュール構成へ更新。 |
| 2026-11-21 | AI Agent | 運用中 | 動的モデルカタログ・Thinking統合（`#015`）および回答コピー操作の整理（`Ctrl+Y` を Redo 維持とし `/copy`・`[Copy]` ボタンへ集約）に伴い該当記載を更新。 |
| 2026-11-23 | AI Agent | 運用中 | 作業エージェント連携型Web検索と `+WEB`/`-WEB` スイッチ（`#016`）の実装に伴い、単体テストモジュールの責務一覧を更新。 |
| 2026-11-24 | AI Agent | 運用中 | 人間介在型 Web 検索支援（`#017`）の実装に伴い、テスト一覧表の `test_core_agent_search.py`・`test_app_controller_and_commands.py`・`test_tui_modals.py` 記述を更新。 |
| 2026-11-24 | AI Agent | 運用中 | Web検索支援機能の全面廃止（`#018`）に伴い、テストモジュール一覧を11モジュール構成（`test_core_agent_search.py` 削除・入力診断を `test_core_context.py` へ統合）に更新。 |
| 2026-11-25 | AI Agent | 運用中 | Tools ガバナンス基盤強化・外部拡張基盤（`#019`）に伴い、ツール追加ガイドおよびテストモジュール一覧の検証範囲を更新。 |
| 2026-11-28 | AI Agent | 運用中 | `#020`（Tavily 外部拡張ツール実装）に伴い、テストモジュール一覧を全12モジュール構成へ更新。 |
| 2026-12-05 | AI Agent | 運用中 | `#021` 完了（`v0.4.1`）に伴い、SDK依存1ファイル局所化＆AST境界ガード規約、`FakeLLMClient` テスト作成鉄則、および全15テストモジュール一覧へ更新。 |
| 2026-12-09 | AI Agent | 運用中 | `#023` 完了（`v0.5.0`）に伴い、`openai` SDK 1ファイル局所化＆AST境界ガード規約、`core/tools/schema.py`、および全17テストモジュール一覧へ更新。 |
| 2026-12-14 | AI Agent | 運用中 | `#025`（思考の深度設定機能）完了に伴い、5.1 節を **全18テストモジュール**構成へ同期し、`tests/test_app_profiles.py` の行を追加。各テストファイルの検証観点へ `#025`（`GenerationConfig.thinking_level`、`normalize_thinking_level` / `get_supported_thinking_levels`、`_to_genai_config()` / `_to_openai_kwargs()` の深度変換と非フォールバック、`ContextCompactor` の `auto` 固定、`ChatAgent` の深度伝播、`ThinkingCommand` と 3 ケース整合制御、`--thinking`、`StatusHeader` / `WelcomeBanner` / `ModelSelectModal` の表示・操作）を反映。 |
| 2026-12-17 | AI Agent | 運用中 | `#026`（推論サンプリングパラメータ設定機能）完了に伴い、テストスイートが全 18 モジュール・**全 411 テスト PASS** である旨を反映し、各テストファイルの検証観点へ `#026`（`SamplingConfig` の厳格バリデーション・`merge_with()`、`_to_genai_config()` / `_to_openai_kwargs()` の 7 パラメータ変換と非フォールバック、`ContextCompactor` の `temperature=0.2` 固定、`ChatAgent` の `sampling` / `set_sampling()`、`[models."..."]` / `[profiles.<name>]` の読込・検証・マージ優先順位、`GemioController` の起動時適用・モデル切替追従・`clear_session()` 維持）を追記。 |
| 2026-12-17 | AI Agent | 運用中 | `/compact` 要約圧縮の固定温度廃止（`#026` 拡張改訂）に伴い、`tests/test_core_context.py` の検証観点を更新（`temperature=0.2`（`COMPACTION_TEMPERATURE`）固定 ➔ `temperature` を含むサンプリング系 7 項目すべて未指定（`None`）の検証へ変更）。 |
| 2026-12-18 | AI Agent | 運用中 | ツール呼び出し引数の事前検証・実行時フォールバック捕捉の実装に伴い、`tests/test_core_tools_and_prompts.py`（引数バインド検証・承認/クォータ非消費・物理パス秘匿 `[ERROR]`・メタツール一貫適用）と `tests/test_core_agent_chat.py`（引数エラーからのリカバリ・`AgentExecutionAborted` 維持・複数 `ToolCall` 整合性）の検証観点列表を同期（全 18 モジュール・424 テスト PASS）。 |
| 2026-12-18 | AI Agent | 運用中 | `#025` の `StatusHeader` 独立思考バッジ化・自動伸縮・ツールチップ・クリック連携テスト追加に伴い、テスト総数を全 415 テストへ更新し、`tests/test_tui_app.py` および `tests/test_tui_modals.py` の検証観点を最新仕様へ同期。 |
| 2026-12-19 | AI Agent | 運用中 | テスト時間短縮対策（`pytest-xdist` の `dev` 依存追加、`tui` カスタムマーカー定義・TUI 3 モジュール付与、`test_modals_fit_content_height_and_keep_buttons_visible` の `@pytest.mark.parametrize` 6分割）および並列高負荷時の TUI デッドロック防止修正に伴い、並列・マーカー実行手順とテスト総数（全 430 テスト）を更新。 |
| 2026-12-19 | AI Agent | 運用中 | `requirements.txt` 廃止・`pyproject.toml` 統一に伴い 1.2 節の開発環境構築コマンドを `pip install -e ".[dev]"` へ更新し、コンテナ内での並列実行は `cpus` 設定に合わせた `pytest -n 4` を推奨する旨を追記。 |
| 2026-12-20 | AI Agent | 運用中 | `#027`（OpenAI 互換 動的モデル一覧取得 ＆ モデル／思考深度モーダル刷新）完了に伴い、テスト総数を全 466 テストへ更新し、`test_core_openai_client.py`（`GET /models` 動的取得・キャッシュ・フォールバック・拡張フィールド）、`test_app_controller_and_commands.py`（未キャッシュ時非ブロッキングフォールバック）、`test_tui_app.py` / `test_tui_modals.py` の検証観点を最新の `ModelSelectModal` / `ThinkingSelectModal` 仕様へ同期し、`ModelSelectResult` の旧記述を更新。 |
| 2026-12-21 | AI Agent | 運用中 | 作業前提資料機能（`MaterialStore` / `/materials` / `MaterialsModal` / `/clear --all`）の廃止と `core/utils.py` 移設に伴い、3.5節削除およびテスト総数（全 464 テスト）・検証観点を同期。 |
| 2026-12-25 | AI Agent | 運用中 | `#028`（マルチモーダル入力機能（画像・PDF 添付））完了に伴い、5.1 節を **全19テストモジュール・全 514 テスト**構成へ更新し、`tests/test_core_media.py` の行および `tests/helpers/media_fixtures.py` ヘルパを追加。`test_core_llm_types.py` / `test_core_client_and_models.py` / `test_core_openai_client.py` / `test_core_context.py` / `test_core_agent_chat.py` / `test_app_controller_and_commands.py` / `test_tui_app.py` / `test_tui_modals.py` の検証観点へ `#028` を反映。 |
