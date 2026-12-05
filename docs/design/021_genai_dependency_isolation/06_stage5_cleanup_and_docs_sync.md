# #021-06 Stage 5 詳細設計・完了記録：レガシー互換整理 ＆ ドキュメント同期

**作成日:** 2026年12月05日  
**最終更新日:** 2026年12月05日  
**ステータス:** 実装完了（現行）  
**対象システム:** `src/gemio/core/client.py`, `src/gemio/__init__.py`, `pyproject.toml`, `tests/test_core_client_and_models.py`, `tests/test_core_tools_and_prompts.py`, `manuals/07_ARCHITECTURE_REFERENCE.md`, `manuals/08_CONTRIBUTING_GUIDE.md`, `docs/README.md`, `docs/PROJECT_SUMMARY.md`, `CHANGELOG.md`, `README.md`  

### 【要約】
`#021`（`google-genai` 依存の局所化およびテスト非依存化リファクタリング）の最終段階である **Stage 5** の整理方針および実施記録です。Stage 1〜4 の段階移行のために一時維持していた `GenAIClient.generate_content()` および `count_tokens()` の生 `types.Content` 直接受理経路を完全撤去して中立 `LLMClient` 契約（`generate()`, `count_tokens(Sequence[ChatMessage])`）へ一本化し、パッチバージョンを `v0.4.1` へ更新した上で、アーキテクチャ仕様書・開発ガイド・設計書インデックス・開発履歴サマリーを最新状態へ同期して `#021` を完了しました。

---

## 1. Stage 5 の目的と確定方針

### 1.1 レガシー互換整理の方針確定
Stage 4 完了時点で、`src/gemio/` プロダクションコード内の `GenAIClient.generate_content()` 呼び出し箇所は **0 箇所**、`tests/` 内でも `tests/test_core_client_and_models.py` の 2 箇所のみとなっていました。これを受け、将来の `#022`（OpenAI 互換実装）を見据えたインターフェースの明快さと保守性向上を優先し、以下の方針を確定・実施しました。

1. **`GenAIClient.generate_content()` の廃止・削除**:
   * `GenAIClient` のコンテンツ生成 API を `LLMClient.generate(messages: Sequence[ChatMessage], config: GenerationConfig | None, ...) -> LLMResponse` のみに一本化し、旧 `generate_content()` メソッド（および `generate()` との重複実装）を完全に削除しました。
2. **`GenAIClient.count_tokens()` のシグネチャ一本化**:
   * Stage 1〜2 の移行期のために残していた `types.Content` 直接受理分岐を撤去し、`LLMClient.count_tokens` 契約に完全一致する `messages: Sequence[ChatMessage]` 一本化へ整理しました。
3. **SDK 境界テスト（`tests/test_core_client_and_models.py`）の同期**:
   * `generate_content()` / `types.Content` 直接渡しを使っていたテストケース（リトライ・Thinking 400フォールバック・`count_tokens`）をすべて `client.generate([ChatMessage.user(...)], ...)` / `client.count_tokens([ChatMessage.user(...)], ...)` へ統一しました。

### 1.2 パッチバージョン更新（`v0.4.0` ➔ `v0.4.1`）
`manuals/08_CONTRIBUTING_GUIDE.md` のバージョニング方針（振る舞い不変の内部リファクタリングはパッチ更新）に基づき、バージョン番号を **`0.4.1`** へ更新しました。

---

## 2. 変更ファイルおよび同期内容一覧

| 対象ファイル | 変更内容 |
| :--- | :--- |
| `src/gemio/core/client.py` | `GenAIClient.generate_content()` を削除。`count_tokens()` を `Sequence[ChatMessage]` へ一本化。 |
| `tests/test_core_client_and_models.py` | リトライ・Thinking 400フォールバック・`count_tokens` テストを `generate()` / `ChatMessage` へ一本化。 |
| `pyproject.toml`, `src/gemio/__init__.py`, `tests/test_core_tools_and_prompts.py`, `README.md`, `CHANGELOG.md` | パッチバージョン `0.4.1` への同期更新および `#021` 変更点の記録。 |
| `docs/design/021_genai_dependency_isolation/{README,01_impact_and_module_plan}.md` | Stage 5 完了および `#021` 全体のステータスを `実装完了（現行）` へ更新。 |
| `docs/README.md` | `#021` のステータスを `✅ 実装完了（現行）` へ更新し、更新履歴を追記。 |
| `manuals/07_ARCHITECTURE_REFERENCE.md` | `llm_types.py` / `llm_client.py` / `LLMClient` / `FakeLLMClient` / `client_factory` DI・`core/client.py` 境界局所化・`__version__ = "0.4.1"` を反映。 |
| `manuals/08_CONTRIBUTING_GUIDE.md` | AST 境界ガード規約、`FakeLLMClient` 非依存テスト作成鉄則、および全15テストモジュール構成へ同期。 |
| `docs/PROJECT_SUMMARY.md` | 末尾に 2026年12月05日（`v0.4.1` / `#021` 完了）の作業サマリーを追記。 |

---

## 3. 完了検証結果

1. 変更・確認した Python モジュールに対する `syntax_check` 正常通過。
2. `pytest -q` により AST 境界ガードテスト（`tests/test_architecture_boundaries.py`）を含む全 159 件のテスト 100% PASS。
3. `#021` 完了条件達成により、後続の `#022`（OpenAI 互換クライアント実装）設計・実装へ安全に着手可能な状態を確認。

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-12-05 | AI Agent | 実装完了（現行） | 初版作成。`GenAIClient.generate_content()` 廃止・`generate()` 一本化、`v0.4.1` 更新、ドキュメント同期、および全 159 件のテスト PASS を反映。 |
