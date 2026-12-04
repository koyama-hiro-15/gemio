# #021-05 Stage 4 詳細設計書：App/CLI/TUI/ツールテスト全面非依存化 ＆ AST境界ガード確立

**作成日:** 2026年12月04日  
**最終更新日:** 2026年12月04日  
**ステータス:** 実装完了（現行）  
**対象システム:** `tests/test_app_controller_and_commands.py`, `tests/test_cli_main.py`, `tests/test_tui_app.py`, `tests/test_tui_modals.py`, `tests/test_tui_links_and_redraw.py`, `tests/test_example_tavily_tools.py`, `tests/test_core_client_and_models.py`, `tests/test_architecture_boundaries.py` *(新設)*  

### 【要約】
`#021`（`google-genai` 依存の局所化およびテスト非依存化リファクタリング）の **Stage 4** 詳細設計です。Stage 3 まででプロダクションコード（`src/gemio/`）の `google.genai` 依存を `src/gemio/core/client.py` のみに局所化し Core テスト 3 本の非依存化を完了したことに続き、本 Stage 4 では **App / CLI / TUI / ツールテスト 6 ファイルに残存する `google.genai` インポートおよび `patch("gemio.core.client.genai.Client")` モックをすべて撤去** します。これにより、テストスイート側の `google.genai` 依存も SDK 境界テストである **`tests/test_core_client_and_models.py` の 1 ファイルのみ** へ局所化し、あわせてプロダクション・テスト双方の依存境界と 4 層単方向アーキテクチャを機械的に強制する **AST 境界ガードテスト（`tests/test_architecture_boundaries.py`）** を新設します。

---

## 1. Stage 4 の目的と完了基準（Exit Criteria）

### 1.1 位置づけ（Boundary Enforcement フェーズ）
プロダクションコードを変更せず（`src/gemio/` は Stage 3 完了状態を維持）、テストスイート全体の `google.genai` 結合を断ち切るとともに、将来の機能追加（`#022` OpenAI 互換実装や拡張ツールの追加等）で境界違反が再発しないように静的検査（AST ガード）を CI / `pytest` へ組み込む段階です。

### 1.2 完了基準（Exit Criteria）
1. **`tests/` 配下で `google`（`import google...` / `from google...`）をインポートするファイルが SDK 境界テスト（`tests/test_core_client_and_models.py`）の 1 ファイルのみ** であること（プロダクションの `src/gemio/core/client.py` と完全対称）。
2. **`tests/` 配下から `patch("gemio.core.client.genai.Client")` 等の `genai` 文字列モックが完全撤去** されていること（許可済み境界テストおよび境界ガードテスト自身の定義を除く）。
3. App / CLI / TUI / ツールテスト 6 ファイル（`test_app_controller_and_commands.py`, `test_cli_main.py`, `test_tui_app.py`, `test_tui_modals.py`, `test_tui_links_and_redraw.py`, `test_example_tavily_tools.py`）が `FakeLLMClient` / CLI 抽象境界 / Python 標準 `inspect.signature` ベースで 100% PASS すること。
4. 分離された SDK 境界結合点（`GenAIClient.supports_thinking()` の `models.get()` 経路と `v1beta` フォールバック、`GenAIClient()` の API キー未設定時 `ValueError` 透過、および型注釈付きツール関数の `types.FunctionDeclaration.from_callable` スキーマ生成互換）が `tests/test_core_client_and_models.py` で検証されていること。
5. 新設する `tests/test_architecture_boundaries.py` が PASS し、全テストスイートが 100% PASS すること。

---

## 2. 残存テスト依存の棚卸しと移行設計

現行テストスイートを調査した結果、非境界テストにおける `google.genai` 関連の残存箇所は以下の **6 ファイル（計 27 箇所の `patch("gemio.core.client.genai.Client")` ＋ 3 箇所の `from google.genai import types`）** です。

| 対象ファイル | 残存している `google.genai` 依存 | 移行方針 |
| :--- | :--- | :--- |
| `tests/test_app_controller_and_commands.py` | `patch("gemio.core.client.genai.Client")` 5箇所 | 全 5 テストへ `FakeLLMClient.make_factory()` を注入 |
| `tests/test_cli_main.py` | `patch("gemio.core.client.genai.Client")` 5箇所 | `create_controller_from_args` エラーモック 1 箇所 ＋ テスト側 `GemioController` ファクトリ注入ラッパー 4 箇所 |
| `tests/test_tui_app.py` | `from google.genai import types` 1箇所、`patch(...)` 6箇所 | 5 箇所を `FakeLLMClient.make_factory()` へ置換、Thinking テストを `FakeLLMClient(supports_thinking_default=True)` へ移行 |
| `tests/test_tui_modals.py` | `from google.genai import types` 1箇所、`patch(...)` 6箇所 | 5 箇所を `FakeLLMClient.make_factory()` へ置換、`ModelSelectModal` テストを `FakeLLMClient(available_models=[...])` へ移行 |
| `tests/test_tui_links_and_redraw.py` | `patch("gemio.core.client.genai.Client")` 5箇所 | 全 5 箇所を `FakeLLMClient.make_factory()` へ置換 |
| `tests/test_example_tavily_tools.py` | `from google.genai import types` 1箇所（`FunctionDeclaration.from_callable`） | `inspect.signature` による公開パラメータ・内部引数非露出検証へ移行し `google.genai` 完全撤去 |

---

### 2.1 `tests/test_app_controller_and_commands.py`
残存する 5 箇所の `with patch("gemio.core.client.genai.Client"):` をすべて `client_factory=FakeLLMClient.make_factory(...)` へ置換します。

1. **`test_controller_deferred_api_key_and_trust_consent_lifecycle`**:
   * `created: list[FakeLLMClient] = []` と `factory = FakeLLMClient.make_factory(created_clients=created)` を `GemioController(cfg, client_factory=factory)` へ渡す。
   * `ctrl.set_api_key("DUMMY_CONTAINER_KEY")` 実行後に `len(created) == 1` および `created[0].init_api_key == "DUMMY_CONTAINER_KEY"` を検証する（`--trust` の同意フローおよび未設定時 `RuntimeError` 検証は不変）。
2. **`test_controller_materials_management_and_secret_blocking`**:
   * `GemioController(cfg, interaction_handler=mock_handler, client_factory=FakeLLMClient.make_factory())`
3. **`test_controller_has_no_builtin_web_search_tools_and_includes_external_info_rule`**:
   * `GemioController(cfg, client_factory=FakeLLMClient.make_factory())`
4. **`test_controller_tofu_project_tools_secrets_quota_and_toolset_management`**:
   * `ctrl1`, `ctrl2`, `ctrl3` のすべてに `client_factory=FakeLLMClient.make_factory()` を渡す。
5. **`test_controller_local_file_preview_security_and_truncation`**:
   * `GemioController(cfg, client_factory=FakeLLMClient.make_factory())`

---

### 2.2 `tests/test_cli_main.py`
プロダクションコード（`src/gemio/cli/main.py`）は一切変更せず、CLI 層の責務（引数解析・TTY 検証・例外の終了コード変換・`GemioApp` 起動・`controller.close()`・システム指示合成）を `google.genai` 非依存で検証します。

1. **`test_cli_preflight_rejects_non_tty_invalid_dir_security_error_and_missing_api_key`（ケース 4）**:
   * 従来: `patch("gemio.core.client.genai.Client", side_effect=ValueError("Missing key inputs argument!"))`
   * 移行後: `patch("gemio.cli.main.create_controller_from_args", side_effect=ValueError("Missing key inputs argument!"))`
   * 理由: `run_cli()` の責務は `create_controller_from_args()` から API キー関連の `ValueError` を受け取った際に `GEMINI_API_KEY` 設定案内を `stderr` へ出して終了コード `1` を返すことにあるため、境界を `create_controller_from_args` に置くことで CLI 責務を純粋検証できる。
   * なお、「実際に `GenAIClient()` が API キー未設定時に `ValueError` を透過すること」は 2.7 の通り `tests/test_core_client_and_models.py` で担保する。
2. **`test_cli_runs_gemio_app_propagates_exit_code_and_closes_controller`（2 箇所）**:
   * テストファイル内に軽量ヘルパー `_patch_cli_fake_controller(created_clients)` を用意し、`gemio.cli.main.GemioController` を「元の `GemioController` へ `client_factory=FakeLLMClient.make_factory(created_clients=created_clients)` を付与して呼び出すラッパー」でパッチする。
   * これにより `run_cli()` ➔ `create_controller_from_args()` ➔ `AppConfig.from_namespace()` ➔ 実 `GemioController` 構築 ➔ `GemioApp` 注入 ➔ `finally: controller.close()` の一連の実コードパスを通しつつ、`created_clients[0].closed is True` まで確認できる。
3. **`test_controller_from_args_composes_system_instructions`（2 箇所）**:
   * 同様に `_patch_cli_fake_controller()` 下で `create_controller_from_args(parse_args(...))` を呼び出し、通常プロジェクトおよび `--dev` モードのシステム指示合成を検証する。

---

### 2.3 `tests/test_tui_app.py`
ファイル冒頭の `from google.genai import types` を削除し、残存する 6 テストを移行します。

1. 単純モック 5 テスト（`test_tui_layout_80x24_and_composer_keybindings`, `test_slash_commands_header_updates_and_materials_management`, `test_phase1_layout_header_copy_buttons_collapsible_and_composer_height`, `test_composer_scrolls_immediately_on_newline_at_max_height`, `test_composer_multiline_paste_undo_and_redo_without_crash`）:
   * `patch("gemio.core.client.genai.Client")` を削除し、`GemioController(cfg, client_factory=FakeLLMClient.make_factory())` へ置換。
2. **`test_thinking_model_enables_thoughts_and_displays_in_activity_group`**:
   * 移行前: `mock_sdk.models.get` と `mock_sdk.models.generate_content` をモックして `thinking_config` と `ActivityGroup` 表示を同時検証。
   * 移行後:
     ```python
     created: list[FakeLLMClient] = []
     factory = FakeLLMClient.make_factory(
         created_clients=created,
         supports_thinking_default=True,
         responses=[
             LLMResponse(
                 text="最終的な結論です。",
                 thoughts=["問題を段階的に整理します。"],
             )
         ],
     )
     ctrl = GemioController(cfg, client_factory=factory)
     ```
   * 検証項目:
     * `created[0].generate_calls[0].config.include_thoughts is True`（TUI ➔ Controller ➔ ChatAgent が `supports_thinking()` に応じて `GenerationConfig(include_thoughts=True)` を構築・送信すること）
     * `ActivityGroup` が表示され、`ag.thought_count == 1`、`Thinking (1)` タイトル、`assistant_card.response_text == "最終的な結論です。"` であること（重複表示なし）。

---

### 2.4 `tests/test_tui_modals.py`
ファイル冒頭の `from google.genai import types` を削除し、残存する 6 テストを移行します。

1. 単純モック 5 テスト（`test_startup_onboarding_chain_api_key_trust_and_sandbox_danger_alert`, `test_help_model_tokens_modals_and_command_palette`, `test_modals_fit_content_height_and_keep_buttons_visible`, `test_materials_modal_diagnosis_sanitization_add_and_remove`, `test_materials_modal_multiline_paste_undo_and_redo_without_crash`）:
   * `patch("gemio.core.client.genai.Client")` を削除し、`client_factory=FakeLLMClient.make_factory(...)` へ置換。
   * `test_startup_onboarding_...` では `created_clients=created` を渡し、`ApiKeyModal` 確定後に `len(created) == 1` かつ `created[0].init_api_key == "DUMMY_ENTERED_API_KEY"` となることも検証する。
2. **`test_model_select_modal_fetches_dynamic_catalog_and_fills_dialog_without_bottom_gap`**:
   * 移行前: `mock_sdk.models.list.return_value = [types.Model(...), ...]` で SDK フィルタリングと `ModelSelectModal` 描画を同時検証。
   * 移行後: `FakeLLMClient.make_factory(available_models=[...])` に 3 件の `ModelInfo`（`gemini-4-carbon` `[Think] [2M]`, `gemini-4-neon` `[Think] [1M]`, `gemini-3.8-flash` `[1M]`）を渡して起動する。
   * 検証項目:
     * `F2` 押下後に `ctrl.has_cached_models` が `True` になり、`OptionList` に 3 件が 1 行ずつ（`virtual_size.height == 3`）描画され、下部余白 `bottom_gap == 0` であること。
     * 各行のバッジ（`[Think]`, `[2M]`）表示、`'1'` キーでの `gemini-4-carbon` 選択、および直接入力欄からの `gemini-flash-latest` 切替が正常動作すること。

---

### 2.5 `tests/test_tui_links_and_redraw.py`
残存する 5 箇所の `patch("gemio.core.client.genai.Client")` をすべて撤去し、`GemioController(..., client_factory=FakeLLMClient.make_factory())` へ移行します。

1. `test_tui_web_link_click_copy_browser_and_in_container_disable`（通常起動・`in_container` 起動の 2 箇所）
2. `test_tui_local_file_link_preview_external_and_secret_block`
3. `test_modals_markdown_links_are_intercepted_by_gemio_app`
4. `test_redraw_screen_four_entry_points_and_footer_layout_80x24`

---

### 2.6 `tests/test_example_tavily_tools.py`
拡張ツールのテストが特定プロバイダ SDK（`google.genai`）へ結合する前例を断つため、ファイル冒頭の `from google.genai import types` を完全撤去します。

* **変更対象**: `test_tavily_example_loader_compatibility_and_genai_schema` ➔ `test_tavily_example_loader_compatibility_and_signatures` へ整理。
* **ステップ 4 の移行内容**:
  * 従来: `types.FunctionDeclaration.from_callable(client=fake_api_client, callable=fn)` で `props` に `ctx`, `api_key`, `cancel_event` が含まれないことを確認。
  * 移行後: Python 標準の `inspect.signature(fn).parameters` を用いて、以下を `google.genai` 非依存で直接検証する（`test_core_tools_and_prompts.py` と同方針）：
    1. `ctx`, `api_key`, `cancel_event` 等の内部引数が関数シグネチャへ露出していないこと。
    2. `tavily_search` / `tavily_extract` が期待する公開パラメータ群（`query`, `search_depth`, ... / `urls`, `query`, ...）および戻り値型注釈（`str`）を正確に保持していること。
* **SDK 変換互換の担保**: 「Python 関数（`str | None`, `list[str] | None`, `int`, `bool` を持つ汎用ツール関数）から `google.genai.types.FunctionDeclaration.from_callable` でスキーマ生成できること」自体は、SDK 境界テストである `tests/test_core_client_and_models.py`（2.7）へ集約する。

---

### 2.7 `tests/test_core_client_and_models.py`（SDK 境界テスト補完）
他テストからの `google.genai` 撤去に伴い、SDK 境界側の以下の 3 観点を境界テストとして補完・集約します。

1. **`GenAIClient.supports_thinking()` の単一モデル取得経路（`models.get()` + `v1beta` フォールバック + キャッシュ）**:
   * 未キャッシュモデルに対して `supports_thinking()` を呼んだ際、まず `v1beta` 設定付きで `sdk.models.get()` を呼び、`thinking=True` を判定してキャッシュすること。
   * `v1beta` 側で例外が発生した場合にデフォルト `sdk.models.get(model=...)` へフォールバックすること。
   * 2 回目の `supports_thinking()` 呼び出し時はキャッシュヒットにより追加の `models.get()` を呼ばないこと。
2. **`GenAIClient()` 初期化時の API キー未設定エラー透過**:
   * `google.genai.Client()` が `ValueError("Missing key inputs argument!")` を送出した際、`GenAIClient()` が握りつぶさずそのまま透過すること（CLI 起動時のエラー案内分岐の前提契約）。
3. **Python ツール関数の `types.FunctionDeclaration.from_callable` スキーマ生成互換**:
   * `str`, `int`, `bool`, `str | None`, `list[str] | None` 等の型注釈と Google スタイル Docstring を持ち、`get_current_tool_context()` 経由で動作する汎用ツール関数から `types.FunctionDeclaration.from_callable()` が正常にスキーマ生成でき、内部引数（`ctx`, `api_key`, `cancel_event`）が混入しないことを SDK 境界テストとして検証する。

---

## 3. AST 境界ガードテスト（`tests/test_architecture_boundaries.py`）設計

プロジェクト全体のモジュール境界を `ast` 静的解析によって機械的に強制する専用テストファイルを新設します。

### 3.1 検証項目一覧

1. **`test_production_google_sdk_dependency_is_isolated_to_core_client`**:
   * `src/gemio/` 配下の全 `.py` ファイルを走査し、トップレベルおよび関数内すべての `ast.Import` / `ast.ImportFrom` を検査する。
   * `google` ルートパッケージをインポートしているファイル集合が **`{"src/gemio/core/client.py"}` と厳密一致** することを検証する。
   * あわせて `openai`, `anthropic` 等の他プロバイダ SDK が `#021` 時点の `src/gemio/` に無秩序に混入していないことを検証する。

2. **`test_core_neutral_modules_have_no_external_sdk_or_ui_dependencies`**:
   * `src/gemio/core/exceptions.py`, `src/gemio/core/models.py`, `src/gemio/core/llm_types.py`, `src/gemio/core/llm_client.py` を対象に AST 検査する。
   * `google`, `openai`, `anthropic`, `textual`, `rich`, `prompt_toolkit` を一切インポートしていないことを検証する。

3. **`test_layered_unidirectional_dependencies_and_ui_isolation`**:
   * レイヤー間の単方向依存（`cli` ➔ `tui` ➔ `app` ➔ `project` ➔ `core`）が破られていないことを AST 検査で強制する：
     * `src/gemio/core/**`: `gemio.app`, `gemio.project`, `gemio.tui`, `gemio.cli` への import 禁止
     * `src/gemio/project/**`: `gemio.app`, `gemio.tui`, `gemio.cli` への import 禁止
     * `src/gemio/app/**`: `gemio.tui`, `gemio.cli` および UI ライブラリ（`textual`, `rich`, `prompt_toolkit`）への import 禁止
     * `src/gemio/tui/**`: `gemio.cli` への import 禁止
     * `src/gemio/__init__.py`: `gemio.tui`, `gemio.cli` および UI ライブラリへの import 禁止

4. **`test_tests_google_sdk_imports_are_restricted_to_boundary_tests`**:
   * `tests/` 配下の全 `.py` ファイルを走査し、`google` ルートパッケージをインポートしているファイルが許可集合 **`ALLOWED_TEST_GOOGLE_IMPORT_FILES = {"tests/test_core_client_and_models.py"}`** のみに厳格限定されていることを検証する。
   * さらに、テスト内で `from google.genai import ...` を使わずに文字列ベースで `patch("gemio.core.client.genai.Client")` 等を記述する境界回避を防ぐため、`tests/` 配下の全 `.py` ファイル（`tests/test_architecture_boundaries.py` 自身および上記許可集合を除く）の `ast.Constant` 文字列リテラルに `"gemio.core.client.genai"` や `"google.genai"` が含まれていないことも併せて検査する。
   * あわせて `tests/helpers/fake_client.py` が外部 SDK・UI ライブラリに一切依存しないことも検証する。

### 3.2 既存 AST テストとの共存方針
* `tests/test_app_controller_and_commands.py`, `tests/test_cli_main.py`, `tests/test_core_client_and_models.py`, `tests/test_core_llm_types.py` に存在する既存の個別 AST 検証テストは、各機能領域の単体確認としてそのまま維持し、新規 `tests/test_architecture_boundaries.py` がプロジェクト横断の全体ガードを担います。

---

## 4. 検証計画（Stage 4 実装完了時に実施）

1. 変更・新設したすべてのテストファイルに対して `syntax_check` を実施し構文エラーゼロを確認する。
2. `pytest` で全テストスイートを実行し、100% PASS（0 failed）を確認する。
3. `search_text` で `src/gemio/` および `tests/` 配下の `google` / `genai.Client` 参照箇所を横断確認し、境界外（`src/gemio/core/client.py` と `tests/test_core_client_and_models.py` 以外）への残存がゼロであることを二重検証する。

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-12-04 | AI Agent | 設計完了（実装準備中） | 初版作成。App/CLI/TUI テスト 5 ファイルの非依存化、`test_core_client_and_models.py` への SDK 境界補完、および `tests/test_architecture_boundaries.py`（AST 境界ガード）詳細設計を策定。 |
| 2026-12-04 | AI Agent | 設計完了（実装準備中） | `tests/test_example_tavily_tools.py` の `google.genai` 参照撤去（`inspect.signature` 検証へ移行）および `FunctionDeclaration.from_callable` 互換検証の `test_core_client_and_models.py` 集約を追加し、テスト側許可集合を `test_core_client_and_models.py` の 1 ファイルのみへ厳格化。 |
| 2026-12-04 | AI Agent | 実装完了（現行） | App/CLI/TUI/ツールテスト 6 ファイルの非依存化、`test_core_client_and_models.py` への SDK 境界補完、`tests/test_architecture_boundaries.py` の新設、および全 159 件のテスト PASS を確認。 |
