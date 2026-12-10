# #024 プレフィックス固定キー識別子（`--key-name`）＆ 接続先プロファイル設定（`--profile`）設計書

**作成日:** 2026年12月10日  
**最終更新日:** 2026年12月11日  
**ステータス:** 実装完了（現行）  
**対象システム:** `src/gemio/core/{llm_client,client,openai_client,__init__}.py`, `src/gemio/app/{profiles,config,controller,state,__init__}.py`, `src/gemio/cli/main.py`, `src/gemio/tui/widgets/welcome.py`, `src/gemio/project/developer.py`, `tests/`  

### 【要約】
OpenAI 互換サーバーや複数アカウント環境を切り替える際の `OPENAI_API_KEY` / `GEMINI_API_KEY` 書き換えの手間と誤送信リスクを解消するため、**①ライトユーザー向けのプレフィックス固定キー識別子指定（`--key-name` ➔ `GEMIO_API_KEY_<NAME>`）**と、**②ヘビーユーザー向けの接続先プロファイル設定ファイル（`~/.gemio/profiles.toml` ＋ `--profile` / `-p` / `default_profile` / `--list-profiles`）**を併用する統一設計を導入します。平文 API キーの CLI/設定ファイル記載および他用途環境変数の誤参照を構造的に排除しつつ、開発者モード（`--dev`）の自動サニタイズ・機密検査とも一貫して連携します。

---

## 1. 背景・設計判断の経緯（ADR）

### 1.1 現状の課題
* `#023`（OpenAI 互換クライアント MVP）により `--base-url` と `--model` で多様な OpenAI 互換エンドポイントへ接続可能になったが、API キー参照元が `OPENAI_API_KEY` 固定のため、接続先切り替えのたびに環境変数を書き換える必要がある。
* 書き換え忘れによる別サーバーへの公式 API キー誤送信や、シェル履歴への `export OPENAI_API_KEY=...` 残留といった運用リスクがある。
* Gemini プロバイダにおいても、複数アカウント（個人用・業務用等）のキー切り替えに同様の不便がある。

### 1.2 採用した設計方針と代替案の比較経緯
当初は任意の環境変数名を受け取る `--api-key-env` 案を検討したが、セキュリティ境界と日常運用の快適さを再評価した結果、以下の **2 案併用方針** へ改訂・確定した。

| 観点 | 旧案（`--api-key-env` 任意変数名） | **採用案（`--key-name` 固定プレフィックス ＋ `~/.gemio/profiles.toml`）** |
| :--- | :--- | :--- |
| **他環境変数の誤指定耐性** | 任意の環境変数名を指定可能なため、`HOME` や `GITHUB_TOKEN` 等を誤指定する余地が残る | 常に **`GEMIO_API_KEY_`** プレフィックスを強制付与するため、他用途の環境変数を原理的に読み取れない |
| **生キー誤入力耐性** | 英数字のみの生キー（`AIzaSy...` 等）に対する追加ガードが必要 | 許容文字を `^[A-Za-z0-9][A-Za-z0-9_]{0,31}$`（最大 32 文字）に限定し、誤入力を構造的にほぼ完全に排除 |
| **`--dev` サニタイズ** | カスタム変数名リストを `DeveloperProject` へ引き回す必要あり | `SCRUBBED_ENV_PREFIXES = ("GEMIO_API_KEY_",)` の 1 ルールで全カスタムキーを自動保護・コンテナ検出 |
| **ライト〜ヘビー対応** | 毎回 `--base-url` / `--model` / 変数名の 3 つを指定する必要がある | ライト層は `--base-url` + `--key-name` で設定ファイル不要、ヘビー層は `-p <name>` や `default_profile` で 1 コマンド起動 |

---

## 2. 確定仕様

### 2.1 CLI オプション一覧

| オプション | 短縮形 | 引数 | 概要 |
| :--- | :---: | :---: | :--- |
| **`--key-name`** | なし | `NAME` | API キー参照用の識別子。環境変数 `GEMIO_API_KEY_<大文字NAME>` を参照（全プロバイダ共通）。単独指定で暗黙の `openai` 自動切替は行わない。 |
| **`--profile`** | **`-p`** | `NAME` | `~/.gemio/profiles.toml` に定義された接続先プロファイルを読み込んで起動する。 |
| **`--list-profiles`** | なし | *(フラグ)* | `~/.gemio/profiles.toml` に登録されたプロファイル一覧と、対応する `GEMIO_API_KEY_*` の設定有無（値は非表示）を表示して終了する（非 TTY でも実行可）。 |

#### 利用例
```bash
# 1. ライトユーザー: 設定ファイル不要で即座に利用
export GEMIO_API_KEY_OPENROUTER="sk-or-..."
python -m gemio --base-url https://openrouter.ai/api/v1 --key-name openrouter -m anthropic/claude-3.7-sonnet

# 2. ヘビーユーザー: プロファイルでワンコマンド切替
python -m gemio -p openrouter
python -m gemio --profile local-ollama

# 3. プロファイルをベースにモデルやキー識別子を一時上書き
python -m gemio -p openrouter -m openai/gpt-4.1

# 4. 既定プロファイル（default_profile）設定時は引数なしで起動
python -m gemio

# 5. プロファイル一覧と環境変数の設定状況を確認
python -m gemio --list-profiles
```

---

### 2.2 プレフィックス固定キー識別子（`--key-name` / `key_name`）仕様

1. **命名・正規化ルール**:
   * 前後空白を `strip()` した上で検証する。
   * **重複プレフィックス検知**: `upper()` が `GEMIO_API_KEY_` で始まる場合（ユーザーがフル環境変数名を誤入力した場合）は、勝手に変換せず分かりやすくエラー案内する：
     `エラー: --key-name にはプレフィックス 'GEMIO_API_KEY_' を除いた識別子を指定してください（例: openrouter）。`
   * **許容文字・長さ（案 1 確定）**:
     正規表現 `^[A-Za-z0-9][A-Za-z0-9_]{0,31}$`（先頭は英数字、英数字とアンダースコア `_` のみ、最大 32 文字）。ハイフン `-` や記号は不可とし、POSIX 環境変数名と 1 対 1 で対応させる。
   * **大文字正規化 ＆ 環境変数マッピング**:
     * 正規化キー名: `normalized = raw.strip().upper()`（例: `"openrouter"` ➔ `"OPENROUTER"`）
     * 参照先環境変数名: `f"GEMIO_API_KEY_{normalized}"`（例: `"GEMIO_API_KEY_OPENROUTER"`）
   * **非エコーバック**: 形式不正エラー時のメッセージには**入力された生文字列を含めない**（万一の生キー誤入力露出を防止）。

2. **API キー解決の優先順位と Fail-Fast ルール**:

| 優先順位 | 条件 | 解決結果 |
| :---: | :--- | :--- |
| **1** | ライブラリ/テスト呼び出しで `api_key` 引数が明示指定（非空）された場合 | 引数 `api_key` をそのまま使用（既存互換） |
| **2** | `key_name`（CLI `--key-name` またはプロファイルの `key_name`）が指定された場合 | `os.environ.get(f"GEMIO_API_KEY_{KEY}", "").strip()` を参照。<br>**未設定または空の場合は即座に例外（CLI では `AppStartupError`）を送出し、`OPENAI_API_KEY` / `GEMINI_API_KEY` / `"not-needed"` へは一切フォールバックしない。** |
| **3** | `api_key`・`key_name` ともに未指定の場合（現行互換） | OpenAI: `OPENAI_API_KEY` ➔ 未設定時は `"not-needed"`。<br>Gemini: `genai.Client()` 既定（`GEMINI_API_KEY` / `GOOGLE_API_KEY`）。 |

3. **値の非保持**:
   * `AppConfig`、`SessionSnapshot`、`ConnectionProfile`、`GenAIClient`、`OpenAICompatClient` のいずれも、保持するのは **`key_name`（識別子）および導出される環境変数名のみ** とし、API キーの生値自体は設定・状態オブジェクトへ保持しない。

---

### 2.3 接続先プロファイル設定ファイル（`~/.gemio/profiles.toml`）仕様

#### 配置パスとセキュリティ境界
* **配置場所**: ユーザーホーム配下の **`~/.gemio/profiles.toml`** 専用（`Path.home() / ".gemio" / "profiles.toml"`、テスト用に `user_home_dir` / `profiles_path` の DI を許容）。
* **プロジェクト配下（`<project>/.gemio/profiles.toml`）は意図的に非対応**:
  * 悪意あるリポジトリを開いた際に `base_url` を攻撃者サーバーへリダイレクトされ、API キーやソースコードを窃取される脅威を構造的に遮断する。
* **外部依存ゼロ**: Python 3.11+ 標準ライブラリの **`tomllib`** を使用（`pyproject.toml` の `requires-python = ">=3.11"` 準拠）。
* **ファイル安全性ガード**:
  * シンボリックリンク（`is_symlink()`）の場合は拒否（`AppStartupError`）。
  * 通常ファイル以外（ディレクトリ等）またはファイルサイズ上限超過（例: `1 MiB` 超）の場合は拒否。

#### TOML スキーマ定義
```toml
# ~/.gemio/profiles.toml

# 任意: --profile / --provider / --base-url を省略して起動した際に適用する既定プロファイル名
default_profile = "openrouter"

[profiles.openrouter]
provider = "openai"                      # 任意: "gemini" | "openai"（省略時: base_url あり -> "openai", なし -> "gemini"）
base_url = "https://openrouter.ai/api/v1" # 任意: OpenAI 互換 API のベース URL（provider="gemini" 時は指定不可）
model = "anthropic/claude-3.7-sonnet"    # 任意: モデル名（openai で CLI -m も未指定なら必須）
key_name = "openrouter"                  # 任意: GEMIO_API_KEY_OPENROUTER を参照
description = "OpenRouter 経由 Claude"    # 任意: --list-profiles 表示用の短い説明

[profiles.local-ollama]
provider = "openai"
base_url = "http://localhost:11434/v1"
model = "qwen2.5-coder:14b"
description = "ローカル Ollama"

[profiles.gemini-work]
provider = "gemini"
model = "default"
key_name = "gemini_work"                 # -> GEMIO_API_KEY_GEMINI_WORK を参照
description = "業務用 Gemini"
```

#### 厳格なスキーマ ＆ セキュリティ検証
1. **トップレベル許可キー**: `default_profile`（任意・文字列）、`profiles`（任意・テーブル）のみ。未知のトップレベルキーはエラー。
2. **プロファイル名の形式**: `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`（ハイフン・アンダースコア可）。
3. **プロファイル内許可キー**: `provider`, `base_url`, `model`, `key_name`, `description` の 5 項目のみ（すべて文字列型）。
4. **平文シークレット記述の明示拒否**:
   * プロファイル内に `api_key`, `apikey`, `api_token`, `token`, `secret`, `password`, `authorization`（大文字小文字無視）が含まれていた場合は、専用の分かりやすいメッセージで `AppStartupError` を送出する：
     `エラー: profiles.toml のプロファイル '<name>' に平文の認証情報キー（'<key>'）は記載できません。'key_name' と環境変数 'GEMIO_API_KEY_<NAME>' を使用してください。`
5. **未知キー（タイポ）の検知**: 上記以外のキー（例: `base-url`, `models`）も `AppStartupError` で即時通知する。
6. **プロファイル単体の整合性検証**:
   * `provider` 指定時は `"gemini"` / `"openai"` のみ許可。
   * `provider == "gemini"` かつ `base_url` が非空の場合はエラー。
   * `key_name` 指定時は 2.2 節のルールで形式検証（ファイル読込時点では環境変数の未設定チェックは行わず、実際に選択・起動されたプロファイルに対してのみ環境変数の存在検証を行うことで、他プロファイルの環境変数が未設定でも `--list-profiles` や別プロファイル起動を妨げない）。
   * `base_url` 指定時は 2.4 節の URL 安全性検証を適用。
   * `default_profile` 指定時は、`profiles` テーブル内に該当名が存在することを検証する。

---

### 2.4 `base_url` の安全性検証（CLI・プロファイル共通）
`urllib.parse.urlsplit()` を用いて以下を検証する：
1. スキームは `http` または `https` のみ許可（`file://` 等の不正スキームおよびホスト名欠落は拒否）。
2. **`userinfo`（`user:pass@`）を含む URL を拒否**（資格情報露出防止・エラーメッセージに URL 生値を含めない）。
3. **クエリ文字列（`?...`）およびフラグメント（`#...`）を含む URL を拒否**（クエリへの API キー混入・予期せぬパス結合防止）。
4. **非ループバック先への平文 HTTP 警告**: `http://` かつホストがループバック（`localhost`, `127.0.0.1`, `::1`）以外、かつ実 API キーを使用する場合は、`GemioController.startup_warnings` へ警告を追加する（社内閉域プロキシ利用を妨げずに注意喚起する）。

---

### 2.5 プロファイル適用・CLI マージ優先順位ルール

#### プロファイル選択ロジック
1. **`--profile` / `-p` が明示指定された場合**:
   * `~/.gemio/profiles.toml` が存在しない、または指定プロファイルが見つからない場合は `AppStartupError`（登録済みプロファイル一覧があれば併記）。
2. **`--profile` / `-p` が未指定の場合**:
   * CLI で `--provider` または `--base-url` が明示指定されている場合 ➔ **`default_profile` は適用しない**（明示 CLI 指定を優先し、意図しないプロファイル混入を防止）。
   * CLI で `--provider` も `--base-url` も未指定、かつ `~/.gemio/profiles.toml` に `default_profile` が設定されている場合 ➔ **`default_profile` を適用する**（CLI の `-m` や `--key-name` があれば一時上書き）。
   * `~/.gemio/profiles.toml` が存在しない、または `default_profile` 未設定の場合 ➔ 従来通りの既定動作（`gemini` / `DEFAULT_AI_MODEL_NAME`）。

#### 項目別マージ優先順位（4 層）
1. **CLI 明示引数**（`--provider`, `--base-url`, `--model`, `--key-name`）
2. **適用プロファイル値**（`provider`, `base_url`, `model`, `key_name`）
3. **既存環境変数フォールバック**（`OPENAI_BASE_URL`、および `key_name` 未指定時のみ `OPENAI_API_KEY` / `GEMINI_API_KEY`）
4. **組み込みデフォルト値**（`provider="gemini"`, `DEFAULT_AI_MODEL_NAME`）

#### 矛盾する組み合わせのガード
* `base_url` を持つプロファイル（例: `-p openrouter`）に対し、CLI で `--provider gemini` を明示指定した場合は曖昧な無視をせず `AppStartupError` とする。
* 最終的な `provider == "openai"` で、プロファイル・CLI 双方ともに `model` が未指定の場合は従来通り `AppStartupError`（`--model` 必須）とする。

---

### 2.6 `--list-profiles` 出力仕様
* `run_cli()` において **`check_tty_available()` より前に処理**し、非 TTY 環境でも実行可能とする。
* `~/.gemio/profiles.toml` が存在しない場合は、配置先パスと最小サンプルを案内して終了コード `0` で終了。
* 存在し正常読み込みできた場合は、プロファイル名（`default_profile` には `*` または `(default)` 印）、`provider`、`model`、`base_url`、参照先環境変数名と設定有無（`設定済` / `未設定`、※値は絶対表示しない）、`description` を整形出力して終了コード `0` で終了。
* `profiles.toml` に構文エラー・スキーマ違反・平文キー記載等がある場合は stderr へエラー出力して終了コード `1` で終了。

---

### 2.7 TUI（`WelcomeBanner`）および開発者モード（`--dev`）連携

#### `WelcomeBanner` (`src/gemio/tui/widgets/welcome.py`)
指定・適用されている情報のみを表示し、未指定項目は行を省略する（現行表示と 100% 互換）。環境変数の「値」は一切表示しない。

```text
  Profile : openrouter
  Model   : anthropic/claude-3.7-sonnet (openai)
  BaseURL : https://openrouter.ai/api/v1
  KeyEnv  : GEMIO_API_KEY_OPENROUTER
```

#### 開発者モード（`--dev`）サニタイズ・機密検査 (`src/gemio/project/developer.py`)
```python
SCRUBBED_ENV_PREFIXES = (
    "GEMIO_API_KEY_",
)
```
`is_sensitive_env_key(key)` に `any(upper_key.startswith(p) for p in SCRUBBED_ENV_PREFIXES)` を追加するだけで、以下が自動的に適用される：
1. `scrub_environment()` による `docker exec` サブプロセス実行時の除去
2. `_detect_container_sensitive_env_keys()` によるコンテナ内機密環境変数検出・`/sandbox` 赤枠警告

---

## 3. コンポーネント詳細設計

既存の 4 層単方向アーキテクチャ（`cli ➔ tui ➔ app ➔ project ➔ core`）および外部 SDK 局所化境界（`tests/test_architecture_boundaries.py`）を維持する。

### 3.1 Core 層：中立バリデーション ＆ 解決ヘルパー（`src/gemio/core/llm_client.py`）
外部 SDK・UI 非依存の中立モジュール `src/gemio/core/llm_client.py` に以下を追加し、`src/gemio/core/__init__.py` からも再エクスポートする。

* 定数:
  * `GEMIO_API_KEY_PREFIX = "GEMIO_API_KEY_"`
  * `API_KEY_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_]{0,31}$")`
* 関数:
  * `normalize_api_key_name(raw_name: str | None) -> str | None`
    * `None` ➔ `None`。空・空白・`GEMIO_API_KEY_` 重複・パターン不一致は `ValueError`（入力生値はメッセージに含めない）。正常時は大文字正規化文字列を返す。
  * `key_name_to_env_var(key_name: str) -> str`
    * 正規化済み `key_name` から `f"GEMIO_API_KEY_{normalized}"` を返す。
  * `resolve_api_key_by_name(key_name: str) -> str`
    * `env_var = key_name_to_env_var(key_name)` の値を `os.environ.get(env_var, "").strip()` で取得。空なら `ValueError`（フォールバック禁止）。
  * `validate_base_url(raw_url: str | None) -> str | None`
    * `None` ➔ `None`。スキーム（`http`/`https`）、ホスト存在、`userinfo` 禁止、`query`/`fragment` 禁止を検証。不正時は `ValueError`（URL 生値はメッセージに含めない）。
  * `is_loopback_base_url(url: str) -> bool`
    * ホストが `localhost` / `127.0.0.1` / `::1` かを判定（平文 HTTP 警告判定用）。

### 3.2 Core 層：両プロバイダクライアント（`core/openai_client.py`, `core/client.py`）
* **`OpenAICompatClient.__init__`**:
  * `key_name: str | None = None` 引数を追加。
  * `base_url` に対して `validate_base_url()` を適用（`OPENAI_BASE_URL` 由来含む）。
  * 優先順位: 明示 `api_key` > `key_name`（`resolve_api_key_by_name`、フォールバック禁止） > `OPENAI_API_KEY` > `DEFAULT_DUMMY_OPENAI_API_KEY`。
  * 属性 `self.key_name: str | None` およびプロパティ `api_key_env: str | None` を保持（値は非保持）。
* **`GenAIClient.__init__`**:
  * `key_name: str | None = None` 引数を追加。
  * 優先順位: 明示 `api_key` > `key_name`（`resolve_api_key_by_name`、フォールバック禁止） > `genai.Client()` 既定。
  * 属性 `self.key_name: str | None` およびプロパティ `api_key_env: str | None` を保持（値は非保持）。

### 3.3 App 層：プロファイル管理モジュール（`src/gemio/app/profiles.py` 新設）
外部 SDK・UI 非依存の純粋な設定読込・検証モジュールとして新設し、`src/gemio/app/__init__.py` からエクスポートする。

* `PROFILE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")`
* `MAX_PROFILES_FILE_BYTES = 1024 * 1024`（1 MiB）
* `FORBIDDEN_SECRET_FIELDS = frozenset({"api_key", "apikey", "api_token", "token", "secret", "password", "authorization"})`
* `ALLOWED_PROFILE_FIELDS = frozenset({"provider", "base_url", "model", "key_name", "description"})`
* `@dataclass(frozen=True) class ConnectionProfile`:
  * `name: str`
  * `provider: str | None = None`
  * `base_url: str | None = None`
  * `model: str | None = None`
  * `key_name: str | None = None`
  * `description: str = ""`
  * `@property def api_key_env(self) -> str | None`（`key_name` 非空時に `GEMIO_API_KEY_<KEY>` を返す）
  * `@property def effective_provider(self) -> str`（`provider` 明示時はそれ、省略時は `base_url` 非空なら `"openai"`、それ以外は `"gemini"`）
* `@dataclass(frozen=True) class ProfileCatalog`:
  * `source_path: Path`
  * `exists: bool`
  * `default_profile: str | None = None`
  * `profiles: dict[str, ConnectionProfile] = field(default_factory=dict)`
* 公開関数:
  * `get_default_profiles_path(home_dir: str | Path | None = None) -> Path`
  * `load_profile_catalog(home_dir: str | Path | None = None, *, profiles_path: str | Path | None = None) -> ProfileCatalog`（ファイル不在時は `exists=False` の空カタログを返す。構文・スキーマ・セキュリティ違反時は `ProfileConfigError(ValueError)` を送出）
  * `format_profiles_listing(catalog: ProfileCatalog) -> str`（`--list-profiles` 用フォーマット。各 `api_key_env` の設定有無のみ表示し値は絶対に読まない/表示しない）

### 3.4 App 層：設定・コントローラ・状態（`app/{config,controller,state}.py`）
* **`src/gemio/app/config.py`**:
  * `AppConfig` に `profile_name: str | None = None`, `key_name: str | None = None` を追加。
  * `@property def api_key_env(self) -> str | None`: `key_name` が非空なら `key_name_to_env_var(self.key_name)` を返す。
  * `AppConfig.from_namespace(args, *, user_home_dir: str | Path | None = None, profiles_path: str | Path | None = None)`:
    1. プロファイルカタログ読込（`--profile` 指定時、または未指定でファイルが存在する場合）。
    2. 2.5 節のルールに従いプロファイル選択および 4 層マージを実施。
    3. `validate_base_url()` 検証、`normalize_api_key_name()` 検証、`key_name` 指定時の `resolve_api_key_by_name()` Fail-Fast 存在検証（戻り値自体は破棄し保持しない）。
    4. すべての検証エラー（`ProfileConfigError`, `ValueError`）を `AppStartupError` へ変換して送出。
* **`src/gemio/app/controller.py`**:
  * `_init_ai_agents()`:
    * `self._client_factory is not None` の既存テスト用ファクトリ呼び出しシグネチャ互換を維持。
    * `openai`: `OpenAICompatClient(..., base_url=self.config.base_url, key_name=self.config.key_name, ...)`
    * `gemini`: `GenAIClient(..., key_name=self.config.key_name, ...)`
  * 非ループバック平文 HTTP（`self.config.base_url` が `http://` かつ `not is_loopback_base_url(...)` かつ実キー使用）検知時、`self.startup_warnings` へ警告を追加。
  * `get_snapshot()`: `profile_name=self.config.profile_name`, `key_name=self.config.key_name`, `api_key_env=self.config.api_key_env` を設定。
* **`src/gemio/app/state.py`**:
  * `SessionSnapshot` に `profile_name: str | None = None`, `key_name: str | None = None`, `api_key_env: str | None = None` を追加。

### 3.5 CLI / TUI / Project 層
* **`src/gemio/cli/main.py`**:
  * `parse_args()` に `--key-name`, `--profile` / `-p`, `--list-profiles` を追加。
  * `run_cli(argv=None, *, user_home_dir=None)`（テスト容易性のため任意引数）:
    * `args.list_profiles` が `True` なら TTY チェック前に `load_profile_catalog()` ＋ `format_profiles_listing()` を stdout 出力して `return 0`（エラー時は stderr 出力して `return 1`）。
    * `except ValueError` の Gemini API キー案内条件に `not bool(getattr(args, "key_name", None))` 等を追加し誤案内を防止。
* **`src/gemio/tui/widgets/welcome.py`**:
  * `snap.profile_name` がある場合に `Profile : <name>`、`snap.api_key_env` がある場合に `KeyEnv  : <GEMIO_API_KEY_...>` を表示。
* **`src/gemio/project/developer.py`**:
  * `SCRUBBED_ENV_PREFIXES = ("GEMIO_API_KEY_",)` を追加し、`is_sensitive_env_key()` へ前方一致判定を組み込む。

---

## 4. 段階的作業計画（Stage 1 〜 Stage 4）

| Stage | 段階名 | 主な作業内容 | 主な対象ファイル | 完了基準（Exit Criteria） | 状態 |
| :---: | :--- | :--- | :--- | :--- | :---: |
| **Stage 1** | **Core 層キー識別子・URL 検証 ＆ 両クライアント拡張** | ・`core/llm_client.py` に `GEMIO_API_KEY_PREFIX`・正規化/解決・URL 検証ヘルパー追加<br>・`GenAIClient` / `OpenAICompatClient` に `key_name` 対応実装<br>・`project/developer.py` に `SCRUBBED_ENV_PREFIXES` 追加<br>・単体・境界テスト追加 | `src/gemio/core/{llm_client,client,openai_client,__init__}.py`<br>`src/gemio/project/developer.py`<br>`tests/test_core_{client_and_models,openai_client}.py`<br>`tests/test_project_developer.py` | ・`api_key > key_name > 既定`、フォールバック禁止、生キー非エコーバック、`base_url` 検証、`GEMIO_API_KEY_*` 自動サニタイズ＆コンテナ検出が全 PASS | ✅ 完了 |
| **Stage 2** | **プロファイル設定基盤（`app/profiles.py`）実装** | ・`src/gemio/app/profiles.py` 新設（`ConnectionProfile`, `ProfileCatalog`, `load_profile_catalog`, `format_profiles_listing`）<br>・平文キー拒否・未知キー検知・シンボリックリンク拒否・`default_profile` 検証<br>・専用単体テスト `tests/test_app_profiles.py` 新設 | `src/gemio/app/profiles.py` *(新)*<br>`src/gemio/app/__init__.py`<br>`tests/test_app_profiles.py` *(新)* | ・正常読込、不在時ハンドリング、平文 `api_key` 拒否、タイポ検知、一覧出力（値非露出）が全 PASS | ✅ 完了 |
| **Stage 3** | **App / CLI / TUI 結線 ＆ 統合テスト** | ・`AppConfig` のプロファイル選択・4 層マージ・`default_profile` 制御<br>・`GemioController` / `SessionSnapshot` / `cli/main.py`（`--key-name`, `-p/--profile`, `--list-profiles`） / `WelcomeBanner` 結線<br>・CLI / App / TUI テスト追加（実ホーム非依存） | `src/gemio/app/{config,controller,state}.py`<br>`src/gemio/cli/main.py`<br>`src/gemio/tui/widgets/welcome.py`<br>`tests/test_{cli_main,app_controller_and_commands,tui_app}.py` | ・`--key-name`, `-p/--profile`, `default_profile`, CLI 上書き、矛盾エラー、非 TTY `--list-profiles`, `WelcomeBanner` 表示、AST 境界ガードすべて PASS | ✅ 完了 |
| **Stage 4** | **ドキュメント同期 ＆ 仕上げ** | ・本設計書ステータスを `実装完了（現行）` へ更新<br>・`README.md`, `manuals/{01,02,07,09}_*.md`, `docs/{README,PROJECT_SUMMARY}.md`, `CHANGELOG.md` の同期更新 | `docs/design/024_key_name_and_profiles.md`<br>`docs/{README,PROJECT_SUMMARY}.md`<br>`README.md`, `CHANGELOG.md`<br>`manuals/{01,02,07,09}_*.md` | ・実装と全ドキュメントの一致確認<br>・全自動テスト 100% PASS | ✅ 完了 |

---

## 5. テスト検証観点一覧

1. **Core 層・セキュリティ検証** (`test_core_openai_client.py`, `test_core_client_and_models.py`)
   * `key_name="openrouter"` ➔ `GEMIO_API_KEY_OPENROUTER` が参照されること（大文字小文字正規化含む）。
   * `api_key` 直接指定 > `key_name` > 既定環境変数の優先順位が厳密に守られること。
   * **`key_name` 対応環境変数が未設定/空のとき、`OPENAI_API_KEY` / `GEMINI_API_KEY` が設定されていてもフォールバックせず `ValueError` となること**。
   * 形式不正（ハイフン含む、33 文字超、記号含む、空文字、生キー誤入力）で `ValueError` となり、**エラー文字列に不正入力値そのものが含まれないこと**。
   * `GEMIO_API_KEY_` プレフィックス付き誤入力に対し、重複プレフィックス除去の分かりやすい案内が出ること。
   * `validate_base_url`: `file://`、`https://user:pass@host/v1`、`https://host/v1?api_key=xxx` が拒否され、URL 生値がエラー文に露出しないこと。
2. **Project 層サニタイズ検証** (`test_project_developer.py`)
   * `GEMIO_API_KEY_OPENROUTER`, `GEMIO_API_KEY_MY_CORP` 等が `is_sensitive_env_key()` で `True` となり、`scrub_environment()` で除去、`_detect_container_sensitive_env_keys()` で検出されること。
3. **プロファイル設定検証** (`test_app_profiles.py`)
   * `~/.gemio/profiles.toml` 不在時にエラーにならず空カタログを返すこと。
   * 平文 `api_key` / `token` / `secret` 記述時に明示拒否されること。
   * 未知キー、不正プロファイル名、不正 `provider`、`gemini` + `base_url` 混在、存在しない `default_profile`、シンボリックリンクがすべて適切に拒否されること。
   * `format_profiles_listing()` が設定有無のみ出力し、環境変数の「値」を一切出力しないこと。
4. **App / CLI / TUI 結合検証** (`test_cli_main.py`, `test_app_controller_and_commands.py`, `test_tui_app.py`)
   * `-p` / `--profile`、CLI 引数によるプロファイル値の一時上書き、`default_profile` 適用（および `--provider` / `--base-url` 明示時の `default_profile` 非適用）。
   * `--list-profiles` が非 TTY 環境でも終了コード `0` で一覧表示できること。
   * `WelcomeBanner` に `Profile` / `KeyEnv` のみが表示され、API キーの値が一切表示されないこと。
   * 既存の `test_architecture_boundaries.py`（SDK 局所化・4 層単方向依存）が全 PASS すること。

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-12-10 | AI Agent | 設計完了（実装準備中） | 初版作成（`--api-key-env` 任意環境変数名指定案）。 |
| 2026-12-10 | AI Agent | 設計完了（実装準備中） | セキュリティ・UX 再評価に基づき、`--key-name`（`GEMIO_API_KEY_<NAME>` 固定・英数字＋`_` 最大 32 文字）と `~/.gemio/profiles.toml`（`-p/--profile`・`default_profile`・`--list-profiles`）の併用設計へ全面改訂し、ファイル名を `024_key_name_and_profiles.md` へ更新。 |
| 2026-12-11 | AI Agent | 実装完了（現行） | Stage 1〜4 の実装完了（`core/llm_client.py` 中立ヘルパー群、両クライアントの `key_name` 対応、`app/profiles.py`、`AppConfig` 4 層マージ、CLI/TUI 結線、`SCRUBBED_ENV_PREFIXES`）に伴いステータスを `実装完了（現行）` へ更新し、段階的作業計画へ `状態` 列を追加。 |
| 2026-12-11 | AI Agent | 実装完了（現行） | Stage 4 として `docs/README.md`, `docs/PROJECT_SUMMARY.md`, `README.md`, `CHANGELOG.md`, `manuals/{01,02,07,09}_*.md` のドキュメント同期を完了（全 263 テスト PASS）。 |
