# 💎 Gemio

**Docker コンテナ連携と 段階的な Human-in-the-loop を備えた、汎用AIアシスタント＆自律型開発エージェント**（Textual TUI / Pythonライブラリ）

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-Apache_2.0-green.svg)](./LICENSE)
[![Status: Prototype](https://img.shields.io/badge/status-Prototype_(v0.5.0)-orange.svg)](#)

> ⚠️ **【現在のステータス：プロトタイプ版（Prototype）】**  
> 本プロジェクトは現在開発途上の**プロトタイプ版**（v0.5.0）です。\
> 未発覚のバグや動作未検証の機能が含まれている場合があります。\
> 予告なくアーキテクチャやインターフェース、コマンド仕様が変更される場合があります。

---

## 1. Gemioとは（Why Gemio?）

**Gemio** は、Google Gemini API（`google-genai`）および OpenAI 互換 Chat Completions API（公式 OpenAI API / Ollama / LM Studio / vLLM 等、`openai` SDK）に対応した対話型AIアシスタントおよび自律型開発エージェントです。

AIエージェントにファイル操作やプログラムのビルド・テストを任せる際、「**ホストOSの環境を壊されたくない**」「**APIキーや `.env` などの機密情報が漏洩しないか不安**」「**AIが意図しない変更や無限ループで暴走したらどうしよう**」という課題がつきまといます。

Gemioは、「**日常作業は安全性重視の基本モード**」「**コード実行は隔離されたDockerサンドボックス内限定の開発者モード**」という2層アーキテクチャと、多層的なセーフティゲートを組み合わせることで、**安全性と自律的な開発体験の両立**を目指して設計されています。

---

## 2. 主な特徴（Key Features）

### 🛡️ ① 用途に応じた「2層モード設計」
* **基本モード（デフォルト）**:
  * Docker不要で誰でもすぐに利用可能。指定したプロジェクトフォルダ内でのファイル読み書き・検索・Python構文チェック（AST静的解析）のみを行い、AIが独自にシェルコマンドやスクリプトを生成・実行することはありません。
* **開発者モード（`--dev`）**:
  * 隔離されたDockerコンテナ（またはVS Code Dev Container）内でのみシェルコマンドを実行する `run_sandbox_command` ツールが有効化されます。
  * AIは自らの判断でにコマンドやPythonその他のスクリプト文字列を生成・実行します。
  * Python、TypeScript/Node.js、Go、Rust等の「**コード実装 ➔ テスト・Linter実行 ➔ エラー解析 ➔ 自己修復**」を安全なコンテナ内で自律的に回せます。

### 🔒 ② 最高強度のサンドボックス保護と透明性診断（`/sandbox`）
* **完全オフラインコンテナ（`--network none`）対応**:
  * ホストOS側でGemini APIと通信し、コマンド実行のみを `docker exec` でコンテナへ委譲（Host-Orchestrated モード）できるため、**コンテナの外部ネットワークを完全遮断した状態でも動作**します。
* **危険なコンテナ構成の強制ブロック（`SandboxSecurityError`）**:
  * 特権モード（`--privileged`）、Dockerソケット（`docker.sock`）マウント、ホストネットワーク共有（`--network host`）、およびホストルートマウント等のコンテナ脱獄リスクがある構成を自動検知して起動を拒否します。
* **機密情報のハードブロックと環境変数スクラブ**:
  * `.env`、秘密鍵（`*.pem`, `*.key`, `id_rsa*` 等）、クラウド認証情報、および `.git/` 内部へのAIからのアクセスを常時ブロックし、子プロセス実行時には機密環境変数を自動除去（スクラブ）します。
* **コンテナ環境変数・マウント保護状態の可視化診断（`/sandbox`）**:
  * 起動時および `/sandbox` コマンドで、コンテナ内の各種APIキー・機密環境変数の有無（値は読み取らずキー名のみ検査して強い警告で通知）や、ワークスペース内の各ファイルが「🟢 保護・マスク済」「🔵 作業対象 (`rw`)」「⚪ 読取専用 (`ro`)」「🔴 機密露出警告」のどれに該当するかを一覧テーブルで即座に診断できます。
  * ※本機能は稼働中のコンテナに関する情報の提供が目的であり、コンテナの安全性を保障するものではありません。

### 🚦 ③ 3段階の承認モードと暴走防止機構
* **3段階の承認モード**:
  1. **🟢 通常承認モード（デフォルト）**: すべてのファイル変更・削除・コマンド実行を事前に人間が確認（`y/n/a/k`）。
  2. **🟡 エディットモード（`--edit` / `/edit`）**: ファイル作成・編集は自動承認してテンポよく進め、**削除とシェルコマンド実行のみ都度確認**。
  3. **🔴 トラストモード（`--trust` / `/trust`）**: 信頼できる自作プロジェクト向けに、変更とテスト実行をすべて自動承認して高速に自律実行。
* **サーキットブレーカー＆双方向コミュニケーション（`ask_user`）**:
  * 承認拒否（`n`）の直後にAIが相談なく別の変更を強行しようとした場合、**サーキットブレーカー**が作動して作業ループを強制遮断します。
  * AIが持つ「**指示を完遂しなければならない**」というバイアスによって事故が起こるのを緩和するため、AIからの双方向コミュニケーションツール（`ask_user`）を備えています。
  * 仕様の曖昧さや複数の実装方針、コンテナ環境の不備がある場合に、AIが人間に判断を仰ぐ必要があると判断すると `ask_user` ツールで選択肢を提示して人間に判断を仰ぎます。指示を直接入力することも可能です。

### 📚 ④ 作業前提資料管理（`/materials`）とエラー自動回復
* **作業前提資料管理（`/materials`）と入力テキスト診断**:
  * 仕様メモや外部ドキュメントの抜粋等を `/materials` から手動で「作業前提資料」として登録・閲覧・削除できます。登録データは会話履歴本体を肥大化させず毎ターンのプロンプト先頭へ自動注入され、リアルタイムの**入力テキスト診断**により機密情報の誤ペーストブロックや不可視文字の無害化を行えます（※Gemio本体にWeb検索機能は搭載されていません）。
* **サーバーエラー自動回復とトークン管理**:
  * Gemini APIの混雑（503）やレート制限（429）発生時は指数バックオフで自動リトライし、万一中断してもツール実行結果と対話ロールの整合性を維持します。
  * `/tokens` によるコンテキスト量・累積トークン消費量の可視化と、`/clear` による即時セッションリセットに対応しています。

### 🧩 ⑤ 柔軟な外部拡張基盤（Skills & Tools）とガバナンス保護
* **グローバル＆プロジェクト単位の拡張**:
  * プロジェクト固有の拡張（`.gemio/{skills,tools}/`）だけでなく、全プロジェクト共通のユーザー領域（`~/.gemio/{skills,tools}/`）への拡張配置に対応しています。
* **多層ガバナンスと TOFU 信頼検証 (`/tools`)**:
  * プロジェクト配下の拡張ツール（`.gemio/tools/*.py`）にはコード読み込み前の **TOFU 信頼確認モーダル** を強制し、オンデマンドのマスクAPIキー管理（メモリ保持のみ）、実行回数クォータ制御、および `/tools` 管理モーダルを備えています。
  * コア非依存の外部拡張リファレンスとして、標準ライブラリのみで動作する Tavily Web検索・ページ本文抽出ツール（[`examples/tools/tavily_search.py`](./examples/tools/README.md)）を同梱しています。

---

## 3. クイックスタート（Quick Start）

### 3.1 動作要件
* **Python**: 3.11 以上（3.11 / 3.12 / 3.13）
* **対応OS**: Windows 10 (22H2以降) / 11、macOS、Linux、WSL2
* **ターミナル**: モダンな ANSI / 仮想ターミナル対応エミュレータ（推奨画面サイズ: `80列 × 24行` 以上）
  * Windows: Windows Terminal（推奨）、VS Code / Cursor 統合ターミナル等（※旧 `conhost.exe` 単体は非サポート）
  * macOS / Linux: Terminal.app、iTerm2、Ghostty、WezTerm、VS Code Remote / Dev Containers、対話型 SSH (`docker exec -it` 含む)
* **APIキー / LLM接続先**:
  * **Gemini（既定）**: Google AI Studio 等で取得した Gemini API キー（環境変数 `GEMINI_API_KEY`）
  * **OpenAI / OpenAI 互換サーバー（`--provider openai` / `--base-url`）**: 環境変数 `OPENAI_API_KEY`（ローカル互換サーバー利用時は未設定でも起動可）および `--model` 指定
  * **複数接続先・複数アカウントの切り替え**: `--key-name <NAME>`（環境変数 `GEMIO_API_KEY_<大文字NAME>` を参照）または `~/.gemio/profiles.toml` ＋ `-p` / `--profile <NAME>` を利用できます（詳細は [3.5 複数接続先・複数アカウントの切り替え](#35-複数接続先複数アカウントの切り替え) を参照）
* **Docker**: Docker Desktop または Docker Engine（※ `--dev` 開発者モードを使用する場合のみ）

### 3.2 インストール
Gemioはプロトタイプ版のため、仮想環境にインストールすることを推奨します。

```bash
# 1. リポジトリのクローン
git clone https://github.com/koyama-hiro-15/gemio.git
cd gemio

# 2. 仮想環境の作成と有効化
python -m venv .venv
# macOS / Linux / WSL2:
source .venv/bin/activate
# Windows (PowerShell): .venv\Scripts\Activate.ps1

# 3. 依存パッケージと gemio のインストール（pyproject.toml から導入）
pip install --upgrade pip
pip install -e .
# 開発・テスト用依存（pytest / pytest-asyncio / pytest-xdist）も導入する場合:
# pip install -e ".[dev]"
```

### 3.3 APIキーの設定（システム環境変数）
Gemioはワークスペース内への平文 `.env` 配置による漏洩事故を防ぐため、**ホストOSのシステム環境変数 `GEMINI_API_KEY`** からAPIキーを読み込みます。

**Windows (PowerShell):**
```powershell
$env:GEMINI_API_KEY="あなたのAPIキー"
```

**macOS / Linux / WSL2 (bash / zsh):**
```bash
export GEMINI_API_KEY="あなたのAPIキー"
# OpenAI API を使う場合:
# export OPENAI_API_KEY="あなたのAPIキー"
```

### 3.4 起動方法

#### パターン1：基本モードで起動する（Docker不要・一般作業向け）
事前に仮想環境を有効化した上で、以下のコマンドで起動します。
```bash
# カレントディレクトリを作業対象として起動（既定: Gemini）
python -m gemio
# （または `gemio` コマンド）

# 対象のプロジェクトフォルダを指定して起動
python -m gemio /path/to/your_project

# 公式 OpenAI API を使用して起動（--model 指定必須）
python -m gemio --provider openai -m gpt-4o

# ローカルの OpenAI 互換サーバー（Ollama / LM Studio / vLLM 等）へ接続
# ※ --base-url 指定時は --provider openai が自動選択され、OPENAI_API_KEY 未設定でも動作します
python -m gemio --base-url http://localhost:11434/v1 -m qwen2.5-coder:14b

# 接続先ごとの API キーを環境変数で切り替える（--key-name ➔ GEMIO_API_KEY_<大文字NAME>）
export GEMIO_API_KEY_OPENROUTER="sk-or-..."
python -m gemio --base-url https://openrouter.ai/api/v1 --key-name openrouter -m anthropic/claude-3.7-sonnet

# プロファイル（~/.gemio/profiles.toml）で接続先をワンコマンド切替
python -m gemio -p openrouter
python -m gemio --list-profiles

# 思考の深度（Thinking Depth）を指定して起動（auto / minimal / low / medium / high / xhigh）
python -m gemio --thinking high
# OpenAI 互換のみ none / max も指定可（Gemini では起動エラーになります）
python -m gemio --provider openai -m gpt-4o --thinking none
```

> **💡 思考の深度（`--thinking`）**: AI の推論深度をプリセットで指定できます。既定値は `auto`（モデル／サーバー既定）で、`auto` 以外を明示指定した場合は非対応モデルで API エラーが返ると**自動フォールバックせず処理を中断**します。Gemini は `none` / `max` 非対応（`auto`, `minimal`, `low`, `medium`, `high`, `xhigh` の 6 種）、OpenAI 互換は全 8 種が指定可能です。対話中は `/thinking`（`/think`）でいつでも変更できます。

#### パターン2：開発者モードで起動する（Dockerサンドボックス連携）
本リポジトリには、セーフティゲートと4分類保護基準（設定ファイルの `:ro` 保護、`.venv` 隔離、`--network none` 等）を満たす `Dockerfile` と `compose.yaml` が同梱されています。

```bash
# 1. サンドボックス用Dockerコンテナをバックグラウンド起動
docker compose up -d

# 2. 開発者モードで接続して起動（コンテナは自動検出されます）
python -m gemio . --dev

# ファイル編集のみ自動承認にする場合（エディットモード）
python -m gemio . --dev --edit

# 作業終了時のコンテナ停止
docker compose down
```

### 3.5 複数接続先・複数アカウントの切り替え
接続先やアカウントごとに API キーを使い分けたい場合は、**①ライトユーザー向けの `--key-name`** と **②ヘビーユーザー向けの接続先プロファイル（`~/.gemio/profiles.toml`）** の 2 通りから選べます。いずれも **平文 API キーを CLI 引数や設定ファイルへ書かず**、環境変数からのみ参照する安全設計です。

#### ① クイック切替：`--key-name <NAME>`（設定ファイル不要）
`--key-name` に識別子を渡すと、Gemio は **`GEMIO_API_KEY_<大文字NAME>`** という固定プレフィックスの環境変数を参照します（Gemini / OpenAI 互換の全プロバイダ共通）。

```bash
# macOS / Linux / WSL2 (bash / zsh)
export GEMIO_API_KEY_OPENROUTER="sk-or-..."
export GEMIO_API_KEY_GEMINI_WORK="AIza..."

# Windows (PowerShell)
$env:GEMIO_API_KEY_OPENROUTER="sk-or-..."
$env:GEMIO_API_KEY_GEMINI_WORK="AIza..."

# 利用例（識別子は大文字小文字を問いません: openrouter ➔ GEMIO_API_KEY_OPENROUTER）
python -m gemio --base-url https://openrouter.ai/api/v1 --key-name openrouter -m anthropic/claude-3.7-sonnet
python -m gemio --key-name gemini_work
```

* 識別子の許容形式は **先頭英数字・英数字と `_` のみ・最大 32 文字**です（ハイフン等は不可）。
* 指定した環境変数が未設定・空の場合は **即座にエラー終了（Fail-Fast）** し、`OPENAI_API_KEY` / `GEMINI_API_KEY` 等の既定環境変数へは**一切フォールバックしません**（別サーバーへのキー誤送信を防ぐため）。

#### ② プロファイル管理：`~/.gemio/profiles.toml` ＋ `-p` / `--profile <NAME>`
接続先（`provider` / `base_url` / `model` / `key_name`）をまとめて登録しておくと、`-p <NAME>` だけで起動できます。設定ファイルは **ユーザーホーム配下の `~/.gemio/profiles.toml` 専用**です（プロジェクト配下の `.gemio/` は読みません）。

```toml
# ~/.gemio/profiles.toml
default_profile = "openrouter"          # 引数なし起動時に適用する既定プロファイル

[profiles.openrouter]
provider = "openai"
base_url = "https://openrouter.ai/api/v1"
model = "anthropic/claude-3.7-sonnet"
key_name = "openrouter"                 # -> 環境変数 GEMIO_API_KEY_OPENROUTER を参照
thinking = "high"                       # 任意: 思考の深度（auto/none/minimal/low/medium/high/xhigh/max）
description = "OpenRouter 経由 Claude"

[profiles.local-ollama]
provider = "openai"
base_url = "http://localhost:11434/v1"
model = "qwen2.5-coder:14b"
thinking = "auto"                       # 任意: 省略時は auto
description = "ローカル Ollama"
```

```bash
python -m gemio -p openrouter          # プロファイルで起動
python -m gemio --profile local-ollama # 長い形式でも同じ
python -m gemio -p openrouter -m openai/gpt-4.1  # モデルだけ一時上書き
python -m gemio                        # default_profile が適用される
python -m gemio --list-profiles        # 一覧とキー設定有無（値は非表示）を確認
```

* **平文の `api_key` は記載できません**（`api_key` / `token` / `secret` 等のキーは明示的に拒否されます）。必ず `key_name` で環境変数を参照してください。
* `--provider` または `--base-url` を明示指定した場合は、`default_profile` は自動適用されません（明示指定を優先）。
* `--list-profiles` は TUI を起動せず、非 TTY 環境（CI やパイプ実行）でも一覧を表示できます。
* **`thinking` キー**（任意）でプロファイルごとの思考深度を登録できます。優先順位は **CLI `--thinking` > プロファイル `thinking` > 既定値 `auto`** です。Gemini プロファイルでは `none` / `max` を指定できません（設定ファイル読込時にエラーとなります）。`--list-profiles` の詳細行には `thinking=<level>` が表示されます。
* **推論サンプリングパラメータ**（任意）: トップレベルの `[models."<model_id>"]`（モデル別）および `[profiles.<name>]`（プロファイル別上書き）で 7 項目（`temperature`, `top_p`, `top_k`, `max_output_tokens`, `presence_penalty`, `frequency_penalty`, `seed`）を設定できます。優先順位は **プロファイル > モデル別 > 未指定** で、未指定項目は API へ送信されません。`/compact` はサンプリング設定を一切引き継がず全項目未指定（`temperature` 等非対応モデルでもエラーなし）で動作し、`/clear` 後も設定は維持されます。

👉 詳しい設定例・`WelcomeBanner` の `Profile` / `KeyEnv` 表示仕様・トラブルシューティングは **[`manuals/01_USER_MANUAL.md`](./manuals/01_USER_MANUAL.md)** を参照してください。

---

## 4. 基本操作とスラッシュコマンド（Textual TUI）

### キーボード操作（複数行入力・独立ログスクロール対応）
| 操作 | キー操作 | 説明 |
| :--- | :--- | :--- |
| **プロンプト送信** | **`Ctrl+J`** | 入力欄のプロンプトまたはスラッシュコマンドを送信します |
| **改行** | `Enter` | 入力欄内で新しい行へ改行します |
| **入力欄全クリア** | **`F7` ➔ `Backspace`** | 全テキストを選択して消去します（`Ctrl+Z` / `Ctrl+Y` で Undo / Redo 可能） |
| **ログスクロール** | `PageUp` / `PageDown` | 入力欄にフォーカスしたまま過去の対話タイムラインをスクロールします |
| **ターン中断** | **`Esc`** *(AI実行中)* | **アプリを終了せず**、実行中のターンと子プロセスのみを停止して入力待ちへ戻ります |
| **コマンドパレット** | **`Ctrl+P`** | 全コマンド・モデル切替・設定変更を検索して実行します |
| **クイック機能** | `F1`: ヘルプ / `F2`: モデル / `F3`: 承認切替 / `F4`: 入力欄 | ワンキーで主要モーダル表示・承認切替・入力欄フォーカス移動を実行します |
| **テキストコピー** | 各カードの `[Copy]` ボタン / `/cp` | 入力やAI回答をクリップボードへコピーします（OSC 52対応） |
| **終了** | **`Ctrl+Q`** | Gemio TUI を安全に終了します |

### 主なスラッシュコマンド
| コマンド | 説明 |
| :--- | :--- |
| `/help` (`/h`) | キー操作・コマンド一覧・安全仕様のタブ切り替え式ヘルプモーダルを表示 |
| `/model [名前]` | 使用するモデルを選択モーダルまたは直接指定で切り替え（例: `/model`, `/model lite`）。モーダル内で思考の深度も同時に設定できます |
| `/thinking [深度]` (`/think`) | 思考の深度（Thinking Depth）を設定。引数なしで選択モーダルを思考深度セレクタにフォーカスした状態で表示（例: `/thinking high`, `/think auto`） |
| `/tools` (`/tool`) | 登録済みツールセットの有効/無効切替・APIキー設定・回数上限の管理モーダルを表示 |
| `/materials` (`/mat`) | 作業前提資料の一覧閲覧・手動追加・削除・クリアを行う管理モーダルを表示 |
| `/edit [on\|off]` | **エディットモード**（作成・編集は自動承認、削除・コマンドは都度確認）の切り替え |
| `/trust [on\|off]` | **トラストモード**（事前同意の上で変更・コマンド実行を自動承認）の切り替え |
| `/sandbox` (`/status`) | Dockerサンドボックス設定とファイル保護状態（`ro`/`rw`/マスク）を一覧表モーダルで診断 |
| `/tokens` (`/usage`) | 現在のコンテキスト健全性と累積トークン消費量の内訳表モーダルを表示 |
| `/copy` (`/cp`) | 直近のAI回答テキストをクリップボードへコピー |
| `/compact [残す数]` | 古い対話ターン群を構造化要約へ圧縮してコンテキストをスリム化 |
| `/rewind [ターン数]` (`/undo`) | 直近の対話ターンを指定数だけ巻き戻してタイムラインから除去 |
| `/clear` (`/reset`) | 会話履歴とトークン統計をリセットして新規セッションを開始（全消去: `/clear --all`） |
| `/exit` (`exit`, `quit`) | Gemioを終了 |

---

## 5. 📚 マニュアル・ドキュメント（Documentation）

[`manuals/`](./manuals/) フォルダに、**エンドユーザー向け（`01` 〜 `06`）**と**コントリビューター向け（`07` 〜 `09`）**の順番でマニュアルを整理しています。目的に応じてお読みください。

* 🆕 **[リリース変更履歴 (`CHANGELOG.md`)](./CHANGELOG.md)** — リポジトリ公開（`v0.1.0`）以降の各バージョンごとの新機能・変更点
* 📋 **[マニュアル一覧・読書ロードマップ (`manuals/README.md`)](./manuals/README.md)**
  * **【エンドユーザー向けマニュアル】**
    1. 📘 **[01_USER_MANUAL.md](./manuals/01_USER_MANUAL.md)** — ユーザーズマニュアル（導入、基本操作、全機能の使い方）
    2. 🛠️ **[02_DEVELOPER_MODE_MANUAL.md](./manuals/02_DEVELOPER_MODE_MANUAL.md)** — 開発者モード（`--dev`）詳細マニュアル（2つの起動方式とセーフティゲート）
    3. 🐳 **[03_DOCKER_CONTAINER_MANUAL.md](./manuals/03_DOCKER_CONTAINER_MANUAL.md)** — Dockerサンドボックスコンテナ作成マニュアル（Python / Node.js / Go / Rust 対応）
    4. 🛡️ **[04_SANDBOX_PROTECTION_GUIDELINE.md](./manuals/04_SANDBOX_PROTECTION_GUIDELINE.md)** — AI編集範囲・サンドボックス保護ガイドライン（4分類の仕分け基準）
    5. 💡 **[05_DEVELOPMENT_QA.md](./manuals/05_DEVELOPMENT_QA.md)** — 実践開発 Q&A（「こういう時はどうする？」の逆引き解決ガイド）
    6. 🧩 **[06_SKILLS_AND_TOOLS_MANUAL.md](./manuals/06_SKILLS_AND_TOOLS_MANUAL.md)** — Skills & カスタムツール拡張マニュアル（`.gemio/`・`--dynamic-tools`）
  * **【コントリビューター向けリファレンス & ガイド】**
    7. 🏗️ **[07_ARCHITECTURE_REFERENCE.md](./manuals/07_ARCHITECTURE_REFERENCE.md)** — アーキテクチャ & 内部仕様リファレンス（全体構造・全モジュール仕様・公開API）
    8. 🛠️ **[08_CONTRIBUTING_GUIDE.md](./manuals/08_CONTRIBUTING_GUIDE.md)** — コントリビューション & 拡張開発ガイド（機能追加レシピ・単体テスト・運用規約）
    9. 📝 **[09_MANUAL_TEST_GUIDELINE.md](./manuals/09_MANUAL_TEST_GUIDELINE.md)** — 手動テストガイドライン（`git worktree` を使った安全な検証手順）

### 拡張ツールリファレンス（[`examples/tools/`](./examples/tools/)）
* 🧩 **[`examples/tools/README.md`](./examples/tools/README.md)**: コア非依存の外部拡張ツール導入ガイド（Tavily Web検索・本文抽出ツール `tavily_search.py` 等）

### 内部設計書・アーキテクチャ資料（[`docs/`](./docs/)）
* 🗂️ **[`docs/README.md`](./docs/README.md)**: 設計書・技術ドキュメント一覧インデックス（ステータス・レイヤー別逆引き）
* **[`docs/design/`](./docs/design/)**: 各機能・リファクタリングの設計書（`001_`〜`025_` 連番管理）
* **[`docs/tech_docs/`](./docs/tech_docs/)**: 技術調査資料・セキュリティ責任分界点マトリクス
* **[`docs/PROJECT_SUMMARY.md`](./docs/PROJECT_SUMMARY.md)**: プロジェクト改修作業の要約・開発履歴サマリー

---

## 6. 🧪 単体テストの実行（Testing）

```bash
# 全テストを実行（単一プロセス）
pytest

# マルチコア並列実行で高速化（pytest-xdist 導入環境）
pytest -n auto

# 開発中の高速確認：TUI 以外のテストのみ実行
pytest -m "not tui"

# TUI テストのみ並列実行
pytest -m tui -n auto
```

---

## 7. 🤝 開発状況・コントリビューション・運営方針

### プロトタイプ版の公開とフィードバックの歓迎
Gemioは2026年11月16日に**プロトタイプ版**（初版 `v0.1.0`、現在 `v0.5.0`）としてオープンソース公開しました。より堅牢で実用的なエージェントへと育てていくため、セキュリティやAIエージェント設計に関心のあるエンジニアの方からの**コードレビュー、ご自身のAPIキー（BYOK）を用いたテスト・動作確認、バグ報告**を歓迎いたします。

### 運営スタンスに関するお願い（免責事項）
* 本プロジェクトは個人主導で開発しており、**個人のペースで無理なく開発・メンテナンスを行う方針**をとっています。
* そのため、いただいたすべてのIssue、Pull Request、機能要望や質問に対して、即座に回答・対応できるとは限りません。あらかじめご了承いただけますようお願いいたします。

---

## 8. ☕ プロジェクトへの支援（Support）※準備中

Gemioの継続的な開発および動作検証には、LLMのAPI利用料（トークン費用）がかかります。プロジェクトの中立的かつ持続的な開発を支えるためのスポンサーシップ・支援窓口については、準備が整い次第、本セクションにてご案内いたします。

---

## 9. 📄 ライセンス・クレジット（License & Credits）

本プロジェクトは **[Apache License 2.0](./LICENSE)** のもとで公開されています。

ソフトウェアは「現状有姿（AS IS）」で提供され、明示または黙示を問わずいかなる保証も伴いません。本ソフトウェアの使用によって生じたいかなる損害についても、作者およびコントリビューターは一切の責任を負いません。利用にあたっては、必ずバックアップやGitによるバージョン管理を行った上でご自身の責任においてご使用ください。

### 使用ライブラリ・クレジット（Third-Party Libraries）
Gemio の開発および実行にあたって、以下の優れたオープンソースライブラリを利用しています。各ライブラリの著作権およびライセンスは、それぞれの開発元・コントリビューターに帰属します。

#### ランタイム依存ライブラリ（`pyproject.toml`）
| ライブラリ | 用途 | 開発元 / 著作権者 | ライセンス | リンク |
| :--- | :--- | :--- | :--- | :--- |
| **`google-genai`** | Google Gemini API Python SDK | Google LLC | Apache License 2.0 | [googleapis/python-genai](https://github.com/googleapis/python-genai) |
| **`openai`** | OpenAI / OpenAI 互換 API Python SDK | OpenAI | Apache License 2.0 | [openai/openai-python](https://github.com/openai/openai-python) |
| **`textual`** | フルスクリーン TUI フレームワーク | Will McGugan (Textualize) | MIT License | [Textualize/textual](https://github.com/Textualize/textual) |
| **`rich`** | ターミナル整形・Markdown 描画 | Will McGugan (Textualize) | MIT License | [Textualize/rich](https://github.com/Textualize/rich) |

#### 開発・テスト依存ライブラリ（`dev`）
| ライブラリ | 用途 | 開発元 / 著作権者 | ライセンス | リンク |
| :--- | :--- | :--- | :--- | :--- |
| **`pytest`** | 単体テストフレームワーク | Holger Krekel and others (`pytest-dev`) | MIT License | [pytest-dev/pytest](https://github.com/pytest-dev/pytest) |
| **`pytest-asyncio`** | 非同期テスト実行サポート | Tin Tvrtković (`pytest-dev`) | Apache License 2.0 | [pytest-dev/pytest-asyncio](https://github.com/pytest-dev/pytest-asyncio) |
| **`pytest-xdist`** | テストのマルチコア並列実行 | Holger Krekel and others (`pytest-dev`) | MIT License | [pytest-dev/pytest-xdist](https://github.com/pytest-dev/pytest-xdist) |
