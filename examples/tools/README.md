# Gemio 拡張ツールリファレンス（`examples/tools/`）

このディレクトリには、Gemio 本体のガバナンス基盤（`ToolPolicy`, `ToolRuntimeContext`, `SecretStore`, `ToolQuotaManager`, Spotlighting 境界保護）を活用した**コア非依存の外部拡張ツール実装**を配置しています。

Gemio 本体の `src/gemio/` は特定の外部検索サービスへ依存しない設計のため、利用したいツールファイルをご自身の環境へコピーして導入してください。

---

## 1. 提供ツール一覧

### `tavily_search.py`（`tavily_web_search` ツールセット）
Tavily Search API（`POST /search`）および Tavily Extract API（`POST /extract`）を利用し、リアルタイム Web 検索と公開ページ本文抽出を行う拡張ツールです。

* **依存パッケージなし**: Python 標準ライブラリ（`urllib.request` 等）のみで動作するため、追加の `pip install` は不要です。
* **提供関数**:
  * `tavily_search(...)`: Web 検索を実行し、関連ページのタイトル・URL・抜粋を取得します。
  * `tavily_extract(...)`: 指定した公開 HTTP(S) URL（最大 20 件）の本文（Markdown / テキスト、または `query` に応じた関連チャンク）を抽出します。

---

## 2. 導入・配置方法

### パターン A：全プロジェクト共通で利用する（推奨）
ユーザーホーム配下の `~/.gemio/tools/` へコピーします。起動時に自動ロードされます。

```bash
mkdir -p ~/.gemio/tools
cp examples/tools/tavily_search.py ~/.gemio/tools/
```

### パターン B：特定プロジェクトでのみ利用する
対象プロジェクト直下の `.gemio/tools/` へコピーします。

```bash
mkdir -p .gemio/tools
cp examples/tools/tavily_search.py .gemio/tools/
```

> **🔒 TOFU 信頼検証について**:
> プロジェクト配下の `.gemio/tools/` に配置した場合、安全のため起動時にコード実行前確認モーダル（`ProjectToolsTrustModal`）が表示されます。内容・SHA-256 ハッシュを確認して「信頼して読み込む」を選択してください（信頼ハッシュは `~/.gemio/trusted_project_tools.json` に保存されます）。

---

## 3. API キー（`TAVILY_API_KEY`）の設定方法

本ツールは `required_secrets=("TAVILY_API_KEY",)` を宣言しています。以下のいずれかの方法でキーを供給してください。

1. **ホスト環境で環境変数から読み込む**:
   ```bash
   export TAVILY_API_KEY="tvly-YOUR_API_KEY"
   gemio .
   ```
   起動時にメモリ上の `SecretStore` へ安全に取り込まれます（子プロセスには公開されません）。
2. **ツール実行時のオンデマンド入力（コンテナ環境等）**:
   環境変数が未設定のままAIがツールを呼び出すと、実行前に自動的にマスク入力モーダル（`SecretInputModal`）が開きます。入力値はメモリ内のみに保持され、ディスクには保存されません。
3. **`/tools` 管理画面から事前設定**:
   対話中に `/tools` を開き、`tavily_web_search` を選択して `[APIキー設定]` から登録・削除できます。

---

## 4. 開発者モード（`--dev`）での運用指針

* **Host-Orchestrated モード（ホスト側で Gemio 起動）**:
  Gemio 本体と拡張ツールはホスト OS 上で動作するため、Docker サンドボックスコンテナが `--network none`（完全オフライン）であってもホスト側から安全に Web 検索・抽出を実行できます。
* **In-Container モード（コンテナ内で Gemio 起動）**:
  * コンテナが `--network none` 等で外部通信遮断されている場合は、通信エラーを検知して安全な `[ERROR]` メッセージを返します。
  * `~/.gemio/` をコンテナへマウントする場合は、AI のシェル操作等による改ざんを防ぐため読み取り専用（`:ro`）マウントを推奨します。
  * サンドボックスの安全性のため、コンテナ環境変数へ `TAVILY_API_KEY` を常駐させるのではなく、実行時オンデマンド入力（`SecretInputModal`）の利用を推奨します。

---

## 5. 主なセキュリティ・コスト保護機能

`tavily_search.py` は以下の多層防御を組み込んでいます。

| 防御層 | 主な仕様 |
| :--- | :--- |
| **送信前静的検証**<br>(`preflight_validator`) | ・クエリや URL 内の機密トークン（`tvly-`, `AIza`, `sk-`, `ghp_`, `Bearer ...` 等）・ローカル絶対パス・改行・400 文字超の長文送信を承認前に `[SECURITY_BLOCK]` で遮断。<br>・`tavily_extract` の URL に対し、`http://` / `https://` 以外のスキーム、認証情報付き URL（`user:pass@`）、`localhost` / `.local` / `.internal` / 単一ラベルホスト、および IP アドレス直指定（`127.0.0.1`, `169.254.169.254` 等の SSRF 対象）をブロック。 |
| **人間による全文確認**<br>(`EXTERNAL_EGRESS`) | `--trust` モードであっても、外部送信前に必ず送信クエリ全文・URL 全件・推定クレジット数をモーダル提示し、ユーザー承認を要求します。 |
| **通信・秘匿保護** | ・エンドポイント URL を `https://api.tavily.com/{search,extract}` に固定。<br>・HTTP リダイレクト（301/302 等）を全面禁止し `Authorization` ヘッダ転送を防止。<br>・レスポンス上限 2 MB、TLS 検証強制、`Esc` 中断（`ctx.check_cancelled()`）対応。<br>・ログやエラーメッセージからの `tvly-` キー文字列の完全マスク。 |
| **受信後保護（IPI対策）** | ・不可視文字・制御トークン除去、12,000 文字上限トランケート、および Spotlighting 境界タグ `[EXTERNAL_UNTRUSTED_DATA]` 付与。<br>・外部本文内の偽装境界タグを無害な固定トークン `[TAG_REMOVED]` へ置換。 |
| **コスト・クォータ制御** | ・初期上限：**1 ターン最大 5 回 / 1 セッション最大 30 回**（`/tools` から変更可、超過時は `ToolQuotaModal` で追加許可確認）。<br>・プロセス内メモリでのセッション内 LRU キャッシュ（最大 50 件）。 |

---

## 6. トラブルシューティング

* **`HTTP 401` が返る**: API キーが無効または誤っています。`/tools` から `TAVILY_API_KEY` を再設定してください。
* **`[SECURITY_BLOCK]` が出る**: クエリにローカルパス（`/home/...` 等）や長文・改行、あるいは抽出対象に IP 直指定・内部ホスト URL が含まれています。公開一般用語や正規の公開 URL に見直してください。
* **`--dynamic-tools` 利用時に最初から見えない**: `tavily_web_search` は `always_active=False` です。AI が必要と判断した際に `request_tools(toolsets=["tavily_web_search"])` で動的に有効化します。
