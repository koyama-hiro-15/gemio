"""
メディア添付の検証・メタデータ解析モジュール。

外部ライブラリ（Pillow / pypdf 等）を追加せず、Python 標準ライブラリのみで
マジックバイト検証・画像解像度抽出・アニメーション GIF 判定を提供します。
ファイルシステムにも依存しない純粋な解析ロジックです。
"""

import struct

from gemio.core.llm_types import MediaAttachment

#: 単一添付ファイルの上限サイズ（15 MB）。
MAX_SINGLE_ATTACHMENT_BYTES = 15 * 1024 * 1024
#: 1 送信リクエスト全体（履歴内添付 + 今回添付）の合計上限サイズ（15 MB）。
MAX_REQUEST_ATTACHMENTS_BYTES = 15 * 1024 * 1024

#: サポートする拡張子（小文字・ドット付き）と対応 MIME タイプのマッピング。
SUPPORTED_MEDIA_EXTENSIONS: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".pdf": "application/pdf",
}

#: サポートする MIME タイプ集合。
SUPPORTED_MEDIA_MIME_TYPES: frozenset[str] = frozenset(
    SUPPORTED_MEDIA_EXTENSIONS.values()
)

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_SIGNATURE = b"\xff\xd8\xff"
_GIF_SIGNATURES = (b"GIF87a", b"GIF89a")

#: JPEG の SOF マーカー（DHT=0xC4, JPG=0xC8, DAC=0xCC を除く）。
_JPEG_SOF_MARKERS = frozenset(
    {
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
    }
)


def format_byte_size(num_bytes: int) -> str:
    """バイト数を人間可読なサイズ表記（例: '512B', '128KB', '2.4MB'）へ整形します。"""
    size = max(0, int(num_bytes))
    if size < 1024:
        return f"{size}B"
    value = float(size)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024.0 or unit == "TB":
            rounded = round(value, 1)
            if rounded == int(rounded):
                return f"{int(rounded)}{unit}"
            return f"{rounded:.1f}{unit}"
    return f"{size}B"


def detect_media_mime_type(data: bytes) -> str | None:
    """
    バイナリ先頭のマジックバイトから実体の MIME タイプを判定します。

    拡張子偽装を防ぐため、拡張子ではなくバイナリ内容のみで判定します。
    対応外・判定不能なデータの場合は `None` を返します。
    """
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) == 0:
        return None
    raw = bytes(data)

    if raw.startswith(_PNG_SIGNATURE):
        return "image/png"
    if raw.startswith(_JPEG_SIGNATURE):
        return "image/jpeg"
    if raw.startswith(_GIF_SIGNATURES):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if b"%PDF-" in raw[:1024]:
        return "application/pdf"
    return None


def _extract_png_dimensions(data: bytes) -> tuple[int, int] | None:
    """PNG の IHDR チャンクから幅・高さを抽出します。"""
    if len(data) < 24 or not data.startswith(_PNG_SIGNATURE):
        return None
    if data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    if width <= 0 or height <= 0:
        return None
    return width, height


def _extract_gif_dimensions(data: bytes) -> tuple[int, int] | None:
    """GIF の Logical Screen Descriptor から幅・高さを抽出します。"""
    if len(data) < 10 or not data.startswith(_GIF_SIGNATURES):
        return None
    width, height = struct.unpack("<HH", data[6:10])
    if width <= 0 or height <= 0:
        return None
    return width, height


def _extract_jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    """JPEG の SOF マーカーを走査して幅・高さを抽出します。"""
    if len(data) < 4 or not data.startswith(b"\xff\xd8"):
        return None

    pos = 2
    total = len(data)
    while pos < total:
        if data[pos] != 0xFF:
            pos += 1
            continue

        while pos < total and data[pos] == 0xFF:
            pos += 1
        if pos >= total:
            break

        marker = data[pos]
        pos += 1

        if marker == 0xD9:  # EOI
            break
        if marker == 0x00 or marker == 0x01 or 0xD0 <= marker <= 0xD8:
            continue
        if pos + 2 > total:
            break

        segment_length = struct.unpack(">H", data[pos : pos + 2])[0]
        if segment_length < 2:
            break

        if marker in _JPEG_SOF_MARKERS:
            if pos + 7 > total:
                break
            height, width = struct.unpack(">HH", data[pos + 3 : pos + 7])
            if width <= 0 or height <= 0:
                return None
            return width, height

        if marker == 0xDA:  # SOS（これ以降はエントロピー符号化データ）
            break

        pos += segment_length

    return None


def _extract_webp_dimensions(data: bytes) -> tuple[int, int] | None:
    """WEBP（VP8 / VP8L / VP8X）のチャンクヘッダーから幅・高さを抽出します。"""
    if len(data) < 16 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None

    pos = 12
    total = len(data)
    while pos + 8 <= total:
        fourcc = data[pos : pos + 4]
        chunk_size = struct.unpack("<I", data[pos + 4 : pos + 8])[0]
        payload_start = pos + 8
        payload_end = payload_start + chunk_size
        if payload_end > total:
            return None
        payload = data[payload_start:payload_end]

        if fourcc == b"VP8 ":
            if len(payload) < 10:
                return None
            if payload[3:6] != b"\x9d\x01\x2a":
                return None
            width = struct.unpack("<H", payload[6:8])[0] & 0x3FFF
            height = struct.unpack("<H", payload[8:10])[0] & 0x3FFF
            if width <= 0 or height <= 0:
                return None
            return width, height

        if fourcc == b"VP8L":
            if len(payload) < 5 or payload[0] != 0x2F:
                return None
            bits = struct.unpack("<I", payload[1:5])[0]
            width = (bits & 0x3FFF) + 1
            height = ((bits >> 14) & 0x3FFF) + 1
            return width, height

        if fourcc == b"VP8X":
            if len(payload) < 10:
                return None
            width = int.from_bytes(payload[4:7], "little") + 1
            height = int.from_bytes(payload[7:10], "little") + 1
            return width, height

        # 対象外の補助チャンクは 2 バイト境界へパディングして読み飛ばす
        pos = payload_end + (chunk_size & 1)

    return None


def extract_image_dimensions(
    data: bytes,
    mime_type: str,
) -> tuple[int, int] | None:
    """
    画像バイナリから `(width, height)` を抽出します。

    破損データや非対応 MIME の場合は例外を送出せず `None` を返します。
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        return None
    raw = bytes(data)
    normalized = (mime_type or "").strip().lower()

    try:
        if normalized == "image/png":
            return _extract_png_dimensions(raw)
        if normalized == "image/jpeg":
            return _extract_jpeg_dimensions(raw)
        if normalized == "image/gif":
            return _extract_gif_dimensions(raw)
        if normalized == "image/webp":
            return _extract_webp_dimensions(raw)
    except (struct.error, IndexError, ValueError):
        return None
    return None


def _skip_gif_sub_blocks(data: bytes, pos: int) -> int | None:
    """GIF のデータサブブロック列を終端（サイズ 0）まで読み飛ばし、次の位置を返します。"""
    total = len(data)
    while pos < total:
        block_size = data[pos]
        pos += 1
        if block_size == 0:
            return pos
        pos += block_size
        if pos > total:
            return None
    return None


def is_animated_gif(data: bytes) -> bool:
    """
    GIF バイナリがアニメーション GIF（Image Descriptor が 2 個以上）かどうかを判定します。

    破損データや途中終端時は例外を送出せず `False` を返します。
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        return False
    raw = bytes(data)
    if len(raw) < 13 or not raw.startswith(_GIF_SIGNATURES):
        return False

    try:
        packed = raw[10]
        pos = 13
        if packed & 0x80:
            global_color_table_size = 3 * (1 << ((packed & 0x07) + 1))
            pos += global_color_table_size

        total = len(raw)
        image_count = 0
        while pos < total:
            block_id = raw[pos]
            pos += 1

            if block_id == 0x3B:  # Trailer
                break

            if block_id == 0x21:  # Extension
                if pos >= total:
                    return False
                pos += 1  # Extension Label
                next_pos = _skip_gif_sub_blocks(raw, pos)
                if next_pos is None:
                    return False
                pos = next_pos
                continue

            if block_id == 0x2C:  # Image Descriptor
                image_count += 1
                if image_count >= 2:
                    return True
                if pos + 9 > total:
                    return False
                descriptor_packed = raw[pos + 8]
                pos += 9
                if descriptor_packed & 0x80:
                    local_color_table_size = 3 * (
                        1 << ((descriptor_packed & 0x07) + 1)
                    )
                    pos += local_color_table_size
                if pos >= total:
                    return False
                pos += 1  # LZW Minimum Code Size
                next_pos = _skip_gif_sub_blocks(raw, pos)
                if next_pos is None:
                    return False
                pos = next_pos
                continue

            # 不明なブロック ID は破損とみなす
            return False
    except (struct.error, IndexError, ValueError):
        return False

    return False


def build_media_attachment(
    data: bytes,
    *,
    display_name: str,
    expected_extension: str | None = None,
) -> MediaAttachment:
    """
    バイト列を検証して `MediaAttachment` を構築します。

    空ファイル拒否・単一サイズ上限（15 MB）検証・マジックバイト検証・
    拡張子との整合チェック・画像解像度抽出・アニメーション GIF 判定を一括で実行します。

    Args:
        data: 添付するバイナリデータ。
        display_name: 表示用ファイル名（パス区切りは `MediaAttachment` 側で basename 化）。
        expected_extension: 入力元ファイルの拡張子（例: `".png"`）。指定時は実体 MIME と照合。

    Returns:
        検証済みの `MediaAttachment`。

    Raises:
        ValueError: 空データ・サイズ超過・未対応形式・マジックバイト不一致・拡張子矛盾の場合。
    """
    if not isinstance(data, bytes):
        raise ValueError("添付データは bytes 型で指定してください。")
    if len(data) == 0:
        raise ValueError("空のファイルは添付できません。")

    if len(data) > MAX_SINGLE_ATTACHMENT_BYTES:
        limit_label = format_byte_size(MAX_SINGLE_ATTACHMENT_BYTES)
        actual_label = format_byte_size(len(data))
        raise ValueError(
            f"添付ファイルのサイズが上限を超えています"
            f"（ファイルサイズ: {actual_label}, 上限: {limit_label}）。"
        )

    detected_mime = detect_media_mime_type(data)
    if detected_mime is None or detected_mime not in SUPPORTED_MEDIA_MIME_TYPES:
        raise ValueError(
            "未対応または破損したメディア形式です"
            "（対応形式: PNG / JPEG / WEBP / GIF / PDF）。"
        )

    if expected_extension is not None:
        normalized_ext = str(expected_extension).strip().lower()
        if normalized_ext and not normalized_ext.startswith("."):
            normalized_ext = f".{normalized_ext}"
        if normalized_ext:
            expected_mime = SUPPORTED_MEDIA_EXTENSIONS.get(normalized_ext)
            if expected_mime is None:
                raise ValueError(
                    "未対応の拡張子です"
                    "（対応形式: PNG / JPEG / WEBP / GIF / PDF）。"
                )
            if expected_mime != detected_mime:
                raise ValueError(
                    "拡張子とファイルの実体形式が一致しません"
                    f"（拡張子の想定: {expected_mime}, 実体: {detected_mime}）。"
                )

    width: int | None = None
    height: int | None = None
    if detected_mime.startswith("image/"):
        dimensions = extract_image_dimensions(data, detected_mime)
        if dimensions is not None:
            width, height = dimensions

    is_animated = detected_mime == "image/gif" and is_animated_gif(data)

    return MediaAttachment(
        mime_type=detected_mime,
        data=data,
        display_name=display_name,
        width=width,
        height=height,
        is_animated=is_animated,
    )


__all__ = [
    "MAX_REQUEST_ATTACHMENTS_BYTES",
    "MAX_SINGLE_ATTACHMENT_BYTES",
    "SUPPORTED_MEDIA_EXTENSIONS",
    "SUPPORTED_MEDIA_MIME_TYPES",
    "build_media_attachment",
    "detect_media_mime_type",
    "extract_image_dimensions",
    "format_byte_size",
    "is_animated_gif",
]
