"""Agent 每次推理的输出需求。模型映射、等待时限和授权上限由应用统一核定。"""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class OutputBudget:
    tier: Literal["short", "synthesis", "structured"]
    wait: Literal["interactive", "long"]
    tokens: int


_SHORT = OutputBudget("short", "interactive", 1024)
_INVITATION = OutputBudget("short", "interactive", 2048)
_SYNTHESIS = OutputBudget("synthesis", "interactive", 4096)
_MULTI_STEP = OutputBudget("synthesis", "long", 4096)
_STRUCTURED = OutputBudget("structured", "long", 8192)

_TASKS = {
    "desk_lookup": _SHORT,
    "desk_dialog": _SHORT,
    # 首步也可能直接综合作答。主控、并查后的决策和专员沿用同一项授权。
    "desk_autonomy": _MULTI_STEP,
    "coach": _MULTI_STEP,
    "practice": _SYNTHESIS,
    # 当前条目的一次 chat 就可能生成整组问题、带引文的草稿及本轮理解。
    "prep_chat": _STRUCTURED,
    "prep_checklist": _STRUCTURED,
    "prep_answer": _STRUCTURED,
    "prep_discuss": _SYNTHESIS,
    "prep_interview": _SYNTHESIS,
    # 这里的 organize 是记忆批次，资料库的同名分类动作由原业务路径处理。
    "organize": _STRUCTURED,
    "reflect": _STRUCTURED,
    "assessment": _STRUCTURED,
    "route": _SHORT,
    "home": _SHORT,
    "busy": _SHORT,
    "reply_draft": _SHORT,
    "invitation": _INVITATION,
    "rank_slots": _SYNTHESIS,
    "today": _STRUCTURED,
    "session_prep": _STRUCTURED,
    "review_outline": _STRUCTURED,
    "review_discuss": _SYNTHESIS,
    "review_report": _STRUCTURED,
}


def policy(task: str) -> OutputBudget:
    """只接受应用已经确定的任务。建议值不改变调用次数，也不扩展已签发的权限。"""
    if not isinstance(task, str) or task not in _TASKS:
        raise ValueError("未配置该任务的输出预算。")
    return _TASKS[task]
