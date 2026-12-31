"""工作区入口。模型只接收本次发来的文字，手工操作不经过模型。"""

from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from app.imports.parser import MAX_BYTES, ExcelError
from app.models.catalog import SettingsInput
from app.models.chat import SAMPLE, BadOutput
from app.recents import recent_items
from app.runtime import Services

router = APIRouter(prefix="/api/v1")
MAX_FILE = 20 * 1024 * 1024


def configured(request: Request) -> Services:
    service = request.app.state.services
    if not service.settings.workspace_ready:
        raise HTTPException(409, "请先完成模型配置。")
    return service


Ready = Annotated[Services, Depends(configured)]
Name = Annotated[str, Field(min_length=1, max_length=120, pattern=r"^[^\x00-\x1f]+$")]
# 粘贴岗位名时可能附有较长网址。业务层分离链接后仍限制名称为 120 字。
JobTitle = Annotated[str, Field(min_length=1, max_length=4300, pattern=r"^[^\x00-\x1f]+$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Manual(Input):
    operation_id: UUID
    company: Name
    title: JobTitle
    resume_id: str | None = Field(default=None, min_length=1, max_length=64)
    applied_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class Edit(Input):
    revision: int = Field(strict=True, ge=1)
    resume_id: str | None = Field(default=None, min_length=1, max_length=64)
    company: Name | None = None
    title: JobTitle | None = None
    status: Literal["submitted", "planned", "unknown"] | None = None
    applied_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    url: str | None = Field(default=None, max_length=4096)


class Statement(Input):
    task_id: UUID
    text: str = Field(min_length=1, max_length=1500)
    revision: int = Field(strict=True, ge=1)


class Selection(Input):
    job_id: Name


@router.get("/settings")
async def settings(request: Request):
    return request.app.state.services.settings.view()


@router.put("/settings")
async def save(request: Request, form: SettingsInput):
    return await request.app.state.services.settings.save(form)


class PermissionChoice(Input):
    mode: Literal["auto", "ask", "local"]
    revision: int = Field(strict=True, ge=0)
    model_revision: int = Field(strict=True, ge=0)
    confirm: bool = Field(strict=True)


@router.post("/settings/permissions")
async def permissions(request: Request, item: PermissionChoice):
    from app.permissions import set_mode

    return await set_mode(request.app.state, item)


@router.delete("/settings/key/{revision}")
async def forget(service: Ready, revision: int, profile_id: int | None = None):
    return await service.settings.forget(revision, profile_id)


class ModelRevision(Input):
    revision: int = Field(strict=True, ge=1)


@router.post("/settings/profiles/{slot}/activate")
async def activate(service: Ready, slot: int, item: ModelRevision):
    return await service.settings.activate(slot, item.revision)


@router.delete("/settings/profiles/{slot}")
async def remove(service: Ready, slot: int, revision: int):
    return await service.settings.remove(slot, revision)


@router.post("/settings/test")
async def probe(request: Request, form: SettingsInput):
    service: Services = request.app.state.services
    connection = service.settings.preview(form)
    result = await service.chat.extract(connection, SAMPLE)
    connection.check_access()
    if (
        result.fields
        != {"company": "星舟", "title": "后端开发", "submitted": True, "applied_on": None}
        or result.fields["submitted"] is not True
    ):
        raise BadOutput
    usage = ""
    if result.input_tokens is not None and result.output_tokens is not None:
        usage = f"，输入 {result.input_tokens}、输出 {result.output_tokens} tokens"
    return {
        "message": f"连接成功，模拟投递识别正确。耗时 {result.duration_ms / 1000:.1f} 秒{usage}。"
    }


@router.get("/workspace")
async def snapshot(service: Ready):
    return {
        "task": await service.intake.current(),
        "jobs": await service.store.list_jobs(with_progress=True),
        "files": await service.store.list_files(),
        "leads": await service.imports.list_leads(),
        "imports": await service.imports.list_batches(),
    }


@router.get("/workspace/recent")
async def recent(service: Ready):
    return {"items": await recent_items(service.store)}


class ExportExcel(Input):
    scope: Literal["all", "filtered"] = "all"
    query: str = Field(default="", max_length=1000)
    status: Literal["all", "submitted", "planned", "unknown"] = "all"


@router.post("/exports/excel", response_class=Response)
async def export_excel(service: Ready, item: ExportExcel):
    filtered = item.scope == "filtered"
    if filtered != bool(item.query or item.status != "all"):
        raise ExcelError("导出范围与筛选条件不一致，请重新选择。")
    content, count, over_limit = await service.imports.export(item.query, item.status)
    label = "筛选结果" if filtered else "全部岗位"
    filename = f"InterviewGo-投递记录-{label}-{datetime.now():%Y%m%d-%H%M%S}.xlsx"
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
        "X-InterviewGo-Job-Count": str(count),
    }
    if over_limit:
        headers["X-InterviewGo-Import-Limit"] = "1"
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )


@router.post("/imports")
async def import_excel(service: Ready, file: UploadFile):
    name = file.filename or ""
    if not name.lower().endswith(".xlsx"):
        raise ExcelError("请上传 .xlsx 工作簿，其他格式请先另存为 .xlsx。")
    content = await file.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise HTTPException(413, "单份 Excel 最大 10 MiB。")
    return await service.imports.upload(name, content)


class Columns(Input):
    company: str | None
    title: str | None
    status: str | None
    applied_on: str | None
    url: str | None


class Preview(Input):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    revision: int = Field(ge=1, strict=True)
    sheet: str = Field(min_length=1, max_length=255)
    header_row: int | None = Field(default=None, ge=1, le=20000, strict=True)
    mapping: Columns | None = None


class CommitRows(Input):
    revision: int = Field(ge=1, strict=True)
    numbers: list[Annotated[int, Field(ge=1, le=20000, strict=True)]] = Field(
        min_length=1, max_length=20000
    )


@router.get("/imports/{batch_id}")
async def read_import(service: Ready, batch_id: str):
    return await service.imports.get(batch_id)


@router.post("/imports/{batch_id}/preview")
async def preview_import(service: Ready, batch_id: str, item: Preview):
    return await service.imports.preview(batch_id, **item.model_dump())


@router.post("/imports/{batch_id}/commit")
async def commit_import(service: Ready, batch_id: str, item: CommitRows):
    return await service.imports.commit(batch_id, item.revision, item.numbers)


class DraftRequest(Input):
    revision: int = Field(ge=1, strict=True)


class DraftRow(DraftRequest):
    number: int = Field(ge=1, le=20000, strict=True)


class Recognize(DraftRequest):
    token: str = Field(min_length=1, max_length=64)
    model_revision: int = Field(ge=1, strict=True)


class Suggest(DraftRow):
    model_revision: int = Field(ge=1, strict=True)
    request_id: UUID
    text: str = Field(min_length=1, max_length=1000)


class EditRow(DraftRow):
    changes: dict[Literal["company", "title", "status", "applied_on", "url"], str | None]


class DecideRow(DraftRow):
    action: Literal["link", "new", "skip", "reset"]
    target_id: str | None = None
    target_revision: int | None = Field(default=None, ge=1, strict=True)


@router.post("/imports/{batch_id}/sample")
async def sample_import(service: Ready, batch_id: str, item: DraftRequest):
    return await service.assistance.prepare(batch_id, item.revision)


@router.post("/imports/{batch_id}/identify")
async def identify_import(service: Ready, batch_id: str, item: Recognize):
    return await service.assistance.identify(batch_id, **item.model_dump())


@router.post("/imports/{batch_id}/suggest")
async def suggest_import(service: Ready, batch_id: str, item: Suggest):
    return await service.assistance.suggest(batch_id, **item.model_dump())


@router.post("/imports/{batch_id}/edit")
async def edit_import(service: Ready, batch_id: str, item: EditRow):
    return await service.imports.edit(batch_id, **item.model_dump())


@router.post("/imports/{batch_id}/decide")
async def decide_import(service: Ready, batch_id: str, item: DecideRow):
    return await service.imports.decide(batch_id, **item.model_dump())


@router.get("/imports/{batch_id}/original")
async def import_original(service: Ready, batch_id: str):
    name, path = await service.imports.original(batch_id)
    return FileResponse(path, media_type="application/octet-stream", filename=name)


@router.post("/jobs")
async def submit(service: Ready, item: Manual):
    await service.intake.manual(
        str(item.operation_id), item.company, item.title, item.applied_on, resume_id=item.resume_id
    )
    return await snapshot(service)


@router.patch("/jobs/{job_id}")
async def edit_job(service: Ready, job_id: str, item: Edit):
    # 旧页面只传改名。明确传入 null 才会清空可选字段。
    changes = item.model_dump(exclude_unset=True, exclude={"revision"})
    await service.store.edit_job(job_id, item.revision, changes)
    return await snapshot(service)


@router.post("/files")
async def upload(
    service: Ready,
    kind: Annotated[Literal["resume", "material"], Form()],
    file: UploadFile,
    previous_id: Annotated[str | None, Form(max_length=64)] = None,
    new_series: Annotated[bool, Form()] = False,
):
    content = await file.read(MAX_FILE + 1)
    if len(content) > MAX_FILE:
        raise HTTPException(413, "单个文件不能超过 20 MiB。")
    try:
        await service.store.save_file(
            kind, file.filename or "", content, previous_id=previous_id, new_series=new_series
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return await snapshot(service)


@router.get("/files/{file_id}")
async def download(service: Ready, file_id: str):
    item, path = await service.store.get_file(file_id)
    return FileResponse(path, media_type="application/octet-stream", filename=item["name"])


@router.post("/intake")
async def intake(service: Ready, item: Statement):
    connection = service.settings.active(item.revision)

    async def extract(text: str) -> dict:
        # 启动前复核用户在页面看到的接收方，模型没有读取其他资料的入口。
        service.settings.active(item.revision)
        result = await service.chat.extract(connection, text)
        service.settings.active(item.revision)
        return result.fields

    task = await service.intake.start(str(item.task_id), item.text, extract)
    return (await snapshot(service)) | {"task": task}


@router.post("/intake/{task_id}/choose")
async def choose(service: Ready, task_id: UUID, item: Selection):
    task = await service.intake.choose(str(task_id), item.job_id)
    return (await snapshot(service)) | {"task": task}


@router.post("/intake/{task_id}/cancel")
async def cancel(service: Ready, task_id: UUID):
    await service.intake.cancel(str(task_id))
    return await snapshot(service)
