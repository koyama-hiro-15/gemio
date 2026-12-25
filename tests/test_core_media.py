import ast
from dataclasses import FrozenInstanceError
from pathlib import Path
import struct

import pytest

from gemio.core.llm_types import MediaAttachment
from gemio.core.media import (
    MAX_REQUEST_ATTACHMENTS_BYTES,
    MAX_SINGLE_ATTACHMENT_BYTES,
    SUPPORTED_MEDIA_EXTENSIONS,
    SUPPORTED_MEDIA_MIME_TYPES,
    build_media_attachment,
    detect_media_mime_type,
    extract_image_dimensions,
    format_byte_size,
    is_animated_gif,
)


def _make_png(width: int = 128, height: int = 72) -> bytes:
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr = (
        struct.pack(">I", len(ihdr_data))
        + b"IHDR"
        + ihdr_data
        + struct.pack(">I", 0)
    )
    return b"\x89PNG\r\n\x1a\n" + ihdr


def _make_jpeg(width: int = 640, height: int = 480) -> bytes:
    sof0_payload = bytes([8]) + struct.pack(">HH", height, width) + bytes([1, 1, 0x11, 0])
    sof0 = b"\xff\xc0" + struct.pack(">H", len(sof0_payload) + 2) + sof0_payload
    return b"\xff\xd8" + sof0 + b"\xff\xd9"


def _make_gif(width: int = 64, height: int = 32, *, frames: int = 1, with_extension: bool = False) -> bytes:
    header = b"GIF89a"
    lsd = struct.pack("<HHBBB", width, height, 0x00, 0, 0)
    image_block = b"\x2c" + b"\x00" * 9 + b"\x02" + b"\x00"
    extension = b"\x21\xf9\x04\x00\x00\x00\x00\x00"
    body = b""
    for index in range(frames):
        if with_extension and index == 0:
            body += extension
        body += image_block
    return header + lsd + body + b"\x3b"


def _make_webp_vp8(width: int = 320, height: int = 240) -> bytes:
    payload = b"\x00\x00\x00" + b"\x9d\x01\x2a" + struct.pack(
        "<HH", width & 0x3FFF, height & 0x3FFF
    )
    return _wrap_webp(b"VP8 ", payload)


def _make_webp_vp8l(width: int = 100, height: int = 50) -> bytes:
    bits = ((width - 1) & 0x3FFF) | (((height - 1) & 0x3FFF) << 14)
    payload = b"\x2f" + struct.pack("<I", bits)
    return _wrap_webp(b"VP8L", payload)


def _make_webp_vp8x(width: int = 800, height: int = 600) -> bytes:
    payload = (
        b"\x00\x00\x00\x00"
        + (width - 1).to_bytes(3, "little")
        + (height - 1).to_bytes(3, "little")
    )
    return _wrap_webp(b"VP8X", payload)


def _wrap_webp(fourcc: bytes, payload: bytes) -> bytes:
    chunk = fourcc + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def _make_pdf() -> bytes:
    return b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


def test_media_constants_and_supported_mappings():
    """15MB 定数および対応拡張子・MIME タイプの定義が仕様通りであること"""
    assert MAX_SINGLE_ATTACHMENT_BYTES == 15 * 1024 * 1024
    assert MAX_REQUEST_ATTACHMENTS_BYTES == 15 * 1024 * 1024

    assert SUPPORTED_MEDIA_EXTENSIONS == {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".pdf": "application/pdf",
    }
    assert SUPPORTED_MEDIA_MIME_TYPES == frozenset(
        {
            "image/png",
            "image/jpeg",
            "image/webp",
            "image/gif",
            "application/pdf",
        }
    )


def test_detect_media_mime_type_magic_bytes_and_unknown():
    """マジックバイトから各メディアの MIME タイプを判定し、不明データは None を返すこと"""
    assert detect_media_mime_type(_make_png()) == "image/png"
    assert detect_media_mime_type(_make_jpeg()) == "image/jpeg"
    assert detect_media_mime_type(_make_gif()) == "image/gif"
    assert detect_media_mime_type(b"GIF87a" + b"\x00" * 7) == "image/gif"
    assert detect_media_mime_type(_make_webp_vp8()) == "image/webp"
    assert detect_media_mime_type(_make_pdf()) == "application/pdf"
    # 先行空白を含む PDF にも対応（先頭 1024 バイト以内）
    assert detect_media_mime_type(b"  \n\t" + _make_pdf()) == "application/pdf"

    assert detect_media_mime_type(b"") is None
    assert detect_media_mime_type(b"plain text data") is None
    assert detect_media_mime_type(b"RIFF\x00\x00\x00\x00WAVE") is None


def test_extract_image_dimensions_all_formats_and_corrupt():
    """PNG / JPEG / GIF / WEBP(VP8, VP8L, VP8X) の解像度抽出と破損データ時の None 返却"""
    assert extract_image_dimensions(_make_png(128, 72), "image/png") == (128, 72)
    assert extract_image_dimensions(_make_jpeg(640, 480), "image/jpeg") == (640, 480)
    assert extract_image_dimensions(_make_gif(64, 32), "image/gif") == (64, 32)
    assert extract_image_dimensions(_make_webp_vp8(320, 240), "image/webp") == (320, 240)
    assert extract_image_dimensions(_make_webp_vp8l(100, 50), "image/webp") == (100, 50)
    assert extract_image_dimensions(_make_webp_vp8x(800, 600), "image/webp") == (800, 600)

    # 破損・途中終端・非対応 MIME は例外を出さず None
    assert extract_image_dimensions(b"\x89PNG\r\n\x1a\n", "image/png") is None
    assert extract_image_dimensions(b"\xff\xd8\xff\xc0\x00", "image/jpeg") is None
    assert extract_image_dimensions(b"GIF89a\x01", "image/gif") is None
    assert extract_image_dimensions(b"RIFF\x00\x00\x00\x00WEBP", "image/webp") is None
    assert extract_image_dimensions(_make_png(), "application/pdf") is None
    assert extract_image_dimensions(b"garbage", "image/png") is None


def test_is_animated_gif_static_animated_and_corrupt():
    """Image Descriptor が 2 個以上でアニメーション True、破損時は False を返すこと"""
    assert is_animated_gif(_make_gif(frames=1)) is False
    assert is_animated_gif(_make_gif(frames=2)) is True
    assert is_animated_gif(_make_gif(frames=2, with_extension=True)) is True

    assert is_animated_gif(b"not a gif") is False
    assert is_animated_gif(b"GIF89a" + b"\x00" * 6) is False
    # Image Descriptor の途中で切れた破損データ
    assert is_animated_gif(b"GIF89a" + b"\x00" * 7 + b"\x2c\x00\x00") is False


def test_build_media_attachment_valid_extracts_metadata_and_sanitizes_name():
    """正常なメディアから MediaAttachment を構築し、パス除去・メタデータ抽出・注記生成を行うこと"""
    png_data = _make_png(128, 72)
    att = build_media_attachment(
        png_data,
        display_name="/home/user/secret/project/screen.png",
        expected_extension=".png",
    )
    assert att.mime_type == "image/png"
    assert att.display_name == "screen.png"
    assert att.width == 128
    assert att.height == 72
    assert att.is_animated is False
    assert att.is_image is True
    assert att.is_pdf is False
    assert att.size_bytes == len(png_data)
    assert att.format_metadata() == f"image/png, {att.format_size()}, 128×72"
    assert att.to_compaction_note() == (
        f"[添付: screen.png (image/png, {att.format_size()}, 128×72)]"
    )
    # ローカル物理パスが一切保持されないこと
    assert "/home/user" not in att.display_name
    assert "\\" not in att.display_name

    # Windows パスの basename 正規化
    win_att = build_media_attachment(
        _make_jpeg(640, 480),
        display_name=r"C:\Users\dev\pictures\photo.JPG",
        expected_extension="jpg",
    )
    assert win_att.display_name == "photo.JPG"
    assert win_att.mime_type == "image/jpeg"
    assert win_att.width == 640 and win_att.height == 480

    # PDF
    pdf_att = build_media_attachment(
        _make_pdf(),
        display_name="/tmp/docs/spec.pdf",
        expected_extension=".pdf",
    )
    assert pdf_att.mime_type == "application/pdf"
    assert pdf_att.display_name == "spec.pdf"
    assert pdf_att.is_pdf is True
    assert pdf_att.is_image is False
    assert pdf_att.width is None and pdf_att.height is None
    assert pdf_att.format_metadata() == f"application/pdf, {pdf_att.format_size()}"

    # アニメーション GIF 判定
    gif_att = build_media_attachment(
        _make_gif(64, 32, frames=2),
        display_name="anim.gif",
        expected_extension=".gif",
    )
    assert gif_att.is_animated is True
    assert gif_att.width == 64 and gif_att.height == 32

    static_gif_att = build_media_attachment(
        _make_gif(64, 32, frames=1),
        display_name="static.gif",
        expected_extension=".gif",
    )
    assert static_gif_att.is_animated is False


def test_build_media_attachment_rejects_empty_oversize_invalid_and_mismatch():
    """空ファイル・15MB 超・非対応形式・拡張子矛盾を明確な ValueError で拒否すること"""
    with pytest.raises(ValueError, match="空"):
        build_media_attachment(b"", display_name="empty.png")

    with pytest.raises(ValueError, match="bytes"):
        build_media_attachment("not bytes", display_name="a.png")  # type: ignore[arg-type]

    # 15MB 超（PNG シグネチャ + 上限バイト数）
    oversize = b"\x89PNG\r\n\x1a\n" + b"\x00" * MAX_SINGLE_ATTACHMENT_BYTES
    with pytest.raises(ValueError, match="上限"):
        build_media_attachment(oversize, display_name="huge.png")

    with pytest.raises(ValueError, match="未対応"):
        build_media_attachment(b"plain text", display_name="fake.png")

    with pytest.raises(ValueError, match="一致"):
        build_media_attachment(
            _make_png(),
            display_name="fake.jpg",
            expected_extension=".jpg",
        )

    with pytest.raises(ValueError, match="未対応"):
        build_media_attachment(
            _make_png(),
            display_name="image.txt",
            expected_extension=".txt",
        )


def test_media_attachment_immutability_validation_and_formatting():
    """MediaAttachment の不変性・入力検証・既定名補完・サイズ整形を検証する"""
    att = MediaAttachment(mime_type="  IMAGE/PNG  ", data=b"abc", display_name="a.png")
    assert att.mime_type == "image/png"
    assert att.display_name == "a.png"

    with pytest.raises(FrozenInstanceError):
        att.display_name = "b.png"  # type: ignore[misc]

    with pytest.raises(ValueError, match="mime_type"):
        MediaAttachment(mime_type="   ", data=b"abc", display_name="a.png")

    with pytest.raises(ValueError, match="bytes"):
        MediaAttachment(mime_type="image/png", data="abc", display_name="a.png")  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="空"):
        MediaAttachment(mime_type="image/png", data=b"", display_name="a.png")

    # display_name が空・パス終端の場合は MIME に応じた既定名を補完する
    assert MediaAttachment(
        mime_type="image/png", data=b"abc", display_name=""
    ).display_name == "attachment.png"
    assert MediaAttachment(
        mime_type="application/pdf", data=b"abc", display_name="/tmp/"
    ).display_name == "attachment.pdf"
    assert MediaAttachment(
        mime_type="application/octet-stream", data=b"abc", display_name=".."
    ).display_name == "attachment.bin"
    assert MediaAttachment(
        mime_type="image/png", data=b"abc", display_name=r"dir\sub\pic.png"
    ).display_name == "pic.png"

    # サイズ整形
    assert format_byte_size(512) == "512B"
    assert format_byte_size(1536) == "1.5KB"
    assert format_byte_size(128 * 1024) == "128KB"
    assert format_byte_size(2_516_582) == "2.4MB"
    assert format_byte_size(MAX_SINGLE_ATTACHMENT_BYTES) == "15MB"

    assert MediaAttachment(
        mime_type="image/png", data=b"x" * 512, display_name="a.png"
    ).format_size() == "512B"

    # width / height の片方しか無い場合は解像度表記を付与しない
    partial = MediaAttachment(
        mime_type="image/png",
        data=b"abc",
        display_name="a.png",
        width=10,
    )
    assert partial.format_metadata() == "image/png, 3B"


def test_media_module_has_no_external_sdk_or_ui_dependencies():
    """media.py が外部 SDK や UI フレームワークに依存しないこと"""
    project_root = Path(__file__).resolve().parent.parent
    tree = ast.parse(
        (project_root / "src/gemio/core/media.py").read_text(encoding="utf-8")
    )
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    forbidden = {"google", "openai", "anthropic", "textual", "rich"}
    assert not (roots & forbidden)
