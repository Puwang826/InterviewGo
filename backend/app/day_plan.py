"""本机首页。只读进展与本人采纳的当日安排，计划不写回来源。"""

from datetime import date
from typing import Literal

import sqlalchemy as sa
from fastapi import APIRouter
from pydantic import Field, model_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api import Input, Ready
from app.recents import FILES, STAGES
from app.workspace import Workspace, WorkspaceConflict
from app.workspace.store import job_view

router = APIRouter(prefix="/api/v1/day-plan")


class Task(Input):
    # 关联项只存定位，名单、进度、题目和版本每次从本机原记录重新取。
    source: str | None = Field(
        default=None,
        pattern=r"^(?:(?:job|file|project)/[A-Za-z0-9_-]{1,64}|question/[A-Za-z0-9_-]{1,64}/[A-Za-z0-9_-]{1,64})$",
    )
    title: str | None = Field(
        default=None, min_length=1, max_length=160, pattern=r"^[^\x00-\x1f]+$"
    )
    version: int | None = Field(default=None, strict=True, ge=0)
    minutes: int = Field(strict=True, ge=1, le=1440)
    state: Literal["todo", "done", "skipped", "deferred"]
    reason: str | None = Field(default=None, min_length=1, max_length=320)

    @model_validator(mode="after")
    def one_target(self):
        if bool(self.source) == bool(self.title):
            raise ValueError("请选择一项已有记录，或填写自己的安排。")
        if bool(self.source) != (self.version is not None):
            raise ValueError("请核对计划中的来源版本。")
        return self


class Plan(Input):
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    revision: int = Field(strict=True, ge=0)
    available: int | None = Field(strict=True, ge=0, le=1440)
    tasks: list[Task] = Field(max_length=30)

    @model_validator(mode="after")
    def distinct(self):
        if len({(task.source, task.title) for task in self.tasks}) != len(self.tasks):
            raise ValueError("请合并重复的安排。")
        return self


def local_day() -> str:
    return date.today().isoformat()


async def _snapshot(store: Workspace, conn: AsyncConnection, plan: Plan) -> dict:
    # 首页只需要最近一个项目的进展及计划里引用的原件定位。无讨论原话、简历正文或草稿。
    linked = {task.source for task in plan.tasks if task.source}
    targets = {}
    jobs = [key.split("/")[1] for key in linked if key.startswith("job/")]
    if jobs:
        j, a, progress = (
            store.tables[n] for n in ("opportunity", "application", "application_progress")
        )
        query = (
            store.job_query()
            .outerjoin(progress, progress.c.application_id == a.c.id)
            .add_columns(j.c.created_at, progress.c.pending)
            .where(j.c.id.in_(jobs))
        )
        for row in (await conn.execute(query)).mappings():
            job = job_view(dict(row))
            stage = "submitted" if job["submitted"] else job["pending"] or job["status"]
            targets["job/" + job["id"]] = dict(
                kind="job",
                id=job["id"],
                revision=job["revision"],
                at=job["created_at"],
                title=f"{job['company']} · {job['title']}",
                subtitle=STAGES[stage],
            )

    files = [key.split("/")[1] for key in linked if key.startswith("file/")]
    if files:
        original, entry = (store.tables[n] for n in ("material_version", "library_entry"))
        f, e = original.c, entry.c
        query = (
            sa.select(
                f.id,
                f.kind,
                f.name,
                f.version,
                f.created_at,
                sa.func.coalesce(e.revision, 0).label("revision"),
            )
            .select_from(original.outerjoin(entry, e.id == f.id))
            .where(f.id.in_(files))
        )
        for row in await conn.execute(query):
            targets["file/" + row.id] = dict(
                kind="file",
                id=row.id,
                revision=row.revision,
                at=row.created_at,
                title=row.name,
                subtitle=f"{FILES[row.kind]} · V{row.version}",
            )
        for row in await conn.execute(
            sa.select(e.id, e.kind, e.title, e.revision, e.updated_at).where(
                e.id.in_(files), e.kind.in_(("web", "note"))
            )
        ):
            targets["file/" + row.id] = dict(
                kind="file",
                id=row.id,
                revision=row.revision,
                at=row.updated_at,
                title=row.title,
                subtitle=FILES[row.kind],
            )

    p, q, t, a = (
        store.tables[n].c for n in ("prep_project", "prep_question", "prep_turn", "prep_answer")
    )
    recent = await conn.scalar(sa.select(p.id).order_by(p.updated_at.desc(), p.id).limit(1))
    projects = [key.split("/")[1] for key in linked if key.startswith("project/")]
    questions = [key.split("/")[2] for key in linked if key.startswith("question/")]
    project = None
    if recent:
        for row in await conn.execute(
            sa.select(p.id, p.name, p.revision, p.updated_at, p.current_id).where(
                p.id.in_([recent, *projects])
            )
        ):
            targets["project/" + row.id] = dict(
                kind="project",
                id=row.id,
                revision=row.revision,
                at=row.updated_at,
                title=row.name,
                subtitle="备面条目",
            )
            if row.id == recent:
                project = dict(
                    id=row.id,
                    name=row.name,
                    revision=row.revision,
                    current_id=row.current_id,
                    questions=[],
                )
        query = (
            sa.select(
                p.id,
                p.revision,
                p.updated_at,
                p.name,
                q.id.label("qid"),
                q.text,
                q.ordinal,
                sa.exists().where(t.question_id == q.id).label("discussed"),
                sa.exists().where(a.question_id == q.id, a.confirmed).label("organized"),
                sa.exists().where(a.question_id == q.id, ~a.confirmed).label("draft"),
            )
            .join_from(
                store.tables["prep_question"], store.tables["prep_project"], q.project_id == p.id
            )
            .where((q.project_id == recent) | q.id.in_(questions))
            .order_by(q.ordinal)
        )
        for row in await conn.execute(query):
            key = f"question/{row.id}/{row.qid}"
            targets[key] = dict(
                kind="question",
                id=row.id,
                question_id=row.qid,
                revision=row.revision,
                title=row.text,
                subtitle=row.name,
                at=row.updated_at,
                ordinal=row.ordinal,
                discussed=row.discussed,
                organized=row.organized,
                draft=row.draft,
            )
            if row.id == recent:
                project["questions"].append(key)
    return {"plan": plan, "targets": targets, "project": project}


@router.get("")
async def current(service: Ready):
    table = service.store.tables["day_plan"]
    async with service.store.transaction() as conn:
        today = local_day()
        row = (await conn.execute(sa.select(table).where(table.c.day == today))).mappings().first()
        plan = Plan(**row) if row else Plan(day=today, revision=0, available=None, tasks=[])
        result = await _snapshot(service.store, conn, plan)
        # 旧计划保持原样。来源变化后不沿用当时的排序理由，也不指向另一份原件。
        changed = False
        for task in plan.tasks:
            if task.source:
                version = result["targets"].get(task.source, {}).get("revision")
                if task.version != version:
                    changed = True
                    if version is not None:
                        task.version = version
        if changed:
            for task in plan.tasks:
                task.reason = None
        return result


@router.put("")
async def save(service: Ready, plan: Plan):
    table = service.store.tables["day_plan"]
    async with service.store.transaction(write=True) as conn:
        if plan.day != local_day():
            raise WorkspaceConflict("已跨到新的一天，请重新查看今天的安排。")
        match = table.c.day == plan.day
        revision = await conn.scalar(sa.select(table.c.revision).where(match))
        if (revision or 0) != plan.revision:
            raise WorkspaceConflict("今日计划已有更改，请重新读取后核对。")
        result = await _snapshot(service.store, conn, plan)
        for task in plan.tasks:
            if task.source and task.version != result["targets"].get(task.source, {}).get(
                "revision"
            ):
                raise WorkspaceConflict("计划中的原记录已改变，请重新读取后核对。")
        plan.revision += 1
        stmt = table.update().where(match) if revision else table.insert()
        await conn.execute(stmt.values(**plan.model_dump()))
        return result
