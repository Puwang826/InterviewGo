"""工作台对话的本机检索。模型只能提议查询条件，不能指定本机对象。

dialog 沿用 resume_question。条目对话的 question_id 和 progress.question 同为 None，
progress.state 为 discussed。按 project_id 和 revision 打开条目对话，不选当前题，
也不带原题专用的 lookup_request_id。单题定位与投递版查询不变。
"""

from datetime import date

import sqlalchemy as sa

from app.agent.assistant.dialog import Intent
from app.agent.assistant.local import compact
from app.desk_assistant_queries import dialog_rows


async def exact_title(store, conn, message: str) -> bool:
    """完整名称或题干可直接在本机查找。无需凭几个词判断句意。"""
    q, p = store.tables["prep_question"].c, store.tables["prep_project"].c
    j = store.job_query().subquery().c
    return await conn.scalar(sa.select(sa.or_(
        sa.exists().where(q.text == message),
        sa.exists().where(p.name == message),
        sa.exists().where(j.submitted, sa.or_(j.company == message, j.title == message)),
    )))


async def local_matches(store, conn, message: str, *, exact: bool):
    if not compact(message):
        return []
    result = []
    for action in ("resume_question", "lookup_resume"):
        rows = await dialog_rows(store, conn, action=action, terms=(message,))
        for row in rows:
            if exact:
                progress = row["result"].get("progress")
                fields = (
                    (progress["project"], progress["question"])
                    if progress else (name for pair in row["names"] for name in pair)
                )
                if not any(s and compact(message) == compact(s) for s in fields):
                    continue
            result.append(row)
    return result


async def matches(store, conn, intent: Intent):
    if intent.action not in ("resume_question", "lookup_resume"):
        raise ValueError("本轮没有只读查询。")
    return await dialog_rows(
        store, conn, action=intent.action, day=intent.day, terms=intent.terms, latest=intent.latest,
        entry_name=intent.entry_name,
    )


def no_match(intent: Intent) -> str:
    day = {"today": "今天", "yesterday": "昨天", "any": "", "discussed": ""}.get(
        intent.day, intent.day
    )
    narrowed = "符合条件的" if intent.terms or intent.entry_name else ""
    if intent.action == "lookup_resume":
        return f"没找到{day}{narrowed}已投记录。"
    if intent.day == "any" and not intent.latest:
        return f"没找到{narrowed}备面讨论或题目。"
    return f"没找到你{day}参与过的{narrowed}备面讨论。"


def snapshot_day() -> str:
    return date.today().isoformat()
