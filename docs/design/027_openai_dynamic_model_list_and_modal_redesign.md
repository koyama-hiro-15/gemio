# #027 OpenAI 互換 動的モデル一覧取得 ＆ モデル／思考深度モーダル刷新 設計書

**作成日:** 2026年12月19日  
**最終更新日:** 2026年12月20日  
**ステータス:** 実装済み  
**対象システム:** `src/gemio/core/openai_client.py`, `src/gemio/app/controller.py`, `src/gemio/tui/screens/model.py`, `src/gemio/tui/screens/thinking.py`（新設）, `src/gemio/tui/screens/help.py`, `src/gemio/tui/app.py`, `src/gemio/tui/commands_palette.py`, `src/gemio/tui/styles/app.tcss`, `tests/`  

### 【要約】
OpenAI 互換エンドポイント（公式 OpenAI API / Ollama / LM Studio / vLLM / OpenRouter / LiteLLM 等）の `GET /models` からモデル一覧を動的取得・キャッシュして選択できる機能を追加する。あわせて、大量モデル対応のため `ModelSelectModal` へ `textual.fuzzy.Matcher` によるリアルタイムあいまい検索・表示件数上限・固定高さ・入力欄主導のキーボード操作を導入し、思考深度選択を独立した `ThinkingSelectModal` へ分離、さらにコマンドパレットの個別モデル項目を整理する。

---

## 1. 背景・課題とスコープ

### 1.1 背景と課題
* 設計書 [`#023`](./023_openai_compat_mvp/README.md)（OpenAI 互換クライアント MVP）では、`OpenAICompatClient.list_available_models()` は `GET /models` を呼ばず現在選択中モデルの 1 件のみ返す暫定仕様であった。
* そのため、OpenAI 互換サーバー利用時に `/model`（`F2`）を開いてもサーバー上の利用可能モデル一覧から選択できず、モデル ID を暗記して手入力する必要があった。
* 一方、OpenRouter や公式 OpenAI API の `GET /models` は数十〜数百件以上のモデルを返すため、従来の `ModelSelectModal` には以下の課題がある：
  * 一覧の絞り込み検索機能がなく、大量モデルから目的のモデルを探しにくい。
  * 思考深度選択 UI が同一モーダル内に統合されており、入力欄を検索兼・直接入力にした場合の確定条件判定が複雑化する。
  * 表示件数に応じてダイアログ高さが動的に変わるため、リアルタイム絞り込み時にレイアウトが上下にガタつく。
  * コマンドパレット（`Ctrl+P`）にキャッシュ済みモデル全件（`Model Switch: <id>`）を列挙する構造のため、数百件取得時にコマンド一覧が埋もれてしまう。

### 1.2 スコープ（対象・対象外）
* **対象（本設計書で実装する範囲）**:
  1. `OpenAICompatClient` における `GET /models` 動的取得・独自拡張フィールドの安全取得・キャッシュ管理・エラー時フォールバック。
  2. `GemioController` の未キャッシュ時フォールバック整理およびプロバイダ共通の動的モデル取得結線。
  3. `ModelSelectModal`（モデル選択専用）と `ThinkingSelectModal`（思考深度選択専用）のモーダル分離。
  4. `ModelSelectModal` のレイアウト刷新（入力欄上部配置・固定高さ・表示件数上限案内）、OpenAI 互換・Gemini 共通のファジー検索絞り込み、およびキーボード操作体系の整理。
  5. コマンドパレット（`GemioCommandProvider`）から個別モデル項目（`Model Switch: <id>`）を OpenAI 互換・Gemini 双方で削除。
* **対象外（現行仕様を維持する範囲）**:
  * **起動時の `--model` 省略対応**（パターン B）: OpenAI 互換プロバイダでの起動時 `--model` 必須ルール（`AppConfig`・`OpenAICompatClient.__init__`）は現行仕様を維持する。
  * **非チャットモデルの除外フィルタ**: OpenAI 互換の `GET /models` は標準でチャット対応可否フィールドを持たないため、モデルを全件表示する。万一ユーザーが非対応モデルを選択してプロンプトを送信した場合は、`ChatAgent` の既存エラー捕捉機構により復帰可能な API エラーとして安全に処理される（直後に `/model` で別モデルへ切替可能、必要なら `/rewind` でターン巻き戻し可能）。

---

## 2. 全体設計方針・アーキテクチャ制約

* **4 層単方向依存の厳守**: `cli` ➔ `tui` ➔ `app` ➔ `project` ➔ `core` を維持する。
* **SDK 依存局所化の維持**: `openai` SDK の利用は引き続き `src/gemio/core/openai_client.py` の 1 ファイルのみに限定する（`tests/test_architecture_boundaries.py` の AST 境界ガードを維持）。
* **外部依存追加なし**: ファジー検索には Textual 標準の `textual.fuzzy.Matcher` を使用する。
* **既存仕様との互換維持**:
  * `/model <名前>` および `/thinking <深度>` の引数付き直接実行コマンドはそのまま維持。
  * モデル切替時の Thinking 整合（ケース C：`set_model_and_sync_thinking()`）および推論サンプリング設定の追従（`resolve_sampling_for_model()`）は現行通り維持。

---

## 3. Core 層詳細設計 (`src/gemio/core/openai_client.py`)

### 3.1 定数とキャッシュ構造
* `DEFAULT_OPENAI_MODELS_TIMEOUT = 10.0`: `GET /models` 呼び出し用の短めタイムアウト（秒）。応答しないローカルサーバー等でバックグラウンドスレッドが長時間張り付くのを防ぐ。
* `OpenAICompatClient.__init__` に `GenAIClient` と同等のキャッシュ構造を追加する：
  * `self._cache_lock = threading.Lock()`
  * `self._model_info_cache: dict[str, ModelInfo] = {}`
  * `self._cached_model_list: list[ModelInfo] | None = None`

### 3.2 `ModelInfo` マッピングと独自拡張フィールドの安全取得
`GET /models` の各要素（OpenAI SDK の `Model` オブジェクトまたは同等属性を持つオブジェクト）から `ModelInfo` を構築する内部ヘルパー `_model_info_from_openai(raw_model: Any) -> ModelInfo | None` を設ける。

| `ModelInfo` フィールド | 取得元（優先順） | 備考 |
| :--- | :--- | :--- |
| `model_id` | `raw_model.id`（`strip()`） | 空文字・非文字列の場合は `None` を返してスキップ |
| `display_name` | 独自拡張 `name`（文字列・`model_id` と異なる場合） | 取得できない場合は `""` |
| `description` | `raw_model.owned_by`（文字列） | 標準フィールド。空の場合は `""` |
| `input_token_limit` | 独自拡張 `context_length` ➔ `max_model_len` ➔ `context_window` ➔ `input_token_limit` | 正の `int`（`bool` 除外）のみ採用。OpenRouter / vLLM / LiteLLM 等に対応 |
| `output_token_limit` | 独自拡張 `max_output_tokens` ➔ `max_completion_tokens` ➔ `top_provider.max_completion_tokens` ➔ `output_token_limit` | 正の `int`（`bool` 除外）のみ採用 |
| `supports_thinking` | `False` 固定 | OpenAI 互換は `#025` の仕様通り `reasoning_effort` をサーバー判定に委ねるため現行契約を維持 |
| `supported_actions` | `()` | OpenAI 標準に相当フィールドなし |
| `is_dynamic` | `True` | 動的取得済みであることを示す |

* 独自拡張フィールドの読み取りは、`getattr(raw_model, "model_extra", None)`（`dict`）および `getattr(raw_model, key, None)` の双方から安全に参照し、存在しない・型が不正な場合は例外を出さずに無視する（モック環境での `MagicMock` 誤解釈防止のため厳密に `isinstance(v, int) and not isinstance(v, bool) and v > 0` や `isinstance(v, str)` で検査する）。

### 3.3 `list_available_models()` / キャッシュメソッドの仕様
* **`_fallback_current_model_list() -> list[ModelInfo]`**:
  * `[ModelInfo(model_id=self.model_name, description="OpenAI 互換モデル", is_dynamic=False)]` を返す。
* **`get_cached_models() -> list[ModelInfo] | None`**:
  * ロック下で `self._cached_model_list` が `None` なら `None`、取得済みならコピー（`list(...)`）を返す。
  * これにより `GemioController.has_cached_models` が `GenAIClient` と同じく正しく機能し、モーダル初回表示時の自動バックグラウンド取得（`auto_fetch`）が動作する。
* **`get_cached_model_info(model: str | None = None) -> ModelInfo | None`**:
  * 対象モデル（省略時は `self.model_name`）が `self._model_info_cache` にあれば返す。なければ `None`。
* **`get_model_info(model: str | None = None, *, force_refresh: bool = False) -> ModelInfo | None`**:
  * `force_refresh=False` の場合はまず `get_cached_model_info(model)` を返す（`GET /models` で一括取得済みのメタデータを `/tokens` 等から再利用可能にする）。個別 `models.retrieve` は互換サーバー非対応が多いため本設計では行わない。
  * `force_refresh=True` の場合は `list_available_models(force_refresh=True)` を呼び出して `GET /models` を再取得・キャッシュ更新した後、`get_cached_model_info(model)` を返す（再取得した一覧に対象モデルが存在しない場合は `None`）。
* **`list_available_models(*, force_refresh: bool = False) -> list[ModelInfo]`**:
  1. `not force_refresh` かつキャッシュ済みなら `get_cached_models()` のコピーを即返却。
  2. `self._sdk_client.models.list(timeout=DEFAULT_OPENAI_MODELS_TIMEOUT)` を呼び出す（`timeout` キーワード未対応のテストモック等に備え、`TypeError` 時は引数なしでフォールバック可）。
  3. イテレーションして各要素を `_model_info_from_openai()` で変換し、`model_id` ごとに重複排除（先勝ち）して収集する。
  4. 例外発生時（401 / 403 / 404 / 501 / タイムアウト / 接続失敗等）や収集結果が 0 件の場合は、**キャッシュを書き換えずに** `_fallback_current_model_list()` を返す。
  5. 収集できた場合は **`model_id` 昇順**（`key=lambda m: (m.model_id.lower(), m.model_id)`）でソートし、ロック下で `_cached_model_list` と `_model_info_cache` を更新してコピーを返す。

---

## 4. App 層詳細設計 (`src/gemio/app/controller.py`)

### 4.1 `get_cached_models()` の非ブロッキング化
現行の `GemioController.get_cached_models()` にある以下の分岐を修正する：

```python
# 変更前: OpenAI でキャッシュ未取得時に list_available_models() を同期実行していた
if self.config.provider != "gemini":
    return self.ai_client.list_available_models()

# 変更後: 未キャッシュ時は通信せず現在選択中モデルの 1 件フォールバックを即返却
cached = self.ai_client.get_cached_models()
if cached is not None:
    return cached
if self.config.provider != "gemini":
    return [
        ModelInfo(
            model_id=self.current_model,
            description="OpenAI 互換モデル",
            is_dynamic=False,
        )
    ]
return get_fallback_model_catalog()
```

* これにより、モーダル表示時にネットワーク通信で UI スレッドがブロックされることがなく、モーダル内のワーカースレッド（`fetch_available_models`）へ安全に委譲できる。
* `fetch_available_models(force_refresh: bool = False)` は現行のまま全プロバイダ共通で `self.ai_client.list_available_models(force_refresh=force_refresh)` を呼び出す。

---

## 5. TUI 層詳細設計 (`src/gemio/tui/`)

### 5.1 モーダルの分離（`ModelSelectModal` / `ThinkingSelectModal`）
* **`ModelSelectModal`**（`src/gemio/tui/screens/model.py`）:
  * 戻り値型を `ModalScreen[str | None]` へ簡素化（`ModelSelectResult` は廃止）。
  * 思考深度関連の引数・UI・ハンドラをすべて削除し、モデル検索・一覧選択・直接入力のみに責務を集約する。
* **`ThinkingSelectModal`**（`src/gemio/tui/screens/thinking.py` 新設）:
  * 戻り値型は `ModalScreen[str | None]`。
  * 引数: `current_model: str`, `current_thinking: str = DEFAULT_THINKING_LEVEL`, `provider_name: str = "gemini"`。
  * 初期値は `normalize_thinking_level(current_thinking, provider=provider_name)` で正規化し、不正値・プロバイダ非対応値は `auto` へ安全に退避する（タイトル表示にも正規化後の値を使用）。
  * 表示内容:
    * タイトル: `思考の深度設定 (現在: <current_model> / <current_thinking>)`
    * プリセットボタン行（`#thinking-preset-row`）: `get_supported_thinking_levels(provider_name)` に従い Gemini は 6 種 / OpenAI は 8 種を表示。選択中プリセットを `variant="primary"` で強調し、初期フォーカスを当てる。
    * 注記（`#thinking-modal-note`）: `※ 非対応の値を指定するとAPIエラーとなり処理が中断されます`
    * ヒント: `←/→:選択移動 / Enter・クリック:選択 / Esc:キャンセル`
    * ボタン行: `[適用]`（`btn-apply`）, `[キャンセル (Esc)]`（`btn-cancel`）
  * 操作:
    * 左右矢印キー（`left` / `right`）でプリセットボタン間のフォーカスを循環移動。
    * プリセットボタンのクリック／`Enter` で一時選択状態を更新し、ハイライトを切り替え。`[適用]` ボタンで確定（`dismiss(self._selected_thinking)`）、`Esc` または `[キャンセル]` で `dismiss(None)`。
    * 最小 `80×24` 端末でも全ボタンが見切れず収まる固定・コンパクトなレイアウトとする。

### 5.2 `ModelSelectModal` のレイアウト・固定高さ・表示上限
* **上から順のウィジェット配置（`#model-select-dialog`）**:
  1. `#model-modal-title` (`Static`, `.modal-title`): タイトル（例: `AIモデル選択 (現在: <model> / 利用可能: N件)` または取得失敗時は `一覧取得失敗・直接入力可` を併記）
  2. `#model-custom-input` (`Input`): 検索・絞り込み ＆ モデル名直接入力欄（**初期フォーカス**）
     * プレースホルダー（Gemini）: `モデル名を検索、または直接入力して Enter (neon, lite 等)...`
     * プレースホルダー（OpenAI）: `モデル名を検索、または直接入力して Enter (例: gpt-4o)...`
  3. `#model-option-list` (`OptionList`, `.model-select-option-list`, `height: 1fr`): 絞り込み後のモデル一覧
  4. `#model-list-status` (`Static`, `.modal-hint`): 表示上限・絞り込み件数・取得失敗の案内行
     * 例（上限超過時）: `上位 100 件を表示中（全 342 件・入力欄で絞り込みできます）`
     * 例（絞り込み一致 0 件時）: `一致するモデルがありません（Enter で入力名をそのまま適用できます）`
     * 例（取得失敗時）: `モデル一覧の取得に失敗しました（入力欄からモデル名を直接指定できます）`
  5. `#model-modal-hint` (`Static`, `.modal-hint`): 操作ヒント（例: `入力:絞り込み / ↑↓:候補選択 / Enter:適用 / Tab:一覧へ移動 / Esc:キャンセル`）
  6. `.modal-buttons` (`Horizontal`):
     * `[一覧更新]` (`#btn-refresh`, `fetch_callback is not None` のとき表示)
     * `[適用]` (`#btn-apply-custom`, `variant="primary"`)
     * `[キャンセル (Esc)]` (`#btn-cancel`)
* **固定高さの設計**:
  * ダイアログ高さは `self._models` の件数には依存させず、**画面高さのみに応じた固定値**（例: `max(16, min(int(screen_height * 0.85), 32))`）とする。
  * これにより、検索クエリの入力で候補が 300 件 → 3 件 → 0 件と変化してもダイアログの高さ・入力欄の位置が一切ガタつかず、最小 `80×24` 端末でも全コントロールと下部ボタンが常時表示される。
* **一覧表示件数の上限**:
  * 定数 `MAX_DISPLAYED_MODELS = 100` を設ける。
  * 絞り込み後（または全件）の候補が `MAX_DISPLAYED_MODELS` を超える場合は先頭 100 件のみを `OptionList` へ描画し、`#model-list-status` に `上位 100 件を表示中（全 Y 件・入力で絞り込み可能）` と案内を表示する。
  * ※ただし、現在使用中のモデルが未検索時に 101 件目以降にあるケースでも、一覧にそのまま含まれる場合は表示対象上限内でハイライトし、入力で即座に呼び出せる（一覧に現在使用中モデルが含まれない場合は補完せず一覧のみ表示）。

### 5.3 ファジー検索・並び順・一致箇所ハイライト
* Textual 標準の `from textual.fuzzy import Matcher` を使用する。
* **入力欄が空（`query == ""`）の場合**:
  * **Gemini**: 従来通り `sort_model_catalog` による**新バージョン優先**の順序を維持する。
  * **OpenAI 互換**: `OpenAICompatClient` が返す **`model_id` 昇順**を維持する。
  * 各行のラベルには、現在使用中モデルに先頭 `* `（緑太字）、`model_id`（太字）、`[Think]`（対応時）、`[128k]` 等のコンテキスト上限（取得時）、および説明（`owned_by` / `description` / `display_name`）を表示する。
* **入力欄に検索文字列がある場合（`query != ""`）**:
  * プロバイダ共通で `matcher = Matcher(query)` を生成し、全モデルに対して `score = matcher.match(f"{info.model_id} {info.description} {info.display_name}")` を算出する。
  * `score > 0` の候補のみ抽出し、**ファジー検索スコア降順（同スコア時は元の並び順を維持する安定ソート）**で整列する。
  * 各行の `model_id` 部分の描画には `matcher.highlight(info.model_id)` を適用し、一致文字を視覚的に強調表示する。
  * 項目文字列は従来通り端末幅に応じて `Text.truncate(max_cells, overflow="ellipsis")` で 1 行省略描画する。

### 5.4 キーボード・マウス操作仕様
* **初期フォーカス**: `on_mount()` で `#model-custom-input`（入力欄）にフォーカスを当てる。
* **`Tab` / `Shift+Tab`**: Textual 標準のフォーカス移動により、入力欄 ➔ モデル一覧（`OptionList`） ➔ ボタン行 へ順に移動可能。
* **入力欄フォーカス時の `↑` / `↓` キー（再絞り込み抑止機構）**:
  * 入力欄にフォーカスがある状態で `up` / `down` が押された場合、イベントを捕捉して `event.stop()` / `event.prevent_default()` し、**フォーカスは入力欄に置いたまま**表示中の `OptionList` のハイライトを上下（循環または端止め）移動する。
  * 移動先のハイライト項目の `model_id` を入力欄（`Input.value`）へ反映し、カーソルを末尾へ移動する。
  * **重要（再絞り込み抑止）**: 内部フラグ `self._syncing_input_from_list = True` を立てた状態で `Input.value` を更新し、`on_input_changed` ではこのフラグが立っている間（およびプログラム反映された値と一致する間）は再絞り込みを実行しない。ユーザーが再び文字を追加・削除したタイミングで新しい検索クエリ（`self._filter_query`）として再絞り込みを実行する。
  * これにより、例えば `"qwen"` と入力して 5 件に絞った後、`↓` を連打して 1 件目 → 2 件目 → 3 件目…と入力欄のモデル名を順送り確認できる。
* **入力欄フォーカス時の `Enter` キー**:
  * `on_input_submitted` でその時点で入力欄に表示されている文字列（`value.strip()`）をモデル名として確定する（`dismiss(raw)`）。空文字の場合は何もしない。
* **モデル一覧（`OptionList`）での `Enter` / クリック**:
  * `on_option_list_option_selected` で選択された項目の `model_id` を確定する（`dismiss(model_id)`）。
* **`[適用]` ボタン**:
  * 入力欄に文字列があればその文字列を確定する。入力欄が空の場合は無視（確定しない）。
* **廃止するショートカット**:
  * 一覧更新のキーボードショートカット（`R` キー）は廃止し、`[一覧更新]` ボタンのみとする。
  * 数字キー `1-9` によるモデル選択および `[1]`〜`[9]` 番号プレフィックス表示は廃止する。
* **`Esc` キー**: どのウィジェットにフォーカスがあっても `dismiss(None)` でキャンセルする。

### 5.5 使用中モデルのハイライト・スクロール ＆ バックグラウンド取得
* **ハイライトとスクロール**:
  * 未検索状態で一覧を構築・更新した際、`self.current_model` が表示対象リスト内に存在する場合は `opt_list.highlighted = idx` を設定し、`opt_list.scroll_to_highlight()`（利用可能なら呼び出し）でハイライト位置まで自動スクロールする。
  * `self.current_model` が一覧に含まれない場合は補完せず、取得した一覧のみを表示する（先頭項目 `0` をハイライト）。
* **バックグラウンド取得と取得失敗案内**:
  * `GemioApp.action_select_model()` は **OpenAI 互換・Gemini の両方**で `fetch_callback` と `auto_fetch=(not self.controller.has_cached_models)` を渡す。
  * バックグラウンド取得完了後、返却結果がすべて `is_dynamic=False`（フォールバック）だった場合は「一覧取得失敗（直接入力可）」の案内ステータスを表示する。取得成功時は `self._all_models` を差し替えて現在の検索クエリ `self._filter_query` で再描画し、件数表示を更新する。

### 5.6 `GemioApp`・`GemioCommandProvider`・`HelpModal`・`app.tcss` の変更
* **`src/gemio/tui/app.py`**:
  * `action_select_model()` をモデル選択専用に整理し、`ModelSelectModal`（戻り値 `str | None`）を開く。確定時は `_on_model_selected(model_id: str | None)` で `controller.set_model_and_sync_thinking(model_id)` を呼び出し、必要なら Thinking リセット警告を表示してヘッダー・ウェルカムを更新する。
  * `action_select_thinking()` を新設し、`ThinkingSelectModal`（戻り値 `str | None`）を開く。確定時は `_on_thinking_selected(level: str | None)` で `_apply_thinking_level(level)` を呼び出す。
  * `/thinking`（引数なし）コマンドおよび `StatusHeader` の `#hdr-thinking` クリックの呼び出し先を `action_select_thinking()` へ変更する。
* **`src/gemio/tui/commands_palette.py`**:
  * `for info in app.controller.get_cached_models(): ...` のループ（`Model Switch: <id>` の生成処理）を完全削除する（OpenAI 互換・Gemini 双方）。
  * `Thinking: 思考の深度を設定 (/thinking)` のコールバックを `app.action_select_thinking` に変更する。
  * `Thinking Level: <level>`（即時変更）は現行通り維持する。
* **`src/gemio/tui/screens/__init__.py` / `src/gemio/tui/__init__.py`**:
  * `ThinkingSelectModal` をエクスポートに追加し、廃止した `ModelSelectResult` を削除する。
* **`src/gemio/tui/styles/app.tcss`**:
  * `ThinkingSelectModal` 用のダイアログスタイル（`#thinking-select-dialog` 等）を追加し、`ModelSelectModal` 内の入力欄・ステータス行の余白を整える。
* **`src/gemio/tui/screens/help.py`**:
  * `/model`・`/thinking` の説明を「独立モーダル」の現行仕様に合わせて更新する。

---

## 6. テスト計画

全テストにおいて外部 SDK 非依存方針（`tests/test_architecture_boundaries.py` の AST 境界ガード）を厳守する。

1. **Core 層テスト (`tests/test_core_openai_client.py`)**:
   * `models.list()` 正常取得：`model_id` 昇順ソート、`owned_by` の `description` 反映、重複 ID 排除・空 ID スキップ、`is_dynamic=True`、短タイムアウト指定の検証。
   * 独自拡張フィールドの安全取得：`context_length` / `max_model_len` / `context_window` ➔ `input_token_limit`、`max_output_tokens` / `top_provider.max_completion_tokens` ➔ `output_token_limit` の取得、および不正型・欠損時の無視。
   * キャッシュ動作：未取得時 `get_cached_models() is None`、取得後は再通信せずキャッシュ返却、`force_refresh=True` で再取得、`get_cached_model_info()` からの参照。
   * フォールバック動作：404 / 403 / 500 / タイムアウト / 空配列時に例外を送出せず現在モデル 1 件（`is_dynamic=False`）を返し、失敗をキャッシュしないこと。
2. **App 層テスト (`tests/test_app_controller_and_commands.py`)**:
   * OpenAI プロバイダで未キャッシュ時に `controller.get_cached_models()` が `list_available_models()` を同期呼び出しせずフォールバック 1 件を返すこと。
   * `fetch_available_models()` 呼び出し後に `has_cached_models` が `True` となりキャッシュ一覧が返ること。
3. **TUI 層テスト (`tests/test_tui_modals.py`, `tests/test_tui_app.py`)**:
   * `ModelSelectModal`：初期フォーカスが入力欄であること、リアルタイムファジー絞り込み（OpenAI / Gemini 両方）、未検索時の並び順（Gemini＝新バージョン優先 / OpenAI＝`model_id` 昇順）、入力欄での `↑` / `↓` による候補モデル名反映と再絞り込み抑止、入力欄 `Enter` での現在入力文字列適用（空文字無視）、`Tab` で `OptionList` へ移動して選択、`[一覧更新]` ボタン動作、`R` キーと `1-9` キーがショートカット発火せず入力されること、100 件超時の上限表示と案内文、使用中モデル含有時のハイライト・非含有時の非補完、固定高さ（絞り込み前後で高さ不変）、取得失敗時の案内表示。
   * `ThinkingSelectModal`：Gemini 6 種 / OpenAI 8 種表示、注記表示、左右矢印移動・選択適用・`Esc` キャンセル、`80×24` 画面でのボタン可視性。
   * `GemioApp` 連携：OpenAI プロバイダでも `/model` で `auto_fetch` が動作すること、`/thinking`（引数なし）および `#hdr-thinking` クリックで `ThinkingSelectModal` が開くこと、コマンドパレットに `Model Switch:` 項目が含まれないこと（OpenAI / Gemini 双方）。
4. **AST 境界ガード (`tests/test_architecture_boundaries.py`)**:
   * 全テスト通過（`openai` 依存が `core/openai_client.py` のみであることの継続検証）。

---

## 7. 実装ステップ計画

1. **Stage 1（Core 層 & App 層）**:
   * `src/gemio/core/openai_client.py` の `GET /models` 実装・キャッシュ・独自拡張フィールド取得。
   * `src/gemio/app/controller.py` の `get_cached_models()` 非ブロッキング化。
   * `tests/test_core_openai_client.py`, `tests/test_app_controller_and_commands.py` の追加・更新とテスト実行。
2. **Stage 2（TUI 層モーダル分離 & ファジー検索刷新）**:
   * `src/gemio/tui/screens/thinking.py` の新設、`src/gemio/tui/screens/model.py` の刷新。
   * `src/gemio/tui/app.py`, `commands_palette.py`, `screens/help.py`, `styles/app.tcss`, `__init__.py` の更新。
   * `tests/test_tui_modals.py`, `tests/test_tui_app.py` の更新・追加と全テスト実行。
3. **Stage 3（ドキュメント同期）**:
   * 本設計書 `#027` のステータス更新、[`#023`](./023_openai_compat_mvp/README.md)・[`#025`](./025_thinking_depth_configuration.md) への注記追記、`docs/README.md`・`docs/PROJECT_SUMMARY.md`・`manuals/{01,07,08}_*.md` の同期。

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-12-19 | AI Agent | 設計完了（実装準備中） | 初版作成。OpenAI 互換 `GET /models` 動的取得、モデル／思考深度モーダル分離、`ModelSelectModal` のファジー検索・入力欄主導操作・固定高さ・表示上限・コマンドパレット整理の確定仕様を策定。 |
| 2026-12-20 | AI Agent | 実装済み | Stage 1〜3（Core / App / TUI 実装およびドキュメント同期）完了に伴い、ステータスを `実装済み` へ更新。実装時の確定詳細（`get_model_info(force_refresh=True)` が `list_available_models(force_refresh=True)` で再取得後にキャッシュ値を返す挙動、`ThinkingSelectModal` 初期値のプロバイダ別正規化と不正値時の `auto` 退避）を補足。全 466 テスト通過を確認し、`docs/README.md`・`docs/PROJECT_SUMMARY.md`・`#023` / `#025` 注記・`manuals/{01,07,08}` を同期。 |
