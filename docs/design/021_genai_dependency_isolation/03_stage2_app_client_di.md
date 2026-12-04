# #021-03 Stage 2 詳細設計書：App層クライアント生成の DI 化 ＆ 公開API整備

**作成日:** 2026年12月03日  
**最終更新日:** 2026年12月03日  
**ステータス:** 実装完了（現行）  
**対象システム:** `src/gemio/app/controller.py`, `src/gemio/core/__init__.py`, `src/gemio/__init__.py`, `tests/test_app_controller_and_commands.py`  

### 【要約】
`#021`（`google-genai` 依存の局所化およびテスト非依存化リファクタリング）の **Stage 2** 詳細設計です。既存呼び出し元および本番動作を一切変更せず（無破壊）、`GemioController` の通信クライアント参照を具象 `GenAIClient` から抽象 `LLMClient` へ緩和し、クライアント生成を外部注入できる `client_factory` DI 引数を導入します。あわせて `gemio.core` およびトップレベル `gemio` の公開 API ファサードへ `LLMClient` と中立ドメイン型（`llm_types`）を追加します。

---

## 1. Stage 2 の目的と完了基準（Exit Criteria）

### 1.1 位置づけ（Parallel Change: Expand フェーズ第2段階）
Stage 1 で新設した中立型（`core/llm_types.py`）、抽象クライアント（`core/llm_client.py`）、および `FakeLLMClient` を、`app` 層（`GemioController`）から無破壊で利用可能にする段階です。  
Stage 2 単体では `ChatAgent` や `core/context/` の内部実装（Stage 3 対象）には触れず、デフォルトの実行経路（`client_factory=None`）は従来通り `GenAIClient` を生成するため、本番動作および既存テストへの破壊的影響はゼロです。

### 1.2 完了基準（Exit Criteria）
1. `GemioController(config)`（`client_factory` 省略時）および CLI / TUI の既存動作が一切変わらず、既存の全テスト（150件）が変更なしで PASS すること。
2. `GemioController(config, client_factory=...)` により、`google.genai.Client` のモックなしで `FakeLLMClient` を注入でき、遅延 API キー入力（`set_api_key`）・モデルカタログ操作・`set_model()`・`token_tracker` 共有・`close()` 解放がテストで検証されていること。
3. `src/gemio/core/__init__.py` および `src/gemio/__init__.py` から `LLMClient` と `llm_types` の公開シンボル群がエクスポートされ、`__all__` に登録されていること。
4. `src/gemio/app/` および `src/gemio/__init__.py` に対する既存の UI フレームワーク非依存 AST テストが引き続き PASS すること。

---

## 2. `src/gemio/app/controller.py`（`GemioController`）詳細設計

### 2.1 インポートと型参照の整理
`GemioController` が抽象契約とトークン追跡を非SDKモジュールから直接参照するよう整理し、`core/client.py` への参照はデフォルトファクトリ `GenAIClient` のみに限定します。

```python
from gemio.core.client import GenAIClient
from gemio.core.llm_client import LLMClient, TokenUsageTracker
```

* これにより、`GemioController` における型注釈上の `google.genai` 間接参照箇所を明確化し、将来の `#022`（`client_factory` のプロバイダ別切替）へ自然に接続できる構造とする。

### 2.2 `GemioController.__init__` の `client_factory` DI 引数設計

#### (1) シグネチャと属性追加
`GemioController.__init__` のキーワード専用引数に `client_factory` を追加します。

```python
    def __init__(
        self,
        config: AppConfig,
        *,
        interaction_handler: InteractionHandler | None = None,
        approval_callback: Callable[[str], str | bool] | None = None,
        ask_user_callback: Callable[[str, list[str] | None, str], str] | None = None,
        iteration_limit_callback: Callable[[], tuple[bool, int]] | None = None,
        secret_request_callback: Callable[[str, str], str | None] | None = None,
        quota_confirm_callback: Callable[[str, str, int, int], tuple[bool, int | None]]
        | None = None,
        api_key: str | None = None,
        user_home_dir: str | Path | None = None,
        client_factory: Callable[..., LLMClient] | None = None,
    ) -> None:
```

* インスタンス属性として以下を保持・定義します：
  * `self._client_factory: Callable[..., LLMClient] | None = client_factory`
  * `self.ai_client: LLMClient | None = None` *(従来の `GenAIClient | None` から緩和)*

#### (2) `client_factory` 呼び出し契約
`_init_ai_agents(self, api_key: str | None = None) -> None` 内で、以下のキーワード引数契約に従ってクライアントを生成します。

```python
        factory = self._client_factory or GenAIClient
        self.ai_client = factory(
            model_name=self.current_model,
            api_key=api_key,
            token_tracker=self.token_tracker,
        )
        self.current_model = self.ai_client.model_name
```

* **契約仕様**:
  * 引数は必ずキーワード引数 `(model_name=..., api_key=..., token_tracker=...)` で渡す。
  * 戻り値は `LLMClient` インスタンスとする。
  * デフォルトの `GenAIClient.__init__(self, model_name=..., api_key=..., token_tracker=...)` および Stage 1 で実装済みの `FakeLLMClient.make_factory()` の双方が、このキーワード引数契約をそのまま満たす。
  * `client_factory` に `MagicMock` やカスタムの `lambda *, model_name, api_key, token_tracker: ...` を渡すことも可能。

#### (3) コンテナ内起動時の遅延 API キー入力分岐との整合性
* コンストラクタ内の `in_container_without_key` 判定ロジックは、`client_factory` が指定されている場合も**一切変更しません**。
* **理由**:
  * Stage 4 で `test_controller_deferred_api_key_and_trust_consent_lifecycle` を `FakeLLMClient` へ移行する際も、`in_container` かつ環境変数未設定時には初期化が保留され、`set_api_key(key)` が呼ばれたタイミングで初めて `client_factory(..., api_key=key, ...)` が呼び出される振る舞いを検証する必要があるため。
* また、`set_api_key(cleaned)` による再初期化（および2回目以降の呼び出し）時は、既存の `self.ai_client.close()` を安全に呼び出してから新クライアントを生成する既存ロジックをそのまま維持します。

### 2.3 既存メソッドの `LLMClient` 適合状況と過渡期メモ

| メソッド / プロパティ | 呼び出す `ai_client` インターフェース | Stage 2 時点での適合性 |
| :--- | :--- | :--- |
| `is_client_ready` | `self.ai_client is not None and self.chat_agent is not None` | 完全適合（docstring の `GenAIClient` 表記のみ `AIクライアント（LLMClient）` 等へ更新） |
| `has_cached_models` | `self.ai_client.get_cached_models()` | `LLMClient` 抽象メソッドのため完全適合 |
| `get_cached_models()` | `self.ai_client.get_cached_models()` | `LLMClient` 抽象メソッドのため完全適合 |
| `fetch_available_models()` | `self.ai_client.list_available_models(force_refresh=...)` | `LLMClient` 抽象メソッドのため完全適合 |
| `get_current_model_info()` | `self.ai_client.get_cached_model_info(self.current_model)` | `LLMClient` 抽象メソッドのため完全適合 |
| `set_model()` | `self.ai_client.set_model(resolved)` / `.model_name` | `LLMClient` 抽象契約のため完全適合 |
| `_refresh_context_tokens_after_compaction()` | `self.ai_client.count_tokens(...)` | `LLMClient` 抽象メソッドのため適合（※Stage 2 時点の `request_contents` は `list[types.Content]` だが、`GenAIClient.count_tokens()` が Stage 1 で両対応済み） |
| `close()` | `self.ai_client.close()` | `LLMClient` 抽象メソッドのため完全適合 |

* **Stage 3 までの過渡的注意点**:
  * Stage 2 時点では `ChatAgent.__init__(client: GenAIClient, ...)` と `ChatSession.compact(client: GenAIClient, ...)` がまだ `GenAIClient`（`generate_content()`）を前提としている。
  * そのため、Stage 2 の段階で `FakeLLMClient` を注入した `GemioController` に対して `run_chat_turn()` や `compact_context()` を実行することは想定しない（これらのフル統合テストの非依存化は、Core 層が `LLMClient.generate()` へ切り替わる **Stage 3** で実施する）。
  * `_init_ai_agents()` 内の `ChatAgent(client=self.ai_client, ...)` は Python 実行時は問題なく動作し、Stage 3 で `ChatAgent` の型注釈を `LLMClient` に変更した時点で静的型整合性も完全に一致する。

---

## 3. 公開 API ファサード（`src/gemio/core/__init__.py`・`src/gemio/__init__.py`）詳細設計

### 3.1 `src/gemio/core/__init__.py` の更新
1. **`gemio.core.llm_client` からのインポート追加**:
   * `LLMClient`, `TokenUsageTracker` を `gemio.core.llm_client` から直接インポートする（`gemio.core.client` からは `GenAIClient` のみインポート）。
2. **`gemio.core.llm_types` からのインポート追加**:
   * `MessageRole`, `ToolCall`, `ToolResult`, `ChatMessage`, `GenerationConfig`, `TokenUsage`, `LLMResponse` をインポートする。
3. **`__all__` への追加**:
   * 上記 8 シンボル（`LLMClient`, `MessageRole`, `ToolCall`, `ToolResult`, `ChatMessage`, `GenerationConfig`, `TokenUsage`, `LLMResponse`）を `__all__` に追加する（`TokenUsageTracker` は既存登録済み）。
   * 既存シンボル（`GenAIClient` 含む）は一切削除・改名しない。

### 3.2 `src/gemio/__init__.py` の更新
1. `from gemio.core import (...)` に上記 8 シンボルを追加する：
   * `LLMClient`, `MessageRole`, `ToolCall`, `ToolResult`, `ChatMessage`, `GenerationConfig`, `TokenUsage`, `LLMResponse`
2. `__all__` にも同 8 シンボルを追加する。
3. **UI 非依存不変条件の維持**:
   * `gemio/__init__.py` は `gemio.app`, `gemio.core`, `gemio.project` のみを再エクスポートし、`gemio.tui` や `gemio.cli`、および `textual` を一切インポートしない（`tests/test_cli_main.py` の既存 AST 検査に適合）。

---

## 4. テスト計画（`tests/test_app_controller_and_commands.py` 追記）

Stage 2 では既存のモックテストを無理に書き換えず（Stage 3〜4 の責務）、新規に以下の検証テストを追加して DI 基盤と公開 API の完成を確認します。

1. **`test_controller_client_factory_di_lifecycle`（`google.genai` 非依存）**:
   * `FakeLLMClient.make_factory(created_clients=created, available_models=[...])` を `GemioController(cfg, client_factory=factory)` へ渡して初期化する。
   * `patch("gemio.core.client.genai.Client")` 等を一切使わずに以下を検証する：
     * `ctrl.is_client_ready is True` かつ `ctrl.ai_client is created[0]`（`isinstance(ctrl.ai_client, LLMClient)`）。
     * 初期モデルのエイリアス解決が `factory` の `model_name` 引数に反映され、`ctrl.current_model` と一致すること。
     * `ctrl.token_tracker` が注入されたクライアントの `token_tracker` と同一インスタンスであること。
     * `has_cached_models`（初期 `False`）➔ `fetch_available_models()` ➔ `has_cached_models`（`True`）・`get_cached_models()`・`get_current_model_info()` が `FakeLLMClient` のモデルカタログをそのまま返すこと。
     * `set_model("3.8")` が `ai_client.set_model()` と `ctrl.current_model` を同期更新すること。
     * `ctrl.close()` により `created[0].closed is True` になること。

2. **`test_controller_client_factory_with_deferred_api_key`（`google.genai` 非依存）**:
   * `in_container` かつ環境変数なし状態で `GemioController(cfg, client_factory=factory)` を生成する。
   * 初期化直後は `created == []`・`needs_api_key_input is True`・`is_client_ready is False` であること。
   * `ctrl.set_api_key("  DUMMY_KEY_1  ")` で `created` が1件増え、`created[0].init_api_key == "DUMMY_KEY_1"`・`needs_api_key_input is False`・`is_client_ready is True` になること。
   * 再度 `ctrl.set_api_key("DUMMY_KEY_2")` を呼んだ際、`created[0].closed is True` になり、`created[1].init_api_key == "DUMMY_KEY_2"` へ安全に差し替わること。

3. **`test_public_api_exports_llm_abstractions`**:
   * `import gemio` および `import gemio.core` から `LLMClient`, `MessageRole`, `ToolCall`, `ToolResult`, `ChatMessage`, `GenerationConfig`, `TokenUsage`, `LLMResponse`, `TokenUsageTracker`, `GenAIClient` が取得でき、`__all__` にも含まれること。
   * `gemio.LLMClient is gemio.core.LLMClient` および `gemio.ChatMessage is gemio.core.ChatMessage` 等が成り立つこと。

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-12-03 | AI Agent | 設計完了（実装準備中） | 初版作成。`GemioController` の `client_factory` DI 契約、Stage 3 までの過渡的整理、`core/__init__.py` / `gemio/__init__.py` 公開 API 追加、および Stage 2 テスト計画を策定。 |
| 2026-12-03 | AI Agent | 実装完了（現行） | Stage 2 の実装（`app/controller.py`, `core/__init__.py`, `gemio/__init__.py`, `tests/test_app_controller_and_commands.py`）および全153件のテストPASSを確認。 |
