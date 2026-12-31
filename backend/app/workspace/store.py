"""正式业务数据。投递确认与回执在同一 SQLite 事务中完成。"""

import asyncio
import hashlib
import json
import unicodedata
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.job_links import safe_url, split_job_link

from .files import store_original


class JobInputError(ValueError):
    """本次填写的岗位信息需要本人核对。"""


class WorkspaceConflict(Exception):
    """操作重复但内容不同，或正在修改的记录已改变。"""


class ReviewRequired(WorkspaceConflict):
    """手工记录命中疑似已有岗位，交由选岗流程处理。"""

    def __init__(self, proposal: dict):
        super().__init__("找到可能相同的岗位，请先核对后再记录。")
        self.proposal = proposal


class WorkspaceMissing(Exception):
    """没有找到对应记录或原件。"""


def _initialize(connection: sa.Connection) -> sa.MetaData:
    config = Config()
    scripts = Path(__file__).resolve().with_name("migrations")
    config.set_main_option("script_location", str(scripts).replace("%", "%%"))
    config.attributes["connection"] = connection
    command.upgrade(config, "head")
    metadata = sa.MetaData()
    metadata.reflect(
        bind=connection,
        only=[
            "opportunity",
            "application",
            "application_progress",
            "job_description",
            "pipeline_receipt",
            "submission_receipt",
            "material_version",
            "advice_request",
            "library_folder",
            "library_entry",
            "library_history",
            "library_scope",
            "prep_project",
            "prep_category",
            "prep_catalog_operation",
            "prep_question",
            "prep_turn",
            "prep_memory",
            "prep_answer",
            "prep_receipt",
            "prep_fragment",
            "prep_fragment_change",
            "prep_fragment_usage",
            "prep_call",
            "prep_hypothesis",
            "prep_learning",
            "prep_insight",
            "desk_grant",
            "desk_step",
            "daily_grant",
            "daily_source",
            "daily_note",
            "daily_insight",
            "daily_call",
            "day_plan",
            "interview_round",
            "interview_busy",
            "interview_receipt",
            "interview_journal",
            "interview_recording",
            "semantic_task",
            "intake_record",
            "opportunity_alias",
            "job_edit",
            "excel_export",
            "lead",
            "import_source",
            "import_batch",
            "import_resolution",
            "import_receipt",
            "import_review",
        ],
    )
    return metadata


def name_key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def match_keys(row: dict) -> set[tuple[str, ...]]:
    keys = set()
    if row["company"]:
        keys.add(("name", name_key(row["company"]), name_key(row["title"])))
    if row["url"]:
        keys.add(("url", row["url"]))
    return keys


def job_view(fields: dict) -> dict:
    """只在读取副本上拆分历史名称。保留冲突、疑似截断和无名称的原文。"""
    if "://" in fields["title"] and not (
        fields.get("status") == "issue" and len(fields["title"]) == 120
    ):
        title, url, error = split_job_link(fields["title"], fields["url"])
        if title and url and not error:
            fields.update(title=title, url=url)
    return fields


def _job_input(title: str, url: str | None = None) -> tuple[str, str | None]:
    title, url, error = split_job_link(title, url)
    if error:
        raise JobInputError(error)
    if not title or not title.isprintable() or len(title) > 120:
        raise JobInputError("请填写岗位名称，拆出链接后名称最长 120 字。")
    return title, url


JOB_FIELDS = ("company", "title", "status", "applied_on", "url")


def _edited_fields(previous: dict, changes: dict) -> dict:
    if not changes or changes.keys() - set(JOB_FIELDS) - {"resume_id"}:
        raise JobInputError("请提供需要修改的岗位信息。")
    fields = previous | changes
    for key in ("company", "title"):
        value = fields[key]
        if not isinstance(value, str) or not value.strip() or not value.isprintable():
            raise JobInputError("请填写公司和岗位名称，不能包含控制字符。")
        fields[key] = value.strip()
    if len(fields["company"]) > 120:
        raise JobInputError("公司名称最长 120 字。")
    url = fields["url"]
    if url is not None and (not isinstance(url, str) or not safe_url(url)):
        raise JobInputError("请填写完整的 HTTP 或 HTTPS 岗位链接，或留空。")
    fields["title"], fields["url"] = _job_input(fields["title"], url)
    if fields["status"] not in ("planned", "submitted", "unknown"):
        raise JobInputError("请选择已投、待投或进度未知。")
    if fields["status"] != "submitted":
        if changes.get("applied_on") is not None:
            raise JobInputError("只有已投岗位可以填写投递日期。")
        if changes.get("resume_id") is not None:
            raise JobInputError("只有已投记录可关联实际使用的简历。")
        fields["applied_on"] = None
    elif fields["applied_on"] is not None:
        try:
            if date.fromisoformat(fields["applied_on"]).isoformat() != fields["applied_on"]:
                raise ValueError
        except (ValueError, TypeError):
            raise JobInputError("请填写有效的投递日期，或留空。") from None
    return fields


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def new_job(company: str, title: str, url: str | None = None, planned: bool = False) -> dict:
    return {
        "id": uuid4().hex,
        "company": company,
        "title": title,
        "company_key": name_key(company),
        "title_key": name_key(title),
        "url": url,
        "planned": planned,
        "revision": 1,
        "created_at": now(),
    }


def _receipt_view(result: dict) -> dict:
    # D1 历史回执仅含明确已投，原始快照没有链接或意向字段。
    return job_view({"url": None, "status": "submitted"} | result)


class Workspace:
    def __init__(self, engine: AsyncEngine, directory: Path) -> None:
        self._engine = engine
        self._files = directory.resolve() / "files"

    @asynccontextmanager
    async def transaction(self, *, write: bool = False) -> AsyncIterator[AsyncConnection]:
        async with self._engine.begin() as conn:
            # 读取预览与已保存来源需同一快照。写事务将查重和写入串行化。
            await conn.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn

    async def initialize(self) -> None:
        self._files.mkdir(parents=True, exist_ok=True)
        async with self.transaction(write=True) as conn:
            metadata = await conn.run_sync(_initialize)
        self.tables = metadata.tables
        self._jobs = metadata.tables["opportunity"]
        self._applications = metadata.tables["application"]
        self._receipts = metadata.tables["submission_receipt"]
        self._materials = metadata.tables["material_version"]

    def job_query(self) -> sa.Select:
        job = self._jobs.c
        application = self._applications.c
        return sa.select(
            job.id,
            job.company,
            job.title,
            job.revision,
            job.url,
            sa.case(
                (application.submitted, "submitted"),
                (job.planned, "planned"),
                else_="unknown",
            ).label("status"),
            sa.func.coalesce(application.submitted, False).label("submitted"),
            application.applied_on,
        ).select_from(self._jobs.outerjoin(self._applications))

    async def list_jobs(self, *, with_progress: bool = False) -> list[dict[str, Any]]:
        query = self.job_query()
        if with_progress:
            progress = self.tables["application_progress"]
            query = query.outerjoin(
                progress, progress.c.application_id == self._applications.c.id
            ).add_columns(progress.c.pending.label("stage"), progress.c.resume_id)
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                query.order_by(self._jobs.c.created_at.desc(), self._jobs.c.id)
            )
            jobs = [job_view(dict(row)) for row in rows.mappings()]
            for job in jobs:
                if job["submitted"] or not job.get("stage"):
                    job.pop("stage", None)
                if not job["submitted"] or not job.get("resume_id"):
                    job.pop("resume_id", None)
            return jobs

    async def match_index(self, conn: AsyncConnection, *, include_leads: bool = False):
        """按一次数据库快照生成候选。历史只提供定位依据，返回值始终取当前记录。"""
        known, index = {}, defaultdict(set)
        query = self.job_query().add_columns(self._jobs.c.created_at)
        for row in (await conn.execute(query)).mappings():
            job = job_view(dict(row))
            created = job.pop("created_at")
            if not include_leads:
                job["source"] = f"录入时间 {created[:19].replace('T', ' ')} UTC"
            else:
                job.pop("submitted")
            known[job["id"]] = job
        if include_leads:
            for lead in await conn.execute(sa.select(self.tables["lead"])):
                known[lead.id] = dict(
                    id=lead.id,
                    revision=1,
                    company=lead.company,
                    title="",
                    url=lead.url,
                    status="lead",
                    applied_on=None,
                )
        for job in known.values():
            for key in match_keys(job):
                index[key].add(job["id"])

        # 保留实际存在过的公司与岗位组合，不对历史公司和历史岗位做任意配对。
        edits = self.tables["job_edit"].c
        original_companies = {}
        history = await conn.execute(
            sa.select(edits.job_id, edits.company, edits.title, edits.url).order_by(
                edits.job_id, edits.revision
            )
        )
        for entry in history.mappings():
            original_companies.setdefault(entry["job_id"], entry["company"])
            for key in match_keys(entry):
                index[key].add(entry["job_id"])
        for job_id, title in await conn.execute(sa.select(self.tables["opportunity_alias"])):
            company = original_companies.get(job_id, known[job_id]["company"])
            index[("name", name_key(company), name_key(title))].add(job_id)

        # 在招聘页明确关联已有岗位时，原名称和网址同样可用于下次核对。
        saved = self.tables["pipeline_receipt"].c
        for target, keys in await conn.execute(
            sa.select(saved.job_id, saved.source_keys).where(saved.source_keys.is_not(None))
        ):
            if target in known:
                for key in keys or ():
                    index[tuple(key)].add(target)

        r = self.tables["import_resolution"]
        b, s = self.tables["import_batch"], self.tables["import_source"]
        sources = (
            sa.select(r.c.job_id, r.c.lead_id, r.c.source_keys, s.c.name, b.c.sheet, r.c.number)
            .select_from(r.join(b).join(s))
            .order_by(sa.literal_column("import_resolution.rowid"))
        )
        labeled = set()
        for job_id, lead_id, keys, filename, sheet, number in await conn.execute(sources):
            target = job_id or lead_id
            if target not in known:
                continue
            for key in keys or ():
                index[tuple(key)].add(target)
            if not include_leads and target not in labeled:
                known[target]["source"] = f"{filename} · {sheet} · 第 {number} 行"
                labeled.add(target)
        # 旧别名和来源名已做大小写折叠，只恢复名称，不能从中反推原 URL。
        for key in list(index):
            if key[0] == "name" and "://" in key[2]:
                previous = job_view({"title": key[2], "url": None})
                index[("name", key[1], previous["title"])].update(index[key])
        return known, index

    async def proposal(
        self,
        conn: AsyncConnection,
        company: str,
        title: str | None,
        applied_on: str | None,
        *,
        url: str | None = None,
    ) -> dict:
        known, index = await self.match_index(conn)
        company_key = name_key(company)
        if title:
            title, url = _job_input(title, url)
            ids = set(index[("name", company_key, name_key(title))])
            if url:
                ids.update(index[("url", url)])
        else:
            ids = {i for k, items in index.items() if k[:2] == ("name", company_key) for i in items}
        choices = [known[i] for i in sorted(ids)]
        # 一个唯一、现名一致、无矛盾的岗位仍沿用单笔录入。仅有历史线索须本人确认。
        review = bool(choices)
        if title and len(choices) == 1:
            item = choices[0]
            review = (
                name_key(item["company"]) != company_key
                or name_key(item["title"]) != name_key(title)
                or bool(url and url != item["url"] and (item["url"] or index[("url", url)]))
                or bool(applied_on and item["submitted"] and item["applied_on"] != applied_on)
            )
        return dict(
            company=company,
            title=title,
            url=url,
            applied_on=applied_on,
            choices=choices,
            review=review,
        )

    async def _job(self, conn: AsyncConnection, job_id: str) -> dict[str, Any]:
        rows = await conn.execute(self.job_query().where(self._jobs.c.id == job_id))
        row = rows.mappings().one_or_none()
        if row is None:
            raise WorkspaceMissing("找不到该岗位。")
        return job_view(dict(row))

    async def receipt(self, operation_id: str) -> dict[str, Any] | None:
        receipt = self._receipts.c
        async with self._engine.connect() as conn:
            result = await conn.scalar(
                sa.select(receipt.result).where(receipt.operation_id == operation_id)
            )
            return _receipt_view(result) if result is not None else None

    async def submit(
        self,
        operation_id: str,
        company: str,
        title: str,
        applied_on: str | None = None,
        *,
        job_id: str | None = None,
        expected_revision: int | None = None,
        new_batch: list[dict] | None = None,
        batch_url: str | None = None,
        resume_id: str | None = None,
    ) -> dict[str, Any]:
        """只在本人确认后执行。新操作需要核对当前岗位，重放返回原回执。"""
        company, title = company.strip(), title.strip()
        if not operation_id.strip() or not company or not title:
            raise ValueError("请提供操作编号、公司和岗位名称。")
        if (job_id is None) != (expected_revision is None):
            raise ValueError("请同时提供岗位编号和修订号。")
        if applied_on is not None:
            try:
                applied_on = date.fromisoformat(applied_on).isoformat()
            except ValueError as exc:
                raise ValueError("投递日期无效。") from exc

        request = json.dumps([company, title, applied_on, job_id, expected_revision])
        if batch_url and new_batch is None:
            request = json.dumps([request, batch_url])
        if new_batch is not None:
            if job_id is not None or not new_batch:
                raise WorkspaceConflict("另记新批次需要先核对已有岗位。")
            request = json.dumps([request, "new", batch_url, new_batch], sort_keys=True)
        if resume_id is not None:
            request = json.dumps([request, "resume", resume_id])
        digest = hashlib.sha256(request.encode()).hexdigest()
        async with self.transaction(write=True) as conn:
            replay = (
                await conn.execute(
                    sa.select(self._receipts).where(self._receipts.c.operation_id == operation_id)
                )
            ).one_or_none()
            if replay is not None:
                if replay.request_digest != digest:
                    raise WorkspaceConflict("该操作已确认过其他内容，请刷新后核对。")
                return _receipt_view(replay.result)

            await self.validate_resume(conn, resume_id)
            # 请求指纹保留原话。重放旧操作时不受新版拆分规则影响。
            if new_batch is not None:
                title, url = _job_input(title, batch_url)
                current = await self.proposal(conn, company, title, applied_on, url=url)
                if [(c["id"], c["revision"]) for c in current["choices"]] != [
                    (c["id"], c["revision"]) for c in new_batch
                ]:
                    raise WorkspaceConflict("已有候选发生变化，请重新核对。")
                job = None
            elif job_id is None:
                proposal = await self.proposal(conn, company, title, applied_on, url=batch_url)
                if proposal["review"]:
                    if resume_id is not None:
                        proposal["resume_id"] = resume_id
                    raise ReviewRequired(proposal)
                title, url = proposal["title"], proposal["url"]
                job = next(iter(proposal["choices"]), None)
            else:
                title, url = _job_input(title)
                job = await self._job(conn, job_id)
                if (job["revision"], job["company"], job["title"]) != (
                    expected_revision,
                    company,
                    title,
                ):
                    raise WorkspaceConflict("岗位信息已变动，请重新核对。")

            created = job is None
            if job is None:
                job = new_job(company, title, url)
                await conn.execute(self._jobs.insert().values(**job))
            if url and job["url"] and job["url"] != url:
                raise WorkspaceConflict("已有同名岗位的链接不同，请核对。")

            job_id = job["id"]
            application_id = await self.submit_once(
                conn,
                job_id,
                applied_on,
                created,
                url if not job["url"] else None,
                resume_id=resume_id,
            )
            result = await self._job(conn, job_id)
            if resume_id is not None:
                result["resume_id"] = resume_id
            await conn.execute(
                self._receipts.insert().values(
                    operation_id=operation_id,
                    application_id=application_id,
                    request_digest=digest,
                    result=result,
                )
            )
            return result

    async def _matching_job(
        self,
        conn: AsyncConnection,
        company: str,
        title: str,
        url: str | None,
        *,
        exclude: str | None = None,
        match_name: bool = True,
    ) -> dict | None:
        # 旧版的 title_key 可能仍含网址，不能只按原始名称索引查找。
        job = self._jobs.c
        company_key, title_key = name_key(company), name_key(title)
        where = job.company_key == company_key
        if url:
            where = sa.or_(where, job.url == url, job.title.contains("://"))
        rows = await conn.execute(
            sa.select(job.id, job.company_key, job.title, job.url).where(where)
        )
        match = None
        for row in rows.mappings():
            if row["id"] == exclude:
                continue
            candidate = job_view(dict(row))
            if (
                match_name
                and row["company_key"] == company_key
                and name_key(candidate["title"]) == title_key
            ):
                if match is not None:
                    raise WorkspaceConflict("有多个同名岗位，请选择具体岗位。")
                match = candidate
            elif url and candidate["url"] == url:
                raise WorkspaceConflict("已有其他岗位使用相同链接，请先核对。")
        return match

    async def validate_resume(self, conn: AsyncConnection, resume_id: str | None) -> None:
        if resume_id is None:
            return
        material = self._materials.c
        if (
            not isinstance(resume_id, str)
            or await conn.scalar(sa.select(material.kind).where(material.id == resume_id))
            != "resume"
        ):
            raise JobInputError("请选择当前工作区已有的简历版本。")

    async def _application(self, conn: AsyncConnection, job_id: str):
        progress = self.tables["application_progress"]
        query = (
            sa.select(self._applications, progress.c.resume_id)
            .outerjoin(progress, progress.c.application_id == self._applications.c.id)
            .where(self._applications.c.job_id == job_id)
        )
        return (await conn.execute(query)).one_or_none()

    async def set_progress(self, conn: AsyncConnection, application_id: str, **fields) -> None:
        # 只更新本次明确给出的字段，保留原申请入口与开始时间。
        await conn.execute(
            insert(self.tables["application_progress"])
            .values(application_id=application_id, **fields)
            .on_conflict_do_update(index_elements=["application_id"], set_=fields)
        )

    async def _finish_pending(self, conn: AsyncConnection, job_id: str, submitted: bool) -> None:
        # 对话补记、清单编辑和插件确认共用收尾规则。明确撤销已投后，
        # 不把原来的待核对状态或当时使用的简历带到后一次申请。
        progress = self.tables["application_progress"]
        app = self._applications.c
        target = progress.c.application_id.in_(sa.select(app.id).where(app.job_id == job_id))
        if submitted:
            await conn.execute(progress.update().where(target).values(pending=None))
        else:
            await conn.execute(progress.delete().where(target))

    async def submit_once(
        self,
        conn: AsyncConnection,
        job_id: str,
        applied_on: str | None,
        created: bool,
        add_url: str | None,
        *,
        resume_id: str | None = None,
    ) -> str:
        """在持有写事务且已核对岗位身份与修订号后调用，复用同一申请。"""
        application = self._applications.c
        existing = await self._application(conn, job_id)
        submitted = existing is not None and existing.submitted
        if submitted and applied_on is not None and existing.applied_on != applied_on:
            raise WorkspaceConflict("已有同名岗位的申请，投递日期不同，请核对。")
        attach = resume_id is not None and (existing is None or existing.resume_id != resume_id)
        if submitted and attach and existing.resume_id is not None:
            raise WorkspaceConflict("原投递记录已关联另一版简历，请在原记录中核对实际使用的版本。")
        if not created and (not submitted or add_url or attach):
            job = self._jobs.c
            updates = {"planned": False, "revision": job.revision + 1}
            if add_url:
                updates["url"] = add_url
            await conn.execute(self._jobs.update().where(job.id == job_id).values(**updates))
        application_id = existing.id if existing else uuid4().hex
        if existing is None:
            await conn.execute(
                self._applications.insert().values(
                    id=application_id, job_id=job_id, submitted=True, applied_on=applied_on
                )
            )
        elif not submitted:
            await conn.execute(
                self._applications.update()
                .where(application.id == existing.id)
                .values(submitted=True, applied_on=applied_on)
            )
            await self._finish_pending(conn, job_id, True)
        if attach:
            await self.set_progress(conn, application_id, resume_id=resume_id)
        return application_id

    async def rename(self, job_id: str, title: str, revision: int) -> dict[str, Any]:
        return await self.edit_job(job_id, revision, {"title": title})

    async def edit_job(self, job_id: str, revision: int, changes: dict) -> dict[str, Any]:
        """按岗位 ID 修改。已投、日期、当前版本和变更前的记录在同一事务内提交。"""
        job = self._jobs.c
        async with self.transaction(write=True) as conn:
            current = await self._job(conn, job_id)
            if current["revision"] != revision:
                raise WorkspaceConflict("岗位已更新，请刷新后再修改。")
            previous = {key: current[key] for key in JOB_FIELDS}
            fields = _edited_fields(previous, changes)
            submitted = fields["status"] == "submitted"
            resume_id = fields.pop("resume_id", None)
            binding = {"resume_id": resume_id} if resume_id is not None else {}
            application_id = None
            resume_changed = False
            if submitted and "resume_id" in changes:
                await self.validate_resume(conn, resume_id)
                existing = await self._application(conn, job_id)
                application_id = existing.id if existing else None
                resume_changed = resume_id != (existing.resume_id if existing else None)
            if fields == previous and not resume_changed:
                return current | binding
            company, title, url = fields["company"], fields["title"], fields["url"]
            # 允许更新用户已确认属于不同批次的同名岗位，只核对新名称或新链接。
            renamed = any(
                name_key(fields[k]) != name_key(previous[k]) for k in ("company", "title")
            )
            new_url = url if url != previous["url"] else None
            if renamed or new_url:
                other = await self._matching_job(
                    conn, company, title, new_url, exclude=job_id, match_name=renamed
                )
                if other is not None:
                    raise WorkspaceConflict("该公司已有同名岗位，请核对后再修改。")
            await conn.execute(
                self.tables["job_edit"]
                .insert()
                .values(job_id=job_id, revision=revision, **previous, created_at=now())
            )
            await conn.execute(
                self._jobs.update()
                .where(job.id == job_id, job.revision == revision)
                .values(
                    company=company,
                    company_key=name_key(company),
                    title=title,
                    title_key=name_key(title),
                    url=url,
                    planned=fields["status"] == "planned",
                    revision=revision + 1,
                )
            )
            if fields["status"] != previous["status"]:
                await self._finish_pending(conn, job_id, submitted)
            if submitted != current["submitted"] or fields["applied_on"] != previous["applied_on"]:
                # 取消已投时保留申请 ID，旧回执和导入来源仍可追溯。再次已投时复用它。
                updated = await conn.execute(
                    self._applications.update()
                    .where(self._applications.c.job_id == job_id)
                    .values(submitted=submitted, applied_on=fields["applied_on"])
                )
                if submitted and not updated.rowcount:
                    application_id = uuid4().hex
                    await conn.execute(
                        self._applications.insert().values(
                            id=application_id,
                            job_id=job_id,
                            submitted=True,
                            applied_on=fields["applied_on"],
                        )
                    )
            if resume_changed:
                # 原有申请或本次刚建立的申请，沿用上面一次岗位修订。
                assert application_id is not None
                await self.set_progress(conn, application_id, resume_id=resume_id)
            return (await self._job(conn, job_id)) | binding

    async def list_files(self) -> list[dict[str, Any]]:
        material = self._materials.c
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                sa.select(self._materials).order_by(material.created_at.desc(), material.id)
            )
            return [self._file_view(row) for row in rows.mappings()]

    @staticmethod
    def _file_view(row) -> dict[str, Any]:
        result = {key: row[key] for key in ("id", "kind", "name", "size", "version", "created_at")}
        if row["kind"] == "resume":
            result["series_id"] = hashlib.sha256(row["name_key"].encode()).hexdigest()
        return result

    async def save_file(
        self,
        kind: str,
        name: str,
        content: bytes,
        *,
        previous_id: str | None = None,
        new_series: bool = False,
    ) -> dict[str, Any]:
        file_id = uuid4().hex
        path = self._files / file_id
        material = self._materials.c
        if (kind != "resume" and (previous_id or new_series)) or (previous_id and new_series):
            raise JobInputError("请选择要更新的简历或单独新增一份。")
        # 复用原版本唯一键。旧客户端仍按原名分组，新建与续版由本人明确区分。
        name_key = "series:" + file_id if new_series else name.casefold()
        if previous_id:
            async with self._engine.connect() as conn:
                name_key = await conn.scalar(
                    sa.select(material.name_key).where(
                        material.id == previous_id, material.kind == "resume"
                    )
                )
            if not name_key:
                raise WorkspaceMissing("未找到要更新的简历。")
        # 写入、刷盘后才在数据库中发布原件，磁盘 I/O 不占用 SQLite 写锁。
        await asyncio.to_thread(store_original, path, kind, name, content)
        async with self.transaction(write=True) as conn:
            return await self._publish_file(conn, file_id, kind, name, name_key, len(content))

    async def _publish_file(self, conn, file_id, kind, name, name_key, size):
        material = self._materials.c
        previous = await conn.scalar(
            sa.select(sa.func.max(material.version)).where(
                material.kind == kind, material.name_key == name_key
            )
        )
        record = {
            "id": file_id,
            "kind": kind,
            "name": name,
            "name_key": name_key,
            "size": size,
            "version": (previous or 0) + 1,
            "created_at": now(),
        }
        await conn.execute(self._materials.insert().values(**record))
        return self._file_view(record)

    async def matching_document(self, conn: AsyncConnection, name: str, content: bytes):
        """只核对同名、同大小的知识文档原件，不按文件名认定相同版本。"""
        m = self._materials.c
        rows = await conn.execute(
            sa.select(self._materials)
            .where(m.kind == "material", m.name_key == name.casefold(), m.size == len(content))
            .order_by(m.version.desc())
        )
        for row in rows.mappings():
            path = self._files / row["id"]
            if path.parent != self._files or path.resolve() != path or not path.is_file():
                continue
            if await asyncio.to_thread(path.read_bytes) == content:
                return self._file_view(row)
        return None

    @asynccontextmanager
    async def link_document(self, conn: AsyncConnection, name: str, content: bytes):
        # 在关联的同一写事务中再次去重，防止两个条目同时添加同一份原件。
        existing = await self.matching_document(conn, name, content)
        if existing:
            yield existing
            return
        file_id = uuid4().hex
        path = self._files / file_id
        await asyncio.to_thread(store_original, path, "material", name, content)
        try:
            yield await self._publish_file(
                conn, file_id, "material", name, name.casefold(), len(content)
            )
        except BaseException:
            # 仅清理本次独占创建且关联未能完成的文件，绝不清理复用的版本。
            path.unlink(missing_ok=True)
            raise

    async def get_file(self, file_id: str) -> tuple[dict[str, Any], Path]:
        async with self._engine.connect() as conn:
            result = await conn.execute(
                sa.select(self._materials).where(self._materials.c.id == file_id)
            )
            row = result.mappings().one_or_none()
        if row is None:
            raise WorkspaceMissing("找不到该资料。")
        path = self._files / row["id"]
        if path.parent != self._files or path.resolve() != path or not path.is_file():
            raise WorkspaceMissing("找不到资料原件。")
        return self._file_view(row), path
