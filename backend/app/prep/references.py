"""条目关联的是本人选中的资料片段，书签、标题等只供本机查找。"""

import asyncio
from hashlib import sha256
from uuid import uuid4

import sqlalchemy as sa
from fastapi import UploadFile

from app.api import MAX_FILE
from app.library import document_text, read_document
from app.workspace import WorkspaceConflict
from app.workspace.files import validate_original
from app.workspace.store import JobInputError


async def local_document(file: UploadFile):
    """与资料库共用校验和正文提取。预览不建立资料原件或临时索引。"""
    name = file.filename or ""
    data = await file.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise JobInputError("单个文档不能超过 20 MiB。")
    try:
        await asyncio.to_thread(validate_original, "material", name, data)
    except ValueError as exc:
        raise JobInputError(str(exc)) from None
    text = await asyncio.to_thread(read_document, data, name)
    return name, data, text, sha256(data).hexdigest()


async def file_excerpt(service, command):
    # 读取原文件时不占用 SQLite 写事务。文件版本不可就地修改。
    if command.op != "link" or not command.library_file:
        return None
    if not command.library_id or command.library_revision != 0 or not command.text:
        raise JobInputError("请选择知识文档和要关联的文字。")
    original = await document_text(service, command.library_id)
    if command.text not in original["text"]:
        raise JobInputError("请从这份文档中选取连续原文。")
    return command.library_id


async def attach(store, conn, project, command, verified_file):
    key = command.library_id
    if not key or command.library_revision is None:
        raise JobInputError("请先选择资料。")
    reference = {
        "id": uuid4().hex[:16],
        "kind": "reference",
        "text": command.text,
        "library_id": key,
        "library_revision": command.library_revision,
        "library_file": command.library_file,
    }
    if command.library_file:
        f = store.tables["material_version"]
        file = (
            await conn.execute(
                sa.select(f.c.name, f.c.version).where(f.c.id == key, f.c.kind == "material")
            )
        ).first()
        if not file or verified_file != key:
            raise JobInputError("请核对文档版本后再关联。")
        reference["library_title"] = f"{file.name} · V{file.version}"
    else:
        entry = store.tables["library_entry"]
        item = (await conn.execute(entry.select().where(entry.c.id == key))).first()
        if (
            not item
            or item.revision != command.library_revision
            or item.kind not in {"note", "web"}
        ):
            raise WorkspaceConflict("资料已变化，请重新选择。")
        if command.text:
            if command.text not in item.body:
                raise JobInputError("请选择这份资料中的连续原文。")
        elif item.kind == "web" and not item.body.strip():
            reference["link_only"] = True
        else:
            raise JobInputError("请先选择要关联的原文。")
        if item.url:
            reference["library_url"] = item.url
        reference["library_title"] = item.title
    if any(
        s.get("library_id") == key and s["text"] == command.text and not s.get("unavailable")
        for s in project["sources"]
    ):
        raise JobInputError("这段资料已关联。")
    project["sources"].append(reference)


async def mark_unavailable(store, conn, sources):
    refs = [s for s in sources if s["kind"] == "reference"]
    if not refs:
        return
    ids = {s["library_id"] for s in refs}
    table = store.tables["library_entry"].c
    versions = dict(
        (await conn.execute(sa.select(table.id, table.revision).where(table.id.in_(ids)))).all()
    )
    for s in refs:
        key = s["library_id"]
        if s["library_file"]:
            path = store._files / key
            active = path.parent == store._files and path.resolve() == path and path.is_file()
        else:
            active = versions.get(key) == s["library_revision"]
        if not active:
            s["unavailable"] = True


def visible_sources(project):
    return [
        {k: s[k] for k in ("id", "kind", "text")}
        for s in project["sources"]
        if not s.get("link_only") and not s.get("unavailable")
    ]
