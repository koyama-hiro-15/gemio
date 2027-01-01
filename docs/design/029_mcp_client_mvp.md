# #029 MCP クライアント機能（MVP） 設計書

**作成日:** 2026年12月31日  
**最終更新日:** 2027年01月02日  
**ステータス:** 実装完了（現行）  
**対象システム:** `pyproject.toml`, `src/gemio/core/tools/`, `src/gemio/core/mcp/`（新設）, `src/gemio/core/client.py`, `src/gemio/core/openai_client.py`, `src/gemio/app/mcp_config.py`（新設）, `src/gemio/app/config.py`, `src/gemio/app/controller.py`, `src/gemio/cli/main.py`, `src/gemio/tui/screens/tools.py`, `src/gemio/tui/app.py`, `tests/`  

### 【要約】
Gemio に Model Context Protocol（MCP）クライアント機能の MVP を導入する。公式 Python `mcp` SDK を専用境界モジュール 1 ファイルへ局所化した上で、`~/.gemio/mcp.toml` に定義された `stdio` MCP サーバーの Tools を `Toolset` として既存のガバナンス基盤（`ToolExecutionGuard`・既定 `HIGH_RISK` 承認・クォータ・Spotlighting・`/tools` 管理モーダル）へ統合し、Gemini / OpenAI 互換の両プロバイダから安全に利用できるようにする。

---

## 1. 背景・目的とスコープ

### 1.1 背景と目的
* Gemio は現在、内蔵の `Project` / `DeveloperProject` ツール群と Python スクリプトによる外部拡張ツール（`~/.gemio/tools/`, `.gemio/tools/`）を備えている。
* 一方、外部サービスやローカル開発ツールを AI エージェントへ接続する標準プロトコルとして MCP（Model Context Protocol）が広く普及しており、既存の豊富な MCP サーバー資産を Gemio からそのまま安全に利用したいニーズがある。
* 本設計では、Gemio の厳守規約（4 層単方向依存、外部 SDK 依存の 1 ファイル局所化、ローカル物理パス秘匿、平文シークレット記載禁止、最小 `80×24` 端末互換）を維持したまま、実用性と安全性のバランスに優れた MCP クライアント MVP を構築する。

### 1.2 スコープ（対象：MVP で実装する範囲）
1. **対象 MCP プリミティブ**: **Tools のみ**（`tools/list`, `tools/call`）。
2. **対象トランスポート**: **`stdio` のみ**（ローカルサブプロセス起動）。
3. **MCP プロトコル実装**: 公式 Python **`mcp` SDK** を `pyproject.toml` の必須依存（`dependencies`）へ追加し、専用境界 1 ファイル（`src/gemio/core/mcp/sdk_client.py`）へ完全局所化する。
4. **JSON Schema ネイティブツール宣言**: 動的 JSON Schema を持つ MCP ツールを Gemini（`GenAIClient`）および OpenAI 互換（`OpenAICompatClient`）の双方へネイティブ送信できる土台を `core/tools/` へ導入する。
5. **設定ファイル配置と検証**: **ユーザーホーム配下 `~/.gemio/mcp.toml` のみ**（＋ `--mcp-config <path>` の任意指定）。`profiles.toml` と同一水準の厳格検証（シンボリックリンク拒否・1MB 上限・未知キー拒否・平文シークレットおよび生 `env` 直書き禁止）を行い、設定不備時は起動エラー（Fail-Fast）とする。
6. **承認・安全ガバナンス**: 既定の承認区分は **`HIGH_RISK`**（`trust` モードのみ自動承認）。`mcp.toml` でのサーバー単位 `approval` 上書き、`allowed_tools` / `disabled_tools` 絞り込み、環境変数参照のみ（`pass_env` / `required_secrets`）、最小権限サブプロセス環境変数、出力 Spotlighting・無害化・文字数制限、サーキットブレーカー、クォータ管理を一貫適用する。
7. **接続ライフサイクルと `--dev` 連携**: 起動時に `enabled = true` のサーバーへ自動接続し、接続失敗サーバーは警告通知のみでスキップして本体起動を妨げない。`--dev`（開発者モード）でもホスト側プロセスとして利用可能とし、起動警告および `/tools` 詳細にホスト側実行である旨を明示する。終了時は `GemioController.close()` から全サブプロセスを確実に回収する。
8. **CLI / TUI 最小統合**: CLI に `--no-mcp` / `--mcp-config` を追加し、TUI は既存の `/tools` モーダルへ MCP ツールセット（由来 `MCP`・接続状態・エラー詳細・`再接続` ボタン）を統合する（新規スラッシュコマンドは追加しない）。

### 1.3 対象外（Phase 2 以降へ分離する範囲）
* Streamable HTTP トランスポート、OAuth 2.1 認証フロー、レガシー HTTP+SSE。
* MCP の Resources / Prompts / Roots / Sampling / Elicitation / `notifications/tools/list_changed` / 進捗通知。
* リポジトリ内のプロジェクトローカル MCP 設定（`.gemio/mcp.toml` 等。任意コマンド実行リスクに対する TOFU 承認フローを含めて Phase 2 で設計）。
* MCP ツール応答に含まれる画像・音声バイナリのマルチモーダル直返し（`#028` 連携）。
* TUI 上での MCP サーバー追加・編集ウィザード、独立 `/mcp` スラッシュコマンド。

---

## 2. 全体設計方針・アーキテクチャ制約

1. **4 層単方向依存の厳守**: `cli` ➔ `tui` ➔ `app` ➔ `project` ➔ `core` を維持する。`core` / `project` / `app` / `gemio/__init__.py` へ `textual` / `rich` をインポートしない。
2. **外部 SDK 依存の 1 ファイル局所化**:
   * `google` ➔ `src/gemio/core/client.py`、`openai` ➔ `src/gemio/core/openai_client.py` に加え、**`mcp` ➔ `src/gemio/core/mcp/sdk_client.py`** のみを許可境界とする。
   * テスト側でも `mcp` のインポート・パッチは境界テスト **`tests/test_core_mcp_sdk_client.py`** のみに限定し、`tests/test_architecture_boundaries.py` の AST 静的検査で機械的に強制する。
3. **ローカル物理パスの完全秘匿**:
   * AI へ返却するツール結果、エラーメッセージ、`ToolSpec` / `Toolset` 説明、および起動警告メッセージに、ホスト OS の絶対パスや生の `OSError` ファイルパス文字列を含めない。
4. **既存ガバナンスへの全面統合（特例を作らない）**:
   * MCP ツールはすべて `self_managed_guard=False` として `ToolRegistry` へ登録し、`ToolExecutionGuard` パイプラインを経由させる。
   * MCP サーバーが自己申告する `annotations.readOnlyHint` 等だけで承認区分を自動緩和しない（承認区分の変更は常にユーザー管理の `mcp.toml` 側のみで明示指定する）。
5. **設定検証の Fail-Fast と実行時障害の非致命分離**:
   * `mcp.toml` の構文不正・未知キー・平文シークレット記載・未対応トランスポート指定は `AppStartupError` で起動を中断する。
   * 起動時の MCP サーバー接続タイムアウト・コマンド起動失敗・`tools/list` 失敗は、該当サーバーのみ `failed` 状態として記録し、起動警告を表示した上で Gemio 本体の起動を継続する。

---

## 3. Core 層詳細設計

### 3.1 JSON Schema ネイティブツール宣言の土台

現行の `GenerationConfig.tools` は `tuple[Callable[..., Any], ...]` を受け取り、`GenAIClient` は Python 関数を直接 SDK へ、`OpenAICompatClient` は `core/tools/schema.py` で `inspect.signature()` から JSON Schema を生成している。MCP ツールは実行時に任意の JSON Schema（`inputSchema`）を返すため、既存 Python 関数ツールとの完全後方互換を維持しつつ、明示的 JSON Schema 宣言を扱える仕組みを導入する。

#### 中立メタデータ (`src/gemio/core/tools/schema.py`)
```python
@dataclass(frozen=True)
class ExplicitToolSchema:
    """
    Python シグネチャに依存せず明示的な JSON Schema を持つツール宣言メタデータ。
    MCP ツール等の動的生成ラッパー関数へ属性として付与して使用します。
    """

    name: str
    description: str
    parameters_json_schema: dict[str, Any]
```

* ヘルパー関数を追加する：
  * `normalize_tool_input_schema(raw_schema: Any) -> dict[str, Any]`:
    * `dict` でない場合は `{"type": "object", "properties": {}}` へ安全フォールバック。
    * `"type"` が欠落していれば `"object"` を補完し、`"type": "object"` で `"properties"` が欠落していれば `{}` を補完（元辞書を変更しないディープコピー）。
  * `attach_explicit_tool_schema(func, *, name, description, parameters_json_schema)` / `get_explicit_tool_schema(func) -> ExplicitToolSchema | None`:
    * ラッパー関数に専用属性（`_gemio_explicit_tool_schema`）を安全に付与・取得する。
* **`callable_to_openai_tool_schema(func)` の拡張**:
  * `get_explicit_tool_schema(func)` が存在する場合は `inspect.signature()` をスキップし、`{"type": "function", "function": {"name": schema.name, "description": schema.description, "parameters": schema.parameters_json_schema}}` をそのまま返却する。

#### `GenAIClient` 境界変換 (`src/gemio/core/client.py`)
* `_to_genai_config()` で `config.tools` を検査する：
  * 明示的スキーマを持つ関数が存在しない場合は従来通り `sdk_cfg["tools"] = list(config.tools)` とする。
  * 明示的スキーマを持つ関数が含まれる場合、通常関数はそのまま残し、明示的スキーマ付き関数を `types.FunctionDeclaration(name=..., description=..., parameters_json_schema=...)` に変換して `types.Tool(function_declarations=[...])` として `sdk_cfg["tools"]` へ含める。
  * *(事前確認済み: `google-genai 3.12.0` の内部 `t_tools()` により、通常 `Callable` と `types.Tool(function_declarations=[...])` の混在リストは 1 つの `types.Tool` へ自動統合され、`parameters_json_schema` として正常にシリアライズされる。)*

#### `ToolRegistry` / 引数事前検証の拡張 (`src/gemio/core/tools/registry.py`)
* `TrustOrigin` に `"mcp"` を追加する：`Literal["builtin", "user_global", "project_local", "mcp"]`。
* `validate_tool_call_arguments()` および `describe_callable_signature()`:
  * `get_explicit_tool_schema(target_fn)` が存在する場合は `parameters_json_schema` に基づく軽量検証を行う：
    * `required` に含まれる必須キーの欠落チェック。
    * `additionalProperties is False` かつ `properties` が辞書の場合の未知引数チェック。
  * 引数不備時は既存の Python 関数と同様に承認・クォータ消費の前に `[ERROR]` と受け付ける引数仕様一覧を返却し、AI が自己修復できるようにする。

---

### 3.2 MCP 中立型・抽象契約・安全ユーティリティ (`src/gemio/core/mcp/`)

`src/gemio/core/mcp/` 配下を以下の 4 モジュール構成とする（`sdk_client.py` 以外はすべて外部 SDK 非依存）：

| モジュール | 外部 SDK 依存 | 主な責務 |
| :--- | :---: | :--- |
| `src/gemio/core/mcp/__init__.py` | なし | MCP 中立型・マネージャの公開（`sdk_client.py` は遅延インポートまたは明示境界利用） |
| `src/gemio/core/mcp/types.py` | なし | 設定・ツール記述・実行結果・状態・例外・名前空間正規化・環境変数最小化・出力整形 |
| `src/gemio/core/mcp/session.py` | なし | 同期インターフェースの抽象セッション契約 `McpSessionClient` |
| `src/gemio/core/mcp/manager.py` | なし | 複数サーバーのライフサイクル管理、`Toolset` 生成、再接続、`close()` 回収 |
| `src/gemio/core/mcp/sdk_client.py` | **`mcp` のみ** | 公式 `mcp` Python SDK（`stdio`）の唯一の境界アダプタ（専用 asyncio スレッドブリッジ） |

#### 主要データ型 (`src/gemio/core/mcp/types.py`)
* `McpServerState = Literal["connected", "failed", "disabled", "disconnected"]`
* `McpServerConfig`（`@dataclass(frozen=True)`）:
  * `name: str`（`^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$`）
  * `transport: Literal["stdio"] = "stdio"`
  * `command: str`
  * `args: tuple[str, ...] = ()`
  * `enabled: bool = True`
  * `approval: ApprovalRequirement = ApprovalRequirement.HIGH_RISK`
  * `timeout_seconds: float = 60.0`（ツール実行タイムアウト、1.0〜600.0）
  * `connect_timeout_seconds: float = 15.0`（起動・接続・`tools/list` タイムアウト、1.0〜120.0）
  * `pass_env: tuple[str, ...] = ()`（ホスト `os.environ` から転送を許可する環境変数名リスト）
  * `required_secrets: tuple[str, ...] = ()`（`SecretStore` 管理の環境変数名リスト。起動時はホスト環境から取り込み、未設定時は `/tools` からも設定可能）
  * `allowed_tools: tuple[str, ...] | None = None`（元ツール名ホワイトリスト。`None` は制限なし）
  * `disabled_tools: tuple[str, ...] = ()`（元ツール名ブラックリスト。`allowed_tools` 適用後に除外）
  * `max_output_chars: int = 40_000`
  * `max_calls_per_turn: int | None = None`
  * `max_calls_per_session: int | None = None`
  * `description: str = ""`
* `McpToolDescriptor`（`@dataclass(frozen=True)`）:
  * `raw_name: str`（サーバー側の元ツール名）
  * `registered_name: str`（Gemio 内で一意・正規化済みの登録名）
  * `description: str`
  * `input_schema: dict[str, Any]`
* `McpToolCallResult`（`@dataclass(frozen=True)`）:
  * `text: str`
  * `is_error: bool = False`
  * `omitted_content_types: tuple[str, ...] = ()`
* `McpServerStatus`（`@dataclass(frozen=True)`）:
  * `server_name: str`
  * `toolset_name: str`（`f"mcp:{server_name}"`）
  * `configured_enabled: bool`
  * `state: McpServerState`
  * `tool_count: int = 0`
  * `error_message: str = ""`（物理パス秘匿済み）
  * `missing_secrets: tuple[str, ...] = ()`
  * `host_side_process: bool = True`

#### 名前空間正規化・衝突防止ルール
* ツールセット名: `mcp:<server_name>`（例: `mcp:context7`）。
* ツール登録名: `mcp__<server_name>__<sanitized_raw_name>`。
  * `sanitized_raw_name`: `[A-Za-z0-9_-]` 以外の文字を `_` へ置換し、連続 `_` を縮約・前後 `_` をトリム（空になる場合は `"tool"`）。
  * Gemini / OpenAI 互換 API の関数名長制約（最大 64 文字）を守るため、全体が 64 文字を超える場合または同一サーバー内で正規化後の名前が衝突した場合は、末尾へ `_<sha256(raw_name)[:8]>` を付与して 64 文字以内に収める。
  * これにより、内蔵ツール（`read_file` 等）および他 MCP サーバーとの名前衝突を構造的に排除する。

#### 最小権限サブプロセス環境変数 (`build_sanitized_subprocess_env`)
* `stdio` 子プロセス起動時に `os.environ` を丸ごと継承しない。
* ベース環境変数は OS 実行に最低限必要なホワイトリストのみをコピーする：
  * POSIX: `PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TERM`, `TMPDIR`, `SHELL`, `XDG_CONFIG_HOME`, `XDG_CACHE_HOME`, `XDG_DATA_HOME`
  * Windows: `PATH`, `SYSTEMROOT`, `COMSPEC`, `TEMP`, `TMP`, `USERPROFILE`, `PATHEXT`, `APPDATA`, `LOCALAPPDATA`
* 追加環境変数として以下のみをマージする：
  1. `config.pass_env` に含まれるキー（ホスト `os.environ` に非空値がある場合のみコピー）。
  2. `config.required_secrets` に含まれるキー（`secret_resolver(key)` から取得した非空値）。
* `GEMINI_API_KEY` / `OPENAI_API_KEY` / `GEMIO_API_KEY_*` 等は明示指定されない限り子プロセスへ一切渡らない。

#### 応答テキスト変換と出力ガバナンス
* MCP `tools/call` の `content` 配列を走査し：
  * `type == "text"` は本文を改行結合。
  * それ以外（`image`, `audio`, `resource`, `resource_link` 等）はバイナリを展開せず種類名のみ収集し、末尾へ `[MCP 注記: 非テキストコンテンツ (<types>) は現在未対応のため省略されました]` を付記する。
  * 出力が空かつ `is_error=False` の場合は `"(出力なし)"` を返す。
  * `is_error=True` の場合は `[ERROR] MCP ツール '<registered_name>' がエラーを返しました:\n<text>` 形式で返却する。
* 生成される `Toolset` の `default_policy` に以下を強制設定し、`ToolExecutionGuard` で保護する：
  * `approval = server_cfg.approval`（既定 `ApprovalRequirement.HIGH_RISK`）
  * `triggers_circuit_breaker = True`
  * `blocked_when_rejection_pending = True`
  * `sanitize_output = True`（不可視制御文字・タグ無害化）
  * `wrap_as_untrusted_external = True`（Spotlighting 信頼境界タグ適用）
  * `untrusted_source_label = f"mcp:{server_cfg.name}"`
  * `max_output_chars = server_cfg.max_output_chars`（既定 40,000）
  * `default_max_calls_per_turn = server_cfg.max_calls_per_turn`
  * `default_max_calls_per_session = server_cfg.max_calls_per_session`

---

### 3.3 抽象セッション契約 & 公式 `mcp` SDK 境界アダプタ

#### `McpSessionClient` (`src/gemio/core/mcp/session.py`)
```python
class McpSessionClient(ABC):
    """単一 MCP サーバー接続を表す同期インターフェースの抽象基底クラス。"""

    @abstractmethod
    def connect(self) -> None:
        """サーバープロセス起動・ハンドシェイク（initialize）を実行します。"""

    @abstractmethod
    def list_tools(self) -> list[McpToolDescriptor]:
        """サーバーから利用可能なツール一覧を取得します。"""

    @abstractmethod
    def call_tool(
        self,
        raw_tool_name: str,
        arguments: dict[str, Any],
        *,
        timeout_seconds: float,
        cancel_event: threading.Event | None = None,
    ) -> McpToolCallResult:
        """指定ツールを同期的に実行し、正規化済み結果を返します。"""

    @abstractmethod
    def close(self) -> None:
        """セッションおよび配下プロセスを安全に終了・回収します。"""
```

#### `McpSdkStdioSession` (`src/gemio/core/mcp/sdk_client.py` — 唯一の `mcp` インポート許可ファイル)
* **専用バックグラウンド asyncio ループスレッド**:
  * Gemio の `ChatAgent` / `ToolProvider.execute()` は同期実行（TUI では `@work(thread=True)` 上）であるため、`McpSdkStdioSession`（または共有の `_AsyncLoopThread`）が専用の daemon スレッドで `asyncio` イベントループを保持し、`asyncio.run_coroutine_threadsafe()` で同期 API へブリッジする。
* **接続・初期化 (`connect`)**:
  * `mcp.StdioServerParameters(command=..., args=..., env=sanitized_env)` を構築し、`AsyncExitStack` 上で `stdio_client(params, errlog=...)` ➔ `ClientSession(read, write)` ➔ `session.initialize()` を `connect_timeout_seconds` 以内に完了させる。
  * サブプロセスの標準エラー出力（`errlog`）は TUI 表示崩れを防ぐため、端末へ直接出さず専用ファイルオブジェクトまたは `os.devnull`（および失敗診断用の有界バッファ・物理パス秘匿済み）へ逃がす。
* **ツール実行 (`call_tool`)**:
  * `session.call_tool(raw_tool_name, arguments=arguments)` をコルーチンタスクとして投入し、`timeout_seconds` および `cancel_event`（0.1 秒間隔のポーリング監視）を並行待機する。
  * `cancel_event` が発火した場合は進行中タスクをキャンセルし、**`AgentExecutionAborted`** を送出する（握り潰さない）。
  * タイムアウト・通信切断・プロトコル例外時は、ホスト物理パスを秘匿化したエラーメッセージを持つ `McpToolCallResult(text=..., is_error=True)` または `McpConnectionError` を返す。
* **クリーン終了 (`close`)**:
  * `AsyncExitStack.aclose()` をタイムアウト付き（例: 5 秒）でイベントループ上実行し、完了後にイベントループスレッドを安全に停止・join する。`close()` は冪等（何度呼んでも例外を送出しない）とする。

---

### 3.4 `McpManager` (`src/gemio/core/mcp/manager.py`)

* コンストラクタで `servers: Sequence[McpServerConfig]`, `secret_resolver: Callable[[str], str | None]`, `session_factory: Callable[..., McpSessionClient] | None = None` を受け取る（`session_factory` 未指定時は `McpSdkStdioSession` を遅延インポートして使用）。
* **起動時一括接続 (`connect_all`)**:
  * `enabled=False` のサーバーは接続せず `state="disabled"` として空 `Toolset(enabled=False)` を構築。
  * `required_secrets` のうち未設定キーがあるサーバーは接続せず、`state="disconnected"`, `missing_secrets=(...)`, `error_message="必須シークレットが未設定です。/tools から設定後に再接続してください。"` として空 `Toolset(enabled=False)` を構築（起動警告へ記録）。
  * それ以外の `enabled=True` サーバーは順次接続し、`list_tools()` ➔ `allowed_tools` / `disabled_tools` フィルタ ➔ ラッパー関数生成（`attach_explicit_tool_schema` 付与）➔ `Toolset` 構築を行う。
  * 接続または `list_tools()` に失敗したサーバーは即座に `session.close()` を呼んで後始末し、`state="failed"`・物理パス秘匿済み `error_message` を記録、空 `Toolset(enabled=False)` を構築して他サーバーの接続を継続する。
* **個別再接続 (`reconnect_server(server_name)`)**:
  * 既存セッションがあれば `close()` して破棄し、最新の `secret_resolver` 値で再接続・ツール再取得を行い、新しい `(McpServerStatus, Toolset)` を返す。
* **一括終了 (`close`)**:
  * 全アクティブセッションをロック下で確実に `close()` する。

---

## 4. App 層詳細設計

### 4.1 MCP 設定ファイルローダー (`src/gemio/app/mcp_config.py` 新設)

`src/gemio/app/profiles.py` の設計・厳格バリデーション規約に完全準拠し、標準ライブラリ `tomllib` のみで実装する（外部 SDK・UI 非依存）。

#### 設定ファイルパスと形式
* 既定パス: `<home>/.gemio/mcp.toml`（`--mcp-config <path>` で明示上書き可）。
* 例（Python 系の `uvx` を基本例としつつ、`npx` など任意の `stdio` コマンドを記述可能。セキュリティ上、可能であればバージョン固定やローカル導入済みコマンドの指定を推奨）：
```toml
# 例1: Python 系 MCP サーバー（uvx 利用・最小構成）
[servers.git]
command = "uvx"
args = ["mcp-server-git", "--repository", "."]
description = "Git 操作用 MCP サーバー"

# 例2: Node.js 系 MCP サーバー（npx 利用・詳細オプション指定例）
[servers.docs]
transport = "stdio"
command = "npx"
args = ["-y", "@example/docs-mcp@1.0.0"]
enabled = true
approval = "external_egress"            # 省略時: "high_risk"
timeout_seconds = 60
connect_timeout_seconds = 15
pass_env = ["HTTP_PROXY"]               # ホスト環境変数名のみ（任意）
required_secrets = ["DOCS_API_KEY"]     # SecretStore / 環境変数参照（任意）
allowed_tools = ["search_docs", "get_doc"]  # 任意
disabled_tools = []                     # 任意
max_output_chars = 40000                # 任意
max_calls_per_turn = 10                 # 任意
max_calls_per_session = 50              # 任意
description = "外部ドキュメント検索 MCP"  # 任意
```

#### 厳格バリデーションルール（違反時は `McpConfigError(ValueError)` ➔ Fail-Fast）
1. **ファイル安全性**:
   * シンボリックリンクを拒否（`is_symlink()`）。
   * ディレクトリ等の非通常ファイルを拒否。
   * ファイルサイズ上限 `MAX_MCP_CONFIG_FILE_BYTES = 1024 * 1024`（1 MB）を超過した場合は拒否。
   * 既定パスが未存在の場合はエラーにせず空カタログ（`exists=False, servers=()`）を返す。`--mcp-config` 明示指定時にファイルが存在しない場合は `McpConfigError` とする。
2. **スキーマ厳格性**:
   * トップレベル許可キーは `{"servers"}` のみ（未知キー拒否）。
   * サーバー名は `^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$`（大文字小文字衝突も正規化後に検知・拒否）。
   * 許可フィールド外の未知キーはすべて拒否。
3. **平文シークレット・生 `env` 直書きの完全拒否**:
   * 禁止キーセット: `{"env", "environment", "api_key", "apikey", "api_token", "token", "secret", "secrets", "password", "authorization", "headers"}`（大文字小文字不問）。
   * 特に `env` キーが記載されていた場合は、`「mcp.toml へ環境変数の生値を直接記載することは禁止されています。環境変数名を参照する pass_env または required_secrets を使用してください。」` と明確な案内を返す。
   * さらに `args` 内に明らかな既知シークレット形式（`sk-...`, `AIza...`, `ghp_...`, `tvly-...` 等）が混入していないか軽量検査し、該当時は警告または拒否とする（設計上は明確な平文キー混入パターンを `McpConfigError` で拒否）。
4. **各フィールド検証**:
   * `transport`: 省略時 `"stdio"`。`"stdio"` 以外は `McpConfigError`（「現在のバージョンでは transport = 'stdio' のみ対応しています」）。
   * `command`: 前後空白除去後に非空の文字列であること。
   * `args`: 文字列のリストであること。
   * `enabled`: `bool` 型（`int` 不可）。
   * `approval`: 省略時 `"high_risk"`。許可値は `"read_only" | "write_local" | "high_risk" | "external_egress"`。
   * `timeout_seconds`（1.0〜600.0）、`connect_timeout_seconds`（1.0〜120.0）: `bool` 除外の数値・`NaN`/`Inf` 拒否。
   * `pass_env` / `required_secrets`: 重複除去、`^[A-Za-z_][A-Za-z0-9_]*$` に一致する文字列リストであること。
   * `allowed_tools` / `disabled_tools`: 非空文字列リスト（`allowed_tools` が空リスト `[]` の場合は全ツール除外にならないよう明示エラーで誤設定を防止）。
   * `max_output_chars`（1,000〜500,000）、`max_calls_per_turn` / `max_calls_per_session`（1 以上の整数、`bool` 除外）。

### 4.2 `AppConfig` の拡張 (`src/gemio/app/config.py`)

* `AppConfig` に以下を追加：
  * `mcp_enabled: bool = True`
  * `mcp_config_path: Path | None = None`
  * `mcp_servers: tuple[McpServerConfig, ...] = ()`
* `AppConfig.from_namespace()` の処理：
  * `no_mcp = bool(getattr(args, "no_mcp", False))`
  * `raw_mcp_config = getattr(args, "mcp_config", None)`
  * `not no_mcp` の場合のみ `load_mcp_config(home_dir=user_home_dir, config_path=raw_mcp_config)` を実行し、`McpConfigError` は `AppStartupError` として送出する。

### 4.3 `GemioController` の統合 (`src/gemio/app/controller.py`)

* コンストラクタ引数にテスト用 DI `mcp_session_factory: Callable[..., McpSessionClient] | None = None` を追加する。
* `_setup_tools_skills_and_prompts()` 内で、組み込みツール・ユーザー外部ツール・プロジェクトローカルツールスキャンに続けて MCP 初期化を実行する：
  1. `config.mcp_enabled` かつ `config.mcp_servers` が非空の場合、`McpManager` を生成する。
  2. 全サーバーの `required_secrets` を先に `self.secret_store.load_from_env(...)` で取り込む。
  3. `self.mcp_manager.connect_all()` を実行し、返却された全 `Toolset` を `self.tool_registry.register_toolset(ts)` で登録する。
  4. `state in ("failed", "disconnected")`（`configured_enabled=True` にもかかわらず未接続）のサーバーがあれば、物理パス秘匿済みの警告文を `self.startup_warnings` へ追加する。
  5. `self.config.dev_mode` かつ有効な MCP サーバーが 1 件以上ある場合、`「開発者モード（--dev）で起動していますが、MCP サーバーはコンテナ外のホスト側プロセスとして実行されます（無効化する場合は --no-mcp を指定してください）。」` を `self.startup_warnings` へ追加する。
* 新規管理メソッドを追加する：
  * `list_mcp_servers() -> list[dict[str, Any]]`: 各 MCP サーバーの接続状態一覧を返す。
  * `reconnect_mcp_server(server_name: str) -> McpServerStatus`: `self.mcp_manager.reconnect_server(server_name)` を呼び、新しい `Toolset` で `self.tool_registry.register_toolset(ts)` を更新する（再接続成功時は `ts.enabled = True`）。
* `list_toolsets_status()` の拡張：
  * MCP ツールセット（`ts.trust_origin == "mcp"`）には `is_mcp: True`, `mcp_server_name`, `mcp_state`, `mcp_error`, `host_side_process: True`, `dev_mode: self.config.dev_mode` を付加する。
* `set_toolset_enabled(toolset_name, enabled)` の拡張：
  * MCP ツールセットが `enabled=True` に変更された際、現在 `state != "connected"` であれば自動で `reconnect_mcp_server()` を試みるか、未接続時は `/tools` の「再接続」ボタンで明示接続する設計とする（**明示性重視のため `set_toolset_enabled` はトグル専用に保ち、接続失敗/未接続のサーバーを `enabled=True` にしようとした場合は `False` または再接続案内とし、接続操作は `reconnect_mcp_server()` に一本化する**）。
* `close()` の拡張：
  * `self.mcp_manager.close()` を `try/except` で安全に必ず実行し、残存サブプロセスを回収する。

---

## 5. CLI / TUI 層詳細設計

### 5.1 CLI (`src/gemio/cli/main.py`)
* `parse_args()` に 2 つのオプションを追加する：
  * `--no-mcp` (`action="store_true"`): `~/.gemio/mcp.toml` の読み込みおよび MCP サーバー接続を無効化して起動する。
  * `--mcp-config PATH` (`metavar="PATH"`, `default=None`): 使用する MCP 設定ファイル（TOML）のパスを明示指定する。
* `run_cli()` の既存の `AppStartupError` ハンドリングにより、`mcp.toml` 検証エラー時は終了コード `1` で分かりやすく標準エラー出力して終了する。

### 5.2 TUI (`src/gemio/tui/screens/tools.py`, `src/gemio/tui/app.py`)
* **`ToolsModal` (`src/gemio/tui/screens/tools.py`)**:
  * 引数に `reconnect_mcp_callback: Callable[[str], dict[str, Any]] | None = None`（または `McpServerStatus` 返却コールバック）を追加。
  * `_origin_label()` に `"mcp": "MCP"` を追加。
  * 一覧テーブルの「状態」列表示を MCP 接続状態に対応：
    * `connected` & `enabled=True` ➔ `"ON"`
    * `connected` & `enabled=False` ➔ `"OFF"`
    * `failed` ➔ `"ERR"`
    * `disconnected` ➔ `"未接続"`
    * `disabled` ➔ `"無効"`
  * 詳細パネル（`#tools-detail`）に MCP 固有情報を表示：
    * 接続状態（接続済み / 接続失敗 / 未接続 / 無効）
    * 失敗理由・未設定シークレット案内（物理パス秘匿済み）
    * `--dev` モード時は「※ホスト側プロセスとして実行されます（Docker コンテナ隔離対象外）」の注意文を表示。
    * 公開ツール一覧（`mcp__<server>__<tool>` と概要・承認区分・クォータ）。
  * 操作行（`.tools-actions-row`）へ **`再接続`** ボタン（`id="btn-tool-reconnect"`）を追加：
    * MCP ツールセット選択時のみ有効（`disabled=False`）、非 MCP ツールセット選択時は無効（`disabled=True`）。
    * 押下時は Textual メインループをブロックしないよう `@work(thread=True)` で `reconnect_mcp_callback` を実行し、完了後に通知表示＋テーブル再描画を行う。
    * 最小 `80×24` 端末でのボタン折り返し・視認性・キーボード操作（`Tab` / `Enter` / `Esc`）を維持する。
* **`GemioApp` (`src/gemio/tui/app.py`)**:
  * `action_show_tools()` で `reconnect_mcp_callback=self.controller.reconnect_mcp_server` を `ToolsModal` へ渡す。
  * 起動警告（接続失敗・未設定シークレット・`--dev` ホスト側実行注記）は既存の `on_mount()` の `self.controller.startup_warnings` 通知機構で自動的に表示される。

---

## 6. テスト戦略・AST 境界ガード設計

すべての単体テストは **ネットワーク遮断・実外部 MCP サーバープロセス不要・オフライン完結** とする。

### 6.1 AST 境界ガードの拡張 (`tests/test_architecture_boundaries.py`)
* 外部 SDK 境界ルールへ `mcp` を追加する：
  * プロダクション許可: `"mcp": {"src/gemio/core/mcp/sdk_client.py"}`
  * テスト許可: `"mcp": {"tests/test_core_mcp_sdk_client.py"}`
* `core/mcp/{types,session,manager}.py` および `app/mcp_config.py` が `mcp` / `google` / `openai` / `textual` / `rich` のいずれにも依存しないことを AST 静的解析で強制する。

### 6.2 テストモジュール構成
1. **`tests/test_core_tool_schema.py`（拡張）**:
   * `ExplicitToolSchema` / `normalize_tool_input_schema()` / `attach_explicit_tool_schema()` の正常系・空スキーマ補完・OpenAI ツールスキーマ出力を検証。
2. **`tests/test_core_client_and_models.py`（拡張）**:
   * `GenAIClient._to_genai_config()` で通常 `Callable` と明示スキーマ付き関数の混在リストが `types.Tool(function_declarations=[types.FunctionDeclaration(..., parameters_json_schema=...)])` へ正しく変換されることを検証。
3. **`tests/test_core_mcp.py`（新設）**:
   * 名前空間正規化・64 文字超過ハッシュ付与・衝突回避、`build_sanitized_subprocess_env()` の最小環境変数＋`pass_env`＋`required_secrets` 分離（`GEMINI_API_KEY` 等が漏れないこと）。
   * `FakeMcpSession` を使った `McpManager` の接続・`allowed_tools` / `disabled_tools` フィルタ・接続失敗スキップ・再接続・`close()` 回収。
   * `ToolExecutionGuard` 連携：既定 `HIGH_RISK` 承認（`normal`/`edit` で確認、`trust` で自動承認）、出力 Spotlighting ラップ・不可視文字無害化・文字数制限、非テキスト応答の安全注記、承認拒否後のサーキットブレーカー、`AgentExecutionAborted` 再送出、引数事前検証（必須欠落時の承認非発火）。
4. **`tests/test_core_mcp_sdk_client.py`（新設・唯一の `mcp` SDK 境界テスト）**:
   * モックした `mcp` SDK クライアントに対し、`McpSdkStdioSession` の同期/非同期イベントループブリッジ、`connect` / `list_tools` / `call_tool`、タイムアウト、`cancel_event` による `AgentExecutionAborted` 中断、エラー時の物理パス秘匿、冪等な `close()` を検証。
5. **`tests/test_app_mcp_config.py`（新設）**:
   * `load_mcp_config()` の正常読込、未存在時の空カタログ、`--mcp-config` 未存在エラー、シンボリックリンク拒否、1MB 超過拒否、未知キー拒否、`env` / `api_key` / `token` 等の平文機密キー拒否、`args` 内既知シークレット形式検知、`transport != "stdio"` 拒否、`approval` / `timeout_seconds` / `pass_env` / `required_secrets` / `allowed_tools` の境界値検証。
6. **`tests/test_app_controller_and_commands.py` / `tests/test_cli_main.py` / `tests/test_tui_modals.py`（拡張）**:
   * `--no-mcp` / `--mcp-config` 引数解析とエラー終了コード `1`。
   * `GemioController` の `mcp_session_factory` DI による起動時接続・失敗時非致命警告・`--dev` ホスト実行警告・`reconnect_mcp_server()`・`close()` 呼び出し確認。
   * `ToolsModal`（`80×24` Pilot）での `MCP` 由来表示・状態表示（`ON`/`ERR`/`未接続`）・詳細表示・非同期 `再接続` ボタン動作。

---

## 7. 段階的実装ロードマップ

| Stage | 対象レイヤー | 主な成果物 | 完了基準 |
| :---: | :--- | :--- | :--- |
| **Stage 1** | Core (`tools`, `client`, `openai_client`) | `ExplicitToolSchema`、OpenAI/Gemini 両境界の JSON Schema ネイティブ変換、引数事前検証対応 | 既存全テスト + 新規スキーマ/境界テスト PASS |
| **Stage 2** | App (`mcp_config`) / Core (`mcp/{types,session,manager}`) | `mcp.toml` 厳格ローダー、MCP 中立型・抽象セッション・マネージャ・名前空間/環境変数サニタイズ・ガード統合 | `test_app_mcp_config.py`, `test_core_mcp.py` PASS（SDK 非依存） |
| **Stage 3** | Core (`mcp/sdk_client`) / 依存関係 | `pyproject.toml` へ `mcp` 追加、`McpSdkStdioSession` 実装、`test_architecture_boundaries.py` ガード更新 | `test_core_mcp_sdk_client.py` + AST 境界ガード PASS |
| **Stage 4** | App / CLI / TUI / Docs | `AppConfig` / `GemioController` / `cli/main.py` / `ToolsModal` 統合、マニュアル・`PROJECT_SUMMARY.md` 同期 | 全テストスイート PASS、設計書ステータスを `実装完了（現行）` へ更新 |

---

## 8. 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-12-31 | AI Agent | 設計完了（実装準備中） | 初版作成。`stdio` 専用・公式 `mcp` SDK 必須依存（境界 1 ファイル局所化）・`~/.gemio/mcp.toml` 厳格設定・既定 `HIGH_RISK` 承認・`/tools` 統合による MCP クライアント MVP の全体設計および Stage 1〜4 実装計画を策定。 |
| 2026-12-31 | AI Agent | 設計完了（実装準備中） | §4.1 の `mcp.toml` 記述例を `uvx`（最小構成）＋ `npx`（バージョン固定・詳細オプション例）の 2 パターン併記へ更新。 |
| 2027-01-02 | AI Agent | 実装完了（現行） | Stage 1〜4（`ExplicitToolSchema`・`core/mcp/` 基盤・`mcp` SDK 1 ファイル境界・`app/mcp_config.py`・`AppConfig`/`GemioController`/CLI `--no-mcp`・`--mcp-config`/`ToolsModal` の MCP 統合と非同期再接続・テスト・ドキュメント同期）の実装完了を反映。全 708 テスト PASS。 |
