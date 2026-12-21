"""
Gemio コア汎用ユーティリティ（入力テキスト診断・無害化・SHA-256ハッシュ計算）モジュール。

外部SDK・UIフレームワークに依存せず、以下を提供します:
- `compute_sha256`: 文字列の SHA-256 ダイジェスト計算
- `sanitize_pasted_text`: 不可視文字（ゼロ幅文字・Bidi制御文字）およびチャット制御トークンの除去
- `diagnose_user_pasted_text`: テキスト内の機密トークン・ローカルパス・不可視文字・IPI疑い等の診断
"""

from dataclasses import dataclass
import hashlib
import re
from typing import Literal

DIAGNOSIS_CAUTION_CHARS = 8_000
DIAGNOSIS_WARNING_CHARS = 20_000

SizeLevel = Literal["normal", "caution", "warning"]

# ブロック対象とする既知の機密トークン・秘密鍵パターン
_SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "秘密鍵ヘッダ (PEM / SSH Private Key)",
        re.compile(r"-----BEGIN [A-Z0-9 _-]+-----"),
    ),
    (
        "Google API キー形式 (AIza...)",
        re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    ),
    (
        "API シークレットキー形式 (sk-...)",
        re.compile(r"\bsk-[0-9A-Za-z_-]{20,}\b"),
    ),
    (
        "GitHub トークン形式 (ghp_/github_pat_...)",
        re.compile(r"\b(?:gh[pousr]_[0-9A-Za-z]{20,}|github_pat_[0-9A-Za-z_]{20,})\b"),
    ),
    (
        "Slack トークン形式 (xox...)",
        re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{15,}\b"),
    ),
    (
        "AWS アクセスキー形式 (AKIA...)",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    ),
    (
        "Tavily API キー形式 (tvly-...)",
        re.compile(r"\btvly-[0-9A-Za-z_-]{16,}\b"),
    ),
    (
        "環境変数/設定の機密代入 (API_KEY/SECRET/TOKEN/PASSWORD=...)",
        re.compile(
            r"(?i)\b[A-Z0-9_]*(?:API_KEY|SECRET|SECRET_KEY|TOKEN|PASSWORD|PRIVATE_KEY)\s*[:=]\s*['\"]?[^\s'\"]{8,}"
        ),
    ),
)

# テキスト内でブロックはせず注意喚起のみ行うローカル絶対パス表記
_GENERAL_LOCAL_PATH_RE = re.compile(
    r"(?:[A-Za-z]:\\(?:Users|home|workspace|projects?|work|tmp|var|etc)\\[^\s'\"<>]+|(?<![:/\w])/(?:home|Users|root|var/folders)/[^\s'\"<>]+)"
)

# 不可視文字（ゼロ幅文字・Bidi制御文字）およびチャットテンプレート制御トークン
_INVISIBLE_CHARS_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]"
)
_CONTROL_TOKEN_RE = re.compile(
    r"<\|(?:im_start|im_end|system|user|assistant|endoftext|eot_id|start_header_id|end_header_id)\|>"
)

# 外部記事中の HTML 残骸・間接プロンプトインジェクション（IPI）疑いパターン（警告のみ）
_IPI_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("<script> タグの残骸", re.compile(r"(?i)<script\b")),
    ("HTML コメント (<!-- ... -->)", re.compile(r"<!--")),
    (
        "英語の命令上書き表現 (ignore previous instructions 等)",
        re.compile(
            r"(?i)\b(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions?|rules?|prompts?)\b"
        ),
    ),
    (
        "英語のシステム指示改変表現",
        re.compile(r"(?i)\b(?:override|replace)\s+(?:the\s+)?system\s+prompt\b"),
    ),
    (
        "日本語の命令上書き表現 (以前の指示を無視 等)",
        re.compile(r"(?:これまで|以前|上記)の(?:指示|ルール|命令)を(?:すべて)?無視"),
    ),
)


@dataclass(frozen=True)
class InputTextDiagnosis:
    """外部送信・取り込み前テキストの安全性・サイズ診断結果。"""

    char_count: int
    line_count: int
    estimated_tokens: int
    size_level: SizeLevel
    blocking_secrets: tuple[str, ...] = ()
    path_warnings: tuple[str, ...] = ()
    invisible_char_count: int = 0
    control_token_hits: tuple[str, ...] = ()
    injection_warnings: tuple[str, ...] = ()

    @property
    def has_blocking_secrets(self) -> bool:
        """ブロックすべき明確な機密情報が含まれるかどうかを返します。"""
        return bool(self.blocking_secrets)

    @property
    def needs_sanitization(self) -> bool:
        """無害化対象（不可視文字または制御トークン）が含まれるかを返します。"""
        return self.invisible_char_count > 0 or bool(self.control_token_hits)

    @property
    def has_warnings(self) -> bool:
        """注意喚起すべき警告（サイズ超過・パス表記・不可視文字・IPI疑い）があるかを返します。"""
        return (
            self.size_level != "normal"
            or bool(self.path_warnings)
            or self.needs_sanitization
            or bool(self.injection_warnings)
        )


def compute_sha256(text: str) -> str:
    """与えられた文字列の SHA-256 ハッシュ値（16進文字列）を計算して返します。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sanitize_pasted_text(text: str) -> str:
    """
    テキストから不可視文字（ゼロ幅文字・Bidi制御文字）と
    チャットテンプレート制御トークンを除去して返します。
    """
    if not text:
        return ""
    cleaned = _INVISIBLE_CHARS_RE.sub("", text)
    cleaned = _CONTROL_TOKEN_RE.sub("", cleaned)
    return cleaned


def diagnose_user_pasted_text(
    text: str,
    *,
    forbidden_paths: list[str] | None = None,
) -> InputTextDiagnosis:
    """
    テキストの安全性・サイズを診断し、InputTextDiagnosis を返します。

    - APIキー・秘密鍵・機密代入形式: blocking_secrets に記録（ブロック対象）
    - ローカル物理パス表記: path_warnings に記録（ブロックせず注意喚起のみ）
    - 不可視文字・制御トークン: invisible_char_count / control_token_hits に記録（無害化推奨）
    - IPI 疑い表現・HTML 残骸: injection_warnings に記録（注意喚起のみ）
    """
    raw = text or ""
    char_count = len(raw)
    line_count = len(raw.splitlines()) if raw else 0
    if char_count == 0:
        estimated_tokens = 0
    else:
        utf8_bytes = len(raw.encode("utf-8", errors="ignore"))
        estimated_tokens = max(1, (utf8_bytes + 2) // 3)

    if char_count >= DIAGNOSIS_WARNING_CHARS:
        size_level: SizeLevel = "warning"
    elif char_count >= DIAGNOSIS_CAUTION_CHARS:
        size_level = "caution"
    else:
        size_level = "normal"

    blocking_secrets: list[str] = []
    for label, pat in _SECRET_RULES:
        if pat.search(raw):
            blocking_secrets.append(label)

    path_warnings: list[str] = []
    if forbidden_paths:
        lowered = raw.lower()
        norm_slash = lowered.replace("\\", "/")
        for raw_path in forbidden_paths:
            if not raw_path:
                continue
            stripped_path = raw_path.strip()
            norm_path = stripped_path.replace("\\", "/").rstrip("/")
            if len(norm_path) < 4:
                continue
            if stripped_path.lower() in lowered or norm_path.lower() in norm_slash:
                path_warnings.append("作業環境またはホームディレクトリのローカルパス")
                break
    if not path_warnings and _GENERAL_LOCAL_PATH_RE.search(raw):
        path_warnings.append("ローカル環境風の絶対パス文字列 (/home/..., C:\\Users\\... 等)")

    invisible_char_count = len(_INVISIBLE_CHARS_RE.findall(raw))
    control_token_hits = tuple(dict.fromkeys(_CONTROL_TOKEN_RE.findall(raw)))

    injection_warnings: list[str] = []
    for label, pat in _IPI_RULES:
        if pat.search(raw):
            injection_warnings.append(label)

    return InputTextDiagnosis(
        char_count=char_count,
        line_count=line_count,
        estimated_tokens=estimated_tokens,
        size_level=size_level,
        blocking_secrets=tuple(blocking_secrets),
        path_warnings=tuple(path_warnings),
        invisible_char_count=invisible_char_count,
        control_token_hits=control_token_hits,
        injection_warnings=tuple(injection_warnings),
    )


__all__ = [
    "DIAGNOSIS_CAUTION_CHARS",
    "DIAGNOSIS_WARNING_CHARS",
    "InputTextDiagnosis",
    "SizeLevel",
    "compute_sha256",
    "diagnose_user_pasted_text",
    "sanitize_pasted_text",
]
