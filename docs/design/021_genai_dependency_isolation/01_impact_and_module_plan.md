# #021-01 影響範囲調査 ＆ モジュール・クラス別対応一覧

**作成日:** 2026年11月30日  
**最終更新日:** 2026年12月05日  
**ステータス:** 確定（運用中）  
**対象システム:** `src/gemio/core/`, `src/gemio/app/`, `src/gemio/__init__.py`, `tests/`  

### 【要約】
`#021`（`google-genai` 依存の局所化およびテスト非依存化リファクタリング）における影響範囲を、当時の全プロダクションモジュールおよびテストモジュールにわたって棚卸しした詳細分析です。各モジュール・クラス・メソッドの「依存実態」「必要なリファクタリング内容」「実施 Stage」「後方互換上の注意点」を整理し、後続 `#022`（OpenAI互換クライアント実装）へ先送りする項目との境界も明確化しています。

---

## 1. 影響範囲サマリー

### 1.1 プロダクションコード（`src/gemio/`）の依存実態
全ソースコードを検索した結果、`google.genai` を直接インポートしているファイルは **`src/gemio/core/` 配下の5ファイルのみ** です。

| ファイル | 現行の `google.genai` 依存内容 | `#021` 完了後の状態 | 実施 Stage |
| :--- | :--- | :--- | :---: |
| `src/gemio/core/client.py` | `genai.Client`, `types.*`, `errors.APIError` | **唯一の `google.genai` 境界モジュールとして局所化**（`LLMClient` 実装＋相互変換） | Stage 1, 5 |
| `src/gemio/core/agent.py` | `types.Content`, `types.Part`, `types.ThinkingConfig`, `types.AutomaticFunctionCallingConfig`, `response.candidates`, `response.function_calls` | **`google.genai` import 完全撤去**（`llm_types` と `LLMClient` のみ参照） | Stage 3 |
| `src/gemio/core/context/history.py` | `types.Content`, `types.Part` | **`google.genai` import 完全撤去**（`ChatMessage` のみ参照） | Stage 3 |
| `src/gemio/core/context/session.py` | `types.Content`, `types.Part` | **`google.genai` import 完全撤去**（`ChatMessage`・`LLMClient` のみ参照） | Stage 3 |
| `src/gemio/core/context/compactor.py` | `types.Content`, `types.Part` | **`google.genai` import 完全撤去**（`ChatMessage`・`GenerationConfig`・`LLMClient` のみ参照） | Stage 3 |

その他のレイヤー（`app`, `project`, `tui`, `cli`）の状況：
* **`src/gemio/app/controller.py`**: `google.genai` 自体の import はないが、`GenAIClient` を具象クラスとして直接生成・型注釈しているため、**Stage 2** で `LLMClient` 抽象型＋`client_factory` DI へ変更する。
* **`src/gemio/project/`**: 依存ゼロ（変更不要）。
* **`src/gemio/tui/`・`src/gemio/cli/`**: `google.genai` への直接依存ゼロ（`#021` では変更不要。マルチプロバイダ向け UI/CLI 拡張は `#022` で対応）。

---

### 1.2 テストスイート（`tests/`）の依存実態
全12テストモジュールのうち、**9ファイル** が `google.genai`（`from google.genai import types` または `patch("...genai.Client")`）に依存しています。

| テストファイル | 現行の依存形態 | `#021` 完了後の位置づけ | 実施 Stage |
| :--- | :--- | :--- | :---: |
| `tests/test_core_client_and_models.py` | `patch("google.genai.Client")`, `types.Model/Content/ThinkingConfig` | **SDK境界テスト（許可）**: `GenAIClient` 変換層・リトライ・モデルカタログ・Thinkingフォールバックを検証 | Stage 1 |
| `tests/test_example_tavily_tools.py` | `types.FunctionDeclaration.from_callable`（1箇所） | **完全非依存化**: `inspect.signature` による公開パラメータ・内部引数非露出検証へ移行（SDKスキーマ互換自体は境界テストへ集約） | Stage 4 |
| `tests/test_core_context.py` | `types.Content/Part`, `patch("google.genai.Client")` | **完全非依存化**: `ChatMessage` + `FakeLLMClient` へ全面移行 | Stage 3 |
| `tests/test_core_agent_chat.py` | `types.Content/Part`, `patch("google.genai.Client")` | **完全非依存化**: `ChatMessage` + `FakeLLMClient` へ全面移行 | Stage 3 |
| `tests/test_core_skills_and_dynamic_tools.py` | `types.Content/Part`, `patch("google.genai.Client")` | **完全非依存化**: `FakeLLMClient` へ全面移行 | Stage 3 |
| `tests/test_app_controller_and_commands.py` | `types.Content/Part`, `patch("gemio.core.client.genai.Client")` | **完全非依存化**: `client_factory` + `FakeLLMClient` へ全面移行 | Stage 2, 3, 4 |
| `tests/test_tui_app.py` | `types.Content/Part/Model/GenerateContentResponse`, `patch("gemio.core.client.genai.Client")` | **完全非依存化**: `client_factory` + `FakeLLMClient` へ全面移行（※SDKのThinking生成結合確認は境界テストへ整理） | Stage 3, 4 |
| `tests/test_tui_modals.py` | `types.Content/Part/Model`, `patch("gemio.core.client.genai.Client")` | **完全非依存化**: `client_factory` + `FakeLLMClient` へ全面移行 | Stage 3, 4 |
| `tests/test_cli_main.py` | `patch("gemio.core.client.genai.Client")` | **完全非依存化**: CLI プリフライト/起動テストは `create_controller_from_args` / `client_factory` 抽象モックへ整理 | Stage 4 |
| `tests/test_core_tools_and_prompts.py` | 依存なし | 変更なし | — |
| `tests/test_project_base.py` | 依存なし | 変更なし | — |
| `tests/test_project_developer.py` | 依存なし | 変更なし | — |
| `tests/test_tui_links_and_redraw.py` | `patch("gemio.core.client.genai.Client")`（5箇所） | **完全非依存化**: `client_factory` + `FakeLLMClient` へ全面移行 | Stage 4 |

---

## 2. 個別モジュール・クラスごとの詳細対応一覧

### 2.1 新設モジュール（Stage 1 / Stage 4）

| 新設ファイル | Stage | 定義するシンボル | 責務・設計要件 |
| :--- | :---: | :--- | :--- |
| `src/gemio/core/llm_types.py` | Stage 1 | `MessageRole` (`"user" \| "assistant" \| "tool"`), `ToolCall`, `ToolResult`, `ChatMessage`, `GenerationConfig`, `TokenUsage`, `LLMResponse` | **外部SDK完全非依存**の中立データ構造群。<br>・`ToolCall(id, name, arguments)` と `ToolResult(call_id, name, result)` で将来の OpenAI `tool_call_id` にも対応できる対称ペアを表現。<br>・`ChatMessage` は `user` / `assistant` / `tool` のファクトリメソッドと、プロバイダ固有パート（Gemini の `thought_signature` 等）を無損失往復させる `provider_payload` / `provider_name` 領域を持つ。 |
| `src/gemio/core/llm_client.py` | Stage 1 | `LLMClient(ABC)`, `TokenUsageTracker`, 共通リトライ定数/ヘルパー | **外部SDK完全非依存**の抽象クライアント契約および使用量追跡モジュール（案B：先取り分離）。<br>・`FakeLLMClient` や `agent.py` / `context/` が実行時にも `google.genai` をロードしない境界を実現。 |
| `tests/helpers/fake_client.py` | Stage 1 | `FakeLLMClient(LLMClient)` | テスト共通の軽量フェイククライアント。<br>・スクリプト応答キュー（`LLMResponse` / 例外 / 関数コールバック）<br>・送信された `(messages, config, model, usage_source)` の呼び出し履歴記録<br>・`supports_thinking`, `list_available_models`, `count_tokens`, `token_tracker.record()` の制御 |
| `tests/test_core_llm_types.py` | Stage 1 | 中立型・抽象クライアント単体テスト群 | `llm_types.py` の全データ構造・ファクトリ・`FakeLLMClient`・`TokenUsageTracker` の動作検証、および `core/{llm_types,llm_client}.py` の外部SDK非依存 AST 検証。 |
| `tests/test_architecture_boundaries.py` | Stage 4 | AST 境界ガードテスト群 | ・`src/gemio/` 内の `google` import が `core/client.py` のみであること<br>・`core/{exceptions,models,llm_types,llm_client}.py` が外部SDK非依存であること<br>・`tests/` 内の `google` import が許可済み境界テストのみであること |

---

### 2.2 `src/gemio/core/llm_client.py` ＆ `src/gemio/core/client.py`（Stage 1, Stage 5）

| クラス / メソッド | 現行実装の課題 | `#021` での必要対応 | 互換性・注意点 |
| :--- | :--- | :--- | :--- |
| `TokenUsageTracker.record()`<br>*(本体は `core/llm_client.py` へ分離)* | `getattr(response, "usage_metadata", None)` の Gemini 固有属性名（`prompt_token_count` 等）のみ参照 | 正規化 `TokenUsage`（または `LLMResponse` の `.usage`）を受け取る標準経路を追加。既存 `usage_metadata` 属性付きオブジェクトもフォールバック受理して完全後方互換を維持。 | `core/client.py` から再エクスポートして後方互換維持。スナップショット辞書キー名（`last_prompt_tokens`, `cumulative_candidates_tokens` 等）は一切変更しない。 |
| `LLMClient(ABC)`<br>*(新設：`core/llm_client.py`)* | 抽象基底クラスが存在せず、全呼び出し元が具象 `GenAIClient` に依存 | `provider_name`, `model_name`, `token_tracker`, `set_model()`, `generate()`, `count_tokens()`, `list_available_models()`, `get_model_info()`, `get_cached_model_info()`, `get_cached_models()`, `supports_thinking()`, `close()` を抽象契約として定義。指数バックオフリトライの共通実行ヘルパーも提供。 | `core/client.py` からも再エクスポート。`ChatAgent`・`ContextCompactor`・`ChatSession`・`GemioController` は今後すべて `LLMClient` にのみ依存する。 |
| `GenAIClient(LLMClient)` | `generate_content()` が生 `types.Content` / `dict` を受け取り生 `GenerateContentResponse` を返却 | **Stage 1**: `LLMClient` を継承し、`generate(messages: Sequence[ChatMessage], config: GenerationConfig | None, ...) -> LLMResponse` を実装。内部に変換ヘルパー（`_to_genai_contents`, `_to_genai_config`, `_from_genai_response`, `_extract_token_usage`）を集約。<br>・`ThinkingConfig(include_thoughts=True)` と `AutomaticFunctionCallingConfig(disable=True)` の生成責務を `ChatAgent` から `_to_genai_config()` へ移管。<br>・Stage 1〜4 の段階移行完了後、**Stage 5** で旧 `generate_content()` および `count_tokens()` の生 `types.Content` 直接受理経路を完全撤去し、`LLMClient` 準拠 API（`generate()`, `count_tokens(Sequence[ChatMessage])`）へ一本化。 | ・`genai.Client(...)` 呼び出し位置を維持し、境界テストでの `patch("google.genai.Client")` 互換を保つ。<br>・Gemini Thinking モデルの `thought_signature` 等を含む `response.candidates[0].content` を `ChatMessage.provider_payload` に保持し、同一プロバイダ送信時に無損失復元する。 |

---

### 2.3 `src/gemio/core/context/`（Stage 3）

| ファイル | クラス / メソッド | 現行実装の依存 | `#021` での必要対応 |
| :--- | :--- | :--- | :--- |
| `history.py` | `ChatTurn` | `contents: list[types.Content]`, `extract_tool_names()` が `part.function_call.name` を参照 | `contents: list[ChatMessage]` へ変更。`extract_tool_names()` は `msg.tool_calls` から `tc.name` を抽出。`from google.genai import types` を削除。 |
| `history.py` | `ChatHistory.to_contents()` | `summary_text` 展開時に `types.Content(role="user"/"model", parts=[types.Part.from_text(...)])` を生成 | `ChatMessage.user(...)` と `ChatMessage.assistant(...)` を返すよう変更。戻り値型を `list[ChatMessage]` へ変更。 |
| `session.py` | `ChatSession.compact()` | `client: GenAIClient` | `client: LLMClient` へ型緩和。 |
| `session.py` | `ChatSession.build_request_contents()` | `pending_contents: list[types.Content]`, 末尾から `content.role == "user"` かつ `parts[0].text` を走査して `types.Content` を新規生成 | `pending_contents: list[ChatMessage] | None` ➔ `list[ChatMessage]` へ変更。末尾から `msg.role == "user"`（かつテキストを持つメッセージ）を探し、`【作業前提資料】` を合成した新しい `ChatMessage` へ置換。ツール応答は `role == "tool"` に分離されるため判定がより明確になる。`from google.genai import types` を削除。 |
| `compactor.py` | `ContextCompactor.__init__()` / `compact()` | `client: GenAIClient`, `types.Content`, `dict` config, `client.generate_content()` | `client: LLMClient` へ変更。`[ChatMessage.user(prompt_text)]` と `GenerationConfig(system_instruction=..., temperature=0.0, response_mime_type="text/plain", include_thoughts=False)` を `self.client.generate(...)` へ渡して `response.text` を取得。`from google.genai import types` を削除。 |

---

### 2.4 `src/gemio/core/agent.py`（Stage 3）

| クラス / メソッド | 現行実装の依存 | `#021` での必要対応 |
| :--- | :--- | :--- |
| `ChatAgent.__init__()` | `client: GenAIClient` | `client: LLMClient` へ変更。 |
| `ChatAgent._build_generation_config()` | `dict` に `types.AutomaticFunctionCallingConfig(disable=True)` と `types.ThinkingConfig(include_thoughts=True)` を直接構築 | `GenerationConfig(system_instruction=self.prompt_composer.compose(), tools=self.tool_provider.get_active_tools(), temperature=0.0, response_mime_type="text/plain", include_thoughts=self.client.supports_thinking())` を返すよう変更。 |
| `ChatAgent._extract_thoughts()` | `response.candidates[0].content.parts` の `part.thought` を直接走査 | `list(response.thoughts)` を返す形へ簡素化（SDK依存の思考抽出は `GenAIClient._from_genai_response()` へ移管）。 |
| `ChatAgent._execute_agent_loop()` | `turn_contents: list[types.Content]`, `client.generate_content()`, `response.function_calls`, `response.candidates[0].content`, `types.Part.from_function_response` | ・`turn_contents: list[ChatMessage]` へ変更。<br>・`self.client.generate(messages=request_contents, config=config, on_retry_warning=on_retry_warn, usage_source="chat")` を呼び出し `LLMResponse` を受け取る。<br>・`response.tool_calls` がある場合、`turn_contents.append(response.assistant_message)` を行い、各 `ToolCall` の実行結果・`[ABORTED]` 補完・`cancel_event` スキップ補完すべてを `ChatMessage.tool_result(call_id=tc.id, name=tc.name, result=...)` で追加し、厳密なペア整合性を維持。 |
| `ChatAgent.process_prompt()` | `types.Content(role="user"/"model", parts=[types.Part.from_text(...)])` | `ChatMessage.user(prompt)` / `ChatMessage.assistant(response_text)` へ置換。`from google.genai import types` を完全削除。 |

---

### 2.5 `src/gemio/app/controller.py`・公開APIファサード（Stage 2）

| ファイル / クラス | 現行実装の課題 | `#021` での必要対応 |
| :--- | :--- | :--- |
| `src/gemio/app/controller.py`<br>`GemioController` | ・`self.ai_client: GenAIClient \| None = None`<br>・`_init_ai_agents()` 内で `GenAIClient(...)` をハードコード生成しているため、テストのたびに `patch("gemio.core.client.genai.Client")` が必要 | ・`self.ai_client: LLMClient \| None = None` へ抽象化。<br>・`__init__` にキーワード専用引数 `client_factory: Callable[..., LLMClient] \| None = None` を追加（引数契約: `(model_name, api_key, token_tracker) -> LLMClient` 等、詳細は `03_` 設計書で確定）。<br>・`client_factory` 省略時は従来通り `GenAIClient(model_name=..., api_key=..., token_tracker=...)` を生成するため、本番動作および既存呼び出し元は100%不変。 |
| `src/gemio/core/__init__.py`<br>`src/gemio/__init__.py` | `LLMClient` や中立型が未公開 | `LLMClient`, `MessageRole`, `ToolCall`, `ToolResult`, `ChatMessage`, `GenerationConfig`, `TokenUsage`, `LLMResponse` をエクスポート追加。既存シンボル（`GenAIClient` 含む）は一切削除しない。 |

---

## 3. テスト非依存化の詳細マッピング（Stage 3 〜 Stage 4）

| テストファイル | 現行の `google.genai` 依存箇所数（目安） | 移行後のテスト構成 | 実施 Stage |
| :--- | :--- | :--- | :---: |
| `tests/test_core_context.py` | `_build_sample_turn` の `types.Content` + `patch("google.genai.Client")` 1箇所 | `_build_sample_turn` を `ChatMessage` へ移行し、`ContextCompactor` テストを `FakeLLMClient` で検証 | Stage 3 |
| `tests/test_core_agent_chat.py` | `types.Content` / `patch("google.genai.Client")` 8テスト関数 | 全8テストを `FakeLLMClient` + `LLMResponse` + `ChatMessage` へ全面移行（`test_chat_agent_*` が SDK 非依存で高速・明快に動作） | Stage 3 |
| `tests/test_core_skills_and_dynamic_tools.py` | `types.Content` / `patch("google.genai.Client")` 1テスト関数 | `FakeLLMClient` へ移行し、記録された `GenerationConfig.tools` と `system_instruction` の動的反映を直接検証 | Stage 3 |
| `tests/test_app_controller_and_commands.py` | `patch("gemio.core.client.genai.Client")` 7箇所、`types.Content` 2テスト関数 | `GemioController(cfg, client_factory=...)` で `FakeLLMClient` を注入。`set_api_key` テストは `client_factory` に渡された `api_key` 引数を検証 | Stage 3, 4 |
| `tests/test_tui_app.py` | `patch("gemio.core.client.genai.Client")` 9箇所、`types.*` 5テスト関数 | `client_factory` + `FakeLLMClient` へ統一。Thinking 表示テストは `FakeLLMClient(supports_thinking=True)` が `LLMResponse(thoughts=[...])` を返す形で TUI の思考ログ表示責務を純粋検証（`ThinkingConfig` 変換自体は `test_core_client_and_models.py` で検証） | Stage 3, 4 |
| `tests/test_tui_modals.py` | `patch("gemio.core.client.genai.Client")` 7箇所、`types.*` 3テスト関数 | `client_factory` + `FakeLLMClient` へ統一。`ModelSelectModal` の動的取得テストは `FakeLLMClient(available_models=[...])` で TUI 描画・ソート反映を純粋検証 | Stage 3, 4 |
| `tests/test_cli_main.py` | `patch("gemio.core.client.genai.Client")` 5箇所 | `create_controller_from_args` / `GemioController` の `client_factory` 注入（または `cli/main.py` 経由のモック）へ整理し、CLI の責務（引数・TTY・終了コード・エラー案内）を SDK 非依存で検証 | Stage 4 |

---

## 4. `#022`（OpenAI互換実装）へ明示的に先送りする項目一覧

`#021` の肥大化とスコープ逸脱を防ぐため、以下は **`#021` 完了後の別設計 `#022`** で扱います。

* `src/gemio/core/tools/schema.py`（Python 関数 ➔ JSON Schema 変換基盤）
* `src/gemio/core/openai_client.py`（`OpenAICompatClient(LLMClient)` 実装および通信ライブラリ選定）
* `src/gemio/core/models.py` のマルチプロバイダ対応（`resolve_model_name(..., provider=...)`, フォールバック一覧のプロバイダ分岐）
* `src/gemio/app/config.py` / `state.py` / `controller.py` の `--provider`, `--base-url`, `OPENAI_API_KEY` 判定・ファクトリ切替
* `src/gemio/cli/main.py` の `--provider`, `--base-url` 引数追加およびプロバイダ別エラー案内
* `src/gemio/tui/screens/{api_key,model,tokens,help}.py`, `widgets/welcome.py` のマルチプロバイダ表示対応
* `pyproject.toml` / `requirements.txt` の依存パッケージ追加

---

## 5. 技術リスクと対策

1. **Stage 3 における `ChatTurn.contents` 移行のテスト連動**:
   * `ChatAgent` と `core/context/` を切り替える Stage 3 では、`test_app_controller_and_commands.py` / `test_tui_app.py` / `test_tui_modals.py` のうち `ChatTurn(contents=[types.Content(...)])` や `patch.object(ctrl.ai_client, "generate_content", ...)` を直接使っているテストも同時に失敗する。
   * **対策**: Stage 2 で先に `GemioController` へ `client_factory` を導入しておくことで、Stage 3 のタイミングでそれら数箇所を迷わず `FakeLLMClient` へ切り替えられるようにし、Stage 3 完了時も `pytest` 全件 PASS を維持する。
2. **Gemini Thinking モデルの `thought_signature` 等の無損失往復**:
   * 現行の `ChatAgent` は `response.candidates[0].content` をそのまま `turn_contents` に追記しているため、SDK パート上の `thought_signature` 等の内部属性が自動で次ターンへ送信されている。
   * **対策**: `ChatMessage` に `provider_name` と `provider_payload`（Gemini 時は元の `types.Content`）を保持させ、`GenAIClient._to_genai_contents()` で `msg.provider_name == "gemini" and msg.provider_payload is not None` の場合は元コンテンツを優先復元する設計とする（Stage 1 設計書 `02_` で詳細化）。
3. **既存外部利用者・境界テストの後方互換**:
   * `GenAIClient.generate_content()` や `GenAIClient.is_retryable_error()`、`TokenUsageTracker.record(resp_with_usage_metadata)` のシグネチャを安易に破壊しないよう、Stage 1 で互換仕様を明文化し、Stage 5 で整理する。

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-11-30 | AI Agent | ドラフト | 初版作成（OpenAI互換込みの全体影響範囲）。 |
| 2026-11-30 | AI Agent | ドラフト | 案B採用に伴い、`#021` スコープ（`google-genai` 依存局所化およびテスト非依存化リファクタリング）へ再整理。Stage 1〜5 との対応マッピングおよび `#022` 先送り項目を明記。 |
| 2026-12-01 | AI Agent | 確定（運用中） | Stage 0 計画確定に伴いステータスを確定へ更新し、`LLMClient` / `TokenUsageTracker` の `core/llm_client.py` 先取り分離（Stage 1 案B）を反映。 |
| 2026-12-05 | AI Agent | 確定（運用中） | Stage 5 確定に伴い、`GenAIClient.generate_content()` 廃止・`generate()` / `count_tokens(Sequence[ChatMessage])` 一本化の結果を反映。 |
