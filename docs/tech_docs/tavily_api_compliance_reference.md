# 🔍 Tavily API 利用規約準拠調査 ＆ 許可・禁止事項リファレンス

**作成日:** 2026年11月29日  
**最終更新日:** 2026年11月29日  
**ステータス:** 技術資料  
**対象システム:** `examples/tools/tavily_search.py`, `examples/tools/README.md`, `src/gemio/app/secrets.py`, `src/gemio/core/context/materials.py`  
**関連設計書:** [`#020 Tavily Web検索・ページ本文抽出 外部拡張ツール`](../design/020_tavily_web_search_tools.md)  

### 【要約】
本ドキュメントは、Gemio の外部拡張ツールである Tavily Search / Extract 連携実装（`examples/tools/tavily_search.py`）が Tavily の利用規約・Acceptable Use Policy（AUP）・公式 API ドキュメントに準拠しているかを調査した結果と、Tavily API を利用する上で「許可されている事項（やってもいいこと）」および「禁止されている事項（やってはいけないこと）」を整理した技術資料です。

---

## 目次
1. [調査概要・総合結論](#1-調査概要総合結論)
2. [Tavily 公式規約への準拠調査結果（Gemio 実装との突合）](#2-tavily-公式規約への準拠調査結果gemio-実装との突合)
3. [運用上の留意点（利用者・管理者側の責務）](#3-運用上の留意点利用者管理者側の責務)
4. [Tavily API でやってもいいこと（許可事項）](#4-tavily-api-でやってもいいこと許可事項)
5. [Tavily API でやってはいけないこと（禁止事項）](#5-tavily-api-でやってはいけないこと禁止事項)
6. [参照した公式ドキュメント・規約一覧](#6-参照した公式ドキュメント規約一覧)
7. [更新履歴](#7-更新履歴)

---

## 1. 調査概要・総合結論

* **調査実施日:** 2026年11月29日
* **調査対象コード:**
  * `examples/tools/tavily_search.py`（`tavily_web_search` ツールセット：`tavily_search`, `tavily_extract`）
  * `examples/tools/README.md`
  * `src/gemio/app/secrets.py`（`SecretStore`）
  * `src/gemio/core/context/materials.py`（`diagnose_user_pasted_text`）

### 総合結論
**Gemio の Tavily 検索・抽出ツールは、クライアント実装レベルで Tavily の Platform Terms of Service、Acceptable Use Policy (AUP)、および公式 API 仕様に準拠しています。**

BYOK（利用者自身の API キーを用いる方式）、HTTP リダイレクト遮断による認証ヘッダ保護、レート制限（`429` + `Retry-After`）遵守、単一セッション内に限定したキャッシュ運用、機密情報・SSRF のプリフライト遮断など、規約要件に沿った多層防御が実装されています。  
一方で、検索クエリの内容や取得した出力の二次利用方法など、ツール利用者側の運用に委ねられる責務もあるため、第3章および第4〜5章のルールとあわせて運用する必要があります。

---

## 2. Tavily 公式規約への準拠調査結果（Gemio 実装との突合）

| 確認項目 | Tavily 規約・仕様の要件 | Gemio 側の実装状況 | 判定 |
| :--- | :--- | :--- | :---: |
| **API キー・アカウント管理**<br>*(Terms 3 / API Key Management)* | ・アカウント・API キー（Agent Key 含む）の第三者共有・譲渡・貸与の禁止。<br>・ソースコードへのハードコードや公開領域への露出禁止。認証情報の厳重な保管義務。 | ・`required_secrets=("TAVILY_API_KEY",)` による BYOK 方式で、利用者自身のキーを供給。<br>・`SecretStore` によりメモリ内のみに保持（ディスク非保存・子プロセス環境変数へ非公開）。<br>・`_NoRedirectHandler` で HTTP リダイレクトを全面禁止し、`Authorization: Bearer` ヘッダの外部転送を防止。<br>・`_scrub_secrets()` と `diagnose_user_pasted_text()` により `tvly-...` キーの送信・ログ・エラー露出を遮断・マスク。 | **準拠** |
| **レスポンスのキャッシュ・保存**<br>*(Help Center: Storing, Caching & Retaining Output)* | ・API レスポンスの一時キャッシュ、長期保存、再呼び出し回避のための再利用は規約上許可（保存期間上限・削除義務なし）。<br>・ただし、**複数の顧客間でキャッシュを共有する場合**は事前の問い合わせ（`support@tavily.com`）が必要。 | ・`_SESSION_CACHE`（`OrderedDict` + `threading.Lock`）による**同一プロセス／単一セッション内のメモリ限定 LRU キャッシュ（最大 50 件）**のみ実装。<br>・他ユーザーや複数顧客間でキャッシュを共有する仕組みは持たない。 | **準拠** |
| **レート制限・過負荷防止**<br>*(Terms 6.6(vii) / Rate Limits Docs)* | ・過剰な API 呼び出しによる過負荷の禁止。<br>・`429 Too Many Requests` 受信時、`Retry-After` ヘッダがあれば指示された秒数待機してから再試行すること。 | ・`ToolPolicy` で初期クォータ上限（**1 ターン最大 5 回 / 1 セッション最大 30 回**）を設定し連続実行を抑止。<br>・`429` 受信時は `Retry-After` を解析し、`5.0` 秒以下（`MAX_RETRY_AFTER_WAIT_SECONDS`）の場合のみ待機して **1 回だけ**リトライ。`5.0` 秒超や再失敗時は即停止し `[ERROR]` を返却。<br>・`432`（月間上限）/ `433`（PAYG 上限）/ `434`（高負荷拒否）を判別し、リトライせず終了。 | **準拠** |
| **アクセス方法・身元明示**<br>*(Terms 6.6(viii)(xiii) / AUP 2)* | ・公式 API 仕様で許可された方法のみ利用可能（無許可の自動スクレイピング等は禁止）。<br>・アクセス元アプリケーションの身元隠蔽（cloaking / concealing identity）の禁止。 | ・固定エンドポイント（`https://api.tavily.com/search`, `https://api.tavily.com/extract`）のみへ HTTPS POST 送信。<br>・`User-Agent: Gemio-Tavily-Tool/1.0` を明示しており、身元の偽装・隠蔽を行っていない。 | **準拠** |
| **機密情報・禁止データの送信抑止**<br>*(Terms 8.2 / AUP 3)* | ・パスワードや認証資格情報（API キー/トークン）、政府発行 ID、医療情報（HIPAA）、生体情報、金融・PCI DSS 情報、13 歳未満の児童情報等の送信禁止。 | ・`preflight_validator` により API キー（`tvly-`, `AIza`, `sk-`, `ghp_` 等）・`Bearer` トークン・PEM 秘密鍵・ローカル絶対パス・改行・400 文字超テキストを承認前に `[SECURITY_BLOCK]` で遮断。<br>・`tavily_extract` では非 HTTP(S) スキーム、`user:pass@`、内部ホスト、IP 直指定（SSRF 対象）を遮断。<br>・`ApprovalRequirement.EXTERNAL_EGRESS` により `--trust` モードでも毎回送信全文のユーザー承認を強制。 | **準拠** |
| **AI 生成出力の扱い・帰属表示**<br>*(Terms 6.6 / AUP 5 / Attribution FAQ)* | ・AI 生成出力を人間作成と偽らないこと、および利用前の人間による正確性検証。<br>・Tavily・元ソースへの帰属表示は規約上義務ではないが、元サイトの権利・規約遵守は利用者責任。 | ・`include_answer=True` 時は `### 参考要約（Tavily Answer）` として Tavily の参考要約であることを明示。<br>・各結果に元 URL（http/https 検証済み）・タイトル・公開日を出力し、`TAVILY_SYSTEM_INSTRUCTION` でも引用時の URL・日付確認と `[EXTERNAL_UNTRUSTED_DATA]` 境界による非信頼データ扱いを指示。 | **準拠** |
| **API パラメータ仕様との整合**<br>*(API Reference / Credits Docs)* | ・`Bearer` 認証、`safe_search` は `fast` / `ultra-fast` 非対応、`extract` は最大 20 URL・成功 5 URL 毎課金・`200` で `failed_results` 混在あり。 | ・`fast` / `ultra-fast` 時は `safe_search` を送信ペイロードから除外。<br>・`extract` の URL 上限 20 件検証、`results` と `failed_results` 両方の整形表示、承認モーダルでのクレジット目安表示がすべて公式仕様と一致。 | **準拠** |

---

## 3. 運用上の留意点（利用者・管理者側の責務）

1. **機密情報・個人情報のクエリ非混入（Terms 6.5, 8.2 / AUP 3）**
   * プリフライト検証で API キーやローカルパス等の定型パターンは自動ブロックされますが、一般テキストとして書かれた個人情報・顧客データ・社外秘情報までは正規表現で完全に遮断できません。
   * Terms Section 6.5 には、AI 機能へ送信された入力（Customer Input）等を Tavily および連携先 AI プロバイダがモデル学習・サービス改善等に利用し得る条項があるため、**未公開の社外秘情報や個人特定情報は検索クエリに含めない**運用（`EXTERNAL_EGRESS` 承認モーダルでの目視確認）を徹底してください。
2. **抽出コンテンツの著作権・ソースサイト規約の遵守（Help Center / AUP 2, 5）**
   * Tavily の規約は API 出力の保存・再利用を認めていますが、元ページの著作権や利用許諾を付与するものではありません（特に `tavily_extract` で取得した全文）。出力の二次利用・公開等を行う場合は取得元サイトの権利・規約を遵守し、内容の正確性を人間が検証してください。
3. **複数ユーザーで 1 つの API キーを共有する場合（AUP 4 / Headers & Authentication）**
   * 各ユーザーが自身の `TAVILY_API_KEY` を設定する標準の BYOK 構成では該当しませんが、仮に組織等で **1 つの API キーを複数のエンドユーザーで共有する運用** を行う場合は、AUP Section 4（Downstream Users への AUP 相当条件の課与・遵守監視・違反報告義務）の対象となります。また、Tavily 公式ドキュメント（*Headers & Authentication*）では、この場合 `X-Human-Id` ヘッダ等の付与が推奨されています（現行の `tavily_search.py` では未送信）。

---

## 4. Tavily API でやってもいいこと（許可事項）

Tavily の Terms of Service、AUP、および公式 Help Center において、以下が明確に許可されています。

1. **アプリケーション・AI エージェントへの統合**
   * Search / Extract などの API を自社業務や自身のツール・AI エージェントに統合して利用すること。
   * 統合したアプリケーション経由でエンドユーザーに結果を提供すること（※エンドユーザーにも AUP 相当の制約を課し、遵守させる義務あり）。
2. **API レスポンスの保存・キャッシュ・再利用**
   * 検索結果のメタデータ（URL、タイトル、公開日、順位、スコア）、スニペット、Extract で取得した本文（`raw_content`）、および API レスポンス全体をローカル環境や DB に保存・長期保持すること（保存期限の上限や、解約・アカウント終了時の削除義務はありません）。
   * 取得レスポンスをキャッシュし、新規 API 呼び出しの代わりに再利用すること。
   * 取得結果から派生させたデータ（要約、抽出事実、分類、スコア、コンテンツハッシュ等）を保持することや、内部エクスポート（CSV/Excel）・バックアップに含めること。
   * ※ただし、**複数の顧客間でキャッシュ結果を共有する場合**は、事前に `support@tavily.com` へ確認する必要があります。
3. **Tavily への帰属表示（クレジット表記）なしでの結果表示**
   * 検索結果や派生コンテンツを表示する際、Tavily の規約上は Tavily や元ソースへのクレジット表示を必須とはしていません（※ただし、元サイト自身の規約が帰属表示を求めている場合は従う必要があります）。

---

## 5. Tavily API でやってはいけないこと（禁止事項）

Tavily の Terms of Service および AUP において、以下が禁止されています。

1. **API キー・アカウントの共有や不適切な露出**
   * アカウント情報や API キー（Agent Key を含む）を第三者に共有・譲渡・転売・貸与・提供すること。
   * ソースコードへのハードコードや、ブラウザ・モバイルアプリ・公開リポジトリ等へ API キーを露出させること。
2. **機密情報・保護対象データの送信**
   * 以下のセンシティブデータを API へアップロード・送信・処理させること（また、これらを体系的に収集・プロファイリングする目的で利用すること）：
     * オンラインアカウントのパスワード、認証資格情報（API キー、トークン、秘密鍵、秘密の質問と回答）
     * 政府発行 ID 番号（社会保障番号等）、ID のコピー、生体情報
     * HIPAA 対象の保護医療情報、健康保険情報、病歴・診断・治療に関する情報
     * 金融口座の認証情報、納税申告データ、信用報告書、PCI DSS 対象の決済カード情報、GLBA / FCRA 対象情報
     * 13 歳未満（EU では 16 歳未満）の児童に関する情報、および GDPR 等の特別カテゴリーデータ
3. **競合製品・競合 AI モデルの開発**
   * Tavily と競合する製品・サービスを構築するために本サービスへアクセスすること、または Tavily の AI 機能による出力を用いて競合する AI モデルを開発すること。
4. **無許可の自動抽出・リバースエンジニアリング・過負荷・身元偽装**
   * 本サービスで明示的に許可された方法（公式 API 経由の正当な利用）以外で、サービスや提供データをスクレイピング・ハーベスティング・インデックスすること。
   * サービスのソースコード・構造・アルゴリズム等をリバースエンジニアリング・逆コンパイル・解析すること。
   * 契約上限やレート制限を超えた過剰な API 呼び出し等によりサービスへ過負荷をかけることや、有害コードを送信すること。
   * 本サービスへのアクセス時に顧客やアプリケーションの身元を隠蔽（cloaking / concealing）すること。
5. **高リスクな自動意思決定・個人プロファイリング**
   * 雇用、医療、金融、法務、住宅、保険、社会保障などの高リスク領域や、個人に法的または同等に重大な影響を及ぼす判断について、人間の監視・検証なしに API 出力単独で自動決定を行うこと。
   * 顔認識等の生体識別によって個人を特定・再識別すること、匿名・仮名の個人を意図的に再識別すること、およびストーキング・晒し（doxxing）・ハラスメント・違法監視に利用すること。
6. **AI 生成出力の無検証利用・人間作成としての偽装**
   * Tavily の AI 機能で生成された出力を「人間が作成したもの」と偽って表現すること。
   * 出力の正確性・適法性・非侵害性を独自に検証（人間によるレビュー等）せずに依存・公開・配布すること。
7. **違法行為・権利侵害・悪意ある利用**
   * 取得元サイトや第三者の著作権・商標権・プライバシー権・パブリシティ権・秘密保持義務を侵害する利用。
   * スパム送信（CAN-SPAM 法違反等）、マルウェア・スパイウェア・アドウェア・ハッキング・不正アクセス・違法傍受、偽造品・盗品・危険物・制裁対象取引などの違法または有害な目的での利用。

---

## 6. 参照した公式ドキュメント・規約一覧

* **Tavily Platform Terms of Service**（Last updated: May 4, 2026）  
  https://tavily.com/terms
* **Tavily Acceptable Use Policy (AUP)**（Last updated: October 21, 2026）  
  https://www.tavily.com/acceptable-use-policy
* **Help Center: Storing, Caching & Retaining Output**（確認日: 2026-11-29 / 更新: Nov 2, 2026）  
  https://help.tavily.com/articles/1612400809-storing-caching-retaining-output
* **Help Center: Attribution & Third-Party Content Rights**（確認日: 2026-11-29 / 更新: Nov 2, 2026）  
  https://help.tavily.com/articles/4716869118-attribution-third-party-content-rights
* **Tavily Docs: Rate Limits**  
  https://docs.tavily.com/documentation/rate-limits
* **Tavily Docs: API Key Management**  
  https://docs.tavily.com/documentation/best-practices/api-key-management
* **Tavily Docs: Headers & Authentication**  
  https://docs.tavily.com/documentation/api-headers
* **Tavily Docs: Credits & Pricing**  
  https://docs.tavily.com/documentation/api-credits
* **Tavily Docs: Search API Reference (`POST /search`)**  
  https://docs.tavily.com/documentation/api-reference/endpoint/search
* **Tavily Docs: Extract API Reference (`POST /extract`)**  
  https://docs.tavily.com/documentation/api-reference/endpoint/extract

---

## 7. 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-11-29 | AI Agent | 技術資料 | 初版作成。Tavily 公式利用規約（Terms / AUP / Help Center / API Docs）との突合による Gemio Tavily ツールの準拠調査結果、および Tavily API の許可事項・禁止事項を整理。 |
