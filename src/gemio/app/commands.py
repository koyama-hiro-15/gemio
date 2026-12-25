"""
ユーザー入力およびスラッシュコマンドの構造化パーサモジュール。

UI フレームワークに依存せず、入力文字列を型付きのコマンドデータクラスまたは
通常プロンプト（ChatPromptInput）へ変換します。
"""

from dataclasses import dataclass
from typing import Literal, Union


@dataclass(frozen=True)
class ChatPromptInput:
    """通常の対話プロンプト入力を表すデータクラス。"""

    text: str


@dataclass(frozen=True)
class ExitCommand:
    """アプリケーション終了コマンド (/exit, exit, quit)。"""


@dataclass(frozen=True)
class HelpCommand:
    """ヘルプ表示コマンド (/help, /h, help, /info)。"""


@dataclass(frozen=True)
class TokensCommand:
    """トークン使用量・コンテキスト診断表示コマンド (/tokens, /usage, /token)。"""


@dataclass(frozen=True)
class SandboxCommand:
    """サンドボックス環境・マウント保護診断コマンド (/sandbox, /status, /container)。"""


@dataclass(frozen=True)
class ClearCommand:
    """対話セッションリセットコマンド (/clear, /reset, /new)。"""

    invalid_args: str = ""


@dataclass(frozen=True)
class EditModeCommand:
    """エディットモード切替コマンド (/edit [on|off])。enable=None はトグルを表します。"""

    enable: bool | None = None


@dataclass(frozen=True)
class TrustModeCommand:
    """トラストモード切替コマンド (/trust, /auto [on|off])。enable=None はトグルを表します。"""

    enable: bool | None = None


@dataclass(frozen=True)
class ModelCommand:
    """AIモデル切替コマンド (/model [name])。target_model=None は対話選択を表します。"""

    target_model: str | None = None


@dataclass(frozen=True)
class ThinkingCommand:
    """思考の深度設定コマンド (/thinking, /think [level])。level=None は選択UI表示を表す。"""

    level: str | None = None


@dataclass(frozen=True)
class CopyCommand:
    """直近のAI回答をクリップボードへコピーするコマンド (/copy, /cp)。"""


@dataclass(frozen=True)
class CompactCommand:
    """古い対話ターン群を構造化要約へ圧縮するコマンド (/compact [keep_recent_turns])。"""

    keep_recent_turns: int = 2


@dataclass(frozen=True)
class RewindCommand:
    """直近の対話ターンを指定数だけ巻き戻すコマンド (/rewind, /undo [steps])。"""

    steps: int = 1


@dataclass(frozen=True)
class ToolsCommand:
    """拡張ツールセット管理コマンド (/tools [enable <name> | disable <name>])。"""

    action: Literal["open", "enable", "disable"] = "open"
    target: str = ""


@dataclass(frozen=True)
class RedrawCommand:
    """TUI画面を強制再描画・復旧するコマンド (/redraw, /refresh)。"""


@dataclass(frozen=True)
class AttachCommand:
    """ファイル添付コマンド (/attach [path | --clear | -c])。"""

    action: Literal["open", "add", "clear"] = "open"
    target: str = ""


ParsedInput = Union[
    ChatPromptInput,
    ExitCommand,
    HelpCommand,
    TokensCommand,
    SandboxCommand,
    ClearCommand,
    EditModeCommand,
    TrustModeCommand,
    ModelCommand,
    ThinkingCommand,
    CopyCommand,
    CompactCommand,
    RewindCommand,
    ToolsCommand,
    RedrawCommand,
    AttachCommand,
]


def _parse_optional_bool_flag(arg: str) -> bool | None:
    norm = arg.strip().lower()
    if norm in {"on", "true", "enable"}:
        return True
    if norm in {"off", "false", "disable"}:
        return False
    return None


def _is_quoted_arg(arg: str) -> bool:
    """引数全体が対応するクォート（"..." または '...'）で囲まれているかを判定します。"""
    return len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in {'"', "'"}


def _strip_matching_quotes(arg: str) -> str:
    """
    前後の対応するクォートのみを剥がします。
    shlex.split は使用せず、Windows のバックスラッシュを含むパスを破壊しません。
    """
    if _is_quoted_arg(arg):
        return arg[1:-1]
    return arg


def parse_slash_command(raw_input: str) -> ParsedInput | None:
    """
    ユーザー入力文字列を解析し、対応するコマンドオブジェクトまたは ChatPromptInput を返します。
    空白のみの入力の場合は None を返します。
    """
    stripped = raw_input.strip()
    if not stripped:
        return None

    lower = stripped.lower()

    if lower in {"/exit", "exit", "quit"}:
        return ExitCommand()

    if lower in {"/help", "/h", "help", "/info"}:
        return HelpCommand()

    if lower in {"/tokens", "/usage", "/token"}:
        return TokensCommand()

    if lower in {"/sandbox", "/status", "/container"}:
        return SandboxCommand()

    if lower in {"/clear", "/reset", "/new"} or lower.startswith(
        ("/clear ", "/reset ", "/new ")
    ):
        parts = stripped.split(maxsplit=1)
        extra = parts[1].strip() if len(parts) > 1 else ""
        return ClearCommand(invalid_args=extra)

    if lower == "/edit" or lower.startswith("/edit "):
        parts = lower.split()
        enable = _parse_optional_bool_flag(parts[1]) if len(parts) > 1 else None
        return EditModeCommand(enable=enable)

    if lower in {"/trust", "/auto"} or lower.startswith(("/trust ", "/auto ")):
        parts = lower.split()
        enable = _parse_optional_bool_flag(parts[1]) if len(parts) > 1 else None
        return TrustModeCommand(enable=enable)

    if lower == "/model" or lower.startswith("/model "):
        parts = stripped.split(maxsplit=1)
        if len(parts) > 1 and parts[1].strip():
            return ModelCommand(target_model=parts[1].strip())
        return ModelCommand(target_model=None)

    if lower in {"/thinking", "/think"} or lower.startswith(
        ("/thinking ", "/think ")
    ):
        parts = stripped.split(maxsplit=1)
        if len(parts) > 1 and parts[1].strip():
            return ThinkingCommand(level=parts[1].strip())
        return ThinkingCommand(level=None)

    if lower in {"/copy", "/cp"}:
        return CopyCommand()

    if lower in {"/redraw", "/refresh"}:
        return RedrawCommand()

    if lower == "/compact" or lower.startswith("/compact "):
        parts = lower.split()
        keep_n = 2
        if len(parts) > 1 and parts[1].isdigit():
            keep_n = int(parts[1])
        return CompactCommand(keep_recent_turns=keep_n)

    if lower in {"/rewind", "/undo"} or lower.startswith(("/rewind ", "/undo ")):
        parts = lower.split()
        steps = 1
        if len(parts) > 1 and parts[1].isdigit() and int(parts[1]) > 0:
            steps = int(parts[1])
        return RewindCommand(steps=steps)

    if lower in {"/tools", "/tool"} or lower.startswith(("/tools ", "/tool ")):
        parts = stripped.split(maxsplit=2)
        if len(parts) == 1:
            return ToolsCommand(action="open")
        sub = parts[1].strip().lower()
        target = parts[2].strip() if len(parts) > 2 else ""
        if sub in {"enable", "on"} and target:
            return ToolsCommand(action="enable", target=target)
        if sub in {"disable", "off"} and target:
            return ToolsCommand(action="disable", target=target)
        return ToolsCommand(action="open")

    if lower == "/attach" or lower.startswith(("/attach ", "/attach\t")):
        parts = stripped.split(maxsplit=1)
        if len(parts) == 1:
            return AttachCommand(action="open")
        raw_target = parts[1].strip()
        if not raw_target:
            return AttachCommand(action="open")
        if _is_quoted_arg(raw_target):
            return AttachCommand(action="add", target=_strip_matching_quotes(raw_target))
        if raw_target.lower() in {"--clear", "-c"}:
            return AttachCommand(action="clear")
        return AttachCommand(action="add", target=raw_target)

    return ChatPromptInput(text=stripped)


__all__ = [
    "AttachCommand",
    "ChatPromptInput",
    "ClearCommand",
    "CompactCommand",
    "CopyCommand",
    "EditModeCommand",
    "ExitCommand",
    "HelpCommand",
    "ModelCommand",
    "ParsedInput",
    "RedrawCommand",
    "RewindCommand",
    "SandboxCommand",
    "ThinkingCommand",
    "TokensCommand",
    "ToolsCommand",
    "TrustModeCommand",
    "parse_slash_command",
]
