"""
ヘッドレス TUI テスト向けの最小メディアバイナリフィクスチャ生成ヘルパー。

外部ライブラリに依存せず、マジックバイト検証・画像解像度抽出・
アニメーション GIF 判定を通過する最小限のバイト列を生成します。
"""

import struct


def make_png_bytes(width: int = 1280, height: int = 720) -> bytes:
    """指定解像度の最小 PNG バイト列（シグネチャ＋IHDR チャンク）を返します。"""
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr_data = (
        struct.pack(">II", width, height) + b"\x08\x06\x00\x00\x00"
    )
    ihdr = (
        struct.pack(">I", len(ihdr_data))
        + b"IHDR"
        + ihdr_data
        + b"\x00\x00\x00\x00"
    )
    iend = b"\x00\x00\x00\x00IEND\xaeB`\x82"
    return signature + ihdr + iend


def make_pdf_bytes() -> bytes:
    """最小の PDF ヘッダーを含むバイト列を返します。"""
    return b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


def _make_gif_image_block() -> bytes:
    """GIF の Image Descriptor＋LZW 最小コードサイズ＋データサブブロックを返します。"""
    return b"\x2C" + b"\x00" * 8 + b"\x00" + b"\x02" + b"\x02\xaa\xbb" + b"\x00"


def make_gif_bytes(
    width: int = 2,
    height: int = 2,
    *,
    animated: bool = False,
) -> bytes:
    """静止またはアニメーション（Image Descriptor 2 個）の最小 GIF バイト列を返します。"""
    header = (
        b"GIF89a"
        + struct.pack("<HH", width, height)
        + b"\x00\x00\x00"
    )
    image_block = _make_gif_image_block()
    body = image_block + image_block if animated else image_block
    return header + body + b"\x3B"


__all__ = [
    "make_gif_bytes",
    "make_pdf_bytes",
    "make_png_bytes",
]
