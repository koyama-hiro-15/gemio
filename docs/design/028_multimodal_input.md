# #028 マルチモーダル入力機能（画像・PDF 添付） 設計書

**作成日:** 2026年12月25日  
**最終更新日:** 2026年12月25日  
**ステータス:** 実装完了（現行）  
**対象システム:** `src/gemio/core/llm_types.py`, `src/gemio/core/media.py`（新設）, `src/gemio/core/exceptions.py`, `src/gemio/core/client.py`, `src/gemio/core/openai_client.py`, `src/gemio/core/context/`, `src/gemio/core/agent.py`, `src/gemio/app/`, `src/gemio/tui/`, `tests/`（`tests/helpers/media_fixtures.py` 含む）  

### 【要約】
Gemio に画像（PNG / JPEG / WEBP / GIF）および PDF（`application/pdf`）のインライン添付入力機能を追加する。プロバイダ非依存の中立添付型 `MediaAttachment` を導入して Gemini / OpenAI 互換双方の SDK 境界で変換し、`/attach` コマンド・プロジェクト内外を移動可能なファイルピッカーモーダル・送信前添付バー・メタデータ＋外部アプリによるプレビュー、および履歴保持・`/compact` 統合・15MB サイズ上限ガードを一貫したセキュリティ境界の下で実現する。

---

## 1. 背景・目的とスコープ

### 1.1 背景と目的
* 現在の Gemio はテキストのみの対話（`ChatMessage.text: str`）に対応しており、UI スクリーンショット・エラー画面・設計図・PDF 仕様書などを直接 AI モデルへ渡して分析・相談することができない。
* 一方、Gemio がサポートする Google Gemini API および OpenAI Chat Completions API（ならびに VLM 対応の OpenAI 互換サーバー）はいずれも画像および PDF のインライン入力に対応している。
* 本設計では、Gemio の厳守規約（4 層単方向依存、SDK 1 ファイル局所化、ローカル物理パス秘匿、最小 `80×24` 端末互換、外部依存最小化）を損なうことなく、開発作業で実用性の高いマルチモーダル入力基盤を導入する。

### 1.2 スコープ（対象・対象外）
* **対象（本設計書で実装する範囲）**:
  1. **対象データ種別**: 画像（`image/png`, `image/jpeg`, `image/webp`, `image/gif`）および PDF（`application/pdf`）のインライン送信。
  2. **中立データ型とメディア検証基盤**: `MediaAttachment` の導入、標準ライブラリのみによるマジックバイト検証・画像解像度抽出・アニメーション GIF 判定。
  3. **SDK 境界変換**: `GenAIClient`（`types.Part.from_bytes`）および `OpenAICompatClient`（`image_url` / `file` content parts）の変換対応。
  4. **履歴・圧縮・サイズガード**: `ChatHistory` でのバイナリ保持、`/compact` 実行時のテキスト注記化とバイナリ破棄、1 ファイル 15MB・送信リクエスト合計 15MB の上限チェック。
  5. **入力・プレビュー UI**: `/attach` コマンド、プロジェクト内外へ移動可能なファイルピッカーモーダル、入力欄直上の送信前添付バー、過去ターン `UserMessageCard` の添付バッジ、および既存 `open_local_file_externally()` を流用した外部アプリプレビュー。
* **対象外（将来フェーズへ分離する範囲）**:
  * **AI が自律的に画像・PDF を読み込むツール**（別フェーズで Computer Use / コンピュータービジョン拡張と併せて設計・実装予定。ただし本設計の `MediaAttachment` は将来 `ToolResult` 等からもそのまま再利用できる汎用不変型として設計する）。
  * 動画・音声・Office 文書（`.docx`, `.xlsx`, `.pptx`）の直接添付またはテキスト抽出変換。
  * Gemini File API / OpenAI Files API による 15MB 超の大容量アップロード管理。
  * クリップボードからの画像直接貼り付け、および TUI 内への画像レンダリング（Unicode ハーフブロック / Sixel / Kitty Graphics 等）。
  * AI からのマルチモーダル出力（画像生成・TTS 等）。

---

## 2. 全体設計方針・アーキテクチャ制約

1. **4 層単方向依存の厳守**: `cli` ➔ `tui` ➔ `app` ➔ `project` ➔ `core` を維持する。`core` / `project` / `app` へ `textual` / `rich` をインポートしない。
2. **外部 SDK 依存の 1 ファイル局所化維持**: `google` は `src/gemio/core/client.py`、`openai` は `src/gemio/core/openai_client.py` のみに限定し、`tests/test_architecture_boundaries.py` の AST 境界ガードを維持する。
3. **外部ライブラリ追加ゼロ**: マジックバイト検証、PNG / JPEG / WEBP / GIF の解像度抽出、アニメーション GIF 判定、PDF ヘッダー検査はすべて Python 標準ライブラリのみで実装し、`Pillow` や `pypdf` 等の追加依存を増やさない。
4. **ローカル物理パスの完全秘匿**:
   * Core 層の `MediaAttachment`・`ChatMessage`・API 送信ペイロード（OpenAI の `file.filename` 含む）・ログ・エラーメッセージには**ファイル名（basename）のみ**を使用し、ローカル絶対パスやディレクトリ構造は一切含めない。
   * 外部プレビュー機能のためのローカルファイルパス参照は App / TUI 層のラッパー（`StagedAttachment` 等）のみに閉じ込め、Core 層へは渡さない。
5. **サイレントフォールバック禁止**: 非対応モデル・互換サーバーからの API エラーや、15MB サイズ上限超過時は、添付を勝手に落としてテキストのみ送信せず、明確なエラーを表示してターンを中断し、ステージング済み添付を保持・復元する。

---

## 3. Core 層詳細設計

### 3.1 中立データ型 (`src/gemio/core/llm_types.py`)

#### `MediaAttachment`（新規・不変データクラス）
将来の Computer Use / CV ツール（`ToolResult` への画像添付等）でも再利用できるよう、メッセージ種別に依存しない汎用・不変データクラスとして定義する。

```python
@dataclass(frozen=True)
class MediaAttachment:
    """
    プロバイダ中立のバイナリメディア添付を表す不変データクラス。
    ローカル物理パスは一切保持せず、表示用のファイル名（basename）のみを保持します。
    """

    mime_type: str
    data: bytes
    display_name: str
    width: int | None = None
    height: int | None = None
    is_animated: bool = False
```

* **`__post_init__` の検証**:
  * `mime_type`: 前後空白除去＋小文字化し、空文字列を拒否。
  * `data`: `bytes` 型かつ非空（`len(data) > 0`）であることを検証。
  * `display_name`: `Path(display_name).name` 等でパス区切り（`/`・`\`）を除去した安全なファイル名のみに正規化し、空の場合は MIME に応じた既定名（例: `attachment.png`）を補完。
* **補助プロパティ・メソッド**:
  * `size_bytes -> int`: `len(self.data)`
  * `is_image -> bool`: `self.mime_type.startswith("image/")`
  * `is_pdf -> bool`: `self.mime_type == "application/pdf"`
  * `format_size() -> str`: 人間可読なサイズ表記（例: `"512B"`, `"128KB"`, `"2.4MB"`）
  * `format_metadata() -> str`: メタデータ要約（例: `"image/png, 128KB, 1280×720"`, `"application/pdf, 1.2MB"`）
  * `to_compaction_note() -> str`: `/compact` 用のテキスト注記（例: `"[添付: screen.png (image/png, 128KB, 1280×720)]"`）

#### `ChatMessage` の拡張
* `attachments: tuple[MediaAttachment, ...] = ()` フィールドを追加する。
* `ChatMessage.user(cls, text: str = "", *, attachments: Sequence[MediaAttachment] = ()) -> ChatMessage` へ拡張する（既存呼び出し `ChatMessage.user("...")` との完全後方互換を維持）。
* `ChatMessage.with_text(new_text)` は既存の `attachments` を保持したまま `text` のみ差し替える（`provider_name` / `provider_payload` は従来通りクリア）。
* `total_attachment_bytes` プロパティ（`sum(a.size_bytes for a in self.attachments)`）を提供する。

---

### 3.2 メディア検証・メタデータ解析 (`src/gemio/core/media.py` 新設)

外部依存ゼロ・ファイルシステム非依存の純粋な検証・解析ロジックを提供する。

#### 定数
* `MAX_SINGLE_ATTACHMENT_BYTES = 15 * 1024 * 1024`（15 MB）
* `MAX_REQUEST_ATTACHMENTS_BYTES = 15 * 1024 * 1024`（15 MB）
* `SUPPORTED_MEDIA_EXTENSIONS: dict[str, str]`
  * `.png` ➔ `image/png`
  * `.jpg` / `.jpeg` ➔ `image/jpeg`
  * `.webp` ➔ `image/webp`
  * `.gif` ➔ `image/gif`
  * `.pdf` ➔ `application/pdf`
* `SUPPORTED_MEDIA_MIME_TYPES: frozenset[str]`（上記 5 種）

#### マジックバイト検証 (`detect_media_mime_type(data: bytes) -> str | None`)
拡張子偽装を防ぐため、バイナリ先頭バイトから実体 MIME を判定する：
* **PNG**: `data.startswith(b"\x89PNG\r\n\x1a\n")` ➔ `"image/png"`
* **JPEG**: `data.startswith(b"\xff\xd8\xff")` ➔ `"image/jpeg"`
* **GIF**: `data.startswith((b"GIF87a", b"GIF89a"))` ➔ `"image/gif"`
* **WEBP**: `len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"` ➔ `"image/webp"`
* **PDF**: 先頭 1024 バイト以内に `b"%PDF-"` を含む（BOM や先行空白を含む一部 PDF にも対応）➔ `"application/pdf"`

#### 画像解像度抽出 (`extract_image_dimensions(data: bytes, mime_type: str) -> tuple[int, int] | None`)
標準ライブラリ（`struct`）のみで幅・高さを安全に抽出する（破損データ時は例外を出さず `None` を返す）：
* **PNG**: IHDR チャンク（オフセット 16..24）から big-endian `>II`
* **GIF**: Logical Screen Descriptor（オフセット 6..10）から little-endian `<HH`
* **WEBP**: `VP8 `（非可逆）、`VP8L`（可逆）、`VP8X`（拡張）の各チャンクヘッダーから抽出
* **JPEG**: SOF マーカー（`0xFFC0`〜`0xFFCF`、ただし DHT/DAC/JPG 除く）を走査して高さ・幅を抽出

#### アニメーション GIF 判定 (`is_animated_gif(data: bytes) -> bool`)
* GIF バイナリをヘッダー＋Logical Screen Descriptor＋Global Color Table の後からブロック単位（Extension `0x21` / Image Descriptor `0x2C` / Trailer `0x3B`）で安全に走査し、Image Descriptor (`0x2C`) が **2 個以上** 出現した時点で `True` を返す。
* 破損データや途中終端時は例外を出さず `False` を返す。

#### 生成エントリーポイント (`build_media_attachment(data, *, display_name, expected_extension=None) -> MediaAttachment`)
* サイズ検証（空ファイル拒否、15MB 超拒否）、マジックバイト検証、拡張子との整合チェック（拡張子が指定され実体と矛盾する場合は明確な `ValueError`）、解像度抽出・アニメーション GIF 判定を一括実行して `MediaAttachment` を返す。
* **`format_byte_size(num_bytes: int) -> str`**（補助関数）: バイト数を人間可読なサイズ表記（例: `"512B"`, `"128KB"`, `"2.4MB"`）へ整形する。App / TUI 層のサイズ上限表示・メタデータ表示でも共有される。

---

### 3.3 SDK 境界の変換仕様

#### Gemini クライアント (`src/gemio/core/client.py`)
`_to_genai_contents()` 内の `msg.role == "user"` 分岐を以下のように拡張する：
* `parts: list[types.Part] = []` を構築する。
* `msg.text` が非空であれば `parts.append(types.Part.from_text(text=msg.text))`。
* `msg.attachments` の各要素について `parts.append(types.Part.from_bytes(data=att.data, mime_type=att.mime_type))` を追加する。
* テキストも添付も空の場合は従来通り `types.Part.from_text(text="")` を 1 件入れる。
* テキストが空で添付のみ存在する場合は、添付 `Part` のみ（またはそのまま）の有効な `types.Content(role="user", parts=parts)` として送信する。

#### OpenAI 互換クライアント (`src/gemio/core/openai_client.py`)
`_to_openai_messages()` 内の `msg.role == "user"` 分岐を以下のように拡張する：
* `msg.attachments` が空の場合は、既存互換性を 100% 維持するため従来通り `{"role": "user", "content": msg.text}`（文字列）を出力する。
* `msg.attachments` が 1 件以上ある場合は、`content` を OpenAI Chat Completions 準拠のパート配列 `list[dict[str, Any]]` とする：
  * `msg.text` が非空なら `{"type": "text", "text": msg.text}` を追加。
  * 画像（`att.is_image`）:
    ```python
    {
        "type": "image_url",
        "image_url": {
            "url": f"data:{att.mime_type};base64,{b64_data}",
        },
    }
    ```
  * PDF（`att.is_pdf`）:
    ```python
    {
        "type": "file",
        "file": {
            "filename": att.display_name,  # 物理パス厳禁（ファイル名のみ）
            "file_data": f"data:application/pdf;base64,{b64_data}",
        },
    }
    ```
  * 未対応 MIME が混入した場合はサイレント無視せず `ValueError` を送出する。

---

### 3.4 履歴管理・`/compact`・`ChatAgent`

#### `ChatTurn` / `ChatHistory` (`src/gemio/core/context/history.py`)
* `ChatTurn` に `attachments: tuple[MediaAttachment, ...] = ()` フィールドを追加し、`collect_turn_attachments(turn) -> list[MediaAttachment]`（明示 `ChatTurn.attachments` を優先し、未設定時は `contents` 内のユーザーメッセージ添付を収集）を提供する。
* `ChatTurn.total_attachment_bytes -> int`: ターン内の全 `ChatMessage` に含まれる添付合計バイト数（`contents` 側が 0 の場合は `turn.attachments` の合計を返す）。
* `ChatHistory.total_attachment_bytes -> int`: 現在保持している全ターンの添付合計バイト数。
* `ChatHistory.format_turns_markdown()`: ユーザー発話部に添付がある場合は `[添付: screen.png (image/png, 128KB, 1280×720)]` 形式の注記を併記する。

#### `ContextCompactor` (`src/gemio/core/context/compactor.py`)
* `build_compaction_prompt()` で圧縮対象ターンをテキスト化する際、`turn.attachments` が存在すれば `[添付ファイル]` 行として `att.to_compaction_note()` を列挙する。
* 要約生成 API リクエストにはバイナリを一切送信しない（テキストプロンプトのみ送信）。
* `history.apply_compaction()` によって古い `ChatTurn` が履歴から除去されると、それらのターンが保持していたバイナリデータも同時に解放される。

#### `ChatAgent` (`src/gemio/core/agent.py`)
* `process_prompt()` のシグネチャを拡張する：
  ```python
  def process_prompt(
      self,
      user_prompt: str,
      *,
      attachments: Sequence[MediaAttachment] = (),
      on_log: Callable[[str, str], None] | None = None,
      ...
  ) -> str:
  ```
* **空本文＋添付のみ送信の許可**: `not user_prompt.strip() and not attachments` の場合のみ空入力として扱い、添付が 1 件以上あれば `user_prompt` が空でも正常にターンを開始する。
* **送信前リクエストサイズガード（案 A）**:
  * `existing_bytes = self.session.history.total_attachment_bytes`
  * `incoming_bytes = sum(a.size_bytes for a in attachments)`
  * `existing_bytes + incoming_bytes > MAX_REQUEST_ATTACHMENTS_BYTES`（15 MB）の場合、API 呼び出しを行わずに `AttachmentSizeLimitError`（`core/exceptions.py` に新設、または明確な専用例外）を送出する。
  * エラーメッセージには現在の履歴内添付サイズ・今回添付サイズ・上限（15 MB）および「`/compact` で過去の添付を要約整理するか、添付を解除してください」という対処法を含める。
* **アニメーション GIF の警告ログ**:
  * `attachments` に `is_animated=True` の画像が含まれる場合、送信は継続しつつ `AgentLogCategory.WARNING` で警告ログを出力する（例: `アニメーション GIF (sample.gif) を検出しました。モデルやプロバイダによっては先頭フレームのみ処理されるか、エラーになる場合があります。`）。
* **エラー・中断時の整合性（バイナリ非残留）**:
  * 非対応モデル等による API エラー時はサイレントフォールバックせず中断する。
  * **`aborted=True` かつ `total_tool_calls == 0` かつ `attachments` が非空**で中断した場合（初回 API 呼び出し自体がモデルに受理されなかった場合）、ロール整合を保って中断ターン自体は履歴へ記録しつつ、履歴内の `user_content` から添付バイナリを除去してテキスト注記（例: `[添付送信中断: spec.pdf (application/pdf, 10MB)]`）へ置換し、`turn.attachments = ()` とする。これにより、非対応添付の残留による次ターン以降の連続 HTTP 400 や、モデル切替後の再送時における 15MB 上限の二重計上・二重送信を防止する。
  * なお、`total_tool_calls > 0`（初回リクエストでモデルが添付を正常受理し、ツール実行後の後続ループでエラー・中断した場合）は、実行済みツール結果との文脈整合性を保つため従来通り添付を保持する。

---

## 4. App 層詳細設計 (`src/gemio/app/`)

### 4.1 ステージング添付モデル (`src/gemio/app/state.py`)
```python
@dataclass(frozen=True)
class StagedAttachment:
    """
    App / TUI 層で管理する添付アイテム。
    `local_path` は OS 外部アプリによるプレビュー専用であり、Core 層へは `media` のみを渡します。
    """

    attachment_id: str
    media: MediaAttachment
    local_path: Path | None = None
```

### 4.2 スラッシュコマンド (`src/gemio/app/commands.py`)
* `AttachCommand` を追加し、`ParsedInput` へ登録する：
  ```python
  @dataclass(frozen=True)
  class AttachCommand:
      """ファイル添付コマンド (/attach [path | --clear | -c])。"""

      action: Literal["open", "add", "clear"] = "open"
      target: str = ""
  ```
* 解析ルール：
  * `/attach`（引数なし）➔ `AttachCommand(action="open")`
  * `/attach --clear` / `/attach -c` ➔ `AttachCommand(action="clear")`
  * `/attach <path>` ➔ 前後のクォート（`"..."` / `'...'`）を適切に剥がし、`AttachCommand(action="add", target=<path>)` を返す（Windows のバックスラッシュを含むパスを壊さないよう配慮する）。

### 4.3 `GemioController` (`src/gemio/app/controller.py`)

#### 添付ファイルの安全な読み込み（プロジェクト内外許可＋機密ブロック）
`stage_attachment_from_path(raw_path: str) -> tuple[StagedAttachment, list[str]]`（戻り値の第 2 要素は警告メッセージ一覧）：
1. **パス解決**:
   * `~`（ユーザーホーム）展開をサポート。
   * 相対パスの場合は `self.project.project_path` 基準で解決し、絶対パスの場合はそのまま解決する（プロジェクト外も許可）。
   * 存在しない・通常ファイルでない（ディレクトリ等）場合は明確なエラーを送出。
2. **機密保護ガード（プロジェクト内外共通）**:
   * `Project` の既存の機密判定（`SECRET_FILE_PATTERNS` および `SECRET_DIR_NAMES`：`.ssh`, `.aws`, `.gcloud`, `.azure`, `.kube`, `.docker`, `.gnupg` 等）を実体解決後パス（`resolve()`）に対して適用し、該当する場合はブロックする。
   * エラーメッセージにユーザーのローカル絶対パスを露出しない（ファイル名または安全な理由のみ表示）。
3. **サイズ・形式検証**:
   * 読み込み前に `stat().st_size` で `MAX_SINGLE_ATTACHMENT_BYTES`（15 MB）超を即座に拒否（巨大なバイナリをメモリへ読み込まない）。
   * バイト列を読み込み、`build_media_attachment()` でマジックバイト検証・解像度抽出・アニメーション GIF 判定を実行。
   * ステージング内の既存添付との合計が 15 MB を超える場合、または履歴＋ステージング合計が 15 MB を超える場合は追加時点で警告または明確なエラーを返す（最終ガードは送信時にも実施）。
4. **警告返却**:
   * `media.is_animated` が `True` の場合、警告メッセージを返却リストに含める。

#### ステージング管理とライフサイクル
* `get_staged_attachments() -> list[StagedAttachment]` / `staged_attachment_bytes` プロパティ（合計バイト数）
* `unstage_attachment(attachment_id: str) -> bool`
* `clear_staged_attachments() -> int`
* `get_turn_attachments(turn_id: str) -> list[StagedAttachment]`: 過去ターンのタイムラインカードから外部プレビューするための参照マップ（App 層内でのみ保持し、`/clear`・`/rewind`・`/compact` で同期整理する）。
* **ファイルピッカー向け補助 API（UI 非依存）**:
  * `is_path_blocked_for_attachment(path) -> bool`: 機密ファイル・機密ディレクトリ判定（ファイルピッカーからも利用）。
  * `list_attachment_directory(directory=None) -> AttachmentDirectoryListing`: 指定ディレクトリ配下のサブディレクトリと対応拡張子ファイルを一覧化（機密・プロジェクト内 `IGNORED_DIRS` は常に非表示）。
  * `inspect_attachment_file_metadata(path) -> AttachmentFileMetadata`: 先頭ヘッダー領域（`ATTACHMENT_METADATA_HEADER_BYTES = 64 KiB`）のみを読み取る軽量メタデータ取得（サイズ・種別・解像度・アニメーション GIF 判定）。
* **`run_chat_turn()` の拡張**:
  * 呼び出し時にステージング済み添付のスナップショットを取得し、`[s.media for s in staged]` を `ChatAgent.process_prompt(..., attachments=...)` へ渡す。
  * **ターンが正常完了した場合、またはツール実行後（`tool_call_count > 0`）に中断した場合**、ステージングをクリアし、確定した `turn_id` へ `staged` を紐づける。
  * **サイズ上限エラー（`AttachmentSizeLimitError`）・初回 API エラー中断（`tool_call_count == 0` かつ中断）時**は、ステージング済み添付をクリアせず維持（復元）する。
* **`clear_session()` の拡張**:
  * 履歴クリアと同時に `clear_staged_attachments()` およびターン添付マップをクリアする。`/rewind`・`/compact` でも除去ターンの参照マップを同期整理する。

---

## 5. TUI 層詳細設計 (`src/gemio/tui/`)

### 5.1 送信前の「添付バー」 (`src/gemio/tui/widgets/composer.py` 等)
* `PromptTextArea` の直上に `AttachmentBar` ウィジェットを配置する。
* **0 件時は `display = False`（非表示）** とし、最小 `80×24` 端末での表示領域を圧迫しない。
* 1 件以上ある場合、以下をコンパクトに 1〜2 行で表示する：
  * 添付サマリ（`添付 N件 / 合計サイズ (上限 15MB)`）
  * 各添付チップ：`[IMG] screen.png (128KB, 1280×720)` / `[PDF] spec.pdf (1.2MB)` / `[FILE] ...` 形式（Nerd Fonts 非依存・`Content(...)` によるプレーンテキスト描画、長いラベルは `MAX_ATTACHMENT_LABEL_CHARS = 64` で末尾省略）。クリックで外部プレビュー要求を送出し、個別解除ボタン `[×]` を併設する。
  * 全解除ボタン `[クリア]`
* **空本文送信の許可**: `PromptComposer` 送信（`Ctrl+J`）および `[Send]` ボタン押下時、入力欄が空であっても `AttachmentBar` に 1 件以上添付があれば `PromptSubmitted(text="")` として送信を許可する。

### 5.2 ファイルピッカーモーダル (`src/gemio/tui/screens/attach.py` 新設)
* `ModalScreen` を継承し、最小 `80×24` 端末で崩れず、キーボードのみで完結・`Esc` で閉じられる設計とする。
* **構成要素**:
  1. **現在ディレクトリ表示＆ナビゲーションバー**:
     * `[↑ 上へ]`（親ディレクトリへ移動）、`[Project]`（プロジェクトルートへ復帰）、`[Home]`（ホームディレクトリへ移動）、現在ディレクトリ表示（`markup=False`）。
  2. **パス直接入力 / 絞り込み入力欄**:
     * ディレクトリパスを入力して Enter で移動、またはファイル名フィルタによる絞り込み。
  3. **ファイル一覧（`OptionList`）**:
     * 初期ディレクトリはプロジェクトルート。
     * ディレクトリ（`[DIR] subdir/`）と対応拡張子ファイル（`[IMG]` / `[PDF]` タグ付き。`.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`, `.pdf`）を表示。
     * 機密ディレクトリ（`.ssh`, `.aws` 等）および機密ファイルは常に非表示。プロジェクト内では `Project.IGNORED_DIRS`（`.git`, `node_modules`, `.venv` 等）も非表示にする。
  4. **選択中ファイルのメタデータ＆プレビュー行**:
     * `ファイル: ... | 種別: ... | サイズ: ... | 解像度: W×H`（選択時に `inspect_attachment_file_metadata()` による軽量ヘッダー読み取りで表示。アニメーション GIF 時は注記を付加）。
  5. **フッターボタン**:
     * `[添付]`、`[外部プレビュー]`（`open_local_file_externally()` を呼び出し）、`[閉じる (Esc)]`。

### 5.3 タイムラインの過去ターン表示 (`src/gemio/tui/widgets/turn.py`)
* `UserMessageCard` のコンストラクタに `attachments: Sequence[StagedAttachment] = ()` を追加する。
* 添付がある場合、本文の下部に添付バッジ群を表示する（例: `[IMG] screen.png (128KB, 1280×720)` / `[PDF] spec.pdf (1.2MB)`、`Content(...)` によるプレーンテキスト描画）。
* テキスト本文が空の添付のみターンでも、`UserMessageCard` が不自然な空白にならず添付バッジが主役として綺麗に表示されるようにする。
* 添付バッジをクリックすると、対応する `local_path` を用いて `open_local_file_externally()` を起動する（ファイルが削除済み、または GUI 非対応環境の場合はトースト／通知メッセージを表示）。

### 5.4 コマンドパレット・ヘルプ連携
* `src/gemio/tui/commands_palette.py` (`GemioCommandProvider`) に `Attach File (/attach)` を追加する。
* `src/gemio/tui/screens/help.py` (`HelpModal`) のコマンド一覧に `/attach`（`/attach`, `/attach <path>`, `/attach --clear`）を追記する。

---

## 6. エラーハンドリング・エッジケース一覧

| ケース | 期待される挙動 |
| :--- | :--- |
| 存在しないパス・ディレクトリを `/attach` | 明確なエラー通知を表示し、ステージングは変更しない。 |
| 機密ファイル（`.env` 等）や `.ssh/` 配下を指定 | プロジェクト内外問わずブロックし、物理パスを含まないエラーメッセージを表示。 |
| 拡張子が `.png` だが中身がテキストや別形式 | マジックバイト検証で不一致エラーとし、添付を拒否。 |
| 1 ファイルが 15MB 超過 | ファイル読み込み前に `stat()` で検知し、上限超過エラーを表示。 |
| 履歴＋今回添付の合計が 15MB 超過（案 A） | 送信前に中断し、合計サイズ・上限・`/compact` または添付解除の案内を表示。ステージングは維持。 |
| アニメーション GIF を添付・送信 | 添付時および送信時に警告通知・ログを出しつつ、送信は継続。 |
| テキスト専用モデルや PDF 非対応サーバーへ送信 | API エラー（400 等）をそのまま分かりやすく表示してターン中断（サイレントフォールバック禁止）。初回失敗（`total_tool_calls == 0`）時は履歴内からバイナリを除去してテキスト注記のみ残し、ステージングを維持・復元してモデル切替後の再送を可能にする。 |
| 本文が空で添付のみ `Ctrl+J` 送信 | 正常に送信許可。`UserMessageCard` には添付バッジを表示。 |
| `/clear` 実行 | 対話履歴と同時にステージング済み添付・ターン添付参照マップもクリア。 |
| GUI なし環境（SSH 等）で外部プレビュー実行 | `open_local_file_externally()` の失敗結果を受け取り、エラーにならず「外部アプリを起動できませんでした」と通知。メタデータ表示は常時利用可能。 |

---

## 7. テスト計画（すべてオフライン・Docker 不要・`FakeLLMClient` 活用）

1. **`tests/test_core_llm_types.py` / `tests/test_core_media.py`（新設）**:
   * `MediaAttachment` の不変性・バリデーション・パス区切りサニタイズ・メタデータ整形。
   * PNG / JPEG / WEBP / 静止 GIF / アニメーション GIF / PDF の最小バイナリフィクスチャによるマジックバイト検証、解像度抽出、アニメーション GIF 判定、拡張子偽装・破損データ・15MB 超過拒否。
2. **`tests/test_core_client_and_models.py`（唯一の `google.genai` 境界テスト）**:
   * `GenAIClient._to_genai_contents()` が画像・PDF を `types.Part.from_bytes` へ正しく変換すること、本文空＋添付のみ送信に対応すること。
3. **`tests/test_core_openai_client.py`（唯一の `openai` 境界テスト）**:
   * `OpenAICompatClient._to_openai_messages()` が画像 ➔ `image_url` (data URI)、PDF ➔ `type: "file"` (`file_data` Base64 + `filename` は basename のみ) へ変換すること、添付なし時は従来通り文字列 `content` を維持すること。
4. **`tests/test_core_context.py` / `tests/test_core_agent_chat.py`**:
   * `ChatHistory.total_attachment_bytes`、`ContextCompactor` 実行時の添付テキスト注記化とバイナリ解放。
   * `ChatAgent.process_prompt()` の空本文＋添付のみ送信、履歴累積 15MB 超過時の送信前中断（案 A）、アニメーション GIF 警告ログ出力、初回 API エラー中断（`total_tool_calls == 0`）時の履歴バイナリ除去＋テキスト注記化（再送時 15MB 非二重計上・連続エラー防止）およびツール実行後中断時のバイナリ保持。
5. **`tests/test_app_controller_and_commands.py`**:
   * `AttachCommand`（`/attach`, `/attach <path>`, クォート付きパス, `/attach --clear`）解析。
   * プロジェクト内外パスの添付成功、機密ファイル・`.ssh` 配下のブロック、送信失敗時のステージング維持、送信成功時・`/clear` 時のクリア、Core 層へ物理パスが渡らないことの検証。
6. **`tests/test_tui_app.py` / `tests/test_tui_modals.py`**（最小バイナリフィクスチャ生成は `tests/helpers/media_fixtures.py` の `make_png_bytes` / `make_gif_bytes` / `make_pdf_bytes` を利用）:
   * `AttachmentBar` の表示/非表示・個別解除・全解除・空本文送信。
   * `AttachModal`（ファイルピッカー）の `80×24` 表示、上位ディレクトリ移動、機密ファイル非表示、添付選択、外部プレビューボタン呼び出し（モック検証）。
   * `UserMessageCard` の添付バッジ描画とクリック時の外部プレビュー連携。
7. **`tests/test_architecture_boundaries.py`**:
   * 4 層単方向依存・SDK 1 ファイル局所化・UI 非依存の全 AST ガードが引き続き全件 PASS すること。

---

## 8. 実装フェーズ分割案

1. **Phase 1（Core 基盤）**: `core/llm_types.py`, `core/media.py`, `core/exceptions.py`, `core/client.py`, `core/openai_client.py`, `core/context/`, `core/agent.py` ＋ Core 単体テスト。
2. **Phase 2（App 制御層）**: `app/state.py`, `app/commands.py`, `app/controller.py` ＋ App 単体テスト。
3. **Phase 3（TUI 層）**: `tui/widgets/composer.py`（`AttachmentBar`）, `tui/screens/attach.py`（ファイルピッカー）, `tui/widgets/turn.py`（添付バッジ）, `tui/app.py`, `tui/commands_palette.py`, `tui/screens/help.py`, `tui/styles/app.tcss` ＋ TUI ヘッドレステスト。
4. **Phase 4（検証・ドキュメント同期）**: 全件テスト通過確認、[`manuals/01_USER_MANUAL.md`](../../manuals/01_USER_MANUAL.md)・[`manuals/07_ARCHITECTURE_REFERENCE.md`](../../manuals/07_ARCHITECTURE_REFERENCE.md)・[`manuals/08_CONTRIBUTING_GUIDE.md`](../../manuals/08_CONTRIBUTING_GUIDE.md)・[`docs/PROJECT_SUMMARY.md`](../PROJECT_SUMMARY.md) および本設計書ステータスの同期。

---

## 更新履歴

| 日付 | 更新者 | ステータス | 変更内容の要約 |
| :--- | :--- | :--- | :--- |
| 2026-12-25 | AI Agent | 設計完了（実装準備中） | 初版作成。画像（PNG/JPEG/WEBP/GIF）＋PDF インライン添付、プロジェクト内外対応ファイルピッカー、メタデータ＋外部プレビュー、履歴保持・`/compact` テキスト化・15MB 上限（案 A）・アニメーション GIF 警告の全体設計を策定。 |
| 2026-12-25 | AI Agent | 設計完了（実装準備中） | `GenAIClient._to_genai_contents()` への名称訂正、および初回 API エラー中断時（`total_tool_calls == 0`）の履歴内バイナリ除去＋テキスト注記化仕様（3.4 節・6 章・7 章）を追記。 |
| 2026-12-25 | AI Agent | 実装完了（現行） | Phase 1〜3（Core 基盤・App 制御層・TUI 層）の実装完了に伴い、ステータスを `実装完了（現行）` へ更新。`format_byte_size` / `collect_turn_attachments`、`GemioController` のファイルピッカー補助 API（`is_path_blocked_for_attachment` / `list_attachment_directory` / `inspect_attachment_file_metadata`）、`AttachmentBar` / `UserMessageCard` のプレーンテキストタグ表記、`tests/helpers/media_fixtures.py` 等の実装事実を同期。 |
| 2026-12-25 | AI Agent | 実装完了（現行） | Phase 4（最終検証・ドキュメント同期）完了。全 19 テストモジュール・514 テスト PASS を確認し、`docs/README.md`・`docs/PROJECT_SUMMARY.md`・`manuals/01`・`manuals/07`・`manuals/08`・`CHANGELOG.md` を同期。 |
