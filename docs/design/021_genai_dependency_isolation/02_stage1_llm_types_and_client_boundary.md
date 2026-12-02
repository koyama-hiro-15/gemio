# #021-02 Stage 1 詳細設計書：中立ドメイン型・抽象クライアント・SDK変換層・テストフェイク

**作成日:** 2026年12月01日  
**最終更新日:** 2026年12月01日  
**ステータス:** 実装完了（現行）  
**対象システム:** `src/gemio/core/llm_types.py`, `src/gemio/core/llm_client.py`, `src/gemio/core/client.py`, `tests/helpers/fake_client.py`, `tests/test_core_llm_types.py`, `tests/test_core_client_and_models.py`  

### 【要約】
`#021`（`google-genai` 依存の局所化およびテスト非依存化リファクタリング）の **Stage 1** 詳細設計です。既存プロダクションコードの振る舞いを一切変更せず（完全無破壊）、プロバイダ中立のメッセージ/設定/レスポンス型（`core/llm_types.py`）、外部SDK非依存の抽象クライアント契約・トークン追跡基盤（`core/llm_client.py`）、`GenAIClient` 内の `google.genai.types` 相互変換層（`core/client.py`）、およびテスト共通フェイク（`tests/helpers/fake_client.py`）の仕様を定義します。

---

## 1. Stage 1 の目的と完了基準（Exit Criteria）

### 1.1 位置づけ（Parallel Change: Expand フェーズ）
Stage 1 では新設モジュールと `GenAIClient` への新メソッド追加のみを行い、既存の呼び出し元（`ChatAgent`, `core/context/*`, `GemioController`）や既存の `generate_content()` 経路は一切変更しません。これにより、安全性を保ったまま新旧共存の土台を確立します。

### 1.2 完了基準（Exit Criteria）
1. 既存のテストスイート（全12ファイル）が1件も変更・失敗せずに 100% PASS すること（既存プロダクションの挙動不変）。
2. `src/gemio/core/llm_types.py` および `src/gemio/core/llm_client.py` が `google`・`openai`・`textual` 等の外部ライブラリを一切インポートしないことが AST 検査テストで確認できること。
3. `GenAIClient` が `LLMClient` を継承し、`generate()`・`count_tokens(list[ChatMessage])`・`provider_payload` 無損失往復・Thinking 400 エラーフォールバック・リトライ・`TokenUsage` 集計を境界テストで検証済みであること。
4. `FakeLLMClient` が単体テストで検証済みであり、Stage 2〜4 でそのまま注入可能な状態であること。

---

## 2. 設計判断（ADR）: `LLMClient` / `TokenUsageTracker` の先取り分離（案B）

Stage 0 検討時に、`LLMClient(ABC)` および `TokenUsageTracker` を `core/client.py` に同居させる案（案A）と、独立した非SDKモジュール `core/llm_client.py` へ先取り分離する案（案B）を比較検討し、**案B（`src/gemio/core/llm_client.py` への先取り分離）** を採用しました。

* **採用理由**:
  1. `tests/helpers/fake_client.py` や Stage 3 以降の `core/agent.py`・`core/context/` が実行時にも `google.genai` をロードしない完全な分離境界を Stage 1 の段階から確立できる。
  2. 後続 `#022`（OpenAI 互換クライアント実装）において、`OpenAICompatClient(LLMClient)` が `google.genai` をインポートしている `core/client.py` を参照せずに `core/llm_client.py` を直接継承できる。
* **後方互換対策**:
  * `src/gemio/core/client.py` から `LLMClient`・`TokenUsageTracker`・リトライ関連定数（`RETRYABLE_STATUS_CODES` 等）を再エクスポートし、`from gemio.core.client import TokenUsageTracker` 等の既存 import 経路を 100% 維持する。

---

## 3. `src/gemio/core/llm_types.py` 詳細設計

外部SDKに一切依存しない、Python 標準ライブラリ（`dataclasses`, `typing`）のみで構成する不変データ構造モジュールです。

### 3.1 型・データクラス仕様

| シンボル | 種別 | フィールド / 仕様 |
| :--- | :--- | :--- |
| **`MessageRole`** | `TypeAlias` | `Literal["user", "assistant", "tool"]` |
| **`ToolCall`** | `@dataclass(frozen=True)` | ・`name: str`<br>・`arguments: dict[str, Any] = field(default_factory=dict)`<br>・`id: str = ""` *(将来の OpenAI `tool_call_id` 対応用)*<br>※ `__post_init__` で `arguments` を `dict(self.arguments or {})` に正規化する。 |
| **`ToolResult`** | `@dataclass(frozen=True)` | ・`name: str` *(Gemini の `from_function_response` で必須)*<br>・`result: Any = None` *(生の戻り値を保持。GenAI 変換時に `{"result": ...}` へラップ)*<br>・`call_id: str = ""` *(将来の OpenAI `tool` ロール紐付け用)* |
| **`ChatMessage`** | `@dataclass(frozen=True)` | ・`role: MessageRole`<br>・`text: str = ""`<br>・`tool_calls: tuple[ToolCall, ...] = ()`<br>・`tool_results: tuple[ToolResult, ...] = ()`<br>・`thoughts: tuple[str, ...] = ()`<br>・`provider_name: str | None = None`<br>・`provider_payload: Any = None`<br>※ `__post_init__` で `tool_calls`・`tool_results`・`thoughts` をそれぞれ `tuple(...)` に正規化する。 |
| **`GenerationConfig`** | `@dataclass(frozen=True)` | ・`system_instruction: str = ""`<br>・`tools: tuple[Callable[..., Any], ...] = ()`<br>・`temperature: float | None = 0.0`<br>・`response_mime_type: str | None = "text/plain"`<br>・`include_thoughts: bool = False`<br>・`disable_automatic_function_calling: bool = True`<br>・`max_output_tokens: int | None = None`<br>※ `__post_init__` で `tools` を `tuple(self.tools)` に正規化する。 |
| **`TokenUsage`** | `@dataclass(frozen=True)` | ・`prompt_tokens: int = 0`<br>・`completion_tokens: int = 0` *(Gemini の `candidates_token_count` 相当)*<br>・`thoughts_tokens: int = 0`<br>・`cached_tokens: int = 0`<br>・`tool_use_tokens: int = 0`<br>・`total_tokens: int = 0` |
| **`LLMResponse`** | `@dataclass(frozen=True)` | ・`text: str = ""`<br>・`tool_calls: tuple[ToolCall, ...] = ()`<br>・`thoughts: tuple[str, ...] = ()`<br>・`usage: TokenUsage | None = None`<br>・`assistant_message: ChatMessage | None = None`<br>・`raw_response: Any = None`<br>※ `__post_init__` で `tool_calls`・`thoughts` を `tuple(...)` に正規化し、`assistant_message is None` の場合は `ChatMessage.assistant(text=self.text, tool_calls=self.tool_calls, thoughts=self.thoughts)` を自動補完する。<br>※ `@property def has_tool_calls(self) -> bool`: `bool(self.tool_calls)` を返す。 |

### 3.2 `ChatMessage` のファクトリメソッドおよび操作メソッド

フィールド名（`tool_results`）との名前衝突を避けつつ簡潔に構築できるよう、以下のメソッドを提供します。

* **`ChatMessage.user(cls, text: str) -> ChatMessage`**
  * `cls(role="user", text=text)` を返す。
* **`ChatMessage.assistant(cls, text: str = "", *, tool_calls: Sequence[ToolCall] = (), thoughts: Sequence[str] = (), provider_name: str | None = None, provider_payload: Any = None) -> ChatMessage`**
  * `cls(role="assistant", text=text, tool_calls=tuple(tool_calls), thoughts=tuple(thoughts), provider_name=provider_name, provider_payload=provider_payload)` を返す。
* **`ChatMessage.tool_result(cls, name: str, result: Any, *, call_id: str = "") -> ChatMessage`**
  * 単一ツール実行結果メッセージ `cls(role="tool", tool_results=(ToolResult(name=name, result=result, call_id=call_id),))` を返す。
* **`ChatMessage.from_tool_results(cls, results: Sequence[ToolResult]) -> ChatMessage`**
  * 複数ツール結果（並列ツール呼び出し応答等）を1メッセージにまとめて構築する。
* **`with_text(self, new_text: str) -> ChatMessage`**
  * テキストを差し替えた新しい `ChatMessage` を返す。
  * **重要仕様**: テキストを書き換えた場合、元の `provider_payload`（Gemini `types.Content` 等）は内容不整合となるため、必ず **`provider_name=None, provider_payload=None` へリセット**する（`ChatSession.build_request_contents()` で作業前提資料を注入する際の安全性確保）。

---

## 4. `src/gemio/core/llm_client.py` 詳細設計

外部SDKに依存しない抽象クライアントインターフェースおよびトークン使用量集計モジュールです（依存先は標準ライブラリと `gemio.core.llm_types`・`gemio.core.models` のみ）。

### 4.1 共通リトライ定数
* `RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}`
* `DEFAULT_MAX_RETRIES = 3`
* `DEFAULT_INITIAL_BACKOFF = 2.0`
* `DEFAULT_BACKOFF_FACTOR = 2.0`

### 4.2 `TokenUsageTracker` の拡張仕様
現行の全メソッド・スナップショット辞書キー・集計仕様を維持したまま、`record()` の入力対応を拡張します。

* **`record(self, response: Any, source: str = "chat") -> None`**:
  1. `source == "compaction"` なら `compaction_api_calls += 1`、それ以外は `chat_api_calls += 1`。`total_api_calls += 1`。
  2. 入力 `response` から以下の優先順位でトークン使用量を取り出す：
     * `isinstance(response, TokenUsage)` ➔ そのまま使用
     * `isinstance(response, LLMResponse)` ➔ `response.usage` を使用（`None` の場合は加算せず return）
     * それ以外 ➔ 従来通り `getattr(response, "usage_metadata", None)` を抽出（`None` の場合は加算せず return）
  3. 正の整数（`bool` 除外）のみ採用する `_safe_int` で各数値を正規化し、`total_tokens == 0` の場合は `prompt + completion + thoughts + tool_use` で補完する（`cached` は内訳のため合算除外 — 現行と完全同一）。
  4. `source == "chat"` の場合のみ `last_prompt_tokens`, `last_candidates_tokens`, `last_total_tokens` を更新し、累積カウンタ群へ加算する。

### 4.3 `LLMClient(ABC)` 抽象契約

```python
class LLMClient(ABC):
    model_name: str
    token_tracker: TokenUsageTracker

    @property
    @abstractmethod
    def provider_name(self) -> str: ...

    @abstractmethod
    def set_model(self, model_name: str) -> None: ...

    @abstractmethod
    def generate(
        self,
        messages: Sequence[ChatMessage],
        config: GenerationConfig | None = None,
        *,
        model: str | None = None,
        on_retry_warning: Callable[[str], None] | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        initial_delay: float = DEFAULT_INITIAL_BACKOFF,
        backoff_factor: float = DEFAULT_BACKOFF_FACTOR,
        usage_source: str = "chat",
    ) -> LLMResponse: ...

    @abstractmethod
    def count_tokens(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str | None = None,
        system_instruction: str | None = None,
    ) -> int | None: ...

    @abstractmethod
    def list_available_models(self, *, force_refresh: bool = False) -> list[ModelInfo]: ...

    @abstractmethod
    def get_model_info(
        self,
        model: str | None = None,
        *,
        force_refresh: bool = False,
    ) -> ModelInfo | None: ...

    @abstractmethod
    def get_cached_model_info(self, model: str | None = None) -> ModelInfo | None: ...

    @abstractmethod
    def get_cached_models(self) -> list[ModelInfo] | None: ...

    @abstractmethod
    def supports_thinking(self, model: str | None = None) -> bool: ...

    @abstractmethod
    def close(self) -> None: ...
```

#### 共通リトライヘルパー（`LLMClient._execute_with_retry`）
* 各プロバイダ実装で指数バックオフロジックが重複しないよう、`LLMClient` に protected メソッドとして実装する：
  * 引数: `operation: Callable[[], T]`, `*, is_retryable: Callable[[Exception], bool]`, `on_retry_warning: Callable[[str], None] | None = None`, `max_retries: int = DEFAULT_MAX_RETRIES`, `initial_delay: float = DEFAULT_INITIAL_BACKOFF`, `backoff_factor: float = DEFAULT_BACKOFF_FACTOR`
  * 動作: `attempt` を `0 .. max_retries` まで回し、例外時に `attempt < max_retries and is_retryable(e)` であればジッター付き待機時間 `max(1.0, delay + random.uniform(-0.5, 0.5) * min(delay, 2.0))` を算出して `on_retry_warning` 通知 ➔ `time.sleep(wait_time)` ➔ `delay *= backoff_factor` で再試行する（現行 `GenAIClient.generate_content` の待機・通知フォーマットと完全一致）。
* `LLMClient.is_retryable_error(err: Exception) -> bool` として、`ConnectionError`, `TimeoutError`, `OSError` および標準的な HTTP ステータス/混雑キーワード判定も提供し、`GenAIClient` では `errors.APIError` 判定を加えた静的メソッドを定義して後方互換を保つ。

---

## 5. `src/gemio/core/client.py`（`GenAIClient` 変換層・互換維持）詳細設計

`src/gemio/core/client.py` は **プロジェクト内で唯一の `google.genai` 境界モジュール** となります。

### 5.1 エクスポートおよび継承
* `LLMClient`, `TokenUsageTracker`, `RETRYABLE_STATUS_CODES`, `DEFAULT_MAX_RETRIES`, `DEFAULT_INITIAL_BACKOFF`, `DEFAULT_BACKOFF_FACTOR` を `gemio.core.llm_client` から import し、既存利用者のためそのまま再公開する。
* `GenAIClient(LLMClient)` とし、`provider_name` プロパティは `"gemini"` を返す。

### 5.2 中立型 ⇄ `google.genai.types` 相互変換ヘルパー

#### (1) `_to_genai_contents(messages: Sequence[ChatMessage]) -> list[types.Content]`
1. **プロバイダペイロード優先復元**:
   * `msg.provider_name == "gemini" and msg.provider_payload is not None` の場合、`msg.provider_payload`（元の `types.Content`）をそのまま `contents` へ追加する。
   * これにより、Gemini Thinking モデルが返すパート固有属性（`thought_signature` 等）を次ターンへ 100% 無損失で引き継ぐ。
2. **`role == "user"`**:
   * `types.Content(role="user", parts=[types.Part.from_text(text=msg.text)])` を生成。
3. **`role == "assistant"`**（`provider_payload` がない場合、例: 要約展開やテスト用構築メッセージ）:
   * `parts: list[types.Part] = []`
   * `msg.text` が非空なら `parts.append(types.Part.from_text(text=msg.text))`
   * `msg.tool_calls` の各 `tc` について `parts.append(types.Part.from_function_call(name=tc.name, args=dict(tc.arguments)))`
   * `parts` が空のままの場合（空応答など）は `parts.append(types.Part.from_text(text=""))` を補完。
   * `types.Content(role="model", parts=parts)` を生成。
4. **`role == "tool"`**:
   * `msg.tool_results` の各 `tr` について `types.Part.from_function_response(name=tr.name, response={"result": tr.result})` を生成。
   * `types.Content(role="user", parts=parts)` として追加する。

#### (2) `_to_genai_config(self, config: GenerationConfig | None, *, model: str) -> dict[str, Any]`
`config is None` の場合は空辞書 `{}` を返す。指定がある場合は以下のルールで構築する（現行 `ChatAgent._build_generation_config()` および `ContextCompactor.compact()` と完全同等の辞書を生成）：
* `temperature is not None` ➔ `"temperature": config.temperature`
* `response_mime_type` ➔ `"response_mime_type": config.response_mime_type`
* `system_instruction`（非空または明示設定時）➔ `"system_instruction": config.system_instruction`
* `max_output_tokens is not None` ➔ `"max_output_tokens": config.max_output_tokens`
* `tools` が非空の場合:
  * `"tools": list(config.tools)`
  * `config.disable_automatic_function_calling` が `True` なら `"automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True)` を付与（※ツール不使用時は付与しない）。
* `config.include_thoughts` が `True` かつ `model` が `self._thinking_disabled_models` に未登録の場合:
  * `"thinking_config": types.ThinkingConfig(include_thoughts=True)` を付与。

#### (3) `_extract_token_usage_from_genai(response: Any) -> TokenUsage | None`
`usage = getattr(response, "usage_metadata", None)` が `None` なら `None` を返す。存在すれば非負の整数（`bool` 除外）で各項目を抽出し、`total_tokens == 0` 時の自動合算（`prompt + completion + thoughts + tool_use`）も反映した `TokenUsage` を構築して返す。

#### (4) `_from_genai_response(response: Any) -> LLMResponse`
1. **Thinking パートの抽出**:
   * `candidates[0].content` の `parts` を走査し、`getattr(part, "thought", False) is True` かつ `part.text` が空白以外の文字列であれば `part.text.strip()` を `thoughts` に追加する。
2. **ToolCall の抽出**:
   * `getattr(response, "function_calls", None)` が存在すればそれを走査し、各 `fc` から `ToolCall(name=fc.name, arguments=dict(getattr(fc, "args", None) or {}), id=str(getattr(fc, "id", None) or ""))` を構築する。
3. **応答テキストの安全な抽出**:
   * `tool_calls` が存在する場合、SDK の `response.text` プロパティ参照時に出ることがある `"there are non-text parts in the response"` 警告を回避するため、`parts` 内の `thought` でないテキストパート（`getattr(part, "thought", False) is not True` かつ `isinstance(getattr(part, "text", None), str)`）を結合する。
   * `tool_calls` がない場合は `getattr(response, "text", None) or ""` を取得する。
4. **`assistant_message` の構築**:
   * `raw_content = getattr(candidates[0], "content", None)` を取得し、`ChatMessage.assistant(text=text, tool_calls=tool_calls, thoughts=thoughts, provider_name="gemini", provider_payload=raw_content)` を構築する（`raw_content is None` の場合は `provider_name=None` とする）。
5. `LLMResponse(text=text, tool_calls=tool_calls, thoughts=thoughts, usage=usage, assistant_message=assistant_msg, raw_response=response)` を返す。

### 5.3 `generate()` と Thinking 400 フォールバック・リトライ統合フロー
`GenAIClient.generate(...)` は以下の流れで実行します：
1. `target_model = resolve_model_name(model) if model else self.model_name`
2. `sdk_contents = self._to_genai_contents(messages)`
3. `active_config = self._to_genai_config(config, model=target_model)`
4. `_execute_with_retry(...)` へ渡す `operation()` 内で以下を実行：
   * `self._sdk_client.models.generate_content(model=target_model, contents=sdk_contents, config=active_config)` を呼び出す。
   * 例外発生時、`"thinking_config" in active_config and self.is_thinking_unsupported_error(e)` に該当した場合は、`self._thinking_disabled_models.add(target_model)` を記録し、`active_config` から `"thinking_config"` を除去した上で直ちに `models.generate_content(...)` を再実行する（※もしこの再実行で 503 等の一時エラーが出た場合も外側の `_execute_with_retry` が自然にリトライを拾う）。
5. 取得した SDK レスポンスを `llm_response = self._from_genai_response(sdk_response)` で変換する。
6. `self.token_tracker.record(llm_response, source=usage_source)` を実行してトークン統計を更新し、`llm_response` を返す。

### 5.4 `count_tokens()` の中立型 ＆ 既存型両対応（Stage 1 移行期仕様）
Stage 1〜2 の間は既存の `ChatSession.build_request_contents()` が `list[types.Content]` を返すため、`GenAIClient.count_tokens(messages, ...)` は入力要素を検査し、以下の両方を安全に受け付けられるようにします：
* 空でない先頭要素（または全要素）が `ChatMessage` インスタンスの場合 ➔ `self._to_genai_contents(messages)` で `list[types.Content]` へ変換。
* 従来の `types.Content` 等の場合 ➔ 従来通り `list(messages)` として扱う。
* `system_instruction` が非空文字列の場合は従来通り先頭に `types.Content(role="user", parts=[types.Part.from_text(text=system_instruction)])` を挿入して `self._sdk_client.models.count_tokens(...)` へ渡す。

### 5.5 `generate_content()` の維持
* 既存の `GenAIClient.generate_content(...)` は Stage 1〜4 の無破壊移行期間中、そのまま維持する（既存挙動および境界テストとの完全互換を保持）。整理・保守方針の確定は Stage 5 で実施する。

---

## 6. `tests/helpers/fake_client.py`（`FakeLLMClient`）詳細設計

Stage 3〜4 において `google.genai` 非依存テストを構築するための共通テストフェイクです（`tests/helpers/__init__.py` も配置）。

### 6.1 記録データ構造
* **`FakeGenerateCall`** (`@dataclass(frozen=True)`):
  * `messages: tuple[ChatMessage, ...]`
  * `config: GenerationConfig | None`
  * `model: str`
  * `usage_source: str`
* **`FakeCountTokensCall`** (`@dataclass(frozen=True)`):
  * `messages: tuple[ChatMessage, ...]`
  * `model: str`
  * `system_instruction: str | None`

### 6.2 `FakeLLMClient(LLMClient)` の主な仕様
* **`__init__` 引数**:
  * `model_name: str = DEFAULT_AI_MODEL_NAME`
  * `api_key: str | None = None`
  * `token_tracker: TokenUsageTracker | None = None`
  * `responses: Sequence[LLMResponse | Exception | Callable[..., LLMResponse]] | None = None`
  * `available_models: Sequence[ModelInfo] | None = None`
  * `initial_cached_models: Sequence[ModelInfo] | None = None`
  * `thinking_models: set[str] | Iterable[str] | None = None`
  * `supports_thinking_default: bool = False`
  * `count_tokens_result: int | None | Callable[..., int | None] = None`
* **`provider_name`**: `"fake"` を返す。
* **`generate(...)` の動作**:
  1. `target_model = resolve_model_name(model) if model else self.model_name`
  2. `self.generate_calls.append(FakeGenerateCall(messages=tuple(messages), config=config, model=target_model, usage_source=usage_source))`（呼び出し元によるリストミューテーションの影響を受けないようタプルコピー保存）。
  3. 内部の `deque` キューから次のアイテムを取り出し（キューが空ならデフォルト `LLMResponse(text="")`、または `raise_on_empty=True` 指定時は `AssertionError`）：
     * `Exception` インスタンス（または例外クラス）であれば送出する。
     * `callable` であれば `(messages, config, target_model)` を渡して呼び出し結果を得る。
     * `LLMResponse` であればそのまま使用する。
  4. 結果取得成功時は `self.token_tracker.record(resp, source=usage_source)` を実行して返す。
* **`queue_response(*items)`**: テスト途中から追加の応答・例外を積む補助メソッド。
* **モデルカタログ・Thinking 制御**:
  * `supports_thinking(model)`: `target_model in self._thinking_models` または `supports_thinking_default` を返す。
  * `list_available_models(force_refresh)`: `list_models_calls` をインクリメントし、`available_models`（未指定時は `get_fallback_model_catalog()`）をキャッシュへ反映して返す。
  * `get_cached_models()` / `get_cached_model_info()`: キャッシュ済みがあれば返し、未取得時は `None`。
* **`count_tokens(...)`**: `count_tokens_calls` に記録し、`count_tokens_result`（callable なら呼び出し結果、整数または `None` ならその値、未指定時は `0` またはテキスト長ベースの簡易値を返さず明示値 `None` / 設定値）を返す。
* **`make_factory(...)` クラスメソッド**:
  * Stage 2 以降の `GemioController(cfg, client_factory=...)` で使いやすいように、生成された `FakeLLMClient` インスタンスをリストへ蓄積しつつキーワード引数 `(model_name, api_key, token_tracker)` を受け取るファクトリ関数を返すユーティリティ。

---

## 7. テスト計画（Stage 1 追加・更新対象）

### 7.1 `tests/test_core_llm_types.py`（新設）
1. **外部SDK完全非依存 AST 検証**:
   * `src/gemio/core/llm_types.py` と `src/gemio/core/llm_client.py` のインポート文を `ast.parse` で走査し、`google`・`openai`・`textual` 等を一切インポートしていないことを検証する。
2. **中立データ構造・ファクトリ検証**:
   * `ChatMessage.user()`, `ChatMessage.assistant()`, `ChatMessage.tool_result()`, `ChatMessage.from_tool_results()` の構築と不変性。
   * `ChatMessage.with_text()` がテキストを差し替えると同時に `provider_name` と `provider_payload` を必ずクリアすること。
   * `GenerationConfig` と `LLMResponse` のタプル正規化、`assistant_message` 自動補完、`has_tool_calls` プロパティ。
3. **`TokenUsageTracker` 中立型対応検証**:
   * `TokenUsage` 単体および `LLMResponse(usage=TokenUsage(...))` 渡しの双方で `chat` / `compaction` の集計と `total_tokens == 0` 自動合算が正しく動作すること。
4. **`FakeLLMClient` 単体検証**:
   * スクリプト応答キュー（`LLMResponse` / `Exception` / コールバック）の消費と `generate_calls` スナップショット記録、`token_tracker.record()` 連動、モデルカタログキャッシュ、`supports_thinking` 判定、`close()` 記録。

### 7.2 `tests/test_core_client_and_models.py`（境界テスト追記）
1. **`GenAIClient` が `LLMClient` を継承し `provider_name == "gemini"` であること**。
2. **中立型 ⇄ `google.genai.types` 往復変換検証**:
   * `user` / `assistant` / `tool`（単一・複数 `ToolResult`）の `_to_genai_contents` 変換。
   * Gemini Thinking モデルの `thought_signature` 等を模した `types.Content` が `_from_genai_response` で `assistant_message.provider_payload` へ保存され、次回の `generate()` 送信時に無損失で復元送信されること。
   * `GenerationConfig` の `_to_genai_config` 変換（ツール有時は `AutomaticFunctionCallingConfig(disable=True)` が付き、ツール無し時は付かないこと、Thinking 対応有無による `ThinkingConfig` 付与）。
3. **`GenAIClient.generate()` の結合境界検証**:
   * `patch("google.genai.Client")` 下で、503 リトライ回復、`TokenUsage` 集計、および Thinking 400 エラー時の自動フォールバック（`_thinking_disabled_models` 記録・設定除外再試行）が動作すること。
4. **`GenAIClient.count_tokens()` の中立型対応検証**:
   * `list[ChatMessage]` を渡した際に `types.Content` へ変換され、`system_instruction` を先頭に含めて SDK の `count_tokens` へ渡されること（従来の `list[types.Content]` 渡しも継続動作すること）。

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-12-01 | AI Agent | 設計完了（実装準備中） | 初版作成。案B（`LLMClient` / `TokenUsageTracker` の `core/llm_client.py` 先取り分離）に基づき、Stage 1 の全モジュール・データ構造・変換仕様・テスト計画を策定。 |
| 2026-12-01 | AI Agent | 実装完了（現行） | Stage 1 の実装（`core/llm_types.py`, `core/llm_client.py`, `core/client.py`, `tests/helpers/fake_client.py`）および全150件のテストPASSを確認。 |
