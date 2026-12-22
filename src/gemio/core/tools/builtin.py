"""
Gemio 標準組み込みツール定義モジュール。
"""

import datetime

from gemio.core.tools.policy import ApprovalRequirement, ToolPolicy
from gemio.core.tools.registry import Toolset

BUILTIN_TOOLSET_NAME = "datetime"

WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def get_current_datetime() -> str:
    """
    現在の日時を "YYYY-MM-DD HH:MM:SS (Mon) +09:00" 形式の文字列で取得します。
    Args:
        なし
    Returns:
        日付・時刻・英語3文字曜日・タイムゾーンオフセット（±HH:MM）を含む現在の日時文字列。
    """
    now = datetime.datetime.now().astimezone()
    weekday = WEEKDAY_NAMES[now.weekday()]
    offset_raw = now.strftime("%z")
    if offset_raw:
        offset = f"{offset_raw[:3]}:{offset_raw[3:]}"
    else:
        offset = "+00:00"
    return f"{now.strftime('%Y-%m-%d %H:%M:%S')} ({weekday}) {offset}"


agent_tools = [
    get_current_datetime,
]


def get_builtin_toolset() -> Toolset:
    """標準の日時取得ツールセット（常時有効・読み取り専用ポリシー）を生成して返します。"""
    return Toolset.from_callables(
        name=BUILTIN_TOOLSET_NAME,
        description="現在の日時を取得する標準ユーティリティツールセット",
        funcs=agent_tools,
        always_active=True,
        default_policy=ToolPolicy(
            approval=ApprovalRequirement.READ_ONLY,
            triggers_circuit_breaker=False,
            blocked_when_rejection_pending=False,
        ),
        trust_origin="builtin",
    )
