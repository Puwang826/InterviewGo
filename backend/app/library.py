"""资料库索引与本人保存的文本。原文件按版本只读，标签和关联独立于文件内容。"""

import asyncio
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.advice.reading import read_resume
from app.api import Input, Name, Ready
from app.job_links import safe_url
from app.workspace import WorkspaceConflict, WorkspaceMissing
from app.workspace.store import JobInputError, name_key, now

router = APIRouter(prefix="/api/v1/library")
Ref = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Tag = Annotated[str, Field(min_length=1, max_length=30)]
Title = Annotated[str, Field(min_length=1, max_length=255)]


class Folder(Input):
    name: str = Field(min_length=1, max_length=40, pattern=r"^[^\x00-\x1f]+$")


class JobReference(Input):
    job_id: Name
    revision: int = Field(strict=True, ge=0)


class Entry(BaseModel):
    # 保留笔记正文段落和缩进。链接型收藏不抓取网页，也不接受隐式正文。
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(strict=True, ge=0)
    kind: Literal["resume", "material", "note", "web"]
    title: Title
    body: str = Field(default="", max_length=48000)
    url: str | None = Field(default=None, max_length=4096)
    folder_id: Ref | None = None
    tags: list[Tag] = Field(default_factory=list, max_length=20)
    related: list[Ref] = Field(default_factory=list, max_length=50)
    job_ids: list[Name] = Field(default_factory=list, max_length=50)
    keep_body: StrictBool = False


@router.get("")
async def catalog(service: Ready):
    f = service.store.tables["library_folder"]
    e = service.store.tables["library_entry"]
    async with service.store.transaction() as conn:
        folders = await conn.execute(sa.select(f.c.id, f.c.name).order_by(f.c.name_key))
        entries = await conn.execute(sa.select(e).order_by(e.c.updated_at.desc()))
        return {
            "scope": await conn.scalar(sa.select(service.store.tables["library_scope"].c.id)),
            "folders": [dict(r) for r in folders.mappings()],
            "entries": [dict(r) for r in entries.mappings()],
        }


@router.post("/folders")
async def folder(service: Ready, item: Folder):
    f = service.store.tables["library_folder"]
    async with service.store.transaction(write=True) as conn:
        key = name_key(item.name)
        if not key or not item.name.isprintable():
            raise JobInputError("请填写目录名。")
        if await conn.scalar(sa.select(f.c.id).where(f.c.name_key == key)):
            raise WorkspaceConflict("已有同名目录，请直接选用。")
        record = {"id": uuid4().hex, "name": item.name}
        await conn.execute(f.insert().values(**record, name_key=key))
        return record


@router.get("/linked/{job_id}")
async def linked(service: Ready, job_id: Name):
    # 岗位详情只读关联项的名称，避免把整个笔记库和网页摘录带入岗位页。
    e = service.store.tables["library_entry"]
    async with service.store.transaction() as conn:
        rows = await conn.execute(
            sa.select(e.c.id, e.c.title, e.c.job_ids).order_by(e.c.updated_at.desc())
        )
        return {
            "entries": [{"id": row.id, "title": row.title} for row in rows if job_id in row.job_ids]
        }


def read_document(original: Path | bytes, name: str) -> str:
    suffix = Path(name).suffix.lower()
    if suffix in {".xlsx", ".xmind"}:
        from app.intake_office import read_material

        return read_material(original, name)
    if suffix in {".md", ".txt"}:
        from app.intake_sampling import read_text

        return read_text(original)
    if suffix not in {".pdf", ".docx"}:
        raise JobInputError("请选择 PDF、DOCX、Markdown、TXT、XLSX 或 XMind 知识文档。")
    try:
        return read_resume(original, name)
    except JobInputError:
        raise JobInputError("文档过长或无法完整提取文字，请检查原件。") from None


@router.get("/{entry_id}/text")
async def document_text(service: Ready, entry_id: Ref):
    """只在本人打开指定版本时读取正文，不落索引、不上传。"""
    item, path = await service.store.get_file(entry_id)
    if item["kind"] != "material":
        raise JobInputError("请选择知识文档。")
    text = await asyncio.to_thread(read_document, path, item["name"])
    return {"text": text}


@router.get("/{entry_id}/history")
async def history(service: Ready, entry_id: Ref):
    h = service.store.tables["library_history"]
    async with service.store.transaction() as conn:
        rows = await conn.scalars(
            sa.select(h.c.snapshot).where(h.c.entry_id == entry_id).order_by(h.c.revision.desc())
        )
        return {"versions": rows.all()}


@router.post("/{entry_id}/jobs")
async def add_job_reference(service: Ready, entry_id: Ref, item: JobReference):
    """从岗位端追加一条资料关联，沿用资料库的修订校验、历史和文件只读约束。"""
    entries = service.store.tables["library_entry"]
    material = service.store.tables["material_version"].c
    async with service.store.transaction() as conn:
        row = (
            (await conn.execute(entries.select().where(entries.c.id == entry_id)))
            .mappings()
            .first()
        )
        if row:
            entry = Entry(
                **{k: row[k] for k in Entry.model_fields if k in row},
                keep_body=row["kind"] == "web" and bool(row["body"]),
            )
        else:
            original = (
                await conn.execute(
                    sa.select(material.kind, material.name).where(material.id == entry_id)
                )
            ).first()
            if not original:
                raise WorkspaceMissing("找不到所选资料。")
            entry = Entry(kind=original.kind, title=original.name, revision=0)
    if item.job_id not in entry.job_ids:
        if entry.revision != item.revision:
            raise WorkspaceConflict("资料已更新，请重新选择。")
        if len(entry.job_ids) >= 50:
            raise JobInputError("这份资料已关联 50 个岗位，请先整理资料库。")
        entry.job_ids.append(item.job_id)
        await put(service, entry_id, entry)
    return await linked(service, item.job_id)


@router.put("/{entry_id}")
async def put(service: Ready, entry_id: Ref, item: Entry):
    tables = service.store.tables
    f, e, h = (tables["library_" + name] for name in ("folder", "entry", "history"))
    material, job = tables["material_version"], tables["opportunity"]
    record = item.model_dump(exclude={"keep_body"})
    title = record["title"] = item.title.strip()
    if not title or not title.isprintable() or "\x00" in item.body:
        raise JobInputError("请检查标题或正文。")
    if item.kind == "web":
        if not item.url or not safe_url(item.url):
            raise JobInputError("请提供有效的网页链接。")
        if item.body and not item.keep_body:
            raise JobInputError("请先明确是否留存这段网页内容。")
    elif item.url or item.keep_body:
        raise JobInputError("仅网页收藏可保存来源链接与网页摘录。")
    tags = list(dict.fromkeys(tag.strip() for tag in item.tags))
    if any(not tag or not tag.isprintable() for tag in tags):
        raise JobInputError("请检查标签内容。")
    if entry_id in item.related:
        raise JobInputError("请关联其他资料。")
    related, jobs = set(item.related), set(item.job_ids)
    async with service.store.transaction(write=True) as conn:
        current = (await conn.execute(sa.select(e).where(e.c.id == entry_id))).mappings().first()
        if (current["revision"] if current else 0) != item.revision:
            raise WorkspaceConflict("资料已更新，请重新打开后核对。")
        if current and current["kind"] != item.kind:
            raise WorkspaceConflict("资料类型已变化，请重新核对。")
        original = (
            await conn.execute(
                sa.select(material.c.kind, material.c.name).where(material.c.id == entry_id)
            )
        ).first()
        if item.kind in ("resume", "material"):
            if not original or (original.kind, original.name) != (item.kind, title) or item.body:
                raise JobInputError("原文件与版本只读，请检查所选资料。")
        elif original or UUID(hex=entry_id).version != 4:
            raise JobInputError("请使用新的笔记编号。")
        if item.folder_id and not await conn.scalar(
            sa.select(f.c.id).where(f.c.id == item.folder_id)
        ):
            raise WorkspaceMissing("所选目录不存在。")
        if related:
            ids = sa.union(
                sa.select(e.c.id).where(e.c.id.in_(related)),
                sa.select(material.c.id).where(material.c.id.in_(related)),
            )
            if set(await conn.scalars(ids)) != related:
                raise WorkspaceMissing("找不到部分关联资料。")
        if jobs and set(await conn.scalars(sa.select(job.c.id).where(job.c.id.in_(jobs)))) != jobs:
            raise WorkspaceMissing("找不到所选岗位。")
        record.update(
            id=entry_id,
            revision=item.revision + 1,
            updated_at=now(),
            tags=tags,
            related=sorted(related),
            job_ids=sorted(jobs),
        )
        if current:
            await conn.execute(
                h.insert().values(entry_id=entry_id, revision=item.revision, snapshot=dict(current))
            )
            await conn.execute(e.update().where(e.c.id == entry_id).values(**record))
        else:
            await conn.execute(e.insert().values(**record))
        return record
