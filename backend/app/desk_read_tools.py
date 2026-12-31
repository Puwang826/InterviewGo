"""主助手受托读取的业务摘要。调用方先核对授权，工具每次各自读取本机快照。"""

import json
import re
from datetime import date, timedelta
from itertools import islice

import sqlalchemy as sa

from app.agent.assistant.dialog import Intent
from app.agent.assistant.local import compact
from app.desk_assistant_calendar import answer, local_now
from app.desk_assistant_queries import _applied, _label, _user_turns
from app.workspace.store import job_view

_LIMIT = 20
_CHARS = 8000
_PERIODS = ("today", "tomorrow", "this_week", "next_week")
_LINK = re.compile(
    r"(?:[a-z][a-z\d+.-]{0,20}://|www\.|(?:[a-z\d_-]{1,63}\.)+[a-z]{2,63}(?:/|(?=\s|$)))\S*"
    r"|(?<![a-f\d])[a-f\d]{8}-?[a-f\d]{4}-?[a-f\d]{4}-?[a-f\d]{4}-?[a-f\d]{12}(?![a-f\d])",
    re.I,
)
_OMITTED = "〔已省略〕"


def purpose(name: str, *, include_jd: bool = False, today: date | None = None) -> str:
    if name == "calendar":
        day = today or local_now().date()
        return (
            f"当地今天 {day} 周{'一二三四五六日'[day.weekday()]}，明天 {day + timedelta(days=1)}。"
            "query 选 today 今天、tomorrow 明天、this_week 本周或 next_week 下周（周一至周日）。"
            "只查范围内尚未开始的已约面试，返回时间、公司、岗位和轮次。空结果仅限该范围。"
        )
    if name == "jobs":
        text = (
            "查公司、岗位、投递进度和日期。query 在公司和岗位名中匹配，空格分词须全部命中同一岗位，"
            "查空可减词，* 看最近。"
        )
        if include_jd:
            text += "仅关键词命中唯一岗位时可附最新岗位描述，同公司多岗需加岗位名缩小范围。"
        return text
    if name == "prep":
        return (
            "只查备面条目名、题名和进度。已有确认回答仅表示状态，不能读取或引用存稿、草稿或讨论正文。"
            "query 在条目名和题名中匹配，空格分词须全部命中同一条，查空可减词，* 看各条目当前题。"
        )
    raise ValueError("未开放该工具。")


def _title(text: str) -> str:
    return _label(_LINK.sub(_OMITTED, text))


def _terms(query: str) -> list[str]:
    if query == "*":
        return []
    words = [compact(word) for word in query.split()]
    if not words or not all(words):
        raise ValueError("请提供查询关键词。")
    return words


def _matches(terms, left, right):
    if not terms:
        return True
    text = compact(left + right)
    return all(term in text for term in terms)


def _pack(rows, partial=False, **scope):
    items = list(islice(rows, _LIMIT + 1))
    if not items and not scope:
        return "[]"
    if len(items) > _LIMIT:
        partial = True
        items.pop()
    while True:
        encoded = json.dumps(
            dict(**scope, items=items, partial=partial), ensure_ascii=False, separators=(",", ":")
        )
        if len(encoded) <= _CHARS:
            return encoded
        if len(items) <= 1:
            raise ValueError("单条记录过长，请缩小查询范围。")
        # 只移除完整记录，不截断 JSON 或让未返回的记录被误作不存在。
        partial = True
        items.pop()


async def _calendar(store, conn, query):
    if query not in _PERIODS:
        raise ValueError("请指定今天、明天、本周或下周。")
    intent = Intent(action="interviews", period=query, operation="list")
    now = local_now()
    result, _ = await answer(store, conn, intent, None, None, context="", expires=0, now=now)
    start = date.fromisoformat(result["date"])
    rows = (
        dict(
            start=r["start"],
            company=_title(r["company"]),
            title=_title(r["title"]),
            label=_title(r["label"]),
        )
        for r in result["appointments"]
    )
    # 最后一步和专员可能看不到工具说明。查空也保留实际日期，不能跨周推断。
    return _pack(
        rows,
        period=query,
        local_date=now.date().isoformat(),
        start_date=start.isoformat(),
        end_date=(start + timedelta(days=6) if result["week"] else start).isoformat(),
        upcoming_only=True,
    )


async def _jobs(store, conn, terms, include_jd):
    j, a, p = (store.tables[k].c for k in ("opportunity", "application", "application_progress"))
    stmt = (
        store.job_query()
        .outerjoin(store.tables["application_progress"], p.application_id == a.id)
        .add_columns(p.pending)
        .order_by(j.created_at.desc(), j.id, a.id)
    )
    rows = []
    match_id = None
    async for row in (await conn.stream(stmt)).mappings():
        job = job_view(dict(row))
        company, title = job["company"], job["title"]
        if not _matches(terms, company, title):
            continue
        match_id = job["id"]
        # 与投递清单一致，已投优先，其余可有正在申请或草稿状态。
        stage = (
            "已投"
            if job["submitted"]
            else (
                {"draft": "草稿", "active": "申请中"}.get(
                    job["pending"], "待投" if job["status"] == "planned" else "进度未知"
                )
            )
        )
        day = _applied(job["applied_on"]) if job["submitted"] else None
        rows.append(
            dict(
                company=_title(company),
                title=_title(title),
                stage=stage,
                applied_on=day.isoformat() if day else None,
            )
        )
        if len(rows) > _LIMIT:
            break
    # 通配查最近、同名批次或未授权时，连岗位描述正文都不读取。
    partial = False
    if include_jd is True and terms and len(rows) == 1:
        d = store.tables["job_description"].c
        body = await conn.scalar(
            sa.select(d.body).where(d.job_id == match_id).order_by(d.revision.desc()).limit(1)
        )
        if body:
            text = _LINK.sub(_OMITTED, body)
            if _label(text) == "（仅本机可见）":
                text = _OMITTED
            rows[0]["jd"] = text[:2400]
            partial = text != body or len(text) > 2400
    return _pack(rows, partial)


async def _prep(store, conn, terms):
    projects, questions = store.tables["prep_project"], store.tables["prep_question"]
    p, q, a, t = projects.c, questions.c, store.tables["prep_answer"].c, store.tables["prep_turn"].c
    # 与书桌沿用同一讨论判定，投影仅取关系，不带发言、来源材料、草稿或回答正文。
    discussed = (
        _user_turns(store, dialog=True)
        .with_only_columns(t.project_id, t.question_id)
        .order_by(None)
        .distinct()
        .subquery()
    )
    d = discussed.c
    relation = q.project_id == p.id
    if not terms:
        relation = sa.and_(relation, q.id == p.current_id)
    stmt = (
        sa.select(
            p.name,
            q.text,
            d.project_id.is_not(None).label("discussed"),
            sa.exists().where(a.question_id == q.id, ~a.confirmed).label("draft"),
            sa.exists().where(a.question_id == q.id, a.confirmed).label("saved"),
        )
        .select_from(projects.outerjoin(questions, relation))
        .outerjoin(discussed, (d.project_id == p.id) & d.question_id.is_not_distinct_from(q.id))
        .order_by(p.updated_at.desc(), p.id, (p.current_id == q.id).desc(), q.ordinal)
    )
    rows = []
    async for row in await conn.stream(stmt):
        if not _matches(terms, row.name, row.text or ""):
            continue
        state = "已讨论" if row.discussed else "未讨论"
        if row.saved or row.draft:
            state = "草稿待核对" if row.draft else "已有确认回答"
        rows.append(
            dict(
                project=_title(row.name),
                question=_title(row.text) if row.text else None,
                state=state,
            )
        )
        if len(rows) > _LIMIT:
            break
    return _pack(rows)


async def read_tool(service, name: str, query: str, *, include_jd: bool = False, conn=None) -> str:
    if not isinstance(query, str) or len(query) > 240 or not query.strip():
        raise ValueError("请提供有效查询条件。")
    query = query.strip()
    store = service.store
    if conn is None:
        async with store.transaction() as current:
            return await read_tool(service, name, query, include_jd=include_jd, conn=current)
    if name == "calendar":
        return await _calendar(store, conn, query)
    if name == "jobs":
        return await _jobs(store, conn, _terms(query), include_jd)
    if name == "prep":
        return await _prep(store, conn, _terms(query))
    raise ValueError("未开放该工具。")
