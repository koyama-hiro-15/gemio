# 🏗️ Gemio アーキテクチャ & 内部仕様リファレンスマニュアル

**作成日:** 2026年11月14日  
**最終更新日:** 2027年01月02日  
**ステータス:** 運用中  
**対象システム:** Gemio 全パッケージ (`src/gemio/core/`, `src/gemio/project/`, `src/gemio/app/`, `src/gemio/tui/`, `src/gemio/cli/`, `src/gemio/__init__.py`)  

### 【要約】
本マニュアルは、Gemioリポジトリのコントリビューターおよびライブラリ組み込み開発者向けに、Gemioの全体アーキテクチャ、4層レイヤー単方向依存ルール、全モジュールの責務マップ、各サブパッケージ（`core` / `project` / `app` / `tui` / `cli`）の内部仕様と状態遷移、主要処理シーケンス、およびPythonライブラリとしての公開APIを体系的に解説する技術リファレンスです。
（※機能追加手順・テスト作成・ドキュメント規約については対になる **[`08_CONTRIBUTING_GUIDE.md`](./08_CONTRIBUTING_GUIDE.md)** を参照してください。）

---

## 目次
1. [アーキテクチャ全体像と基本設計原則](#1-アーキテクチャ全体像と基本設計原則)
   - [1.1 4層レイヤー構造と単方向依存の原則](#11-4層レイヤー構造と単方向依存の原則)
   - [1.2 全体コンポーネント連携図](#12-全体コンポーネント連携図)
   - [1.3 セキュリティ＆プライバシーの4大設計原則](#13-セキュリティプライバシーの4大設計原則)
2. [リポジトリ・全モジュール完全マップ](#2-リポジトリ全モジュール完全マップ)
   - [2.1 ディレクトリツリー](#21-ディレクトリツリー)
   - [2.2 パッケージ・モジュール責務一覧表](#22-パッケージモジュール責務一覧表)
3. [`gemio.core` パッケージ詳細仕様](#3-gemiocore-パッケージ詳細仕様)
   - [3.1 基盤・中立型・抽象通信・SDK境界 (`exceptions.py`, `models.py`, `llm_types.py`, `llm_client.py`, `client.py`, `openai_client.py`)](#31-基盤中立型抽象通信sdk境界-exceptionspy-modelspy-llm_typespy-llm_clientpy-clientpy-openai_clientpy)
   - [3.2 コンテキスト・セッション管理 (`core/context/`)](#32-コンテキストセッション管理-corecontext)
   - [3.3 実行エンジン (`agent.py`) と共通ユーティリティ (`utils.py`)](#33-実行エンジン-agentpy-と共通ユーティリティ-utilspy)
   - [3.4 プロンプト合成・Skills・ツール管理 (`prompts.py`, `skills/`, `tools/`)](#34-プロンプト合成skillsツール管理-promptspy-skills-tools)
4. [`gemio.project` パッケージ詳細仕様](#4-gemioproject-パッケージ詳細仕様)
   - [4.1 `Project`（ファイル境界保護・BFS探索・3段階承認・サーキットブレーカー）](#41-projectファイル境界保護bfs探索3段階承認サーキットブレーカー)
   - [4.2 `DeveloperProject`（Docker委譲実行・3段階セキュリティ境界・診断プローブ）](#42-developerprojectdocker委譲実行3段階セキュリティ境界診断プローブ)
5. [`gemio.app`・`gemio.tui`・`gemio.cli` パッケージ詳細仕様](#5-gemioappgemiotuigemiocli-パッケージ詳細仕様)
   - [5.1 `gemio.app`（UI非依存のアプリケーション制御・コマンド解析層）](#51-gemioappui非依存のアプリケーション制御コマンド解析層)
   - [5.2 `gemio.tui`（Textual TUI 4ゾーン画面・モーダル・同期ブリッジ層）](#52-gemiotuitextual-tui-4ゾーン画面モーダル同期ブリッジ層)
   - [5.3 `gemio.cli`（プリフライト検証 & ブートストラップ層）](#53-gemiocliプリフライト検証--ブートストラップ層)
6. [主要処理のシーケンス・データフロー](#6-主要処理のシーケンスデータフロー)
   - [6.1 起動・初期化・サンドボックス検証フロー](#61-起動初期化サンドボックス検証フロー)
   - [6.2 通常対話・Function Calling・承認/Abort・`ChatTurn` 確定フロー](#62-通常対話function-calling承認abortchatturn-確定フロー)
7. [Pythonライブラリとしての公開APIリファレンス](#7-pythonライブラリとしての公開apiリファレンス)
   - [7.1 `gemio` トップレベル公開シンボル一覧](#71-gemio-トップレベル公開シンボル一覧)
   - [7.2 ライブラリ組み込み最小サンプルコード](#72-ライブラリ組み込み最小サンプルコード)
8. [更新履歴](#8-更新履歴)

---

## 1. アーキテクチャ全体像と基本設計原則

### 1.1 4層レイヤー構造と単方向依存の原則

Gemioは標準の `src` レイアウト（`src/gemio/`）を採用し、責務に応じて明確に分離された4層のサブパッケージ群で構成されています。パッケージ間の依存は **`cli` ➔ `tui` ➔ `app` ➔ `project` ➔ `core`** の厳格な単方向に制限されています。

```text
┌──────────────────────────────────────────────────────────────────────┐
│ 4. プレゼンテーション・ブートストラップ層 (gemio.cli / gemio.tui)    │
│    ・cli: 引数解析、プリフライト検証 (TTY/パス/Sandbox)、起動制御    │
│    ・tui: TextualフルスクリーンTUI (GemioApp, 9種Modal, ThreadBridge)│
└──────────────────┬───────────────────────────────────────────────────┘
                   │ 依存
                   ▼
┌──────────────────────────────────────────────────────────────────────┐
│ 3. アプリケーション制御層 (gemio.app)  ※Textual / UI完全非依存      │
│    ・全コンポーネント結線と型付きユースケースAPI (GemioController)   │
│    ・構造化スラッシュコマンドパーサ (commands)、状態スナップショット │
└──────────────────┬───────────────────────────────────┬───────────────┘
                   │ 依存                              │ 依存
                   ▼                                   │
┌─────────────────────────────────────────┐            │
│ 2. プロジェクト・サンドボックス層       │            │
│    (gemio.project)                      │            │
│    ・パス境界/機密保護、3段階承認制御   │            │
│    ・サーキットブレーカー (Project)     │            │
│    ・Docker/DevContainer検証とコマンド  │            │
│      委譲実行 (DeveloperProject)        │            │
└──────────────────┬──────────────────────┘            │
                   │ 依存 (exceptions, tools.Toolset)  │
                   ▼                                   ▼
┌──────────────────────────────────────────────────────────────────────┐
│ 1. コアエンジン・コンテキスト層 (gemio.core)                         │
│    ・API通信/リトライ/トークン集計 (GenAIClient, OpenAICompatClient) │
│    ・ターン履歴/要約圧縮 (context/)、汎用診断・無害化 (utils.py)     │
│    ・通常対話エンジン (ChatAgent)                                      │
│    ・動的プロンプト合成、Skills、ツールレジストリ (prompts, skills,  │
│      tools)                                                          │
└──────────────────────────────────────────────────────────────────────┘
```

#### 厳守すべき依存分離ルール
1. **`core`・`project`・`app` のUIフレームワーク完全非依存**:
   `gemio.core`、`gemio.project`、および `gemio.app` は、`textual` や `rich` を一切インポートしません（`test_architecture_boundaries.py` および `test_app_controller_and_commands.py` でAST静的に検証されています）。承認確認・ユーザー質問・上限継続確認はすべて `InteractionHandler` プロトコル / コールバック注入によって疎結合に連携します。
2. **トップレベル `gemio` の軽量公開維持**:
   `src/gemio/__init__.py` は `core`・`project`・`app` のみを公開し、`tui` や `cli` をインポートしません（`test_architecture_boundaries.py`・`test_cli_main.py` でAST検証）。
3. **外部SDK依存のプロバイダ別1ファイル局所化と中立モジュールの非依存維持**:
   プロダクションコード（`src/gemio/`）内で外部LLM SDKをインポートできるのは、プロバイダ／プロトコルごとの境界モジュールのみです：`google` ➔ **`src/gemio/core/client.py`**、`openai` ➔ **`src/gemio/core/openai_client.py`**、`mcp` ➔ **`src/gemio/core/mcp/sdk_client.py`**（`#029`）。`core/exceptions.py`、`core/models.py`、`core/llm_types.py`、`core/llm_client.py`、`core/tools/schema.py`、`core/mcp/{__init__,types,session,manager}.py`、`app/mcp_config.py`、および `core/agent.py`・`core/context/` 等は外部LLM SDKに一切依存しません（`tests/test_architecture_boundaries.py` でAST検証）。また、テスト側の外部SDK依存も各境界テスト（`tests/test_core_client_and_models.py`, `tests/test_core_openai_client.py`, `tests/test_core_mcp_sdk_client.py`）のみに限定しています。

---

### 1.2 全体コンポーネント連携図

```text
                       ┌──────────────────────────────────────────────────┐
                       │   cli/main.py ➔ GemioApp (tui) ➔ GemioController │
                       │      └── ThreadModalBridge (Worker ⇄ ModalScreen)│
                       └──┬────────────────────┬───────────────────────┬──┘
       [コールバック注入] │                    │通常プロンプト         │資料管理・診断
  ・approval_callback     │                    │                       │(MaterialsModal)
  ・ask_user_callback     ▼                    ▼                       ▼
┌───────────────────────────────────┐   ┌─────────────┐         ┌─────────────┐
│  Project / DeveloperProject       │   │  ChatAgent  │         │  入力診断   │
│  ・ファイル操作ツール群           │   └──────┬──────┘         │ (materials) │
│  ・run_sandbox_command (--dev)    │          │                └──────┬──────┘
│  ・3段階承認 & サーキットブレーカ │          │参照・記録             │
└─────────────────┬─────────────────┘          ▼                       │
                  │Toolset登録      ┌────────────────────────┐         │
                  │                 │      ChatSession       │◄────────┘
                  │                 │  ├── ChatHistory       │  (ユーザー手動登録のみ
                  │                 │  │   (ChatTurn列+要約) │   USER_DOCUMENT 登録)
                  │                 │  └── MaterialStore     │
                  │                 │      (SHA-256管理)     │
                  ▼                 └──────────▲─────────────┘
         ┌────────────────────────┐            │要約圧縮 (基盤API)
         │ ・ToolRegistry         │   ┌────────┴─────────┐
         │   └─ ToolProvider      │   │ ContextCompactor │
         │      (Static/Dynamic)  │   └────────┬─────────┘
         │ ・SkillManager         │            │
         │ ・SystemPromptComposer │            │
         └────────┬───────────────┘            │
                  │毎ループ動的評価            │
                  ▼                            ▼
         ┌────────────────────────────────────────────────────────────────┐
         │   LLMClient 契約 (GenAIClient / OpenAICompatClient / FakeLLMClient)│
         │     ├── google.genai 境界 (core/client.py)                       │
         │     ├── openai 境界 (core/openai_client.py + tools/schema.py)    │
         │     └── TokenUsageTracker (chat / compaction 集計: llm_client)   │
         └────────────────────────────────────────────────────────────────┘
```

---

### 1.3 セキュリティ＆プライバシーの4大設計原則

1. **ホストOSシェル直接実行の100%禁止**:
   基本モード（`Project`）はサブプロセス実行機能を一切持たず、開発者モード（`DeveloperProject`）も稼働中Dockerコンテナへの安全な `docker exec` 委譲構成が確認できない限り `SandboxSecurityError` で起動を拒否します。
2. **ローカル環境情報（物理パス・OS例外）のプロンプト非露出**:
   `ReferenceMaterial`、`SkillSpec`、`ToolSpec` はホストOSの物理ファイルパス属性を一切保持しません。ツールやエラーメッセージからもローカル物理パスを除去します。
3. **Web非接続設計とテキスト診断・無害化ユーティリティ**:
   Gemio 本体には外部検索APIやWeb検索支援機能は搭載されていません（`#018`）。外部拡張ツール（`examples/tools/tavily_search.py` 等）やツール出力ガバナンス（`core/tools/guard.py`）では、`core/utils.py` の `diagnose_user_pasted_text()` / `sanitize_pasted_text()` による機密混入ブロックおよび不可視文字・制御トークン除去を利用できます。
4. **保護対象領域のハードブロック**:
   `.env` 等の機密領域、`.git/`、既存 `.devcontainer/`、`.gemio/`、`*.egg-info/` は承認モードを問わずAIからの変更をハードブロックします。

---

## 2. リポジトリ・全モジュール完全マップ

### 2.1 ディレクトリツリー

```text
gemio/
├── pyproject.toml                       # パッケージ定義・ランタイム/開発依存関係・CLIエントリポイント (gemio)
├── Dockerfile / compose.yaml / .dockerignore  # 標準サンドボックスコンテナ構成
├── README.md                            # プロジェクト概要・クイックスタート
├── manuals/                             # エンドユーザー & コントリビューター向けマニュアル群 (01〜09)
├── docs/                                # 開発履歴 (PROJECT_SUMMARY.md)、運用規約、個別機能設計書 (design/)
├── src/gemio/                           # メインパッケージルート
│   ├── __init__.py                      # コア・プロジェクト層の公開APIファサード（UI非依存）
│   ├── __main__.py                      # `python -m gemio` 起動エントリポイント
│   ├── core/                            # 【コア層】通信・コンテキスト・エージェント・Skills・Tools
│   │   ├── __init__.py
│   │   ├── exceptions.py                # 共通例外 (AgentExecutionAborted, AttachmentSizeLimitError) ※SDK非依存
│   │   ├── models.py                    # ModelInfo・モデル抽出判定・エイリアス・閾値・AgentLogCategory・思考深度プリセット ※SDK非依存
│   │   ├── llm_types.py                 # 中立ドメイン型 (ChatMessage(attachments含む), MediaAttachment, GenerationConfig(thinking_level + サンプリング7項目), SamplingConfig, LLMResponse 等) ※SDK非依存
│   │   ├── media.py                     # メディア添付検証・解析 (build_media_attachment, マジックバイト・解像度・アニメーション GIF 判定, 15MB 定数, format_byte_size) ※標準ライブラリのみ・SDK/UI非依存
│   │   ├── llm_client.py                # LLMClient(ABC), 共通リトライ基盤, TokenUsageTracker, キー識別子/URL検証ヘルパー ※SDK非依存
│   │   ├── client.py                    # GenAIClient(LLMClient) ※唯一の google.genai 境界モジュール（サンプリング7項目変換・添付 Part.from_bytes 変換）
│   │   ├── openai_client.py             # OpenAICompatClient(LLMClient) ※唯一の openai 境界モジュール（GET /models 動的取得・キャッシュ、サンプリング7項目変換・top_k は extra_body、添付 image_url/file 変換）
│   │   ├── utils.py                     # 汎用ユーティリティ (compute_sha256, diagnose_user_pasted_text, sanitize_pasted_text) ※SDK非依存
│   │   ├── prompts.py                   # システムプロンプト定数 & SystemPromptComposer
│   │   ├── agent.py                     # ChatAgent (LLMClient契約ベース対話 & Function Calling ループ、sampling 保持・set_sampling()、添付の15MB送信前ガード・初回APIエラー時のバイナリ除去)
│   │   ├── context/                     # コンテキスト・セッション管理サブパッケージ
│   │   │   ├── __init__.py
│   │   │   ├── history.py               # ChatTurn & ChatHistory (ターン単位履歴・rewind・抽出、添付保持・total_attachment_bytes・collect_turn_attachments)
│   │   │   ├── compactor.py             # ContextCompactor (古いターンの構造化要約圧縮、サンプリング7項目すべて未指定 None、添付のテキスト注記化)
│   │   │   └── session.py               # ChatSession (履歴・要約圧縮・リクエスト構築・リセット管理)
│   │   ├── skills/                      # Skills（段階的開示）サブパッケージ
│   │   │   ├── __init__.py
│   │   │   ├── builtin/                 # パッケージ標準組み込みスキル配置用固定ディレクトリ
│   │   │   ├── loader.py                # SkillSpec, SkillLoader (builtin + ~/.gemio + .gemio), parse_skill_markdown
│   │   │   └── manager.py               # SkillManager (カタログ生成・activate_skill メタツール)
│   │   ├── tools/                       # ツール・ガバナンス・動的ツールセット管理サブパッケージ
│   │       ├── __init__.py
│   │       ├── policy.py                # ApprovalRequirement, ToolPolicy, 承認表示フォーマッタ
│   │       ├── context.py               # ToolRuntimeContext (ContextVar: cancel/log/scoped secret)
│   │       ├── guard.py                 # CircuitBreaker, ToolQuotaManager, ToolExecutionGuard, Spotlighting
│   │       ├── builtin.py               # 標準日時取得ツール (get_current_datetime)
│   │       ├── registry.py              # ToolSpec, Toolset, ToolRegistry, StaticToolProvider
│   │       ├── dynamic.py               # [Experimental] DynamicToolsetProvider (request_tools)
│   │       ├── loader.py                # load_user_toolsets, scan_project_tool_candidates, load_project_toolsets
│   │       └── schema.py                # Python Callable ➔ OpenAI tools JSON Schema 変換器・ExplicitToolSchema (SDK非依存)
│   │   ├── mcp/                         # MCP クライアント中立基盤サブパッケージ (#029)
│   │   │   ├── __init__.py              # MCP 中立型・抽象契約・マネージャの公開（SDK 非依存）
│   │   │   ├── types.py                 # McpServerConfig / McpServerStatus / 名前空間正規化 / 最小環境変数 / 出力整形 / 物理パス秘匿
│   │   │   ├── session.py               # McpSessionClient (同期インターフェース抽象基底クラス)
│   │   │   ├── manager.py               # McpManager (connect_all / reconnect_server / Toolset 生成 / close)
│   │   │   └── sdk_client.py            # McpSdkStdioSession ※唯一の mcp SDK 境界モジュール（専用 asyncio スレッドブリッジ）
│   ├── project/                         # 【プロジェクト・サンドボックス層】
│   │   ├── __init__.py
│   │   ├── prompts.py                   # Project / DeveloperProject 固有のシステムインストラクション定数
│   │   ├── base.py                      # Project (ファイル操作・BFS探索・保護定数・3段階承認・共有CB)
│   │   └── developer.py                 # DeveloperProject (Docker検証・診断プローブ・コマンド実行)
│   ├── app/                             # 【アプリケーション制御層】※UI非依存
│   │   ├── __init__.py
│   │   ├── config.py                    # AppConfig (プロファイル選択・4層マージ・サンプリング解決・MCP 設定読込), AppStartupError, validate_project_dir
│   │   ├── profiles.py                  # ConnectionProfile, ProfileCatalog, load_profile_catalog, format_profiles_listing (tomllib, [models."..."] 検証)
│   │   ├── mcp_config.py                # ~/.gemio/mcp.toml の厳格読込・検証 (load_mcp_config, McpConfigCatalog, McpConfigError) (#029)
│   │   ├── state.py                     # SessionSnapshot (不変状態スナップショット), StagedAttachment, AttachmentDirectoryEntry / AttachmentDirectoryListing / AttachmentFileMetadata
│   │   ├── callbacks.py                 # InteractionHandler プロトコル (承認/質問/上限/シークレット/クォータ)
│   │   ├── commands.py                  # parse_slash_command & 構造化コマンド群 (/tools, /thinking, /attach 等)
│   │   ├── secrets.py                   # SecretStore (メモリ保持), TrustedProjectToolsStore (TOFU)
│   │   └── controller.py                # GemioController (全コンポーネント結線・ガバナンス統括・中断制御・サンプリング同期・添付ステージング/機密ブロック/ピッカー補助)
│   ├── tui/                             # 【Textual UI層】
│   │   ├── __init__.py
│   │   ├── app.py                       # GemioApp(textual.app.App): メイン画面・Worker・アクション
│   │   ├── bridge.py                    # ThreadModalBridge (Workerスレッド ⇄ ModalScreen 同期確認)
│   │   ├── commands_palette.py          # GemioCommandProvider (Ctrl+P コマンドパレット統合)
│   │   ├── messages.py                  # カスタム Message 定義 (HeaderBadgeTarget 等)
│   │   ├── styles/app.tcss              # Textual CSS スタイルシート (256色・80x24互換)
│   │   ├── screens/                     # 全17種 ModalScreen (attach, thinking, model, tools, trust, quota, secret 等)
│   │   └── widgets/                     # 4ゾーン・タイムライン用 Widget (header, turn, composer=AttachmentBar 等)
│   └── cli/                             # 【CLIブートストラップ層】
│       ├── __init__.py
│       └── main.py                      # parse_args, check_tty_available, run_cli, main
├── examples/tools/                      # コア非依存の外部拡張ツールリファレンス (tavily_search.py 等)
└── tests/                               # 単体・ヘッドレスTUI・AST境界テストスイート（全22モジュール＋helpers）
    ├── test_app_profiles.py             # ~/.gemio/profiles.toml の読込・厳格検証・一覧整形の単体テスト (#024)
    ├── test_app_mcp_config.py           # ~/.gemio/mcp.toml の厳格読込・検証の単体テスト (#029)
    ├── test_core_mcp.py                 # MCP 中立型・名前空間・環境変数最小化・McpManager の単体テスト (#029)
    ├── test_core_mcp_sdk_client.py      # 唯一の mcp SDK 境界テスト（McpSdkStdioSession）(#029)
    ├── test_core_media.py               # メディア添付検証・解析（マジックバイト・解像度・アニメーション GIF・15MB 上限）の単体テスト (#028)
    └── helpers/
        ├── fake_client.py               # FakeLLMClient (外部SDK非依存テスト用)
        └── media_fixtures.py            # 最小 PNG/GIF/PDF バイト列フィクスチャ生成ヘルパー (#028)
```

---

### 2.2 パッケージ・モジュール責務一覧表

| レイヤー | モジュールパス | 主要クラス / 関数 | 主な責務 |
| :--- | :--- | :--- | :--- |
| **Core** | `core/exceptions.py` | `AgentExecutionAborted`, `AttachmentSizeLimitError` | Abort選択・サーキットブレーカー発動時の作業ループ強制遮断例外、および送信リクエスト添付合計 15MB 超過時の中断例外（`#028`） |
| **Core** | `core/models.py` | `ModelInfo`, `is_text_generation_model`, `resolve_model_name`, `AgentLogCategory`, `DEFAULT_THINKING_LEVEL`, `VALID_THINKING_LEVELS`, `GEMINI_THINKING_LEVELS`, `OPENAI_THINKING_LEVELS`, `get_supported_thinking_levels`, `normalize_thinking_level` | モデルスペック構造体、テキスト生成/Thinking対応判定、エイリアス解決、ログ種別定数、思考の深度プリセット定義・プロバイダ別検証（`#025`） |
| **Core** | `core/llm_types.py` | `MessageRole`, `ToolCall`, `ToolResult`, `ChatMessage`, `MediaAttachment`, `GenerationConfig`, `TokenUsage`, `LLMResponse`, `SAMPLING_PARAM_FIELDS`, `SamplingConfig`, `validate_sampling_values` | 外部SDK完全非依存の中立対話メッセージ（`attachments`・`total_attachment_bytes` 含む）・添付中立型 `MediaAttachment`（basename 正規化・メタデータ整形・`to_compaction_note()`・`#028`）・生成設定（`thinking_level` ＋サンプリング 7 項目、既定 `None`）・応答・使用量ドメイン型群（`provider_payload` 往復対応含む）、サンプリング設定の厳格バリデーション・`merge_with()`（`#026`） |
| **Core** | `core/media.py` | `MAX_SINGLE_ATTACHMENT_BYTES`, `MAX_REQUEST_ATTACHMENTS_BYTES`, `SUPPORTED_MEDIA_EXTENSIONS`, `SUPPORTED_MEDIA_MIME_TYPES`, `detect_media_mime_type`, `extract_image_dimensions`, `is_animated_gif`, `build_media_attachment`, `format_byte_size` | Python 標準ライブラリのみ・ファイルシステム非依存のメディア検証・解析（マジックバイト検証、PNG/JPEG/GIF/WEBP 解像度抽出、アニメーション GIF 判定、15MB 上限検証、サイズ整形・`#028`） |
| **Core** | `core/llm_client.py` | `LLMClient`, `TokenUsageTracker`, リトライ定数, `GEMIO_API_KEY_PREFIX`, `API_KEY_NAME_PATTERN`, `normalize_api_key_name`, `key_name_to_env_var`, `resolve_api_key_by_name`, `validate_base_url`, `is_loopback_base_url` | 外部SDK完全非依存の抽象クライアント契約、`LLMClient._execute_with_retry()` 共通リトライ基盤、ソース別トークン集計、キー識別子の正規化・環境変数解決（フォールバック禁止）、`base_url` 安全性検証・ループバック判定 |
| **Core** | `core/client.py` | `GenAIClient` *(+ `LLMClient` / `TokenUsageTracker` 再エクスポート)* | プロジェクト唯一の `google.genai` 境界モジュール。中立型⇄`types.*` 変換、`key_name` 対応（`api_key_env` プロパティ・生キー非保持）、動的モデルカタログ、`ThinkingConfig(thinking_level=..., include_thoughts=...)` 変換と明示指定時の 400 非フォールバック（`#025`）、サンプリング 7 パラメータの同名キー変換（未指定はキー非送信・`#026`）、添付の `types.Part.from_bytes` 変換（本文空＋添付のみ送信対応・`#028`） |
| **Core** | `core/openai_client.py` | `OpenAICompatClient` | プロジェクト唯一の `openai` 境界モジュール。`GET /models` 動的モデル一覧取得・キャッシュ（`model_id` 昇順・重複排除・独自拡張フィールド安全取得・例外/空一覧時フォールバック・`get_model_info(force_refresh=True)`・`#027`）、Chat Completions API 変換、`key_name` 対応（`api_key_env` プロパティ・生キー非保持）、`validate_base_url()` 適用、`reasoning_effort` 変換（`auto` 時は未送信・`#025`）、サンプリング 7 パラメータ変換（`max_output_tokens` ➔ `max_tokens`、`top_k` ➔ `extra_body={"top_k": ...}`・`#026`）、壊れた JSON 検知、`usage` 正規化、添付の画像 `image_url`（data URI）/ PDF `file`（`filename` は basename のみ）変換（未対応 MIME は `ValueError`・`#028`） |
| **Core** | `core/prompts.py` | `SystemPromptComposer`, `DEFAULT_SYSTEM_INSTRUCTION` | 汎用基本ルール・追加ルールセクション・動的ツールカタログ・Skills手順の動的合成 |
| **Core** | `core/agent.py` | `ChatAgent`, `ChatTurnResult`, `emit_agent_log` | 通常対話・Function Callingループ、エラー回復、上限継続確認、`cancel_event` 安全中断、ターン記録、`thinking_level` 保持・`set_thinking_level()`（`#025`）、`sampling` 保持・`set_sampling()`・`temperature=0.0` ハードコード撤廃（`#026`）、`process_prompt(..., attachments=...)` の添付送信・15MB 送信前ガード・アニメーション GIF 警告・初回 API エラー中断時の履歴バイナリ除去（`#028`） |
| **Core** | `core/context/history.py` | `ChatTurn`, `ChatHistory`, `collect_turn_attachments` | ターン単位の対話履歴保持、安全な `rewind()`、Markdown抽出、要約展開、添付保持・`total_attachment_bytes`・Markdown 添付注記（`#028`） |
| **Core** | `core/utils.py` | `compute_sha256`, `diagnose_user_pasted_text`, `sanitize_pasted_text`, `InputTextDiagnosis` | 外部SDK・UI非依存の共通ユーティリティ。SHA-256計算、テキスト診断（機密ブロック・パス注意・不可視文字/IPI/サイズ警告）・不可視文字/制御トークン無害化 |
| **Core** | `core/context/compactor.py` | `ContextCompactor`, `CompactionResult` | 古い `ChatTurn` 群をLLMで4項目構造化サマリへ要約圧縮（`include_thoughts=False` / `thinking_level="auto"` 固定・`#025`、`temperature` を含むサンプリング系 7 項目すべて未指定 `None`・セッション設定非継承・`#026`、添付のテキスト注記化・バイナリ非送信・`#028`） |
| **Core** | `core/context/session.py` | `ChatSession` | `ChatHistory` の統合管理、要約圧縮・巻き戻し・API送信用コンテンツ構築・リセット |
| **Core** | `core/skills/loader.py` | `SkillLoader`, `SkillSpec`, `get_user_skills_dir`, `parse_skill_markdown` | 固定3箇所（`builtin/`, `~/.gemio/skills/`, `.gemio/skills/`）からのフロントマター解析・本文遅延ロード |
| **Core** | `core/skills/manager.py` | `SkillManager` | スキルカタログ構築、有効化状態管理、`activate_skill` メタツール提供 |
| **Core** | `core/tools/policy.py` | `ApprovalRequirement`, `ToolPolicy`, `format_tool_approval_description` | 4段階リスク区分・承認連動判定・プリフライト/クォータ/出力保護宣言・承認文整形 |
| **Core** | `core/tools/context.py` | `ToolRuntimeContext`, `get_current_tool_context` | APIスキーマ非干渉の `ContextVar` ベース実行コンテキスト（キャンセル・ログ・スコープ限定シークレット） |
| **Core** | `core/tools/guard.py` | `CircuitBreaker`, `ToolQuotaManager`, `ToolExecutionGuard`, `apply_output_governance` | 統一サーキットブレーカー・クォータ制御・承認インターセプト・無害化＋Spotlighting境界保護 |
| **Core** | `core/tools/builtin.py` | `get_builtin_toolset`, `get_current_datetime` | 常時有効な標準日時ユーティリティツール（`READ_ONLY`） |
| **Core** | `core/tools/registry.py` | `ToolRegistry`, `Toolset`, `ToolSpec`, `StaticToolProvider` | ツール定義一元管理、`ToolExecutionGuard` 連携実行、固有指示収集、名前解決、実行前引数バインド検証・未捕捉例外フォールバック整形 |
| **Core** | `core/tools/dynamic.py` | `DynamicToolsetProvider` | `[Experimental]` `request_tools` によるツールセット/個別ツールのオンデマンド有効化 |
| **Core** | `core/tools/loader.py` | `load_user_toolsets`, `scan_project_tool_candidates`, `load_project_toolsets` | `~/.gemio/tools/` ロード、`.gemio/tools/` の未実行スキャン（TOFU支援）・パス秘匿ロード |
| **Core** | `core/tools/schema.py` | `callable_to_openai_tool_schema`, `callables_to_openai_tools`, `ExplicitToolSchema`, `normalize_tool_input_schema`, `attach_explicit_tool_schema`, `get_explicit_tool_schema` | 外部SDK非依存の Python 関数 ➔ OpenAI `tools` JSON Schema 変換器、および動的 JSON Schema 宣言メタデータ `ExplicitToolSchema`（MCP ツール等のラッパー関数へ付与・`#029`） |
| **Core** | `core/mcp/{__init__,types,session,manager}.py` | `McpServerConfig`, `McpServerStatus`, `McpServerState`, `McpToolDescriptor`, `McpToolCallResult`, `McpSessionClient`, `McpManager`, `normalize_mcp_tool_name`, `build_sanitized_subprocess_env`, `format_mcp_tool_call_result`, `redact_mcp_error_text` | 外部 SDK 非依存の MCP クライアント中立基盤。設定・状態型、ツール登録名正規化（`mcp__<server>__<tool>`・64 文字上限）、最小権限子プロセス環境変数、出力整形・物理パス秘匿、抽象セッション契約、`connect_all` / `reconnect_server` / `close` によるライフサイクル管理とガバナンス強制 `Toolset` 生成（`#029`） |
| **Core** | `core/mcp/sdk_client.py` | `McpSdkStdioSession` | プロジェクト唯一の `mcp` SDK 境界モジュール。`stdio` トランスポート接続・`tools/list`・`tools/call`（タイムアウト・`cancel_event` 中断・`AgentExecutionAborted` 再送出）・冪等 `close()` を専用 asyncio スレッドブリッジで提供（`#029`） |
| **Project** | `project/prompts.py` | `PROJECT_SYSTEM_INSTRUCTION`, `DEVELOPER_PROJECT_INSTRUCTION` | `Project` および `DeveloperProject` 固有のツール・承認・探索・サンドボックス規約定数 |
| **Project** | `project/base.py` | `Project`, `summarize_text_for_display` | パス境界・機密保護、ファイル操作・範囲/一括読み込み・BFS探索・メタデータ・置換ツール、3段階承認、共有サーキットブレーカー、`ask_user` |
| **Project** | `project/developer.py` | `DeveloperProject`, `SandboxSecurityError`, `scrub_environment`, `is_sensitive_env_key`, `SCRUBBED_ENV_PREFIXES` | コンテナ判定、脱獄構成ブロック、環境変数スクラブ（完全一致・サフィックス・前方一致 `GEMIO_API_KEY_*`）、`/sandbox` 診断、`run_sandbox_command` |

| **App** | `app/config.py`, `state.py` | `AppConfig`, `SessionSnapshot`, `StagedAttachment`, `AttachmentDirectoryEntry`, `AttachmentDirectoryListing`, `AttachmentFileMetadata` | 起動設定正規化、パス検証、プロファイル選択と 4 層マージ（`profile_name` / `key_name` / `api_key_env` / `thinking_level`）、サンプリング解決（`profile_sampling` / `profile_model_id` / `model_sampling_entries` / `resolve_sampling_for_model()`・`#026`）、MCP 設定フィールド（`mcp_enabled` / `mcp_config_path` / `mcp_servers`・`#029`）、UI非依存の不変状態スナップショット（`thinking_level`・添付件数/合計バイト数含む）、および App/TUI 層の添付ステージング・ピッカー用データ型（`local_path` は App/TUI 層専用・`#028`） |
| **App** | `app/mcp_config.py` | `MCP_CONFIG_FILENAME`, `MAX_MCP_CONFIG_FILE_BYTES`, `McpConfigCatalog`, `McpConfigError`, `get_default_mcp_config_path`, `load_mcp_config` | `~/.gemio/mcp.toml` の厳格読込・検証（標準 `tomllib` のみ・外部 SDK/UI 非依存）。シンボリックリンク拒否・1MB 上限・未知キー拒否・平文シークレットおよび生 `env` 直書き禁止・`transport="stdio"` 限定・各フィールド境界値検証（`#029`） |
| **App** | `app/profiles.py` | `ConnectionProfile`, `ProfileCatalog`, `ProfileConfigError`, `load_profile_catalog`, `format_profiles_listing`, `get_default_profiles_path`, `ALLOWED_MODEL_FIELDS`, `MAX_MODEL_ID_LENGTH` | `~/.gemio/profiles.toml` の読込・厳格検証（標準 `tomllib` のみ）、`thinking` キーのプロバイダ別検証（`#025`）、`[models."<model_id>"]` の厳格検証と `ConnectionProfile.sampling` / `ProfileCatalog.model_sampling`（`#026`）、平文シークレット拒否、シンボリックリンク/サイズ上限ガード、`--list-profiles` 用整形（値非表示・`thinking=<level>` 表示） |
| **App** | `app/commands.py` | `parse_slash_command`, `ToolsCommand`, `ClearCommand`, `ThinkingCommand`, `AttachCommand` 等 | 全スラッシュコマンドの構造化パース（`/tools`, `/clear`（オプション廃止・不明引数エラー）, `/thinking` (`/think`), `/attach`（`open` / `add` / `clear`・クォート除去）等） |
| **App** | `app/secrets.py` | `SecretStore`, `TrustedProjectToolsStore` | メモリ内シークレット保持、プロジェクトツールの TOFU ハッシュ永続記録・検証 |
| **App** | `app/controller.py`, `callbacks.py` | `GemioController`, `InteractionHandler` | コンポーネント結線（`client_factory` / `mcp_session_factory` DI対応・`key_name` 結線）、非ループバック平文 HTTP 警告、思考深度の 3 ケース整合制御（`_validate_initial_thinking_level` / `set_thinking_level` / `set_model_and_sync_thinking`・`#025`）、サンプリングの起動時適用・モデル切替時同期・`clear_session()` 維持（`#026`）、拡張ツールガバナンス（TOFU・シークレット・クォータ・ON/OFF）、ターン中断、添付管理（プロジェクト内外パス読み込み・機密ファイル/ディレクトリ自動ブロック・15MB ガード・`local_path` の App/TUI 層隔離・ステージング/ターン参照マップのライフサイクル同期・ファイルピッカー補助 API・`#028`）、MCP 統合（起動時自動接続・`startup_warnings`・`list_mcp_servers()` / `list_toolsets_status()` 拡張・`reconnect_mcp_server()`・`close()` での全セッション回収・`#029`） |
| **TUI** | `tui/app.py`, `bridge.py` | `GemioApp`, `ThreadModalBridge` | Textual メインアプリ、Worker管理、ワーカースレッド⇄ModalScreen間の同期確認ブリッジ、`/model` → `ModelSelectModal`・`/thinking`（引数なし）/`#hdr-thinking` クリック → `ThinkingSelectModal` の起動と結果反映（`#027`）、`/attach` → `AttachModal` 起動・添付バー同期・添付バッジ外部プレビュー（`#028`） |
| **TUI** | `tui/widgets/*`, `screens/*` | `StatusHeader`, `TurnWidget`, `WelcomeBanner`, `AttachmentBar`, `AttachModal`, `ModelSelectModal`, `ThinkingSelectModal`, 17種 `ModalScreen` | ユーザー生テキスト表示＋AI Markdown描画、`StatusHeader` のモデル名・思考深度の独立隣接バッジ（`#hdr-model` / `#hdr-thinking`・自動伸縮切り替え・ツールチップ）、`WelcomeBanner` の `Profile` / `KeyEnv` / `Thinking` 表示、`AttachmentBar`（0件時非表示・サマリ・`[IMG]`/`[PDF]` チップ・個別解除/全解除・空本文＋添付のみ送信）、`AttachModal`（ファイルピッカー・`[↑ 上へ]`/`[Project]`/`[Home]`/パス入力・絞り込み・メタデータ表示・外部プレビュー・`80×24` 互換）、`UserMessageCard` の添付バッジ表示とクリック外部プレビュー（`#028`）、`ModelSelectModal`（ファジー検索・入力欄主導操作・固定高さ・表示上限 100 件・`[一覧更新]`・`str \| None` 返却・`ModelSelectResult` 廃止）、独立した `ThinkingSelectModal`（プリセット選択・`str \| None` 返却）、`ToolsModal`（MCP 由来 `MCP` 表示・接続状態 `ON`/`OFF`/`ERR`/`未接続`/`無効`・MCP 詳細パネル・`再接続` ボタン `@work(thread=True)` 実行・`80×24` 2 段操作行・`#029`）、`ProjectToolsTrustModal`, `ToolQuotaModal`, `SecretInputModal` 等 |
| **CLI** | `cli/main.py` | `parse_args`, `check_tty_available`, `run_cli`, `main`, `_run_list_profiles` | CLI引数解析（`--key-name`, `-p`/`--profile`, `--list-profiles`, `--thinking`, `--no-mcp`, `--mcp-config PATH`・`#029`）、TTY・パス・サンドボックス・MCP 設定のプリフライト検証（`AppStartupError` 時は終了コード 1）、`--list-profiles` の非 TTY 実行、`GemioApp` 起動と終了コード管理 |

---

## 3. `gemio.core` パッケージ詳細仕様

### 3.1 基盤・中立型・抽象通信・SDK境界 (`exceptions.py`, `models.py`, `llm_types.py`, `llm_client.py`, `client.py`, `openai_client.py`)

#### 中立ドメイン型 (`src/gemio/core/llm_types.py`)
* 外部SDKに依存しない不変データ構造群として `MessageRole` (`"user" | "assistant" | "tool"`), `ToolCall(name, arguments, id, parse_error)`, `ToolResult(name, result, call_id)`, `ChatMessage`, `GenerationConfig`, `TokenUsage`, `LLMResponse` を提供します。
* `ChatMessage` は `user()` / `assistant()` / `tool_result()` / `from_tool_results()` ファクトリを持ち、Gemini Thinking モデルの `thought_signature` 等のプロバイダ固有パート情報を無損失で次ターンへ往復させる `provider_name` / `provider_payload` 領域を備えます（`with_text()` で本文差し替え時は安全のため自動クリアされます）。
* **添付対応 (`#028`)**: `ChatMessage` に `attachments: tuple[MediaAttachment, ...] = ()` と `total_attachment_bytes` プロパティを追加し、`ChatMessage.user(text="", *, attachments=...)` で本文空＋添付のみのメッセージも構築できます。`with_text()` は `attachments` を保持したまま `text` のみ差し替えます。
* **`MediaAttachment`（不変データクラス・`#028`）**: `mime_type` / `data` / `display_name` / `width` / `height` / `is_animated` を保持するプロバイダ中立型です。`__post_init__` で `mime_type` の前後空白除去＋小文字化（空拒否）、`data` の `bytes` 型・非空検証、`display_name` の basename 正規化（パス区切り除去・空/`.`/`..` 時は MIME に応じた既定名補完）を行います。補助として `size_bytes` / `is_image` / `is_pdf`、`format_size()`、`format_metadata()`、`to_compaction_note()`（`[添付: screen.png (image/png, 128KB, 1280×720)]` 形式）を提供します。

#### メディア検証・解析 (`src/gemio/core/media.py`, `#028`)
外部ライブラリ・ファイルシステム非依存（Python 標準ライブラリ `struct` のみ）の検証・解析モジュールで、`gemio.core` / `gemio` から公開されています。
* **定数**: `MAX_SINGLE_ATTACHMENT_BYTES = 15 * 1024 * 1024`、`MAX_REQUEST_ATTACHMENTS_BYTES = 15 * 1024 * 1024`、`SUPPORTED_MEDIA_EXTENSIONS`（`.png`/`.jpg`/`.jpeg`/`.webp`/`.gif`/`.pdf`）、`SUPPORTED_MEDIA_MIME_TYPES`。
* **`detect_media_mime_type(data) -> str | None`**: マジックバイト（PNG / JPEG / GIF87a・GIF89a / RIFF-WEBP / 先頭 1024 バイト以内の `%PDF-`）で実体 MIME を判定します。
* **`extract_image_dimensions(data, mime_type) -> tuple[int, int] | None`**: PNG（IHDR）、GIF（Logical Screen Descriptor）、JPEG（SOF マーカー走査）、WEBP（`VP8 ` / `VP8L` / `VP8X`）の解像度を抽出し、破損・非対応時は例外を出さず `None` を返します。
* **`is_animated_gif(data) -> bool`**: GIF ブロックを走査し Image Descriptor (`0x2C`) が 2 個以上で `True`、破損・途中終端時は `False` を返します。
* **`build_media_attachment(data, *, display_name, expected_extension=None) -> MediaAttachment`**: 空データ・15MB 超・未対応形式・拡張子矛盾を明確な `ValueError` で拒否した上で、解像度抽出・アニメーション GIF 判定を実行して `MediaAttachment` を返します。
* **`format_byte_size(num_bytes) -> str`**: 人間可読なサイズ表記（`512B` / `128KB` / `2.4MB` 等）を返す補助関数です。
* **`GenerationConfig.thinking_level` (`#025`)**: 既定値 `DEFAULT_THINKING_LEVEL`（`"auto"`）を持つ思考の深度プリセットです。`__post_init__` では正規化せず値をそのまま保持し、検証・正規化は設定層（`normalize_thinking_level()`）と境界クライアント（`_to_genai_config()` / `_to_openai_kwargs()`）で行います。
* **サンプリング 7 項目 (`#026`)**: `GenerationConfig` は `temperature`, `top_p`, `top_k`, `max_output_tokens`, `presence_penalty`, `frequency_penalty`, `seed` の 7 フィールドを持ち、既定値はすべて `None`（未指定）です。`__post_init__` で `validate_sampling_values()` による厳格検証（`bool`・`NaN`/`Inf`・範囲外・整数系への `float` 拒否、実数系の `float` 正規化）を実行します。

#### 思考の深度（Thinking Depth）プリセット (`src/gemio/core/models.py`, `#025`)
外部 SDK 非依存の `models.py` に、CLI / プロファイル / UI 共通のプリセット定義と検証ヘルパーを実装しています（`gemio` / `gemio.core` から再エクスポート）。

* **定数**:
  * `DEFAULT_THINKING_LEVEL = "auto"` — 既定値（モデル／サーバー既定動作）。
  * `VALID_THINKING_LEVELS = ("auto", "none", "minimal", "low", "medium", "high", "xhigh", "max")` — 共通プリセット 8 種。**数値トークンバジェット（`thinking_budget` の数値直接指定）は非対応**です。
  * `GEMINI_THINKING_LEVELS = ("auto", "minimal", "low", "medium", "high", "xhigh")` — Gemini の `thinking_level` 仕様に `none` / `max` が存在しないため除外した 6 種。
  * `OPENAI_THINKING_LEVELS = VALID_THINKING_LEVELS` — OpenAI 互換（`reasoning_effort`）は全 8 種を受理し、サーバー側判定に委ねます。
* **関数**:
  * `get_supported_thinking_levels(provider: str = "gemini") -> tuple[str, ...]` — `provider == "gemini"` なら `GEMINI_THINKING_LEVELS`、それ以外（`"openai"` 等）は `OPENAI_THINKING_LEVELS` を返します（UI のプリセット表示・コマンドパレット項目生成に使用）。
  * `normalize_thinking_level(raw_level: str | None, *, provider: str = "gemini") -> str` — `None` は `"auto"`。前後空白除去・小文字化（`" HIGH "` ➔ `"high"`）を行い、文字列以外・空文字・プリセット外（数値文字列含む）は `ValueError`。`provider == "gemini"` で `"none"` / `"max"` の場合は、指定可能値一覧と `minimal` 等の代替案内を含む `ValueError` を送出します。

#### 推論サンプリングパラメータ設定 (`src/gemio/core/llm_types.py`, `#026`)
外部 SDK 非依存の `llm_types.py` に、7 種のサンプリング・生成パラメータを扱う中立型と検証関数を実装しています（`gemio` / `gemio.core` から公開）。

* **定数**:
  * `SAMPLING_PARAM_FIELDS: frozenset[str]` — `temperature`, `top_p`, `top_k`, `max_output_tokens`, `presence_penalty`, `frequency_penalty`, `seed` の 7 項目。
* **関数**:
  * `validate_sampling_values(...) -> dict[str, Any]` — 7 項目を一括で厳格検証し、正規化後の値辞書を返します。`None` は未指定としてそのまま返します。
* **`SamplingConfig`（不変データクラス）**:
  * 7 フィールドすべて既定値 `None`。`__post_init__` で `validate_sampling_values()` を実行し、`bool` は全項目で拒否、実数系（`temperature` 0.0〜2.0、`top_p` 0.0〜1.0、`presence_penalty` / `frequency_penalty` -2.0〜2.0）は `int | float` を `float` 正規化、整数系（`top_k` / `max_output_tokens` は 1 以上、`seed` は範囲制限なし）は純粋な `int` のみ許可します。
  * `is_empty` プロパティ — 全フィールドが `None` なら `True`。
  * `merge_with(override)` — `override` 側で非 `None` のフィールドのみを上書きした新しい `SamplingConfig` を返します（`[profiles.<name>]` > `[models."<M>"]` > 未指定 のマージに使用）。

#### 抽象クライアント & トークン計測 (`src/gemio/core/llm_client.py`)
* `LLMClient(ABC)` は全プロバイダ実装およびテストフェイク（`FakeLLMClient`）が準拠する共通契約（`provider_name`, `model_name`, `token_tracker`, `set_model()`, `generate()`, `count_tokens()`, `list_available_models()`, `get_model_info()`, `get_cached_model_info()`, `get_cached_models()`, `supports_thinking()`, `close()`）と、指数バックオフ＋ジッター付き共通リトライ実行ヘルパー `_execute_with_retry()` を定義します。
* **`TokenUsageTracker` によるソース別集計**（`core/client.py` からも後方互換のため再エクスポート）:
  * `record(response, source="chat" | "compaction")` により、`TokenUsage`、`LLMResponse`、または `usage_metadata` 属性付きレスポンスから使用量を正規化し、呼び出し元ごとのAPIコール回数と累積トークン（`prompt`, `completion` / `candidates`, `thoughts`, `cached`, `tool_use`, `total`）を加算します。
  * **重要仕様**: 現在の対話コンテキスト規模を表す `last_prompt_tokens`（プロンプトヘッダーや `/tokens` の健全性診断に使用、警告閾値 `50,000` / 危険閾値 `150,000`）は **`source == "chat"` のときのみ更新**されます。これにより、途中で要約圧縮を実行しても対話コンテキスト量の計測値が上書きされません。

#### キー識別子・URL 検証ヘルパー (`src/gemio/core/llm_client.py`, `#024`)
外部 SDK・UI 非依存の中立モジュールに、`--key-name` / プロファイル機能の中核となる定数・関数群を実装しています（`gemio.core` から再エクスポート）。

* **定数**:
  * `GEMIO_API_KEY_PREFIX = "GEMIO_API_KEY_"` — 他用途の環境変数を原理的に読み取れないよう固定プレフィックスを強制。
  * `API_KEY_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_]{0,31}$")` — 先頭英数字・英数字と `_` のみ・最大 32 文字。
* **関数**:
  * `normalize_api_key_name(raw_name: str | None) -> str | None` — `None` は `None`。前後空白を除去し大文字正規化した識別子を返します。空文字・`GEMIO_API_KEY_` プレフィックス重複・パターン不一致は `ValueError`（**入力生値はメッセージに含めない**非エコーバック仕様）。
  * `key_name_to_env_var(key_name: str) -> str` — 正規化済み識別子から `f"GEMIO_API_KEY_{normalized}"` を生成。
  * `resolve_api_key_by_name(key_name: str) -> str` — 対応する環境変数の値を `os.environ.get(env_var, "").strip()` で取得し、**未設定・空の場合は `ValueError`（`OPENAI_API_KEY` / `GEMINI_API_KEY` / ダミー値へ一切フォールバックしない）**。
  * `validate_base_url(raw_url: str | None) -> str | None` — `urllib.parse.urlsplit()` により、①スキームは `http` / `https` のみ（ホスト必須）、②`userinfo`（`user:pass@`）禁止、③クエリ文字列（`?...`）・フラグメント（`#...`）禁止を検証。不正時は `ValueError`（**URL 生値はメッセージに含めない**）。
  * `is_loopback_base_url(url: str) -> bool` — ホストが `localhost` / `127.0.0.1` / `::1` かを判定（非ループバック平文 HTTP 警告の判定に使用）。

#### `GenAIClient(LLMClient)` (`src/gemio/core/client.py`)
* プロジェクト内で唯一 `google.genai` SDK へ直接依存する境界モジュールです。`api_key` が明示指定された場合は環境変数を介さず `genai.Client(api_key=api_key)` で初期化します。
* **`key_name` 対応 (`#024`)**: `__init__(..., key_name: str | None = None)` を備え、API キーの解決優先順位は **①明示 `api_key` > ②`key_name`（`resolve_api_key_by_name()` で `GEMIO_API_KEY_<NAME>` を参照。未設定時は `ValueError` でフォールバック禁止） > ③`genai.Client()` 既定（`GEMINI_API_KEY` / `GOOGLE_API_KEY`）** です。解決したキー生値はインスタンス属性として保持せず、`self.key_name` と `api_key_env` プロパティ（`GEMIO_API_KEY_<NAME>` を返す。未指定時 `None`）のみを保持します。
* **中立型 ⇄ `google.genai.types` 相互変換境界**:
  * `generate(messages: Sequence[ChatMessage], config: GenerationConfig | None, ...) -> LLMResponse` と `count_tokens(messages: Sequence[ChatMessage], ...)` にAPIを一本化しています（レガシー互換用の旧 `generate_content()` は `#021` Stage 5 にて廃止）。
  * 内部ヘルパー `_to_genai_contents` / `_to_genai_config` / `_from_genai_response` / `_extract_token_usage_from_genai` により、`provider_payload` の無損失復元、ツール有無に応じた `AutomaticFunctionCallingConfig(disable=True)` 付与、Thinking 対応有無に応じた `ThinkingConfig(include_thoughts=True)` 付与を集約しています。
  * **添付変換 (`_to_genai_contents`, `#028`)**: `role == "user"` 分岐で `msg.text` が非空なら `types.Part.from_text(...)`、各添付を `types.Part.from_bytes(data=attachment.data, mime_type=attachment.mime_type)` として `parts` へ追加します。本文空＋添付のみでも有効な `types.Content(role="user", parts=parts)` を送信し、テキスト・添付とも空の場合のみ空テキスト Part を 1 件入れます。
  * **思考の深度変換 (`_to_genai_config`, `#025`)**: `normalize_thinking_level(getattr(config, "thinking_level", DEFAULT_THINKING_LEVEL), provider="gemini")` で防御的境界チェック（文字列以外・プリセット外・Gemini 非対応の `none`/`max` は `ValueError`）を行った上で、`include_thoughts=True`（`_thinking_disabled_models` 未登録時のみ）と `thinking_level`（`auto` 以外のときのみ）を `types.ThinkingConfig(**thinking_kwargs)` へ変換します。思考ログの抽出・表示は深度に関わらず常時有効です。
  * **サンプリング 7 パラメータ変換 (`_to_genai_config`, `#026`)**: `None` でない 7 フィールドをそれぞれ `sdk_cfg` の同名キー（`temperature`, `top_p`, `top_k`, `max_output_tokens`, `presence_penalty`, `frequency_penalty`, `seed`）へ設定します。未指定（`None`）の項目はキー自体を送信しません。既存の 400 フォールバックは `thinking_config`（`thinking_level == "auto"` 時のみ）に限定されるため、サンプリングパラメータ起因の 400 エラーはフォールバックせず即座に送出されます。
* **動的モデルカタログ & スペックキャッシュ (`list_available_models`, `get_model_info`, `supports_thinking`)**:
  * `models.list` / `models.get`（`v1beta` 優先参照＋フォールバック）により、テキスト生成対応モデル一覧や Thinking 対応可否・最大入出力トークン上限を `ModelInfo` としてセッション内キャッシュします（オフライン時・モック環境時は `get_fallback_model_catalog()` を使用）。
* **自動リトライ制御 & Thinking フォールバック**:
  * リトライ対象: HTTP `429`, `500`, `502`, `503`, `504`、`ConnectionError`、`TimeoutError`、`OSError`、およびレート制限・過負荷系エラー文字列（`400`〜`499` のクライアントエラーは即時送出）。
  * Thinking 設定フォールバック（`auto` 時のみ）: 思考深度が `auto` のときに限り、`ThinkingConfig` 指定が非対応モデル起因の `400` 系エラーで拒否された場合、該当モデルを `_thinking_disabled_models` へ記録して `thinking_config` を除去し再試行します。
  * **明示指定時の非フォールバック (`#025`)**: `thinking_level` が `auto` 以外（非文字列を含む）の場合は、`is_thinking_unsupported_error()` に該当する 400 系エラーでも `thinking_config` 除去リトライ・別レベルへの自動解決を一切行わず、`_thinking_disabled_models` も汚染せずに即座に例外を送出します（`ChatAgent` が処理を中断し、実行済みツール結果は保持）。
  * バックオフ仕様: デフォルト最大 `3` 回、`2.0秒 ➔ 4.0秒 ➔ 8.0秒` ＋ ランダムジッター（最低待機 `1.0秒`）。待機時は `on_retry_warning` コールバックへ通知します。

#### `OpenAICompatClient(LLMClient)` (`src/gemio/core/openai_client.py`)
* プロジェクト内で唯一 `openai` SDK へ直接依存する境界モジュールです（Chat Completions API 対応、MVP）。
* **認証・URL・リトライ方針**: API キーの解決優先順位は **①明示 `api_key` > ②`key_name`（`resolve_api_key_by_name()` で `GEMIO_API_KEY_<NAME>` を参照。未設定時は `ValueError` でフォールバック禁止） > ③`OPENAI_API_KEY` > ④`"not-needed"` ダミーキー** です（`#024`）。`base_url` は引数未指定時に `OPENAI_BASE_URL` を参照し、いずれの経路でも `validate_base_url()` による安全性検証（スキーム・`userinfo`・クエリ・フラグメント）を適用します。SDK の自動リトライは `max_retries=0` で無効化し、`LLMClient._execute_with_retry()` へ一本化しています。
* **`key_name` 対応 (`#024`)**: `self.key_name` と `api_key_env` プロパティ（`GEMIO_API_KEY_<NAME>` を返す。未指定時 `None`）のみを保持し、API キーの生値はインスタンス属性として保持しません。
* **変換とエラー耐性**: `callables_to_openai_tools()` で `tools` を構築し、`response_mime_type == "application/json"` 時のみ `response_format` を送信します。壊れたツール引数 JSON や非 `dict` JSON 受信時は例外で中断せず `ToolCall.parse_error` を設定し、`ChatAgent` 経由で AI に再試行させます。
* **添付変換 (`_to_openai_messages`, `#028`)**: `msg.attachments` が空の場合は従来通り文字列 `content` を維持します。添付がある場合はパート配列とし、テキスト（非空時）＋画像 `image_url`（`data:<mime>;base64,...`）＋PDF `type: "file"`（`filename` は basename のみ、`file_data` は data URI）へ変換します。未対応 MIME が混入した場合はサイレント無視せず `ValueError` を送出します。
* **思考の深度変換 (`_to_openai_kwargs`, `#025`)**: `normalize_thinking_level(..., provider="openai")` で検証した上で、`auto` 以外のときのみ `kwargs["reasoning_effort"] = raw_level` を設定します（`auto` 時はキー自体を送信しません）。`none`〜`max` の全 8 種をそのまま送信し、モデル／サーバー側の判定に委ねます。`400 BadRequestError` 等の非リトライ対象エラーは再送・フォールバックせず即座に送出し、`ChatAgent` が処理を中断します。
* **サンプリング 7 パラメータ変換 (`_to_openai_kwargs`, `#026`)**: `None` でないフィールドを `temperature`, `top_p`, `max_output_tokens` ➔ `max_tokens`, `presence_penalty`, `frequency_penalty`, `seed` へ変換し、`top_k` は `extra_body={"top_k": ...}` 経由でのみ送信します（`top_k` が `None` なら `extra_body` を付与しません）。未指定項目はキー自体を送信しません。明示指定したパラメータが 400 エラー等となった場合は再送・フォールバックせず即座に送出します。
* **動的モデル一覧取得・キャッシュ・フォールバック (`#027`)**:
  * `DEFAULT_OPENAI_MODELS_TIMEOUT = 10.0`（秒）を設定し、`list_available_models(force_refresh=False)` は未キャッシュまたは `force_refresh=True` のとき `self._sdk_client.models.list(timeout=...)`（`timeout` 未対応モック等では `TypeError` を捕捉して引数なしへフォールバック）で `GET /models` を呼び出します。
  * 各要素は `_model_info_from_openai()` で `ModelInfo` へ変換し、`raw_model.id`（`strip()`）を `model_id` とします。`display_name` は独自拡張 `name`（文字列・`model_id` と異なる場合のみ）、`description` は `owned_by`、`input_token_limit` は `context_length` ➔ `max_model_len` ➔ `context_window` ➔ `input_token_limit`、`output_token_limit` は `max_output_tokens` ➔ `max_completion_tokens` ➔ `top_provider.max_completion_tokens` ➔ `output_token_limit` の優先順で、`model_extra`（dict）と通常属性の双方から型検証（正の `int`、`bool` 除外、文字列のみ）付きで安全取得します。`supports_thinking=False`・`supported_actions=()`・`is_dynamic=True` 固定です。
  * `model_id` の重複は先勝ちで排除し、取得成功時は `(model_id.lower(), model_id)` 昇順へソートしてから `_cache_lock` 下で `_cached_model_list` / `_model_info_cache` を更新します。例外・タイムアウト・0 件時はキャッシュを書き換えず `_fallback_current_model_list()`（現在選択中モデル 1 件・`is_dynamic=False`）を返します。
  * `get_cached_models()` は未取得時 `None`・取得済みはコピーを返し、`get_cached_model_info(model)` はキャッシュ参照のみ（通信なし）を行います。`get_model_info(model=None, *, force_refresh=False)` は通常キャッシュを返し、`force_refresh=True` 時は `list_available_models(force_refresh=True)` で再取得した後にキャッシュ値を返します（個別 `models.retrieve` は互換サーバー非対応が多いため呼び出しません）。
* **Thinking / トークン計測の現行仕様**: `supports_thinking()` は `False` 固定、`count_tokens()` は `None` 固定を維持します。

#### MCP クライアント中立基盤 & SDK 境界 (`src/gemio/core/mcp/`, `#029`)
外部 SDK 非依存の中立モジュール群（`types.py`, `session.py`, `manager.py`, `__init__.py`）と、唯一の `mcp` SDK 境界モジュール（`sdk_client.py`）で構成されます。
* **中立型・ユーティリティ (`core/mcp/types.py`)**:
  * `McpServerConfig`（不変データクラス）: `name` / `transport="stdio"` / `command` / `args` / `enabled` / `approval`（既定 `HIGH_RISK`） / `timeout_seconds` / `connect_timeout_seconds` / `pass_env` / `required_secrets` / `allowed_tools` / `disabled_tools` / `max_output_chars` / `max_calls_per_turn` / `max_calls_per_session` / `description`。平文シークレット値は保持しません。
  * `McpToolDescriptor`, `McpToolCallResult`, `McpServerStatus`（`host_side_process=True` 既定・`error_message` は物理パス秘匿済み）、`McpServerState = Literal["connected", "failed", "disabled", "disconnected"]`。
  * `normalize_mcp_tool_name()`: ツールセット名 `mcp:<server>`、ツール登録名 `mcp__<server>__<sanitized_raw_name>`（64 文字超過・衝突時は `_<sha256(raw_name)[:8]>` 付与）。
  * `build_sanitized_subprocess_env()`: OS 実行最小ホワイトリスト＋`pass_env`＋`required_secrets` のみを子プロセスへ渡し、`GEMINI_API_KEY` / `OPENAI_API_KEY` / `GEMIO_API_KEY_*` 等は明示指定がない限り含めません。
  * `format_mcp_tool_call_result()`（非テキストコンテンツは種類名のみ注記・`(出力なし)`・`[ERROR]` 整形）と `redact_mcp_error_text()`（POSIX / Windows 絶対パスを `(物理パス省略)` へ秘匿・空白正規化・長さ上限）。
* **抽象セッション契約 (`core/mcp/session.py`)**: `McpSessionClient(ABC)` が `connect()` / `list_tools()` / `call_tool(..., timeout_seconds, cancel_event)` / `close()` の同期インターフェースを定義します。
* **`McpManager` (`core/mcp/manager.py`)**:
  * `connect_all()`: 設定順に接続し `(statuses, toolsets)` を返します。`enabled=False` は `disabled`、`required_secrets` 未設定は `disconnected`（`MISSING_SECRETS_ERROR_MESSAGE`・`missing_secrets` 記録）、接続・`tools/list` 失敗は即座にセッションを `close()` して `failed`（物理パス秘匿済み）とし、他サーバーへの接続を継続します。
  * `reconnect_server(server_name)`: 既存セッションを破棄し最新のシークレット解決値で再接続します。
  * 生成する `Toolset` は `trust_origin="mcp"`・`self_managed_guard=False`・`default_policy` に `approval=cfg.approval` / `triggers_circuit_breaker=True` / `blocked_when_rejection_pending=True` / `sanitize_output=True` / `wrap_as_untrusted_external=True` / `untrusted_source_label=f"mcp:{name}"` / `max_output_chars` / クォータ既定を強制設定し、ラッパー関数へ `attach_explicit_tool_schema()` を付与します。
  * `close()`: 全アクティブセッションをロック下で確実に `close()` します（冪等）。
* **`McpSdkStdioSession` (`core/mcp/sdk_client.py`)**: `mcp` SDK をインポートする唯一の境界モジュール。専用バックグラウンド asyncio ループスレッドと `asyncio.run_coroutine_threadsafe()` で同期 API をブリッジし、`stdio` 接続・`initialize`・`tools/list`・`tools/call`（タイムアウト・`cancel_event` 監視・`AgentExecutionAborted` 再送出）・タイムアウト付き冪等 `close()` を提供します。

---

### 3.2 コンテキスト・セッション管理 (`core/context/`)

> **📌 CLI接続ステータスに関する補足（コントリビューター向け重要情報）**  
> `core/context/` には、現行のCLIスラッシュコマンドからすでに利用されている機能と、今後のUI拡張（Textual TUIや追加コマンド）に向けて**Core層に先行実装・単体テスト完備されている基盤API**の両方が含まれています。

| クラス・メソッド | 機能概要 | 現在のTUI/App接続状態 |
| :--- | :--- | :--- |
| `ChatHistory.append_turn` / `to_contents` / `clear` | ターン単位の履歴蓄積・API用展開・全消去 | ✅ **接続済**（通常対話・`/clear`） |
| `ChatHistory.rewind(steps)` | Function Calling整合性を壊さないターン単位の巻き戻し | ✅ **接続済**（`/rewind`・コマンドパレット） |
| `ChatHistory.get_last_response_text` / カードコピー | 入力プロンプト・AI回答テキストの取得・コピー | ✅ **接続済**（`/copy`・各カード `[Copy]`・コマンドパレット） |
| `ContextCompactor.compact` / `ChatSession.compact` | 古い対話ターン群をLLMで4項目構造化サマリへ圧縮置換 | ✅ **接続済**（`/compact`・コマンドパレット） |
| `ChatSession.export_context_markdown` | 要約＋選択ターンの一括Markdownエクスポート | 🔧 **Core実装済（TUI未接続）** |

* **要約圧縮時の思考深度固定 (`ContextCompactor.compact`, `#025`)**: 圧縮リクエストは `GenerationConfig(..., include_thoughts=False, thinking_level=DEFAULT_THINKING_LEVEL)` を明示して構築し、セッションで設定中の思考深度を引き継ぎません（要約品質の安定とトークン消費の予測可能性を優先）。
* **要約圧縮時のサンプリング全項目未指定 (`ContextCompactor.compact`, `#026`)**: 圧縮リクエストは `temperature` を含むサンプリング系 7 項目（`temperature`, `top_p`, `top_k`, `max_output_tokens`, `presence_penalty`, `frequency_penalty`, `seed`）すべてを既定値 `None`（未指定）のまま構築し、API リクエストへキー自体を送信せずにモデル／サーバー側の既定動作に委ねます（`temperature` 非対応モデルでも `/compact` がエラーなく動作します）。セッションのサンプリング設定・思考深度設定は引き継ぎません。なお初期実装で定義していた固定定数 `COMPACTION_TEMPERATURE` は廃止済みです。
* **添付の保持・注記化・解放 (`#028`)**: `ChatTurn` / `ChatHistory` は添付を保持し `total_attachment_bytes` を提供します（`collect_turn_attachments(turn)` が明示 `ChatTurn.attachments` を優先し、未設定時は `contents` 内ユーザーメッセージ添付を収集）。`ChatHistory.format_turns_markdown()` はユーザー発話部に `to_compaction_note()` の注記を併記し、`ContextCompactor.build_compaction_prompt()` は圧縮対象ターンの添付を `[添付ファイル]` 行として列挙します（要約リクエストにバイナリは送信しません）。古いターンが `apply_compaction()` で除去されると添付バイナリも同時に解放されます。

#### 履歴のデータ構造のポイント
* **`ChatTurn` による境界保護 (`history.py`)**:
  1回のユーザー指示（`ChatMessage.user`）から、途中の複数回のツール呼び出し（`ChatMessage.assistant(tool_calls=...)`）と結果（`ChatMessage.tool_result(..., call_id=...)`）往復、および最終の `assistant` 応答までを中立 `list[ChatMessage]` として1つの `ChatTurn` に格納します。`summary_text`（圧縮要約）が存在する場合は、`to_contents()` 呼び出し時に先頭へ `ChatMessage.user`（要約提示）と `ChatMessage.assistant`（把握応答）の2要素ペアを自動展開し、ロール交互規約を厳守します。

---

### 3.3 実行エンジン (`agent.py`) と共通ユーティリティ (`utils.py`)

#### `ChatAgent` (`src/gemio/core/agent.py`)
* `google.genai` に一切依存せず、`LLMClient` 契約と中立型（`ChatMessage`, `GenerationConfig`, `LLMResponse`）のみを用いて `_execute_agent_loop` を制御します（`disable_automatic_function_calling=True` 指定）。
* **毎イテレーション動的評価 & Thinking 自動有効化**:
  ループの各ステップ先頭で `self.prompt_composer.compose()` と `self.tool_provider.get_active_tools()` を呼び出して `GenerationConfig` を再構築し、あわせて `self.client.supports_thinking()` に応じて `include_thoughts` を設定した上で `self.client.generate(...)` を呼び出します。`LLMResponse.thoughts` として返された思考テキストは `AgentLogCategory.THOUGHT` として即時送出されます。これにより、ループ途中の `activate_skill` や `request_tools`、モデル切替が直後のイテレーションから即座に反映されます。
* **思考の深度の保持と伝播 (`#025`)**: `ChatAgent.__init__(..., thinking_level: str = DEFAULT_THINKING_LEVEL)` で受け取り、`self.thinking_level` として保持します。`set_thinking_level(level)` は前後空白除去・小文字化・未指定時 `auto` フォールバックのみを行う静的ヘルパー `_normalize_thinking_level()` を介して更新し（プリセット検証は設定層・境界クライアントの責務）、`_build_generation_config()` が毎イテレーション `GenerationConfig(..., include_thoughts=self.client.supports_thinking(), thinking_level=self.thinking_level, ...)` を構築して伝播します。
* **サンプリング設定の保持と伝播 (`#026`)**: `ChatAgent.__init__(..., sampling: SamplingConfig | None = None)` で受け取り、`self.sampling` として保持します（未指定時は全項目 `None` の `SamplingConfig()`）。`set_sampling(sampling)` で差し替え可能（`None` 指定時は全項目未指定へリセット）。`_build_generation_config()` は `temperature=0.0` ハードコードを撤廃し、`self.sampling` の 7 フィールドを `GenerationConfig` へそのまま渡します。
* **添付送信・サイズガード・エラー整合 (`#028`)**: `process_prompt(..., attachments=...)` は空本文＋添付のみ送信を許可します。送信前に「既存履歴の `total_attachment_bytes` ＋今回添付合計 > `MAX_REQUEST_ATTACHMENTS_BYTES`（15MB）」を検査し、超過時は API 呼び出し前に `AttachmentSizeLimitError` を送出します。アニメーション GIF が含まれる場合は送信を継続しつつ `AgentLogCategory.WARNING` で警告ログを出力します。非対応モデル等による初回 API エラー中断（`aborted=True` かつ `total_tool_calls == 0` かつ添付あり）時は、履歴の `user_content` から添付バイナリを除去して `[添付送信中断: ...]` 注記へ置換し `turn.attachments = ()` とします（再送時の 15MB 二重計上・連続エラー防止）。`total_tool_calls > 0`（ツール実行後の中断）は文脈整合のため添付を保持します。
* **ロール・ペア整合性の徹底保護（400 Bad Request 防止）**:
  1. **サーバーエラー中断時**: ツール実行後にリトライ上限で失敗した場合、実行済みの `ChatMessage.tool_result(...)` は破棄せず保持したまま、末尾に中断案内の `ChatMessage.assistant(...)` を補完して `ChatTurn(aborted=True)` として確定保存します。
  2. **`AgentExecutionAborted` 発生時（Abort選択 / サーキットブレーカー発動）**: モデルが1ターンに複数の `ToolCall`（例: `[call_1, call_2, call_3]`）を返し、`call_1` で Abort が発生した場合、`call_1` に `[ABORTED]` 応答を付与するだけでなく、**未実行の後続 `call_2`, `call_3` に対してもスキップ通知の `ChatMessage.tool_result(..., call_id=tc.id)` を自動付与**してからループを抜けます（プロバイダのツール呼び出し・応答ペア数一致制約を守るため）。
  3. **連続実行上限（`max_iterations`、標準20回）到達時**: `on_iteration_limit` でユーザーが「中断」を選んだ場合は、途中の未完ツール往復を破棄して `[user_content]` のみにロールバックし、中断応答の `ChatMessage.assistant(...)` メッセージを添えてクリーンにターンを閉じます。
  4. **`cancel_event` による安全なターン中断（TUI `Esc` 連動）**: ループ先頭・API応答直後・各ツール実行前後に `cancel_event.is_set()` を検査し、キャンセル検知時は未実行ツールのスキップ応答補完を行った上で `ChatTurn(aborted=True)` として安全にターンを終了します。
  5. **壊れたツール引数 JSON の再試行 (`ToolCall.parse_error`)**: `tool_call.parse_error` が設定されている場合はツール実行・承認確認・クォータ/実行回数加算を行わず、警告ログ出力と `[ERROR]` ツール結果（`call_id` 保持）を履歴へ追加して同ターンの他ツール処理および次ループでの AI 再試行へ進みます。
  6. **ツール実行前の引数バインド検証と実行時未捕捉例外のフォールバック捕捉**: AI から渡された引数が対象関数のシグネチャと一致しない場合（未知のキーワード引数・必須引数の欠落等）は、ガードパイプライン（クォータ検査・HITL承認確認）やツール本体実行より前に `ToolProvider.execute()` 内の `inspect.signature().bind()` 検証（`validate_tool_call_arguments()`）が遮断し、誤り理由と受け付ける引数仕様（必須/任意・既定値）を含む `[ERROR]` を返却します（承認コールバック・クォータはいずれも消費されず、AI は次イテレーションで正しい引数に修正して再試行可能）。ツール実行中の型誤り等の未捕捉例外（`AgentExecutionAborted` 以外）はターンを中断せず、`AgentLogCategory.WARNING` ログ送出＋ホストOS絶対パスを `(物理パス省略)` へ秘匿化した `[ERROR]` ツール結果（`format_tool_execution_error()` 整形・`call_id` 保持）を返してリカバリを促します。`AgentExecutionAborted`（Abort / Kill / サーキットブレーカー）は常に再送出され、上記2の強制中止処理へ従来どおり進みます。

#### 共通ユーティリティ (`src/gemio/core/utils.py`)
* 作業前提資料機能の廃止に伴い、他モジュール（`core/tools/guard.py`, `app/secrets.py`, `examples/tools/tavily_search.py`）から利用されている汎用関数群を外部SDK・UI非依存の `core/utils.py` へ移設整理しています：
  * **`compute_sha256()`**: 文字列の SHA-256 ダイジェスト計算。
  * **`diagnose_user_pasted_text()` / `sanitize_pasted_text()`**: テキスト内の秘密鍵・APIキー・`.env` 形式機密代入の検出（`has_blocking_secrets`）、ローカルパス表記の注意喚起、不可視文字・チャット制御トークンの検出と除去、IPI 疑い表現・サイズ警告を構造化返却（`InputTextDiagnosis`）します。

---

### 3.4 プロンプト合成・Skills・ツール管理＆ガバナンス基盤 (`prompts.py`, `skills/`, `tools/`)

* **`SystemPromptComposer` の合成順序（レイヤー責務分離）**:
  1. `base_instruction`（`DEFAULT_SYSTEM_INSTRUCTION`：上位層非依存の汎用基本原則・外部情報の推測禁止）
  2. `extra_sections`（任意の固定文字列または `Callable[[], str]`。`GemioController` では `project.get_system_instruction()` を注入）
  3. `tool_provider.get_tool_instructions()`（有効かつアクティブな `Toolset.system_instruction` を自動合成）
  4. `tool_provider.get_catalog_prompt()`（`DynamicToolsetProvider` 使用時のみ動的ツールカタログを出力）
  5. `skill_manager.build_catalog_prompt()`（登録スキルが1件以上ある場合のみ一覧を出力）
  6. `skill_manager.build_active_skills_prompt()`（有効化中のスキルの Markdown 本文を出力）
* **`SkillLoader` & `SkillManager` (`core/skills/`)**:
  * 走査対象は `src/gemio/core/skills/builtin/*/SKILL.md`、`~/.gemio/skills/*/SKILL.md`、および `<project_root>/.gemio/skills/*/SKILL.md` の固定3箇所（深さ1階層のみ、上限256KB、シンボリックリンク不可）。同名スキルは後の階層（グローバル < プロジェクト側）で上書きされます。
  * 外部YAMLライブラリに依存しない軽量パーサ `parse_skill_markdown()` でフロントマターを解析し、本文はクロージャ `_body_loader` 内に閉じ込めて `activate()` 時まで遅延ロードします。
* **`ToolRegistry`・`ToolProvider`・`ToolExecutionGuard` (`core/tools/`)**:
  * `ToolPolicy` / `ApprovalRequirement` により、4段階のリスク区分（`READ_ONLY`, `WRITE_LOCAL` [拡張ツール既定], `HIGH_RISK`, `EXTERNAL_EGRESS` [全承認モードで常に全文確認]）、プリフライト検証フック、呼び出し回数上限デフォルト、出力無害化・Spotlighting（`[EXTERNAL_UNTRUSTED_DATA: ...]`）を宣言的に制御します。
  * `ToolExecutionGuard` は `self_managed_guard=False` のツール呼び出しに対して「CB検査 → クォータ検査 → プリフライト検証 → シークレット解決 → HITL承認確認 → `ToolRuntimeContext` 束縛実行 → 出力保護」を一貫適用します。
  * `ToolProvider.execute()` は、いかなるツール（`Project` / `DeveloperProject` の内蔵ツール [`self_managed_guard=True`]・外部拡張ツール・`request_tools` / `activate_skill` 等のメタツール）に対しても、ガードパイプラインや本体実行より前に `inspect.signature().bind()` による引数バインド事前検証を一律適用します（ヘルパ: `validate_tool_call_arguments()` / `describe_callable_signature()` / `format_tool_execution_error()`。シグネチャ取得不可の特殊 callable では検証のみ安全スキップ）。
  * `ToolRuntimeContext`（`ContextVar`）により API スキーマを汚さず `check_cancelled()`, `emit_log()`, スコープ限定 `get_secret()` を提供し、`ChatAgent` の `cancel_event` も既存 `execute(name, args, executor)` シグネチャ互換のまま継承されます。
  * `load_user_toolsets()` が `~/.gemio/tools/*.py` をロードし、`scan_project_tool_candidates()` が `<project_root>/.gemio/tools/*.py` を `exec_module()` なしで SHA-256 事前スキャンします。
  * `Toolset.enabled = False` のツールセットは `StaticToolProvider`・`DynamicToolsetProvider` 双方で有効ツール・固有プロンプト・カタログから除外され、呼び出し時は `[ERROR]` 案内を返します。
  * `core/tools/schema.py` は外部 SDK 非依存で Python 関数（型注釈および Google スタイル Docstring）を OpenAI `tools` JSON Schema 形式（`callable_to_openai_tool_schema` / `callables_to_openai_tools`）へ変換します。`#029` で `ExplicitToolSchema`（`name` / `description` / `parameters_json_schema`）と `normalize_tool_input_schema()` / `attach_explicit_tool_schema()` / `get_explicit_tool_schema()` を追加し、MCP ツールのような動的 JSON Schema 付きラッパー関数では `inspect.signature()` をスキップして明示スキーマをそのまま出力します（`GenAIClient._to_genai_config()` も明示スキーマ付き関数を `types.FunctionDeclaration(..., parameters_json_schema=...)` へ変換）。

---

## 4. `gemio.project` パッケージ詳細仕様

### 4.1 `Project`（ファイル境界保護・BFS探索・3段階承認・サーキットブレーカー）

#### パス検証とハードブロック境界 (`_verify_and_get_path`, `_check_fatal_security_path`)
すべてのファイル・探索系ツールは実行前に必ず `_verify_and_get_path(relative_path, is_write)` を通過します。
1. シンボリックリンク解決前の名称で `_is_secret_file` を検査（たとえば `.env -> /dev/null` にマスクされている場合でもAIツール経由でのアクセスを拒否）。
2. `Path.resolve()` 後、`is_relative_to(self.project_path)` でプロジェクト外へのパストラバーサルおよび外部指しシンボリックリンクを拒否。
3. `_check_fatal_security_path` による常時ブロック（承認モード不問）:
   * 読み書きとも禁止: `SECRET_FILE_PATTERNS`（`ALLOWED_ENV_FILES` を除く）、`SECRET_DIR_NAMES`、`.git/` 配下。
   * 書き込み・削除禁止（`is_write=True`）: 既存の `.devcontainer/`、`*.egg-info/`、`.gemio/`。
4. ディレクトリごとの削除・移動（`delete_path`, `rename_path`）時は、`_verify_directory_tree_writable()` で配下ツリーを再帰走査し、保護対象ファイルが1つでも含まれていれば操作全体を拒否します。

#### 見落とし防止付きBFS探索ツール (`get_structure`, `find_files`, `search_text`, `count_lines`)
* 深さ優先探索（DFS）で先頭の巨大サブフォルダだけで上限件数を使い切ってしまう問題を防ぐため、**幅優先探索（BFS）**で浅い階層から順に走査します。
* 上限（`get_structure`: 深さ3・200件、`find_files`: 200件、`search_text`: 100件、`count_lines`: 200件）を超過した場合は、単に切り捨てるのではなく**「どのサブフォルダ／ファイルに未表示項目が何件残っているか」の内訳サマリ（`※配下に未表示 N 件` / `[省略通知]`）**を結果末尾に付与し、システムプロンプトの規約と連携してAIに `target_dir` / `target_paths` 指定での段階的掘り下げを促します。

#### ファイル読み込み・追記・構文検証・検索・置換・行数集計ツール仕様
* **`append_file(file_path, content, ensure_newline=True)`**: 既存ファイルの末尾に UTF-8 テキストを追記する専用ツール（`project_write` ツールセット所属、`WRITE_LOCAL` / EDIT・TRUST 時は自動承認）。サーキットブレーカーと `_verify_and_get_path(file_path, is_write=True)` を最優先で実行し、空 `content`・非 `bool` の `ensure_newline`・未存在ファイル（`write_file` への誘導）・ディレクトリ・バイナリ（NUL バイト含む）／非 UTF-8 ファイルは `[ERROR]` で拒否します。`ensure_newline=True`（既定）時は、既存ファイルが空でなく末尾が `\n` で終わっておらず、かつ `content` 先頭が `\n` / `\r` でない場合のみ改行を自動補完します（既存ファイルが CRLF 主体なら `\r\n`、それ以外は `\n`）。追記は `open("a", encoding="utf-8", newline="")` で行い既存部分を書き換えません。
* **`read_file(file_path, start_line=None, end_line=None)`**: 1 始まり・両端包含（`start_line` / `end_line` で指定した行を含む）の行範囲読み込みに対応します。範囲指定ありまたは上限超過時はヘッダー行（`[<path>: lines <start>-<end> / total <N>]`）を付与し、**行数 1,000 行 / 文字数 50,000 文字**（`MAX_READ_FILE_LINES` / `MAX_READ_FILE_CHARS`）の上限に達した場合は `[省略通知]` と `read_file(file_path=..., start_line=...)` による続き取得案内、および `read_file_tail(file_path=...)` による末尾確認案内を末尾に付与します。範囲指定なしかつ上限内の場合は従来どおり本文のみを返します。旧 `preview_file` ツールは廃止され、`project_read` ツールセットは `read_file`・`read_file_tail`・`read_files_batch`・`syntax_check` の 4 ツール構成です。
* **`read_file_tail(file_path, lines=100)`**: 総行数を事前に調べずにファイル末尾から指定行数（既定 100 行）を読み込む専用ツールです。空ファイル時は空文字列を返し、それ以外は常にヘッダー行（`[<path>: lines <start>-<end> / total <N>]`）を付与します。`lines` が 1 以上の整数でない（`bool` / `0` 以下）場合は `[ERROR]` を返します。上限（`MAX_READ_FILE_LINES` / `MAX_READ_FILE_CHARS`）超過時は `_take_tail_lines_within_chars()` により**末尾側から逆順に優先採用**し（単一長大行も末尾側を残す）、`[省略通知]`（手前行が残る場合は `read_file(file_path=..., end_line=...)` の案内）を付与します。
* **`read_files_batch(file_paths)`**: 複数ファイルを一括して読み込み、`{file_path: content}` の辞書を返します。**1 ファイル 25,000 文字 / バッチ合計 80,000 文字**（`MAX_BATCH_FILE_CHARS` / `MAX_BATCH_TOTAL_CHARS`）の上限を超える場合は行単位で切り詰め、バッチ全体の残枠が尽きたファイルは読み込みをスキップして、それぞれ `[省略通知]` と `read_file(file_path=...)` による続き取得案内を格納します。
* **`syntax_check(target_paths=None)`**: `search_text` / `count_lines` と同一の共通ヘルパー（`_validate_and_resolve_target_paths` / `_iter_target_files`）により、ファイル・ディレクトリの単体／複数／混在指定（省略時は `["."]`、不正パス・除外ディレクトリ・セキュリティ違反は Fail-Fast で `[ERROR]` 返却、解決済みパス基準で重複排除、ディレクトリ内は BFS・ファイル名昇順）に対応した `ast.parse` 静的構文検証ツールです。ディレクトリ走査時は `.py` / `.pyi` のみ、ファイル単体の明示指定時は拡張子を問わず検査します。戻り値はトークン節約型のサマリー辞書（`result`, `checked_files`, `passed_files`, `failed_files`, `errors`）で、正常ファイルは件数のみ集約し、構文エラー・非 UTF-8（`UnicodeDecodeError`）・NUL バイト（`ValueError`）・10 MB 超（`FileTooLarge`）の異常ファイルのみ `errors[rel_path]` に詳細を格納します（他ファイルの検査は継続）。対象 0 件時および上限 `MAX_SYNTAX_CHECK_FILES`（200 件）超過時のみ `notice`（上限超過時は未検査フォルダ内訳と `target_paths` 絞り込み案内）を付与します。
* **`search_text(pattern, target_paths=None, case_sensitive=True)`**: マッチした箇所を 1 始まりの `line_number` 付きで返します。共通ヘルパー（`_validate_and_resolve_target_paths` / `_iter_target_files`）により、ファイル・ディレクトリの単体／複数／混在指定（省略時は `["."]`、空リスト・非リスト・非文字列・存在しないパス・除外ディレクトリ・セキュリティ違反が 1 件でも含まれる場合は Fail-Fast で `[ERROR]` 返却、解決済みパス基準で重複排除、ディレクトリ内は BFS・ファイル名昇順）および `case_sensitive`（`False` で大文字小文字を区別せず検索）に対応します。`target_paths` の要素数上限は設けず、バイナリ／UTF-8 デコード不可ファイルは無言スキップし、マッチ上限 `MAX_SEARCH_RESULTS`（100 件）を超過した場合は未表示フォルダ・ファイル内訳と `target_paths` 絞り込み案内の `notice` 辞書を末尾に付与します。特定拡張子等で絞りたい場合は先に `find_files` で一覧を取得して `target_paths` へ渡します。
* **`search_and_replace_file(file_path, find_text, replace_text)`**: 空の `find_text` は `[ERROR]` で拒否します。ファイル内に完全一致する文字列が複数存在する場合は置換せず、1 始まりの開始行番号一覧（最大 10 件＋残件数）を含む `[ERROR]` を返して一意な `find_text` の再指定を促します。
* **`count_lines(target_paths=None)`**: 旧 `get_file_metadata` の廃止に伴い追加された、ソースコードの規模把握（`wc -l` 相当）専用ツールです。`search_text` と同一の共通ヘルパー（`_validate_and_resolve_target_paths` / `_iter_target_files`）により、ファイル・ディレクトリの単体／複数／混在指定（省略時は `["."]`、不正パス・セキュリティ違反は Fail-Fast で `[ERROR]`、解決済みパス基準で重複排除、ディレクトリ内は BFS・ファイル名昇順）へ統一されています。バイナリ／10 MB 超 `MAX_LINE_COUNT_FILE_BYTES` は直接指定・ディレクトリ走査を問わず `skipped_files` としてスキップし、行数基準は `read_file` と同一の `len(text.splitlines())` で統一します。`target_paths` の要素数上限は設けず、集計上限 `MAX_COUNT_LINES_FILES`（200 件）超過時は `[省略通知]` と未表示フォルダ・ファイル内訳および `target_paths` 絞り込み案内を返します。`project_explore` ツールセットに所属します。

#### 3段階承認モードとサーキットブレーカーの状態遷移
* **承認判定 (`_confirm`)**:
  * `normal`: 全変更ツールで確認プロンプトを表示。
  * `edit`: 通常変更は自動承認、`force_confirm_in_edit=True` が指定された `delete_path` と `run_sandbox_command` のみ確認プロンプトを表示。
  * `trust`: 全変更ツールを自動承認。
* **共有サーキットブレーカー (`CircuitBreaker`) の統合と状態遷移**:
  * `Project.__init__` は外部の統一 `CircuitBreaker` インスタンスを受け取れ（`_rejection_pending` は `self._circuit_breaker.pending` への `@property` 委譲）、`GemioController` 配下では `Project` と拡張ツール（`ToolExecutionGuard`）が同一の `CircuitBreaker` を共有します。
  * `Project.agent_toolsets()` / `DeveloperProject.agent_toolsets()` が返す `Toolset` には `self_managed_guard=True` が設定されており、二重承認を回避しつつ承認拒否時の遮断および `ask_user` 時の解除を双方向に連動させます。
  ```text
  [初期状態: _rejection_pending = False]
       │
       ├── 承認プロンプトでユーザーが 'n' (拒否) を選択
       ▼
  [保留状態: _rejection_pending = True]
       │
       ├── パターン1: AIが説明・相談せず次の変更系ツールやコマンド実行を呼び出す
       │     ➔ `_check_circuit_breaker()` が自動承認判定より前に発火！
       │     ➔ `_rejection_pending = False` に戻し `AgentExecutionAborted` を送出して強制遮断
       │
       ├── パターン2: AIが `ask_user` ツールを呼び出してユーザーに相談する
       │     ➔ `_rejection_pending = False` に解除され、合意に基づく後続の変更操作が可能になる
       │
       └── パターン3: AIがテキスト応答を返してターンが終了する（`on_prompt_end`）または `/clear`
             ➔ `_rejection_pending = False` にリセットされる
  ```

---

### 4.2 `DeveloperProject`（Docker委譲実行・3段階セキュリティ境界・診断プローブ）

#### サンドボックス検証と自動探索 (`_verify_and_setup_sandbox`)
* 開発者モード（`--dev`）はホストOSから対象Dockerコンテナへの `docker exec` 委譲方式のみに一本化されています（`#022` にてコンテナ内直接起動 `in_container` は廃止）。
* `--container` 未指定時は稼働中コンテナの `devcontainer.local_folder` ラベルまたはバインドマウント `Source` パスの一致から対象コンテナを自動探索し、`docker inspect` で安全性を検証します。

#### コンテナセキュリティの3段階境界
| レベル | 判定条件 | 挙動 |
| :--- | :--- | :--- |
| **🚨 起動拒否 (`SandboxSecurityError`)** | コンテナ未稼働、`--privileged`、`/var/run/docker.sock` マウント、`--network host`、ホストルート（`/`, `C:\`）マウント | コンテナ脱獄・ホスト乗っ取りが可能なため起動を即時ブロック |
| **🔴 危険警告 (`danger`)** | コンテナ環境変数（`Config.Env` / `docker exec` プローブ）への機密キー設定、未マスクの機密ファイル・機密ディレクトリ露出 | 起動は許可し、`/sandbox` 診断パネルで赤枠・強い警告と対策コマンドを表示 |
| **🟡 注意案内 (`warning`)** | コンテナの `root` (UID 0) 実行、`.git/`・`.devcontainer/`・`.gemio/`・`.venv/`・`node_modules/` 等のホストとの `rw` 共有 | `/sandbox` 診断パネルで黄色警告と `:ro` / 匿名ボリューム隔離の推奨設定を表示 |

#### 値を保持しない機密環境変数検査と子プロセス管理
* **機密環境変数判定 (`is_sensitive_env_key`) の3ルール**: ①完全一致 `SCRUBBED_ENV_KEYS`（`GEMINI_API_KEY`, `OPENAI_API_KEY`, `GITHUB_TOKEN` 等）、②末尾一致 `SCRUBBED_ENV_SUFFIXES`（`*_API_KEY`, `*_TOKEN`, `*_SECRET` 等）、③**前方一致 `SCRUBBED_ENV_PREFIXES = ("GEMIO_API_KEY_",)`（`#024`）**。③により、`--key-name` / プロファイルの `key_name` で参照する `GEMIO_API_KEY_<NAME>` 形式のカスタム API キー環境変数が、個別列挙なしで `scrub_environment()`（`docker exec` 子プロセスからの除去）と `_detect_container_sensitive_env_keys()`（コンテナ内検出・`/sandbox` 赤枠警告）の双方へ自動適用されます。
* `_sanitize_inspect_info()` は `docker inspect` 直後に `Config.Env` の値を `<redacted>` に置換し、`_probe_container_via_exec()` も `awk` で非空環境変数の**変数名（キー名）のみ**を取り出すため、Gemioのメモリ上にコンテナ側のシークレット平文値が保持されることはありません。
* `run_sandbox_command` 実行時は `scrub_environment()` でホスト環境変数をスクラブした上で、POSIX環境では `start_new_session=True` でプロセスグループを分離して起動し、タイムアウト・Kill・`Ctrl+C` 時には `os.killpg(..., SIGKILL)` で孫プロセスまで確実に終了させます。

---

## 5. `gemio.app`・`gemio.tui`・`gemio.cli` パッケージ詳細仕様

### 5.1 `gemio.app`（UI非依存のアプリケーション制御・コマンド解析層）
`src/gemio/app/` は Textual を一切インポートせず、スラッシュコマンド実行と TUI メニュー・ショートカット操作の双方が共通利用するビジネスロジック層です。
* **`AppConfig` (`config.py`)**: 起動オプションの正規化、パス検証（`AppStartupError`）、プロバイダ判定（`--base-url` 単独指定時は自動 `openai`、OpenAI 時は `--model` 必須）、`--trust`/`--edit` の初期承認モード解決を行います。`#024` で `profile_name` / `key_name` フィールドと `api_key_env` プロパティ（`key_name_to_env_var()` 由来）を追加し、`from_namespace()` に **プロファイル選択ロジック**（`-p`/`--profile` 明示時は該当プロファイル必須、未指定時は `--provider`/`--base-url` 明示がなければ `default_profile` を適用）と **4 層マージ**（CLI 明示引数 > 適用プロファイル > 環境変数フォールバック > 組み込み既定値）、`validate_base_url()` / `normalize_api_key_name()` 検証、`key_name` 指定時の `resolve_api_key_by_name()` による **Fail-Fast 存在検証**（取得値は破棄し保持しない）を実装しています。`ProfileConfigError` / `ValueError` はすべて `AppStartupError` へ変換されます。`#025` で `thinking_level: str = DEFAULT_THINKING_LEVEL` を追加し、`from_namespace()` で **CLI `--thinking` > プロファイル `thinking` > 既定値 `auto`** のマージ後に、確定した `provider` に対して `normalize_thinking_level()` で最終検証します（`--base-url` と `--thinking none` の同時指定は `provider="openai"` として受理、Gemini で `--thinking none` は `AppStartupError`）。`#026` で `profile_sampling: SamplingConfig` / `profile_model_id: str | None` / `model_sampling_entries: tuple[tuple[str, SamplingConfig], ...]` を追加し、`from_namespace()` はカタログを 1 回だけ読み込んでプロファイル選択と `[models."..."]` 取り込みの双方に利用します（`--provider` / `--base-url` 明示時も `[models."..."]` は取り込む）。`resolve_sampling_for_model(model_id)` が **プロファイル > モデル別 > 未指定** のマージを一元化し、プロファイル上書きは `profile_model_id`（起動時の初期解決済みモデル）と一致する場合のみ適用します。`#029` で `mcp_enabled: bool = True` / `mcp_config_path: Path | None = None` / `mcp_servers: tuple[McpServerConfig, ...] = ()` を追加し、`from_namespace()`（テスト用 DI `mcp_config_path` 引数対応）で `--no-mcp` 時は `mcp.toml` を読み込まず無効化、通常時は `load_mcp_config()` を実行して `McpConfigError` を `AppStartupError` へ変換します。
* **`ConnectionProfile` / `ProfileCatalog` / `load_profile_catalog()` / `format_profiles_listing()` (`profiles.py`, `#024`)**: 外部 SDK・UI 非依存の純粋な設定読込・検証モジュールで、`src/gemio/app/__init__.py` から公開されています。標準ライブラリ `tomllib` のみで `~/.gemio/profiles.toml`（`get_default_profiles_path()`）を読み込み、トップレベル許可キー（`default_profile`, `profiles`, `models`）・プロファイル名形式（`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`）・プロファイル内許可キー（`provider`, `base_url`, `model`, `key_name`, `thinking`, `description` ＋サンプリング 7 キー）を厳格検証します。`#025` で `ConnectionProfile.thinking: str | None` を追加し、`thinking` 指定時は実効プロバイダ（`provider` 明示 > `base_url` 有無による自動判定）に対して `normalize_thinking_level()` を適用して不正値・Gemini での `none`/`max` を `ProfileConfigError` として拒否します。平文シークレットキー（`FORBIDDEN_SECRET_FIELDS`）の明示拒否、未知キー検知、シンボリックリンク拒否、1 MiB（`MAX_PROFILES_FILE_BYTES`）超過拒否、`default_profile` 存在検証を備え、違反時は `ProfileConfigError(ValueError)` を送出します。`format_profiles_listing()` は各 `api_key_env` の**設定有無のみ**を表示し、環境変数の値は絶対に読み取り・表示しません。`#025` で `thinking` が設定されている場合は詳細行へ `thinking=<level>` を併記します。`#026` でトップレベル許可キーに `models` を追加し、`ALLOWED_MODEL_FIELDS = SAMPLING_PARAM_FIELDS`・`MAX_MODEL_ID_LENGTH = 256` を定義しました。`ConnectionProfile.sampling: SamplingConfig` と `ProfileCatalog.model_sampling: dict[str, SamplingConfig]` を追加し、`[models."<model_id>"]` に対してテーブル型・モデル ID（前後空白除去後の非空・制御文字禁止・256 文字以内・重複禁止）・平文機密キー拒否・未知キー拒否・7 パラメータの厳格バリデーションを実施します。`format_profiles_listing()` の出力にサンプリングパラメータは表示しません。
* **`SessionSnapshot` (`state.py`)**: UI ヘッダー・WelcomeBanner・モーダルが参照する不変スナップショット（`provider_name`, `base_url` に加え、`#024` で `profile_name` / `key_name` / `api_key_env`、`#025` で `thinking_level: str = DEFAULT_THINKING_LEVEL` を追加）を定義します。
* **添付ステージング・ピッカー用データ型 (`state.py`, `#028`)**: `StagedAttachment`（`attachment_id` / `media` / `local_path`。`local_path` は App/TUI 層の外部プレビュー専用であり Core 層へは `media` のみ渡します）、`AttachmentDirectoryEntry` / `AttachmentDirectoryListing` / `AttachmentFileMetadata` を定義します。`SessionSnapshot` には `staged_attachment_count` / `staged_attachment_bytes` を追加しています。
* **`parse_slash_command` (`commands.py`)**: 入力文字列を型付きコマンド構造体（`ClearCommand`, `ModelCommand`, `ThinkingCommand`, `RewindCommand`, `CompactCommand`, `CopyCommand` 等）または `ChatPromptInput` へ変換します。`ClearCommand(invalid_args: str = "")` はオプションを受け付けず、引数が指定された場合はエラー通知対象とします。`#025` の `ThinkingCommand(level: str | None = None)` は `/thinking` / `/think`（引数あり・なし双方）を解析し、`level=None` は選択 UI 表示を表します。`#028` の `AttachCommand(action: Literal["open", "add", "clear"] = "open", target: str = "")` は `/attach`（ピッカー起動）、`/attach <path>`（前後クォート除去対応・Windows バックスラッシュ非破壊）、`/attach --clear` / `-c`（全解除）を解析します。
* **`SecretStore` & `TrustedProjectToolsStore` (`app/secrets.py`)**:
  * `SecretStore` は環境変数またはオンデマンド・マスク入力で得た拡張ツール用シークレットをメモリ内のみに保持します。
  * `TrustedProjectToolsStore` はプロジェクト固有 `.gemio/tools/*.py` の SHA-256 を `~/.gemio/trusted_project_tools.json` に記録し、`trusted` / `new` / `modified` を判定します。
* **`GemioController` (`controller.py`)**:
  * `self.ai_client: LLMClient` を保持し、キーワード専用 DI 引数 `client_factory`（省略時は `config.provider` に応じて `GenAIClient` または `OpenAICompatClient`）経由で初期化時に単一の `LLMClient` を生成して `ChatAgent`・`ContextCompactor` で共有します。`set_model()` では `resolve_model_name(..., provider=self.config.provider)` によりプロバイダ別解決を行います。また、単一の `CircuitBreaker`・`ToolQuotaManager`・`SecretStore`・`ToolExecutionGuard` で `Project` と拡張ツールを統合制御します。
  * **`key_name` 結線と平文 HTTP 警告 (`#024`)**: `_init_ai_agents()` は `OpenAICompatClient(..., base_url=self.config.base_url, key_name=self.config.key_name, ...)` / `GenAIClient(..., key_name=self.config.key_name, ...)` としてキー識別子を両クライアントへ引き渡します（`client_factory` 利用時の既存シグネチャ互換は維持）。`_warn_on_plaintext_http_with_real_key()` は、`config.base_url` が `http://` かつ `is_loopback_base_url()` が偽、かつ実キー（明示 `api_key` / `key_name` / `OPENAI_API_KEY`）を使用している場合に `startup_warnings` へ注意喚起を追加します（ブロックはせず、キー値は含めない）。`get_snapshot()` は `profile_name` / `key_name` / `api_key_env` を `SessionSnapshot` へ設定します。
  * **思考の深度の保持と 3 ケース整合制御 (`#025`)**: `self.thinking_level: str = normalize_thinking_level(config.thinking_level, provider=config.provider)` を保持し、`ChatAgent(thinking_level=...)` へ引き渡します。
    * **ケース A（起動時）`_validate_initial_thinking_level()`**: `_init_ai_agents()` 完了後、`provider == "gemini"` かつ `thinking_level != "auto"` の場合のみ `supports_thinking(current_model)` を検証し、非対応なら `auto` へリセット＋`chat_agent.set_thinking_level("auto")` 同期＋`startup_warnings` 追加（起動エラーにはしない）。`auto` 時は不要な `models.get()` 同期通信を行いません。
    * **ケース B（対話中）`set_thinking_level(raw_level) -> tuple[str, bool, str | None]`**: 不正値・Gemini での `none`/`max` は `ValueError`。Gemini かつ `auto` 以外かつ非対応モデルの場合は値を `auto` に維持して警告メッセージを返却。適用時は `self.thinking_level` と `chat_agent.set_thinking_level()` を同期し `(確定値, 変更有無, None)` を返します。
    * **ケース C（モデル切替時）`set_model_and_sync_thinking(model_name_or_alias) -> tuple[str, bool]`**: モデル切替後、Gemini かつ `auto` 以外かつ非対応モデルなら `auto` へ自動リセットし `(モデル名, True)` を返却（呼び出し元が警告通知）。既存 `set_model()` はその後方互換ラッパーです。`get_snapshot()` は `thinking_level` を含め、`/clear` 後も設定値を維持します。
  * **サンプリング設定の同期 (`#026`)**: `__init__` で `self.sampling = config.resolve_sampling_for_model(self.current_model)` を初期化して `ChatAgent(..., sampling=self.sampling)` へ渡します。`set_model_and_sync_thinking()`（およびラッパー `set_model()`）はモデル切替後に `self.sampling` を再解決して `chat_agent.set_sampling(self.sampling)` で同期します（別モデル切替時は旧プロファイル上書き解除、初期モデル復帰時は再適用）。`clear_session()`（`/clear`）では `self.sampling` および `chat_agent.sampling` を維持します。
  * **添付管理 (`#028`)**: `stage_attachment_from_path(raw_path)` は `~` 展開・相対パスはプロジェクトルート基準・絶対パスはそのまま解決（プロジェクト外許可）を行い、機密ファイル・機密ディレクトリ（`Project._is_secret_file` / `_is_secret_dir`）を実体解決後パスにも適用してブロックします。`stat().st_size` で 15MB 超を読み込み前に拒否し、`build_media_attachment()` で検証後、履歴＋ステージング合計が 15MB を超える場合は `AttachmentSizeLimitError` を送出します。エラー・警告メッセージにローカル物理パスを含めません。`get_staged_attachments()` / `staged_attachment_bytes` / `unstage_attachment()` / `clear_staged_attachments()` / `get_turn_attachments()` を提供し、ファイルピッカー補助として `is_path_blocked_for_attachment()` / `list_attachment_directory()` / `inspect_attachment_file_metadata()`（先頭 64 KiB のみ読込）を備えます。`run_chat_turn()` はステージングの `media` のみを Core 層へ渡し、正常完了またはツール実行後中断時にステージングをクリアして `turn_id` へ紐づけ、サイズ上限エラー・初回 API エラー中断時はステージングを維持します。`clear_session()`・`rewind_turns()`・`compact_context()` でステージング／ターン添付参照マップを同期整理します。
  * `resolve_pending_project_tool()`, `load_skipped_project_tool()`, `list_toolsets_status()`, `set_toolset_enabled()`, `set_tool_secret()`, `clear_tool_secret()`, `set_tool_quota_override()`, `clear_tool_quota_override()` のツール管理 API を提供します。
  * **MCP 統合 (`#029`)**: `_setup_tools_skills_and_prompts()` 内で、組み込み・外部・プロジェクトローカルツールの後に `_setup_mcp_tools()` を実行します。`mcp_enabled=True` かつ `mcp_servers` が非空の場合、全サーバーの `required_secrets` を `SecretStore.load_from_env()` で先行取り込みした上で `McpManager(..., secret_resolver=self.secret_store.get, session_factory=mcp_session_factory)` を生成し、`connect_all()` の全 `Toolset` を登録します。`configured_enabled=True` かつ `failed` / `disconnected` のサーバーは物理パス秘匿済みの警告文を `startup_warnings` へ追加し、`--dev` モードでは有効な MCP サーバーがある場合にホスト側プロセス実行の注記を追加します。`list_mcp_servers()`（状態辞書一覧）、`reconnect_mcp_server(server_name)`（再接続＋`ToolRegistry` 更新、未初期化時は `ValueError`）、`list_toolsets_status()`（MCP エントリへ `is_mcp` / `mcp_server_name` / `mcp_state` / `mcp_error` / `host_side_process` / `dev_mode` 付加、非 MCP は `is_mcp=False`、`primary_approval` は空 `tools` 時に `default_policy.approval.value` へフォールバック）、`set_toolset_enabled()`（未接続 MCP への `enabled=True` は状態を変更せず `False`）、`close()`（`mcp_manager.close()` を `try/except` で確実に実行）を提供します。
  * `cancel_active_execution()` により `cancel_event.set()` と `project.terminate_active_process()` を同時実行し、**アプリ自体を落とさず進行中ターンと子プロセスのみを安全に停止**します。

---

### 5.2 `gemio.tui`（Textual TUI 4ゾーン画面・モーダル・同期ブリッジ層）
`src/gemio/tui/` は最小 `80×24` 端末・256色環境・特殊フォント非依存を満たす Textual フルスクリーンTUI実装です。
* **4ゾーン構成 (`app.py`, `widgets/`)**:
  1. `StatusHeader`: プロジェクト名、動作モード、承認モード、モデル名、コンテキスト健全性（`Ctx`）をリアルタイム表示（`WelcomeBanner` は `provider_name != "gemini"` 時にプロバイダ名と `BaseURL` も表示）。
     * **思考深度の独立バッジ表示 (`#025`・2026-12-18 改訂)**: `#hdr-model-group`（`Horizontal`, `width: 1fr`）内に、クリック可能な 2 つのバッジを区切り線なしで隣接配置します。`#hdr-model`（`target="model"`）はモデル名のみを表示（`text-overflow: ellipsis` で省略対象）、`#hdr-thinking`（`target="thinking"`）は `auto` 時も含め常に `f"({thinking_level})"` を `width: auto`・省略なしで表示し、クリックで `ThinkingSelectModal` を開けます（明示指定時は `$accent`、`auto` 時は `.badge-thinking-auto` クラスによる `$text-muted` で控えめに区別）。`_apply_snapshot` および `on_resize` がグループの利用可能幅と「モデル名＋思考バッジの必要幅」を比較し、収まる場合は `#hdr-model` を `width: auto` のまま `(level)` と隙間なく隣接表示、収まらない場合（80 列端末・長いモデル名）は `#hdr-model` に `hdr-model-shrink` クラス（`width: 1fr`）を付与して思考バッジの表示領域を確保しつつモデル名側だけを `...` で省略します（従来の `#hdr-model { max-width: 28 }` 上限は撤廃済み。右端 `#hdr-tokens` は `width: auto` のまま押し出されません）。パディングは思考バッジ表示時に `#hdr-model` の右パディングを 0 へ調整し、モデル名と `(level)` の間に半角スペース 1 文字分の隙間を作ります（※ Textual では片側のみの padding ロングハンド指定だと他側面も破棄されるため、完全な `padding` shorthand で定義します）。双方のバッジには `f"{current_model}({thinking_level})"`（`Model:` / `Thinking:` プレフィックス・改行なし、`auto` 時も `(<level>)` 含む）のホバーツールチップが常時設定されます。`HeaderBadgeTarget` に `"thinking"` が追加されており、`GemioApp.on_header_badge_clicked` は `#hdr-thinking` クリック時に `action_select_thinking()` で独立した `ThinkingSelectModal` を開きます（`#hdr-model` クリックは従来通り `action_select_model()` でモデル選択モーダルを開きます）。
     * **`WelcomeBanner` の `Profile` / `KeyEnv` 表示 (`#024`)**: `snap.profile_name` がある場合に `Profile : <name>`、`snap.api_key_env` がある場合に `KeyEnv  : GEMIO_API_KEY_<NAME>` を表示します。**環境変数の「値」は一切表示せず**、未指定項目は行ごと省略されます（既存表示と 100% 互換）。
     * **`WelcomeBanner` の `Thinking` 行 (`#025`)**: `snap.thinking_level` が `auto` 以外のときのみ `Thinking: <level>` 行を `Model` 行の直後に表示します（`auto` 時は行ごと省略）。
  2. `ChatTimeline` & `TurnWidget`:
     * **`UserMessageCard`**: `Static(..., markup=False)` により Markdown・Richマークアップを一切解釈せず、**入力されたプロンプト・記号・インデントを生テキストのまま正確に表示**します。添付がある場合は本文下部に添付バッジ（`[IMG]` / `[PDF]` のプレーンテキスト表記、`Content(...)` 描画）を表示し、本文が空の添付のみターンでも不自然な空白を出しません。バッジクリックで `AttachmentPreviewRequested` を送出し外部プレビューを起動します（`#028`）。
     * **`ActivityGroup`**: ツール呼び出し・リトライ警告・思考テキストを `Collapsible` で折りたたみ集約します。
     * **`AssistantMessageCard`**: Textual `Markdown` ウィジェットでリッチ描画します。
     * **`SummaryCard`** (`/compact` 要約カード): 要約済みターンと保持ターンの境界（保持ターン0件時は末尾）へ破線枠のカードとして挿入されます（スクロール位置非変更＋トースト通知）。初期状態は `Collapsible(collapsed=True)` による折りたたみとし、展開時に Markdown 本文を遅延レンダリングし、`[Copy]` ボタンで全文コピーが可能です。
  3. `ActivityBar` + `PromptComposer`: ASCIIスピナー・経過秒数・`[Esc: ターン中断]` と、改行・折り返し連動の自動高さ伸縮（3〜8行）・`Ctrl+J` 送信・`Enter` 改行・標準 `F7`➔`Backspace` 全消去・`Ctrl+Z`/`Ctrl+Y` Undo/Redoを備えた入力欄。入力欄直上には送信前添付バー **`AttachmentBar`**（0 件時 `display = False`、1 件以上でサマリ・`[IMG]`/`[PDF]`/`[FILE]` チップ・個別解除 `[×]`・全解除 `[クリア]`、`Content(...)` 描画・`MAX_ATTACHMENT_LABEL_CHARS = 64` 省略）を配置し、本文が空でも添付が 1 件以上あれば `Ctrl+J` / `[Send]` で送信を許可します（`#028`）。
  4. `Footer`: キーバインド表示（`^Q`:終了 / `F1`:ヘルプ / `F2`:モデル / `F3`:承認切替 / `F4`:入力欄 / `^L`:再描画）および `GemioCommandProvider`（`Ctrl+P` コマンドパレット）連携。
  5. **リンククリック一元処理 (`links.py`, `screens/link_action.py`)**: タイムラインおよび各モーダル内の `Markdown` はすべて `open_links=False` で構築し、`GemioApp.on_markdown_link_clicked()` で `LinkActionModal`（コピー・ブラウザ起動・`FilePreviewModal`・`app.suspend()` 併用外部エディタ起動）を表示します。
  6. **画面復旧機構 (`action_redraw_screen`)**: `Ctrl+L` / `F8` / `/redraw`（`/refresh`）/ Footer クリック / コマンドパレットから `app.suspend()` 再初期化＋全スクリーン再描画を実行できます。
* **`ThreadModalBridge` (`bridge.py`) と全17種 `ModalScreen` (`screens/`)**:
  * 重い AI 通信・`/sandbox` 診断はすべて `@work(thread=True)` ワーカースレッド上で実行します。
  * ワーカースレッドからの承認要求・`ask_user`・上限確認・未設定シークレット入力・ツールクォータ追加確認時は、`ThreadModalBridge` が `app.call_from_thread` ＋ `threading.Event` でメインスレッドに `ApprovalModal` / `AskUserModal` / `IterationLimitModal` / `SecretInputModal` / `ToolQuotaModal` をプッシュし、メインイベントループを一切ブロックせずにユーザーの応答を返します。
  * `/tools` からは `ToolsModal`（＋ `ToolQuotaEditModal` / `SecretInputModal` / `ProjectToolsTrustModal`）を開き、ツールセット一覧・ON/OFF・シークレット設定・回数上限上書き・スキップツールの後追い読み込みを行えます。
  * **`ToolsModal` の MCP 統合 (`#029`)**: 由来列に `"mcp": "MCP"` を追加し、状態列を MCP 接続状態へ対応（`connected`＋`enabled` ➔ `ON` / `OFF`、`failed` ➔ `ERR`、`disconnected` ➔ `未接続`、`disabled` ➔ `無効`）します。詳細パネルには接続状態・失敗理由（`mcp_error` は物理パス秘匿済み）・未設定シークレット案内・`dev_mode=True` 時の「※ホスト側プロセスとして実行されます（Docker コンテナ隔離対象外）」注記・公開ツール一覧を表示します。操作行 `.tools-actions-row` は `80×24` で溢れないよう 2 段（`.tools-actions-line`）構成とし、`再接続` ボタン（`#btn-tool-reconnect`）を追加します。MCP 選択時かつ `reconnect_mcp_callback` 指定時のみ有効で、未接続 MCP では `#btn-tool-toggle` を無効化します。押下時は `@work(thread=True)` で `reconnect_mcp_callback(server_name)` を実行し、完了後に `self.app.call_from_thread(...)` で通知（成功 / 未設定シークレット / 失敗 / 無効化）と `_reload_table()` を行います（実行中の二重押下防止付き）。`GemioApp.action_show_tools()` は `reconnect_mcp_callback=self.controller.reconnect_mcp_server` を渡します。
* **ファイル添付 UI (`#028`)**:
  * **`AttachModal` (`screens/attach.py`, `tui/__init__.py` から公開)**: `ModalScreen[Path | None]`。初期ディレクトリはプロジェクトルートで、`[↑ 上へ]` / `[Project]` / `[Home]` ナビゲーション、パス直接入力（ディレクトリ移動）・ファイル名絞り込み（`#attach-path-input`）、`OptionList`（`[DIR]` / `[IMG]` / `[PDF]` 表記、機密・除外ディレクトリ非表示）、選択ファイルのメタデータ表示（`inspect_attachment_file_metadata()` 利用）、`[添付]` / `[外部プレビュー]`（`open_local_file_externally()`）/ `[閉じる (Esc)]` を備え、最小 `80×24` で見切れず `Esc` で閉じられます。
  * **`GemioApp` (`app.py`) / `GemioCommandProvider` (`commands_palette.py`) / `HelpModal` (`screens/help.py`)**: `AttachCommand` の `open` / `add` / `clear` を処理し、`action_attach_file()` で `AttachModal` を起動、添付追加・解除・全解除・`AttachmentPreviewRequested` 外部プレビュー・エラー時（`AttachmentSizeLimitError` 含む）通知を行います。コマンドパレットに `Attach: ファイル（画像・PDF）を添付 (/attach)` を登録し、ヘルプに `/attach` の使い方を記載しています。
* **モデル／思考深度モーダル UI (`#025` / `#027`)**:
  * **`ModelSelectModal` (`screens/model.py`, `tui/__init__.py` から公開)**: モデル選択専用の `ModalScreen[str | None]`（確定時はモデル名、キャンセル時は `None`。旧 `ModelSelectResult` は廃止）。コンストラクタ引数は `current_model`, `models: list[ModelInfo] | None = None`, `*, provider_name="gemini"`, `fetch_callback: Callable[[bool], list[ModelInfo]] | None = None`, `auto_fetch=False`。入力欄 `#model-custom-input` を初期フォーカスに配置し、`textual.fuzzy.Matcher` によるリアルタイムファジー検索（対象は `model_id` / `description` / `display_name`、スコア降順・同スコアは元順序維持、`model_id` の一致箇所ハイライト）、表示件数上限 `MAX_DISPLAYED_MODELS = 100`、画面高のみで決まる固定ダイアログ高さ（`max(16, min(int(screen_height * 0.85), 32))`）を備えます。入力欄フォーカス時の `↑` / `↓` は候補ハイライトを移動してモデル名を入力欄へ反映し（内部フラグで再絞り込みを抑止）、入力欄 `Enter` は現在の入力文字列を確定、`Tab` は標準フォーカス移動で一覧へ移り `Enter` またはクリックで項目を確定します。`[一覧更新]`（`fetch_callback` 指定時のみ表示）・`[適用]`・`[キャンセル (Esc)]` ボタン、`Esc` でのキャンセル、未検索時のプロバイダ別並び順（Gemini＝`sort_model_catalog` の新バージョン優先 / OpenAI 互換＝`model_id` 昇順）、使用中モデルのハイライト・自動スクロール、取得失敗・0 件一致・上限超過のステータス案内を実装します。`R` キー（一覧更新）および数字キー `1-9`（モデル選択）のショートカットは廃止され、入力欄への通常文字として扱われます。
  * **`ThinkingSelectModal` (`screens/thinking.py`, `tui/__init__.py` から公開)**: 思考深度専用の独立 `ModalScreen[str | None]`（確定時は深度文字列、キャンセル時は `None`）。コンストラクタ引数は `current_model`, `current_thinking=DEFAULT_THINKING_LEVEL`, `provider_name="gemini"`。初期値は `normalize_thinking_level()` でプロバイダ別に正規化（不正値・非対応値は `auto` へ退避）。`get_supported_thinking_levels(provider_name)` に従い Gemini は 6 種 / OpenAI 互換は 8 種のプリセットボタン（`#thinking-preset-row`、選択中は `variant="primary"`・初期フォーカス）を表示し、`←` / `→` でフォーカス循環移動、クリックまたは `Enter` で一時選択、`[適用]`（`#btn-apply`）で確定、`Esc` / `[キャンセル (Esc)]` でキャンセルします。注記「※ 非対応の値を指定するとAPIエラーとなり処理が中断されます」を常時表示します。
  * **`GemioApp` (`app.py`)**: `action_select_model()` は `ModelSelectModal` を開き、`_on_model_selected(model_id)` で `set_model_and_sync_thinking()`（`auto` リセット時は警告通知）を呼び出します。`action_select_thinking()` は `ThinkingSelectModal` を開き、`_on_thinking_selected(level)` で `_apply_thinking_level()` を呼び出します。`ThinkingCommand` は `level` ありなら `_apply_thinking_level()`（`ValueError` はエラー通知、警告は `severity="warning"`、変更時は成功通知）、`level=None` なら `action_select_thinking()` を実行します。`#hdr-thinking` クリックも `action_select_thinking()` へ接続されています。
  * **`GemioCommandProvider` (`commands_palette.py`)**: 個別モデル切替項目（`Model Switch: <id>`）は OpenAI 互換・Gemini 双方で削除し、モデル切替は `Model: AIモデルを選択して切り替え (/model)` に一本化しています。`Thinking: 思考の深度を設定 (/thinking)` のコールバックは `app.action_select_thinking`、現在プロバイダで選択可能な `Thinking Level: <level>`（即時切替）は従来通り維持しています。
  * **`HelpModal` (`screens/help.py`)**: `_COMMANDS_MD` に `/model [名前]` のファジー検索・入力欄操作と、`/thinking [深度]`（`/think`）の独立モーダル仕様を反映しています。

---

### 5.3 `gemio.cli`（プリフライト検証 & ブートストラップ層）
* `src/gemio/cli/main.py` は引数解析（`parse_args`）、TTY接続検査（`check_tty_available`）、ディレクトリ・サンドボックス事前検証（`create_controller_from_args`）を行い、通過後に `GemioApp(controller).run()` を起動して終了コードを返します。
* **`#024` で追加したオプションと分岐**:
  * `parse_args()` に `--key-name NAME`、`--profile` / `-p NAME`、`--list-profiles`（`store_true`）を追加。
  * `run_cli(argv=None, *, user_home_dir=None)` は `args.list_profiles` が真の場合、**`check_tty_available()` より前に** `_run_list_profiles()` を実行して `load_profile_catalog()` ＋ `format_profiles_listing()` の結果を stdout へ出力し `0` を返します（`ProfileConfigError` 時は stderr 出力で `1`）。これにより非 TTY 環境（CI・パイプ実行）でも一覧表示が可能です。
  * `except ValueError` の Gemini API キー未設定案内は、`--key-name` / `--profile` 経由の失敗時に誤案内しないよう条件を分岐しています。
* **`#025` で追加したオプション**:
  * `parse_args()` に `--thinking LEVEL`（`metavar="LEVEL"`, `default=None`）を追加。未指定時はプロファイル `thinking` → 既定値 `auto` の順で解決され、不正値・Gemini での `none`/`max` は `AppStartupError` を経て終了コード `1` となります。
* **`#029` で追加したオプション**:
  * `parse_args()` に `--no-mcp`（`action="store_true"`: `~/.gemio/mcp.toml` の読み込みおよび MCP サーバー接続を無効化）と `--mcp-config PATH`（`metavar="PATH"`, `default=None`: 使用する MCP 設定ファイル TOML を明示指定）を追加。`AppConfig.from_namespace()` は `--no-mcp` 時に壊れた `mcp.toml` があっても読み込みを完全スキップし、`--mcp-config` の空白のみ・未存在・不正 TOML・スキーマ違反は `McpConfigError` ➔ `AppStartupError` として `run_cli()` の既存ハンドリングにより終了コード `1` ＋ stderr 出力となります。

---

## 6. 主要処理のシーケンス・データフロー

### 6.1 起動・プリフライト検証・オンボーディングチェーン
1. `main()` ➔ `run_cli()` ➔ `parse_args()` でCLI引数を解析。`--list-profiles` 指定時は TTY チェック前に `load_profile_catalog()` ＋ `format_profiles_listing()` を出力して終了（`#024`）。
2. `check_tty_available()` で対話型TTYであることを確認し、`AppConfig.from_namespace()` でパス存在を検証。あわせて `~/.gemio/profiles.toml` の読込・プロファイル選択（`-p` 明示 / `default_profile`）と 4 層マージ、`key_name` の Fail-Fast 存在検証を実施（`#024`）。
3. `GemioController(config)` を生成（`--dev` 時は `DeveloperProject` の脱獄構成チェックを実行し、違反時は TUI 起動前に `SandboxSecurityError` を標準エラー出力へ出して終了コード `1` で終了）。
4. `GemioApp(controller).run()` を開始し、`on_mount` のオンボーディングチェーンを実行：
   * `--trust` 指定時は `TrustConsentModal` で同意確認（拒否時は `--edit` または `normal` へフォールバック）。
   * `has_pending_project_tools` なら `ProjectToolsTrustModal` で `.gemio/tools/*.py` ごとに TOFU 信頼確認を実施。
   * `--dev` 指定時はワーカーでサンドボックス診断を実行し、`danger` 警告があれば自動で `SandboxStatusModal` を開いて通知。

---

### 6.2 通常対話・Worker実行・モーダル承認・ターン中断フロー
```text
PromptSubmitted ➔ GemioApp._start_chat_worker()
  ├─ 1. メインスレッドに TurnWidget(UserMessageCard: 生テキスト) を即時マウント
  └─ 2. @work(thread=True): controller.run_chat_turn(prompt)
        ├─ cancel_event 生成 & ターンログコールバック保持
        ├─ ChatAgent.process_prompt(..., cancel_event=cancel_event)
        │    ├─ ツール呼び出しログは call_from_thread で ActivityGroup (折りたたみ) へ追記
        │    ├─ 変更承認 / ask_user 発生時:
        │    │    └─ ThreadModalBridge がメインスレッドへ ApprovalModal / AskUserModal を push し Event.wait()
        │    └─ 実行中に Esc が押された場合:
        │         └─ cancel_active_execution() が子プロセスを即時中断し、未実行call補完後に aborted=True で終了
        └─ 完了時: AssistantMessageCard (Markdown) と StatusHeader を更新し入力待ちへ復帰
```

---

## 7. Pythonライブラリとしての公開APIリファレンス

### 7.1 `gemio` トップレベル公開シンボル一覧
`src/gemio/__init__.py` は、`tui` や `cli` をインポートせず、外部のPythonアプリケーションや自動化スクリプトから軽量にインポートできるよう設計されています。

* **パッケージメタ情報**: `__version__` (`"0.5.0"`)
* **アプリケーション制御 (`app`)**: `AppConfig`, `AppStartupError`, `GemioController`, `InteractionHandler`, `SessionSnapshot`, `SecretStore`, `TrustedProjectToolsStore`, `TrustStatus`, `ToolsCommand`, `ThinkingCommand`, `AttachCommand`, `StagedAttachment`, `AttachmentDirectoryEntry`, `AttachmentDirectoryListing`, `AttachmentFileMetadata`, `get_default_trust_store_path`, `parse_slash_command`, `validate_project_dir`, `APP_DEFAULT_MAX_ITERATIONS`
* **エージェント・中立型・通信**: `LLMClient`, `GenAIClient`, `OpenAICompatClient`, `TokenUsageTracker`, `MessageRole`, `ToolCall`, `ToolResult`, `ChatMessage`, `MediaAttachment`, `GenerationConfig`, `TokenUsage`, `LLMResponse`, `ChatAgent`, `ChatTurnResult`
* **メディア添付 (`#028`、`gemio` / `gemio.core` から公開)**: `MediaAttachment`, `MAX_SINGLE_ATTACHMENT_BYTES`, `MAX_REQUEST_ATTACHMENTS_BYTES`, `SUPPORTED_MEDIA_EXTENSIONS`, `SUPPORTED_MEDIA_MIME_TYPES`, `detect_media_mime_type`, `extract_image_dimensions`, `is_animated_gif`, `build_media_attachment`, `AttachmentSizeLimitError`（`format_byte_size` は `gemio.core.media` の補助関数）
* **コンテキスト & セッション・共通ユーティリティ**: `ChatSession`, `ChatHistory`, `ChatTurn`, `ContextCompactor`, `CompactionResult`, `compute_sha256`, `DIAGNOSIS_CAUTION_CHARS`, `DIAGNOSIS_WARNING_CHARS`, `SizeLevel`, `InputTextDiagnosis`, `diagnose_user_pasted_text`, `sanitize_pasted_text`
* **プロンプト & モデル設定**: `SystemPromptComposer`, `DEFAULT_SYSTEM_INSTRUCTION`, `DEFAULT_COMPACTION_INSTRUCTION`, `PROJECT_SYSTEM_INSTRUCTION`, `DEVELOPER_PROJECT_INSTRUCTION`, `ProviderName`, `VALID_PROVIDERS`, `DEFAULT_AI_MODEL_NAME`, `MIN_SUPPORTED_GEMINI_MAJOR`, `EXCLUDED_MODEL_KEYWORDS`, `MODEL_PRESETS`, `MODEL_ALIASES`, `ModelInfo`, `extract_model_version`, `normalize_model_id`, `resolve_model_name`, `is_text_generation_model`, `is_thinking_supported`, `model_info_from_sdk`, `get_fallback_model_catalog`, `sort_model_catalog`, `AgentLogCategory`
* **思考の深度（Thinking Depth）プリセット (`#025`、`gemio` / `gemio.core` から公開)**: `DEFAULT_THINKING_LEVEL`, `VALID_THINKING_LEVELS`, `GEMINI_THINKING_LEVELS`, `OPENAI_THINKING_LEVELS`, `get_supported_thinking_levels`, `normalize_thinking_level`（`GenerationConfig.thinking_level` は中立型のフィールドとして提供）
  * ※ TUI 層の `ModelSelectModal` / `ThinkingSelectModal` は `gemio.tui` からの公開 API です（トップレベル `gemio` の `__all__` には含めません）。
* **推論サンプリングパラメータ (`#026`、`gemio` / `gemio.core` / `gemio.app` から公開)**:
  * `gemio` / `gemio.core`: `SAMPLING_PARAM_FIELDS`, `SamplingConfig`（`gemio.core` は `validate_sampling_values` も公開）
  * `gemio.app`: `ALLOWED_MODEL_FIELDS`, `MAX_MODEL_ID_LENGTH`（既存の `ALLOWED_PROFILE_FIELDS`, `ALLOWED_TOP_LEVEL_FIELDS`, `ConnectionProfile`, `ProfileCatalog` 等と併せて公開）
* **Skills & ツール基盤・ガバナンス**: `SkillLoader`, `SkillManager`, `SkillSpec`, `get_user_skills_dir`, `parse_skill_markdown`, `ApprovalRequirement`, `ToolPolicy`, `format_tool_approval_description`, `summarize_arg_value`, `ToolRuntimeContext`, `bind_tool_context`, `get_current_tool_context`, `reset_tool_context`, `CircuitBreaker`, `ToolQuotaManager`, `ToolExecutionGuard`, `apply_output_governance`, `truncate_tool_output`, `wrap_untrusted_external_output`, `TrustOrigin`, `ToolRegistry`, `Toolset`, `ToolSpec`, `ToolProvider`, `StaticToolProvider`, `DynamicToolsetProvider`, `get_builtin_toolset`, `ProjectToolCandidate`, `get_user_tools_dir`, `scan_project_tool_candidates`, `load_tool_candidate`, `load_user_toolsets`, `load_project_toolsets`, `agent_tools`, `get_current_datetime`
* **プロジェクト & セキュリティ**: `Project`, `DeveloperProject`, `APPROVAL_MODE_NORMAL`, `APPROVAL_MODE_EDIT`, `APPROVAL_MODE_TRUST`, `VALID_APPROVAL_MODES`, `AgentExecutionAborted`, `SandboxSecurityError`, `scrub_environment`, `is_sensitive_env_key`, `truncate_command_output`, `summarize_text_for_display`
* **キー識別子・接続先プロファイル (`#024`、`gemio.core` / `gemio.app` から公開)**:
  * `gemio.core`: `GEMIO_API_KEY_PREFIX`, `API_KEY_NAME_PATTERN`, `normalize_api_key_name`, `key_name_to_env_var`, `resolve_api_key_by_name`, `validate_base_url`, `is_loopback_base_url`
  * `gemio.app`: `ConnectionProfile`, `ProfileCatalog`, `ProfileConfigError`, `load_profile_catalog`, `format_profiles_listing`, `get_default_profiles_path`, `PROFILES_FILENAME`, `PROFILE_NAME_PATTERN`, `MAX_PROFILES_FILE_BYTES`, `ALLOWED_PROFILE_FIELDS`, `ALLOWED_TOP_LEVEL_FIELDS`, `FORBIDDEN_SECRET_FIELDS`
  * ※ トップレベル `gemio` の `__all__` には含めず、`gemio.core` / `gemio.app` の公開 API として提供します（トップレベル軽量公開の方針を維持）。
* **MCP 設定ローダー (`#029`、`gemio.app` から公開)**:
  * `gemio.app`: `MCP_CONFIG_FILENAME`, `MAX_MCP_CONFIG_FILE_BYTES`, `McpConfigCatalog`, `McpConfigError`, `get_default_mcp_config_path`, `load_mcp_config`
  * `gemio.core.mcp`: `McpServerConfig`, `McpServerStatus`, `McpServerState`, `McpToolDescriptor`, `McpToolCallResult`, `McpSessionClient`, `McpManager`, `MISSING_SECRETS_ERROR_MESSAGE`, `MAX_MCP_TOOL_NAME_LENGTH`, `REDACTED_PATH_PLACEHOLDER`, `normalize_mcp_tool_name`, `make_mcp_toolset_name`, `build_sanitized_subprocess_env`, `format_mcp_tool_call_result`, `redact_mcp_error_text` 等の中立 API（`mcp` SDK 非依存）

---

### 7.2 ライブラリ組み込み最小サンプルコード

CLIを介さず、独自のPythonプログラムからGemioの安全なファイル操作ガードレールと `ChatAgent` を呼び出す最小構成例です。

```python
from gemio import (
    APPROVAL_MODE_EDIT,
    ChatAgent,
    ChatSession,
    GenAIClient,
    Project,
    StaticToolProvider,
    SystemPromptComposer,
    ToolRegistry,
    get_builtin_toolset,
)

# 1. プロジェクト初期化（コールバックで独自の承認UIやログ処理を注入可能）
project = Project(
    project_path="./target_workspace",
    approval_mode=APPROVAL_MODE_EDIT,
    approval_callback=lambda desc: "y",  # 削除確認時のハンドラ
    ask_user_callback=lambda q, opts, ctx: "方針Aで進めてください",
)

# 2. ツールレジストリとプロンプト合成器の構築
registry = ToolRegistry()
for ts in project.agent_toolsets():
    registry.register_toolset(ts)
registry.register_toolset(get_builtin_toolset())

provider = StaticToolProvider(registry=registry)
composer = SystemPromptComposer(
    tool_provider=provider,
    extra_sections=[project.get_system_instruction()],
)

# 3. クライアント・セッション・エージェントの生成と実行
client = GenAIClient(model_name="flash")
session = ChatSession()
agent = ChatAgent(
    client=client,
    session=session,
    tool_provider=provider,
    prompt_composer=composer,
    on_prompt_start=project.on_prompt_start,
    on_prompt_end=project.on_prompt_end,
)

try:
    result = agent.process_prompt(
        "プロジェクトの構成を確認し、概要をまとめてください。",
        on_log_append=lambda msg, category="assistant": print(f"[{category}] {msg}"),
    )
    print("最終回答:", result.response_text)
    print("トークン統計:", agent.get_token_usage())
finally:
    client.close()
```

---

## 8. 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-11-14 | AI Agent | 運用中 | 初版作成。3層レイヤー構造、全モジュール責務マップ、`core` / `project` / `cli` の詳細仕様、CLI接続状態マトリクス、主要シーケンス、公開ライブラリAPIを体系化。 |
| 2026-11-16 | AI Agent | 運用中 | システムインストラクションの3層責務分離（`project/prompts.py`, `cli/prompts.py` の新設、`Project.get_system_instruction()` の導入、`core` からの `dev_mode` 廃止）および `__version__`（`v0.1.1`）公開APIを反映。 |
| 2026-11-17 | AI Agent | 運用中 | Textual TUI 一本化・4層パッケージ再編（`#014` / `v0.2.0`）に伴い、4層単方向依存（`cli` ➔ `tui` ➔ `app` ➔ `project` ➔ `core`）、`GemioController`、`GemioApp` / `ThreadModalBridge` / 9種モーダル、安全なターン中断、および公開APIを更新。 |
| 2026-11-21 | AI Agent | 運用中 | 動的モデルカタログ・スペックキャッシュと Thinking 自動統合（`#015`：`ModelInfo`、`GenAIClient.list_available_models` / `supports_thinking`、`AgentLogCategory.THOUGHT`、`ModelSelectModal` 動的更新）およびクロスプラットフォーム向けキーバインド刷新（`Ctrl+J`送信・`F4`入力欄移動・`Ctrl+Y` Redo維持）を反映。 |
| 2026-11-22 | AI Agent | 運用中 | 動的モデル抽出条件の厳密化（`gemini-3` 以上＋7除外語部分一致除外）、ソート仕様変更（動的優先➔新バージョン順・同一バージョン順序維持）、デフォルトモデル `gemini-4-neon` および `carbon`/`hydrogen` 追加、ならびに `ModelSelectModal` のワイド化・余白解消を反映。 |
| 2026-11-23 | AI Agent | 運用中 | 作業エージェント連携型Web検索と検索スイッチ（`#016` / `v0.3.0`：`SearchAgent` ステートレス化、`web_search` ツールのプリフライト検査＋全モード全文常時確認、`Toolset.enabled`、`+WEB`/`-WEB` ヘッダーバッジ、および `/search` 単発検索＋任意資料追加）を反映。 |
| 2026-11-24 | AI Agent | 運用中 | Google Search Grounding 廃止と人間介在型 Web 検索支援（`#017`：`request_user_search`、`UserSearchModal`、入力テキスト診断 `diagnose_user_pasted_text`、`/web`・`/materials`・`MaterialsModal`、同ターン資料即反映フロー）を反映。 |
| 2026-11-24 | AI Agent | 運用中 | Web検索・Web検索支援機能の全面廃止（`#018`：`core/search.py` 廃止と入力テキスト診断の `core/context/materials.py` 統合、`UserSearchModal`/`+WEB`/`-WEB`/`/web` 撤去、`/materials` 手動専用化、公開API整理）を反映。 |
| 2026-11-25 | AI Agent | 運用中 | Tools ガバナンス基盤強化・外部拡張基盤（`#019`：`ToolPolicy`, `ToolRuntimeContext`, `CircuitBreaker`, `ToolQuotaManager`, `ToolExecutionGuard`, `~/.gemio/` グローバルロード, TOFU 検証 `TrustedProjectToolsStore`, `SecretStore`, `/tools` コマンド & `ToolsModal` 等全15種モーダル構成）を反映。 |
| 2026-11-28 | AI Agent | 運用中 | `#020` 実装に伴い、`app/prompts.py`（`APP_MATERIALS_GUIDANCE_INSTRUCTION`）の撤去、`examples/tools/` リファレンス構成、および全12テストモジュール構成を反映。 |
| 2026-11-29 | AI Agent | 運用中 | マイナーバージョン更新（`v0.4.0`）に伴い、公開パッケージメタ情報（`__version__`）を `"0.4.0"` に同期。 |
| 2026-11-30 | AI Agent | 運用中 | Markdown リンク操作（`links.py`, `LinkActionModal`, `FilePreviewModal`）および画面復旧（`RedrawCommand`, `Ctrl+L`/`F8`/`/redraw`）を反映。 |
| 2026-11-30 | AI Agent | 運用中 | `/compact` 実行時の `SummaryCard`（初期折りたたみ・展開時遅延Markdown描画・要約/保持ターン境界挿入・スクロール維持）仕様を反映。 |
| 2026-12-05 | AI Agent | 運用中 | `#021` 完了（`v0.4.1`）に伴い、中立型 `core/llm_types.py`・`core/llm_client.py`（`LLMClient`, `TokenUsageTracker`）、`core/client.py` への `google.genai` 1ファイル局所化・`generate()` 一本化、`GemioController` の `client_factory` DI、AST境界ガードテスト（全15テストモジュール）、および公開API・`__version__` を同期。 |
| 2026-12-07 | AI Agent | 運用中 | `#022`（`in_container` モード廃止・`docker exec` 委譲一本化）に伴い、`DeveloperProject`・`GemioController`（即初期化化）・`ApiKeyModal` 撤去・全16種 `ModalScreen`・起動オンボーディングフローを同期更新。 |
| 2026-12-09 | AI Agent | 運用中 | `#023` 完了（`v0.5.0`）に伴い、`OpenAICompatClient` (`core/openai_client.py`)、`core/tools/schema.py`、`ToolCall.parse_error` 再試行、プロバイダ別 `resolve_model_name()`、CLI/App/TUI 結線、公開API・`__version__ = "0.5.0"`、および全17テストモジュール構成を同期。 |
| 2026-12-11 | AI Agent | 運用中 | `#024` 完了に伴い、`core/llm_client.py` のキー識別子・URL 検証ヘルパー群（`GEMIO_API_KEY_PREFIX`, `API_KEY_NAME_PATTERN`, `normalize_api_key_name`, `key_name_to_env_var`, `resolve_api_key_by_name`, `validate_base_url`, `is_loopback_base_url`）、両クライアントの `key_name` 対応・`api_key_env` プロパティ、`project/developer.py` の `SCRUBBED_ENV_PREFIXES`、`app/profiles.py`（`ConnectionProfile` / `ProfileCatalog` / `load_profile_catalog` / `format_profiles_listing`）、`AppConfig` のプロファイル選択・4 層マージ、`GemioController` の `key_name` 結線・平文 HTTP 警告、`SessionSnapshot` の 3 フィールド、CLI の `--key-name` / `-p` / `--list-profiles`、`WelcomeBanner` の `Profile` / `KeyEnv` 表示、および全18テストモジュール構成を同期。 |
| 2026-12-14 | AI Agent | 運用中 | `#025` 完了に伴い、`core/models.py` の思考深度プリセット（`DEFAULT_THINKING_LEVEL`, `VALID_THINKING_LEVELS`, `GEMINI_THINKING_LEVELS`, `OPENAI_THINKING_LEVELS`, `get_supported_thinking_levels`, `normalize_thinking_level`）、`GenerationConfig.thinking_level`、`GenAIClient._to_genai_config()` の `ThinkingConfig` 変換・境界チェック・明示指定時の 400 非フォールバック、`OpenAICompatClient._to_openai_kwargs()` の `reasoning_effort` 変換、`ChatAgent.thinking_level` / `set_thinking_level()`、`ContextCompactor` の `thinking_level="auto"` 固定、`app/profiles.py` の `thinking` キー、`AppConfig.thinking_level` とマージ、`ThinkingCommand`、`SessionSnapshot.thinking_level`、`GemioController` の 3 ケース整合制御（`_validate_initial_thinking_level` / `set_thinking_level` / `set_model_and_sync_thinking`）、`StatusHeader` の `model (level)` 併記と `#hdr-model` 幅制御、`WelcomeBanner` の `Thinking` 行、`ModelSelectModal` / `ModelSelectResult`、`GemioApp` / `GemioCommandProvider` / `HelpModal`、CLI `--thinking`、および公開シンボル一覧を同期。 |
| 2026-12-17 | AI Agent | 運用中 | `#026` 完了に伴い、`core/llm_types.py` の `SAMPLING_PARAM_FIELDS` / `SamplingConfig` / `validate_sampling_values` と `GenerationConfig` の 7 項目拡張（既定 `None`）、`GenAIClient._to_genai_config()` / `OpenAICompatClient._to_openai_kwargs()` の 7 パラメータ変換（`max_tokens`・`extra_body={"top_k": ...}`）、`ChatAgent.sampling` / `set_sampling()` と `temperature=0.0` 撤廃、`ContextCompactor` の `COMPACTION_TEMPERATURE = 0.2` 固定、`app/profiles.py` の `ALLOWED_MODEL_FIELDS` / `MAX_MODEL_ID_LENGTH` / `ConnectionProfile.sampling` / `ProfileCatalog.model_sampling` / `[models."..."]` 厳格検証、`AppConfig` の `profile_sampling` / `profile_model_id` / `model_sampling_entries` / `resolve_sampling_for_model()`、`GemioController` の起動時適用・モデル切替時同期・`clear_session()` 維持、および公開エクスポート（`gemio`, `gemio.core`, `gemio.core.context`, `gemio.app`）を同期。 |
| 2026-12-17 | AI Agent | 運用中 | `/compact` 要約圧縮の固定温度廃止（`#026` 拡張改訂）に伴い、`ContextCompactor` の `COMPACTION_TEMPERATURE` 定数およびその公開エクスポート（`gemio`, `gemio.core`, `gemio.core.context` から削除）を反映し、ディレクトリツリー注記・モジュール責務一覧表・要約圧縮の重要仕様要点・公開シンボル一覧を「サンプリング系 7 項目すべて未指定（`None`）」仕様へ同期。 |
| 2026-12-18 | AI Agent | 運用中 | ツール呼び出し引数の事前検証・実行時フォールバック捕捉に伴い、`core/tools/registry.py` の `validate_tool_call_arguments()` / `describe_callable_signature()` / `format_tool_execution_error()` 追加（`ToolProvider.execute()` でのガードパイプライン前バインド検証・承認/クォータ非消費・物理パス秘匿整形、メタツール含む一貫適用）、`core/tools/context.py` の `dispatch_tool_log()` 公共化、`ChatAgent._execute_agent_loop()` の汎用例外フォールバック節（`AgentExecutionAborted` は再送出維持）を反映し、§3.3 ロール整合性保護項目6・§3.4 ToolProvider仕様・責務一覧表を同期。 |
| 2026-12-18 | AI Agent | 運用中 | `#025` の `StatusHeader` 表示方法改善に伴い、5.2 節の思考深度表記を `#hdr-model` / `#hdr-thinking` の独立隣接バッジ仕様（`#hdr-model-group` の `width: 1fr`・自動伸縮切り替え（`hdr-model-shrink` クラス）・`f"{model}({level})"` ツールチップ・半角スペース 1 文字分のパディング調整）へ同期。`HeaderBadgeTarget` への `"thinking"` 追加と `GemioApp.on_header_badge_clicked` の思考深度フォーカス分岐、`messages.py` の責務注記、モジュール責務一覧表の `StatusHeader` 記述を更新。 |
| 2026-12-19 | AI Agent | 運用中 | `requirements.txt` 廃止・`pyproject.toml` への依存管理統一に伴い、ディレクトリツリーを同期。 |
| 2026-12-20 | AI Agent | 運用中 | `#027`（OpenAI 互換 動的モデル一覧取得 ＆ モデル／思考深度モーダル刷新）完了に伴い、`OpenAICompatClient` の `GET /models` 動的取得・キャッシュ・独自拡張フィールド安全取得・フォールバック・`get_model_info(force_refresh=True)` 仕様、`ModelSelectModal` の刷新（ファジー検索・入力欄主導操作・固定高さ・表示上限 100 件・`[一覧更新]`・`str \| None` 返却）、独立 `ThinkingSelectModal` 追加、`ModelSelectResult` 廃止、`#hdr-thinking` クリック／`/thinking`（引数なし）の `action_select_thinking()` 接続、コマンドパレット個別モデル項目廃止、`tui/screens/` 全17種 ModalScreen 構成、および公開 TUI API を同期。 |
| 2026-12-21 | AI Agent | 運用中 | 作業前提資料機能（`MaterialStore` / `/materials` / `MaterialsModal` / `/clear --all`）の廃止に伴い、`compute_sha256`・`diagnose_user_pasted_text`・`sanitize_pasted_text` 等を `core/utils.py` へ移設し、全16種 `ModalScreen` 構成・`ClearCommand` 引数エラー仕様・公開API一覧を同期。 |
| 2026-12-23 | AI Agent | 運用中 | ツール仕様改修に伴い、`core/tools/builtin.py` の `get_current_datetime` 統合をツリー・責務一覧表・公開APIへ反映し、`Project` の `read_file` 範囲読み込み・上限保護（1,000 行 / 50,000 文字）、`preview_file` 廃止、`read_files_batch` 上限保護（1 ファイル 25,000 文字 / 合計 80,000 文字）、`syntax_check(file_path)` 引数名統一、`search_text` の `file_pattern` / `case_sensitive` 対応、`search_and_replace_file` の空 `find_text` ガード・複数一致行番号通知、`get_file_metadata` の `line_count` 追加を §4.1 に追記。 |
| 2026-12-25 | AI Agent | 運用中 | `#028`（マルチモーダル入力機能（画像・PDF 添付））完了に伴い、ディレクトリツリー・責務一覧表へ `core/media.py`・`tui/screens/attach.py`・`tests/test_core_media.py`・`tests/helpers/media_fixtures.py` を追加。Core 層節へ `MediaAttachment`・`AttachmentSizeLimitError`・`core/media.py`（マジックバイト/解像度/アニメーション GIF 判定/`format_byte_size`）・両クライアントの添付変換・`ChatHistory`/`ContextCompactor` の添付保持・注記化・解放・`ChatAgent` の 15MB 送信前ガード・アニメーション GIF 警告・初回 API エラー時のバイナリ除去を反映。App 層節へ `StagedAttachment`・`AttachmentDirectoryEntry`/`AttachmentDirectoryListing`/`AttachmentFileMetadata`・`AttachCommand`・`GemioController` の添付管理（機密ブロック・`local_path` 隔離・ライフサイクル同期・ピッカー補助 API）を反映。TUI 層節へ `AttachmentBar`・`AttachModal`・`UserMessageCard` 添付バッジ・コマンドパレット/ヘルプ連携・全17種 `ModalScreen` を反映。公開 API リファレンス（§7.1）を `src/gemio/__init__.py` と同期。 |
| 2026-12-29 | AI Agent | 運用中 | 末尾読み込み専用ツール `Project.read_file_tail(file_path, lines=100)` および `_take_tail_lines_within_chars()` の追加、`read_file` 省略通知への誘導追記、`project_read` 4 ツール構成化を §4.1 に反映。 |
| 2026-12-30 | AI Agent | 運用中 | `Project.get_file_metadata` を廃止し、代替の行数集計ツール `Project.count_lines(file_paths=None, target_dir=".", file_pattern=None)`（`_matches_file_pattern` / `_count_single_file_lines` / `MAX_COUNT_LINES_FILES` / `MAX_LINE_COUNT_FILE_BYTES`）の追加および `project_explore` 更新を §4.1 に反映。 |
| 2026-12-30 | AI Agent | 運用中 | `Project.search_text` / `Project.count_lines` の対象指定を統合パスリスト `target_paths: list[str] | None = None` へ統一（`target_dir` / `file_pattern` / `file_paths` / `_matches_file_pattern` を廃止し、共通ヘルパー `_validate_and_resolve_target_paths` / `_iter_target_files` による Fail-Fast 事前検証・重複排除・BFS 走査へ統合）。 |
| 2026-12-30 | AI Agent | 運用中 | `project_write` ツールセットに既存ファイル末尾への追記専用ツール `Project.append_file(file_path, content, ensure_newline=True)` を追加し、`DEVELOPER_PROJECT_INSTRUCTION` の専用ツール優先ルール追記とともに §4.1 へ反映。 |
| 2026-12-30 | AI Agent | 運用中 | `Project.syntax_check` を `target_paths: list[str] | None = None` 統一型へ刷新（`_validate_and_resolve_target_paths` / `_iter_target_files` 共通利用、ディレクトリ走査は `.py`/`.pyi`・明示指定は拡張子不問、異常ファイルも `failed_files`/`errors` 計上、上限 200 件・0件時 `notice`、サマリー型戻り値）し、§4.1 へ反映。 |
| 2027-01-02 | AI Agent | 運用中 | `#029`（MCP クライアント機能（MVP））完了に伴い、新設モジュール `core/mcp/{__init__,types,session,manager,sdk_client}.py`・`app/mcp_config.py`・テスト3モジュールをディレクトリツリーと責務一覧表へ追加。§1.1 の外部 SDK 1 ファイル境界へ `mcp` ➔ `core/mcp/sdk_client.py` を追加。§3.1 へ MCP 中立基盤・`McpManager`・`McpSdkStdioSession` 仕様、§3.4 へ `ExplicitToolSchema`、§5.1 へ `AppConfig`/`GemioController` の MCP 統合、§5.2 へ `ToolsModal` の MCP 表示・非同期再接続・`80×24` 2 段操作行、§5.3 へ CLI `--no-mcp` / `--mcp-config`、§7.1 へ `gemio.app` MCP 設定ローダー公開 API を同期。全 708 テスト PASS。 |
