"""面试日历。所有写操作均由本人发起，处理本机日程，不接受或发送外部邀约。"""

import hashlib
import json
from typing import Annotated, Literal
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import APIRouter
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api import Input, JobTitle, Name, Ready
from app.workspace import Workspace, WorkspaceConflict, WorkspaceMissing
from app.workspace.store import JobInputError, job_view, new_job, now

from .scheduling import (
    Local,
    Selection,
    Slot,
    Slots,
    Suggestion,
    attach_conflicts,
    draft,
    suggestions,
)

router = APIRouter(prefix="/api/v1/interviews")
Revision = Annotated[int, Field(ge=1, strict=True)]


class Details(Input):
    label: str = Field(default="", max_length=120)
    invitation: str = Field(default="", max_length=12000)
    format: str = Field(default="", max_length=120)
    location: str = Field(default="", max_length=4096)
    result: str = Field(default="", max_length=1500)
    follow_up: str = Field(default="", max_length=1500)


class RoundCreate(Details):
    operation_id: UUID
    job_id: Name
    job_revision: Revision
    application_id: Name | None = None
    status: Literal["invited", "confirmed", "finished"] = "invited"
    start: Local | None = None
    end: Local | None = None


class Candidate(Input):
    id: Name
    revision: Revision


class QuickJob(Input):
    company: Name
    title: JobTitle
    new_batch: list[Candidate] | None = Field(default=None, min_length=1)


class QuickRound(Details):
    """在新岗位下直接登记已确定的面试，岗位和日程共享一笔事务和回执。"""

    operation_id: UUID
    job: QuickJob
    status: Literal["confirmed"]
    start: Local
    end: Local | None = None


class RoundChange(Details):
    operation_id: UUID
    revision: Revision
    action: Literal["edit", "hold", "release", "confirm", "reopen", "finish", "cancel"]
    start: Local | None = None
    end: Local | None = None
    holds: Slots | None = None


class BusyCreate(Slot):
    operation_id: UUID


class BusyChange(Input):
    operation_id: UUID
    revision: Revision
    action: Literal["edit", "remove"]
    start: Local | None = None
    end: Local | None = None


def _round_query(store: Workspace) -> sa.Select:
    rounds = store.tables["interview_round"]
    application = store.tables["application"]
    job = store.tables["opportunity"]
    return (
        sa.select(
            rounds,
            application.c.job_id,
            job.c.company,
            job.c.title,
            job.c.url,
            job.c.revision.label("job_revision"),
        )
        .select_from(rounds.join(application).join(job))
        .order_by(rounds.c.updated_at.desc(), rounds.c.id)
    )


def _view(row) -> dict:
    item = job_view(dict(row))
    item.pop("url")
    return item


async def get_round(store: Workspace, conn: AsyncConnection, round_id: str) -> dict:
    """仅返回本轮的已存记录，不带其他轮次或私人占用。"""
    query = _round_query(store).where(store.tables["interview_round"].c.id == round_id)
    row = (await conn.execute(query)).mappings().one_or_none()
    if row is None:
        raise WorkspaceMissing("没有找到这轮面试。")
    return _view(row)


async def _records(store: Workspace, conn: AsyncConnection) -> tuple[list[dict], list[dict]]:
    rounds = (await conn.execute(_round_query(store))).mappings()
    table = store.tables["interview_busy"]
    busy = (await conn.execute(sa.select(table).order_by(table.c.start, table.c.id))).mappings()
    return [_view(row) for row in rounds], [dict(row) for row in busy]


async def calendar_view(store: Workspace, conn: AsyncConnection) -> dict:
    rounds, busy = await _records(store, conn)
    attach_conflicts(rounds, busy)
    return {"rounds": rounds, "busy": busy}


def _check_time(start: str | None, end: str | None, *, required: bool) -> None:
    if required and not start:
        raise JobInputError("请填写面试开始时间。")
    if end and (not start or start >= end):
        raise JobInputError("请核对起止时间，结束时间应在开始之后。")


def _change(item: dict, request: RoundChange) -> dict:
    action = request.action
    supplied = request.model_fields_set - {"operation_id", "revision", "action"}
    allowed = {
        "edit": set(Details.model_fields),
        "hold": {"holds"},
        "release": set(),
        "confirm": {"start", "end", "label", "format", "location", "invitation"},
        "reopen": set(),
        "finish": {"result", "follow_up"},
        "cancel": {"result", "follow_up"},
    }
    if supplied - allowed[action]:
        raise JobInputError("请将本次修改与其他操作分开核对。")
    if action == "edit":
        if not supplied:
            raise JobInputError("请先填写本轮需要修改的内容。")
        return request.model_dump(include=supplied)
    if item["status"] in {"cancelled", "finished"} and action != "reopen":
        raise WorkspaceConflict("本轮已结束或取消。请先核对当前进展。")
    if action == "hold":
        if not request.holds:
            raise JobInputError("请注明本人已向招聘方报出的候选时段。")
        # 只替换报给这一轮的时间。协商改期仍保留原约定，直至双方确定。
        return {"holds": list({(s.start, s.end): s.model_dump() for s in request.holds}.values())}
    if action == "release":
        return {"holds": []}
    if action == "finish":
        return request.model_dump(include=supplied) | {"status": "finished", "holds": []}
    if action == "confirm":
        _check_time(request.start, request.end, required=True)
        fields = request.model_dump(include=supplied) | {
            "status": "confirmed",
            "start": request.start,
            "end": request.end,
        }
    else:
        fields = request.model_dump(include=supplied) | {
            "status": "cancelled" if action == "cancel" else "invited",
            "start": None,
            "end": None,
        }
    if item["start"] and (item["start"], item["end"]) != (fields["start"], fields["end"]):
        fields["history"] = [*item["history"], {"start": item["start"], "end": item["end"]}]
    return fields | {"holds": []}


class Calendar:
    def __init__(self, store: Workspace, conn: AsyncConnection):
        self.store = store
        self.conn = conn
        self.rounds = store.tables["interview_round"]
        self.busy = store.tables["interview_busy"]
        self.receipts = store.tables["interview_receipt"]

    async def _with_job(self, request: QuickRound) -> RoundCreate | dict:
        _check_time(request.start, request.end, required=True)
        job = request.job
        match = await self.store.proposal(self.conn, job.company, job.title, None)
        choices = match["choices"]
        if job.new_batch is not None:
            expected = sorted((c["id"], c["revision"]) for c in choices)
            if expected != sorted((c.id, c.revision) for c in job.new_batch):
                raise WorkspaceConflict("相似岗位已变化，请重新核对。")
        elif choices:
            # 仅返回相似项，不生成新岗位、应聘或日程。历史名称也需本人确认。
            return {"choices": choices}
        # 直接约面不代表曾经投递或仍待投。投递进度留给本人补记。
        item = new_job(job.company, match["title"], match["url"])
        await self.conn.execute(self.store.tables["opportunity"].insert().values(**item))
        return RoundCreate(
            **request.model_dump(exclude={"job"}),
            job_id=item["id"],
            job_revision=item["revision"],
        )

    async def _application(self, request: RoundCreate) -> str:
        job = self.store.tables["opportunity"].c
        revision = await self.conn.scalar(sa.select(job.revision).where(job.id == request.job_id))
        if revision is None:
            raise WorkspaceMissing("没有找到这个岗位。")
        if revision != request.job_revision:
            raise WorkspaceConflict("岗位已更新，请重新核对邀约归属。")
        apps = self.store.tables["application"]
        query = sa.select(apps.c.id).where(apps.c.job_id == request.job_id)
        ids = (await self.conn.scalars(query)).all()
        if request.application_id:
            if request.application_id not in ids:
                raise WorkspaceConflict("所选应聘与当前岗位不匹配。")
            return request.application_id
        if len(ids) > 1:
            raise WorkspaceConflict("这个岗位对应多次应聘，请先核对具体应聘。")
        if ids:
            return ids[0]
        # 允许直接从邀约开始。不推断已投，不修改投递日期、实际简历或待核对状态。
        app_id = uuid4().hex
        await self.conn.execute(
            apps.insert().values(id=app_id, job_id=request.job_id, submitted=False)
        )
        return app_id

    async def _create_round(self, request: RoundCreate) -> str:
        if request.status == "invited" and (request.start or request.end):
            raise JobInputError("尚未敲定时不登记正式时间，请单独记录已报出的暂留时段。")
        _check_time(request.start, request.end, required=request.status == "confirmed")
        app_id = await self._application(request)
        c = self.rounds.c
        if request.invitation or request.start:
            same = []
            if request.invitation:
                same.append((c.invitation == request.invitation) & (c.label == request.label))
            if request.start:
                same.append(c.start == request.start)
            if await self.conn.scalar(
                sa.select(c.id).where(
                    c.application_id == app_id, c.status != "cancelled", sa.or_(*same)
                )
            ):
                raise WorkspaceConflict("同次应聘已有相同邀约或开始时间，请在原轮次核对更新。")
        target = uuid4().hex
        stamp = now()
        fields = request.model_dump(include=set(Details.model_fields) | {"start", "end", "status"})
        await self.conn.execute(
            self.rounds.insert().values(
                **fields,
                id=target,
                application_id=app_id,
                revision=1,
                holds=[],
                history=[],
                created_at=stamp,
                updated_at=stamp,
            )
        )
        return target

    async def _round(self, request: RoundCreate | RoundChange, target: str | None) -> str:
        if isinstance(request, RoundCreate):
            return await self._create_round(request)
        item = await get_round(self.store, self.conn, target)
        if item["revision"] != request.revision:
            raise WorkspaceConflict("本轮面试已更新，请刷新后核对。")
        patch = _change(item, request)
        if patch.get("start") and patch["start"] != item["start"]:
            c = self.rounds.c
            if await self.conn.scalar(
                sa.select(c.id).where(
                    c.id != target,
                    c.application_id == item["application_id"],
                    c.status != "cancelled",
                    c.start == patch["start"],
                )
            ):
                raise WorkspaceConflict("同次应聘同一时间已有面试，请核对轮次。")
        if any(item[k] != v for k, v in patch.items()):
            await self.conn.execute(
                self.rounds.update()
                .where(self.rounds.c.id == target)
                .values(**patch, revision=request.revision + 1, updated_at=now())
            )
        return item["id"]

    async def _busy(self, request: BusyCreate | BusyChange, target: str | None) -> str:
        b = self.busy.c
        if isinstance(request, BusyChange):
            row = (await self.conn.execute(sa.select(self.busy).where(b.id == target))).first()
            if not row or row.revision != request.revision:
                raise WorkspaceConflict("这段标忙已改变，请刷新后核对。")
            if request.action == "remove":
                if request.start or request.end:
                    raise JobInputError("解除标忙时不能同时修改时间。")
                await self.conn.execute(self.busy.delete().where(b.id == target))
                return row.id
            if not request.start or not request.end or request.start >= request.end:
                raise JobInputError("请核对标忙的起止时间。")
        existing = await self.conn.scalar(
            sa.select(b.id).where(b.start == request.start, b.end == request.end)
        )
        if existing:
            if target and existing != target:
                raise WorkspaceConflict("这个时间已标忙，请先核对原有时段。")
            return existing
        values = {"start": request.start, "end": request.end}
        if isinstance(request, BusyCreate):
            target = uuid4().hex
            await self.conn.execute(self.busy.insert().values(id=target, revision=1, **values))
        else:
            await self.conn.execute(
                self.busy.update().where(b.id == target).values(revision=b.revision + 1, **values)
            )
        return target

    async def write(
        self,
        request: RoundCreate | QuickRound | RoundChange | BusyCreate | BusyChange,
        target: str | None = None,
    ) -> dict:
        operation = str(request.operation_id)
        # edit 时省略与显式清空不同，摘要必须区分。回放只读现值，不恢复旧时间。
        body = [type(request).__name__, target, request.model_dump(mode="json", exclude_unset=True)]
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        receipt = await self.conn.execute(
            sa.select(self.receipts).where(self.receipts.c.operation_id == operation)
        )
        if previous := receipt.first():
            if previous.request_digest != digest:
                raise WorkspaceConflict("这个操作编号已用于其他内容，请重新核对。")
            target = previous.target_id
        else:
            if isinstance(request, QuickRound):
                prepared = await self._with_job(request)
                if isinstance(prepared, dict):
                    return prepared
                target = await self._create_round(prepared)
            elif isinstance(request, RoundCreate | RoundChange):
                target = await self._round(request, target)
            else:
                target = await self._busy(request, target)
            await self.conn.execute(
                self.receipts.insert().values(
                    operation_id=operation,
                    request_digest=digest,
                    target_id=target,
                    created_at=now(),
                )
            )
        key = "busy" if isinstance(request, BusyCreate | BusyChange) else "rounds"
        records = await calendar_view(self.store, self.conn)
        return {"item": next((r for r in records[key] if r["id"] == target), None)}


@router.get("/calendar")
async def read_calendar(service: Ready):
    async with service.store.transaction() as conn:
        return await calendar_view(service.store, conn)


@router.post("/rounds")
async def create_round(service: Ready, request: RoundCreate | QuickRound):
    async with service.store.transaction(write=True) as conn:
        return await Calendar(service.store, conn).write(request)


@router.post("/rounds/{round_id}")
async def change_round(service: Ready, round_id: str, request: RoundChange):
    async with service.store.transaction(write=True) as conn:
        return await Calendar(service.store, conn).write(request, round_id)


@router.post("/busy")
async def add_busy(service: Ready, request: BusyCreate):
    async with service.store.transaction(write=True) as conn:
        return await Calendar(service.store, conn).write(request)


@router.post("/busy/{busy_id}")
async def change_busy(service: Ready, busy_id: str, request: BusyChange):
    async with service.store.transaction(write=True) as conn:
        return await Calendar(service.store, conn).write(request, busy_id)


async def _options(store: Workspace, request: Suggestion) -> list[dict]:
    async with store.transaction() as conn:
        rounds, busy = await _records(store, conn)
    if request.round_id:
        target = next((r for r in rounds if r["id"] == request.round_id), None)
        if target is None:
            raise WorkspaceMissing("没有找到要核对的面试。")
        if target["status"] in {"cancelled", "finished"}:
            raise WorkspaceConflict("本轮面试已取消或结束，请刷新后核对进展。")
    return suggestions(request, rounds, busy)


@router.post("/suggest")
async def suggest(service: Ready, request: Suggestion):
    options = await _options(service.store, request)
    return {"options": options, "reply": draft([o for o in options if o["available"]][:1])}


@router.post("/reply")
async def reply(service: Ready, request: Selection):
    options = await _options(service.store, Suggestion(**request.model_dump()))
    if not all(o["available"] for o in options):
        raise WorkspaceConflict("所选时间有固定占用或时长未核对，请重新核对可报出的时段。")
    return {"reply": draft(options)}
