"""
ツール実行ポリシー（ApprovalRequirement / ToolPolicy）および承認メッセージ整形モジュール。
"""

from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable


class ApprovalRequirement(str, Enum):
    """ツールの実行に必要な人間確認（Human-in-the-loop）のリスク区分。"""

    READ_ONLY = "read_only"
    WRITE_LOCAL = "write_local"
    HIGH_RISK = "high_risk"
    EXTERNAL_EGRESS = "external_egress"


def summarize_arg_value(
    value: Any,
    *,
    max_lines: int = 8,
    max_chars: int = 400,
    full_text: bool = False,
) -> str:
    """
    承認確認表示向けに引数値を安全にフォーマットします。
    `full_text=True` の場合（EXTERNAL_EGRESS 等）は文字列を省略せずそのまま返します。
    """
    if value is None:
        return "(なし)"

    if isinstance(value, str):
        if full_text:
            return value
        total_chars = len(value)
        lines = value.splitlines()
        total_lines = len(lines) if lines else (1 if total_chars > 0 else 0)
        if total_chars <= max_chars and total_lines <= max_lines:
            return value
        preview = value[:max_chars]
        preview_lines = preview.splitlines()
        if len(preview_lines) > max_lines:
            preview_lines = preview_lines[:max_lines]
        snippet = "\n".join(preview_lines)
        return (
            f"[規模: {total_chars} 文字 / {total_lines} 行（一部省略）]\n"
            f"{snippet}\n..."
        )

    if isinstance(value, (list, tuple, dict, set)):
        text = repr(value)
        if full_text or len(text) <= max_chars:
            return text
        return f"{text[:max_chars]}... (全 {len(value)} 件)"

    return repr(value)


@dataclass
class ToolPolicy:
    """
    単一ツールまたはツールセットのデフォルトとして適用される実行・承認・安全ガバナンスポリシー。
    """

    approval: ApprovalRequirement = ApprovalRequirement.WRITE_LOCAL
    triggers_circuit_breaker: bool = True
    blocked_when_rejection_pending: bool = True

    # 実行前静的検証フック: 問題があれば "[SECURITY_BLOCK] ..." 等のエラー文字列を返す（承認前にブロック）
    preflight_validator: Callable[[dict[str, Any]], str | None] | None = None
    # 承認モーダル用説明文フォーマッタ: 引数辞書から確認メッセージを構築
    approval_formatter: Callable[[dict[str, Any]], str] | None = None

    # 呼び出し回数上限（ToolPolicy 既定値。実行時にユーザー上書き可）
    default_max_calls_per_turn: int | None = None
    default_max_calls_per_session: int | None = None

    # 出力ガバナンス（不可視文字無害化・長さ制限・Spotlighting 境界保護）
    max_output_chars: int | None = None
    sanitize_output: bool = False
    wrap_as_untrusted_external: bool = False
    untrusted_source_label: str = "external_data"

    def requires_approval(self, approval_mode: str) -> bool:
        """
        現在の承認モード（'normal' | 'edit' | 'trust'）において
        このツールの実行前にユーザー確認が必要かどうかを判定します。
        """
        norm_mode = (approval_mode or "normal").strip().lower()
        if self.approval == ApprovalRequirement.READ_ONLY:
            return False
        if self.approval == ApprovalRequirement.EXTERNAL_EGRESS:
            # 外部データ送信・課金系ツールは TRUST モードを含む全モードで常に確認する
            return True
        if self.approval == ApprovalRequirement.HIGH_RISK:
            return norm_mode != "trust"
        # WRITE_LOCAL（デフォルト）または未知モードは安全側
        if norm_mode in ("edit", "trust"):
            return False
        return True


def format_tool_approval_description(
    tool_name: str,
    args: dict[str, Any],
    policy: ToolPolicy,
    *,
    toolset_name: str = "",
) -> str:
    """
    Human-in-the-loop 承認確認モーダルへ提示する説明文を生成します。
    `policy.approval_formatter` が指定されている場合はそれを優先し、
    未指定時は `EXTERNAL_EGRESS` では全引数を省略なしで表示します。
    """
    if policy.approval_formatter is not None:
        try:
            custom_desc = str(policy.approval_formatter(dict(args))).strip()
            if custom_desc:
                return custom_desc
        except Exception:
            pass

    is_external = policy.approval == ApprovalRequirement.EXTERNAL_EGRESS
    header = (
        f"外部通信ツールの実行（送信内容全文確認）: {tool_name}"
        if is_external
        else f"拡張ツールの実行: {tool_name}"
    )
    if toolset_name:
        header += f" [{toolset_name}]"

    if not args:
        return f"{header}\n  引数: (なし)"

    lines = [header]
    if is_external:
        lines.append("  ※以下のパラメータ内容が外部サービスへ送信されます。")
    lines.append("  引数:")
    for key, val in args.items():
        formatted = summarize_arg_value(val, full_text=is_external)
        if "\n" in formatted:
            indented = "\n".join(f"      {ln}" for ln in formatted.splitlines())
            lines.append(f"    - {key}:\n{indented}")
        else:
            lines.append(f"    - {key}: {formatted}")
    return "\n".join(lines)


__all__ = [
    "ApprovalRequirement",
    "ToolPolicy",
    "format_tool_approval_description",
    "summarize_arg_value",
]
