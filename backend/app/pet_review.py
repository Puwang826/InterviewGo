"""只比较本人粘贴的项目、实习栏与本轮可编辑稿。无读页、模型调用或持久化。"""

import re
from dataclasses import dataclass
from itertools import pairwise
from unicodedata import normalize

from app.agent.webpage import _PROMPT_ONLY
from app.workspace.store import JobInputError


@dataclass(frozen=True)
class Finding:
    message: str
    same: bool = False


def experience_rows(items: list[dict]) -> list[int]:
    rows = []
    for i, item in enumerate(items):
        label = normalize("NFKC", item["label"])
        if re.search(r"项目|实习|\b(?:projects?|internships?)\b", label, re.I) and not (
            _PROMPT_ONLY.search("".join(label.split()))
        ):
            rows.append(i)
    return rows


def compare_experience(items: list[dict], pasted: dict[int, str]) -> dict[int, Finding]:
    """缺键表示本人未提供，空串表示本人明确标记空栏。相同只表示文字一致。"""
    rows = experience_rows(items)
    if not pasted:
        raise JobInputError("请粘贴至少一栏，或勾选官网留空的栏位。")
    if any(type(i) is not int or i not in rows for i in pasted):
        raise JobInputError("只能比对这次填写稿中的项目和实习栏。")
    if any(len(value) > 3500 for value in pasted.values()):
        raise JobInputError("每栏最多比对 3500 字，请缩短后再试。")

    def compact(value):
        return "".join(value.split())

    drafts = {i: compact(items[i]["answer"]) for i in rows}
    actual = {i: compact(value) for i, value in pasted.items()}
    result = {}
    for i, text in actual.items():
        if not text:
            result[i] = Finding("你标记了官网留空，请核对是否需要补填。")
        elif not drafts[i]:
            result[i] = Finding("本栏缺少可比对的填写稿，请按原经历核对。")
        elif pasted[i] == items[i]["answer"]:
            result[i] = Finding("粘贴内容与本栏填写稿一致。", same=True)
        elif text == drafts[i]:
            result[i] = Finding("文字相同，空格或分行不同，请核对格式。")
        else:
            other = [j for j in rows if j != i and text == drafts[j]]
            if len(other) == 1:
                result[i] = Finding(f"疑似错栏，文字与第 {other[0] + 1} 项填写稿相同。")
                continue
            # 只在两份不同的实质内容都完整出现时提示合并，避免把共用的短职称当作问题。
            merged = next(
                (
                    j
                    for j in rows
                    if min(len(drafts[i]), len(drafts[j])) >= 3
                    and drafts[i] not in drafts[j]
                    and drafts[j] not in drafts[i]
                    and drafts[i] in text
                    and drafts[j] in text
                ),
                None,
            )
            if merged is not None:
                result[i] = Finding(f"疑似合并，包含本栏和第 {merged + 1} 项的填写稿。")
            else:
                result[i] = Finding("粘贴内容与填写稿不同，请核对分工和表述。")

    for i, j in pairwise(rows):
        if not actual.get(i) or not actual.get(j) or result[i].same or result[j].same:
            continue
        if actual[i] + actual[j] in (drafts[i], drafts[j]):
            result[i] = result[j] = Finding(
                f"疑似拆分，第 {i + 1} 和第 {j + 1} 项合起来与一栏填写稿相同。"
            )
    return result
