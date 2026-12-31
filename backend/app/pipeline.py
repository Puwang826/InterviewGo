"""主应用与浏览器共用的岗位收藏、申请进度和材料绑定。仅本机读写。"""

import hashlib
import json
from datetime import date
from typing import Annotated, Literal
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import APIRouter
from pydantic import Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api import Input, JobTitle, Name, Ready
from app.job_links import safe_url
from app.workspace import Workspace, WorkspaceConflict, WorkspaceMissing
from app.workspace.store import JobInputError, job_view, match_keys, new_job, now

router = APIRouter(prefix="/api/v1/pipeline")
Revision = Annotated[int, Field(strict=True, ge=1)]
Link = Annotated[str, Field(min_length=1, max_length=4096)]
Description = Annotated[
    str, StringConstraints(min_length=1, max_length=12000, strip_whitespace=False)
]


class Candidate(Input):
    id: Name
    revision: Revision


class Save(Input):
    operation_id: UUID
    company: Name
    title: JobTitle
    url: Link | None = None
    jd: Description | None = None
    decision: Literal["existing", "new"] | None = None
    job_id: Name | None = None
    candidates: list[Candidate] | None = None


class Change(Input):
    operation_id: UUID
    revision: Revision
    action: Literal["start", "draft", "cancel", "submit", "resume", "jd"]
    entry_url: Link | None = None
    resume_id: Name | None = None
    applied_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    jd: Description | None = None
    jd_url: Link | None = None

    def check_action(self) -> None:
        if self.entry_url and self.action not in ("start", "draft"):
            raise JobInputError("仅在明确记录申请或草稿时保留申请入口。")
        if self.applied_on is not None:
            if (
                self.action != "submit"
                or date.fromisoformat(self.applied_on).isoformat() != self.applied_on
            ):
                raise JobInputError("只有确认已投时才能提供投递日期。")
        if self.resume_id is not None and self.action not in ("submit", "resume"):
            raise JobInputError("只有已投记录可关联实际使用的简历。")
        if self.action == "resume" and "resume_id" not in self.model_fields_set:
            raise JobInputError("请选择使用的简历版本，未知时请明确留空。")
        if self.action == "jd" and not self.jd:
            raise JobInputError("请提供同意保留的岗位原文。")
        if self.action != "jd" and (self.jd is not None or self.jd_url is not None):
            raise JobInputError("保留岗位原文需要单独确认。")
        if any(url and not safe_url(url) for url in (self.entry_url, self.jd_url)):
            raise JobInputError("请核对网址，限不含账号信息的 HTTP 或 HTTPS 地址。")


class Pipeline:
    """所有候选、修订、进度和回执均使用调用方的同一事务。"""

    def __init__(self, store: Workspace, conn: AsyncConnection):
        self.store = store
        self.conn = conn
        self.jobs = store.tables["opportunity"]
        self.apps = store.tables["application"]
        self.progress = store.tables["application_progress"]
        self.descriptions = store.tables["job_description"]
        self.receipts = store.tables["pipeline_receipt"]

    def query(self) -> sa.Select:
        # 旧清单与 Excel 继续沿用三种进度。只有主动记录过的未完成申请才有 pending。
        p = self.progress.c
        has_jd = sa.exists().where(self.descriptions.c.job_id == self.jobs.c.id)
        r = self.store.tables["import_resolution"]
        b = self.store.tables["import_batch"]
        s = self.store.tables["import_source"]
        # 只取第一条来源。后续导入若又关联同一岗位，不能令列表中重复出现。
        source = (
            sa.select(
                r.c.job_id,
                s.c.name,
                b.c.sheet,
                r.c.number,
                sa.func.row_number()
                .over(
                    partition_by=r.c.job_id, order_by=sa.literal_column("import_resolution.rowid")
                )
                .label("rank"),
            )
            .select_from(r.join(b).join(s))
            .where(r.c.job_id.is_not(None))
            .subquery()
        )
        return (
            self.store.job_query()
            .outerjoin(self.progress, p.application_id == self.apps.c.id)
            .outerjoin(source, (source.c.job_id == self.jobs.c.id) & (source.c.rank == 1))
            .add_columns(source.c.name, source.c.sheet, source.c.number, self.jobs.c.created_at)
            .add_columns(p.pending, p.started_at, p.entry_url, p.resume_id, has_jd.label("has_jd"))
        )

    async def items(self, query: sa.Select) -> list[dict]:
        rows = await self.conn.execute(query)
        result = []
        for row in rows.mappings():
            item = job_view(dict(row))
            filename, sheet, number = item.pop("name"), item.pop("sheet"), item.pop("number")
            created = item.pop("created_at")
            item["source"] = (
                f"{filename} · {sheet} · 第 {number} 行"
                if filename
                else f"录入时间 {created[:19].replace('T', ' ')} UTC"
            )
            pending = item.pop("pending")
            if item["submitted"]:
                item["stage"] = "submitted"
            else:
                item["stage"] = pending or ("saved" if item["status"] == "planned" else "unknown")
            result.append(item)
        return result

    async def item(self, job_id: str) -> dict:
        rows = await self.items(self.query().where(self.jobs.c.id == job_id))
        if not rows:
            raise WorkspaceMissing("找不到该岗位。")
        return rows[0]

    def description_query(self, job_id: str) -> sa.Select:
        d = self.descriptions.c
        return (
            sa.select(
                d.body.label("jd"),
                d.source_url.label("jd_url"),
                d.created_at.label("jd_at"),
                d.revision,
            )
            .where(d.job_id == job_id)
            .order_by(d.revision.desc())
        )

    async def description(self, job_id: str) -> dict:
        latest = await self.conn.execute(self.description_query(job_id).limit(1))
        body, source, timestamp, _ = latest.first() or (None, None, None, None)
        return {"jd": body, "jd_url": source, "jd_at": timestamp}

    async def _bump(self, job_id: str, **fields) -> None:
        await self.conn.execute(
            self.jobs.update()
            .where(self.jobs.c.id == job_id)
            .values(revision=self.jobs.c.revision + 1, **fields)
        )

    async def _add_jd(self, job_id: str, revision: int, body: str, source_url: str | None) -> None:
        await self.conn.execute(
            self.descriptions.insert().values(
                job_id=job_id, revision=revision, body=body, source_url=source_url, created_at=now()
            )
        )

    async def _save(self, request: Save) -> dict:
        form = await self.store.proposal(
            self.conn, request.company, request.title, None, url=request.url
        )
        choices = {row["id"]: row for row in form["choices"]}
        if not request.decision:
            if request.candidates is not None or request.job_id is not None:
                raise JobInputError("请明确选择关联已有岗位或另记新批次。")
            if choices:
                # 只提供候选，不保存 JD、申请或回执。用户可取消，或带着版本再次确认。
                matches = await self.items(
                    self.query().where(self.jobs.c.id.in_(choices)).order_by(self.jobs.c.id)
                )
                for item in matches:
                    item["source"] = choices[item["id"]]["source"]
                return {"choices": matches}
        else:
            expected = [(k, v["revision"]) for k, v in choices.items()]
            supplied = sorted((c.id, c.revision) for c in request.candidates or ())
            if not expected or supplied != expected:
                raise WorkspaceConflict("已有候选发生变化，请重新核对。")
            if request.decision == "new" and request.job_id is not None:
                raise JobInputError("另记新批次时不能指定已有岗位。")

        url = form["url"]
        if request.decision == "existing":
            if not request.job_id or request.job_id not in choices:
                raise JobInputError("请从此次候选中选择已有岗位。")
            job_id = request.job_id
            target = await self.item(job_id)
            # 明确关联才补空白，不从旧招聘页面覆盖已维护的名称、网址、进度或原文。
            add_url = (
                url and not target["url"] and not any(c["url"] == url for c in choices.values())
            )
            add_jd = request.jd is not None and not target["has_jd"]
            if add_url or add_jd:
                await self._bump(job_id, **({"url": url} if add_url else {}))
            if add_jd:
                await self._add_jd(job_id, target["revision"] + 1, request.jd, url)
        else:
            job = new_job(request.company, form["title"], url, planned=True)
            job_id = job["id"]
            await self.conn.execute(self.jobs.insert().values(**job))
            if request.jd is not None:
                await self._add_jd(job_id, job["revision"], request.jd, url)
        return {
            "job_id": job_id,
            "keys": sorted(match_keys(form)) if request.decision == "existing" else None,
        }

    async def _application_id(self, job_id: str) -> str | None:
        return await self.conn.scalar(sa.select(self.apps.c.id).where(self.apps.c.job_id == job_id))

    async def _pending(self, current: dict, request: Change) -> None:
        if current["submitted"]:
            raise WorkspaceConflict("该岗位已投，请先在清单中核对。")
        job_id = current["id"]
        application = await self._application_id(job_id)
        if request.action == "cancel":
            if current["stage"] not in ("active", "draft"):
                raise WorkspaceConflict("该岗位没有待核对的申请或草稿。")
            await self.conn.execute(
                self.progress.delete().where(self.progress.c.application_id == application)
            )
        else:
            stage = "active" if request.action == "start" else "draft"
            url = request.entry_url or current["entry_url"]
            if current["stage"] == stage and current["entry_url"] == url:
                return
            if not application:
                application = uuid4().hex
                await self.conn.execute(
                    self.apps.insert().values(id=application, job_id=job_id, submitted=False)
                )
            await self.store.set_progress(
                self.conn,
                application,
                pending=stage,
                started_at=current["started_at"] or now(),
                entry_url=url,
            )
        await self._bump(job_id, planned=True)

    async def _submitted(self, current: dict, request: Change) -> None:
        job_id = current["id"]
        await self.store.validate_resume(self.conn, request.resume_id)
        if request.action == "submit":
            if current["submitted"] and request.resume_id and current["resume_id"] is None:
                raise WorkspaceConflict("该岗位已投，请单独核对实际使用的简历版本。")
            await self.store.submit_once(
                self.conn,
                job_id,
                request.applied_on,
                created=False,
                add_url=None,
                resume_id=request.resume_id,
            )
            return
        if not current["submitted"]:
            raise WorkspaceConflict("请在已投记录中核对实际使用的简历。")
        if request.resume_id != current["resume_id"]:
            application = await self._application_id(job_id)
            await self.store.set_progress(self.conn, application, resume_id=request.resume_id)
            await self._bump(job_id)

    async def _change(self, job_id: str, request: Change) -> None:
        current = await self.item(job_id)
        if current["revision"] != request.revision:
            raise WorkspaceConflict("岗位已更新，请刷新后再核对。")
        if request.action in ("start", "draft", "cancel"):
            await self._pending(current, request)
        elif request.action in ("submit", "resume"):
            await self._submitted(current, request)
        elif request.action == "jd":
            latest = await self.description(job_id)
            if (request.jd, request.jd_url) != (latest["jd"], latest["jd_url"]):
                await self._add_jd(job_id, request.revision + 1, request.jd, request.jd_url)
                await self._bump(job_id)

    async def write(self, request: Save | Change, job_id: str | None = None) -> dict:
        if request.jd is not None and (not request.jd.strip() or "\x00" in request.jd):
            raise JobInputError("请提供有效的岗位原文。")
        if isinstance(request, Change):
            request.check_action()
        elif not request.company.isprintable():
            raise JobInputError("公司名称不能包含控制字符。")
        operation = str(request.operation_id)
        body = json.dumps([job_id, request.model_dump(mode="json")], sort_keys=True)
        digest = hashlib.sha256(body.encode()).hexdigest()
        result = await self.conn.execute(
            sa.select(self.receipts).where(self.receipts.c.operation_id == operation)
        )
        if replay := result.first():
            if replay.request_digest != digest:
                raise WorkspaceConflict("这个操作编号已用于其他内容，请重新核对。")
            # 跨重启重放只读取相同岗位的现值，不恢复旧的进度或材料。
            return {"item": await self.item(replay.job_id)}
        keys = None
        if isinstance(request, Save):
            saved = await self._save(request)
            if "choices" in saved:
                return saved
            job_id, keys = saved["job_id"], saved["keys"]
        else:
            await self._change(job_id, request)
        await self.conn.execute(
            self.receipts.insert().values(
                operation_id=operation,
                job_id=job_id,
                request_digest=digest,
                source_keys=keys or sa.null(),
                created_at=now(),
            )
        )
        return {"item": await self.item(job_id)}


async def detail(store: Workspace, job_id: str) -> dict:
    async with store.transaction() as conn:
        pipeline = Pipeline(store, conn)
        item = await pipeline.item(job_id)
        return item | await pipeline.description(job_id)


@router.get("")
async def list_items(service: Ready):
    async with service.store.transaction() as conn:
        pipeline = Pipeline(service.store, conn)
        jobs = pipeline.jobs.c
        return {
            "items": await pipeline.items(
                pipeline.query().order_by(jobs.created_at.desc(), jobs.id)
            )
        }


@router.get("/{job_id}")
async def read(service: Ready, job_id: str):
    return await detail(service.store, job_id)


@router.get("/{job_id}/descriptions")
async def descriptions(service: Ready, job_id: str):
    async with service.store.transaction() as conn:
        pipeline = Pipeline(service.store, conn)
        await pipeline.item(job_id)
        records = await conn.execute(pipeline.description_query(job_id))
        return {"versions": [dict(row) for row in records.mappings()]}


@router.post("/save")
async def save(service: Ready, request: Save):
    async with service.store.transaction(write=True) as conn:
        return await Pipeline(service.store, conn).write(request)


@router.post("/{job_id}")
async def change(service: Ready, job_id: str, request: Change):
    async with service.store.transaction(write=True) as conn:
        return await Pipeline(service.store, conn).write(request, job_id)
