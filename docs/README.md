# 🗂️ Gemio 設計書・技術ドキュメント一覧（インデックス）

**作成日:** 2026年11月17日  
**最終更新日:** 2027年01月02日  
**ステータス:** 運用中  
**対象範囲:** `docs/` 配下の設計書（`design/`）、技術調査資料（`tech_docs/`）、運用ルール、および開発履歴サマリー  

### 【要約】
本ディレクトリ（`docs/`）には、Gemioの各機能・リファクタリングにおける**設計判断の記録（`docs/design/NNN_*.md`）**、コンテナ・セキュリティに関する**技術調査資料（`docs/tech_docs/`）**、および時系列の**開発履歴サマリー（`PROJECT_SUMMARY.md`）**が格納されています。開発者およびAIエージェントが設計経緯や関連仕様を素早く辿れるよう、全ドキュメントのステータスと概要を一覧化しています。

---

## 🧭 参照時の重要ガイド（最初に必ずご確認ください）

1. **「現在の最新アーキテクチャ・内部仕様（As-Is）」を確認したい場合**
   * 現行のパッケージ構造・全クラス仕様・公開APIの唯一の正（Single Source of Truth）は **[`manuals/07_ARCHITECTURE_REFERENCE.md`](../manuals/07_ARCHITECTURE_REFERENCE.md)** です。
   * 機能拡張の手順やテスト規約については **[`manuals/08_CONTRIBUTING_GUIDE.md`](../manuals/08_CONTRIBUTING_GUIDE.md)** を参照してください。
2. **「なぜその仕様・安全設計にしたのか（Why / 設計意図）」を確認したい場合**
   * 下表の **`docs/design/`** 各設計書を参照してください。
   * ステータスが **`一部更新`** または **`置換済み`** となっている設計書には、作成当時の旧クラス構成（旧 `AIChatAgent` や単一ファイルの旧 `ui.py` 等）が記載されています。設計の背景・意図の理解に活用し、現行のクラス配置については必ず後続の設計書（`#012`, `#013` 等）および [`manuals/07_ARCHITECTURE_REFERENCE.md`](../manuals/07_ARCHITECTURE_REFERENCE.md) を参照してください。
3. **設計書を新規作成・更新する場合**
   * **[`docs/DOCUMENTATION_RULE.md`](./DOCUMENTATION_RULE.md)** のテンプレートと連番ルールに従い、作成後は本インデックス（`docs/README.md`）にも行を追加してください。

---

## 🎯 レイヤー別クイック逆引き（現行コード直結の主要設計書）

* **Core層（通信・`LLMClient`境界・モデルカタログ・コンテキスト・`ChatAgent`・入力診断・Skills・Tools）**: 👉 **[`#013`](./design/013_core_package_refactoring.md)**, **[`#015`](./design/015_dynamic_model_catalog_and_thinking.md)**, **[`#018`](./design/018_remove_web_search_features.md)**, **[`#021`](./design/021_genai_dependency_isolation/README.md)**, **[`#023`](./design/023_openai_compat_mvp/README.md)**, **[`#024`](./design/024_key_name_and_profiles.md)**, **[`#025`](./design/025_thinking_depth_configuration.md)**, **[`#026`](./design/026_sampling_parameters_configuration.md)**, **[`#027`](./design/027_openai_dynamic_model_list_and_modal_redesign.md)**, **[`#028`](./design/028_multimodal_input.md)**（背景経緯: `#001`, `#002`, `#003`, `#011`, `#016`, `#017`）
* **Project層（ファイル探索・3段階承認・Dockerサンドボックス・`ask_user`）**: 👉 **[`#005`](./design/005_sandbox_and_developer_mode.md)**, **[`#007`](./design/007_ask_user_tool.md)**, **[`#008`](./design/008_project_exploration_tools.md)**, **[`#009`](./design/009_edit_mode.md)**, **[`#022`](./design/022_remove_in_container_mode.md)**, **[`#024`](./design/024_key_name_and_profiles.md)**
* **App / TUI / CLI層（`GemioController`・Textual `GemioApp`・モーダル・操作体系）**: 👉 **[`#014`](./design/014_textual_tui_architecture.md)**, **[`#015`](./design/015_dynamic_model_catalog_and_thinking.md)**, **[`#018`](./design/018_remove_web_search_features.md)**, **[`#022`](./design/022_remove_in_container_mode.md)**, **[`#023`](./design/023_openai_compat_mvp/README.md)**, **[`#024`](./design/024_key_name_and_profiles.md)**, **[`#025`](./design/025_thinking_depth_configuration.md)**, **[`#026`](./design/026_sampling_parameters_configuration.md)**, **[`#027`](./design/027_openai_dynamic_model_list_and_modal_redesign.md)**, **[`#028`](./design/028_multimodal_input.md)**（背景経緯: `#004`, `#006`, `#011`, `#012`, `#016`, `#017`）

---

## 📐 1. 機能・アーキテクチャ設計書一覧（`docs/design/`）

作成順の3桁連番（ADR形式）で管理しています。

| 連番 | 設計書ファイル | 作成日 | 対象レイヤー | ステータス | 内容の要約 |
| :---: | :--- | :---: | :---: | :--- | :--- |
| **#001** | **[001_web_search.md](./design/001_web_search.md)**<br>Web検索機能（Google Search Grounding） | 2026-10-29 | Core / CLI | 🔄 一部更新<br>(`#002`, `#013`, `#016` 参照) | `/search` 明示オプトイン方式、Function Callingとのリクエスト分離、通常履歴の機密隔離、連続深掘り検索、出典表示の基本設計。 |
| **#002** | **[002_search_material_integration.md](./design/002_search_material_integration.md)**<br>Web検索結果の「作業前提資料」分離・統合 | 2026-10-30 | Core / CLI | 🔄 一部更新<br>(`#013`, `#016` 参照) | 検索結果を会話履歴に混ぜず独立保持してプロンプト先頭へインジェクションする設計、および長大なリダイレクトURL除外によるトークン削減。 |
| **#003** | **[003_server_error_recovery.md](./design/003_server_error_recovery.md)**<br>サーバーエラー回復と対話整合性維持 | 2026-10-31 | Core / CLI | 🔄 一部更新<br>(`#013` 参照) | HTTP 503/429等の指数バックオフ自動リトライ、中断時の実行済みツール結果保持＋モデル中断発言補完によるロール整合性保護。 |
| **#004** | **[004_welcome_and_help.md](./design/004_welcome_and_help.md)**<br>ウェルカム表示 ＆ ヘルプ機能 | 2026-10-31 | CLI / UI | 🔄 一部更新<br>(`#012` 参照) | 起動時に1回表示するウェルカムバナーと、対話中に随時呼び出せる `/help` コマンドリファレンスパネルの役割分離設計。 |
| **#005** | **[005_sandbox_and_developer_mode.md](./design/005_sandbox_and_developer_mode.md)**<br>サンドボックス・トラストモード・開発者モード | 2026-11-02 | Project / CLI | 🔄 一部更新<br>(`#009`, `#012`, `#013`, `#022` 参照) | 基本モード（`Project`）と開発者モード（`DeveloperProject`）の2層設計、3段階コンテナセキュリティ境界、値非保持の機密キー検査、サーキットブレーカー。 |
| **#006** | **[006_prompt_header_status.md](./design/006_prompt_header_status.md)**<br>プロンプト入力欄ヘッダーステータス表示 | 2026-11-05 | CLI / UI | 🔄 一部更新<br>(`#011`, `#012` 参照) | プロンプト入力欄上部での対象パス（`project:`）・動作モード（`mode:`）・承認モード（`approval:`）の常時色分け表示とHTMLエスケープ。 |
| **#007** | **[007_ask_user_tool.md](./design/007_ask_user_tool.md)**<br>ユーザー対話・確認ツール（`ask_user`） | 2026-11-06 | Project / Core / UI | 🔄 一部更新<br>(`#012`, `#013` 参照) | 仕様の曖昧さや環境不備時にAIから質問・選択肢を提示する双方向確認ツール、および承認拒否後のサーキットブレーカー保留解除連携。 |
| **#008** | **[008_project_exploration_tools.md](./design/008_project_exploration_tools.md)**<br>プロジェクト構造・ファイル探索ツール | 2026-11-06 | Project | ✅ **実装完了（現行）** | `get_structure` の幅優先・深さ制限、`find_files` の新設、`search_text` の範囲指定、および上限超過時の未表示フォルダ内訳サマリ機構。 |
| **#009** | **[009_edit_mode.md](./design/009_edit_mode.md)**<br>エディットモード（Edit Mode） | 2026-11-06 | Project / CLI | ✅ **実装完了（現行）** | 作成・編集は自動承認し、削除（`delete_path`）とコマンド実行のみ都度確認を残す中間承認モード（`--edit` / `/edit`）と拒否後遮断制御。 |
| **#010** | **[010_cli_architecture_refactoring.md](./design/010_cli_architecture_refactoring.md)**<br>CLIモジュール構造整理（UI分離 & `GemioCLI`化） | 2026-11-07 | CLI / UI | 📦 置換済み<br>(Superseded by `#012`, `#013`) | 肥大化した `main.py` からUI依存を分離し `GemioCLI` クラスを導入した第1段階リファクタリング記録（※構造は `#012` で4層パッケージへ発展置換）。 |
| **#011** | **[011_token_usage_and_session_reset.md](./design/011_token_usage_and_session_reset.md)**<br>累積トークン量確認 & セッションリセット | 2026-11-07 | Core / CLI / UI | 🔄 一部更新<br>(`#012`, `#013` 参照) | 現在のコンテキスト量と累積トークン消費量の2軸トラッキング、3段階健全性診断、`/tokens` 詳細パネル、および `/clear` 即時セッションリセット。 |
| **#012** | **[012_ui_package_refactoring_for_textual.md](./design/012_ui_package_refactoring_for_textual.md)**<br>Textual移行を見据えたUI 4層パッケージ刷新 | 2026-11-12 | CLI / UI | 📦 置換済み<br>(Superseded by `#014`) | Textual化に先立ち旧 `src/gemio/cli/ui/` を分離・DI化した中間リファクタリング記録（※ `#014` でTextualネイティブTUIへ完全置換）。 |
| **#013** | **[013_core_package_refactoring.md](./design/013_core_package_refactoring.md)**<br>Coreパッケージ構造全面リファクタリング | 2026-11-12 | Core / Project | ✅ **実装完了（現行）** | `GenAIClient`・`ChatAgent`・`SearchAgent` 分離、ターン履歴・SHA-256管理 `MaterialStore`・要約圧縮（`context/`）、Skills段階的開示、動的ツール基盤。 |
| **#014** | **[014_textual_tui_architecture.md](./design/014_textual_tui_architecture.md)**<br>Textual TUI一本化・4層パッケージ再編・画面/操作設計 | 2026-11-17 | App / TUI / CLI | ✅ **実装完了（現行）** | `prompt_toolkit` 廃止とTextual完全一本化、`app`/`tui`/`cli` 再編、最小 `80×24` 対応シングルカラムUI、ユーザー生テキスト表示＋AI Markdown描画、モーダル・ターン中断設計。 |
| **#015** | **[015_dynamic_model_catalog_and_thinking.md](./design/015_dynamic_model_catalog_and_thinking.md)**<br>動的モデルカタログ・スペック取得と Thinking 統合 | 2026-11-21 | Core / App / TUI | ✅ **実装完了（現行）** | `models.list` / `models.get` による動的モデル一覧・スペックキャッシュ基盤（`ModelInfo`）、Thinking 対応モデルの自動判定とリアルタイム思考ログ表示、`ModelSelectModal` の動的化。 |
| **#016** | **[016_agent_delegated_web_search.md](./design/016_agent_delegated_web_search.md)**<br>作業エージェント連携型Web検索と検索スイッチ | 2026-11-23 | Core / App / TUI | 📦 置換済み<br>(Superseded by `#017`) | `ChatAgent` からステートレス `SearchAgent` を呼ぶ旧Google Search Grounding連携（※規約レビューにより `#017` へ置換）。 |
| **#017** | **[017_human_assisted_web_search.md](./design/017_human_assisted_web_search.md)**<br>人間介在型 Web 検索支援と作業前提資料管理 | 2026-11-24 | Core / App / TUI | 📦 置換済み<br>(Superseded by `#018`) | `UserSearchModal`・`+WEB`/`-WEB`・`/web`・`/materials` による人間介在型検索支援（※実用検証によりWeb機能は `#018` で廃止、`/materials` のみ継続）。 |
| **#018** | **[018_remove_web_search_features.md](./design/018_remove_web_search_features.md)**<br>Web検索支援機能の全面廃止と `/materials` 手動専用化 | 2026-11-24 | Core / App / TUI / CLI | ✅ **実装完了（現行）** | Web検索支援関連（`request_user_search`, `UserSearchModal`, `+WEB`/`-WEB`, `/web`, `--no-web-search`, `core/search.py`）を全面廃止し、`/materials` と入力診断を `core/context/materials.py` へ統合維持。 |
| **#019** | **[019_tools_governance_and_external_extensions.md](./design/019_tools_governance_and_external_extensions.md)**<br>Tools ガバナンス基盤強化および外部拡張基盤 | 2026-11-25 | Core / Project / App / TUI | ✅ **実装完了（現行）** | Tools への承認機構・AI制御・統一サーキットブレーカー・`ToolRuntimeContext`・TOFU信頼検証・`~/.gemio/` ロード・オンデマンドシークレット・クォータ制御・`/tools` UI 基盤の実装およびドキュメント同期完了。 |
| **#020** | **[020_tavily_web_search_tools.md](./design/020_tavily_web_search_tools.md)**<br>Tavily Web検索・ページ本文抽出 外部拡張ツール | 2026-11-28 | Examples / Core / App / Tests | ✅ **実装完了（現行）** | `examples/tools/tavily_search.py`（`POST /search`・`POST /extract`）および `examples/tools/README.md` の標準ライブラリ実装、多層セキュリティ・SSRF/リダイレクト遮断・キャッシュ・`tvly-` キー検知強化を完了。 |
| **#021** | **[021_genai_dependency_isolation/](./design/021_genai_dependency_isolation/README.md)**<br>google-genai 依存の局所化およびテスト非依存化リファクタリング | 2026-12-01 | Core / App / Tests | ✅ **実装完了（現行）** | 将来の OpenAI 互換実装（`#023`）の前段階として、中立型 `llm_types`・`LLMClient` 契約を導入し、`google.genai` 依存を `core/client.py` へ局所化、`FakeLLMClient` による全テスト非依存化（境界テスト除く）および AST 境界ガード固定を完了（Stage 0〜5 完了・`v0.4.1`）。 |
| **#022** | **[022_remove_in_container_mode.md](./design/022_remove_in_container_mode.md)**<br>`in_container` モード廃止・`host_docker` 一本化 | 2026-12-07 | Project / App / TUI / Tests | ✅ **実装完了（現行）** | 開発者モード（`--dev`）のコンテナ内直接起動（`in_container`）、`_is_running_in_container()`、`execution_mode`、`ApiKeyModal`、遅延初期化を全面撤去し、`docker exec` 委譲方式へ一本化。 |
| **#023** | **[023_openai_compat_mvp/](./design/023_openai_compat_mvp/README.md)**<br>OpenAI 互換クライアント実装（MVP） | 2026-12-07 | Core / App / CLI / TUI / Tests | ✅ **実装完了（現行）** | `openai` SDK の 1 ファイル局所化（`core/openai_client.py`）、Python 関数 ➔ JSON Schema 変換器、壊れた引数 JSON 再試行、`--provider` / `--base-url` 結線、モデル名解決分離を実装し `v0.5.0` をリリース。 |
| **#024** | **[024_key_name_and_profiles.md](./design/024_key_name_and_profiles.md)**<br>プレフィックス固定キー識別子（`--key-name`）＆ 接続先プロファイル設定（`--profile`） | 2026-12-10 | Core / Project / App / CLI / TUI | ✅ **実装完了（現行）** | ライト層向け `--key-name`（`GEMIO_API_KEY_<NAME>` 固定・英数字＋`_` 最大 32 文字）とヘビー層向け `~/.gemio/profiles.toml`（`-p/--profile`・`default_profile`・`--list-profiles`・平文キー記載拒否）、`base_url` 検証、`--dev` 自動サニタイズの統合設計。 |
| **#025** | **[025_thinking_depth_configuration.md](./design/025_thinking_depth_configuration.md)**<br>思考の深度（Thinking Depth）設定機能 | 2026-12-14 | Core / App / CLI / TUI | ✅ **実装完了（現行）** | Gemini（`thinking_level`）および OpenAI 互換（`reasoning_effort`）のプリセット（`auto`/`none`/`minimal`/`low`/`medium`/`high`/`xhigh`/`max`）設定、`--thinking`・`profiles.toml`・`/thinking` (`/think`)・`ModelSelectModal` 統合・`StatusHeader` 併記・明示指定エラー時の中断（非フォールバック）を実装完了。 |
| **#026** | **[026_sampling_parameters_configuration.md](./design/026_sampling_parameters_configuration.md)**<br>推論サンプリングパラメータ設定機能 | 2026-12-16 | Core / App | ✅ **実装完了（現行）** | 7 種の推論サンプリング・生成パラメータ（`temperature`, `top_p`, `top_k`, `max_output_tokens`, `presence_penalty`, `frequency_penalty`, `seed`）を `~/.gemio/profiles.toml`（`[models."..."]`＋`[profiles.<name>]`）から内部適用する設計。未指定時非送信・`/compact` のサンプリング系全項目未指定（`None`）・モデル切替時自動追従を規定。 |
| **#027** | **[027_openai_dynamic_model_list_and_modal_redesign.md](./design/027_openai_dynamic_model_list_and_modal_redesign.md)**<br>OpenAI 互換 動的モデル一覧取得 ＆ モデル／思考深度モーダル刷新 | 2026-12-19 | Core / App / TUI | ✅ **実装済み** | OpenAI 互換 `GET /models` 動的取得・キャッシュ・フォールバック・拡張フィールド安全取得、`ModelSelectModal`（ファジー検索・入力欄主導操作・固定高さ・表示件数上限・`[一覧更新]`）と独立 `ThinkingSelectModal` への分離、コマンドパレット個別モデル項目廃止を実装。 |
| **#028** | **[028_multimodal_input.md](./design/028_multimodal_input.md)**<br>マルチモーダル入力機能（画像・PDF 添付） | 2026-12-25 | Core / App / TUI | ✅ **実装完了（現行）** | 画像（PNG/JPEG/WEBP/GIF）＋PDF のインライン添付対応。中立型 `MediaAttachment`、標準ライブラリによるマジックバイト・解像度・アニメーション GIF 判定（`core/media.py`）、`/attach`＋プロジェクト内外移動可能なファイルピッカー（`AttachModal`）・送信前添付バー（`AttachmentBar`）・メタデータ＋外部プレビュー、履歴保持・`/compact` テキスト注記化・15MB 送信前上限ガード・初回 API エラー時のバイナリ除去を実装完了。 |
| **#029** | **[029_mcp_client_mvp.md](./design/029_mcp_client_mvp.md)**<br>MCP クライアント機能（MVP） | 2026-12-31 | Core / App / CLI / TUI | ✅ **実装完了（現行）** | 公式 `mcp` SDK の 1 ファイル境界局所化（`core/mcp/sdk_client.py`）、JSON Schema ネイティブツール宣言（`ExplicitToolSchema`）、`~/.gemio/mcp.toml` 厳格検証（`stdio` 専用・平文シークレット拒否・Fail-Fast）、既定 `HIGH_RISK` 承認・Spotlighting・CLI `--no-mcp` / `--mcp-config`・`/tools` の MCP 統合（接続状態表示・詳細・非同期再接続）を実装完了。 |

---

## 🔬 2. 技術調査資料・セキュリティリファレンス一覧（`docs/tech_docs/`）

外部SDK仕様、サンドボックス設計の根拠となる技術調査、およびセキュリティ境界の整理資料です。

| ファイル | ステータス | 内容の要約 |
| :--- | :---: | :--- |
| **[tavily_api_compliance_reference.md](./tech_docs/tavily_api_compliance_reference.md)**<br>🔍 Tavily API 利用規約準拠調査 ＆ 許可・禁止事項リファレンス | 技術資料 | Tavily Platform Terms / AUP / 公式ドキュメントに対する Gemio Tavily 拡張ツール（`#020`）の準拠調査結果、運用上の留意点、および API 利用上の許可事項・禁止事項の整理。 |
| **[web_search_design_minutes.md](./tech_docs/web_search_design_minutes.md)**<br>📝 Gemio Web検索機能 設計検討議事録 | 記録確定 | Google Search Grounding 規約適合性評価、外部検索API・ブラウザ自動操作・スクレイピングの検討結果、および人間介在型 Web 検索支援（`#017`）採用の決定経緯。 |
| **[google_genai_models_reference.md](./tech_docs/google_genai_models_reference.md)**<br>🤖 Google GenAI SDK モデル情報取得・機能判定リファレンス | 技術資料 | `google-genai` SDK の `models.list()` / `models.get()` の仕様・取得フィールド整理、テキスト生成モデル抽出および Thinking 対応判定のサンプルコード集。 |
| **[sandbox_security_responsibility_matrix.md](./tech_docs/sandbox_security_responsibility_matrix.md)**<br>🛡️ サンドボックスのセキュリティ境界と責任分界点 | 技術資料（運用中） | Gemio本体（Python側ガードレール）で保証される安全性と、Dockerコンテナ設定（OS・ランタイム層）で確保すべき安全性の責任分界点マトリクス。 |
| **[agent_sandbox_and_container_architecture.md](./tech_docs/agent_sandbox_and_container_architecture.md)**<br>🏗️ AIエージェントの設計思想とサンドボックス構造 | 技術資料 | AIコーディングエージェントの基本設計思想、OSネイティブ隔離とDocker隔離の比較、I/O最適化、脅威モデルと堅牢化ベストプラクティス。 |
| **[dev_containers_reference.md](./tech_docs/dev_containers_reference.md)**<br>📦 Dev Containers 技術資料＆AI実践ガイド | 技術資料 | Development Containers 仕様の内部メカニズムと、自律型AIエージェントの実行基盤として活用する際の構築・運用ガイド。 |
| **[docker_reference.md](./tech_docs/docker_reference.md)**<br>🐳 Docker 技術資料・運用リファレンス | 運用中 | Dockerの基本アーキテクチャ、主要オプション、`Dockerfile` ベストプラクティス、および `pytest` 実行用堅牢化サンドボックスの構築手順。 |

---

## 📋 3. 運用ルール・開発履歴サマリー

* **[`DOCUMENTATION_RULE.md`](./DOCUMENTATION_RULE.md)**: 設計書・技術ドキュメント運用ルール（3桁連番規約、ステータス定義、必須ヘッダーテンプレート）
* **[`PROJECT_SUMMARY.md`](./PROJECT_SUMMARY.md)**: プロジェクト改修作業の要約・時系列開発履歴ログ

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-11-17 | AI Agent | 運用中 | 初版作成。`docs/design/` の3桁連番（`001`〜`013`）およびステータス管理の導入に伴い、`docs/` 全体の目次インデックスとレイヤー別逆引きガイドを整備。 |
| 2026-11-17 | AI Agent | 運用中 | `#014`（`014_textual_tui_architecture.md`）の設計作成および実装完了に伴い、`#014` を `実装完了（現行）`、`#012` を `置換済み（Superseded by #014）` に更新。 |
| 2026-11-21 | AI Agent | 運用中 | `docs/tech_docs/google_genai_models_reference.md` の追加および `#015`（`015_dynamic_model_catalog_and_thinking.md`）の作成・実装完了に伴い一覧表を更新。 |
| 2026-11-23 | AI Agent | 運用中 | `#016`（`016_agent_delegated_web_search.md`）の作成および実装完了に伴い、`#016` を `実装完了（現行）` に更新し、`#001`・`#002` の参照情報を同期。 |
| 2026-11-24 | AI Agent | 運用中 | `#017`（`017_human_assisted_web_search.md`）および議事録（`docs/tech_docs/web_search_design_minutes.md`）の作成に伴い一覧表を更新。 |
| 2026-11-24 | AI Agent | 運用中 | `#017` の実装完了に伴い、`#017` を `実装完了（現行）`、`#016` を `置換済み（Superseded by #017）` へ更新。 |
| 2026-11-24 | AI Agent | 運用中 | `#018`（`018_remove_web_search_features.md`）の作成・実装完了に伴い、`#018` を `実装完了（現行）`、`#017` を `置換済み（Superseded by #018）` へ更新。 |
| 2026-11-25 | AI Agent | 運用中 | `#019`（`019_tools_governance_and_external_extensions.md`）の作成（ステータス: `設計完了（実装準備中）`）に伴い一覧表を更新。 |
| 2026-11-25 | AI Agent | 運用中 | `#019` Phase 1 完了に伴いステータスを `実装中（Phase 1 完了）` に更新。 |
| 2026-11-25 | AI Agent | 運用中 | `#019` Phase 2 完了に伴いステータスを `実装中（Phase 2 完了）` に更新。 |
| 2026-11-25 | AI Agent | 運用中 | `#019` のドキュメント同期完了に伴いステータスを `実装完了（現行）` に更新。 |
| 2026-11-28 | AI Agent | 運用中 | `#020`（`020_tavily_web_search_tools.md`）の作成（ステータス: `設計完了（実装準備中）`）に伴い一覧表を更新。 |
| 2026-11-28 | AI Agent | 運用中 | `#020` の実装完了およびドキュメント同期に伴いステータスを `実装完了（現行）` に更新。 |
| 2026-11-29 | AI Agent | 運用中 | `docs/tech_docs/tavily_api_compliance_reference.md` の追加に伴い一覧表を更新。 |
| 2026-11-30 | AI Agent | 運用中 | `#021`（`docs/design/021_genai_dependency_isolation/`）を google-genai 依存局所化・テスト非依存化リファクタリング専用計画（Stage 0〜5）として整備し一覧表を更新。 |
| 2026-12-01 | AI Agent | 運用中 | `#021` Stage 0 確定・Stage 1 詳細設計および実装完了（Stage 1 完了）に伴い一覧表のステータスを更新。 |
| 2026-12-03 | AI Agent | 運用中 | `#021` Stage 2（App層 DI 化および公開 API 整備）完了に伴いステータスを更新。 |
| 2026-12-03 | AI Agent | 運用中 | `#021` Stage 3（Core層脱 `google.genai` 移行および Coreテスト非依存化）完了に伴いステータスを更新。 |
| 2026-12-04 | AI Agent | 運用中 | `#021` Stage 4（App/CLI/TUI/ツールテスト全面非依存化および AST 境界ガード確立）完了に伴いステータスを更新。 |
| 2026-12-05 | AI Agent | 運用中 | `#021` Stage 5（`GenAIClient.generate_content()` 廃止・`generate()` 一本化、`v0.4.1` 更新、ドキュメント同期）完了に伴い `#021` を `実装完了（現行）` へ更新。 |
| 2026-12-07 | AI Agent | 運用中 | `#022`（`022_remove_in_container_mode.md`）および `#023`（`023_openai_compat_mvp/README.md`）の作成（ステータス: `設計完了（実装準備中）`）に伴い一覧表を更新。 |
| 2026-12-07 | AI Agent | 運用中 | `#022` 実装完了に伴い、`#022` を `実装完了（現行）` に、`#005` の参照情報に `#022` を追加。 |
| 2026-12-09 | AI Agent | 運用中 | `#023`（OpenAI 互換クライアント MVP / `v0.5.0`）実装完了に伴い、`#023` を `実装完了（現行）` へ更新。 |
| 2026-12-10 | AI Agent | 運用中 | `#024`（`024_key_name_and_profiles.md`）を作成・改訂（`--key-name` 固定プレフィックス ＋ `~/.gemio/profiles.toml` 併用方針、ステータス: `設計完了（実装準備中）`）し一覧表を更新。 |
| 2026-12-11 | AI Agent | 運用中 | `#024`（`--key-name` ＆ 接続先プロファイル設定）の実装完了・ドキュメント同期に伴い、ステータスを `実装完了（現行）` へ更新し、レイヤー別クイック逆引き（Core / Project / App・TUI・CLI）へ `#024` へのリンクを追加。 |
| 2026-12-14 | AI Agent | 運用中 | `#025`（`025_thinking_depth_configuration.md`：思考の深度設定機能、ステータス: `設計完了（実装準備中）`）を作成し一覧表へ登録。 |
| 2026-12-14 | AI Agent | 運用中 | `#025`（思考の深度設定機能）の Stage 1〜4 実装完了に伴い、一覧表のステータスを `実装完了（現行）` へ更新し、レイヤー別クイック逆引き（Core / App・TUI・CLI）へ `#025` へのリンクを追加。 |
| 2026-12-16 | AI Agent | 運用中 | `#026`（`026_sampling_parameters_configuration.md`：推論サンプリングパラメータ設定機能、ステータス: `設計完了（実装準備中）`）を作成し一覧表へ登録。 |
| 2026-12-17 | AI Agent | 運用中 | `#026`（推論サンプリングパラメータ設定機能）の Stage 1〜3 実装完了に伴い、一覧表のステータスを `実装完了（現行）` へ更新し、レイヤー別クイック逆引き（Core / App・TUI・CLI）へ `#026` へのリンクを追加。 |
| 2026-12-17 | AI Agent | 運用中 | `/compact` 要約圧縮の固定温度廃止（`#026` 拡張改訂）に伴い、`#026` の概要記述を「`/compact` の `temperature=0.2` 固定」から「`/compact` のサンプリング系全項目未指定（`None`）」へ同期更新（設計書本体の仕様記述および更新履歴も同時改訂）。 |
| 2026-12-19 | AI Agent | 運用中 | `#027`（`027_openai_dynamic_model_list_and_modal_redesign.md`：OpenAI 互換 動的モデル一覧取得 ＆ モデル／思考深度モーダル刷新、ステータス: `設計完了（実装準備中）`）を作成し一覧表へ登録。 |
| 2026-12-20 | AI Agent | 運用中 | `#027`（OpenAI 互換 動的モデル一覧取得 ＆ モデル／思考深度モーダル刷新）の実装完了に伴い、一覧表のステータスを `実装済み` へ更新し、レイヤー別クイック逆引き（Core / App・TUI・CLI）へ `#027` へのリンクを追加。 |
| 2026-12-25 | AI Agent | 運用中 | `#028`（`028_multimodal_input.md`：マルチモーダル入力機能（画像・PDF 添付）、ステータス: `設計完了（実装準備中）`）を作成し一覧表へ登録。 |
| 2026-12-25 | AI Agent | 運用中 | `#028`（マルチモーダル入力機能（画像・PDF 添付））の実装完了に伴い、一覧表のステータスを `実装完了（現行）` へ更新し、レイヤー別クイック逆引き（Core / App・TUI・CLI）へ `#028` へのリンクを追加。 |
| 2026-12-31 | AI Agent | 運用中 | `#029`（`029_mcp_client_mvp.md`：MCP クライアント機能（MVP）、ステータス: `設計完了（実装準備中）`）を作成し一覧表へ登録。 |
| 2027-01-02 | AI Agent | 運用中 | `#029`（MCP クライアント機能（MVP））の Stage 1〜4 実装完了・ドキュメント同期に伴い、一覧表のステータスを `実装完了（現行）` へ更新。 |
