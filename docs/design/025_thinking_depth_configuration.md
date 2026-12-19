# #025 思考の深度（Thinking Depth）設定機能 設計書

**作成日:** 2026年12月14日  
**最終更新日:** 2026年12月20日  
**ステータス:** 一部更新（#027 参照）  
**対象システム:** `src/gemio/core/{models,llm_types,llm_client,client,openai_client,agent,context/compactor,__init__}.py`, `src/gemio/__init__.py`, `src/gemio/app/{profiles,config,commands,state,controller,__init__}.py`, `src/gemio/cli/main.py`, `src/gemio/tui/{app,commands_palette,messages,widgets/header,widgets/welcome,screens/model,screens/help}.py`, `src/gemio/tui/styles/app.tcss`, `tests/`  

### 【要約】
Gemini（`ThinkingConfig.thinking_level`）および OpenAI 互換（`reasoning_effort`）の双方において、AI の推論深度をプリセット（`auto` / `none` / `minimal` / `low` / `medium` / `high` / `xhigh` / `max`、数値指定は非対応）で設定できる機能を追加します。起動引数（`--thinking`）、`~/.gemio/profiles.toml`（`thinking` キー）、対話コマンド（`/thinking` / `/think`）、コマンドパレット（`Ctrl+P`）、および `ModelSelectModal` 内の統合 UI を通じて設定可能とし、明示指定時の API エラー非フォールバック（即時中断）と Gemini 非対応モデル時の安全な `auto` リセットを両立します。`StatusHeader` ではモデル名と思考深度を独立バッジ（`#hdr-model` / `#hdr-thinking`）として隣接表示し、利用可能幅に応じた自動伸縮切り替えと `<モデル名>(<level>)` ツールチップを備えます（2026-12-18 改訂）。

> **💡 後続仕様に関する注記（2026-12-20）:** 本設計書のプリセット定義・プロバイダ別制約・エラー時中断原則・3 ケース整合制御は現在も有効ですが、思考深度選択 UI は後続の [`#027` OpenAI 互換 動的モデル一覧取得 ＆ モデル／思考深度モーダル刷新](./027_openai_dynamic_model_list_and_modal_redesign.md) により `ModelSelectModal` 内統合から独立した **`ThinkingSelectModal`**（`src/gemio/tui/screens/thinking.py`）へ分離されました。`/thinking`（引数なし）・`StatusHeader` の `#hdr-thinking` クリック・コマンドパレットの `Thinking: 思考の深度を設定 (/thinking)` はそれぞれ `GemioApp.action_select_thinking()` から独立モーダルを開きます。あわせて旧 `ModelSelectResult` は廃止され、`ModelSelectModal` / `ThinkingSelectModal` はそれぞれ `ModalScreen[str | None]`（確定時はモデル名／深度、キャンセル時は `None`）を返します。現行の正確な仕様は [`manuals/07_ARCHITECTURE_REFERENCE.md`](../../manuals/07_ARCHITECTURE_REFERENCE.md) および設計書 `#027` を参照してください。

---

## 1. 背景と設計判断の経緯（ADR）

### 1.1 現状の課題
* `#015` により Thinking 対応モデルでの `ThinkingConfig(include_thoughts=True)` 自動付与および思考ログの `ActivityGroup` 表示は実装済みだが、推論の深さ（思考トークン量・推論時間）をユーザーが制御する手段が存在しない。
* `#023`（OpenAI 互換 MVP）では `OpenAICompatClient` の `reasoning_effort` 送信が未対応のまま残っていた。
* 一方で、モデル・プロバイダごとにサポートされる深度プリセットが異なるため、非対応値によるエラー時の振る舞いや Thinking 非対応モデル切替時の整合性を明確に定義する必要がある。

### 1.2 採用した設計方針
1. **抽象プリセットへの統一（数値バジェット非対応）**:
   * Gemio 内部および UI/CLI 共通のプリセットとして `auto`, `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` の 8 種を定義する。
   * 数値トークンバジェット（例: `thinking_budget` の数値直接指定）は Gemini 3/4 系で非推奨・`thinking_level` との併用不可であるため非対応とする。
2. **Gemini・OpenAI 互換の両対応と境界局所化**:
   * Gemini API では `types.ThinkingConfig(thinking_level=...)`、OpenAI Chat Completions API では `reasoning_effort=...` へ各境界モジュール（`core/client.py` / `core/openai_client.py`）内で変換する。
   * OpenAI 互換クライアントの動的モデルメタデータ取得（`supports_thinking` の事前判定）までは拡張せず、OpenAI 時は指定値をそのまま送信してサーバー側の判定（エラー時中断）に委ねることで小さな工数で両対応を実現する。
3. **プロバイダ別制約と「自動解決なしの中断」原則**:
   * Gemini の `thinking_level` 仕様上存在しない **`none` および `max` は Gemini プロバイダでは選択不可** とする。
   * ユーザーが `auto` 以外を明示指定して送信した結果、モデル固有の非対応エラー（例: あるモデルで `xhigh` や `minimal` が未サポート等）が返った場合は、**別レベルへの自動解決や `thinking_config` の自動解除を行わず、即座にエラーとして中断する**。
4. **`ModelSelectModal` への統合と `StatusHeader` の省スペース併記**:
   * 最小 `80×24` 端末レイアウトを維持するため、独立した思考深度モーダルや新規ヘッダーバッジは増やさず、`ModelSelectModal` 内に思考深度選択 UI を統合し、`StatusHeader` ではモデル名バッジへ `auto` 以外のときのみ `model (level)` 形式で併記する。

   > **💡 実装後改訂の注記（2026-12-18）:** 上記の「新規ヘッダーバッジを増やさない・`model (level)` 併記」方針は、長いモデル名時に末尾の `(level)` が `...` で省略され確認できないという課題により見直されました。現行では `#hdr-model`（モデル名のみ）と `#hdr-thinking`（`(level)`・`auto` 時非表示）の**独立隣接バッジ**へ分離し、利用可能幅に応じた自動伸縮切り替えと `<モデル名>(<level>)` ツールチップを備えています。最新の確定仕様は 2.4 節・3.4 節および [`manuals/07_ARCHITECTURE_REFERENCE.md`](../../manuals/07_ARCHITECTURE_REFERENCE.md) を参照してください。

---

## 2. 確定仕様

### 2.1 プリセット定義・プロバイダ別マッピング・制約

| プリセット値 | 意味 | Gemini (`provider="gemini"`) | OpenAI 互換 (`provider="openai"`) |
| :--- | :--- | :--- | :--- |
| **`auto`** *(既定)* | モデル/サーバーの既定動作に委ねる | **選択可**（`thinking_level` 未設定） | **選択可**（`reasoning_effort` 未送信） |
| **`none`** | 思考を無効化 | **選択不可**（CLI/プロファイル/UI で拒否） | **選択可**（`reasoning_effort="none"`） |
| **`minimal`** | 最小限の思考 | **選択可**（`thinking_level="minimal"`） | **選択可**（`reasoning_effort="minimal"`） |
| **`low`** | 浅い思考（低遅延・低コスト） | **選択可**（`thinking_level="low"`） | **選択可**（`reasoning_effort="low"`） |
| **`medium`** | 中程度の思考（バランス） | **選択可**（`thinking_level="medium"`） | **選択可**（`reasoning_effort="medium"`） |
| **`high`** | 深い思考 | **選択可**（`thinking_level="high"`） | **選択可**（`reasoning_effort="high"`） |
| **`xhigh`** | 非常に深い思考 | **選択可**（`thinking_level="xhigh"`） | **選択可**（`reasoning_effort="xhigh"`） |
| **`max`** | 最大限の思考 | **選択不可**（CLI/プロファイル/UI で拒否） | **選択可**（`reasoning_effort="max"`） |

* 入力文字列は前後空白を除去し小文字正規化する（例: `"HIGH"` ➔ `"high"`）。
* プリセット以外の文字列や数値文字列が指定された場合は不正値として拒否する。

---

### 2.2 思考ログ出力（`include_thoughts`）および要約圧縮との関係

1. **通常対話時（`ChatAgent._build_generation_config`）**:
   * **思考ログの抽出・表示は常に有効**とする：
     * Gemini では `supports_thinking()` が `True` のモデルに対し、深度に関わらず引き続き `include_thoughts=True` を送信して思考パートを取得・表示する。
     * OpenAI 互換では API 応答に `reasoning_content` / `reasoning` が含まれている場合、深度（`none` を含む）に関わらず既存の抽出処理により `thoughts` として表示する。
2. **コンテキスト要約圧縮時（`ContextCompactor.compact`）**:
   * 従来どおり **`include_thoughts=False` かつ `thinking_level="auto"`（深度指定なし）** 固定とする。セッションで設定中の思考深度は引き継がない。

---

### 2.3 エラー時の中断・フォールバック切り分けと非対応モデル時の挙動

#### A. API エラー時のフォールバック vs 中断ルール
| プロバイダ | 設定中の深度 | API エラー発生時の動作 |
| :--- | :--- | :--- |
| **Gemini** | **`auto`** | 従来通り（`#015` 互換）。`ThinkingConfig(include_thoughts=True)` が 400 系 Thinking エラーで拒否された場合のみ、`_thinking_disabled_models` に記録して `thinking_config` を外して自動リトライする。 |
| **Gemini** | **`auto` 以外（明示指定）** | `is_thinking_unsupported_error(err)` に該当する 400 系エラーを含め、**自動フォールバック（`thinking_config` 除去・別レベルへの自動解決）を一切行わず、`_thinking_disabled_models` にも登録せず、即座にエラー送出 ➔ `ChatAgent` が処理を中断**する（直前までに実行済みのツール結果は保持し、`AgentLogCategory.WARNING` で詳細通知）。 |
| **OpenAI 互換** | **`auto` 以外（明示指定）** | `reasoning_effort` 未対応モデル・未対応サーバーにより 400 等のエラーが返った場合、**自動フォールバックや再送を行わず、即座にエラー送出 ➔ `ChatAgent` が処理を中断**する。 |

#### B. Thinking 非対応モデルにおける警告・`auto` リセットルール（Gemini）
OpenAI 互換クライアントは事前モデルメタデータ取得を行わない（`supports_thinking()` は `False` 固定）ため、以下の事前判定・`auto` リセットルールは **Gemini プロバイダ時のみ** 適用します（OpenAI 時は常に設定値を維持・送信する）。

1. **ケース A（起動時: `--thinking <val>` または `profiles.toml` で `auto` 以外を指定し、選択モデルが Thinking 非対応）**:
   * 起動エラーにはせず、思考深度を `"auto"` へリセットし、`GemioController.startup_warnings` に警告メッセージを追加する（TUI 起動直後に警告通知表示）。
   * ※ 補足：`thinking_level == "auto"` のときは起動時に不要な `models.get()` 同期通信を行わない（`thinking_level != "auto"` の場合のみ `supports_thinking()` を検証する）。
2. **ケース B（対話中: Thinking 非対応モデル使用中に `/thinking <val>` や `ModelSelectModal` で `auto` 以外を指定）**:
   * 設定値は `"auto"` のまま維持（変更しない）し、「現在のモデル `<model>` は Thinking 非対応のため思考深度を設定できません（`auto` を維持します）。」と警告通知を表示する。
3. **ケース C（モデル切替時: `auto` 以外を設定した状態で `/model` や `ModelSelectModal` により Thinking 非対応モデルへ切替）**:
   * 思考深度を `"auto"` に自動リセットし、「Thinking 非対応モデル `<model>` へ切り替えたため思考深度を `auto` にリセットしました。」と警告通知を表示する。
4. **セッションリセット時（`/clear`, `/clear --all`）**:
   * 選択中のモデルと同様に、**思考深度の設定値はセッションリセット後も維持**する。

---

### 2.4 設定・変更できる導線（CLI / プロファイル / コマンド / TUI）

| 導線 | 仕様 |
| :--- | :--- |
| **CLI 起動引数** | `--thinking LEVEL`（`src/gemio/cli/main.py`）。不正値・Gemini での `none`/`max` は起動エラー（終了コード `1`）。 |
| **接続先プロファイル**<br>(`~/.gemio/profiles.toml`) | `[profiles.<name>]` に `thinking = "<level>"` キーを追加（`ALLOWED_PROFILE_FIELDS`）。<br>マージ優先順位: **CLI `--thinking` > プロファイル `thinking` > 既定値 `"auto"`**。<br>`--list-profiles` 出力にも `thinking=<level>` を表示。 |
| **スラッシュコマンド** | **`/thinking [level]`** および短縮エイリアス **`/think [level]`**：<br>・引数あり: 指定した深度を適用（不正値や Gemini での `none`/`max` はエラー通知、非対応モデル時は `auto` 維持＋警告通知）。<br>・引数なし: `ModelSelectModal` を**思考深度セレクタに初期フォーカスを当てた状態**で開く。 |
| **コマンドパレット (`Ctrl+P`)** | ・`Thinking: 思考の深度を設定 (/thinking)` ➔ 思考深度フォーカスで `ModelSelectModal` を開く。<br>・現在プロバイダで選択可能な各プリセットへの即時切替項目（例: `Thinking Level: high`）。 |
| **`ModelSelectModal`**<br>(`/model`, `F2`, `/thinking`) | ・モデル一覧（＋直接入力欄）に加えて、**思考深度選択 UI** を同一モーダル内に配置する。<br>・Gemini 時は `none` / `max` を非表示または選択不可とする。<br>・思考深度選択 UI の近くに **「※ モデルが非対応の深度を指定するとAPIエラーで処理が中断されます」** の注記を常時表示する。<br>・モデルを変えずに深度だけ変更して確定すること、モデルと深度を同時に変更して確定することの双方に対応する。 |
| **`StatusHeader`**<br>(2026-12-18 改訂) | モデル名と思考深度を `#hdr-model-group`（`Horizontal`, `width: 1fr`）内のクリック可能な 2 つの独立隣接バッジで表示する：<br>・`#hdr-model`（`target="model"`）: `<current_model>` のみを表示（`text-overflow: ellipsis` で省略対象）。<br>・`#hdr-thinking`（`target="thinking"`）: `thinking_level != "auto"` 時のみ `(<thinking_level>)`（例: `(high)`）を `width: auto`・省略なしで表示。`auto` 時は `display = False` で非表示。<br>・自動伸縮切り替え: グループ利用可能幅と必要幅を比較し、収まる場合は `#hdr-model` を `width: auto` のまま `(level)` と隣接表示、収まらない場合は `#hdr-model` に `hdr-model-shrink` クラス（`width: 1fr`）付与でモデル名側だけを `...` 省略（思考バッジ領域を確保。右端 `#hdr-tokens` は `width: auto` で押し出されない）。<br>・パディング: 思考バッジ表示時は `#hdr-model` 右パディング 0 ＋ `#hdr-thinking` 左右パディング 1 で、モデル名と `(level)` の間に半角スペース 1 文字分の隙間。<br>・ホバーツールチップ: 双方とも `f"{current_model}({thinking_level})"`（`Model:` / `Thinking:`・改行なし。`auto` 時も `(<level>)` 含む。例: `anthropic/claude-3.7-sonnet(high)`, `gemini-4-neon(auto)`）。<br>・クリック連携: `HeaderBadgeTarget` に `"thinking"` を追加。`#hdr-thinking` クリック ➔ `action_select_model(initial_focus="thinking")`、`#hdr-model` クリック ➔ 従来通り `action_select_model()`。 |
| **`WelcomeBanner`** | `Model` 行の直後（または併記）に `Thinking: <level>`（`auto` 以外のとき表示、または `(thinking: <level>)` 併記）を表示する。 |
| **ファンクションキー** | 新規ファンクションキーは割り当てない。 |

---

## 3. モジュール別詳細設計

### 3.1 `gemio.core` 層

#### 1. `src/gemio/core/models.py`（外部 SDK 非依存）
* 定数追加:
  * `DEFAULT_THINKING_LEVEL = "auto"`
  * `VALID_THINKING_LEVELS: tuple[str, ...] = ("auto", "none", "minimal", "low", "medium", "high", "xhigh", "max")`
  * `GEMINI_THINKING_LEVELS: tuple[str, ...] = ("auto", "minimal", "low", "medium", "high", "xhigh")`
  * `OPENAI_THINKING_LEVELS: tuple[str, ...] = VALID_THINKING_LEVELS`
* ヘルパー関数追加:
  * `get_supported_thinking_levels(provider: str = "gemini") -> tuple[str, ...]`
    * `provider == "gemini"` の場合は `GEMINI_THINKING_LEVELS`、それ以外（`"openai"` 等）は `OPENAI_THINKING_LEVELS` を返す。
  * `normalize_thinking_level(raw_level: str | None, *, provider: str = "gemini") -> str`
    * `None` の場合は `DEFAULT_THINKING_LEVEL` (`"auto"`) を返す。
    * 文字列以外・空文字・`VALID_THINKING_LEVELS` 外は `ValueError`（数値指定不可・許可値一覧を含む明確なメッセージ）。
    * `provider == "gemini"` で `"none"` または `"max"` が指定された場合は、「Gemini プロバイダでは `none` / `max` は指定できません（指定可能: auto, minimal, low, medium, high, xhigh）。`minimal` の利用等を検討してください。」といった明確な `ValueError` を送出する。

#### 2. `src/gemio/core/llm_types.py`（外部 SDK 非依存）
* `GenerationConfig` にフィールドを追加:
  ```python
  thinking_level: str = DEFAULT_THINKING_LEVEL
  ```
  * `__post_init__` 等では既存の不変性維持のため `thinking_level` をそのまま保持する（正規化は境界・設定層で実施）。

#### 3. `src/gemio/core/client.py`（`GenAIClient`）
* `_to_genai_config(self, config: GenerationConfig | None, *, model: str) -> dict[str, Any] | None`:
  * `raw_level = normalize_thinking_level(getattr(config, "thinking_level", DEFAULT_THINKING_LEVEL), provider="gemini")` で参照する（実装では単純な `strip().lower()` ではなく、中立ヘルパーによる防御的境界チェックを採用）。
  * 上記ヘルパーが文字列以外・空文字・プリセット外（数値文字列含む）・Gemini 非対応値（`none` / `max`）を `ValueError` として拒否する（防御的境界チェック）。
  * `thinking_kwargs: dict[str, Any] = {}` を構築：
    * `config.include_thoughts` かつ `model not in self._thinking_disabled_models` のとき `thinking_kwargs["include_thoughts"] = True`
    * `raw_level != "auto"` のとき `thinking_kwargs["thinking_level"] = raw_level`
    * `thinking_kwargs` が空でなければ `sdk_cfg["thinking_config"] = types.ThinkingConfig(**thinking_kwargs)` を設定する。
* `generate(...)` のエラーハンドリング分岐:
  * `has_explicit_thinking_level` は `config is not None` かつ `thinking_level` が文字列以外、または `(thinking_level or "auto").strip().lower() != "auto"` のとき `True`（実装では非文字列も「明示指定」として安全側に倒しフォールバックを禁止）。
  * 400 フォールバック判定条件を以下に厳格化：
    ```python
    if (
        not has_explicit_thinking_level
        and isinstance(active_config, dict)
        and "thinking_config" in active_config
        and self.is_thinking_unsupported_error(err)
    ):
        # 従来通り _thinking_disabled_models へ登録して thinking_config 除去リトライ
    ```
  * **`has_explicit_thinking_level` が `True` の場合はフォールバックせずそのまま `raise`** する。これにより `ChatAgent` 側が即座に処理を中断する。

#### 4. `src/gemio/core/openai_client.py`（`OpenAICompatClient`）
* `_to_openai_kwargs(cls, messages, config, *, model)`:
  * `raw_level = normalize_thinking_level(getattr(config, "thinking_level", DEFAULT_THINKING_LEVEL), provider="openai")` で検証・正規化する（実装では中立ヘルパーを採用し、全 8 種を受理）。
  * `if raw_level != "auto": kwargs["reasoning_effort"] = raw_level`（`auto` 時はキー自体を送信しない）
* `supports_thinking()` は引き続き `False`（MVP 仕様通り事前モデル判定を行わない）。
* `generate()` はリトライ対象外の 400 系エラー（`openai.BadRequestError` 等）発生時、既存通りリトライせず即座に例外を送出し、`ChatAgent` 側で中断される。

#### 5. `src/gemio/core/agent.py`（`ChatAgent`）
* `ChatAgent.__init__` に `thinking_level: str = DEFAULT_THINKING_LEVEL` 引数を追加（および `self.thinking_level` 属性・`set_thinking_level(level: str)` メソッドを用意）。
  * 実装では前後空白除去・小文字化・未指定時 `auto` フォールバックのみを行う静的ヘルパー `_normalize_thinking_level()` を併設し、プリセット検証は設定層（`normalize_thinking_level()`）と境界クライアントに委ねる。
* `_build_generation_config(self) -> GenerationConfig`:
  ```python
  return GenerationConfig(
      system_instruction=self.prompt_composer.compose(),
      tools=tuple(self.tool_provider.get_active_tools()),
      temperature=0.0,
      response_mime_type="text/plain",
      include_thoughts=self.client.supports_thinking(),
      thinking_level=self.thinking_level,
      disable_automatic_function_calling=True,
  )
  ```
* `ContextCompactor.compact()` (`src/gemio/core/context/compactor.py`):
  * `GenerationConfig(..., include_thoughts=False, thinking_level=DEFAULT_THINKING_LEVEL)` を明示し、圧縮リクエストに深度設定が乗らないことを保証する。

---

### 3.2 `gemio.app` 層

#### 1. `src/gemio/app/profiles.py`
* `ALLOWED_PROFILE_FIELDS` に `"thinking"` を追加：
  `frozenset({"provider", "base_url", "model", "key_name", "thinking", "description"})`
* `ConnectionProfile` に `thinking: str | None = None` を追加。
* `_parse_profile(name, raw_body)`:
  * `raw_thinking = _get_str_field(raw_body, "thinking", name)`
  * 非空の場合、`effective_provider`（`provider or ("openai" if base_url else "gemini")`）に対して `normalize_thinking_level(raw_thinking, provider=effective_provider)` を実行し、違反時は `ProfileConfigError` を送出する。
* `format_profiles_listing()`:
  * `profile.thinking` が設定されている場合、詳細行に `thinking={profile.thinking}` を含める。

#### 2. `src/gemio/app/config.py`
* `AppConfig` に `thinking_level: str = DEFAULT_THINKING_LEVEL` を追加。
* `AppConfig.from_namespace()`:
  * `cli_thinking` を取得し（未指定時は `None`）、プロファイルから `profile_thinking` を取得。
  * マージ: `raw_thinking = cli_thinking if cli_thinking is not None else profile_thinking`
  * 決定した `provider` に対して `normalize_thinking_level(raw_thinking, provider=provider)` で最終検証（CLI で `--base-url` と `--thinking none` を同時指定した場合は `provider="openai"` になるため正しく受理され、Gemini で `--thinking none` の場合は `AppStartupError` となる）。

#### 3. `src/gemio/app/commands.py`
* コマンドデータクラス追加:
  ```python
  @dataclass(frozen=True)
  class ThinkingCommand:
      """思考の深度設定コマンド (/thinking, /think [level])。level=None は選択UI表示を表す。"""
      level: str | None = None
  ```
* `ParsedInput` ユニオンに追加。
* `parse_slash_command()`:
  * `lower in {"/thinking", "/think"}` または `lower.startswith(("/thinking ", "/think "))` を解析し、`parts = stripped.split(maxsplit=1)` で引数ありなら `ThinkingCommand(level=parts[1].strip())`、引数なしなら `ThinkingCommand(level=None)` を返す。

#### 4. `src/gemio/app/state.py`
* `SessionSnapshot` に `thinking_level: str = DEFAULT_THINKING_LEVEL` を追加。

#### 5. `src/gemio/app/controller.py`
* `GemioController`:
  * `self.thinking_level: str = config.thinking_level` を保持。
  * **起動時整合チェック (`_validate_initial_thinking_level`)**:
    * `_init_ai_agents()` 完了後、`self.config.provider == "gemini"` かつ `self.thinking_level != DEFAULT_THINKING_LEVEL` の場合のみ `self.ai_client.supports_thinking(self.current_model)` を検査する。
    * `False` だった場合は `self.thinking_level = DEFAULT_THINKING_LEVEL` にリセットし、`self.chat_agent.set_thinking_level(DEFAULT_THINKING_LEVEL)` を同期し、`self.startup_warnings` に警告メッセージを追加する（ケース A）。
  * **対話中の思考深度変更 API**:
    * `set_thinking_level(self, raw_level: str) -> tuple[str, bool, str | None]`
      * 戻り値: `(確定した thinking_level, 変更されたか, 警告またはエラーメッセージ)`（あるいは不正値時は `ValueError` を送出し、非対応モデル時は `("auto", changed, warning_msg)` を返す設計）。
      * 仕様統一のため、不正値・Gemini での `none`/`max` は `ValueError` を送出、有効値かつ `provider == "gemini"` かつ `raw != "auto"` で `not self.ai_client.supports_thinking(self.current_model)` の場合は値を変更せず（`auto` 維持）警告メッセージを返却する（ケース B）。
      * 有効で適用できた場合は `self.thinking_level = normalized` および `self.chat_agent.set_thinking_level(normalized)` を更新する。
  * **モデル切替 API (`set_model`) の拡張**:
    * `set_model(self, model_name_or_alias: str) -> str` の既存シグネチャ・戻り値を壊さず互換維持しつつ、内部（または新しい詳細版メソッド `switch_model(model_name_or_alias: str) -> tuple[str, bool]` 等）で以下を処理する：
      * モデル切替後、`self.config.provider == "gemini"` かつ `self.thinking_level != "auto"` かつ `not self.ai_client.supports_thinking(self.current_model)` の場合、自動で `self.thinking_level = "auto"` と `self.chat_agent.set_thinking_level("auto")` へリセットする（ケース C）。
      * 呼び出し元（`GemioApp`）がリセット発生を検知してユーザーへ警告通知できるよう、リセット有無を返す新メソッド **`set_model_and_sync_thinking(model_name_or_alias) -> tuple[str, bool]`** を実装し、既存 `set_model()` はその後方互換ラッパー（`new_model, _ = self.set_model_and_sync_thinking(...)`）として維持する。
  * `get_snapshot()` に `thinking_level=self.thinking_level` を含める。

---

### 3.3 `gemio.cli` 層

* `src/gemio/cli/main.py` (`parse_args`):
  ```python
  parser.add_argument(
      "--thinking",
      metavar="LEVEL",
      default=None,
      help=(
          "思考の深度プリセットを指定します "
          "(共通: auto, minimal, low, medium, high, xhigh / openai のみ追加で none, max)"
      ),
  )
  ```

---

### 3.4 `gemio.tui` 層

#### 1. `src/gemio/tui/widgets/header.py` ＆ `welcome.py`（2026-12-18 改訂）
* `StatusHeader.compose()` は `Horizontal` 内に **`#hdr-model-group`（`Horizontal`, `width: 1fr`）** を配置し、その内部に `_ClickableBadge` の `#hdr-model`（`target="model"`・モデル名のみ）と `#hdr-thinking`（`target="thinking"`・配色は `$accent`＝`badge-model` 相当）を区切り線なしで隣接配置する。
* `StatusHeader._apply_snapshot(self, snap: SessionSnapshot)`（抜粋）:
  ```python
  model_w.update(snap.current_model)                      # モデル名のみ
  show_thinking = bool(snap.thinking_level) and snap.thinking_level != "auto"
  thinking_w.display = show_thinking                      # auto 時は display=False
  if show_thinking:
      thinking_w.update(f"({snap.thinking_level})")       # 例: "(high)"
  tooltip = f"{snap.current_model}({snap.thinking_level})"  # 双方とも常時設定
  model_w.tooltip = tooltip
  thinking_w.tooltip = tooltip
  self._sync_model_group_layout()
  ```
* `StatusHeader._sync_model_group_layout()` が `#hdr-model-group` の利用可能幅（`region.width`）と「モデル名＋思考バッジの必要幅」（思考表示時 `len(model) + len("(level)") + 3`・非表示時 `len(model) + 2`。いずれもパディング込み）を比較し、`_apply_snapshot` および `on_resize`（`StatusHeader` リサイズ時）から呼び出す：
  * 収まる場合 ➔ `#hdr-model` は `width: auto` のままモデル名の直後に `(level)` を隙間なく隣接表示。
  * 収まらない場合 ➔ `#hdr-model` に `hdr-model-shrink` クラス（`width: 1fr`）を付与してグループ内の残余幅のみを占有させ、思考バッジ（`width: auto`）の表示領域を確保したうえでモデル名側だけを `...` で省略。
  * グループには思考バッジ表示時のみ `hdr-thinking-visible` クラスを付与し、`#hdr-model` の右パディングを 0 へ調整してモデル名と `(level)` の間に半角スペース 1 文字分の隙間を作る（`#hdr-thinking` は左右パディング 1）。
* `styles/app.tcss`: 旧来仕様だった `#hdr-model { max-width: 28 }` 上限は**撤廃**し、`#hdr-model-group` が `width: 1fr` で余剰幅を受け取る構成へ変更する（右端の `#hdr-tokens` は `width: auto` のままで 80 列時も押し出されない）。モデル名側の省略は `text-wrap: nowrap` / `text-overflow: ellipsis` / `overflow: hidden` による。※ Textual では片側のみの padding ロングハンド（`padding-right: 0` 等）を指定すると同一グループの他側面値も破棄されるため、併記時パディングは完全な `padding` shorthand（`padding: 0 0 0 1`）で定義する。
* `WelcomeBanner.update_snapshot(self, snap: SessionSnapshot)`:
  * `Model` 行に `snap.thinking_level != "auto"` のとき `  [thinking: {snap.thinking_level}]` 等を併記（または `Thinking: {snap.thinking_level}` 行を表示）。

#### 2. `src/gemio/tui/screens/model.py` (`ModelSelectModal`)
* 従来の戻り値型 `ModalScreen[str | None]` を拡張し、不変データクラス **`ModelSelectResult(model_id: str | None = None, thinking_level: str | None = None)`** を返すようにする（`model_id` が現在と同じでも `thinking_level` だけ変えて確定可能にするため）。`ModelSelectResult` は `src/gemio/tui/__init__.py` から公開する。
* **追加コンストラクタ引数**:
  * `current_thinking: str = "auto"`
  * `initial_focus: Literal["model", "thinking"] = "model"`
* **UI 構成（最小 `80×24` 端末対応）**:
  1. タイトル: `AIモデル & 思考深度設定 (現在: <model> / <thinking>)`
  2. モデル一覧 `OptionList`（高さは `1fr` で既存通り）
  3. モデル直接入力 `Input`
  4. **思考深度選択セクション**:
     * ラベル: `思考の深度 (Thinking):`
     * プリセット選択ボタン群または `OptionList` / 横並びセレクタ：
       * `get_supported_thinking_levels(self.provider_name)` を用いて表示項目を構築（Gemini では `none` / `max` を除外した 6 項目、OpenAI では全 8 項目）。
       * 現在選択中プリセットをハイライト表示し、ボタン押下・Enter・矢印キー等でモーダル内の一時選択状態 `_selected_thinking` を更新する。
     * **注記テキスト（選択 UI の直下に常時配置）**:
       `※ 非対応の値を指定するとAPIエラーとなり処理が中断されます`（`classes="modal-hint"` 等）
  5. ボタン行:
     * `[一覧更新 (R)]`（Gemini のみ）・`[設定を適用]`・`[キャンセル (Esc)]`
* **操作フローの配慮**:
  * `OptionList`（モデル）で項目を選択（Enter / ダブルクリック）または数字キー `1`〜`9` を押した場合は、「そのモデル＋現在モーダル内で選択中の `_selected_thinking`」を即時返却して確定する（従来の `/model` からの素早いモデル選択体験を維持）。
  * 思考深度だけ変更して `[設定を適用]` を押した場合は、「現在モデル（変更なし）＋新しい `_selected_thinking`」を返却する。
  * `/thinking`（引数なし）から開いた場合は `initial_focus="thinking"` として思考深度選択ウィジェットに初期フォーカスを当てる。

#### 3. `src/gemio/tui/app.py` ＆ `commands_palette.py` ＆ `screens/help.py`
* `GemioApp.on_prompt_submitted`:
  * `isinstance(parsed, ThinkingCommand)`:
    * `parsed.level` がある場合 ➔ `_apply_thinking_level(parsed.level)`
    * `parsed.level` が `None` の場合 ➔ `self.action_select_model(initial_focus="thinking")`
* `GemioApp.action_select_model(self, initial_focus: Literal["model", "thinking"] = "model")`:
  * `ModelSelectModal` を開き、返却された `(selected_model, selected_thinking)` について、それぞれ変更があれば `controller` へ反映し、警告（非対応モデルへの `auto` リセット等）があれば `self.notify(..., severity="warning")` を出し、`refresh_status_and_welcome()` を呼ぶ。
* `GemioCommandProvider`:
  * `Thinking: 思考の深度を設定 (/thinking)` および利用可能プリセット一覧（`Thinking Level: <level>`）を登録。
* `HelpModal`:
  * `_COMMANDS_MD` に `/thinking [深度]`（`/think`）の使い方を追記。

---

## 4. テスト計画

| テストファイル | 追加・更新するテスト観点 |
| :--- | :--- |
| `tests/test_core_llm_types.py` | `GenerationConfig.thinking_level` の既定値（`"auto"`）・明示指定・不変性検証 |
| `tests/test_core_client_and_models.py` | ・`normalize_thinking_level` / `get_supported_thinking_levels` のプロバイダ別検証（Gemini で `none`/`max` 拒否、数値拒否）<br>・`GenAIClient._to_genai_config()` の各プリセット変換と `include_thoughts=True` 常時維持<br>・`auto` 時の 400 フォールバック維持 vs 明示指定時の 400 エラー即時送出（`_thinking_disabled_models` 非汚染） |
| `tests/test_core_openai_client.py` | ・`OpenAICompatClient._to_openai_kwargs()` で `auto` 時は `reasoning_effort` 未送信、`none`〜`max` 指定時はそのまま送信<br>・`400 BadRequestError` 発生時はリトライ・フォールバックせず即時送出 |
| `tests/test_core_agent_chat.py` | `ChatAgent` からの `thinking_level` 伝播確認、明示指定エラー時の中断と実行済みツール結果保持、および `ContextCompactor` で `include_thoughts=False` / `thinking_level="auto"` が維持されること |
| `tests/test_app_profiles.py` | `profiles.toml` の `thinking` フィールド読込・不正値拒否・Gemini での `none`/`max` 拒否、`--list-profiles` 出力 |
| `tests/test_app_controller_and_commands.py` | `ThinkingCommand`（`/thinking`, `/think`）解析、`AppConfig` マージ優先順位、起動時ケース A（非対応モデル時 `auto` リセット＋警告）、対話中ケース B（`auto` 維持＋警告）、モデル切替ケース C（`auto` 自動リセット）、`/clear` 後の設定維持 |
| `tests/test_cli_main.py` | `--thinking` 引数パースと不正指定時の終了コード 1 検証 |
| `tests/test_tui_app.py` / `tests/test_tui_modals.py` | `80×24`／ワイド端末での `StatusHeader` 独立思考バッジ表示（`#hdr-model`＝モデル名のみ・`#hdr-thinking`＝`(level)`・`auto` 時 `display=False`、長いモデル名のとき モデル側のみ省略・思考バッジ完全表示・隣接配置、双方の `tooltip` が `<モデル名>(<level>)`）、`#hdr-thinking` クリック時の思考深度フォーカス開く動作、`WelcomeBanner` 表示、`/thinking` コマンド実行、`ModelSelectModal` の思考深度 UI（Gemini で `none`/`max` 非選択、OpenAI で全 8 種選択、注記表示、モデル非変更での深度のみ適用）、コマンドパレット操作 |
| `tests/test_architecture_boundaries.py` | 既存 AST 境界ガード（`google` / `openai` 依存局所化・中立モジュール非依存・4 層単方向依存）の全パス確認 |

---

## 5. 段階的実装プラン

1. **Stage 1（Core 層）**: `models.py`, `llm_types.py`, `client.py`, `openai_client.py`, `agent.py`, `context/compactor.py`, `__init__.py` ＋ Core 単体テスト — ✅ **完了**
2. **Stage 2（App / CLI 層）**: `profiles.py`, `config.py`, `commands.py`, `state.py`, `controller.py`, `cli/main.py` ＋ App/CLI 単体テスト — ✅ **完了**
3. **Stage 3（TUI 層）**: `widgets/{header,welcome}.py`, `screens/{model,help}.py`, `commands_palette.py`, `app.py`, `styles/app.tcss` ＋ TUI ヘッドレステスト — ✅ **完了**
4. **Stage 4（全体検証 & ドキュメント同期）**: 全テスト（`pytest`）実行、`docs/design/025_...` ステータス更新、`manuals/{01,07,08,09}`・`README.md`・`CHANGELOG.md`・`docs/PROJECT_SUMMARY.md` 同期 — ✅ **完了**（全 312 テスト PASS・失敗 0・警告 0）

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-12-14 | AI Agent | 設計完了（実装準備中） | 初版作成。思考の深度（Thinking Depth）設定機能の全レイヤー設計・プロバイダ別仕様・UI統合・テスト計画を策定。 |
| 2026-12-14 | AI Agent | 実装完了（現行） | Stage 1〜4 完了。実装結果（`ModelSelectResult`、`set_model_and_sync_thinking()`、`#hdr-model` の `max-width: 28` 制御、`_to_genai_config()` の `normalize_thinking_level()` による防御的境界チェック、`ChatAgent._normalize_thinking_level()`）に合わせて本文を整合し、ステータスを `実装完了（現行）` へ更新。全 312 テスト PASS（失敗 0・警告 0）を確認し、`docs/README.md`・`docs/PROJECT_SUMMARY.md`・`README.md`・`CHANGELOG.md`・`manuals/{01,07,08,09}` を同期。 |
| 2026-12-18 | AI Agent | 実装完了（現行） | `StatusHeader` のモデル名・思考深度表示方法を改善。`#hdr-model` の `model (level)` 併記と `max-width: 28` 上限を撤廃し、`#hdr-model-group`（`width: 1fr`）内の独立隣接バッジ `#hdr-model`（モデル名のみ・`text-overflow: ellipsis`）＋ `#hdr-thinking`（`(<level>)`・`auto` 時 `display=False`・配色 `$accent`）へ分離。利用可能幅と比較する自動伸縮切り替え（`hdr-model-shrink` クラスで 80 列端末・長いモデル名のときはモデル側だけを `...` 省略し思考バッジ領域を確保、収まるときは半角スペース 1 文字分の隙間で隣接表示）と、双方への `f"{model}({level})"` ホバーツールチップを追加。`HeaderBadgeTarget` に `"thinking"` を追加し、`#hdr-thinking` クリックで `ModelSelectModal` を思考深度フォーカス（`initial_focus="thinking"`）で開くよう `GemioApp.on_header_badge_clicked` を拡張。Tests: 既存アサーションを新構造へ更新のうえ、80×24・長いモデル名・`minimal` の全バッジ収まり／ワイド端末 adjacency／クリック連携／`tooltip` 形式のテストを追加。全 415 テスト PASS（失敗 0・エラー 0・警告 0）。`manuals/{01,07}`・`docs/PROJECT_SUMMARY.md` を同期。 |
| 2026-12-20 | AI Agent | 一部更新（#027 参照） | 後続設計書 [`#027`](./027_openai_dynamic_model_list_and_modal_redesign.md) により、思考深度選択 UI が `ModelSelectModal` 内統合から独立した `ThinkingSelectModal`（`/thinking` 引数なし・`#hdr-thinking` クリック・コマンドパレットから起動）へ分離された旨、および `ModelSelectResult` 廃止（各モーダルは `str \| None` を返却）の注記を追記し、ステータスを `一部更新（#027 参照）` へ更新。 |
