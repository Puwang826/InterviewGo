"""书桌日程只读查询。可见范围与上轮建议只用于本机核对，不参与模型识别。"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from time import monotonic

import sqlalchemy as sa
from pydantic import Field, StrictBool

from app.agent.assistant.dialog import Intent
from app.api import Input, Name
from app.workspace.store import job_view


class CalendarView(Input):
    day: date = Field(le=date.max - timedelta(days=7))
    week: StrictBool
    id: Name | None = None
    previous: Name | None = None

    def period(self) -> tuple[date, bool] | None:
        if self.id:
            return None  # 已经进入场次等其他对象，没有可见周可沿用。
        return (_monday(self.day) if self.week else self.day, self.week)


@dataclass(frozen=True, slots=True)
class Advice:
    context: str
    period: tuple[date, bool]
    versions: tuple[tuple[str, int, int], ...]
    expires: float


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def local_now() -> datetime:
    """已约场次按本机墙上时间保存，规划说明和查询使用同一时钟。"""
    return datetime.now()


def _clarify(question: str):
    return dict(kind="clarify", question=question, candidates=[]), None


async def answer(
    store,
    conn,
    intent: Intent,
    view: CalendarView | None,
    previous: Advice | None,
    *,
    context: str,
    expires: float,
    now: datetime | None = None,
):
    now = now or local_now()
    today = now.date()
    visible = view.period() if view else None
    period = {
        "today": (today, False),
        "tomorrow": (today + timedelta(days=1), False),
        "this_week": (_monday(today), True),
        "next_week": (_monday(today) + timedelta(weeks=1), True),
    }.get(intent.period, visible)
    explaining = intent.operation == "explain"
    if explaining and (
        not previous
        or previous.expires <= monotonic()
        or previous.context != context
        or previous.period != period
        or visible != period
    ):
        return _clarify("没有可核对的上一条建议。想看哪天或哪周先准备哪场面试？")
    if not period:
        return _clarify("想看今天、明天、本周还是下周的面试？")
    start, week = period
    end = start + timedelta(days=7 if week else 1)
    rounds, applications, jobs = (
        store.tables[t] for t in ("interview_round", "application", "opportunity")
    )
    r, j = rounds.c, jobs.c
    query = (
        sa.select(
            r.id, r.revision, r.label, r.start, j.company, j.title, j.url,
            j.revision.label("job_revision"),
        )
        .select_from(rounds.join(applications).join(jobs))
        .where(
            r.status == "confirmed",
            r.start >= start.isoformat(),
            r.start < end.isoformat(),
            r.start > now.isoformat(timespec="minutes"),
        )
        .order_by(r.start, r.id)
    )
    rows = (await conn.execute(query)).mappings().all()
    versions = tuple((row.id, row.revision, row.job_revision) for row in rows)
    if explaining and previous.versions != versions:
        return _clarify("日程或岗位信息已有变化。要按现在的时间重新排个顺序吗？")
    appointments = [
        dict(
            id=row.id, company=row.company, title=job_view(dict(row))["title"],
            start=row.start, label=row.label,
        )
        for row in rows
    ]
    # 只有开始时间能唯一排出先后时才建议具体场次。并列时不拿内部编号做取舍。
    tied = len(rows) > 1 and rows[0].start == rows[1].start
    focus = rows[0].id if rows and not tied and intent.operation != "list" else None
    advice = Advice(context, period, versions, expires) if focus else None
    return dict(
        kind="calendar", operation=intent.operation, date=start.isoformat(), week=week,
        appointments=appointments, focus_id=focus,
    ), advice
