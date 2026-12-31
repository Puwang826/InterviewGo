"""本机工作台的只读续接摘要。按类别限量取数，不读取资料正文或讨论原话。"""

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from app.workspace import Workspace
from app.workspace.store import job_view

LIMIT = 8
STAGES = {
    "submitted": "已投",
    "planned": "待投",
    "unknown": "进度未知",
    "active": "待核对",
    "draft": "申请草稿",
}
FILES = {"resume": "简历", "material": "面试资料", "note": "笔记", "web": "网页"}


async def _jobs(store: Workspace, conn: AsyncConnection) -> list[dict]:
    j, a, p = (store.tables[k].c for k in ("opportunity", "application", "application_progress"))
    query = (
        store.job_query()
        .outerjoin(store.tables["application_progress"], p.application_id == a.id)
        .add_columns(j.created_at, p.pending)
        .order_by(j.created_at.desc(), j.id)
        .limit(LIMIT)
    )
    items = []
    for row in (await conn.execute(query)).mappings():
        # 与清单共用历史岗位名拆分。此处时间是录入时间，不以投递日期代替。
        job = job_view(dict(row))
        stage = job["status"] if job["submitted"] else job["pending"] or job["status"]
        items.append(
            dict(
                kind="job",
                id=job["id"],
                revision=job["revision"],
                title=f"{job['company']} · {job['title']}",
                subtitle=STAGES[stage],
                at=job["created_at"],
            )
        )
    return items


async def _files(store: Workspace, conn: AsyncConnection) -> list[dict]:
    files, entries = (store.tables[k] for k in ("material_version", "library_entry"))
    f, e = files.c, entries.c
    # 一个原件版本可以有一条同编号的分类记录。元数据修订号与原件版本分别保留。
    merged = sa.union_all(
        sa.select(
            f.id,
            f.name.label("title"),
            f.kind,
            f.version,
            sa.func.coalesce(e.revision, 0).label("revision"),
            sa.func.coalesce(e.updated_at, f.created_at).label("at"),
        ).select_from(files.outerjoin(entries, e.id == f.id)),
        sa.select(e.id, e.title, e.kind, sa.null(), e.revision, e.updated_at).where(
            e.kind.in_(("note", "web"))
        ),
    ).subquery()
    query = sa.select(merged).order_by(merged.c.at.desc(), merged.c.id).limit(LIMIT)
    return [
        dict(
            kind="file",
            id=row.id,
            revision=row.revision,
            title=row.title,
            subtitle=FILES[row.kind] + (f" · V{row.version}" if row.version else ""),
            at=row.at,
        )
        for row in await conn.execute(query)
    ]


async def _prep(store: Workspace, conn: AsyncConnection) -> list[dict]:
    projects, questions, turns = (
        store.tables[k] for k in ("prep_project", "prep_question", "prep_turn")
    )
    p, q, t = projects.c, questions.c, turns.c
    # 整体讨论和单题是不同的续接位置。选了题后仍可按原来讨论的时间找到前者。
    discussion = (
        sa.select(t.project_id, sa.func.max(t.created_at).label("at"))
        .where(t.question_id.is_(None), t.role == "user")
        .group_by(t.project_id)
        .subquery()
    )
    project_at = sa.case((p.current_id.is_(None), p.updated_at), else_=discussion.c.at)
    project_rows = (
        sa.select(p.id, p.revision, p.name, discussion.c.at.label("spoke"), project_at.label("at"))
        .select_from(projects.outerjoin(discussion, p.id == discussion.c.project_id))
        .where(project_at.is_not(None))
        .order_by(project_at.desc(), p.id)
        .limit(LIMIT)
    )
    items = [
        dict(
            kind="project",
            id=row.id,
            question_id=None,
            revision=row.revision,
            title=row.name,
            subtitle="整体讨论" if row.spoke else "备面条目",
            at=row.at,
        )
        for row in await conn.execute(project_rows)
    ]
    last = (
        sa.select(t.project_id, t.question_id, sa.func.max(t.created_at).label("at"))
        .where(t.question_id.is_not(None))
        .group_by(t.project_id, t.question_id)
        .subquery()
    )
    # 手动选题也能续接。其他题只使用该题的实际讨论时间，不套用项目更新时间。
    at = sa.case((q.id == p.current_id, p.updated_at), else_=last.c.at)
    question_rows = (
        sa.select(p.id, p.revision, p.name, q.id.label("question_id"), q.text, at.label("at"))
        .select_from(
            projects.join(questions, q.project_id == p.id).outerjoin(
                last, (last.c.project_id == p.id) & (last.c.question_id == q.id)
            )
        )
        .where(at.is_not(None))
        .order_by(at.desc(), p.id, q.id)
        .limit(LIMIT)
    )
    items.extend(
        dict(
            kind="question",
            id=row.id,
            question_id=row.question_id,
            revision=row.revision,
            title=row.text,
            subtitle=row.name,
            at=row.at,
        )
        for row in await conn.execute(question_rows)
    )
    return items


async def recent_items(store: Workspace) -> list[dict]:
    async with store.transaction() as conn:
        items = await _jobs(store, conn)
        items.extend(await _files(store, conn))
        items.extend(await _prep(store, conn))
    return sorted(items, key=lambda item: item["at"], reverse=True)
