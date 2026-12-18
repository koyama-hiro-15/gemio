# #026 推論サンプリングパラメータ設定機能 設計書

**作成日:** 2026年12月16日  
**最終更新日:** 2026年12月17日  
**ステータス:** 実装完了（現行）  
**対象システム:** `src/gemio/core/{llm_types,client,openai_client,agent,context/compactor,__init__}.py`, `src/gemio/__init__.py`, `src/gemio/app/{profiles,config,controller,__init__}.py`, `tests/`  

### 【要約】
Gemini API および OpenAI 互換 API の双方において、7 種の推論サンプリング・生成パラメータ（`temperature`, `top_p`, `top_k`, `max_output_tokens`, `presence_penalty`, `frequency_penalty`, `seed`）を `~/.gemio/profiles.toml` から設定できる機能を追加します。トップレベルのモデル別設定（`[models."<model_id>"]`）とプロファイル別設定（`[profiles.<name>]`）の双方に対応し、起動時および対話中のモデル切替時に自動適用します。未指定時は API へキー自体を送信しない（モデル／サーバー既定委譲）方針へ統一し、CLI・対話コマンド・TUI 表示への拡張は行わない内部適用専用設計とします。`/compact` の要約圧縮リクエストにも同一原則を適用し、サンプリング系 7 項目すべてを未指定（`None`）とします（初期実装で導入した固定定数 `COMPACTION_TEMPERATURE` は後続改訂で廃止）。

---

## 1. 背景と設計判断の経緯（ADR）

### 1.1 現状の課題
* 現行の `ChatAgent._build_generation_config()` では `temperature=0.0` がハードコードされており、他のサンプリングパラメータ（`top_p`, `top_k`, `presence_penalty`, `frequency_penalty`, `seed`, `max_output_tokens`）を設定する手段が存在しない。
* 近年の Thinking / Reasoning モデルやローカル LLM（Ollama / LM Studio / vLLM 等）では、`temperature=0.0` の強制送信が非推奨（または 400 エラー）となったり、モデル固有の推奨サンプリング値（例: `temperature=0.6, top_p=0.95, top_k=20`）の適用が求められたりするケースが増えている。
* 現行の `ContextCompactor.compact()` でも `temperature=0.0` 固定となっており、モデルによっては要約文が不自然になりやすい。

### 1.2 採用した設計方針
1. **標準充実構成 7 パラメータへの絞り込み（`extra_body` ユーザー編集は見送り）**:
   * 対象を `temperature`, `top_p`, `top_k`, `max_output_tokens`, `presence_penalty`, `frequency_penalty`, `seed` の 7 種に限定する。
   * 任意の `extra_body` 辞書編集機能は、予約キー衝突・機密情報混入・プロバイダ非対称性のリスクが大きいため今回のスコープから外し、OpenAI 互換での `top_k` のみ内部的に `extra_body={"top_k": <値>}` 経由で送信する。
2. **「未指定（`None`）＝ API へ送信しない」原則（`#025` と一貫）**:
   * 7 パラメータすべての既定値を `None`（未指定）とし、明示指定されていないパラメータは API リクエスト辞書にキー自体を含めず、モデル／サーバー側の既定動作に委ねる。
   * `ChatAgent._build_generation_config()` の `temperature=0.0` ハードコードを撤廃する。
3. **`profiles.toml` 専用の設定導線（モデル別設定 ＋ プロファイル別上書き）**:
   * 設定導線は `~/.gemio/profiles.toml` のみとし、CLI オプション・対話中スラッシュコマンド・TUI 編集 UI・画面表示追加（`WelcomeBanner` / `StatusHeader` / `--list-profiles` 等）は設けない（内部適用のみ）。
   * トップレベルに `[models."<model_id>"]` を新設してモデル ID ごとの推奨パラメータ組み合わせを定義可能としつつ、`[profiles.<name>]` 側にも同じ 7 パラメータを記述して用途別の個別上書きを行える構造とする。
4. **明示指定時の非フォールバックと要約圧縮の独立性（`#025` と一貫）**:
   * 明示指定したパラメータが接続先モデル・サーバーで非対応（400 エラー等）となった場合、自動フォールバック（除去リトライ）は行わず、エラーとして処理を中断する。
   * `/compact`（`ContextCompactor.compact()`）にはセッションのサンプリング設定を引き継がず、`temperature` を含むサンプリング系 7 項目すべてを未指定（`None`）とする（後続改訂。初期実装では固定定数 `COMPACTION_TEMPERATURE = 0.2` を定義していたが、`temperature` パラメータの指定自体が 400 エラーとなるモデル／プロバイダへの互換性確保のため廃止し、更新履歴参照）。
   * `/clear`（セッションリセット）時は現在のサンプリング設定を維持する。

---

## 2. 確定仕様

### 2.1 対象パラメータ・厳格バリデーション・プロバイダ別マッピング

| パラメータ名 | 許容型 | 許容範囲・制約 | Gemini (`client.py`) | OpenAI 互換 (`openai_client.py`) |
| :--- | :--- | :--- | :--- | :--- |
| **`temperature`** | `int \| float` *(※1)* | `0.0 <= x <= 2.0` (`float` 正規化) | `temperature` | `temperature` |
| **`top_p`** | `int \| float` *(※1)* | `0.0 <= x <= 1.0` (`float` 正規化) | `top_p` | `top_p` |
| **`top_k`** | `int` *(※2)* | `x >= 1` | `top_k` | `extra_body={"top_k": x}` *(※3)* |
| **`max_output_tokens`** | `int` *(※2)* | `x >= 1` | `max_output_tokens` | `max_tokens` *(※4)* |
| **`presence_penalty`** | `int \| float` *(※1)* | `-2.0 <= x <= 2.0` (`float` 正規化) | `presence_penalty` | `presence_penalty` |
| **`frequency_penalty`** | `int \| float` *(※1)* | `-2.0 <= x <= 2.0` (`float` 正規化) | `frequency_penalty` | `frequency_penalty` |
| **`seed`** | `int` *(※2)* | 任意の整数（範囲制限なし） | `seed` | `seed` |

* *(※1)* `bool` は Python で `int` のサブクラスだが**全項目で明示拒否**する。また `math.isfinite()` により `NaN` / `inf` / `-inf` を拒否する。
* *(※2)* `bool` および `float`（例: `20.0`）は拒否し、純粋な `int` のみ許可する。
* *(※3)* `top_k` が `None` のときは `extra_body` キー自体をリクエストへ付与しない。公式 OpenAI API に対して `top_k` を明示指定して 400 エラーが返った場合は、非フォールバック原則に従いそのまま中断する。
* *(※4)* OpenAI 互換サーバー全般で最も互換性が高い現行の `max_tokens` マッピングを維持する。
* 全 7 パラメータ共通で、値が `None` の場合はリクエスト辞書にキー自体を含めない。

---

### 2.2 `profiles.toml` スキーマ拡張仕様

#### A. TOML 記述形式
トップレベルキーとして新たに `models`（テーブル）を許可し、`[profiles.<name>]` にも 7 つのサンプリングパラメータキーを許可する。

```toml
# ~/.gemio/profiles.toml
default_profile = "local-coding"

# トップレベル: モデルIDごとのサンプリングパラメータ定義
# （スラッシュやコロンを含むモデルIDは TOML の規約に従いクォートする）
[models."qwen2.5-coder:14b"]
temperature = 0.6
top_p = 0.95
top_k = 20
max_output_tokens = 8192

[models."gemini-4-neon"]
temperature = 0.2
presence_penalty = 0.0

# プロファイル定義: モデル別設定をベースに、プロファイル側で個別フィールドを上書き可能
[profiles.local-coding]
provider = "openai"
base_url = "http://localhost:11434/v1"
model = "qwen2.5-coder:14b"
description = "ローカルコーディング用（モデル別設定をそのまま使用）"

[profiles.local-creative]
provider = "openai"
base_url = "http://localhost:11434/v1"
model = "qwen2.5-coder:14b"
temperature = 1.0          # モデル別設定の temperature=0.6 を 1.0 で上書き（top_p=0.95, top_k=20 等は継承）
presence_penalty = 0.4
description = "ローカル創作・ブレスト用"
```

#### B. スキーマ検証・セキュリティ制約
`#024` で確立した `profiles.toml` の安全性原則を `[models."..."]` にも同等に適用する。

* **トップレベル許可キー (`ALLOWED_TOP_LEVEL_FIELDS`)**: `default_profile`, `profiles`, `models` の 3 種のみ（未知キー・平文認証情報キーは拒否）。
* **モデル別設定テーブル (`[models."<model_id>"]`)**:
  * `models` 自体はテーブル（`dict`）であること。
  * 各エントリのキー（`<model_id>`）は `strip()` 後が非空で、改行・タブ等の制御文字を含まず、最大 256 文字以内であること（OpenAI 互換の `org/model:tag` 形式を許容するため文字種は英数字限定にしない）。
  * 各エントリの本体はテーブル（`dict`）であり、平文認証情報キー（`FORBIDDEN_SECRET_FIELDS`）および 7 パラメータ以外の未知キーを含まないこと。
  * 各パラメータ値は 2.1 節の型・範囲バリデーションを満たすこと。
* **プロファイルテーブル (`[profiles.<name>]`)**:
  * `ALLOWED_PROFILE_FIELDS` に 7 パラメータを追加（既存 6 キー ＋ サンプリング 7 キー ＝ 計 13 キー）。
  * 各パラメータ値は 2.1 節の型・範囲バリデーションを満たすこと。
* **既存セキュリティ制約の維持**:
  * 読込対象は `~/.gemio/profiles.toml` 専用（プロジェクト配下 `<project>/.gemio/` は読まない）。
  * シンボリックリンク拒否・1 MiB 上限・UTF-8 強制はそのまま維持。

---

### 2.3 マージ優先順位とモデル切替時の解決ルール

#### A. モデル ID 照合ルール
* `[models."<model_id>"]` のキーは前後空白除去した文字列をそのまま保持する。
* 照合はプロバイダ別の正規化済みモデル ID（`resolve_model_name(model, provider=provider)` の結果。Gemini の場合は `models/` 接頭辞除去・エイリアス解決後）との**完全一致**で行う。
  * ※ Gemini 利用時は `[models."gemini-4-neon"]` のように `models/` を除いた正規化 ID で定義する。

#### B. マージ・優先順位ロジック
モデル `M` に対する実効 `SamplingConfig` は以下のルールで決定する。

1. **ベース取得**: `base = catalog.model_sampling.get(M, SamplingConfig())`
2. **プロファイル上書きの判定**:
   * 起動時にプロファイル `P` が適用されており、かつ対象モデル `M` が **起動時の初期解決済みモデル ID（`AppConfig.profile_model_id`）と一致する場合のみ**、`base.merge_with(P.sampling)` によりプロファイル側で指定された非 `None` フィールドを個別に上書きする。
   * 優先順位（起動時・プロファイル適用時）: **`[profiles.<name>]` の指定フィールド > `[models."<M>"]` の指定フィールド > 未指定（`None`）**
3. **プロファイル未適用時（`--provider` / `--base-url` 直接起動、`default_profile` なし時等）**:
   * `profiles.toml` が存在する場合はカタログから `model_sampling`（`[models."..."]`）のみを読み込み、該当モデル `M` の設定を自動適用する。
   * ※ `#024` の仕様通り、`--provider` / `--base-url` 明示指定時に `default_profile` が暗黙適用されることはない（読み込むのは `[models."..."]` のみ）。
   * ※ `profiles.toml` が存在しない場合は空（全 `None`）となる。ファイルが存在するが構文不正・セキュリティ違反の場合は従来通り `AppStartupError` で起動を中断する。
4. **対話中のモデル切替時（`/model`・`ModelSelectModal`）**:
   * 切替先モデル `M_new` に対して上記 1〜2 を再評価し、`ChatAgent.set_sampling(...)` へ即座に反映する。
   * 起動時の初期モデルから別モデルへ切り替えた場合は、旧プロファイル固有の上書きを引きずらず、切替先モデル `M_new` の `[models."<M_new>"]` のみ（未定義なら全 `None`）が適用される。
   * 元の初期モデルへ戻した場合は、再びプロファイル上書きを含む設定が適用される。

---

### 2.4 ライフサイクル・エラー時・要約圧縮の挙動

| シナリオ | 挙動 |
| :--- | :--- |
| **通常対話 (`ChatAgent._build_generation_config`)** | `self.sampling` の 7 フィールドを `GenerationConfig` へそのまま渡す（未指定項目は `None`）。 |
| **API エラー（400 系の非対応パラメータエラー等）** | Gemini / OpenAI 互換ともに自動フォールバック（パラメータ除去リトライ）を行わず、即座にエラー送出 ➔ `ChatAgent` が処理を中断する（直前までに実行済みのツール結果は保持）。 |
| **要約圧縮 (`/compact` / `ContextCompactor.compact`)** | セッションのサンプリング設定を引き継がず、`temperature` を含む **サンプリング系 7 項目すべてを未指定（`None`・キー自体を送信しない）** とする。`include_thoughts=False`・`thinking_level="auto"` 固定。 |
| **セッションリセット (`/clear`)** | 現在のサンプリング設定を維持する。 |
| **表示・CLI・TUI** | CLI 引数・対話コマンド・TUI 編集 UI・画面表示追加（`WelcomeBanner` / `StatusHeader` / `--list-profiles`）はいずれも追加しない。 |

---

## 3. モジュール別詳細設計

### 3.1 `src/gemio/core/llm_types.py`
* 定数 `SAMPLING_PARAM_FIELDS: frozenset[str]` を定義（7 パラメータ名）。
* バリデーション関数 `validate_sampling_values(...)` および不変データクラス `SamplingConfig` を追加：
  ```python
  SAMPLING_PARAM_FIELDS: frozenset[str] = frozenset(
      {
          "temperature",
          "top_p",
          "top_k",
          "max_output_tokens",
          "presence_penalty",
          "frequency_penalty",
          "seed",
      }
  )

  @dataclass(frozen=True)
  class SamplingConfig:
      """プロバイダ中立の推論サンプリング・生成パラメータ設定を表す不変データクラス。"""

      temperature: float | None = None
      top_p: float | None = None
      top_k: int | None = None
      max_output_tokens: int | None = None
      presence_penalty: float | None = None
      frequency_penalty: float | None = None
      seed: int | None = None

      def __post_init__(self) -> None:
          # 型（bool 拒否・NaN/Inf 拒否）および範囲検証と float 正規化を実施
          ...

      @property
      def is_empty(self) -> bool:
          """全フィールドが未指定（None）であれば True を返します。"""
          ...

      def merge_with(self, override: "SamplingConfig | None") -> "SamplingConfig":
          """override 側で非 None のフィールドのみを上書きした新しい SamplingConfig を返します。"""
          ...
  ```
* `GenerationConfig` を拡張：
  * `temperature: float | None = None`（既定値を `0.0` から `None` へ変更）
  * `top_p: float | None = None`
  * `top_k: int | None = None`
  * `max_output_tokens: int | None = None`（既存）
  * `presence_penalty: float | None = None`
  * `frequency_penalty: float | None = None`
  * `seed: int | None = None`
  * `__post_init__` 内で上記 7 フィールドに対しても同一の厳格バリデーションを実行し、ライブラリ直接利用時の不正値も防止する。

### 3.2 `src/gemio/core/client.py` (`GenAIClient`)
* `_to_genai_config()` にて、`None` でない 7 フィールドをそれぞれ `sdk_cfg` の同名キー（`temperature`, `top_p`, `top_k`, `max_output_tokens`, `presence_penalty`, `frequency_penalty`, `seed`）へ設定する。
* `generate()` の既存 400 フォールバックは `thinking_config`（かつ `thinking_level == "auto"` 時のみ）に限定されているため、サンプリングパラメータ起因の 400 エラーでは一切フォールバックせず即座に送出される。

### 3.3 `src/gemio/core/openai_client.py` (`OpenAICompatClient`)
* `_to_openai_kwargs()` にて、`None` でないフィールドを以下へ変換する：
  * `temperature` ➔ `kwargs["temperature"]`
  * `top_p` ➔ `kwargs["top_p"]`
  * `max_output_tokens` ➔ `kwargs["max_tokens"]`
  * `presence_penalty` ➔ `kwargs["presence_penalty"]`
  * `frequency_penalty` ➔ `kwargs["frequency_penalty"]`
  * `seed` ➔ `kwargs["seed"]`
  * `top_k` ➔ `kwargs["extra_body"] = {"top_k": config.top_k}`（`top_k` が `None` なら `extra_body` を設定しない）

### 3.4 `src/gemio/core/agent.py` (`ChatAgent`)
* `__init__` にキーワード専用引数 `sampling: SamplingConfig | None = None` を追加し、`self.sampling: SamplingConfig = sampling if sampling is not None else SamplingConfig()` として保持。
* `set_sampling(self, sampling: SamplingConfig | None) -> None` メソッドを追加。
* `_build_generation_config()` にて `temperature=0.0` ハードコードを撤廃し、`self.sampling` の 7 フィールドを `GenerationConfig` へ引き渡す。

### 3.5 `src/gemio/core/context/compactor.py` (`ContextCompactor`)
* 固定温度用の定数は定義しない（初期実装で定義した `COMPACTION_TEMPERATURE: float = 0.2` は後続改訂で廃止。更新履歴参照）。
* `compact()` の `GenerationConfig` は、`temperature` を含むサンプリング系 7 フィールドすべてを既定値 `None`（未指定）のままとし、API リクエストへキー自体を送信しない（モデル／サーバー側の既定動作に委ねる）。
* `system_instruction=self.compaction_instruction`・`response_mime_type="text/plain"`・`include_thoughts=False`・`thinking_level=DEFAULT_THINKING_LEVEL`（`"auto"`）・`tools=()` の固定設定は従来通り維持し、セッションのサンプリング設定・思考深度設定は引き継がない。

### 3.6 `src/gemio/app/profiles.py`
* `ALLOWED_TOP_LEVEL_FIELDS = frozenset({"default_profile", "profiles", "models"})`
* `ALLOWED_PROFILE_FIELDS = frozenset({"provider", "base_url", "model", "key_name", "thinking", "description"}) | SAMPLING_PARAM_FIELDS`
* `ALLOWED_MODEL_FIELDS = SAMPLING_PARAM_FIELDS`
* `MAX_MODEL_ID_LENGTH = 256`
* `ConnectionProfile` に `sampling: SamplingConfig = field(default_factory=SamplingConfig)` を追加。
* `ProfileCatalog` に `model_sampling: dict[str, SamplingConfig] = field(default_factory=dict)` を追加。
* 共通パーサ `_parse_sampling_fields(body: dict[str, object], context_label: str) -> SamplingConfig` を新設し、`_parse_profile()` と新設 `_parse_model_sampling()` の双方で再利用する（エラーメッセージは `ProfileConfigError` として分かりやすく整形）。
* `format_profiles_listing()` の出力は変更しない。

### 3.7 `src/gemio/app/config.py` (`AppConfig`)
* `AppConfig`（`frozen=True`）に以下の 3 フィールドを追加：
  * `profile_sampling: SamplingConfig = field(default_factory=SamplingConfig)`
  * `profile_model_id: str | None = None`
  * `model_sampling_entries: tuple[tuple[str, SamplingConfig], ...] = ()`
* `AppConfig.from_namespace()` のカタログ読込フローを整理：
  * `catalog = cls._load_catalog(user_home_dir, profiles_path)` を 1 回だけ読み込み、プロファイル選択と `model_sampling_entries` 構築の双方に利用する（`cli_provider` / `cli_base_url` 指定時でも `default_profile` は適用しないが `catalog.model_sampling` は取り込む）。
  * プロファイル適用時は `profile_sampling = selected_profile.sampling`、`profile_model_id = resolved_initial` を設定する。
* `AppConfig.resolve_sampling_for_model(self, model_id: str) -> SamplingConfig` メソッドを追加し、2.3 節のマージルールを一元化する。

### 3.8 `src/gemio/app/controller.py` (`GemioController`)
* `__init__` にて `self.sampling: SamplingConfig = self.config.resolve_sampling_for_model(self.current_model)` を初期化し、`ChatAgent(..., sampling=self.sampling)` へ渡す。
* `set_model_and_sync_thinking()`（およびそのラッパー `set_model()`）にて、モデル切替後に `self.sampling = self.config.resolve_sampling_for_model(resolved)` を再計算し、`self.chat_agent.set_sampling(self.sampling)` を呼び出して同期する。
* `clear_session()`（`/clear`）では `self.sampling` および `self.chat_agent.sampling` を維持する。

### 3.9 公開エクスポート (`core/__init__.py`, `gemio/__init__.py`)
* `SAMPLING_PARAM_FIELDS`, `SamplingConfig` を `gemio.core` および `gemio` の `__all__` に追加する（`COMPACTION_TEMPERATURE` は初期版で一時的に `gemio` / `gemio.core` / `gemio.core.context` へ追加していたが、定数廃止に伴い後続改訂で削除済み。更新履歴参照）。

---

## 4. 実装ステージ計画と検証方針

### Stage 1: Core 層（型・クライアント境界・エージェント・要約圧縮）
1. `src/gemio/core/llm_types.py`: `SAMPLING_PARAM_FIELDS`, `SamplingConfig`, `GenerationConfig` 拡張および厳格バリデーション実装。
2. `src/gemio/core/client.py`: `_to_genai_config()` の 7 パラメータ変換実装。
3. `src/gemio/core/openai_client.py`: `_to_openai_kwargs()` の 7 パラメータ変換（`top_k` は `extra_body` 経由、`max_output_tokens` は `max_tokens`）実装。
4. `src/gemio/core/agent.py`: `sampling` 引数・`set_sampling()` 追加、`temperature=0.0` ハードコード撤廃。
5. `src/gemio/core/context/compactor.py`: 要約圧縮リクエストの固定温度適用（当初計画では `COMPACTION_TEMPERATURE = 0.2` 固定）。後続改訂で定数を廃止し、サンプリング系 7 項目すべてを未指定 `None` へ統一（更新履歴参照）。
6. `src/gemio/core/__init__.py`, `src/gemio/__init__.py`: エクスポート追加。

### Stage 2: App 層（`profiles.toml`・`AppConfig`・`GemioController`）
1. `src/gemio/app/profiles.py`: `[models."<model_id>"]` および `[profiles.<name>]` の 7 パラメータ解析・厳格検証実装。
2. `src/gemio/app/config.py`: `AppConfig` への `profile_sampling` / `profile_model_id` / `model_sampling_entries` 追加、カタログ 1 回読込化、`resolve_sampling_for_model()` 実装。
3. `src/gemio/app/controller.py`: 起動時適用および `set_model_and_sync_thinking()` でのモデル切替時自動同期を実装。

### Stage 3: テスト整備・既存テスト整合・ドキュメント同期
1. **新規・拡充テスト**:
   * `tests/test_core_llm_types.py`: `SamplingConfig` の正常系・境界値・型不正（`bool`/`float`/`NaN`/`Inf`）・範囲外・`merge_with()`・`GenerationConfig` 既定 `None` 検証。
   * `tests/test_core_client_and_models.py`: `GenAIClient._to_genai_config()` の 7 パラメータ送信・未指定時キー非送信・明示指定 400 エラー非フォールバック検証。
   * `tests/test_core_openai_client.py`: `OpenAICompatClient._to_openai_kwargs()` の 7 パラメータ送信・`top_k` の `extra_body` 経由送信・未指定時 `extra_body` 非付与・`max_tokens` 変換検証。
   * `tests/test_core_agent_chat.py` / `tests/test_core_context.py`: `ChatAgent` の既定未指定（`temperature=None`）・`set_sampling()` 反映、`ContextCompactor` のサンプリング系 7 項目すべて未指定（`None`）・セッション設定非波及検証（初期計画では `temperature=0.2` 固定を検証したが、後続改訂で廃止）。
   * `tests/test_app_profiles.py`: `[models."..."]` と `[profiles.<name>]` の読込・厳格バリデーション・平文機密キー/未知キー拒否・`AppConfig` マージ（プロファイル > モデル別 > 未指定）・`--provider`/`--base-url` 指定時の `[models."..."]` 自動適用（かつ `default_profile` 非適用）。
   * `tests/test_app_controller_and_commands.py`: 起動時適用、`/model` 切替時の自動追従（別モデル切替時は旧プロファイル上書き解除、初期モデル復帰時は再適用）、`/clear` 時の維持。
   * `tests/test_architecture_boundaries.py`: AST 境界ガード（SDK 非依存・4 層単方向依存）の全通過確認。
2. **既存テスト確認**:
   * `ChatAgent` の既定 `temperature`（`0.0` ➔ `None`）および `ContextCompactor` の `temperature`（初期実装時 `0.0` ➔ `0.2`、後続改訂で `COMPACTION_TEMPERATURE` を廃止し全項目未指定 `None` へ統一）変更に伴う既存テストのアサーション更新。
3. **ドキュメント同期**:
   * `docs/README.md`, `docs/PROJECT_SUMMARY.md`, `CHANGELOG.md`, `README.md`, `manuals/{01,07,08}_*.md` を実装完了後に更新。

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-12-16 | AI Agent | 設計完了（実装準備中） | 初版作成。7 種のサンプリングパラメータ仕様、`profiles.toml` の `[models."..."]` / `[profiles.<name>]` スキーマ、マージ優先順位、および Stage 1〜3 実装計画を策定。 |
| 2026-12-17 | AI Agent | 実装完了（現行） | Stage 1〜3 実装完了。Core 層（`llm_types` / `client` / `openai_client` / `agent` / `context/compactor`）、App 層（`profiles` / `config` / `controller`）、テスト整備およびドキュメント同期を完了し、全 411 テスト PASS を確認。 |
| 2026-12-17 | AI Agent | 実装完了（現行） | `/compact` 固定温度廃止の改訂：`context/compactor.py` の定数 `COMPACTION_TEMPERATURE = 0.2` およびその公開エクスポート（`gemio` / `gemio.core` / `gemio.core.context` の import・`__all__` エントリ）を削除し、要約圧縮リクエストのサンプリング系 7 項目すべてを未指定（`None`）へ統一。`#026` で確立した「未指定＝API リクエストへキー自体を送信せずモデル／サーバー側の既定動作に委ねる」原則を要約圧縮にも一律適用し、`temperature` パラメータの指定自体が 400 エラーとなるモデル／プロバイダでも `/compact` がエラーなく動作するようにした。`include_thoughts=False` / `thinking_level="auto"` / `tools=()` 固定およびセッション設定非継承は維持。テスト更新（`tests/test_core_context.py` の 7 項目 `None` 検証）および関連ドキュメント同期済み（全 411 テスト PASS）。 |
