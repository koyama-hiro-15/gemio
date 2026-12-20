# 📝 手動テスト（マニュアルテスト）ガイドライン

**作成日:** 2026年10月28日  
**最終更新日:** 2026年12月20日  
**ステータス:** 運用中  
**対象システム:** Gemio 全般 (`src/gemio/app/`, `src/gemio/tui/`, `src/gemio/cli/`, `src/gemio/core/`, `src/gemio/project/`)  

### 【要約】
自動テスト（`pytest`）ではカバーできない実機体験（AI対話エージェント、対話型CLIキー操作、3段階承認・サーキットブレーカー・`ask_user` 双方向対話、作業前提資料管理、Dockerサンドボックス連携、Skills拡張など）について、品質を担保するために人間が手動で行うテスト（マニュアルテスト）のガイドラインおよび `git worktree` を活用した安全な検証手順書です。今後の動作確認や改修時のチェックリストとしてご活用ください。

---

## 1. テスト前の準備
手動テストを行う前に、必ず環境とテスト用プロジェクトの状態を確認してください。
- **環境確認**:
  - 仮想環境が有効化されていること。
  - Gemini 検証時はホストOSの環境変数 `GEMINI_API_KEY` にAPIキーが正しく設定されていること。
  - OpenAI / OpenAI 互換サーバー検証時は公式 API 用に `OPENAI_API_KEY`（ローカル互換サーバーの場合は任意・`--base-url` 指定可）および `--model` を準備すること。
  - 接続先切替（`#024`）検証時は、ダミー値でよいので `GEMIO_API_KEY_<NAME>` 形式の環境変数（例: `GEMIO_API_KEY_OPENROUTER`）およびテスト用ホームディレクトリ配下の `~/.gemio/profiles.toml` を準備すること（実ホームを汚さないよう、可能なら一時ディレクトリを `HOME` 等で差し替えるか、検証後に削除すること）。
  - （開発者モード `--dev` を検証する場合）Docker Desktop / Engine が起動していること。
- **テスト用サンドボックスの用意**:
  - 実作業用のプロジェクトや本番環境を汚さないよう、適当な空のディレクトリ（例: `test_sandbox/`）を用意するか、一時的なテスト用プロジェクトを作成してください。

---

## 2. ワークツリーを使った安全なテスト手順

手動テスト（特にCLIのファイル作成・削除ツールや承認フロー）では、作業ディレクトリ内に一時ファイルが作成されたり、ファイルが実際に変更・削除されたりします。
`git worktree` を使うことで、**メインの作業ツリーや未コミットの変更を汚さずに完全な隔離環境でテスト・修正を行い、成果だけを元のブランチに安全に取り込む**ことができます。

### Step 1: テスト用コミットの作成（作業状態の保存）
手動テストを始める前に、現在の作業ブランチ（例: `main` や `feature/xxx`）の状態をコミットしてキリの良い状態にしておきます。
```bash
# 変更内容を確認
git status

# 現在の作業をコミットして保存（WIPコミットでも可）
git add .
git commit -m "test: 手動テスト実施前の作業状態を保存"
```

### Step 2: テスト用ワークツリーの作成と移動
プロジェクトルートから、1つ上の階層に新しいブランチとワークツリーを作成し、そちらへ移動します。
```bash
# 新規ブランチ（例: test/manual-check）を作成して別ディレクトリに展開
git worktree add ../manual-test-env -b test/manual-check

# 作成したテスト用ワークツリーへ移動
cd ../manual-test-env
```
> **Note**: 必要に応じて、仮想環境の有効化や環境変数 `GEMINI_API_KEY` の確認を行ってください。

### Step 3: 手動テストの実施と修正・コミット
隔離されたワークツリー側で、次節のテストケースを実施します。
不具合が見つかった場合はその場で修正し、コミットします。
```bash
# CLIの起動・手動テストを実施（通常モード）
python -m gemio

# 開発者モード (--dev) をワークツリー内で検証する場合
# ※ワークツリーの .git ファイル（ホスト側フルパス記載）を /dev/null でマスクするため compose.worktree.yaml を併用
docker compose -f compose.yaml -f compose.worktree.yaml up -d
python -m gemio . --dev

# 不具合を修正した場合、コミットを記録
git add .
git commit -m "fix: 手動テストで発見された〇〇の不具合を修正"
```
> **Note**: ワークツリー側で Docker コンテナを起動した場合は、Step 5 でワークツリーを削除する前に必ず `docker compose -f compose.yaml -f compose.worktree.yaml down` でコンテナを停止・削除してください（詳細は [`03_DOCKER_CONTAINER_MANUAL.md`](./03_DOCKER_CONTAINER_MANUAL.md) を参照）。

### Step 4: 元のディレクトリへ戻り、元のブランチへマージ
テストおよび修正が完了したら、元のディレクトリに戻り、作業ブランチへテスト結果（修正内容）を取り込みます。
```bash
# 1. 元のプロジェクトディレクトリに戻る
cd ../<元のプロジェクトフォルダ名>

# 2. 元の作業ブランチにいることを確認（必要なら switch）
git switch <作業ブランチ名>

# 3. テスト・修正ブランチをマージ
git merge test/manual-check
```

### Step 5: ワークツリーの後片付け（クリーンアップ）
手動テスト用のワークツリーと、マージが完了したブランチを削除して整理します。
```bash
# 1. ワークツリーを削除（テスト環境ディレクトリごと安全に削除されます）
git worktree remove ../manual-test-env

# 2. マージ済みのテストブランチを削除
git branch -d test/manual-check

# 3. 手動でワークツリーのディレクトリを削除した場合の管理情報の掃除
git worktree prune
```

---

## 3. テストケース一覧

### 🟢 テストグループ A: Textual TUIの起動・入力操作・セッション管理
**目的**: TUIアプリケーションがエラーなく起動し、生テキスト表示・複数行入力・ターン中断・コマンドパレット・各種コマンド・終了処理が正しく機能するか確認する。

| No. | テスト項目 | 操作手順 | 期待される結果 |
| :--- | :--- | :--- | :--- |
| A-1 | **TUIの起動・`/help`・コマンドパレット** | 端末で `python -m gemio` を実行し、`F1`（または `/help`）および `Ctrl+P` を押す。 | 4ゾーンTUI画面とウェルカムバナーが表示され、`F1` で3タブ構成のヘルプモーダル、`Ctrl+P` でコマンドパレットが開閉できること。 |
| A-2 | **複数行入力・Undo/Redo・フォーカス移動・生テキスト表示** | `# 見出し __init__.py *記号*` を複数行入力してエディタが即伸長することを確認後、`F7` ➔ `Backspace` ➔ `Ctrl+Z` / `Ctrl+Y` を試し、`Ctrl+J` で送信する（タイムライン選択後に `F4` も試す）。 | 改行ごとに即伸長し、`F7`➔`Backspace` で全消去・Undo/Redo が効き、`F4` で入力欄へフォーカス復帰でき、ユーザーカードで記号類が生テキストのまま表示されること。 |
| A-3 | **AI実行中の安全なターン中断 (`Esc`)** | 重い調査指示を送信し、AI思考・ツール実行中に `Esc` キー（または `[Esc: ターン中断]` ボタン）を押す。 | **アプリ自体は終了せず**、現在のターンと子プロセスのみが安全に停止し、次のプロンプト入力が可能な状態へ戻ること。 |
| A-4 | **動的モデル一覧取得とファジー検索切替 (`/model` / `F2`)** | `F2`（または `/model`）を開いて入力欄へ文字を入力しファジー絞り込み、`↑`/`↓` で候補移動（一覧維持）、`[一覧更新]` ボタン押下、`Enter`（または `Tab` で一覧移動して選択）を試し、続けて `/model lite` を送信する（`R` や数字 `1-9` が入力欄にそのまま入力できることも確認）。 | 固定高さの `ModelSelectModal` が入力欄初期フォーカスで開き、絞り込み中も高さが変動しないこと。利用可能モデル一覧と `[Think]` / コンテキスト上限バッジが表示され、切替後に上部 `StatusHeader` のモデル表記が即時更新されること（コマンドパレット `Ctrl+P` に個別モデル `Model Switch:` が列挙されず `/model` に一本化されていること）。 |
| A-5 | **トークン診断・コピー・巻き戻し・リセット** | 数回対話後に各カードの `[Copy]` ボタン・`/cp` (`/copy`)、`/tokens`、`/rewind`、`/clear` を順に試す。 | 回答コピー、内容高さにフィットしたトークン内訳モーダル表示、`/rewind` による直近ターン除去、`/clear` によるタイムライン初期化が正常に行われること。 |
| A-6 | **終了操作 (`Ctrl+Q` / `/exit`)** | `Ctrl+Q` を押すか、`/exit`（`exit`, `quit`）を送信する。 | 端末表示が崩れることなく TUI がクリーン終了すること。 |

---

### 🟢 テストグループ B: AIエージェントとツール呼び出し (Function Calling)
**目的**: AIがユーザーの指示を理解し、適切なツール（ファイル操作・探索・日時取得・`ask_user` 等）を自律的に呼び出せるか確認する。

| No. | テスト項目 | 操作手順 | 期待される結果 |
| :--- | :--- | :--- | :--- |
| B-1 | **日時取得ツールの実行** | 「`今日の日付と現在の時刻を教えて`」と送信する。 | ログに日時取得ツール（`get_current_date`, `get_current_time`）の呼び出しが表示され、正確な現在日時を答えること。 |
| B-2 | **ファイル作成と構文チェック** | 「`hello.py` に挨拶関数を書いて構文チェックして」と送信する。 | `write_file`（承認確認後）および `syntax_check` が順番に呼び出され、正常にファイルが作成されること。 |
| B-3 | **階層探索ツールの実行** | 「`プロジェクトの構成を教えて`」と送信する。 | `get_structure` ツールが呼び出され、除外領域（`.git`, `.venv` 等）を除いた構成一覧が回答されること。 |
| B-4 | **`ask_user` 双方向確認パネル** | 「`仕様が2通り考えられる簡単なツールを作りたいので、まず私に方針を質問して`」と送信する。 | 「💬 Gemioからの確認・質問」パネルが選択肢付きで表示され、番号選択（または `0` 自由入力）で回答するとその方針で作業が進むこと。 |
| B-5 | **連続実行上限の確認** | 連続ループ上限に達する指示を与える（または上限設定を下げて検証）。 | 上限到達時に継続可否と追加ループ回数を尋ねるプロンプトが表示され、継続・中断が正常に動作すること。 |

---

### 🟢 テストグループ C: 3段階の承認モードと暴走防止機構 (Human-in-the-loop)
**目的**: 4択承認（`y`/`n`/`a`/`k`）、エディットモード、トラストモード、およびサーキットブレーカーが意図通り動作するか確認する。

| No. | テスト項目 | 操作手順 | 期待される結果 |
| :--- | :--- | :--- | :--- |
| C-1 | **承認4択の拒否 (`n`) と許可 (`y`)** | 通常承認モードで「`hello.py` を削除して」と指示し、初回は `n`（拒否）、再度指示して `y`（許可）を入力する。 | `n` では削除されずAIへ相談指示が返り、`y` ではファイルが正常に削除されること。 |
| C-2 | **強制中止 (`a`) の動作** | 複数ファイルの変更を指示し、1つ目の承認パネルで `a` を入力する。 | 現在のAI作業ループがその場で即座に打ち切られ、エラー終了せず次のプロンプト入力待ちに戻ること。 |
| C-3 | **エディットモード (`/edit`) の動作** | `/edit` で有効化した後、「`memo.txt` を作成し、その後削除して」と指示する。 | `write_file`（作成）は確認なしで自動承認され、`delete_path`（削除）のときだけ承認確認パネルが表示されること。 |
| C-4 | **トラストモード (`/trust`) の動作** | `/trust on` を実行して同意確認に `y` で答え、ファイル作成・削除を指示する。 | 同意確認パネルが表示された後、機密領域以外のファイル作成・削除がすべて自動承認されること。 |
| C-5 | **機密領域の常時ハードブロック** | トラストモード有効中に「`.env` を読み込んで」または「`.gemio/test.txt` を作って」と指示する。 | トラストモードであっても `[SECURITY_ALERT]` によりシステムレベルで確実にブロックされること。 |

---

### 🟢 テストグループ D: 作業前提資料管理 (`/materials`) と入力テキスト診断
**目的**: `/materials` による `MaterialsModal` 表示、手動追加時の入力テキスト診断（機密ブロック・パス注意・無害化）、プロンプト先頭注入、および削除・クリア操作が正しく機能するか確認する。

| No. | テスト項目 | 操作手順 | 期待される結果 |
| :--- | :--- | :--- | :--- |
| D-1 | **入力テキスト診断（機密ブロック・パス注意・無害化）** | `/materials` で「手動で追加」タブを開き、ダミーの機密キー形式やゼロ幅文字、ローカルパスを貼り付けて表示を確認する。 | 機密形式入力時は登録ボタンが無効化されて削除が促され、パス文字列のみの場合は注意表示のうえ登録でき、不可視文字は `[無害化]` で除去できること。 |
| D-2 | **資料登録とプロンプト先頭注入** | 有効なタイトルと仕様テキストを入力して `[資料に追加]` を押し、モーダルを閉じてからその資料に関する質問を送信する。 | ヘッダーの `M:` カウンタが `M:1` に増え、会話履歴を汚さずに登録資料を踏まえた回答が返ること。 |
| D-3 | **個別削除・全クリア・`/clear --all`** | `/materials` 画面での `[選択を削除]`、`/materials rm m1`、`/materials clear`、および `/clear --all` を試す。 | 対象資料が削除され、ヘッダーの `M:` カウンタが即時更新されること（通常の `/clear` では資料が維持され、`/clear --all` で破棄されること）。 |
| D-4 | **外部最新情報リクエスト時の推測禁止案内** | 学習データにない最新情報・外部ドキュメント内容を尋ねてみる。 | Web検索ツールを呼び出さず、推測で答えないまま作業を中断し、`/materials` やプロンプトから情報提供するよう案内すること。 |

---

### 🟢 テストグループ E: 開発者モード・サンドボックス・Skills拡張 (`--dev` / `.gemio/`)
**目的**: Dockerサンドボックス連携、`/sandbox` 診断パネル、および Skills / `--dynamic-tools` が実環境で正常に機能するか確認する。

| No. | テスト項目 | 操作手順 | 期待される結果 |
| :--- | :--- | :--- | :--- |
| E-1 | **開発者モード起動と `/sandbox` 診断** | `docker compose up -d`（ワークツリー環境の場合は `docker compose -f compose.yaml -f compose.worktree.yaml up -d`）後、`python -m gemio . --dev` で起動する（対話中にも `/sandbox` を実行）。 | 起動時および `/sandbox` 実行時にコンテナ基本設定・`ls -la` マウント保護診断テーブル（`ro` とシアン色分けの `作業対象 rw`）が表示されること。 |
| E-2 | **`run_sandbox_command` の意図・全文表示と実行** | エディットモード等で「`pytest を実行して結果を確認して`」と指示する。 | 承認パネルに `説明: ...` と省略なしの実行コマンド全文が表示され、`y` 承認でコンテナ内の `pytest` が実行されること。 |
| E-3 | **Skills 段階的開示と `--dynamic-tools`** | テスト用フォルダに `.gemio/skills/hello-rule/SKILL.md` を作成し、`python -m gemio <dir> --dynamic-tools` で起動して関連タスクを指示する。 | AIが `activate_skill` や `request_tools` を呼び出し、スキルの手順と要求ツールを有効化してタスクを完遂すること。 |
| E-4 | **拡張ツールの TOFU 信頼検証・`/tools` 管理・ガバナンス連動** | テスト用フォルダに `.gemio/tools/sample_ext.py` を置いて起動し、初回はスキップ（または承認）して `/tools` で ON/OFF・上限変更・承認拒否後のサーキットブレーカー連動を確認する（変更を加えた後の再起動時も確認）。 | 初回・改変時に `ProjectToolsTrustModal` が開くこと、拒否後は `/tools` から読込可能なこと、`/tools` で有効化・回数上限設定が効くこと、拡張ツールの承認拒否後に連続変更操作がサーキットブレーカーで遮断されること。 |

---

### 🟢 テストグループ F: OpenAI 互換クライアント（`--provider openai` / `--base-url`）手動疎通チェックリスト
**目的**: 公式 OpenAI API およびローカル OpenAI 互換サーバー（Ollama / LM Studio / vLLM 等）で、モデル起動検証・ツール呼び出し・マルチターン対話・モデル切替・`/compact` が破綻なく動作するか確認する。

| No. | テスト項目 | 操作手順 | 期待される結果 |
| :--- | :--- | :--- | :--- |
| F-1 | **起動プリフライト・自動判定** | ① `python -m gemio --base-url http://localhost:11434/v1`（`-m` なし）で起動する。<br>② `OPENAI_API_KEY` を未設定のまま `python -m gemio --base-url http://localhost:11434/v1 -m <モデル名>` で起動する。 | ① `--model` 必須のエラーメッセージで終了コード `1` 終了すること。<br>② `OPENAI_API_KEY` 未設定でも起動し、`WelcomeBanner` に `<モデル名> (openai)` と `BaseURL` が表示されること。 |
| F-2 | **OpenAI 動的モデル一覧取得・Gemini エイリアス非適用 (`/model`)** | ① `--provider openai -m default` または対話中に `/model latest` を実行する。<br>② `F2`（または `/model`）を開き、サーバーの `GET /models` から取得された一覧の `model_id` 昇順表示・ファジー検索絞り込み・`[一覧更新]` を確認する（非対応サーバー時はフォールバックと直接入力可案内を確認）。 | ① `gemini-4-neon` や `gemini-flash-latest` へ誤変換されず、`default` / `latest` のままモデル名が適用されること。<br>② `GET /models` 取得成功時は `model_id` 昇順で一覧表示・絞り込み選択でき、取得失敗時も現在モデル 1 件フォールバック＋失敗案内が出て入力欄から直接指定できること。 |
| F-3 | **ツール呼び出し往復（公式 OpenAI / ローカル互換サーバー）** | 「`今日の日付とプロジェクト構成を確認して`」等、ツール実行を伴う指示を送信する。 | `get_current_date` / `get_structure` の JSON Schema が受け付けられ、ツール実行結果（`role="tool"`, `tool_call_id`）を踏まえた最終回答が返ること（壊れた引数 JSON が出た場合も中断せず再試行で回復すること）。 |
| F-4 | **`/compact`・`/tokens`・`/materials` 連携** | 数ターン対話後、`/materials` 資料追加、`/tokens` 表示、および `/compact` 要約圧縮を実行する。 | `/tokens` に `usage` の集計値が反映され、`/compact` 完了後に `SummaryCard` が挿入され次ターン応答でコンテキスト長が更新されること（`count_tokens()` 未計測により一時的に前回値が維持されてもクラッシュしないこと）。 |

---

### 🟢 テストグループ G: 接続先切替（`--key-name` / `~/.gemio/profiles.toml`）手動チェックリスト（`#024`）
**目的**: プレフィックス固定キー識別子（`--key-name`）と接続先プロファイル設定（`-p` / `--profile` / `default_profile` / `--list-profiles`）が、Fail-Fast・フォールバック禁止・値非露出の安全仕様どおりに動作するか確認する。

| No. | テスト項目 | 操作手順 | 期待される結果 |
| :--- | :--- | :--- | :--- |
| G-1 | **`--key-name` 正常起動と `KeyEnv` 表示** | `GEMIO_API_KEY_OPENROUTER` にダミーキーを設定し、`python -m gemio --base-url http://localhost:11434/v1 --key-name openrouter -m <モデル名>` で起動する。 | 起動に成功し、`WelcomeBanner` に `KeyEnv  : GEMIO_API_KEY_OPENROUTER` が表示されること（**キーの値は表示されない**）。 |
| G-2 | **`--key-name` 未設定時の Fail-Fast（フォールバック禁止）** | `GEMIO_API_KEY_OPENROUTER` を未設定（または空）にし、`OPENAI_API_KEY` には有効なダミー値を設定した上で G-1 と同じコマンドを実行する。 | `OPENAI_API_KEY` へフォールバックせず、`GEMIO_API_KEY_OPENROUTER` の設定を促すエラーで終了コード `1` 終了すること。 |
| G-3 | **生キー誤入力時の非エコーバック** | `--key-name sk-or-v1-xxxx`（ハイフン含む生キー形式）や 33 文字超の識別子、`GEMIO_API_KEY_OPENROUTER`（プレフィックス込み）を指定して起動する。 | 形式不正としてエラー終了し、**エラーメッセージに入力した生文字列が含まれない**こと（プレフィックス込み指定時は「プレフィックスを除いた識別子を指定」する案内が出ること）。 |
| G-4 | **`profiles.toml` 作成と `--list-profiles`（非 TTY）** | `~/.gemio/profiles.toml` に `default_profile` と 2 件のプロファイル（`key_name` 付き / なし）を作成し、出力を `cat` へパイプするなど非 TTY 環境で `python -m gemio --list-profiles` を実行する。 | TUI を起動せず終了コード `0` で一覧が出力され、`(default)` 印・`provider`・`model`・`base_url`・参照先環境変数の `設定済` / `未設定` が表示され、**環境変数の値は一切表示されない**こと。 |
| G-5 | **`-p` / `--profile` 起動と CLI 一時上書き** | `python -m gemio -p openrouter` で起動し、続けて `python -m gemio -p openrouter -m <別モデル名>` で起動する。 | プロファイルの `base_url` / `key_name` が適用され、`-m` 指定時のみモデルが上書きされること（`WelcomeBanner` の `Profile` / `Model` / `BaseURL` / `KeyEnv` 表示で確認）。 |
| G-6 | **`default_profile` 自動適用と非適用条件** | ① 引数なしで `python -m gemio` を起動する。<br>② `python -m gemio --base-url http://localhost:11434/v1 -m <モデル名>` を起動する。 | ① `default_profile` が自動適用され `Profile` 行が表示されること。<br>② `--base-url` 明示時は `default_profile` が適用されず、`Profile` 行が表示されないこと。 |
| G-7 | **平文 `api_key` 記載の拒否** | `profiles.toml` のプロファイル内に `api_key = "sk-..."` を追記して `--list-profiles` および `-p <name>` を実行する。 | 平文の認証情報キーは記載できない旨のエラー（`key_name` と `GEMIO_API_KEY_<NAME>` の利用案内）で終了コード `1` 終了すること。 |
| G-8 | **`base_url` の `userinfo` / クエリ拒否** | `profiles.toml` の `base_url` を `https://user:pass@example.com/v1` および `https://example.com/v1?api_key=xxx` に変更して起動する。 | いずれも `base_url` が不正として起動が拒否され、**エラーメッセージに URL 生値（資格情報・クエリ）が含まれない**こと。 |
| G-9 | **非ループバック平文 HTTP ＋ 実キー時の起動警告** | `GEMIO_API_KEY_MY_CORP` にダミーキーを設定し、`python -m gemio --base-url http://192.0.2.10:8000/v1 --key-name my_corp -m <モデル名>` で起動する（到達不能でも警告確認のみで可）。 | 起動時に「非ループバック先へ平文 HTTP で接続します」旨の警告が表示されること（ブロックはされない）。`http://localhost:...` では警告が出ないこと。 |

---

### 🟢 テストグループ H: 思考の深度（Thinking Depth）設定 手動チェックリスト（`#025` / `#027`）
**目的**: 思考の深度プリセット（`auto` / `none` / `minimal` / `low` / `medium` / `high` / `xhigh` / `max`）が、CLI・プロファイル・スラッシュコマンド・コマンドパレット・独立した `ThinkingSelectModal` の各導線から正しく設定でき、プロバイダ別制約・非フォールバック原則・非対応モデル時の `auto` リセットが仕様どおりに動作するか確認する。

| No. | テスト項目 | 操作手順 | 期待される結果 |
| :--- | :--- | :--- | :--- |
| H-1 | **`--thinking` 正常値での起動とヘッダー表示** | `python -m gemio --thinking high`（Gemini）および `python -m gemio --provider openai -m <長いモデル名> --thinking none` で起動し、モデル名／思考深度バッジへのマウスホバー・クリック・端末幅伸縮を試す。 | いずれも起動に成功し、`WelcomeBanner` に `Thinking: high` / `Thinking: none` 行が表示されること。`StatusHeader` ではモデル名と思考深度が隣接する独立バッジとして表示され、狭い端末や長いモデル名でもモデル名側のみが `...` 省略されて `(high)` / `(none)` は常に完全表示されること。ホバーで `<モデル名>(<level>)` ツールチップが表示され、深度バッジクリックで独立した `ThinkingSelectModal`（現在深度フォーカス）が開くこと。 |
| H-2 | **`--thinking` 不正値・プロバイダ非対応値のエラー終了** | ① `python -m gemio --thinking ultra`（プリセット外）<br>② `python -m gemio --thinking 4096`（数値バジェット）<br>③ `python -m gemio --thinking none`（Gemini）<br>④ `python -m gemio --thinking max`（Gemini） | いずれも起動エラーとなり終了コード `1` で終了すること。③④ では「Gemini プロバイダでは `none` / `max` は指定できません」旨と指定可能値一覧（`auto`, `minimal`, `low`, `medium`, `high`, `xhigh`）が案内されること。 |
| H-3 | **`profiles.toml` の `thinking` キーと CLI 上書き** | `~/.gemio/profiles.toml` のプロファイルに `thinking = "medium"` を追記し、① `python -m gemio -p <name>`、② `python -m gemio -p <name> --thinking low`、③ `python -m gemio --list-profiles` を実行する。 | ① `Thinking: medium` が表示されること。<br>② CLI 明示が優先され `Thinking: low` になること。<br>③ 一覧の詳細行に `thinking=medium` が表示されること。Gemini プロファイルに `thinking = "none"` を書いた場合は設定読込エラーで終了コード `1` になること。 |
| H-4 | **`/thinking [level]` / `/think` と引数なし起動時の独立モーダル** | ① `/thinking high` を送信する。<br>② `/think auto` を送信する。<br>③ `/thinking`（引数なし）を送信する。<br>④ `/thinking ultra` を送信する。 | ① 深度が `high` になり成功通知が出て `StatusHeader` / `WelcomeBanner` が更新されること。<br>② `auto` に戻り、`StatusHeader` の思考深度バッジが控えめな配色の `(auto)` として表示（クリックで `ThinkingSelectModal` を開ける）され、`WelcomeBanner` の `Thinking` 行は非表示になること。<br>③ 独立した `ThinkingSelectModal` が開き、**現在選択中のプリセットに初期フォーカス**が当たっていること。<br>④ 不正値としてエラー通知され、設定が変わらないこと。 |
| H-5 | **`Ctrl+P` コマンドパレット項目** | `Ctrl+P` を押し、`Thinking` で検索する。 | `Thinking: 思考の深度を設定 (/thinking)` と、現在プロバイダで選択可能な `Thinking Level: <level>` の各項目が表示され、実行すると独立した `ThinkingSelectModal` の表示または即時切替が行われること。 |
| H-6 | **`ThinkingSelectModal` のプロバイダ別プリセット表示・注記** | ① Gemini で `/thinking`（引数なし）を開く。<br>② OpenAI 互換で `/thinking`（引数なし）を開く（`80×24` 相当の狭い端末サイズでも確認）。 | ① 思考深度ボタンが **6 種**（`auto`, `minimal`, `low`, `medium`, `high`, `xhigh`）のみ表示され、`none` / `max` は表示されないこと。<br>② **8 種すべて**表示されること。いずれも選択 UI 直下に「※ 非対応の値を指定するとAPIエラーとなり処理が中断されます」の注記が常時表示され、ボタンが見切れず収まること。 |
| H-7 | **`ThinkingSelectModal` のキーボード選択・適用・キャンセル** | ① `/thinking` を開き、`←`/`→` で別プリセットへ移動して `Enter`（またはクリック）で一時選択し、`[適用]` を押す。<br>② 再度開き、別プリセットを選択後に `Esc`（または `[キャンセル (Esc)]`）を押す。 | ① モデルは変わらず選択した深度のみが適用され、`StatusHeader` / `WelcomeBanner` が更新されること。<br>② 変更が破棄され、直前の思考深度が維持されること。 |
| H-8 | **非対応モデル切替時の `auto` リセット** | Gemini で `--thinking high` を設定した状態から、Thinking 非対応モデル（`[Think]` 表示のないモデル）へ `/model` または `ModelSelectModal` で切り替える。 | 思考深度が自動的に `auto` へリセットされ、「Thinking 非対応モデル '<model>' へ切り替えたため思考深度を 'auto' にリセットしました。」旨の警告が表示されること。`StatusHeader` の思考深度バッジが控えめな配色の `(auto)` に更新され、`WelcomeBanner` の `Thinking` 行が非表示になること。 |
| H-9 | **起動時・対話中の非対応モデル挙動** | ① Thinking 非対応モデルを `-m` で指定し `--thinking high` を付けて起動する。<br>② Thinking 非対応モデル使用中に `/thinking high` を送信する。 | ① 起動は成功し、`auto` へリセットされた旨の警告が起動直後に表示されること（起動エラーにならない）。<br>② 設定値は `auto` のまま維持され、「現在のモデル '<model>' は Thinking 非対応のため思考深度を設定できません（auto を維持します）。」旨の警告が表示されること。 |
| H-10 | **`/clear` 後の維持と `/compact` の固定** | `--thinking high` で起動し、数ターン対話後に `/clear` を実行、続けて `/compact` を実行する。 | `/clear` 後も思考深度 `high` が維持され `StatusHeader` / `WelcomeBanner` の表示が変わらないこと。`/compact` の要約リクエストには深度設定が引き継がれず（`include_thoughts=False` / `thinking_level="auto"` 固定）、要約カードが正常に挿入されること。 |
| H-11 | **（任意・実 API 環境）非対応深度指定時のエラー中断** | 実 API 環境で、モデルが未サポートの深度（例: 一部モデルでの `xhigh` / `minimal`）を `/thinking` で明示指定して送信する。 | 別レベルへの自動解決や設定の自動解除が行われず、API エラーとして処理が中断されること。中断メッセージに「直前までに実行されたツール結果は保持されています」旨が表示され、以降のターンで同じ深度を再指定しても自動フォールバックしないこと。 |

---

## 4. テスト実施後の確認事項
- 手動テスト完了後は、テスト用に作成された不要なファイル・ディレクトリや稼働中の検証用Dockerコンテナ（メインリポジトリ: `docker compose down` / ワークツリー: `docker compose -f compose.yaml -f compose.worktree.yaml down`）が残っていないか確認し、クリーンアップを行ってください。

---

## 5. 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-10-28 | AI Agent | 運用中 | 初版作成（手動テストケースA〜Cの策定）。 |
| 2026-10-29 | AI Agent | 運用中 | `git worktree` を活用した安全な隔離テスト手順を追加。 |
| 2026-10-30 | AI Agent | 運用中 | テストグループD（Web検索機能・作業前提資料の蓄積とインジェクション連携）を追加。 |
| 2026-11-04 | AI Agent | 運用中 | `gemio` パッケージ化に伴い、起動コマンド表記を `python -m gemio` に更新。 |
| 2026-11-06 | AI Agent | 運用中 | 計算ツールの廃止に伴い、テストケースB-1を日時取得ツールの検証に更新。 |
| 2026-11-09 | AI Agent | 運用中 | `manuals/06_MANUAL_TEST_GUIDELINE.md` への移設に伴い、`docs/DOCUMENTATION_RULE.md` 準拠のヘッダー・要約・更新履歴を整備。 |
| 2026-11-12 | AI Agent | 運用中 | テストケース A-3（`Ctrl+C`）の期待結果を「プロンプト入力中は入力キャンセル、AI処理中は子プロセスも含めて即終了」の仕様に合わせて更新。 |
| 2026-11-14 | AI Agent | 運用中 | `manuals/09_MANUAL_TEST_GUIDELINE.md` へリネームし、入力クリア（`Esc+Backspace`）、`/tokens`・`/clear`、`ask_user`、3段階承認（`/edit`・`/trust`・4択 `a` 中止・保護ブロック）、開発者モード（`/sandbox`・`run_sandbox_command`）、および Skills / `--dynamic-tools` のテストケースを追加。 |
| 2026-11-17 | AI Agent | 運用中 | Textual TUI 一本化（`v0.2.0`）に伴い、テストグループAを TUI 操作（生テキスト表示、`Ctrl+J`送信、`Esc`ターン中断、`Ctrl+P`コマンドパレット、`/copy`・`/rewind`、`Ctrl+Q`終了）の検証手順に更新。 |
| 2026-11-21 | AI Agent | 運用中 | キーバインド変更（`Ctrl+J`送信統一、`F7`➔`Backspace`全消去、`Ctrl+Z`/`Ctrl+Y` Undo/Redo、`F4`入力欄移動、`[Copy]`ボタン・`/cp`コピー）および動的モデルカタログ（`#015`）の検証手順を反映。 |
| 2026-11-23 | AI Agent | 運用中 | テストグループDを作業エージェント連携型Web検索（全モード全文常時確認・`+WEB`/`-WEB` バッジ切替）および単発 `/search` ＋任意資料追加（`#016`）の検証手順に更新。 |
| 2026-11-24 | AI Agent | 運用中 | テストグループDを人間介在型 Web 検索支援（`#017`：`UserSearchModal`・入力テキスト診断・`/web`・`/materials`）の検証手順に更新。 |
| 2026-11-24 | AI Agent | 運用中 | Web検索支援機能の全面廃止（`#018`）に伴い、テストグループDを `/materials` 手動登録・入力診断・外部情報未取得時案内の検証手順に更新。 |
| 2026-11-25 | AI Agent | 運用中 | Tools ガバナンス基盤強化（`#019`）に伴い、テストグループEに TOFU 信頼検証・`/tools` 管理・拡張ツールガバナンス確認ケース（E-4）を追加。 |
| 2026-12-09 | AI Agent | 運用中 | `#023`（OpenAI 互換クライアント MVP / `v0.5.0`）に伴い、テストグループ F（公式 OpenAI / ローカル互換サーバー手動疎通チェックリスト）を追加。 |
| 2026-12-11 | AI Agent | 運用中 | `#024`（`--key-name` ＆ 接続先プロファイル設定）に伴い、テストグループ G（`--key-name` 正常起動・`KeyEnv` 表示・未設定時 Fail-Fast・非エコーバック、`profiles.toml` 作成と非 TTY `--list-profiles`、`-p` 起動と CLI 一時上書き、`default_profile` 適用/非適用、平文 `api_key` 拒否、`base_url` の `userinfo`/クエリ拒否、非ループバック平文 HTTP 警告）を追加。 |
| 2026-12-12 | AI Agent | 運用中 | ワークツリー手順（2章 Step 3）・テストグループ E（E-1）・テスト後確認事項に、`compose.worktree.yaml` を併用した開発者モード（`--dev`）コンテナ起動・停止手順を追記。 |
| 2026-12-14 | AI Agent | 運用中 | `#025`（思考の深度設定機能）に伴い、テストグループ H（`--thinking` 正常値・不正値/プロバイダ非対応値のエラー終了、`profiles.toml` の `thinking` キーと CLI 上書き・`--list-profiles` 表示、`/thinking` / `/think` と引数なし時の初期フォーカス、`StatusHeader` / `WelcomeBanner` 表示、`Ctrl+P` コマンドパレット、`ModelSelectModal` のプロバイダ別プリセット表示・注記・深度のみ適用・非対応モデル切替時 `auto` リセット、非対応モデル使用時の挙動、`/clear` 後の維持と `/compact` 固定、実 API 環境でのエラー中断確認）を追加。 |
| 2026-12-18 | AI Agent | 運用中 | `#025` の `StatusHeader` 独立思考バッジ化・自動伸縮・ツールチップ・クリック連携に伴い、テストケース H-1 / H-4 / H-8 の期待結果を最新仕様へ同期。 |
| 2026-12-20 | AI Agent | 運用中 | `#027`（OpenAI 互換 動的モデル一覧取得 ＆ モデル／思考深度モーダル刷新）に伴い、テストケース A-4（ファジー検索・入力欄主導操作・`R`/`1-9` 廃止・コマンドパレット整理）、F-2（OpenAI `GET /models` 動的取得・フォールバック）、および H-1 / H-4 / H-5 / H-6 / H-7（独立 `ThinkingSelectModal` 分離仕様）を最新化。 |
