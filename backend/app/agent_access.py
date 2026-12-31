"""工作台的只读入口。导航走公共任务授权，核对和修改回到对应业务页。"""

from itertools import groupby

import sqlalchemy as sa
from fastapi import APIRouter, Response

from app.api import Ready
from app.prep.records import Records
from app.workspace import WorkspaceMissing

router = APIRouter(prefix="/api/v1/agent-access")


@router.get("/imports/{batch_id}")
async def imported_jobs(service: Ready, batch_id: str, response: Response):
    """只认保存时的行关联。改名、同名或更正进度均不影响定位。"""
    response.headers["Cache-Control"] = "no-store"
    imports = service.imports
    batch, row, job = imports.batches.c, imports.resolutions.c, imports.jobs.c
    async with service.store.transaction() as conn:
        if not await conn.scalar(sa.select(batch.id).where(batch.id == batch_id)):
            raise WorkspaceMissing("找不到该导入草稿。")
        links = await conn.execute(
            sa.select(row.number, row.job_id)
            .join(imports.jobs, row.job_id == job.id)
            .where(row.batch_id == batch_id)
            .order_by(row.number)
        )
        return {"items": [dict(link) for link in links.mappings()]}


def _origins(repo: Records):
    # 先限定到有片段或有效手写概括的本人发言，不载入项目材料、回答稿和助手回复。
    p, q, t, m = repo.p.c, repo.q.c, repo.turn.c, repo.memory.c
    fragment = repo.fragments.fragment.c
    return (
        sa.select(
            p.id.label("project_id"),
            p.name,
            q.id.label("question_id"),
            q.text,
            t.id.label("turn_id"),
            m.id.label("memory_id"),
            m.text.label("summary"),
        )
        .select_from(repo.p)
        .join(repo.q, q.project_id == p.id)
        .join(repo.turn, sa.and_(t.project_id == p.id, t.question_id == q.id))
        .outerjoin(repo.memory, sa.and_(m.question_id == q.id, m.turn_id == t.id, m.active))
        .where(
            t.role == "user",
            sa.or_(m.id.is_not(None), sa.exists().where(fragment.turn_id == t.id)),
        )
        .order_by(p.updated_at.desc(), p.id, q.ordinal, q.id, t.ordinal)
    )


@router.get("/knowledge")
async def knowledge(service: Ready, response: Response):
    """同一读事务复用原题的来源、失效和推测依据校验，只投影仍有效的内容。"""
    response.headers["Cache-Control"] = "no-store"
    items = []
    async with service.store.transaction() as conn:
        repo = Records(service.store, conn)
        rows = await conn.execute(_origins(repo))
        for project_id, origins in groupby(rows, key=lambda row: row.project_id):
            questions = {}
            for row in origins:
                q = questions.setdefault(
                    row.question_id,
                    dict(id=row.question_id, name=row.name, text=row.text, turns=[], memories=[]),
                )
                q["turns"].append(dict(id=row.turn_id, role="user"))
                if row.memory_id:
                    q["memories"].append(
                        dict(id=row.memory_id, turn_id=row.turn_id, text=row.summary)
                    )
            await repo.fragments.decorate(dict(id=project_id, questions=list(questions.values())))
            for q in questions.values():
                fragments = [
                    {key: f[key] for key in ("id", "turn_id", "kind", "text")}
                    for f in q["fragments"]
                    if f["active"]
                ]
                hypothesis = q["hypothesis"]
                if not fragments and not q["memories"]:
                    continue
                items.append(
                    dict(
                        project_id=project_id,
                        project_name=q["name"],
                        question_id=q["id"],
                        question=q["text"],
                        fragments=fragments,
                        memories=q["memories"],
                        hypothesis=hypothesis
                        if hypothesis and hypothesis["status"] == "active"
                        else None,
                    )
                )
    return {"items": items}
