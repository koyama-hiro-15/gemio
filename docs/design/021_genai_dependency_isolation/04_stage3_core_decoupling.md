# #021-04 Stage 3 詳細設計書：Core層（`context` / `agent`）の脱 `google.genai` 移行 ＆ Coreテスト非依存化

**作成日:** 2026年12月03日  
**最終更新日:** 2026年12月03日  
**ステータス:** 実装完了（現行）  
**対象システム:** `src/gemio/core/context/{history,compactor,session}.py`, `src/gemio/core/agent.py`, `tests/test_core_{context,agent_chat,skills_and_dynamic_tools}.py`, および `tests/test_{app_controller_and_commands,tui_app,tui_modals}.py` の連動箇所  

### 【要約】
`#021`（`google-genai` 依存の局所化およびテスト非依存化リファクタリング）の **Stage 3** 詳細設計です。`src/gemio/core/context/{history,compactor,session}.py` および `src/gemio/core/agent.py` から `google.genai` への直接依存と `generate_content()` 呼び出しを完全撤去し、Stage 1 で確立した中立型（`ChatMessage`, `GenerationConfig`, `LLMResponse`）および `LLMClient.generate()` 契約へ全面移行します。あわせて Core テスト 3 ファイル（`test_core_context.py`, `test_core_agent_chat.py`, `test_core_skills_and_dynamic_tools.py`）の完全非依存化と、App/TUI テストのうち `ChatTurn.contents`・`generate_content` を直接参照する連動箇所の同期移行を行います。

---

## 1. Stage 3 の目的と完了基準（Exit Criteria）

### 1.1 位置づけ（Parallel Change: Cutover フェーズ）
Stage 1〜2 で構築した中立抽象層（`llm_types`, `LLMClient`, `GenAIClient.generate()`, `GemioController` の `client_factory` DI）へ、Core 層の主要コンポーネントを切り替える段階です。

### 1.2 完了基準（Exit Criteria）
1. **`src/gemio/` 配下で `google` をインポートしているモジュールが `src/gemio/core/client.py` の 1 ファイルのみ** であること。
2. `src/gemio/core/context/{history,compactor,session}.py` および `src/gemio/core/agent.py` に `from google...` や `types.Content` 等が一切残存しないこと。
3. Core テスト 3 ファイル（`tests/test_core_context.py`, `tests/test_core_agent_chat.py`, `tests/test_core_skills_and_dynamic_tools.py`）から `google.genai` インポートおよび `patch("google.genai.Client")` が完全に撤去され、`FakeLLMClient` + `ChatMessage` ベースで PASS すること。
4. App / TUI テストの連動箇所（`ChatTurn.contents` / `patch.object(ctrl.ai_client, "generate_content", ...)`）が `FakeLLMClient` ベースへ同期移行され、全テストスイート（153件）が 100% PASS すること。

---

## 2. プロダクションコード（`src/gemio/core/`）移行設計

### 2.1 `src/gemio/core/context/history.py`
* **Import 変更**: `from google.genai import types` を削除し、`from gemio.core.llm_types import ChatMessage` を追加。
* **`ChatTurn`**:
  * `contents: list[ChatMessage] = field(default_factory=list)`
  * `extract_tool_names(self) -> list[str]`:
    ```python
    names: list[str] = []
    for msg in self.contents:
        for tc in msg.tool_calls:
            if tc.name:
                names.append(tc.name)
    return names
    ```
* **`ChatHistory.to_contents(self) -> list[ChatMessage]`**:
  * 要約展開時のテキストメッセージ構築を `ChatMessage.user(...)` と `ChatMessage.assistant(...)` へ置換（要約プレフィックス文言と応答定型文は現行と完全同一）。
  * `contents.extend(turn.contents)` により防衛的コピー（`list[ChatMessage]`）を返却。

### 2.2 `src/gemio/core/context/compactor.py`
* **Import 変更**: `from google.genai import types` と `from gemio.core.client import GenAIClient` を削除し、`from gemio.core.llm_client import LLMClient` と `from gemio.core.llm_types import ChatMessage, GenerationConfig` を追加。
* **`ContextCompactor.__init__`**:
  * `client: LLMClient` へ型緩和。
* **`ContextCompactor.compact()`**:
  * リクエスト構築を中立型へ変更：
    ```python
    request_messages = [ChatMessage.user(prompt_text)]
    config = GenerationConfig(
        system_instruction=self.compaction_instruction,
        temperature=0.0,
        response_mime_type="text/plain",
        include_thoughts=False,
    )
    response = self.client.generate(
        messages=request_messages,
        config=config,
        model=model,
        on_retry_warning=on_retry_warning,
        usage_source="compaction",
    )
    new_summary = (response.text or "").strip()
    ```
  * `tools` が空で `include_thoughts=False` のため、`GenAIClient._to_genai_config()` 変換結果は現行と完全に同等の SDK 設定辞書となる。

### 2.3 `src/gemio/core/context/session.py`
* **Import 変更**: `from google.genai import types` と `from gemio.core.client import GenAIClient, TokenUsageTracker` を削除し、`from gemio.core.llm_client import LLMClient, TokenUsageTracker` と `from gemio.core.llm_types import ChatMessage` を追加。
* **`ChatSession.compact()`**: `client: LLMClient` へ型緩和。
* **`ChatSession.build_request_contents(self, pending_contents: Sequence[ChatMessage] | None = None) -> list[ChatMessage]`**:
  * `contents = self.history.to_contents()` に `pending_contents` を連結。
  * 作業前提資料注入ループ：
    ```python
    for i in range(len(contents) - 1, -1, -1):
        msg = contents[i]
        if msg.role == "user":
            composed_text = (
                f"{formatted_materials}\n\n【ユーザーの指示】\n{msg.text}"
            )
            contents[i] = msg.with_text(composed_text)
            break
    ```
  * ツール実行結果は `role == "tool"` に分離されているため、純粋なユーザー指示（`role == "user"`）のみを確実に特定でき、`msg.with_text()` により元データ非破壊かつ `provider_payload` の不整合リスクもゼロとなる。

### 2.4 `src/gemio/core/agent.py`
* **Import 変更**: `from google.genai import types` と `from gemio.core.client import GenAIClient` を削除し、`from gemio.core.llm_client import LLMClient` と `from gemio.core.llm_types import ChatMessage, GenerationConfig, LLMResponse` を追加。
* **`ChatAgent.__init__`**: `client: LLMClient` へ型緩和。
* **`ChatAgent._build_generation_config(self) -> GenerationConfig`**:
  * 中立 `GenerationConfig` を構築して返す：
    ```python
    return GenerationConfig(
        system_instruction=self.prompt_composer.compose(),
        tools=tuple(self.tool_provider.get_active_tools()),
        temperature=0.0,
        response_mime_type="text/plain",
        include_thoughts=self.client.supports_thinking(),
        disable_automatic_function_calling=True,
    )
    ```
  * `ThinkingConfig` と `AutomaticFunctionCallingConfig` の SDK 固有構築は Stage 1 で `GenAIClient._to_genai_config()` へ集約済み。
* **`ChatAgent._extract_thoughts(response: LLMResponse) -> list[str]`**:
  * `response.thoughts` から空白でない思考テキストを抽出する形へ簡素化（SDK レスポンスからの思考抽出は `GenAIClient._from_genai_response()` へ移管済み）。
* **`ChatAgent._execute_agent_loop(...)`**:
  * `turn_contents: list[ChatMessage]`
  * `response = self.client.generate(messages=request_contents, config=config, on_retry_warning=on_retry_warn, usage_source="chat")`
  * `if response.tool_calls:` 時の処理：
    1. `assistant_msg = response.assistant_message or ChatMessage.assistant(text=response.text, tool_calls=response.tool_calls, thoughts=response.thoughts)` を `turn_contents` へ追加（`GenAIClient` 経由時は `provider_payload` として元の `types.Content` が保持され、`thought_signature` 等が次ターンへ無損失往復する）。
    2. `calls = list(response.tool_calls)` の各 `tool_call` について `func_name = tool_call.name`, `func_args = dict(tool_call.arguments)` で実行。
    3. ツール結果・`AgentExecutionAborted` 補完・`cancel_event` スキップ補完は、**1 ツール呼び出しにつき 1 つの `ChatMessage.tool_result(name=..., result=..., call_id=tool_call.id)`** として `turn_contents` へ追加する（現行のターン内要素数および将来の OpenAI `tool_call_id` 1対1仕様の双方と完全整合）。
  * 最終応答時（`not response.tool_calls`）：`response_text = response.text or ""` をログ出力して返却。
* **`ChatAgent.process_prompt(...)`**:
  * `user_content = ChatMessage.user(prompt)` / `turn_contents: list[ChatMessage] = [user_content]`
  * 上限中断ロールバック時も `turn_contents = [user_content]` とし、最終応答確定時は `turn_contents.append(ChatMessage.assistant(response_text))` を追記して `ChatTurn` を記録する。

---

## 3. テスト移行設計（Core テスト全面非依存化 ＋ App/TUI 連動箇所同期）

### 3.1 Core テスト 3 ファイルの全面非依存化（`google.genai` 完全撤去）

| テストファイル | 主な移行内容 |
| :--- | :--- |
| **`tests/test_core_context.py`** | ・`from google.genai import types`, `GenAIClient`, `patch("google.genai.Client")` を削除。<br>・`_build_sample_turn` を `ChatMessage.user` / `ChatMessage.assistant(tool_calls=[...])` / `ChatMessage.tool_result` / `ChatMessage.assistant` ベースへ移行。<br>・`to_contents()` 検証のロール期待値を `"model"` ➔ `"assistant"`、ツール応答を `"tool"` へ更新。<br>・`ContextCompactor` テストを `FakeLLMClient`（`TokenUsage`, `generate_calls` 検査）へ移行。<br>・`ChatSession.build_request_contents` テストを `ChatMessage` へ移行し、`msg.text` / `msg.tool_results[0].name` を検証。 |
| **`tests/test_core_agent_chat.py`** | ・`from google.genai import types`, `GenAIClient`, `patch("google.genai.Client")` を削除。<br>・全7テスト関数を `FakeLLMClient` + `LLMResponse` + `ToolCall` + `TokenUsage` ベースへ全面移行。<br>・`test_process_prompt_server_error_preserves_executed_tools_and_turn_integrity`: リトライ自体は `test_core_client_and_models.py` で検証済みのため、`FakeLLMClient` 側では `[LLMResponse(tool_calls=[...]), RuntimeError("503 Service Unavailable")]` として `ChatAgent` の異常中断時ロール整合性保護と次ターン回復を高速検証（`patch("time.sleep")` 不要）。<br>・動的ツール・プロンプト即時反映テストは `client.generate_calls[i].config.tools` / `.system_instruction` を直接検証。 |
| **`tests/test_core_skills_and_dynamic_tools.py`** | ・`from google.genai import types`, `GenAIClient`, `patch("google.genai.Client")` を削除。<br>・`test_dynamic_toolset_provider_and_skill_mid_loop_activation` のステップ3を `FakeLLMClient` + `LLMResponse(tool_calls=[...])` へ移行し、`client.generate_calls[0].config` / `[1].config` を検証。 |

### 3.2 App / TUI テストの連動箇所の同期移行（Stage 3 Green-to-Green 維持）

Stage 3 で `ChatTurn.contents` が `list[ChatMessage]` になり、`ChatAgent` / `ContextCompactor` が `client.generate()` 呼び出しへ切り替わることに伴い、直接 `types.Content` で `ChatTurn` を組んでいる箇所および `patch.object(ctrl.ai_client, "generate_content", ...)` を使用しているテストを、Stage 2 で導入した `client_factory` + `FakeLLMClient` へ同期更新します。

| テストファイル | Stage 3 で同期更新するテスト関数 | 移行内容 |
| :--- | :--- | :--- |
| **`tests/test_app_controller_and_commands.py`** | ・`test_safe_turn_cancellation_preserves_role_integrity_and_kills_subprocess`<br>・`test_compact_context_refreshes_context_tokens_and_keeps_existing_on_failure` | ・`client_factory` + `FakeLLMClient` へ移行。<br>・`saved_turn.contents` のロール検証を `["user", "assistant", "tool", "tool", "assistant"]` へ更新。<br>・`_turn()` ヘルパーを `ChatMessage` へ変更し、`count_tokens_result` コールバックで成功値(`3_400`)と例外送出を切替検証。 |
| **`tests/test_tui_app.py`** | ・`test_user_prompt_renders_raw_plain_text_while_assistant_renders_markdown_and_tools_collapse`<br>・`test_thread_modal_bridge_and_esc_safe_turn_cancel`<br>・`test_manual_material_registered_via_modal_is_injected_into_chat_turn`<br>・`test_compact_command_immediately_updates_header_and_token_modal`<br>・`test_compact_summary_card_insertion_collapsed_lazy_load_copy_and_no_scroll` | ・`client_factory` + `FakeLLMClient`（応答キューおよびコールバック）へ移行。<br>・`_turn()` ヘルパーを `ChatMessage` へ変更。<br>・`test_manual_material_registered_via_modal_is_injected_into_chat_turn` では `fake_client.generate_calls[0].messages[0].text` を検証。<br>※ `test_tui_app.py` 内の残存 `patch("gemio.core.client.genai.Client")` 等（および ThinkingConfig 結合確認）の全面整理は **Stage 4** で実施する。 |
| **`tests/test_tui_modals.py`** | ・`test_production_approval_ask_user_and_iteration_limit_modals`<br>・`test_ask_user_custom_input_and_approval_kill_exit_code`<br>・`test_tui_onboarding_tofu_secret_quota_and_tools_modal_workflow` | ・`client_factory` + `FakeLLMClient`（`responses=[LLMResponse(tool_calls=[...]), ...]`）へ移行。<br>※ `test_tui_modals.py` 内の残存 `patch("gemio.core.client.genai.Client")` の全面整理は **Stage 4** で実施する。 |

---

## 4. Stage 3 完了後の確認コマンド（予定）

1. 変更・移行した全 Python ファイルに対する `syntax_check`
2. `pytest` 全テストスイート（153件）の 100% PASS
3. `src/gemio/` 配下で `google` をインポートしているファイルが `src/gemio/core/client.py` のみであることの確認（AST またはテキスト検索確認。正式な AST ガードテストは Stage 4 で `tests/test_architecture_boundaries.py` として固定）

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-12-03 | AI Agent | 設計完了（実装準備中） | 初版作成。`core/context/{history,compactor,session}.py`・`core/agent.py` の中立型移行、Core テスト3本の非依存化、および App/TUI テスト連動箇所の同期移行計画を策定。 |
| 2026-12-03 | AI Agent | 実装完了（現行） | Core層4ファイルの脱 `google.genai` 移行、Coreテスト3本の非依存化、App/TUIテスト連動箇所の同期移行、および全153件のテストPASSを確認。 |
| 2026-12-03 | AI Agent | 実装完了（現行） | `ChatAgent._extract_thoughts()` の引数を `response: LLMResponse` に厳格化し `response.thoughts` 直接参照へ整理。 |
