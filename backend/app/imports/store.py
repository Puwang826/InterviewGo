"""只读原表与工作表草稿。只有显式确认的行才产生业务记录。"""

import asyncio
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from app.workspace import Workspace, WorkspaceConflict, WorkspaceMissing
from app.workspace.files import validate_filename, write_original
from app.workspace.store import job_view, new_job, now

from . import parser, review
from .export import export_snapshot
from .parser import ExcelError

PARSER_VERSION = 3


def _read_original(path: Path, digest: str) -> bytes:
    if not path.is_file() or path.resolve() != path:
        raise WorkspaceMissing("找不到投递表原件。")
    content = path.read_bytes()
    if sha256(content).hexdigest() != digest:
        raise WorkspaceConflict("投递表原件已变化，请核对本机文件。")
    return content


def _check_revision(batch: dict, revision: int) -> None:
    if batch["revision"] != revision:
        raise WorkspaceConflict("草稿已更新，请重新打开后再核对。")


def _reconcile(old: dict, fresh: dict, saved: set[int], history: dict, revision: int) -> bool:
    """仅同一原件、同一工作表与列映射可按原行号补回漏行。保留历史决定的来源。"""
    previous = {row["number"]: row for row in old["rows"]}
    rows = {row["number"]: row for row in fresh["rows"]}
    changed = rows.keys() != previous.keys()
    for number in rows.keys() - previous.keys():
        rows[number]["recovered"] = True
    for number, before in previous.items():
        after = rows.get(number)
        different = after is None or review.facts(job_view(dict(before))) != review.facts(after)
        if number in saved or (different and number in history):
            # 已入账的行仍按原关联展示工作台现值，待核对的行也要保留原始来源。
            rows[number] = before
        if not different:
            continue
        changed = changed or number not in saved
        if number in saved or number in history:
            if after is None:
                before["legacy_note"] = "新版已将此行排除，可能是汇总。"
            elif after["status"] == "issue":
                before["legacy_note"] = after["reason"] or "新版识别结果有疑问。"
            else:
                before["legacy_note"] = f"新版识别为「{after['title']}」{after['url'] or ''}。"
            if number not in saved:
                # 旧确认不自动应用到新版解析结果。记录修订号，允许本人核对后继续。
                before["recheck_at"] = revision
    fresh["skipped"] -= len(rows) - len(fresh["rows"])
    fresh["rows"] = [rows[n] for n in sorted(rows)]
    return changed


def _legacy_notices(preview: dict, history: dict, unavailable: bool) -> None:
    """在完成正式记录和用户更正叠加后提示差异；不修改已确认的事实。"""
    recovered, saved = [], []
    if unavailable:
        preview["warnings"].append(
            "无法核验旧表原件，暂用原来的预览。请重新上传内容相同的原表，检查是否有漏行。"
        )
    for row in preview["rows"]:
        number = row["number"]
        if row.get("legacy_note") and row["state"] == "saved" and not row.get("recheck_at"):
            row["reason"] = row["legacy_note"] + "请核对工作台中已保存的记录。"
            saved.append(number)
        if row["state"] in ("saved", "skipped"):
            continue
        entry = history.get(number, {})
        if row.get("recovered"):
            recovered.append(number)
        recheck = row.get("recheck_at", 0) > entry.get("edited_at", 0)
        if unavailable:
            recheck = bool(
                parser.summary_action(row["company"], row["title"], row["url"], row["applied_on"])
            )
        if recheck:
            row.update(
                state="issue",
                status="issue",
                reason=row.get("legacy_note", "旧表内容需要重新核对。")
                + "请编辑并确认公司、岗位、链接和进度，或跳过此行。",
            )
    for numbers, message in (
        (recovered, "是从原件重新找回的行。请核对后勾选需要保存的记录。"),
        (saved, "的识别结果有变化。工作台记录没有改动，请在「已保存」中核对。"),
    ):
        if numbers:
            labels = "、".join(map(str, numbers[:10]))
            more = f"等 {len(numbers)} 行" if len(numbers) > 10 else ""
            preview["warnings"].append(f"第 {labels} 行{more}{message}")


class ImportStore:
    def __init__(self, workspace: Workspace, directory: Path) -> None:
        self.workspace = workspace
        self.files = directory.resolve() / "files"
        self.sources = workspace.tables["import_source"]
        self.batches = workspace.tables["import_batch"]
        self.resolutions = workspace.tables["import_resolution"]
        self.receipts = workspace.tables["import_receipt"]
        self.reviews = workspace.tables["import_review"]
        self.leads = workspace.tables["lead"]
        self.jobs = workspace.tables["opportunity"]
        self.applications = workspace.tables["application"]
        self.exports = workspace.tables["excel_export"]
        self._export_lock = asyncio.Lock()

    async def export(self, query: str, status: str) -> tuple[bytes, int, bool]:
        # 只读一次正式清单。生成工作簿时不持有 SQLite 事务，也不占用事件循环。
        async with self._export_lock:
            jobs = await self.workspace.list_jobs()
            result = await asyncio.to_thread(export_snapshot, jobs, query, status)
            content, count, _ = result
            digest = sha256(content).hexdigest()
            async with self.workspace.transaction(write=True) as conn:
                await conn.execute(
                    insert(self.exports)
                    .values(digest=digest, job_count=count)
                    .on_conflict_do_nothing(index_elements=["digest"])
                )
            return result

    def _summaries(self) -> sa.Select:
        b = self.batches.c
        saved = (
            sa.select(sa.func.count()).where(self.resolutions.c.batch_id == b.id).scalar_subquery()
        )
        return sa.select(
            b.id, self.sources.c.name, b.sheet, b.revision, b.total, saved.label("saved"), b.skipped
        ).select_from(self.batches.join(self.sources))

    async def list_batches(self) -> list[dict]:
        async with self.workspace.transaction() as conn:
            result = await conn.execute(
                self._summaries().order_by(self.batches.c.updated_at.desc(), self.batches.c.id)
            )
            return [dict(row) for row in result.mappings()]

    async def list_leads(self) -> list[dict]:
        lead = self.leads.c
        async with self.workspace.transaction() as conn:
            rows = await conn.execute(
                sa.select(lead.id, lead.company, lead.url).order_by(lead.created_at.desc(), lead.id)
            )
            return [dict(row) for row in rows.mappings()]

    async def _batch(self, conn: AsyncConnection, batch_id: str) -> dict:
        b, source = self.batches.c, self.sources.c
        result = await conn.execute(
            self._summaries()
            .add_columns(source.sheets, b.source_id, source.digest, b.preview, b.parser_version)
            .where(b.id == batch_id)
        )
        row = result.mappings().one_or_none()
        if row is None:
            raise WorkspaceMissing("找不到该导入草稿。")
        return dict(row)

    async def original(self, batch_id: str) -> tuple[str, Path]:
        async with self.workspace.transaction() as conn:
            batch = await self._batch(conn, batch_id)
        path = self.files / batch["source_id"]
        if path.parent != self.files:
            raise WorkspaceMissing("找不到投递表原件。")
        await asyncio.to_thread(_read_original, path, batch["digest"])
        return batch["name"], path

    async def _known(self, conn: AsyncConnection) -> tuple[dict, dict]:
        return await self.workspace.match_index(conn, include_leads=True)

    async def _history(self, conn: AsyncConnection, batch_id: str) -> dict:
        # 更正会清除该行旧决定。重新选择或撤销决定时，保留上次更正的字段。
        history = {}
        r = self.reviews.c
        entries = await conn.execute(
            sa.select(r.revision, r.changes).where(r.batch_id == batch_id).order_by(r.revision)
        )
        for revision, entry in entries:
            number = entry["number"]
            previous = history.get(number, {})
            if "fields" in entry:
                entry["edited_at"] = revision
            elif "fields" in previous:
                entry.update(fields=previous["fields"], edited_at=previous["edited_at"])
            history[number] = entry
        return history

    async def _upgrade_preview(self, batch_id: str, original: bytes | None = None) -> None:
        b, source = self.batches.c, self.sources.c
        async with self.workspace.transaction() as conn:
            query = (
                sa.select(b.source_id, b.sheet, b.preview, b.revision, source.digest)
                .select_from(self.batches.join(self.sources))
                .where(b.id == batch_id, b.parser_version < PARSER_VERSION, b.sheet.is_not(None))
            )
            row = (await conn.execute(query)).first()
        if not row or row.preview is None:
            return
        old = row.preview
        path = self.files / row.source_id
        if path.parent != self.files:
            return
        try:
            # 重传时 upload 已按整份文件摘要定位批次。读取及解析均不占用写事务。
            if original is None:
                original = await asyncio.to_thread(_read_original, path, row.digest)
            fresh = await asyncio.to_thread(
                parser.parse, original, row.sheet, old["header_row"], old["mapping"]
            )
        except (ExcelError, OSError, WorkspaceConflict, WorkspaceMissing):
            # 仅使用旧预览，保留版本标记，以便将来用相同原表再次核验。
            return
        async with self.workspace.transaction(write=True) as conn:
            current = await conn.scalar(sa.select(b.parser_version).where(b.id == batch_id))
            if current >= PARSER_VERSION:
                return
            r = self.resolutions.c
            saved = set(await conn.scalars(sa.select(r.number).where(r.batch_id == batch_id)))
            history = await self._history(conn, batch_id)
            changed = _reconcile(old, fresh, saved, history, row.revision)
            result = await conn.execute(
                self.batches.update()
                .where(b.id == batch_id, b.revision == row.revision)
                .values(
                    parser_version=PARSER_VERSION,
                    preview=fresh,
                    total=len(fresh["rows"]),
                    revision=b.revision + int(changed),
                )
            )
            if not result.rowcount:
                raise WorkspaceConflict("草稿已更新，请重新打开后再核对。")

    async def _view(self, conn: AsyncConnection, batch_id: str) -> dict:
        batch = await self._batch(conn, batch_id)
        del batch["source_id"], batch["digest"]
        unavailable = batch.pop("parser_version") < PARSER_VERSION
        if batch["preview"] is None:
            return batch
        r = self.resolutions.c
        links = await conn.execute(
            sa.select(r.number, r.job_id, r.lead_id).where(r.batch_id == batch_id)
        )
        saved = {row.number: row.job_id or row.lead_id for row in links}
        history = await self._history(conn, batch_id)
        known, index = await self._known(conn)
        batch["preview"]["locked"] = bool(saved or history)
        review.classify(batch["preview"]["rows"], history, saved, known, index)
        _legacy_notices(batch["preview"], history, unavailable)
        return batch

    async def get(self, batch_id: str) -> dict:
        await self._upgrade_preview(batch_id)
        async with self.workspace.transaction() as conn:
            return await self._view(conn, batch_id)

    async def _latest(self, conn: AsyncConnection, digest: str) -> str | None:
        b = self.batches.c
        return await conn.scalar(
            sa.select(b.id)
            .select_from(self.batches.join(self.sources))
            .where(self.sources.c.digest == digest)
            .order_by(b.updated_at.desc(), b.id)
            .limit(1)
        )

    async def _touch(self, conn: AsyncConnection, batch_id: str) -> None:
        await conn.execute(
            self.batches.update().where(self.batches.c.id == batch_id).values(updated_at=now())
        )

    async def _draft(
        self, conn: AsyncConnection, source_id: str, parsed: dict | None, replace: str | None = None
    ) -> str:
        b = self.batches.c
        fields = {
            "sheet": parsed["sheet"] if parsed else None,
            "preview": parsed,
            "parser_version": PARSER_VERSION,
            "total": len(parsed["rows"]) if parsed else 0,
            "updated_at": now(),
        }
        if replace:
            await conn.execute(
                self.batches.update()
                .where(b.id == replace)
                .values(**fields, revision=b.revision + 1)
            )
            return replace
        batch_id = uuid4().hex
        await conn.execute(
            self.batches.insert().values(**fields, id=batch_id, source_id=source_id, revision=1)
        )
        return batch_id

    async def upload(self, name: str, content: bytes) -> dict:
        try:
            validate_filename(name)
        except ValueError as error:
            raise ExcelError(str(error)) from error
        if Path(name).suffix.lower() != ".xlsx":
            raise ExcelError("请选择 .xlsx 格式的投递表。")
        if not content or len(content) > parser.MAX_BYTES:
            raise ExcelError("投递表不能为空或超过 10 MiB。")
        digest = sha256(content).hexdigest()
        async with self.workspace.transaction(write=True) as conn:
            existing = await self._latest(conn, digest)
            if existing:
                await self._touch(conn, existing)
            # 只认当前工作区生成的相同字节。改过的表按普通新表核对，绝不按行号覆盖。
            exported = await conn.scalar(
                sa.select(self.exports.c.job_count).where(self.exports.c.digest == digest)
            )
            if not existing and exported is not None:
                return {"exported_jobs": exported}
        if existing:
            await self._upgrade_preview(existing, content)
            async with self.workspace.transaction() as conn:
                return await self._view(conn, existing)

        # 扫描、解析和落盘均在写事务外。用户文件名从不直接用于路径。
        sheets = await asyncio.to_thread(parser.scan, content)
        parsed = (
            await asyncio.to_thread(parser.parse, content, sheets[0]) if len(sheets) == 1 else None
        )
        source_id = uuid4().hex
        path = self.files / source_id
        await asyncio.to_thread(write_original, path, content)
        try:
            async with self.workspace.transaction(write=True) as conn:
                existing = await self._latest(conn, digest)
                if existing:
                    await self._touch(conn, existing)
                    batch_id = existing
                else:
                    await conn.execute(
                        self.sources.insert().values(
                            id=source_id, name=name, digest=digest, sheets=sheets
                        )
                    )
                    batch_id = await self._draft(conn, source_id, parsed)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        if existing:
            path.unlink(missing_ok=True)
        batch = await self.get(batch_id)
        if not existing and parsed is not None:
            batch["fresh"] = True
        return batch

    async def _sheet(self, conn: AsyncConnection, source_id: str, sheet: str) -> str | None:
        b = self.batches.c
        return await conn.scalar(sa.select(b.id).where(b.source_id == source_id, b.sheet == sheet))

    async def preview(
        self,
        batch_id: str,
        revision: int,
        sheet: str,
        header_row: int | None = None,
        mapping: dict | None = None,
    ) -> dict:
        async with self.workspace.transaction(write=True) as conn:
            batch = await self._batch(conn, batch_id)
            _check_revision(batch, revision)
            if sheet not in batch["sheets"]:
                raise ExcelError("请选择原件中的可见工作表。")
            source_id = batch["source_id"]
            existing = await self._sheet(conn, source_id, sheet)
            if existing:
                if header_row is None and mapping is None:
                    await self._touch(conn, existing)
                elif existing != batch_id:
                    raise WorkspaceConflict("请先打开目标工作表，再修改列对应关系。")
                elif batch["saved"] or await self._history(conn, batch_id):
                    raise WorkspaceConflict("这张工作表已核对或保存，不能重新指定表头或列。")
        if existing and header_row is None and mapping is None:
            return await self.get(existing)

        path = self.files / source_id
        content = await asyncio.to_thread(_read_original, path, batch["digest"])
        parsed = await asyncio.to_thread(parser.parse, content, sheet, header_row, mapping)
        async with self.workspace.transaction(write=True) as conn:
            _check_revision(await self._batch(conn, batch_id), revision)
            if await self._sheet(conn, source_id, sheet) != existing:
                raise WorkspaceConflict("该工作表已在另一处打开，请重新核对。")
            # 初次选表复用未选表的入口，切换到新工作表时另建独立进度。
            replace = batch_id if batch["sheet"] in (None, sheet) else None
            target = await self._draft(conn, source_id, parsed, replace)
            result = await self._view(conn, target)
            if not existing and header_row is None and mapping is None:
                result["fresh"] = True
            return result

    async def edit(self, batch_id: str, revision: int, number: int, changes: dict) -> dict:
        if not isinstance(changes, dict) or not changes:
            raise ExcelError("请提供需要更正的字段。")
        return await self._review(batch_id, revision, number, changes=changes)

    async def decide(
        self,
        batch_id: str,
        revision: int,
        number: int,
        action: str,
        target_id: str | None = None,
        target_revision: int | None = None,
    ) -> dict:
        return await self._review(
            batch_id, revision, number, decision=(action, target_id, target_revision)
        )

    async def _review(
        self,
        batch_id: str,
        revision: int,
        number: int,
        *,
        changes: dict | None = None,
        decision: tuple | None = None,
    ) -> dict:
        request_digest = review.digest([number, changes, decision])
        await self._upgrade_preview(batch_id)
        async with self.workspace.transaction(write=True) as conn:
            batch = await self._view(conn, batch_id)
            r = self.reviews.c
            previous = await conn.scalar(
                sa.select(r.request_digest).where(r.batch_id == batch_id, r.revision == revision)
            )
            if previous == request_digest:
                return batch
            _check_revision(batch, revision)
            rows = batch["preview"]["rows"] if batch["preview"] else []
            row = next((item for item in rows if item["number"] == number), None)
            if row is None:
                raise WorkspaceMissing("找不到要核对的来源行。")
            if row["state"] == "saved":
                raise WorkspaceConflict("此行已经保存，请在正式清单修改。")
            event = (
                review.decide(row, *decision)
                if decision is not None
                else review.edited(row, changes)
            )
            await conn.execute(
                self.reviews.insert().values(
                    batch_id=batch_id,
                    revision=revision,
                    request_digest=request_digest,
                    changes={"number": number, **event},
                    created_at=now(),
                )
            )
            skipped = (
                batch["skipped"] + (event.get("decision") == "skip") - (row["state"] == "skipped")
            )
            await conn.execute(
                self.batches.update()
                .where(self.batches.c.id == batch_id)
                .values(revision=revision + 1, skipped=skipped, updated_at=now())
            )
            return await self._view(conn, batch_id)

    async def commit(self, batch_id: str, revision: int, numbers: list[int]) -> dict:
        if not numbers or any(type(n) is not int or n < 1 for n in numbers):
            raise ExcelError("请先选择要保存的行。")
        if len(set(numbers)) != len(numbers):
            raise ExcelError("不能重复选择同一行。")
        numbers = sorted(numbers)
        await self._upgrade_preview(batch_id)
        async with self.workspace.transaction(write=True) as conn:
            batch = await self._view(conn, batch_id)
            receipt = self.receipts.c
            previous = await conn.scalar(
                sa.select(receipt.numbers).where(
                    receipt.batch_id == batch_id, receipt.revision == revision
                )
            )
            if previous == numbers:
                return batch
            _check_revision(batch, revision)
            rows = batch["preview"]["rows"] if batch["preview"] else []
            available = {row["number"]: row for row in rows if row["state"] == "ready"}
            if any(n not in available for n in numbers):
                raise WorkspaceConflict("所选行已保存、可能重复或需核对，请重新打开草稿。")

            selected = [available[n] for n in numbers]
            await self._save_rows(conn, batch_id, selected)
            await conn.execute(
                self.receipts.insert().values(batch_id=batch_id, revision=revision, numbers=numbers)
            )
            await conn.execute(
                self.batches.update()
                .where(self.batches.c.id == batch_id)
                .values(revision=revision + 1, updated_at=now())
            )
            # 同表的另一条疑似重复行此时可以关联刚刚保存的正式记录。
            return await self._view(conn, batch_id)

    async def _save_rows(self, conn: AsyncConnection, batch_id: str, rows: list[dict]) -> None:
        # 各表批量写入。未知、待投的岗位没有申请，线索没有岗位。
        jobs, applications, leads, links = [], [], [], []
        application_ids = {}
        if any(item.get("decision") == "link" for item in rows):
            a = self.applications.c
            result = await conn.execute(sa.select(a.job_id, a.id).where(a.submitted))
            application_ids = dict(result.all())
        for item in rows:
            reference = dict(
                batch_id=batch_id,
                number=item["number"],
                lead_id=None,
                job_id=None,
                application_id=None,
                source_keys=None,
            )
            company, title, url = item["company"], item["title"], item["url"]
            status = item["status"]
            if item.get("edited") or item.get("decision") == "link":
                source_keys = review.keys(item.get("original", item)) | review.keys(item)
                reference["source_keys"] = sorted(source_keys)
            if item.get("decision") == "link":
                target = next(c for c in item["candidates"] if c["id"] == item["target_id"])
                if target["status"] == "lead":
                    reference["lead_id"] = target["id"]
                else:
                    reference["job_id"] = target["id"]
                    reference["application_id"] = application_ids.get(target["id"])
            elif status == "lead":
                reference["lead_id"] = uuid4().hex
                leads.append(
                    dict(id=reference["lead_id"], company=company, url=url, created_at=now())
                )
            elif status in {"unknown", "planned", "submitted"} and company and title:
                job = new_job(company, title, url, planned=status == "planned")
                jobs.append(job)
                reference["job_id"] = job["id"]
                if status == "submitted":
                    reference["application_id"] = uuid4().hex
                    applications.append(
                        dict(
                            id=reference["application_id"],
                            job_id=job["id"],
                            submitted=True,
                            applied_on=item["applied_on"],
                        )
                    )
            else:
                raise ExcelError("所选行缺少明确的公司、岗位或状态，请重新核对。")
            links.append(reference)
        for table, records in (
            (self.jobs, jobs),
            (self.applications, applications),
            (self.leads, leads),
            (self.resolutions, links),
        ):
            if records:
                await conn.execute(table.insert(), records)
