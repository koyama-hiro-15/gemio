# #021 google-genai 依存の局所化およびテスト非依存化リファクタリング 全体計画

**作成日:** 2026年11月30日  
**最終更新日:** 2026年12月05日  
**ステータス:** 実装完了（現行）  
**対象システム:** `src/gemio/core/`, `src/gemio/app/`, `src/gemio/__init__.py`, `tests/`  

### 【要約】
将来の OpenAI 互換クライアント実装（別設計 `#022` として後続着手予定）に先立ち、既存のユーザー向け振る舞いを一切変えずに **プロダクションコードに分散している `google-genai` 依存を `src/gemio/core/client.py` の1ファイルへ局所化** し、あわせて **テストスイートの大半を `google-genai` 非依存のフェイククライアント基盤へ抽象化** する段階的リファクタリング計画です。

---

## 1. 背景とスコープ定義

### 1.1 なぜ新機能追加より先にリファクタリングを独立実施するのか
* 現行コードベースでは、`google.genai.types` への直接依存が `core/client.py` だけでなく `core/agent.py` および `core/context/{history,session,compactor}.py` に分散しており、テストも全12ファイル中8ファイル以上が `google.genai.types` または `patch("...genai.Client")` に結合している。
* この状態で OpenAI 互換機能（CLIオプション・設定・スキーマ変換・OpenAI通信）を同時に導入すると変更影響が肥大化し、回帰不具合の切り分けが極めて困難になる。
* そのため **`#021` は「振る舞い不変の純粋リファクタリング」に専念**し、全テスト通過＋AST境界ガード確立で完了させた後、改めて `#022` で OpenAI 互換実装を設計・導入する。

### 1.2 `#021` のスコープ（やること / やらないこと）
* **✅ `#021` で実施すること（In Scope）**:
  1. プロバイダ非依存の中立ドメイン型（`src/gemio/core/llm_types.py`）および抽象クライアント・使用量追跡モジュール（`src/gemio/core/llm_client.py`：`LLMClient`, `TokenUsageTracker`）の新設（案B：先取り分離）
  2. `GenAIClient(LLMClient)` の SDK 変換境界確立（`core/client.py` からの後方互換再エクスポート含む）
  3. `core/agent.py`・`core/context/{history,session,compactor}.py` からの `google.genai` 依存完全撤去
  4. `GemioController` へのクライアント生成 DI（`client_factory`）導入
  5. テスト共通フェイク（`FakeLLMClient`）の整備と、SDK境界テスト以外の全テストの `google.genai` 非依存化
  6. AST静的検査テストによるアーキテクチャ境界の機械的固定
* **⛔ `#021` では実施しないこと（Out of Scope ➔ 後続 `#022` で設計・実装）**:
  * OpenAI 互換クライアント本体（`OpenAICompatClient`）の実装・通信ライブラリ選定
  * Python Callable ➔ JSON Schema 変換器（`core/tools/schema.py`）の実装
  * CLI オプション（`--provider`, `--base-url`）や `AppConfig` / `SessionSnapshot` のマルチプロバイダ設定追加
  * `core/models.py` や TUI モーダル（`ApiKeyModal`, `ModelSelectModal`, `WelcomeBanner` 等）のマルチプロバイダ対応・文言変更

---

## 2. リファクタリング基本原則（不変条件）

1. **振る舞い不変（Behavior-Preserving）**: CLI オプション・TUI 画面・Gemini API への実送信仕様（Thinking / Function Calling / 指数バックオフリトライ / トークン集計 / `/compact` トークン再計測）を一切変更しない。
2. **毎ステージ全テスト PASS（Green-to-Green）**: すべての Stage 完了時点で `pytest` が 100% パスし、いつでも安全にレビュー・コミットできる粒度を保つ。
3. **既存公開APIの後方互換維持**: `from gemio import GenAIClient` や `from gemio.core.client import GenAIClient, TokenUsageTracker`、および既存の4層単方向依存（`cli` ➔ `tui` ➔ `app` ➔ `project` ➔ `core`）を維持する。
4. **Gemini 固有メタデータの無損失保持**: 中立型導入時に Gemini Thinking モデルの `thought_signature` 等のパート付帯情報を失わないよう、`ChatMessage` に不透明メタデータ（`provider_payload`）の往復経路を設ける。

---

## 3. 段階的リファクタリング全体計画（Stage 0 〜 Stage 5）

**Parallel Change（Expand & Contract）** 方式を採用し、前半（Stage 1〜2）で無破壊に新基盤を追加、中盤（Stage 3）で Core 層を切り替え、後半（Stage 4〜5）でテスト全面非依存化・AST固定・仕上げを行います。

| Stage | 段階名 | 主な作業内容 | 主な対象ファイル | 完了基準（Exit Criteria） | 状態 |
| :---: | :--- | :--- | :--- | :--- | :---: |
| **Stage 0** | **影響範囲調査 ＆ 計画策定** | `google.genai` 依存箇所の全量棚卸し、モジュール・クラス別対応一覧、段階計画の確定 | `docs/design/021_genai_dependency_isolation/` | 影響範囲と全 Stage の境界・完了条件が合意されている | ✅ 確定 |
| **Stage 1** | **中立型・抽象クライアント・SDK変換層・テストフェイク導入** *(完全無破壊)* | ・`core/llm_types.py` 新設（SDK非依存の中立メッセージ/ツール呼び出し/設定/レスポンス/使用量型）<br>・`core/llm_client.py` 新設（案B：`LLMClient(ABC)` と中立 `TokenUsage` 対応 `TokenUsageTracker` を分離配置し、`core/client.py` で再エクスポート）<br>・`GenAIClient(LLMClient)` に中立API `generate()` / `count_tokens()` 中立対応および `google.genai.types` 相互変換を集約<br>・テスト用 `FakeLLMClient` 新設<br>・SDK変換の境界テスト追加 | `src/gemio/core/llm_types.py` *(新)*<br>`src/gemio/core/llm_client.py` *(新)*<br>`src/gemio/core/client.py`<br>`tests/helpers/fake_client.py` *(新)*<br>`tests/test_core_llm_types.py` *(新)*<br>`tests/test_core_client_and_models.py` | ・既存プロダクションの挙動変更ゼロ<br>・`core/{llm_types,llm_client}.py` の SDK 非依存 AST テスト PASS<br>・既存全テスト + 新規テスト 100% PASS | ✅ 実装完了 |
| **Stage 2** | **App層クライアント生成の DI 化 ＆ 公開API整備** *(無破壊)* | ・`GemioController` の `self.ai_client` 型注釈を `LLMClient \| None` へ緩和し、`client_factory` DI 引数を追加（省略時は従来通り `GenAIClient` を生成）<br>・`core/__init__.py` / `gemio/__init__.py` に `LLMClient` および `llm_types` シンボルを公開 | `src/gemio/app/controller.py`<br>`src/gemio/core/__init__.py`<br>`src/gemio/__init__.py`<br>`tests/test_app_controller_and_commands.py` | ・`GemioController` へ `FakeLLMClient` を `genai.Client` モックなしで注入できる<br>・`gemio/__init__.py` の UI 非依存 AST テスト維持<br>・既存全テスト + DI テスト 100% PASS | ✅ 実装完了 |
| **Stage 3** | **Core層（`context` / `agent`）の脱 `google.genai` 移行 ＆ Coreテスト非依存化** | ・`history.py`, `session.py`, `compactor.py`, `agent.py` から `google.genai` import を完全削除し、`ChatMessage` / `GenerationConfig` / `LLMResponse` / `LLMClient.generate()` へ全面移行<br>・`test_core_context.py`, `test_core_agent_chat.py`, `test_core_skills_and_dynamic_tools.py` を `FakeLLMClient` + `ChatMessage` へ全面移行<br>・App/TUI テストのうち `ChatTurn.contents`・`generate_content` を直接触る箇所を同期更新 | `src/gemio/core/context/{history,session,compactor}.py`<br>`src/gemio/core/agent.py`<br>`tests/test_core_context.py`<br>`tests/test_core_agent_chat.py`<br>`tests/test_core_skills_and_dynamic_tools.py`<br>*(他 App/TUI テストの同期箇所)* | ・**`src/gemio/` 内で `google` を import するファイルが `core/client.py` の1ファイルのみ**<br>・Core テスト3ファイルから `google.genai` import ゼロ<br>・全テスト 100% PASS | ✅ 実装完了 |
| **Stage 4** | **App/CLI/TUI/ツールテスト全面非依存化 ＆ AST境界ガード確立** | ・`test_app_controller_and_commands.py`, `test_cli_main.py`, `test_tui_app.py`, `test_tui_modals.py`, `test_tui_links_and_redraw.py`, `test_example_tavily_tools.py` から残存する `patch("...genai.Client")` / `types.*` を完全撤去し、`client_factory` + `FakeLLMClient` 等へ統一<br>・分離される SDK 結合確認（`models.get()` / APIキー未設定時 `ValueError` 透過 / `FunctionDeclaration.from_callable` スキーマ互換）を `test_core_client_and_models.py` へ補完<br>・AST静的ガードテストを新設し、プロダクション・テスト双方の `google` 依存境界および 4層単方向依存を機械的に強制 | `tests/test_app_controller_and_commands.py`<br>`tests/test_cli_main.py`<br>`tests/test_tui_app.py`<br>`tests/test_tui_modals.py`<br>`tests/test_tui_links_and_redraw.py`<br>`tests/test_example_tavily_tools.py`<br>`tests/test_core_client_and_models.py`<br>`tests/test_architecture_boundaries.py` *(新)* | ・**`tests/` で `google` を import するファイルが SDK 境界テスト（`test_core_client_and_models.py`）の 1 ファイルのみ**<br>・AST 境界ガードテスト含む全テスト 100% PASS | ✅ 実装完了 |
| **Stage 5** | **レガシー互換整理 ＆ ドキュメント同期（`#021` 完了）** | ・`GenAIClient` 内の旧 `generate_content()` および `count_tokens()` の生 `types.Content` 直接受理経路を完全撤去し `generate()` へ一本化<br>・パッチバージョンを `v0.4.1` へ更新<br>・`manuals/07_ARCHITECTURE_REFERENCE.md`, `manuals/08_CONTRIBUTING_GUIDE.md`, `docs/README.md`, `docs/PROJECT_SUMMARY.md`, `CHANGELOG.md`, `README.md` を最新構造へ同期 | `src/gemio/core/client.py`<br>`tests/test_core_client_and_models.py`<br>`pyproject.toml` / `src/gemio/__init__.py`<br>`manuals/07_ARCHITECTURE_REFERENCE.md`<br>`manuals/08_CONTRIBUTING_GUIDE.md`<br>`docs/README.md`<br>`docs/PROJECT_SUMMARY.md` | ・全テスト（159件）100% PASS<br>・`#021` 完了（次タスク `#022` OpenAI互換実装の設計へ着手可能） | ✅ 実装完了 |

---

## 4. 本ディレクトリ配下の個別設計書一覧

各 Stage の実装着手前に、対応する個別設計書を作成・合意してからコード変更を進めます。

| 連番 | ファイル名 | 対応 Stage | 内容 | ステータス |
| :---: | :--- | :---: | :--- | :---: |
| **00** | [`README.md`](./README.md) | 全体 | リファクタリング全体計画・スコープ・段階ロードマップ・目次（本ファイル） | 実装完了（現行） |
| **01** | [`01_impact_and_module_plan.md`](./01_impact_and_module_plan.md) | Stage 0 | 影響範囲の全量調査およびモジュール・クラス・テスト別の必要対応一覧 | 確定（運用中） |
| **02** | [`02_stage1_llm_types_and_client_boundary.md`](./02_stage1_llm_types_and_client_boundary.md) | Stage 1 | `core/llm_types.py`・`core/llm_client.py`・`GenAIClient` 変換層・`FakeLLMClient` 詳細設計 | 実装完了（現行） |
| **03** | [`03_stage2_app_client_di.md`](./03_stage2_app_client_di.md) | Stage 2 | `GemioController` の `client_factory` DI 設計と公開API整理 | 実装完了（現行） |
| **04** | [`04_stage3_core_decoupling.md`](./04_stage3_core_decoupling.md) | Stage 3 | `core/context/`・`core/agent.py` の中立型移行と Core テスト移行詳細設計 | 実装完了（現行） |
| **05** | [`05_stage4_test_decoupling_and_ast_guards.md`](./05_stage4_test_decoupling_and_ast_guards.md) | Stage 4 | App/CLI/TUI/ツールテスト全面非依存化と AST 境界ガードテスト設計 | 実装完了（現行） |
| **06** | [`06_stage5_cleanup_and_docs_sync.md`](./06_stage5_cleanup_and_docs_sync.md) | Stage 5 | `generate_content()` 廃止・`generate()` 一本化・`v0.4.1` 更新・ドキュメント同期記録 | 実装完了（現行） |

---

## 5. 各 Stage の依存関係と進行フロー

```text
Stage 0 (影響調査・計画確定)
   │
   ▼
Stage 1 (llm_types + LLMClient + GenAIClient変換層 + FakeLLMClient) [無破壊]
   │
   ▼
Stage 2 (GemioController client_factory DI + 公開API) [無破壊]
   │
   ▼
Stage 3 (core/context & core/agent 脱google.genai + Coreテスト非依存化)
   │      ※この時点でプロダクションの google.genai 依存は core/client.py のみ
   ▼
Stage 4 (App/CLI/TUI テスト全面非依存化 + AST境界ガードテスト導入)
   │      ※この時点でテストの google.genai 依存も SDK境界テストのみ
   ▼
Stage 5 (互換整理・ドキュメント同期 ➔ #021 完了)
   │
   ▼
[別タスク] #022 OpenAI互換クライアント設計・実装へ
```

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-11-30 | AI Agent | ドラフト | 計画構成を案B（`#021` を google-genai 依存局所化およびテスト非依存化リファクタリング専用として分離、OpenAI互換実装は後続 `#022` で別途設計）へ刷新し、Stage 0〜5 の段階的リファクタリング計画を策定。 |
| 2026-12-01 | AI Agent | 設計中（Stage 0 確定・Stage 1 設計完了） | Stage 0 計画を確定し、`LLMClient` / `TokenUsageTracker` の `core/llm_client.py` 先取り分離方針（案B）を反映。Stage 1 詳細設計書 `02_stage1_llm_types_and_client_boundary.md` を作成。 |
| 2026-12-01 | AI Agent | 実装中（Stage 1 完了） | Stage 1 の実装およびテスト（150件 PASS）完了を反映。 |
| 2026-12-03 | AI Agent | 実装中（Stage 2 設計完了） | Stage 2 詳細設計書 `03_stage2_app_client_di.md` を作成。 |
| 2026-12-03 | AI Agent | 実装中（Stage 2 完了） | Stage 2 の実装およびテスト（153件 PASS）完了を反映。 |
| 2026-12-03 | AI Agent | 実装中（Stage 3 設計完了） | Stage 3 詳細設計書 `04_stage3_core_decoupling.md` を作成。 |
| 2026-12-03 | AI Agent | 実装中（Stage 3 完了） | Stage 3 の実装（`src/gemio/` の `google.genai` 依存を `core/client.py` のみに局所化、Coreテスト3本非依存化、全153件 PASS）を反映。 |
| 2026-12-04 | AI Agent | 実装中（Stage 3 完了・Stage 4 設計完了） | Stage 4 詳細設計書 `05_stage4_test_decoupling_and_ast_guards.md` を作成（`test_tui_links_and_redraw.py`・`test_example_tavily_tools.py` 含む 6 ファイルの非依存化、SDK境界補完、および `test_architecture_boundaries.py` でテスト側 `google` import を `test_core_client_and_models.py` の 1 ファイルのみへ厳格化する AST ガード設計）。 |
| 2026-12-04 | AI Agent | 実装中（Stage 4 完了） | Stage 4 の実装（6テストファイルの脱 `google.genai` 移行、`test_core_client_and_models.py` 境界補完、`tests/test_architecture_boundaries.py` 新設、全 159 件 PASS）を反映。 |
| 2026-12-05 | AI Agent | 実装完了（現行） | Stage 5 の完了（`generate_content()` 廃止・`generate()` 一本化、`v0.4.1` 更新、`06_stage5_cleanup_and_docs_sync.md` 作成、ドキュメント同期、全 159 件 PASS）を反映。 |
