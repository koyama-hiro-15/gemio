# 🧩 Gemio Skills & カスタムツール拡張マニュアル

**作成日:** 2026年11月14日  
**最終更新日:** 2026年12月30日  
**ステータス:** 運用中  
**対象システム:** Skills管理・拡張ツール・ガバナンス基盤・`/tools` 管理UI (`src/gemio/core/skills/`, `src/gemio/core/tools/`, `src/gemio/app/`, `src/gemio/tui/screens/tools.py`, `src/gemio/project/base.py`)  

### 【要約】
本マニュアルは、ユーザー共通（`~/.gemio/`）およびプロジェクト直下（`<project_root>/.gemio/`）のディレクトリを使用して、専門ワークフロー・規約を定義する **Skills（`skills/`）**、独自のPython関数や外部API連携ツールをAIツールとして追加する **カスタムツール（`tools/`）**、実行時ガバナンス基盤（`ToolPolicy`・承認連動・統一サーキットブレーカー・`ToolRuntimeContext`・シークレット管理・クォータ・Spotlighting）、`/tools` 管理画面、および実験的機能 **動的ツールセット（`--dynamic-tools`）** の使い方とセキュリティ仕様を解説するガイドです。

---

## 目次
1. [拡張機能の全体像と `.gemio/` ディレクトリ構成](#1-拡張機能の全体像と-gemio-ディレクトリ構成)
2. [Skills（専門手順・規約の段階的開示）](#2-skills専門手順規約の段階的開示)
   - [2.1 Skillsの仕組み（Progressive Disclosure）](#21-skillsの仕組みprogressive-disclosure)
   - [2.2 `SKILL.md` の配置ルールと作成方法](#22-skillmd-の配置ルールと作成方法)
   - [2.3 フロントマター仕様と実践テンプレート](#23-フロントマター仕様と実践テンプレート)
3. [カスタムツール（独自・外部連携ツールの追加）](#3-カスタムツール独自外部連携ツールの追加)
   - [3.1 カスタムツールの配置ルール・信頼検証（TOFU）と読み込み仕様](#31-カスタムツールの配置ルール信頼検証tofuと読み込み仕様)
   - [3.2 3つの定義スタイル（シンプル形式 / Toolset形式）](#32-3つの定義スタイルシンプル形式--toolset形式)
   - [3.3 AIが使いやすいツール関数（型ヒント・Docstring）の書き方](#33-aiが使いやすいツール関数型ヒントdocstringの書き方)
   - [3.4 ツールポリシー（`ToolPolicy`）・実行コンテキスト・シークレット・外部API向け指針](#34-ツールポリシーtoolpolicy実行コンテキストシークレット外部api向け指針)
4. [動的ツールセット機能（`--dynamic-tools` / Experimental）](#4-動的ツールセット機能--dynamic-tools--experimental)
   - [4.1 動的ツールセットの仕組みとメリット](#41-動的ツールセットの仕組みとメリット)
   - [4.2 標準ツールセット名一覧](#42-標準ツールセット名一覧)
   - [4.3 Skills（`recommended_toolsets`）との連動](#43-skillsrecommended_toolsetsとの連動)
5. [`/tools` コマンドによるツールセット管理](#5-tools-コマンドによるツールセット管理)
6. [セキュリティと保護仕様（必読）](#6-セキュリティと保護仕様必読)
7. [トラブルシューティング](#7-トラブルシューティング)
8. [更新履歴](#8-更新履歴)

---

## 1. 拡張機能の全体像と `.gemio/` ディレクトリ構成

ユーザー共通で全プロジェクトに適用したい汎用ツール・手順はホーム配下の **`~/.gemio/`** に、特定のプロジェクト固有の機能はプロジェクトルート直下の **`.gemio/`** に配置して拡張できます（同名がある場合はプロジェクト側が優先して上書きします）。

```text
~/ (ユーザーホーム: 全プロジェクト共通)
└── .gemio/
    ├── skills/                        # ① 共通 Skills（Markdown手順書）
    ├── tools/                         # ② 共通カスタムツール（Pythonモジュール）
    └── trusted_project_tools.json     # ③ プロジェクトローカルツールのTOFU信頼ハッシュ記録

your_project/ (プロジェクト固有)
├── .gemio/
│   ├── skills/                        # ① Skills（専門手順書・規約）格納用
│   │   ├── python-review/
│   │   │   └── SKILL.md               #    1フォルダにつき1つの SKILL.md を配置
│   │   └── doc-writing/
│   │       └── SKILL.md
│   │
│   └── tools/                         # ② カスタムツール（Pythonモジュール）格納用
│       ├── text_utils.py              #    公開リスト agent_tools または TOOLSET(S) を定義
│       └── schema_validator.py
├── src/
└── tests/
```

| 機能 | 配置パス（優先順：下ほど優先） | 主な用途 | 読み込みタイミング・検証 |
| :--- | :--- | :--- | :--- |
| **Skills** | 1. パッケージ標準組み込み<br>2. `~/.gemio/skills/<名>/SKILL.md`<br>3. `.gemio/skills/<名>/SKILL.md` | コーディング規約、設計ルール、テスト手順、ドキュメント書式などの定型ワークフロー定義 | 起動時は「名前＋1行説明」のみ登録。AIが `activate_skill` を呼んだ時点で本文を遅延ロード |
| **カスタムツール** | 1. `~/.gemio/tools/<名>.py`<br>2. `.gemio/tools/<名>.py` | 固有フォーマット検証、定型処理、外部API連携ツール等のPython関数提供 | `~/.gemio/tools/` は起動時ロード。<br>`.gemio/tools/` は初回・変更時に事前確認（TOFU）後にロード |
| **動的ツールセット** | CLI起動時 `--dynamic-tools` 指定 | 多数のツールがある環境での初期コンテキスト（スキーマトークン）節約 | AIが `request_tools` を呼んだ時点で対象ツールセットを有効化 |

---

## 2. Skills（専門手順・規約の段階的開示）

### 2.1 Skillsの仕組み（Progressive Disclosure）
長い規約ドキュメントを最初からすべてシステムプロンプトに入れてしまうと、関係ない雑談や別作業のときにも毎ターン大量のトークンを消費してしまいます。

Gemioの **Skills** は **段階的開示（Progressive Disclosure）** 方式を採用しています：
1. **起動時（軽量カタログのみ）**: 各 `SKILL.md` の先頭にあるメタデータ（`name` と `description`）だけを読み取り、システムプロンプトの `【利用可能なSkills】` 一覧に数行だけ掲載します（登録スキルが0件の場合は一覧も `activate_skill` ツールも一切追加されません）。
2. **作業開始時（オンデマンド有効化）**: ユーザーの指示に関連するスキルがあるとAIが判断すると、AI自身がメタツール **`activate_skill(skill_name="...")`** を呼び出します。
3. **直後のステップから即時適用**: 有効化されたスキルの Markdown 本文がシステムプロンプトの `【有効化中のSkills（適用手順）】` セクションに注入され、直後のループからその手順に従って作業が遂行されます。
4. **セッションリセット時**: `/clear`（`/reset`, `/new`）を実行すると、有効化されていたスキルは自動的に解除され初期の軽量状態に戻ります。

---

### 2.2 `SKILL.md` の配置ルールと作成方法

* **配置場所**:
  * **ユーザー共通（全プロジェクト）**: `~/.gemio/skills/<フォルダ名>/SKILL.md`
  * **プロジェクト固有**: `<プロジェクトルート>/.gemio/skills/<フォルダ名>/SKILL.md`
  * ファイル名は必ず大文字の **`SKILL.md`** にしてください。
  * **1階層のみ**走査されます（サブフォルダのさらに奥にあるファイルは走査されません）。
  * `.`（ドット）や `_`（アンダースコア）で始まるフォルダ名（例: `_draft/`）、シンボリックリンク、および **256 KB を超えるファイル**は安全のため自動的にスキップされます。
  * 同名スキルがある場合は **パッケージ標準 ＜ `~/.gemio/skills/` ＜ `<project_root>/.gemio/skills/`** の順に上書き優先されます。

---

### 2.3 フロントマター仕様と実践テンプレート

`SKILL.md` の先頭には `---` で囲まれた軽量YAMLフロントマターを記述し、その下にAIへ伝える具体的な手順を Markdown で記述します。

#### フロントマターの項目
| キー名 | 必須 | 説明 |
| :--- | :---: | :--- |
| **`name`** | 任意 | スキルの識別名（省略時は親フォルダ名がそのままスキル名になります）。 |
| **`description`** | 推奨 | **いつこのスキルを使うべきか**をAIが判断するための1行説明（省略時は本文の最初の非空行の先頭160文字が使われます）。 |
| **`recommended_toolsets`**<br>*(別名: `toolsets`)* | 任意 | `--dynamic-tools` 利用時に、このスキルの有効化と同時に自動有効化したいツールセット名のリスト（`[a, b]` のインライン配列、カンマ区切り、または `- item` の箇条書きリストに対応）。 |

#### 実践テンプレート例：`.gemio/skills/api-endpoint-impl/SKILL.md`
```markdown
---
name: "api-endpoint-impl"
description: "バックエンドの新しいREST APIエンドポイントを実装・修正する際に適用する規約と検証手順"
recommended_toolsets:
  - project_explore
  - project_read
  - project_write
  - sandbox
---

# REST API エンドポイント実装手順

新しいAPIエンドポイントを追加・変更する際は、必ず以下の規約と手順に従ってください。

## 1. 実装規約
- ルーティング定義は `src/api/routes/` 配下に配置し、ビジネスロジックは `src/services/` に分離すること。
- リクエストおよびレスポンスの型定義（Pydanticスキーマ）を `src/schemas/` に明記すること。
- エラー応答は共通例外ハンドラを通し、生のスタックトレースを返さないこと。

## 2. 必須の検証ステップ
1. Pythonファイル変更後、必ず `syntax_check` ツールで構文エラーがないことを確認する。
2. `tests/api/` に対応する正常系・異常系（400 / 404）の単体テストを追加する。
3. 開発者モード（`--dev`）の場合は `run_sandbox_command` で `pytest tests/api/` を実行し、全件パスすることを確認する。
```

---

## 3. カスタムツール（独自・外部連携ツールの追加）

### 3.1 カスタムツールの配置ルール・信頼検証（TOFU）と読み込み仕様

ユーザー共通の **`~/.gemio/tools/`** またはプロジェクト直下の **`.gemio/tools/`** フォルダに `.py` ファイルを配置すると、AIが Function Calling で呼び出せるツールとして登録されます。

* **配置場所**:
  * **ユーザー共通（全プロジェクト）**: `~/.gemio/tools/*.py`（信頼領域として起動時に自動ロード）
  * **プロジェクト固有**: `<プロジェクトルート>/.gemio/tools/*.py`（**TOFU信頼検証の対象**）
* **プロジェクトローカルツールの信頼検証（TOFU: Trust On First Use）**:
  * `<project_root>/.gemio/tools/*.py` は、Gemio 起動直後には Python コードを実行（`exec_module()`）せず、SHA-256 ハッシュとコード先頭プレビューのみをスキャンします。
  * 初回検出時またはファイル内容の変更（ハッシュ不一致）を検知した場合は、オンボーディング画面（`ProjectToolsTrustModal`）でコード内容とハッシュを提示し、**ユーザーが「信頼して読み込む」を承認したモジュールのみをインポート**します。
  * 一度信頼したハッシュは `~/.gemio/trusted_project_tools.json` に記録され、変更がない限り次回からは確認なしで自動ロードされます。起動時に読み込まなかったモジュールも、後から `/tools` 画面で承認・ロードできます。
* **自動スキップ対象**:
  * `_`（アンダースコア）で始まるファイル（例: `_helpers.py` ── 共通ヘルパーモジュールの分離に利用できます）
  * シンボリックリンク
  * **512 KB** を超えるファイル
* **サードパーティパッケージ（仮想環境）の利用**:
  * 拡張ツールモジュールは **Gemio 本体が起動している Python 環境** 内でインポートされます。外部パッケージ（例：APIクライアントライブラリ等）を `import` する場合は、Gemio を実行している仮想環境（venv）へ `pip install` してください。パッケージ不足時は物理パスを露出せず警告メッセージを通知して安全にスキップされます。

---

### 3.2 3つの定義スタイル（シンプル形式 / Toolset形式）

モジュール内で公開する変数名に応じて、3通りの書き方が選べます。

#### スタイル1：`agent_tools` リストで公開する（最もシンプル・推奨）
関数を定義して `agent_tools = [...]` に並べるだけで、`ext_<ファイル名>` という名前のツールセットとして登録されます。モジュールの先頭 Docstring の1行目がツールセットの説明になります。

```python
"""プロジェクト固有のテキスト・識別子変換ユーティリティ"""

import hashlib


def generate_short_id(prefix: str, raw_key: str) -> str:
    """
    プレフィックスと元文字列から仕様準拠の短縮IDを生成します。

    Args:
        prefix: IDの先頭に付与する種別プレフィックス（例: "usr", "ord"）。
        raw_key: ハッシュ元の文字列。

    Returns:
        "<prefix>_<8桁16進ハッシュ>" 形式の識別子文字列。
    """
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:8]
    return f"{prefix.strip()}_{digest}"


agent_tools = [
    generate_short_id,
]
```

#### スタイル2：`TOOLSET` でツールセット名や `always_active` を明示指定する
`--dynamic-tools` 使用時のツールセット名を自分で決めたい場合や、常時有効（`always_active=True`）にしたい場合は `Toolset.from_callables()` を使用します。

```python
from gemio.core.tools import Toolset


def check_naming_rule(identifier: str) -> str:
    """指定された識別子がスネークケース命名規約に準拠しているか検査します。"""
    if identifier.islower() and " " not in identifier:
        return f"OK: '{identifier}' は命名規約に準拠しています。"
    return f"[ERROR] '{identifier}' は小文字スネークケースにしてください。"


TOOLSET = Toolset.from_callables(
    name="naming_checker",
    description="識別子の命名規約を検証するカスタムツールセット",
    funcs=[check_naming_rule],
    always_active=False,
)
```

#### スタイル3：`TOOLSETS` で1ファイルから複数のツールセットを公開する
1つの `.py` ファイル内で `TOOLSETS = [toolset_a, toolset_b]` のように `Toolset` のリストを定義すると、複数のツールセットを一括登録できます。

---

### 3.3 AIが使いやすいツール関数（型ヒント・Docstring）の書き方

Gemini API の Function Calling スキーマは、Python関数のシグネチャと Docstring から自動生成されます。以下のポイントを守るとAIの呼び出し精度が大幅に向上します。

1. **引数と戻り値に明確な型ヒントを付ける**:
   `str`, `int`, `float`, `bool`, `list[str]` などのプリミティブで分かりやすい型を指定してください。
2. **Docstringの「最初の1行目」に簡潔な機能概要を書く**:
   動的ツールセットのカタログ表示では、Docstringの先頭1行目がツールの1行サマリとして自動抽出されます。続けて `Args:` と `Returns:` を記載してください。
3. **想定内のエラーは例外を送出せず `[ERROR] ...` の文字列で返す**:
   入力値エラーなどで例外を投げると処理が中断しやすくなります。`"[ERROR] 指定された形式が正しくありません: ..."` のように文字列で返すと、AIがエラー理由を読んで自律的に引数を修正・再試行できます。

---

### 3.4 ツールポリシー（`ToolPolicy`）・実行コンテキスト・シークレット・外部API向け指針

Gemio の拡張ツールは、`Project` / `DeveloperProject` と同等の実行時ガバナンス基盤（承認連動・統一サーキットブレーカー・呼び出し回数上限・シークレット隔離・Spotlighting 出力保護）によって保護されます。

#### (1) 4段階の承認リスク区分（`ApprovalRequirement`）
| リスク区分 | `NORMAL` | `EDIT` | `TRUST` | 用途 |
| :--- | :---: | :---: | :---: | :--- |
| **`READ_ONLY`** | 自動 | 自動 | 自動 | 副作用のない純粋な読み取り・計算ツール（明示指定が必要） |
| **`WRITE_LOCAL`** *(既定)* | **確認** | 自動 | 自動 | ローカル変更ツール、および **`agent_tools = [...]` 等でポリシー未指定の全拡張ツール** |
| **`HIGH_RISK`** | **確認** | **確認** | 自動 | 削除・ローカルコマンド実行相当の高リスクツール |
| **`EXTERNAL_EGRESS`** | **確認** | **確認** | **確認** | **外部API通信・Web検索・課金系ツール（`TRUST` モードでも常に送信引数全文を確認）** |

> **安全側のデフォルト**: 拡張ツールで `ToolPolicy` を明記しない場合は自動的に **`WRITE_LOCAL`** として扱われ、`NORMAL` モード時に実行前承認が入ります。また、いずれの保護対象ツールでもユーザーが拒否（`n`）すると**統一サーキットブレーカー**が保留状態となり、AIが `ask_user` やテキスト応答を経ずに別ツール（`write_file` や別拡張ツール）を強行しようとした場合に即座に強制遮断されます。

#### (2) `ToolPolicy` と `Toolset` の高度な設定例
外部 API 連携ツール等を定義する際は、以下のように宣言的ポリシー・シークレット要件・固有プロンプトを設定できます：

```python
from gemio.core.tools import (
    ApprovalRequirement,
    ToolPolicy,
    Toolset,
    get_current_tool_context,
)


def _validate_query(args: dict) -> str | None:
    q = str(args.get("query", ""))
    if len(q) > 600:
        return "[SECURITY_BLOCK] クエリが長すぎます。要点を絞った短い質問にしてください。"
    return None


def my_external_query(query: str) -> str:
    """外部サービスへ問い合わせを実行します。"""
    ctx = get_current_tool_context()
    ctx.check_cancelled()  # Esc によるターン中断を即座に検知
    api_key = ctx.get_secret("MY_SERVICE_API_KEY")  # required_secrets に宣言したキーのみ取得可
    ctx.emit_log(f"Querying external service: {query}")
    # ... タイムアウト付きで通信処理 ...
    return "取得結果"


TOOLSET = Toolset.from_callables(
    name="my_service",
    description="外部サービス連携ツールセット",
    funcs=[my_external_query],
    default_policy=ToolPolicy(
        approval=ApprovalRequirement.EXTERNAL_EGRESS,
        preflight_validator=_validate_query,
        default_max_calls_per_turn=5,
        max_output_chars=12000,
        sanitize_output=True,
        wrap_as_untrusted_external=True,
        untrusted_source_label="external_api",
    ),
    required_secrets=("MY_SERVICE_API_KEY",),
    system_instruction=(
        "【my_service 利用ルール】\n"
        "- ローカルパスや機密・非公開情報をクエリに含めず、一般用語に抽象化して検索してください。"
    ),
)
```

#### (3) `ToolRuntimeContext`（`get_current_tool_context()`）で使える機能
Gemini API への Function Calling スキーマに内部オブジェクトを露出させないため、実行時コンテキストは `ContextVar` 経由で取得します：
* `ctx.check_cancelled()` / `ctx.is_cancelled()`: ユーザーが `Esc` でターンを中断した場合に即座に `AgentExecutionAborted` を送出します。ネットワーク通信ループ等の前後で必ず呼び出してください。
* `ctx.emit_log(message, category=...)`: TUI の折りたたみログ（`ActivityGroup`）へ経過を出力します。
* `ctx.get_secret(key_name)`: `Toolset.required_secrets` で宣言したキーのみを取得します（未宣言キーへのアクセスは `PermissionError`）。環境変数に未設定の場合は実行前に自動で **`SecretInputModal`** が開き、ユーザーがマスク入力した値をメモリ内のみで安全に受け渡します（ディスクやサンドボックス子プロセスへは渡りません）。

#### (4) `--dev`（開発者モード）環境を考慮した外部通信ツールの実装指針
* 外部通信には必ず明示的なタイムアウト（15〜30 秒等）を設定してください。
* 開発者モード（`--dev`）でも Gemio 本体はホストOS側で動作しシェル実行のみ `docker exec` でコンテナへ委譲されるため、Docker コンテナが `--network none`（完全オフライン）であってもホスト側から外部ツールを安全に実行できます。
* 万一ホスト環境側でオフライン等により通信できない場合は、スタックトレースや環境パスを露出させず「外部ネットワークに接続できません」等の明確な `[ERROR]` 文字列を返してください。またプロジェクトの `.gemio/` をコンテナへマウントする場合は `:ro`（読み取り専用）マウントを推奨します。

#### (5) 公式リファレンス実装（`examples/tools/tavily_search.py`）
`examples/tools/` 配下に、上記ガバナンス設計と標準ライブラリのみで実装された **Tavily Search / Extract API 連携ツール**（`tavily_search.py`）および導入ガイド（`README.md`）を用意しています。`~/.gemio/tools/` 等へコピーするだけで `TAVILY_API_KEY` によるリアルタイム Web 検索・本文抽出を安全に導入できます。

---

## 4. 動的ツールセット機能（`--dynamic-tools` / Experimental）

### 4.1 動的ツールセットの仕組みとメリット
通常モード（デフォルト）では、標準ツールとカスタムツールのすべての関数スキーマが最初からAIに渡されます。しかしカスタムツールを大量に追加すると、毎ターンの関数定義だけで多くのコンテキストトークンを消費します。

起動時に **`--dynamic-tools`** オプションを指定すると、以下のオンデマンド方式に切り替わります：

```bash
python -m gemio . --dev --dynamic-tools
```

1. **初期状態**: 常時有効（`always_active=True`）の基本ツール（`ask_user`, `get_current_datetime`）と、ツール要求用メタツール **`request_tools`**（およびスキルがある場合は `activate_skill`）のみがAPIスキーマに渡されます。
2. **軽量カタログの提示**: システムプロンプトに各ツールセットと所属ツールの1行サマリ（`[要リクエスト]` 状態）が掲載されます。
3. **オンデマンド有効化**: AIがファイル探索や編集を行う必要が生じた際、先に `request_tools(toolsets=["project_explore", "project_read"])` 等を呼び出し、直後のステップから対象ツールが利用可能になります。
4. **リセット**: `/clear` を実行すると、動的に有効化されたツール状態も初期の最小構成へリセットされます。

---

### 4.2 標準ツールセット名一覧

`SKILL.md` の `recommended_toolsets` 等で指定できる組み込みツールセット名の一覧です。

| ツールセット名 | 初期状態 (`--dynamic-tools` 時) | 含まれるツール関数 |
| :--- | :---: | :--- |
| **`datetime`** | 常時有効 (`always_active`) | `get_current_datetime` |
| **`project_interaction`** | 常時有効 (`always_active`) | `ask_user` |
| **`project_explore`** | 要リクエスト | `get_structure`, `find_files`, `search_text`, `count_lines` |
| **`project_read`** | 要リクエスト | `read_file`, `read_file_tail`, `read_files_batch`, `syntax_check` |
| **`project_write`** | 要リクエスト | `write_file`, `append_file`, `search_and_replace_file`, `create_directory`, `rename_path`, `copy_file`, `delete_path` |
| **`sandbox`** *(※`--dev` 時のみ)* | 要リクエスト | `run_sandbox_command` |
| **`ext_<ファイル名>`** *(※カスタム)* | デフォルトは要リクエスト | `~/.gemio/tools/` または `.gemio/tools/` で `agent_tools` 公開した関数群 |

---

### 4.3 Skills（`recommended_toolsets`）との連動
`--dynamic-tools` 有効時に、AIが `activate_skill` でスキルを有効化すると、そのスキルのフロントマター `recommended_toolsets` に記載されているツールセットも**同時に一括で自動有効化**されます。これにより、`request_tools` と `activate_skill` を別々に呼ぶ往復ターンを節約できます。

---

## 5. `/tools` コマンドによるツールセット管理

対話中に **`/tools`**（または `Ctrl+P` コマンドパレットから `Tools`）を実行すると、登録済みツールセット管理画面（`ToolsModal`）が開きます。

* **有効/無効（ON/OFF）の即時切り替え**: コマンド `/tools enable <名前>` / `/tools disable <名前>` または一覧画面のボタンで、不要な外部ツールをいつでも無効化できます（無効化中は AI にスキーマや固有プロンプトも公開されません）。
* **APIキー（シークレット）の設定・削除**: `required_secrets` を持つツールセットについて、マスク入力画面からセッション中のメモリ内シークレットを登録・解除できます。
* **呼び出し回数上限（クォータ）の上書き**: `ToolPolicy` で設定された 1ターンあたり／セッションあたりの上限回数をユーザー側で上書き変更したり、既定値へリセットしたりできます。なお、実行中に上限へ達した際は確認モーダル（`ToolQuotaModal`）が表示され、追加回数を許可するか、その場で打ち切って回答をまとめさせるかを選択できます。
* **未承認ツールの後から読み込み**: 起動時に読み込みを見送ったプロジェクトローカル `.gemio/tools/*.py` があれば、ここから再度内容を確認してロードできます。

---

## 6. セキュリティと保護仕様（必読）

### 🔒 1. AIによる `.gemio/` 書き換えのハードブロック
AIが自分のルール（Skills）や実行コード（カスタムツール）を勝手に書き換えて権限昇格やガードレール回避を行うことを防ぐため、`Project` クラスのセキュリティガードレールにより **`.gemio/` 配下へのAIからのファイル作成・上書き・リネーム・削除は承認モード（`--trust` 含む）を問わず常時ブロック**されています。`.gemio/` 内のファイルは必ず人間がエディタで作成・編集してください。

### ⚠️ 2. 未知の外部リポジトリにおける `.gemio/tools/` の注意点と TOFU 保護
**カスタムツール（`.gemio/tools/*.py`）は、Gemio本体と同じPythonプロセス上でインポート・実行されます。**
`.gemio/tools/*.py` 内のPythonコードは Gemio 本体と同じホストOS上のPythonプロセスで動作します（開発者モードの `--dev` でも本体はホスト側で起動されます）。
* Gemio はプロジェクトローカルの `.gemio/tools/*.py` を起動時にそのまま実行せず、**初回検出時およびファイル改変時に事前確認モーダル（`ProjectToolsTrustModal`）を表示してコード先頭プレビューと SHA-256 を確認する（TOFU）仕組み**を備えています。
* 信頼できない第三者のリポジトリを開く際は、内容を十分確認するまで「読み込まない (Esc)」を選択してください（信頼済みレコードはリポジトリ外の `~/.gemio/trusted_project_tools.json` に保護保存されます）。

### 🐳 3. Dockerサンドボックス利用時の `:ro` マウント保護
開発者モード（`--dev`）でコンテナ内のシェルコマンド（`run_sandbox_command`）を使用する場合、コンテナ内のシェル経由で `.gemio/` が書き換えられるのを防ぐため、`compose.yaml` 等で `.gemio` を読み取り専用（`:ro`）マウントにすることを推奨します（未設定の場合は `/sandbox` 診断パネルで `🟡 注意` として案内されます）。

```yaml
    volumes:
      - .:/app
      - ./.gemio:/app/.gemio:ro
```

### 🕵️ 4. ローカル環境情報（物理パス）の完全秘匿
Skills やカスタムツールのローダーは、ホストOSの絶対パスやOSユーザー名がAIプロンプトや外部APIへ漏洩しないよう、物理ファイルパス属性を一切保持せず、読み込みエラー時の警告・応答メッセージからも物理パスを完全に除去（サニタイズ）して論理名のみを通知します。

---

## 7. トラブルシューティング

### Q1. `.gemio/skills/` や `~/.gemio/skills/` にMarkdownファイルを置いたのに認識されません。
* **A.** ファイル名が正確に **`SKILL.md`**（大文字）になっており、`skills/<スキルフォルダ名>/SKILL.md` の階層に配置されているか確認してください（`skills/SKILL.md` のように直置きされたファイルや、`.`・`_` 始まりのフォルダ、シンボリックリンクは読み込まれません）。また、追加後はGemioを再起動してください。

### Q2. `tools/` に追加したPythonツールが呼び出せません。
* **A.** 以下を確認してください：
  1. プロジェクトローカル（`.gemio/tools/`）の場合、起動時の信頼確認モーダルで読み込む選択をしたか（または `/tools` 画面の `[未承認ツール読込]` に残っていないか）。
  2. `/tools` 画面で対象ツールセットが `OFF` になっていないか。
  3. モジュールのトップレベルに `agent_tools = [...]`、`TOOLSET = ...`、または `TOOLSETS = [...]` のいずれかが定義されているか。
  4. ファイル名が `_`（アンダースコア）で始まっていないか。
  5. 起動直後に不足パッケージや読み込み失敗の警告メッセージが出ていないか（外部ライブラリを使う場合は、Gemio が動いている仮想環境にインストールされているか確認してください）。

---

## 8. 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-11-14 | AI Agent | 運用中 | 初版作成。Skills（`.gemio/skills/`）、カスタムツール（`.gemio/tools/`）、動的ツールセット（`--dynamic-tools`）の仕様・テンプレート・セキュリティ保護ルールを策定。 |
| 2026-11-25 | AI Agent | 運用中 | `#019` 実装に伴い、`~/.gemio/{tools,skills}/` グローバル配置、`.gemio/tools/` の TOFU 信頼検証、`ToolPolicy`（4段階リスク区分・クォータ・Spotlighting）、`ToolRuntimeContext`、オンデマンドシークレット管理、および `/tools` 管理 UI の仕様を反映。 |
| 2026-11-28 | AI Agent | 運用中 | `#020` 実装に伴い、外部API連携の公式リファレンス実装（`examples/tools/tavily_search.py` / `README.md`）の案内を追記。 |
| 2026-12-07 | AI Agent | 運用中 | `#022`（`in_container` モード廃止）に伴い、開発者モードにおけるホスト側実行前提の説明を同期。 |
| 2026-12-23 | AI Agent | 運用中 | ツール仕様改修（`get_current_datetime` 統合、`preview_file` 廃止）に伴い、動的ツールセット初期構成および標準ツールセット一覧（`datetime`, `project_read`）を最新構成へ更新。 |
| 2026-12-29 | AI Agent | 運用中 | `project_read` ツールセットに末尾読み込み専用ツール `read_file_tail` を追加し、一覧表を同期。 |
| 2026-12-30 | AI Agent | 運用中 | 未使用の `get_file_metadata` を廃止し、代替の行数集計ツール `count_lines` を `project_explore` ツールセットへ反映。 |
| 2026-12-30 | AI Agent | 運用中 | `project_write` ツールセットに既存ファイル末尾への追記専用ツール `append_file` を追加し、一覧表を同期。 |
