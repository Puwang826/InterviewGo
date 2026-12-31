"""首次接手的本机目录和原文。目录不解析附件，读单项时复用调用方的事务。"""

import asyncio
from pathlib import Path

import sqlalchemy as sa

from app.advice.reading import read_resume
from app.desk_assistant_queries import _applied, _label
from app.desk_read_tools import _LINK
from app.library import read_document
from app.workspace import WorkspaceMissing
from app.workspace.store import JobInputError, job_view

_STAGE = {
    "submitted": "已投",
    "saved": "待投",
    "active": "申请中",
    "draft": "申请草稿",
    "unknown": "进度未知",
}


def _job(row, detail):
    job = job_view(dict(row))
    company, title = job["company"], job["title"]
    stage = (
        "submitted"
        if job["submitted"]
        else job["pending"] or ("saved" if job["status"] == "planned" else "unknown")
    )
    day = _applied(job["applied_on"]) if job["submitted"] else None
    # 旧表里没能安全拆开的网址和疑似密钥仍仅留在原处，不用占位符替代真实岗位。
    hidden = any(_LINK.search(v) or _label(v) == "（仅本机可见）" for v in (company, title))
    item = dict(
        id="job:" + job["id"],
        kind="jobs",
        type="job",
        label="请核对公司或岗位名称" if hidden else f"{company} · {title}",
        revision=str(job["revision"]),
        available=not hidden,
        reason="名称中可能夹有网址或个人信息，请先在投递清单核对。" if hidden else "",
        stage=stage,
        applied_on=day.isoformat() if day else None,
        created_at=job["created_at"],
    )
    if detail:
        text = f"公司　{company}\n岗位　{title}\n进度　{_STAGE[stage]}"
        if day:
            text += f"\n投递日期　{day.isoformat()}"
        item["text"] = "" if hidden else text
    return item


def _file(store, row, *, check_original):
    file = store._file_view(row)
    reason = ""
    types = {".pdf", ".docx", ".md", ".txt"}
    if file["kind"] == "material":
        types.update({".xlsx", ".xmind"})
    if Path(file["name"]).suffix.lower() not in types:
        reason = "此格式仅保留原件，可另存为文字笔记后再选。"
    elif check_original:
        path = store._files / file["id"]
        try:
            exists = (
                path.parent == store._files
                and path.resolve() == path
                and path.is_file()
                and path.stat().st_size == file["size"]
            )
        except (OSError, RuntimeError):
            exists = False
        if not exists:
            reason = "找不到完整的资料原件。"
    return dict(
        id="file:" + file["id"],
        kind="resume" if file["kind"] == "resume" else "note",
        type=file["kind"],
        label=f"{file['name']} · V{file['version']}",
        revision=str(file["version"]),
        available=not reason,
        reason=reason,
        version=file["version"],
        filename=file["name"],
        series_id=file.get("series_id"),
        created_at=file["created_at"],
    )


def _entry(row, detail):
    reason = ""
    if not row.has_text:
        reason = "只保存了链接，没有摘录。" if row.kind == "web" else "笔记还没有正文。"
    item = dict(
        id="entry:" + row.id,
        kind="note",
        type=row.kind,
        label=row.title,
        revision=str(row.revision),
        available=not reason,
        reason=reason,
        updated_at=row.updated_at,
    )
    if detail:
        item["text"] = row.body if not reason else ""
    return item


async def _list(store, conn, prefix, keys=None, *, detail=False):
    tables = store.tables
    if prefix == "job":
        j, a, p = (tables[k].c for k in ("opportunity", "application", "application_progress"))
        query = (
            store.job_query()
            .outerjoin(tables["application_progress"], p.application_id == a.id)
            .add_columns(j.created_at, p.pending)
            .order_by(j.created_at.desc(), j.id)
        )
        rows = await conn.execute(query.where(j.id.in_(keys)) if keys is not None else query)
        return [_job(row, detail) for row in rows.mappings()]
    if prefix == "file":
        f = tables["material_version"]
        query = f.select().order_by(f.c.created_at.desc(), f.c.id)
        rows = await conn.execute(query.where(f.c.id.in_(keys)) if keys is not None else query)
        return [_file(store, row, check_original=keys is not None) for row in rows.mappings()]
    if prefix == "entry":
        e = tables["library_entry"].c
        has_text = (sa.func.length(sa.func.trim(e.body, " \t\n\r　")) > 0).label("has_text")
        query = (
            sa.select(e.id, e.kind, e.title, e.revision, e.updated_at, has_text)
            .where(e.kind.in_(("note", "web")))
            .order_by(e.updated_at.desc(), e.id)
        )
        if keys is not None:
            query = query.where(e.id.in_(keys))
        if detail:
            query = query.add_columns(e.body)
        return [_entry(row, detail) for row in await conn.execute(query)]
    return []


async def catalog(store, conn) -> list[dict]:
    items = []
    for prefix in ("file", "entry", "job"):
        items.extend(await _list(store, conn, prefix))
    return items


async def revisions(store, conn, ids: set[str]) -> dict[str, str]:
    """只复核引用的原件和记录，不解析全文或取回旧版本。"""
    result = {}
    for prefix in ("file", "entry", "job"):
        keys = [i.partition(":")[2] for i in ids if i.startswith(prefix + ":")]
        if keys:
            for item in await _list(store, conn, prefix, keys):
                if item["available"]:
                    result[item["id"]] = item["revision"]
    return result


async def _read_file(store, item):
    item["text"] = ""
    if item["available"]:
        path = store._files / item["id"].partition(":")[2]
        try:
            if Path(item["filename"]).suffix.lower() in {".txt", ".md"}:
                from app.intake_sampling import read_text

                item["text"] = await asyncio.to_thread(read_text, path)
            else:
                reader = read_resume if item["kind"] == "resume" else read_document
                item["text"] = await asyncio.to_thread(reader, path, item["filename"])
        except (JobInputError, OSError, RuntimeError):
            item.update(available=False, reason="未能完整读取原件，可另存为文字笔记后再选。")
    return item


async def read_selected(store, conn, ids: set[str]) -> dict[str, dict]:
    """同一批次每份原件只解析一次。岗位、笔记按类型整批取得，不逐行查询。"""
    result = {}
    for prefix in ("file", "entry", "job"):
        keys = [i.partition(":")[2] for i in ids if i.startswith(prefix + ":")]
        for index in range(0, len(keys), 500):
            for item in await _list(store, conn, prefix, keys[index : index + 500], detail=True):
                if prefix == "file":
                    await _read_file(store, item)
                result[item["id"]] = item
    if result.keys() != ids:
        raise WorkspaceMissing("找不到这份资料或岗位，请重新选择。")
    return result


async def read_source(store, conn, id: str) -> dict:
    return (await read_selected(store, conn, {id}))[id]


async def recommendation_inputs(store, conn):
    """目录仍显示旧版。自动推荐只读同组最新简历，无法读取时不替用户退回旧版。"""
    items = await catalog(store, conn)
    versions = {}
    for item in items:
        if series := item.get("series_id"):
            versions[series] = max(item["version"], versions.get(series, 0))
    ids = {
        item["id"]
        for item in items
        if item["available"]
        and (not item.get("series_id") or item["version"] == versions[item["series_id"]])
    }
    details = await read_selected(store, conn, ids)
    candidates = {}
    for item in items:
        if source := details.get(item["id"]):
            if source["available"] and source["text"].strip():
                candidates[item["id"]] = source
            else:
                item.update(available=False, reason=source["reason"] or "暂无可用文字。")
    return items, candidates
