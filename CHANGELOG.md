# Changelog

このファイルには、**Gemio** のオープンソース公開（`v0.1.0`）以降の主な変更点（新機能・仕様変更・修正・削除）をユーザー向けに記録します。

フォーマットは [Keep a Changelog](https://keepachangelog.com/ja/1.1.0/) に基づき、バージョン管理は [セマンティック バージョニング](https://semver.org/lang/ja/) に準拠しています。

> **Note:** 本プロジェクトは現在プロトタイプ段階（`0.y.z`）のため、マイナーバージョン更新時にインターフェースや操作体系の刷新が含まれる場合があります。内部設計の詳細な経緯については [`docs/README.md`](./docs/README.md) および [`docs/PROJECT_SUMMARY.md`](./docs/PROJECT_SUMMARY.md) を参照してください。

---

## [Unreleased]

OpenAI 互換サーバーや複数アカウント環境の切り替えを安全かつ簡単にするため、**プレフィックス固定キー識別子（`--key-name`）** と **接続先プロファイル設定（`~/.gemio/profiles.toml`）** を導入しました（`#024`）。あわせて、Gemini / OpenAI 互換の双方で AI の推論深度を制御できる **思考の深度（Thinking Depth）設定機能** を追加しました（`#025`）。さらに、`~/.gemio/profiles.toml` から 7 種の推論サンプリングパラメータをモデル別・プロファイル別に設定できる **推論サンプリングパラメータ設定機能** を追加しました（`#026`）。あわせて、画像（PNG / JPEG / WEBP / GIF）および PDF をインライン添付できる **マルチモーダル入力機能** を追加しました（`#028`）。

### Added（追加）
- **マルチモーダル入力機能（画像・PDF インライン添付） (`#028`)**:
  - 画像（PNG / JPEG / WEBP / GIF）および PDF（`application/pdf`）を AI へインライン添付して送信できるようにしました。1 ファイル 15MB・1 送信リクエスト合計（履歴内添付＋今回添付）15MB を上限とし、超過時は API 送信前にエラーで中断します。
  - プロバイダ中立の不変型 `MediaAttachment` を導入し、外部ライブラリを追加せず Python 標準ライブラリのみでマジックバイト検証・画像解像度抽出・アニメーション GIF 判定を行う `src/gemio/core/media.py` を追加しました。Gemini は `types.Part.from_bytes`、OpenAI 互換は画像 `image_url`（data URI）および PDF `file`（`filename` は basename のみ）へ変換します。
  - スラッシュコマンド `/attach`（ファイルピッカーモーダル）、`/attach <path>`（直接添付）、`/attach --clear`（`-c`：全解除）を追加し、`Ctrl+P` コマンドパレット・ヘルプからも利用できるようにしました。
  - ファイルピッカーモーダル `AttachModal` はプロジェクト内外を移動可能で、`[↑ 上へ]` / `[Project]` / `[Home]` / パス入力・絞り込み、選択中ファイルのメタデータ表示、`[添付]` / `[外部プレビュー]` / `[閉じる (Esc)]` を備え、最小 `80×24` 端末に対応します。
  - 入力欄直上の送信前添付バー `AttachmentBar`（0 件時は非表示、サマリ・添付チップ・個別解除 `[×]`・全解除 `[クリア]`）を追加し、本文が空でも添付のみで送信できます（`Ctrl+J` / `[Send]`）。
  - 送信後の過去ターンには `UserMessageCard` の添付バッジを表示し、クリックで OS 既定アプリによる外部プレビューを起動できます（添付バーのチップからも同様）。
  - 機密ファイル・機密ディレクトリ（`.ssh` / `.aws` / `.env` 等）はプロジェクト内外を問わず自動ブロックし、エラー・警告にローカル物理パスを含めません。アニメーション GIF 添付時は警告を表示しつつ送信を継続します。
  - `/compact` 実行時は添付をテキスト注記（例: `[添付: screen.png (image/png, 128KB, 1280×720)]`）へ変換してバイナリを送信せず、古いターン除去でバイナリを解放します。`/clear` では会話履歴と同時にステージング済み添付もクリアします。
  - 非対応モデル等による API エラー時はサイレントに添付を落とさずターンを中断し、ステージング済み添付を維持して再送可能にします（初回 API エラー時は履歴側の添付バイナリをテキスト注記へ置換し、連続エラー・再送時の上限二重計上を防止）。
- **推論サンプリングパラメータ設定機能 (`#026`)**:
  - 7 種の推論サンプリング・生成パラメータ（`temperature`, `top_p`, `top_k`, `max_output_tokens`, `presence_penalty`, `frequency_penalty`, `seed`）を `~/.gemio/profiles.toml` から設定できるようにしました。
  - トップレベルの `[models."<model_id>"]`（モデル別設定）と `[profiles.<name>]`（プロファイル別上書き）の双方に対応し、優先順位は **プロファイル > モデル別 > 未指定** です。
  - `--provider` / `--base-url` を明示指定した起動時（`default_profile` 非適用時）でも `[models."<model_id>"]` を自動適用します。
  - `/model` や `ModelSelectModal` によるモデル切替時に自動追従します（別モデルへ切り替えた場合は旧プロファイルの上書きを解除し、初期モデルへ戻した場合は再適用）。
  - プロバイダ別にマッピングします（Gemini は同名パラメータ、OpenAI 互換は `max_output_tokens` ➔ `max_tokens`、`top_k` ➔ `extra_body={"top_k": ...}`）。
  - 明示指定したパラメータが非対応で 400 エラーが返った場合は、自動フォールバックせず処理を中断します。
  - `/clear`（セッションリセット）後もサンプリング設定を維持します。
- **思考の深度（Thinking Depth）設定機能 (`#025`)**:
  - 共通プリセット **8 種**（`auto`, `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`）を追加しました。数値トークンバジェット（`thinking_budget` の数値直接指定）は非対応です。
  - プロバイダ別に対応値が異なります。**Gemini** は `ThinkingConfig.thinking_level` へ変換し `none` / `max` は指定不可（`auto`, `minimal`, `low`, `medium`, `high`, `xhigh` の 6 種）、**OpenAI 互換** は `reasoning_effort` へ変換し全 8 種が指定可能です（`auto` 時はキー自体を送信しません）。
  - **明示指定時の非フォールバック**: `auto` 以外を明示指定して API エラー（400 系の Thinking 非対応等）が返った場合は、別レベルへの自動解決や `thinking_config` の自動解除を行わず**即座にエラーとして処理を中断**します（実行済みツール結果は保持）。
  - **安全な `auto` リセット**: Gemini で Thinking 非対応モデルへ切り替えた場合（`/model`・`ModelSelectModal`）および起動時に非対応モデルが選択されていた場合は、起動エラーにせず思考深度を `auto` へリセットして警告通知します。対話中に非対応モデルで `auto` 以外を指定した場合は `auto` を維持して警告します。
  - **要約圧縮時の固定**: `/compact`（`ContextCompactor`）は `include_thoughts=False` / `thinking_level="auto"` 固定とし、セッションの深度設定を引き継ぎません。`/clear` 後は思考深度の設定値を維持します。
  - **設定導線**: CLI `--thinking <LEVEL>`、`~/.gemio/profiles.toml` の `thinking` キー（優先順位: CLI `--thinking` > プロファイル `thinking` > 既定値 `auto`、`--list-profiles` に `thinking=<level>` 表示）、スラッシュコマンド `/thinking [深度]`（`/think`）、コマンドパレット（`Ctrl+P`）の `Thinking: 思考の深度を設定 (/thinking)` と `Thinking Level: <level>`、`ModelSelectModal` 統合 UI（注記常時表示・モデル非変更での深度のみ適用可・Gemini 6 種 / OpenAI 8 種表示）、`StatusHeader` の `#hdr-model` 併記（`auto` 以外で `model (level)`・`max-width: 28` 制御）および `WelcomeBanner` の `Thinking:` 行。
- **プレフィックス固定キー識別子 (`--key-name` / `key_name`) (`#024`)**:
  - CLI オプション `--key-name <NAME>` を追加しました。環境変数 **`GEMIO_API_KEY_<大文字NAME>`** を参照し、Gemini / OpenAI 互換の全プロバイダで共通利用できます（例: `--key-name openrouter` ➔ `GEMIO_API_KEY_OPENROUTER`）。
  - 許容形式は先頭英数字・英数字と `_` のみ・最大 32 文字（`^[A-Za-z0-9][A-Za-z0-9_]{0,31}$`）に限定し、`GEMIO_API_KEY_` プレフィックスの重複指定や生キー誤入力は分かりやすくエラー案内します（エラーメッセージに入力生値は含めません）。
  - 指定した環境変数が未設定・空の場合は **Fail-Fast**（`AppStartupError`）とし、`OPENAI_API_KEY` / `GEMINI_API_KEY` / ダミーキーへは一切フォールバックしません。
- **接続先プロファイル設定 (`~/.gemio/profiles.toml`) (`#024`)**:
  - ユーザーホーム配下専用の `~/.gemio/profiles.toml`（標準 `tomllib` のみで解析）に対応し、`-p` / `--profile <NAME>` で接続先をワンコマンド切替できます。
  - `default_profile` による既定プロファイル自動適用（`--provider` / `--base-url` 明示時は非適用）、CLI 引数（`--provider` / `--base-url` / `-m` / `--key-name`）による一時上書き、および 4 層マージ（CLI 明示 > プロファイル > 環境変数 > 組み込み既定値）を実装しました。
  - `--list-profiles` を追加し、登録プロファイル一覧・`default_profile` 印・参照先環境変数の設定有無（値は非表示）を **非 TTY 環境でも** 表示できます。
  - `WelcomeBanner` に `Profile` / `KeyEnv` 行を追加しました（環境変数の値は一切表示しません）。

### Changed（変更）
- **未指定パラメータの非送信方針への統一と `/compact` サンプリング設定の全未指定化 (`#026`)**:
  - サンプリング 7 パラメータは未指定（`None`）の場合に API リクエストへキー自体を送信しない方針へ統一し、`ChatAgent` の `temperature=0.0` ハードコードを撤廃しました。
  - `/compact`（`ContextCompactor`）はセッションのサンプリング設定を引き継がず、`temperature` を含むサンプリング系 7 項目すべてを未指定（`None`・API リクエストへキー自体を送信しない）として、モデル／サーバー側の既定動作に委ねます。これにより `temperature` パラメータの指定自体が 400 エラーとなるモデルやプロバイダでも `/compact` がエラーなく動作します。

### Security（セキュリティ）
- **モデル別サンプリング設定の厳格なバリデーション (`#026`)**:
  - `[models."<model_id>"]` テーブルに対して、平文の認証情報キー拒否・未知キー拒否・制御文字/長さ上限（256 文字）/重複モデル ID の検証を実施します。
  - 7 パラメータすべてで型（`bool`・`NaN`・`Inf` を拒否）および範囲（`temperature` 0.0〜2.0、`top_p` 0.0〜1.0、`presence_penalty` / `frequency_penalty` -2.0〜2.0、`top_k` / `max_output_tokens` 1 以上）を厳格に検証します。
- **プロファイル設定ファイルの厳格な安全性検証 (`#024`)**:
  - 平文の認証情報キー（`api_key`, `apikey`, `api_token`, `token`, `secret`, `password`, `authorization`）の記載を明示拒否し、`key_name` ＋ 環境変数 `GEMIO_API_KEY_<NAME>` の利用を案内します。
  - シンボリックリンク、通常ファイル以外、1 MiB 超のサイズ、UTF-8 以外、未知キー（タイポ）を拒否します。
  - プロジェクト配下（`<project>/.gemio/profiles.toml`）は意図的に非対応とし、悪意あるリポジトリによる接続先リダイレクトを構造的に遮断します。
- **`base_url` の安全性検証 (`#024`)**:
  - スキームは `http` / `https` のみ許可し、`userinfo`（`user:pass@`）・クエリ文字列（`?...`）・フラグメント（`#...`）を含む URL を拒否します（エラーメッセージに URL 生値は含めません）。
  - 非ループバック先への平文 HTTP（`http://`）接続かつ実 API キー使用時は、起動時に警告を表示します（ブロックはせず注意喚起）。
- **開発者モード（`--dev`）の自動サニタイズ拡張 (`#024`)**:
  - `SCRUBBED_ENV_PREFIXES = ("GEMIO_API_KEY_",)` を追加し、`--key-name` / プロファイル用の全カスタム API キー環境変数を、`docker exec` 子プロセスからの自動除去およびコンテナ内機密環境変数検出（`/sandbox` の赤枠警告）の対象に追加しました。

---

## [0.5.0] - 2026-12-09

OpenAI Chat Completions API および OpenAI 互換サーバー（Ollama / LM Studio / vLLM / OpenRouter 等）対応の MVP を実装し（`#023`）、あわせて開発者モード（`--dev`）の `host_docker` 一本化（`#022`）を完了しました。

### Added（追加）
- **OpenAI 互換クライアント (`OpenAICompatClient`) および CLI/TUI 結線 (`#023`)**:
  - 標準依存に公式 `openai` Python SDK を追加し、`src/gemio/core/openai_client.py` の 1 ファイルへ依存を局所化した `OpenAICompatClient(LLMClient)` を実装しました（`gemio` / `gemio.core` から公開エクスポート）。
  - Python 関数（Docstring・型アノテーション）を外部 SDK 非依存で OpenAI `tools` JSON Schema へ変換する `src/gemio/core/tools/schema.py` を新設しました。
  - CLI オプション `--provider {gemini,openai}`（省略時 `gemini`）および `--base-url URL` を追加しました。`--base-url` のみ指定時は自動で `openai` 扱いとし、OpenAI 時は `--model` 指定必須・`OPENAI_API_KEY` 未設定時のダミーキー補完（ローカル互換サーバーの無設定起動）に対応しました。
  - `ToolCall.parse_error` と `ChatAgent` のエラー応答返却により、モデルが壊れたツール引数 JSON を返した場合でもターンを中断せず AI に自己修正・再試行させるリカバリ基盤を実装しました。
  - `WelcomeBanner` にて、OpenAI 互換プロバイダ利用時にプロバイダ名とベース URL を表示するようにしました。

### Changed（変更）
- **モデル名解決のプロバイダ分離 (`#023`)**:
  - `resolve_model_name(..., provider=...)` により、OpenAI 時は Gemini 用エイリアス（`default`, `latest`, `4` 等）や `models/` 除去を適用せず指定モデル ID をそのまま使用するようにしました。
  - `ModelSelectModal` の直接入力欄から生入力を返し、コントローラ側でプロバイダに応じたモデル解決を行うようにしました。
- **開発者モード（`--dev`）の Docker 委譲方式への一本化 (`#022`)**:
  - `DeveloperProject` をホスト OS からの `docker inspect` / `docker exec` 委譲実行に一本化し、起動時からクライアントを即時初期化する構成へ簡素化しました。

### Removed（削除）
- **`in_container` 起動モードおよび遅延オンボーディングの撤去 (`#022`)**:
  - コンテナ内直接起動（`in_container`）、`execution_mode`、`_is_running_in_container()`、`_disable_process_dumpable()`、および起動時 API キー入力モーダル（`ApiKeyModal`）を削除しました。

---

## [0.4.1] - 2026-12-05

ユーザー向けの機能・CLI/TUI仕様の振る舞いは維持したまま、将来のマルチプロバイダ拡張（`#022` 予定）に向けた前段階リファクタリング（`#021`）を完了しました。

### Changed（変更）
- **`google-genai` 依存の局所化 (`#021`)**:
  - プロバイダ非依存の中立ドメイン型（`src/gemio/core/llm_types.py`: `ChatMessage`, `GenerationConfig`, `LLMResponse`, `TokenUsage`, `ToolCall`, `ToolResult`, `MessageRole`）および抽象クライアント契約・トークン集計モジュール（`src/gemio/core/llm_client.py`: `LLMClient`, `TokenUsageTracker`）を新設し、トップレベル `gemio` / `gemio.core` から公開しました。
  - `ChatAgent` および `core/context/`（`ChatHistory`, `ChatSession`, `ContextCompactor`）を `LLMClient`・中立ドメイン型へ移行し、プロダクションコードにおける `google.genai` 依存を `src/gemio/core/client.py`（`GenAIClient`）の 1 ファイルのみへ局所化しました。
  - `GemioController` にクライアント生成の依存性注入引数 `client_factory` を追加しました。
  - SDK 境界テスト（`tests/test_core_client_and_models.py`）以外の全テストを `FakeLLMClient` ベースへ移行して `google.genai` 非依存化し、依存境界・4層単方向構造を強制する AST 境界ガードテスト（`tests/test_architecture_boundaries.py`）を導入しました。

### Removed（削除）
- **`GenAIClient.generate_content()` の廃止および `generate()` への一本化**:
  - Stage 1〜4 の移行完了に伴い、レガシー互換用だった `GenAIClient.generate_content()` および `count_tokens()` の生 `types.Content` 直接受理経路を削除し、`LLMClient` 準拠の中立 API（`generate()`, `count_tokens(Sequence[ChatMessage])`）へ一本化しました。

---

## [0.4.0] - 2026-11-29

内蔵 Web 検索機能の廃止（`#017` / `#018`）に伴う対話設計の整理に加え、**作業前提資料管理（`/materials`）**、**Tools ガバナンス基盤強化・外部拡張基盤（`/tools`・`~/.gemio/`・TOFU 信頼検証・オンデマンドシークレット・クォータ制御）**、およびコア非依存の **Tavily Web検索・本文抽出 外部拡張ツールリファレンス（`examples/tools/tavily_search.py`）** を追加しました。

### Added（追加）
- **作業前提資料管理コマンド (`/materials`) と専用モーダル (`MaterialsModal`)**:
  - セッション内で保持している「作業前提資料（`MaterialStore`）」の一覧閲覧・プレビュー・手動追加・個別削除・全クリアを行う **`/materials [clear | rm <id>]`**（`/mat`）コマンドおよび `MaterialsModal`（`TokenUsageModal` からの遷移ボタン付き）を追加しました。
  - 手動登録時のリアルタイム**入力テキスト診断**（APIキー/秘密鍵等の機密情報ブロック、ローカルパス注意喚起、不可視文字・制御トークンのワンクリック無害化、IPI疑い/サイズ警告）を備えています。
- **Tools ガバナンス基盤強化と外部拡張管理 (`/tools`, `#019`)**:
  - 拡張ツール向けの 4 段階承認ポリシー（`ApprovalRequirement`：`READ_ONLY` / `LOCAL_WRITE` / `DESTRUCTIVE` / `EXTERNAL_EGRESS`）、3段階承認モード連動、クォータ制御（ターン・セッション回数上限と超過時の `ToolQuotaModal` 追加許可）、実行コンテキスト（`ToolRuntimeContext`：`Esc` キャンセル・逐次ログ・スコープ限定シークレット取得）、および非信頼出力境界ラッピング（Spotlighting）を実装しました。
  - ユーザー共通領域 **`~/.gemio/tools/*.py`** および **`~/.gemio/skills/*/SKILL.md`** からの読み込みに対応し、プロジェクト固有ツール（`.gemio/tools/*.py`）に対しては実行前にコードと SHA-256 ハッシュを確認する **TOFU 信頼検証（`ProjectToolsTrustModal`）** を導入しました。
  - 拡張ツール向けのオンデマンド・マスク API キー入力（`SecretInputModal` / `SecretStore`：メモリ保持のみ・子プロセス非公開）、および登録済みツールセットの有効/無効切替・クォータ設定・APIキー設定を行う **`/tools [enable <名> | disable <名>]`**（`/tool`）コマンドと `ToolsModal` を追加しました。
- **Tavily Web検索・ページ本文抽出 外部拡張リファレンス (`examples/tools/tavily_search.py`, `#020`)**:
  - Python 標準ライブラリのみで動作する `tavily_search`（`POST /search`）および `tavily_extract`（`POST /extract`）外部拡張ツールセット（`tavily_web_search`）と導入ガイド（`examples/tools/README.md`）を追加しました。
  - `EXTERNAL_EGRESS` 全文承認、送信前機密/SSRF検証、HTTP リダイレクト全面禁止、2MB上限、セッション内 LRU キャッシュ（最大 50 件）を備えています。

### Changed（変更）
- **統一サーキットブレーカーによる `Project` と拡張ツールの連携強化**:
  - 承認拒否後の無断強行を遮断する `CircuitBreaker` を `Project` 操作と拡張ツールの双方で共有統合し、ツール種別を跨いだ相互遮断と `ask_user` による解除を一元化しました。
- **入力テキスト診断の機密検知パターン拡充**:
  - `diagnose_user_pasted_text()` の機密ルールに Tavily API キー形式（`tvly-...`）を追加しました。

### Removed（削除）
- **Web検索およびWeb検索支援機能の全面廃止 (`#017` / `#018`)**:
  - 利用規約適合性および実用面・操作負担の検証結果に基づき、本体内蔵のすべてのWeb検索・Web検索支援機能を廃止しました。
  - 旧 Google Search Grounding 関連（`SearchAgent`、`SearchResult`、`/search`・`/s` コマンド、`SearchTurnWidget`、`MaterialKind.WEB_SEARCH`）および人間介在型Web検索支援関連（`request_user_search` ツール、`UserSearchModal`、`+WEB` / `-WEB` スイッチ、`/web` コマンド、`--no-web-search` CLIオプション、`core/search.py`）を削除しました。
- **不要となった `src/gemio/app/prompts.py`（`APP_MATERIALS_GUIDANCE_INSTRUCTION`）の廃止**:
  - ツール定義有無の自律判断および `gemio.core` 標準ルールへの一本化に伴い、`src/gemio/app/prompts.py` を削除しました。

---

## [0.3.0] - 2026-11-23

作業エージェントから隔離された検索エージェントを直接呼び出せる **Agent-as-a-Tool 型 Web 検索機能（`web_search` ツール・`+WEB` / `-WEB` スイッチ）**、および API からの **動的モデルカタログ取得・Thinking（思考ログ）統合** を追加しました。

### Added（追加）
- **作業エージェント連携型 Web 検索ツール (`web_search`) と `+WEB` / `-WEB` スイッチ**:
  - 通常対話中の `ChatAgent` が必要に応じて、ローカル履歴やファイルから完全隔離されたステートレス `SearchAgent` へ質問を委譲し、最新情報を作業文脈へ直接統合できる機能を追加（一律デフォルト `ON`、起動時無効化オプション `--no-web-search` 対応）。
  - 外部データ送信に伴う機密漏洩を防止するため、①3領域（文書・業務情報／個人情報・非公開固有名詞／コード・環境・認証情報）の転記禁止プロンプト、②ローカル物理パス・機密キー形式・600文字上限のプリフライト静的検査、③承認モード（`NORMAL` / `EDIT` / `TRUST`）を問わない**送信プロンプト全文の常時承認確認**の3層ガードレールを実装。
  - ステータスヘッダーの承認バッジ右隣にクリックで切り替え可能な **`+WEB` / `-WEB`（減光表示）バッジ**を追加し、`/search on|off`（`/s on|off`）やコマンドパレット（`Ctrl+P`）からも即時切替可能に拡張。
- **単発検索結果の任意資料追加UI (`[+ 資料に追加]` / `/search --save`)**:
  - `/search <内容>` で実行した単発検索カード（`SearchTurnWidget`）に `[+ 資料に追加]` ボタンを追加し、`/search --save`（`/s -s`）コマンドとともに必要な検索結果のみを選択的に「作業前提資料」へ保持できる機能を追加。
- **動的モデルカタログ・スペック取得と Thinking（思考ログ）統合**:
  - `models.list()` / `models.get()` により利用可能なテキスト生成モデル一覧・最大コンテキスト長・Thinking対応可否（`[Think]`）を動的取得・キャッシュし、`/model`（`F2`）選択モーダルおよびコマンドパレットへ反映。
  - Thinking 対応モデル使用時に `ThinkingConfig(include_thoughts=True)` を自動有効化し、推論過程をターンの折りたたみログ（`ActivityGroup`）へリアルタイム表示（非対応400エラー時の自動解除フォールバック付き）。
- **入力欄フォーカス復帰ショートカット (`F4`)**:
  - タイムライン閲覧中などにワンキーでプロンプト入力欄へフォーカスを戻せる `F4` キーバインドを追加。

### Changed（変更）
- **`SearchAgent` の完全ステートレス（1問1答）化と `/search` の挙動見直し**:
  - 送信プロンプトの透明性（承認画面の表示内容＝外部送信データの完全一致）を保証し検索過程のトークン浪費を防ぐため、`SearchAgent` を履歴非保持の1問1答へ変更し、`/search <内容>` 実行時の `MaterialStore` への無条件自動蓄積を廃止。
- **デフォルトモデルおよびモデルカタログ抽出基準の更新**:
  - デフォルトモデルを `gemini-4-neon` へ更新し、Gemini 4 シリーズ（`neon`, `carbon`, `argon`, `hydrogen`）のプリセット・エイリアスとバージョン降順ソートを導入。
- **クロスプラットフォーム向けキーバインドの整理**:
  - 端末間で競合しやすい独自ショートカットを整理し、プロンプト送信を `Ctrl+J`、改行を `Enter`、入力欄全選択消去を `F7` ➔ `Backspace`（`Ctrl+Z` / `Ctrl+Y` で Undo / Redo 維持）へ統一。

### Fixed（修正）
- 最小 `80×24` 端末を含む各画面サイズにおける `StatusHeader` バッジ、各カードのボタン行、`PromptTextArea` の自動高さ伸縮、および各モーダルダイアログ（特に `ModelSelectModal` の下部余白）のレイアウト表示を改善。

### Removed（削除）
- `SearchAgent` の連続検索履歴（`search_history`）および `/search` コマンドの旧 `-n` / `--new` オプションを廃止。

---

## [0.2.0] - 2026-11-17

UI基盤を従来のストリーム型コンソールUI（`rich + prompt_toolkit`）から **Textual フルスクリーン TUI** へ完全移行し、操作性・ログ閲覧性・セッション管理機能を大幅に強化しました。

### Added（追加）
- **Textual フルスクリーン TUI (`gemio.tui`)**:
  - 上部常駐ステータスヘッダー、独立スクロール可能な中央対話タイムライン、進行状況＆経過秒数を表示するアクティビティバー、および入力行数に応じて自動伸縮（3〜8行）する下部マルチライン入力欄の4ゾーン画面を導入（最小 `80×24` 端末・256色環境対応）。
- **コマンドパレット (`Ctrl+P`) とクイックショートカット**:
  - スラッシュコマンドを暗記していなくても全機能・承認モード切替・各プリセットモデルへの変更を検索実行できるコマンドパレット（`Ctrl+P`）を追加。
  - `F1`（3タブ構成のヘルプモーダル）、`F2`（AIモデル選択モーダル）、`F3`（承認モード切替）、および入力欄にフォーカスしたまま過去ログを参照できる `PageUp` / `PageDown` スクロールを追加。
- **アプリを終了させない安全なターン中断 (`Esc`)**:
  - AI思考・ツール実行・Web検索中に `Esc` キー（または `[Esc: ターン中断]` ボタン）を押すことで、Gemio 本体プロセスを落とすことなく、現在実行中のターンと稼働中のサンドボックス子プロセスのみを安全に停止して入力待ちへ復帰する機能を追加。
- **新しいスラッシュコマンドとクリップボード連携**:
  - `/copy`（エイリアス: `/cp`、キー: `Ctrl+Y`、および各メッセージカードの `[Copy]` ボタン）: OSC 52 対応により、ローカル端末だけでなく SSH や Dev Container 内からもホストPCのクリップボードへテキストをコピー可能。
  - `/compact [残すターン数]`: 古い対話ターン群をLLMで4項目の構造化サマリへ要約圧縮し、直近ターンを維持したままコンテキスト肥大化を解消。
  - `/rewind [ターン数]`（エイリアス: `/undo`）: Function Calling の整合性を保ったまま、直近の対話ターンを履歴とタイムラインから安全に巻き戻し。
- **UI非依存のアプリケーション制御層 (`gemio.app`) の公開**:
  - `AppConfig`、`GemioController`、`SessionSnapshot`、`SearchOutcome`、`parse_slash_command` 等を新設し、トップレベル `gemio` パッケージから外部Pythonスクリプトでも利用可能に拡張。
- **起動前プリフライト検証**:
  - 非TTY環境（`-it` を付け忘れた `docker exec` やパイプ経由等）での実行検知、およびホスト起動時の `GEMINI_API_KEY` 未設定に対する分かりやすいエラー案内を追加。

### Changed（変更）
- **対話タイムラインの表示改善（生テキスト入力表示 ＆ ツールログ折りたたみ）**:
  - **ユーザー入力プロンプトおよび検索クエリ**は Markdown 変換を行わず、貼り付けたコード断片・記号（`#`, `*`, `__init__.py`, `[tag]`, `<tag>` 等）・インデントを**入力したままの生テキスト**で正確に表示するよう変更。
  - **AIからの最終回答および検索回答**は従来通りシンタックスハイライト付きの Markdown として描画。
  - ターン途中のツール呼び出し・リトライ警告・思考プロセス（Thinking）は折りたたみウィジェット（`▸ Tools (...)`）へ集約し、必要なときだけクリックや `Enter` で展開確認できる形式に変更。
- **モーダル対話画面への刷新**:
  - Human-in-the-loop 承認確認（`Y`/`N`/`A`/`K` 1キー応答対応）、`ask_user` 質問確認（`1`〜`9` 数字キー選択・`0` 自由記述切替対応）、連続実行上限確認、`/sandbox` 診断表（`DataTable`）、`/tokens` 診断表（ワンタッチ `/clear` ボタン付き）、`/model` 選択、トラストモード同意確認、およびコンテナ内起動時のセキュアAPIキーマスク入力をすべて専用モーダル画面（`ModalScreen`）へ刷新。
- **キーボード操作体系の更新**:
  - プロンプト送信: `Ctrl+J` または `Alt+Enter`（従来の `Esc` ➔ `Enter` 操作と互換）
  - 入力欄全消去: `Alt+Backspace`（従来の `Esc` ➔ `Backspace` 操作と互換、`Ctrl+Z` で復元可能）
  - アプリケーション終了: `Ctrl+Q`（または `/exit`, `exit`, `quit`）
- **要求システム要件の明確化**:
  - Windows Terminal、VS Code / Cursor 統合ターミナル、macOS Terminal / iTerm2、Linux 各種端末などのモダンな ANSI / 仮想ターミナル対応環境を対象要件として明文化（※Windows 旧レガシーコンソール `conhost.exe` 単体は非サポート）。

### Fixed（修正）
- `/search` 実行時に通信エラーが発生した場合や、同一内容の検索結果がすでに保持されている場合にも「作業前提資料として新規保持しました」と案内されてしまう問題を修正し、4状態（新規保持・重複スキップ・中断・エラー未保持）を正確に区別して表示するよう改善。

### Removed（削除）
- `prompt_toolkit` パッケージへの依存を削除（標準依存を `google-genai`, `textual`, `rich` に集約）。
- 旧コンソールUIモジュール群（`gemio.cli.ui`、`GemioUI`、`RichConsoleUI`、および旧 `GemioCLI` クラス）を廃止。

---

## [0.1.1] - 2026-11-16

### Changed（変更）
- **システムインストラクションのレイヤー責務分離**:
  - `gemio.core` の標準システムインストラクションから `Project` 固有ツールや CLI 固有コマンド（`/search`）への言及を分離し、`gemio.project` / アプリケーション層から動的に合成する構成へ整理（`gemio.core` 単体をPythonライブラリとして組み込む際の汎用性を向上）。
- **設計ドキュメント管理の整備**（2026-11-17 反映）:
  - `docs/design/` 配下の設計書を3桁連番（ADR形式）に整理し、目次インデックス [`docs/README.md`](./docs/README.md) を新設。

---

## [0.1.0] - 2026-11-16

Gemio の初回プロトタイプ版（Apache License 2.0）をオープンソース公開しました。

### Added（初回公開時の主な機能）
- **用途に応じた2層動作モード**:
  - **基本モード (`Project`)**: サブプロセス実行機能を持たず、指定フォルダ配下に限定した安全なファイル読み書き・幅優先探索（`get_structure`, `find_files`, `search_text`）・Python AST静的構文チェック（`syntax_check`）を提供。
  - **開発者モード (`--dev` / `DeveloperProject`)**: 安全性が検証された Docker コンテナまたは Dev Container 内でのみシェルコマンド（`run_sandbox_command`）を実行。`--network none`（完全オフラインコンテナ）への `docker exec` 委譲、危険なコンテナ構成（`--privileged`, `docker.sock`, `--network host`, ルートマウント）の起動拒否、子プロセス環境変数スクラブ、および `/sandbox` によるマウント・機密キー露出診断を搭載。
- **3段階の承認モードと暴走防止ガードレール**:
  - 通常承認モード（デフォルト）、エディットモード（`--edit` / `/edit`：ファイル作成・編集は自動承認、削除とコマンド実行は都度確認）、トラストモード（`--trust` / `/trust`：事前同意の上で自動承認）の3段階制御。
  - 承認拒否後の無断変更試行を自動遮断する**サーキットブレーカー**、AIから人間に方針を相談する **`ask_user`** ツール、および機密ファイル（`.env`, 秘密鍵, クラウド認証情報等）・`.git/`・既存 `.devcontainer/`・`.gemio/` の常時ハードブロック機構。
- **機密隔離型 Web 検索連携 (`/search`, `/s`)**:
  - ローカルの対話履歴やソースコードを検索APIへ一切送信せず、Google Search Grounding で取得した最新情報を「作業前提資料（`MaterialStore`）」としてSHA-256ハッシュ管理で保持・プロンプト先頭へ自動注入。
- **セッション・モデル管理と自動エラー回復**:
  - HTTP 503 / 429 等の指数バックオフ自動リトライとロール整合性保護、`/tokens` によるコンテキスト・累積トークン診断、`/clear` セッションリセット、および `/model` による Gemini モデルの動的切り替え。
- **プロジェクト拡張機構 (Skills & カスタムツール)**:
  - `.gemio/skills/*/SKILL.md` による専門手順書の段階的開示（`activate_skill`）、`.gemio/tools/*.py` からのカスタムツール読み込み、および実験的なオンデマンド動的ツールセット機能（`--dynamic-tools` / `request_tools`）。
- **ドキュメント & テストスイート**:
  - エンドユーザー向けおよびコントリビューター向けマニュアル一式（[`manuals/01`〜`09`](./manuals/README.md)）、標準サンドボックス構成（`Dockerfile`, `compose.yaml`）、およびオフライン実行可能な単体テストスイートを同梱。

[0.5.0]: https://github.com/koyama-hiro-15/gemio/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/koyama-hiro-15/gemio/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/koyama-hiro-15/gemio/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/koyama-hiro-15/gemio/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/koyama-hiro-15/gemio/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/koyama-hiro-15/gemio/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/koyama-hiro-15/gemio/releases/tag/v0.1.0
