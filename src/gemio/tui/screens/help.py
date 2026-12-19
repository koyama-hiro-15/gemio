"""
タブ切り替え式の操作ガイド & コマンド一覧モーダル（HelpModal）モジュール。
"""

from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Markdown, Static, TabPane, TabbedContent

_KEYBINDINGS_MD = """\
### キーボードショートカット一覧

| 操作 | キーバインド | 説明 |
| :--- | :--- | :--- |
| **プロンプト送信** | `Ctrl+J` | 入力欄のプロンプトまたはコマンドを送信します |
| **改行** | `Enter` | 入力欄内で新しい行を挿入します |
| **入力欄全クリア** | `F7` ➔ `Backspace` | 全テキストを選択して消去します |
| **元に戻す / やり直し** | `Ctrl+Z` / `Ctrl+Y` | 入力欄のテキスト編集を Undo / Redo します |
| **入力欄へ移動** | `F4` | タイムライン閲覧中などにプロンプト入力欄へフォーカスを戻します |
| **ログ上下スクロール** | `PageUp` / `PageDown` | 入力欄にフォーカスしたまま過去ログをスクロールします |
| **フォーカス移動** | `Tab` / `Shift+Tab` | 入力欄・タイムライン・折りたたみ要素間を移動します |
| **実行中ターンの中断** | `Esc` *(AI処理中)* | **アプリを終了せず**、現在のターンと子プロセスのみを停止します |
| **テキストのコピー** | `[Copy]` ボタン / `/cp` | 各カードの `[Copy]` ボタンまたは `/copy` (`/cp`) でコピーします |
| **リンク操作** | 回答内リンクをクリック | アドレス表示・コピー・ブラウザ起動・ローカルファイルプレビュー等を選択します |
| **画面の再描画・復旧** | `Ctrl+L` / `F8` / `/redraw` | 表示崩れが起きた際に画面を再初期化して再描画します（Footerクリック可） |
| **コマンドパレット** | `Ctrl+P` | 全コマンド・モデル切替・設定変更を検索して実行します |
| **クイック機能** | `F1`: ヘルプ / `F2`: モデル / `F3`: 承認切替 / `F4`: 入力欄 | ワンキーで各種画面・切替・フォーカス移動を行います |
| **終了** | `Ctrl+Q` | Gemio TUI を安全に終了します |
"""

_COMMANDS_MD = """\
### スラッシュコマンド一覧

* **`/help`** (`/h`, `help`, `/info`) — このヘルプ画面を表示します。
* **`/model [名前]`** — AIモデル選択モーダルを開きます（例: `/model neon`, `/model carbon`, `/model 3.8` の直接指定も可）。モーダル内ではリアルタイムのファジー検索・候補選択・モデル名直接入力ができます。
* **`/thinking [深度]`** (`/think`) — 思考の深度（Thinking Depth）を設定します。引数なしで独立した思考深度選択モーダルを開きます。指定可能: `auto`, `minimal`, `low`, `medium`, `high`, `xhigh`（OpenAI 互換では `none` / `max` も指定可）。
* **`/edit [on|off]`** — エディットモード（作成・編集は自動承認、削除とコマンド実行は都度確認）を切り替えます。
* **`/trust [on|off]`** (`/auto`) — トラストモード（事前同意の上で変更操作を自動承認）を切り替えます。
* **`/sandbox`** (`/status`, `/container`) — サンドボックス環境設定およびマウント保護状態（`ls -la` 相当）を診断します。
* **`/tokens`** (`/usage`, `/token`) — 現在のコンテキスト健全性と累積トークン消費量の内訳を表示します。
* **`/clear [--all|-a]`** (`/reset`, `/new`) — 会話履歴とトークン統計をリセットします（`--all` 指定時は作業前提資料も破棄）。
* **`/tools [enable <名> | disable <名>]`** (`/tool`) — 登録済みツールセットの有効/無効切替、APIキー設定、回数上限の管理画面を開きます。
* **`/materials [clear | rm <id>]`** (`/mat`) — 作業前提資料の一覧閲覧・手動追加・削除・全クリアを行う管理画面を開きます。
* **`/copy`** (`/cp`) — 直近の AI 回答をクリップボードへコピーします。
* **`/redraw`** (`/refresh`) — 画面を再初期化して再描画します（表示崩れの復旧用。AI処理中も実行可）。
* **`/compact [残すターン数]`** — 古い対話ターン群を構造化サマリへ要約圧縮します（デフォルトは直近2ターン維持）。
* **`/rewind [ターン数]`** (`/undo`) — 直近の対話ターンを指定数だけ巻き戻してタイムラインから除去します。
* **`/exit`** (`exit`, `quit`) — セッションを終了します。
"""

_SAFETY_MD = """\
### 動作モード・3段階承認・保護ガードレール

1. **2つの動作モード**:
   * **基本モード (`STD`)**: 外部プロセスを一切起動せず、プロジェクト配下のファイル操作と Python 静的構文チェックのみを行います。
   * **開発者モード (`DEV` / `--dev`)**: 安全性が検証された Docker / Dev Container サンドボックス内でのみシェルコマンドを実行します。
2. **3段階の承認モードと外部送信ツールの保護**:
   * **`NORMAL` (通常承認)**: すべてのファイル変更・削除・コマンド実行・拡張ツールで都度確認を行います。
   * **`EDIT` (エディット)**: 作成・編集・通常拡張は自動承認し、**ファイル削除・コマンド実行・外部送信は都度確認**します。
   * **`TRUST` (トラスト)**: 信頼済みプロジェクト向けにローカル変更等を自動承認します（※**外部送信・API課金系ツールは `TRUST` でも常に送信内容全文を確認**します）。
   * プロジェクト固有ツール（`.gemio/tools/*.py`）は初回・変更時に事前プレビュー承認（TOFU）を行います。ユーザー共通ツール・スキルは `~/.gemio/{tools,skills}/` に配置できます。
3. **作業前提資料 (`/materials`) と入力テキスト診断**:
   * `/materials`（または `/tokens` 画面内の `[資料管理]`）から、仕様メモや参照ドキュメントをセッションの「作業前提資料」として手動登録・管理できます（プロンプト先頭へ自動注入され、対話履歴本体を肥大化させません）。
   * 登録時のテキストはリアルタイム診断され、APIキー・秘密鍵等の機密情報を含む場合は登録がブロックされ、不可視文字や制御トークンはワンクリックで無害化できます。
4. **承認確認時の4つの選択**:
   * `Y`: 許可 / `N`: 拒否 / `A` (`Esc`): 作業を強制中止(Abort) / `K`: プロセス即時終了(Kill)
   * ※ 拒否後に AI が相談なく変更を強行しようとした場合、**サーキットブレーカー**により自動遮断されます。
5. **常時ハードブロックされる保護領域**:
   * `.env` 等の機密ファイル、秘密鍵、クラウド認証情報、`.git/`、既存 `.devcontainer/`、`.gemio/`、`*.egg-info/`。
"""


class HelpModal(ModalScreen[None]):
    """キー操作・コマンド一覧・安全仕様をタブ切り替えで閲覧できるヘルプモーダル。"""

    def __init__(self, initial_tab: str = "tab-keys") -> None:
        super().__init__()
        self.initial_tab = initial_tab

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog-large"):
            yield Static(
                "Gemio 操作ガイド & コマンドリファレンス (/help)",
                markup=False,
                classes="modal-title",
            )
            with TabbedContent(initial=self.initial_tab, id="help-tabs"):
                with TabPane("キー操作", id="tab-keys"):
                    with VerticalScroll(classes="modal-scroll-fill"):
                        yield Markdown(_KEYBINDINGS_MD, open_links=False)
                with TabPane("コマンド一覧", id="tab-commands"):
                    with VerticalScroll(classes="modal-scroll-fill"):
                        yield Markdown(_COMMANDS_MD, open_links=False)
                with TabPane("安全設計・承認", id="tab-safety"):
                    with VerticalScroll(classes="modal-scroll-fill"):
                        yield Markdown(_SAFETY_MD, open_links=False)
            with Horizontal(classes="modal-buttons"):
                yield Button("閉じる (Esc)", id="btn-close", variant="primary", compact=True)

    def on_key(self, event: events.Key) -> None:
        if event.key in {"escape", "f1", "q"}:
            event.stop()
            self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(None)


__all__ = [
    "HelpModal",
]
