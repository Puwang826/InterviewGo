"""仅导入已有录音，通过短时流式复制保存。不能作为模型任务的输入。"""

import asyncio
import hashlib
import os
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from fastapi import APIRouter, UploadFile
from fastapi.responses import FileResponse

from app.api import Ready
from app.workspace.files import validate_filename
from app.workspace.store import JobInputError, WorkspaceMissing, now

from .calendar import get_round

router = APIRouter(prefix="/api/v1/interviews/rounds")
MAX = 256 * 1024 * 1024


def _media(name, header):
    ext = Path(name).suffix.lower()
    if ext == ".wav" and header.startswith(b"RIFF") and header[8:12] == b"WAVE":
        return "audio/wav"
    if ext == ".mp3" and (
        header.startswith(b"ID3") or (len(header) >= 2 and header[0] == 255 and header[1] >= 224)
    ):
        return "audio/mpeg"
    if ext in (".m4a", ".mp4") and header[4:8] == b"ftyp":
        return "audio/mp4"
    if ext == ".ogg" and header.startswith(b"OggS"):
        return "audio/ogg"
    if ext == ".webm" and header.startswith(b"\x1aE\xdf\xa3"):
        return "audio/webm"
    if ext == ".flac" and header.startswith(b"fLaC"):
        return "audio/flac"
    raise JobInputError("请检查录音原件和格式。支持 MP3、WAV、M4A、MP4、FLAC、OGG 或 WebM。")


def _copy(file, path):
    validate_filename(file.filename or "")
    if path.parent.resolve() != path.parent:
        raise JobInputError("本机资料目录无效。")
    content = hashlib.sha256()
    size = 0
    with path.open("xb") as target:
        try:
            while part := file.file.read(1024 * 1024):
                if not size:
                    media = _media(file.filename, part[:16])
                size += len(part)
                if size > MAX:
                    raise JobInputError("单份录音最多 256 MiB。")
                content.update(part)
                target.write(part)
            if size <= 16:
                raise JobInputError("录音没有有效内容。")
            target.flush()
            os.fsync(target.fileno())
        except BaseException:
            target.close()
            path.unlink(missing_ok=True)
            raise
    return dict(
        id=path.name,
        filename=file.filename,
        size=size,
        media_type=media,
        digest=content.hexdigest(),
        created_at=now(),
    )


def public(row):
    return {k: row[k] for k in ("id", "filename", "size", "media_type", "created_at")}


@router.post("/{round_id}/recordings")
async def upload(service: Ready, round_id: str, file: UploadFile):
    store = service.store
    table = store.tables["interview_recording"]
    async with store.transaction() as conn:
        await get_round(store, conn, round_id)
    path = store._files / uuid4().hex
    row = await asyncio.to_thread(_copy, file, path)
    async with store.transaction(write=True) as conn:
        check = table.select().where(table.c.round_id == round_id, table.c.digest == row["digest"])
        existing = (await conn.execute(check)).mappings().first()
        if existing:
            path.unlink(missing_ok=True)
            return public(existing)
        await conn.execute(table.insert().values(round_id=round_id, **row))
    return public(row)


@router.get("/{round_id}/recordings/{file_id}")
async def play(service: Ready, round_id: str, file_id: str):
    store = service.store
    table = store.tables["interview_recording"]
    async with store.transaction() as conn:
        media = await conn.scalar(
            sa.select(table.c.media_type).where(table.c.id == file_id, table.c.round_id == round_id)
        )
    path = store._files / file_id
    if not media or path.parent != store._files or path.resolve() != path or not path.is_file():
        raise WorkspaceMissing("这轮面试没有对应录音。")
    return FileResponse(path, media_type=media)
