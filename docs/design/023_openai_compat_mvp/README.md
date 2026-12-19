# #023 OpenAI 互換クライアント実装（MVP）全体設計 ＆ 作業計画書

**作成日:** 2026年12月07日  
**最終更新日:** 2026年12月20日  
**ステータス:** 一部更新（#027 参照）  
**対象システム:** `src/gemio/core/tools/schema.py` *(新)*, `src/gemio/core/openai_client.py` *(新)*, `src/gemio/core/{llm_types,agent,models,__init__}.py`, `src/gemio/app/{config,controller,state}.py`, `src/gemio/cli/main.py`, `src/gemio/tui/{app.py,screens/model.py,widgets/welcome.py}`, `src/gemio/__init__.py`, `pyproject.toml`, `requirements.txt`, `tests/`  

### 【要約】
`#021`（`google-genai` 依存局所化）および `#022`（`in_container` 廃止）の完了を前提に、Gemio から公式 OpenAI API および OpenAI 互換サーバー（Ollama / LM Studio / vLLM / OpenRouter / LiteLLM 等）を利用してコーディングエージェントの自律開発ループを実行できるようにする **MVP（最小必須構成）** の全体設計および段階的作業計画です。必須機能と未サポート範囲を明確に切り分け、`openai` SDK 依存を `src/gemio/core/openai_client.py` の 1 ファイルへ局所化します。

> **💡 後続仕様に関する注記（2026-12-20）:** 本設計書は MVP 時点の設計記録です。MVP 時の「`GET /models` 非呼び出し・現在モデル 1 件のみ返す」暫定仕様（`OpenAICompatClient.list_available_models()` / `get_cached_models()`）は、後続の [`#027` OpenAI 互換 動的モデル一覧取得 ＆ モデル／思考深度モーダル刷新](../027_openai_dynamic_model_list_and_modal_redesign.md) により、`GET /models` からの動的モデル一覧取得・キャッシュ・エラー時フォールバック・独自拡張フィールド（コンテキスト上限等）の安全取得へ拡張されています。あわせて `ModelSelectModal` はファジー検索・入力欄主導操作・固定高さ・表示件数上限・`[一覧更新]` ボタン対応へ刷新され、思考深度選択は独立した `ThinkingSelectModal` へ分離されています。現行の正確な仕様は [`manuals/07_ARCHITECTURE_REFERENCE.md`](../../../manuals/07_ARCHITECTURE_REFERENCE.md) および設計書 `#027` を参照してください。

---

## 1. 確定仕様とスコープ定義（Must vs Skip）

### 1.1 確定仕様（合意済み 5 項目）
1. **通信ライブラリ ＆ 依存関係**:
   * 公式 **`openai` Python SDK** を標準依存（`pyproject.toml` の `dependencies` および `requirements.txt`）へ追加する。
   * プロダクションコード内の `openai` import は **`src/gemio/core/openai_client.py` の 1 ファイルのみ**へ局所化し、AST 境界ガードテスト（`tests/test_architecture_boundaries.py`）で強制する（`google-genai` ➔ `core/client.py` と完全対称）。
2. **プロバイダ判定ルール**:
   * CLI オプションとして `--provider {gemini,openai}`（省略時既定: `gemini`）および `--base-url URL` を追加する。
   * **`--base-url` のみ指定して `--provider` を省略した場合は、自動で `openai` 扱いとする**。
   * なお、ホスト環境変数 `OPENAI_BASE_URL` の存在だけではデフォルトの `gemini` 起動を自動切替しない（意図しない切替事故を防止。`provider == "openai"` と判定された場合に `--base-url` 未指定なら `OPENAI_BASE_URL` をフォールバック参照する）。
3. **モデル指定ルール**:
   * **OpenAI 時は `--model` の指定を必須**とし、未指定時は起動前検証（`AppStartupError`）で分かりやすくエラー終了する。
   * Gemini 時は従来通り `--model` 省略時に `DEFAULT_AI_MODEL_NAME`（`"gemini-4-neon"`）を使用する（既存互換 100% 維持）。
   * OpenAI 時は Gemini 用モデルエイリアス（`default`, `latest`, `4`, `neon` 等）を一切適用せず、指定されたモデル ID をそのまま使用する。
4. **API キーの扱い**:
   * **OpenAI 時は `OPENAI_API_KEY` 未設定でも起動エラーにしない**。
   * `openai.OpenAI()` は `api_key` が空かつ環境変数未設定だと `OpenAIError` を送出するため、引数および `OPENAI_API_KEY` 環境変数のいずれも空の場合は内部でダミー値（`"not-needed"`）を補完してクライアントを初期化する（ローカル LLM を無設定で利用可能。公式 OpenAI 等で実際にキーが必要な場合は API 側からの 401 応答により通知される）。
5. **壊れたツール引数 JSON のリカバリ**:
   * モデルから返却された `tool_calls[].function.arguments` の JSON パースに失敗した、またはデコード結果が JSON オブジェクト（`dict`）でなかった場合、**例外でターンを中断せず、該当 `tool_call_id` に対して `[ERROR]` ツール結果を返却して AI に再試行させる**。

### 1.2 MVP 機能仕分け（Must vs 未サポート）
| 区分 | 機能項目 | `#023`（MVP）での扱い |
| :---: | :--- | :--- |
| **✅ 必須 (Must)** | Chat Completions API (`/chat/completions`) 通信 | `OpenAICompatClient(LLMClient)` で実装 |
| **✅ 必須 (Must)** | Python 関数 ➔ OpenAI `tools` JSON Schema 変換 | `src/gemio/core/tools/schema.py` を標準ライブラリのみで新設 |
| **✅ 必須 (Must)** | `tool_call_id` 往復・壊れた引数 JSON 再試行・`ToolResult` 文字列化 | `ToolCall.parse_error`、`ChatAgent` 分岐、JSON シリアライズを実装 |
| **✅ 必須 (Must)** | マルチターン履歴・`system_instruction`・`/materials`・`/compact` 要約 | 既存 `ChatAgent` / `ChatSession` / `ContextCompactor` を無修正または最小変更で連携 |
| **✅ 必須 (Must)** | モデル名解決のプロバイダ分離 | `resolve_model_name(..., provider=...)` 化および TUI の誤変換排除 |
| **✅ 必須 (Must)** | 一時エラー自動リトライ・タイムアウト・`usage` 集計 | `LLMClient._execute_with_retry()` 再利用、`TokenUsage` 正規化 |
| **⏭️ 未サポート (Skip)** | 動的モデル一覧取得（`GET /models`）・スペック詳細 | `list_available_models()` は現在モデルの 1 件リストのみ返却（`/model <名前>` 直接入力で切替） |
| **⏭️ 未サポート (Skip)** | `count_tokens()` による `/compact` 直後の即時再計測 | 常に `None` を返す（次ターン応答の `usage.prompt_tokens` で自動更新） |
| **⏭️ 未サポート (Skip)** | Thinking 制御・`reasoning_effort`・`<think>` タグ分離 | `supports_thinking()` は `False` 固定（※応答オブジェクトに `reasoning_content` / `reasoning` が含まれていた場合のみ軽量に `thoughts` へ抽出） |
| **⏭️ 未サポート (Skip)** | 推論モデル固有パラメータの自動 400 フォールバック | 対象外（`response_mime_type == "text/plain"` 時に `response_format` を送らない最小配慮のみ実施） |
| **⏭️ 未サポート (Skip)** | セッション中のプロバイダ切替（`/provider`） | 対象外（起動時固定） |
| **⏭️ 未サポート (Skip)** | Responses API / Azure OpenAI 独自認証 | 対象外（Chat Completions + Bearer 認証のみ） |

---

## 2. コンポーネント詳細設計

### 2.1 Python 関数 ➔ OpenAI JSON Schema 変換器（`src/gemio/core/tools/schema.py` 新設）
外部 SDK に一切依存せず、Python 標準ライブラリ（`inspect`, `typing`, `types`, `pathlib`, `re`）のみで実装します。

* **公開関数**:
  * `callable_to_openai_tool_schema(func: Callable[..., Any]) -> dict[str, Any]`
  * `callables_to_openai_tools(funcs: Sequence[Callable[..., Any]]) -> list[dict[str, Any]]`
* **出力フォーマット**:
  ```python
  {
      "type": "function",
      "function": {
          "name": func_name,
          "description": description_text,
          "parameters": {
              "type": "object",
              "properties": { ... },
              "required": [ ... ],
          },
      },
  }
  ```
* **対応する型注釈マッピング**（Gemio 内の `Project` / `DeveloperProject` / `DynamicToolsetProvider` / `SkillManager` / `examples/tools/tavily_search.py` の全ツール関数を網羅）:
  * `str`, `Path` ➔ `{"type": "string"}`
  * `int` ➔ `{"type": "integer"}`
  * `float` ➔ `{"type": "number"}`
  * `bool` ➔ `{"type": "boolean"}`
  * `list[T]` / `Sequence[T]` ➔ `{"type": "array", "items": <T schema>}`（型引数なし `list` は `{"type": "array"}`）
  * `dict[K, V]` ➔ `{"type": "object"}`（`V` が具体型なら `additionalProperties` 付与可）
  * `Literal[v1, v2, ...]` ➔ `{"type": <推論型>, "enum": [v1, v2, ...]}`
  * `T | None` / `Optional[T]` ➔ `T` のスキーマを採用（デフォルト値がある場合は `required` から除外。互換サーバー間の `anyOf` 非対応トラブルを避けるため、単純な `T | None` は素直に `T` の型表現へ落とす）
  * `T1 | T2`（`None` 以外の Union、例 `str | Path`）➔ 同一 JSON 型なら単一型（`string`）、異種なら `anyOf`
  * 型注釈なし / `Any` / 未対応型 ➔ 安全フォールバック `{"type": "string"}`（例外で落ちないこと）
* **Docstring 解析**:
  * Google スタイル Docstring の `Args:` セクションから各パラメータの説明文（複数行インデント継続含む）を抽出し、該当プロパティの `"description"` に設定する。
  * 関数全体の `"description"` は `Args:` / `Returns:` / `Raises:` 手前の概要文を採用する。
* **`strict` フラグ**: OpenAI 互換サーバーとの互換性およびデフォルト引数付きパラメータの安全性を優先し、未設定（`strict` 非付与）とする。

### 2.2 壊れたツール引数 JSON の再試行設計（`core/llm_types.py`, `core/agent.py`）
* **`ToolCall` 拡張 (`src/gemio/core/llm_types.py`)**:
  ```python
  @dataclass(frozen=True)
  class ToolCall:
      name: str
      arguments: dict[str, Any] = field(default_factory=dict)
      id: str = ""
      parse_error: str | None = None
  ```
  * デフォルト `None` のため既存コード・既存テストとの後方互換性は 100% 維持される。
* **`ChatAgent._execute_agent_loop()` (`src/gemio/core/agent.py`)**:
  * `tool_call.parse_error` が非 `None` の場合、**ツール実行・承認確認・クォータ加算・`executed_calls` 加算を行わず**、ログへ警告を出した上で以下の `ChatMessage.tool_result` を `turn_contents` に追加する：
    ```python
    ChatMessage.tool_result(
        name=func_name,
        result=(
            f"[ERROR] ツール '{func_name}' の引数 JSON の解析に失敗しました"
            f"（{tool_call.parse_error}）。有効な JSON オブジェクト形式で再度呼び出してください。"
        ),
        call_id=tool_call.id,
    )
    ```
  * 同一レスポンス内の他ツール呼び出しも通常通り処理し、ループを継続して AI に自己修正・再試行させる（`max_iterations` により無限リトライも防止）。

### 2.3 `OpenAICompatClient(LLMClient)` 設計（`src/gemio/core/openai_client.py` 新設）
プロジェクト内で唯一 `openai` SDK へ直接依存する境界モジュールです。

* **コンストラクタ**:
  ```python
  class OpenAICompatClient(LLMClient):
      def __init__(
          self,
          model_name: str,
          api_key: str | None = None,
          base_url: str | None = None,
          token_tracker: TokenUsageTracker | None = None,
          timeout: float = DEFAULT_OPENAI_TIMEOUT,  # 例: 120.0 秒
      ) -> None:
  ```
  * `model_name`: `model_name.strip()`（空文字なら `ValueError`）。Gemini エイリアスは適用しない。
  * `effective_api_key = (api_key or "").strip() or os.environ.get("OPENAI_API_KEY", "").strip() or "not-needed"`
  * `effective_base_url = (base_url or "").strip() or os.environ.get("OPENAI_BASE_URL", "").strip() or None`
  * `self._sdk_client = openai.OpenAI(api_key=effective_api_key, base_url=effective_base_url, timeout=timeout, max_retries=0)`
    * ※SDK 内部の自動リトライは `max_retries=0` で無効化し、`LLMClient._execute_with_retry()` へ一本化することで、TUI へのリトライ警告ログ通知と待機時間制御を Gemini 側と統一する。
* **主要メソッド仕様**:
  * `provider_name` ➔ `"openai"`
  * `set_model(model_name)` ➔ `self.model_name = model_name.strip()`（空なら変更しない/エラー）
  * `list_available_models()` / `get_cached_models()` ➔ `[ModelInfo(model_id=self.model_name, description="OpenAI 互換モデル", is_dynamic=False)]`
  * `get_model_info()` / `get_cached_model_info()` ➔ `None`（または現在モデルの最小 `ModelInfo`）
  * `supports_thinking()` ➔ `False`
  * `count_tokens()` ➔ `None`
  * `close()` ➔ `self._sdk_client.close()`
* **メッセージ変換 (`_to_openai_messages`)**:
  * `config.system_instruction` が非空なら先頭に `{"role": "system", "content": config.system_instruction}` を追加。
  * `role == "user"` ➔ `{"role": "user", "content": msg.text}`
  * `role == "assistant"`:
    * `tool_calls` あり ➔ `{"role": "assistant", "content": msg.text or None, "tool_calls": [{"id": tc.id or f"call_{i}", "type": "function", "function": {"name": tc.name, "arguments": json.dumps(tc.arguments, ensure_ascii=False)}} ...]}`
    * `tool_calls` なし ➔ `{"role": "assistant", "content": msg.text}`
    * ※`provider_name == "openai"` で `provider_payload` がある場合、将来拡張余地は残しつつ、壊れた JSON 再送による 400 回避のため `arguments` は常に正規化済み JSON を送る。
  * `role == "tool"`:
    * `msg.tool_results` の各 `tr` を 1 メッセージずつ展開：`{"role": "tool", "tool_call_id": tr.call_id, "content": _serialize_tool_result(tr.result)}`
    * `_serialize_tool_result`: `str` はそのまま、`None` は `""`、その他（`dict` / `list` / `int` / `bool` 等）は `json.dumps(val, ensure_ascii=False, default=str)`。
* **生成パラメータ変換 (`_to_openai_kwargs`)**:
  * `model`, `messages` を設定。
  * `temperature is not None` ➔ `temperature` を設定。
  * `max_output_tokens is not None` ➔ `max_tokens` を設定。
  * `response_mime_type`: `"text/plain"` または `None` の場合は **`response_format` を送らない**。`"application/json"` の場合のみ `{"type": "json_object"}` を送る。
  * `tools` が非空の場合のみ `tools = callables_to_openai_tools(config.tools)` を付与。
* **レスポンス変換 (`_from_openai_response`)**:
  * `choices[0].message` から `content`、`tool_calls`、および任意属性 `reasoning_content` / `reasoning` を抽出。
  * `tool_calls` の各要素について：
    * `id` が空なら `f"call_{idx}"` を補完。
    * `function.arguments`（空文字は `{}` 扱い）を `json.loads()`。失敗または `not isinstance(parsed, dict)` の場合は `ToolCall(name=..., arguments={}, id=call_id, parse_error=...)` を生成。
  * `usage` から `TokenUsage` を構築：
    * `prompt_tokens`, `completion_tokens`, `total_tokens`
    * `completion_tokens_details.reasoning_tokens` ➔ `thoughts_tokens`
    * `prompt_tokens_details.cached_tokens` ➔ `cached_tokens`
* **リトライ判定 (`is_retryable_error`)**:
  * `openai.RateLimitError`, `openai.APITimeoutError`, `openai.APIConnectionError`, `openai.InternalServerError` ➔ `True`
  * `openai.APIStatusError` で `status_code in RETRYABLE_STATUS_CODES` ➔ `True`、`400 <= status_code < 500`（429 除く）➔ `False`
  * その他は `LLMClient.is_retryable_error(err)` へ委譲。

### 2.4 モデル名解決のプロバイダ分離 ＆ CLI / App / TUI 結線
| レイヤー・ファイル | 変更内容 |
| :--- | :--- |
| **`src/gemio/core/models.py`** | ・`ProviderName = Literal["gemini", "openai"]`（または `VALID_PROVIDERS = ("gemini", "openai")`）を定義。<br>・`resolve_model_name(input_name: str, *, provider: str = "gemini") -> str`: `provider != "gemini"` の場合は前後空白の `strip()` のみ返し、Gemini エイリアスや `models/` 除去を適用しない。<br>・`ModelInfo.summary_label()` のデフォルト文言を `"テキスト生成モデル"` へ中立化。 |
| **`src/gemio/cli/main.py`** | ・`--provider`（`choices=["gemini", "openai"]`, `default=None`）を追加。<br>・`--base-url`（`default=None`）を追加。<br>・`--model` / `-m` の `default` を `None` に変更（既定値解決・必須チェックは `AppConfig.from_namespace()` へ集約）。 |
| **`src/gemio/app/config.py`** | ・`AppConfig` に `provider: str = "gemini"`、`base_url: str | None = None` を追加。<br>・`from_namespace(args)`:<br>  1. `provider`: `args.provider` が明示されていればそれを使用。省略かつ CLI 引数 `args.base_url` が非空なら `"openai"` へ自動判定。それ以外は `"gemini"`。<br>  2. `base_url`: `provider == "openai"` 時は `(args.base_url or os.environ.get("OPENAI_BASE_URL") or "").strip() or None`（`gemini` 時は `None`）。<br>  3. `initial_model`: `provider == "openai"` かつ `args.model` が未指定/空なら `AppStartupError("エラー: OpenAI 互換プロバイダでは --model の指定が必須です。...")` を送出。`gemini` かつ未指定なら `DEFAULT_AI_MODEL_NAME`。<br>・`resolved_initial_model`: `resolve_model_name(self.initial_model, provider=self.provider)`。 |
| **`src/gemio/app/controller.py`** | ・`_init_ai_agents()`: `client_factory` 未指定時、`self.config.provider == "openai"` なら `OpenAICompatClient(model_name=self.current_model, api_key=api_key, base_url=self.config.base_url, token_tracker=self.token_tracker)`、`gemini` なら `GenAIClient(...)` を生成。<br>・`set_model(model_name_or_alias)`: `resolve_model_name(model_name_or_alias, provider=self.config.provider)` を使用。<br>・`get_cached_models()` / `fetch_available_models()`: `ai_client` が常に初期化済み（`#022` 完了後）なので `ai_client` のメソッドへ直接委譲。<br>・`get_snapshot()`: `provider_name=self.config.provider`, `base_url=self.config.base_url` を格納。 |
| **`src/gemio/app/state.py`** | `SessionSnapshot` に `provider_name: str = "gemini"`, `base_url: str | None = None` を追加。 |
| **`src/gemio/tui/screens/model.py`** | ・直接入力確定時に `resolve_model_name(raw)` を呼ばず生の `raw` を返し、`GemioController.set_model()` 側でプロバイダに応じた解決を行うよう修正（OpenAI 時の Gemini エイリアス誤爆を根絶）。<br>・`placeholder` をプロバイダ非依存（または `provider_name` に応じた表記）へ調整。 |
| **`src/gemio/tui/widgets/welcome.py`** | `Model` 行にプロバイダ情報（例: `openai` 時は `Model: <model> (openai)` や `Base URL`）を簡潔に表示（Gemini 時の既存表示互換も配慮）。 |
| **`tests/test_architecture_boundaries.py`** | ・`ALLOWED_PROD_SDK_IMPORTS = {"google": {"src/gemio/core/client.py"}, "openai": {"src/gemio/core/openai_client.py"}}` へ拡張。<br>・`ALLOWED_TEST_SDK_IMPORTS = {"google": {"tests/test_core_client_and_models.py"}, "openai": {"tests/test_core_openai_client.py"}}` へ拡張。<br>・`src/gemio/core/tools/schema.py` を外部 SDK・UI 非依存チェック対象へ追加。 |

---

## 3. 段階的作業計画（Stage 1 〜 Stage 4）

前提: **[`#022`（`in_container` モード廃止）](../022_remove_in_container_mode.md) 完了後に着手する。**

| Stage | 段階名 | 主な作業内容 | 主な対象ファイル | 完了基準（Exit Criteria） | 状態 |
| :---: | :--- | :--- | :--- | :--- | :---: |
| **Stage 1** | **ツール JSON Schema 変換器 ＆ 壊れた引数再試行基盤** *(無破壊)* | ・`core/tools/schema.py` 新設（Python 関数 ➔ OpenAI JSON Schema 変換）<br>・`ToolCall.parse_error` 追加および `ChatAgent._execute_agent_loop()` のパースエラー再試行処理実装<br>・単体テスト追加（Gemio 実ツール全関数の変換検証含む） | `src/gemio/core/tools/schema.py` *(新)*<br>`src/gemio/core/tools/__init__.py`<br>`src/gemio/core/llm_types.py`<br>`src/gemio/core/agent.py`<br>`tests/test_core_tool_schema.py` *(新)*<br>`tests/test_core_agent_chat.py` | ・Gemio の全組み込み/Project/Developer/Tavily ツールのスキーマ変換が 100% 成功<br>・`parse_error` 時にツール未実行・`[ERROR]` 返却・次ループ回復を `FakeLLMClient` で検証済み<br>・既存テスト含む全テスト PASS | ✅ 完了 |
| **Stage 2** | **`OpenAICompatClient` 実装 ＆ SDK 境界テスト・AST ガード更新** | ・`pyproject.toml` / `requirements.txt` に `openai` 追加<br>・`src/gemio/core/openai_client.py` 新設（`OpenAICompatClient(LLMClient)`）<br>・`core/__init__.py`, `gemio/__init__.py` へ公開エクスポート追加<br>・境界テスト `tests/test_core_openai_client.py` 新設<br>・`tests/test_architecture_boundaries.py` の許可境界マップ拡張 | `pyproject.toml`, `requirements.txt`<br>`src/gemio/core/openai_client.py` *(新)*<br>`src/gemio/core/__init__.py`, `src/gemio/__init__.py`<br>`tests/test_core_openai_client.py` *(新)*<br>`tests/test_architecture_boundaries.py` | ・`openai` import が `core/openai_client.py` と `test_core_openai_client.py` のみであることを AST テストで検証<br>・メッセージ/ツール/結果文字列化/壊れた JSON/キー未設定初期化/リトライ/`usage` 正規化を境界テストで網羅<br>・全テスト PASS | ✅ 完了 |
| **Stage 3** | **モデル名解決分離 ＆ CLI / App / TUI 結線** | ・`resolve_model_name(..., provider=...)` 対応と `ModelInfo.summary_label()` 中立化<br>・`cli/main.py` の `--provider`, `--base-url` 追加および `--model` 解決整理<br>・`AppConfig`・`GemioController`・`SessionSnapshot` のプロバイダ結線<br>・`ModelSelectModal` の生入力返却化・`WelcomeBanner` 表示調整<br>・CLI / Controller / TUI テスト追加 | `src/gemio/core/models.py`<br>`src/gemio/app/{config,controller,state}.py`<br>`src/gemio/cli/main.py`<br>`src/gemio/tui/{screens/model.py,widgets/welcome.py}`<br>`tests/test_{cli_main,app_controller_and_commands,tui_modals,core_client_and_models}.py` | ・`--base-url` 単独指定 ➔ `openai` 自動判定、OpenAI 時 `--model` 必須、キー未設定許容、Gemini エイリアス非適用がすべてテスト PASS<br>・既存の Gemini 動作・テストへの回帰ゼロ | ✅ 完了 |
| **Stage 4** | **仕上げ・バージョン更新・ドキュメント同期（`#023` 完了）** | ・バージョン更新（`v0.5.0`：`pyproject.toml`, `src/gemio/__init__.py`, `tests/test_core_tools_and_prompts.py`）<br>・設計書・マニュアル・README・CHANGELOG・PROJECT_SUMMARY の同期更新<br>・手動疎通テストチェックリスト（公式 OpenAI / ローカル互換サーバー）の整理 | `pyproject.toml`, `src/gemio/__init__.py`<br>`README.md`, `CHANGELOG.md`<br>`docs/README.md`, `docs/PROJECT_SUMMARY.md`<br>`manuals/{01,07,08,09}_*.md` | ・全テスト（AST ガード含む）100% PASS<br>・ドキュメントと実装の完全一致を確認 | ✅ 完了 |

---

## 4. 全体の実施順序まとめ（`#022` ➔ `#023`）

```text
[#022] in_container モード廃止・host_docker 一本化
   ├─ Stage A-1: Project / App / TUI から in_container・execution_mode・ApiKeyModal 完全撤去
   └─ Stage A-2: テスト移行・ドキュメント同期 ➔ 全テスト PASS
        │
        ▼
[#023] OpenAI 互換クライアント（MVP）導入
   ├─ Stage 1: core/tools/schema.py 新設 ＋ ToolCall.parse_error 再試行基盤
   ├─ Stage 2: core/openai_client.py (OpenAICompatClient) ＋ 境界テスト ＋ AST ガード拡張
   ├─ Stage 3: モデル名解決分離 ＋ CLI / App / TUI 結線
   └─ Stage 4: v0.5.0 更新・ドキュメント同期 ➔ 全テスト PASS・完了
```

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-12-07 | AI Agent | 設計完了（実装準備中） | 初版作成。確定仕様 5 項目、MVP 機能仕分け（Must vs Skip）、コンポーネント詳細設計、および `#022` 完了後の 4 ステージ作業計画を策定。 |
| 2026-12-09 | AI Agent | 実装完了（現行） | Stage 1〜4 実装・全テスト PASS・`v0.5.0` 更新およびドキュメント同期完了に伴いステータスを `実装完了（現行）` へ更新。 |
| 2026-12-20 | AI Agent | 一部更新（#027 参照） | 後続設計書 [`#027`](../027_openai_dynamic_model_list_and_modal_redesign.md) により、MVP 時の `GET /models` 非呼び出し暫定仕様が動的モデル一覧取得・キャッシュ・フォールバック対応へ拡張された旨の注記を追記し、ステータスを `一部更新（#027 参照）` へ更新。 |
