"""项目备面 API。浏览不触发模型，预览不持久化正文，写入仅限所选项目和题目。"""

import asyncio
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Form, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import Field

from app.advice.reading import read_resume
from app.agent import prep_chat
from app.agent.collaboration import dispatch
from app.api import Input, Ready
from app.models.limits import limits
from app.runtime import Services
from app.workspace import WorkspaceConflict
from app.workspace.store import JobInputError

from .automatic import router as automatic_learning
from .catalog import Batch, Catalog, Category, Organize
from .coaching import router as coaching
from .experience import Grants, Revoke, experience_query, receipt, receipts
from .learning import router as learning
from .records import Records
from .references import file_excerpt, local_document
from .scope import Action, Command, Key, Materials, Run, digest, materials, summary_scope
from .selection import NeedsSelection
from .single import SingleCall, SingleGrant
from .specialists import Unverified, input_size

router = APIRouter(prefix="/api/v1/prep")
router.include_router(learning)
router.include_router(automatic_learning)
router.include_router(coaching)
MAX_CHARACTERS = 60000


class Sessions:
    def __init__(self):
        # 普通对话的即时预览单独限量，避免挤掉正在核对的记忆授权。
        self.direct = Grants()
        self.busy: set[str] = set()
        self.grants = Grants()

    def available(self, key: str):
        if key in self.busy:
            raise WorkspaceConflict("正在处理这次备面，先等待结果。没有重复发起。")


@router.get("")
async def recent(request: Request, service: Ready):
    async with service.store.transaction() as conn:
        catalog = Catalog(service.store, conn, request.app.state.prep)
        return {"items": await catalog.repo.recent(), "categories": await catalog.categories()}


class Directory(Input):
    ids: list[Key] = Field(min_length=1, max_length=200)


@router.post("/directory")
async def directory(item: Directory, service: Ready):
    async with service.store.transaction() as conn:
        return {"items": await Records(service.store, conn).directory(item.ids)}


@router.get("/{key}")
async def read(key: str, service: Ready):
    async with service.store.transaction() as conn:
        repo = Records(service.store, conn)
        project = await repo.read(key)
        latest = await conn.scalar(experience_query(repo.receipt, key).limit(1))
        if latest:
            project["last_experience_request"] = latest
        return project


async def _resume(service: Services, file_id: str) -> tuple[str, str]:
    file, path = await service.store.get_file(file_id)
    if file["kind"] != "resume":
        raise JobInputError("请选择对应的简历版本。")
    text = await asyncio.to_thread(read_resume, path, file["name"])
    return text, f"{file['name']} · V{file['version']}"


@router.get("/resume/{file_id}")
async def resume(file_id: str, service: Ready):
    text, _ = await _resume(service, file_id)
    return {"text": text}


@router.get("/resume/{file_id}/entries")
async def candidates(file_id: str, request: Request, service: Ready):
    text, _ = await _resume(service, file_id)
    async with service.store.transaction() as conn:
        return await Catalog(service.store, conn, request.app.state.prep).candidates(file_id, text)


@router.post("/entries")
async def add_entries(item: Batch, request: Request, service: Ready):
    text, label = await _resume(service, item.resume_id) if item.resume_id else (None, None)
    async with service.store.transaction(write=True) as conn:
        return await Catalog(service.store, conn, request.app.state.prep).add(item, text, label)


@router.post("/categories")
async def categories(item: Category, request: Request, service: Ready):
    async with service.store.transaction(write=True) as conn:
        return await Catalog(service.store, conn, request.app.state.prep).category(item)


@router.post("/{key}/organize")
async def organize(key: str, item: Organize, request: Request, service: Ready):
    async with service.store.transaction(write=True) as conn:
        return await Catalog(service.store, conn, request.app.state.prep).organize(key, item)


@router.post("")
async def create(service: Ready, item: Materials):
    label = None
    if item.resume_id:
        original, label = await _resume(service, item.resume_id)
        if item.project not in original:
            raise JobInputError("请从这版简历选择一段连续原文。新增内容请放在本人补充中。")
    operation = str(item.operation_id)
    checksum = digest("create", item.model_dump(mode="json"))
    async with service.store.transaction(write=True) as conn:
        repo = Records(service.store, conn)
        if previous := await repo.replay(operation, checksum):
            return previous
        key = await repo.create(item, label)
        await repo.record(operation, key, checksum, "create")
        return await repo.read(key)


@router.post("/{key}/document/preview")
async def preview_document(key: str, service: Ready, file: UploadFile):
    name, data, text, identity = await local_document(file)
    async with service.store.transaction() as conn:
        await Records(service.store, conn).read(key)
        existing = await service.store.matching_document(conn, name, data)
    return {"text": text, "fingerprint": digest(key, name, identity, text), "existing": existing}


@router.post("/{key}/document/link")
async def link_document(
    key: str,
    service: Ready,
    request: Request,
    file: UploadFile,
    operation_id: Annotated[UUID, Form()],
    revision: Annotated[int, Form(ge=1)],
    fingerprint: Annotated[str, Form(min_length=64, max_length=64)],
    text: Annotated[str, Form(min_length=1, max_length=8000)],
):
    name, data, original, identity = await local_document(file)
    if digest(key, name, identity, original) != fingerprint:
        raise WorkspaceConflict("所选文件或条目与预览不一致，请重新选取。")
    # multipart 会把浏览器中的 LF 编成 CRLF，按资料库正文的换行规则还原。
    text = text.replace("\r\n", "\n")
    if not text.strip() or text not in original:
        raise JobInputError("请选取这份文档中的连续原文。")
    operation = str(operation_id)
    checksum = digest(key, "link_document", revision, fingerprint, text)
    async with service.store.transaction(write=True) as conn:
        repo = Records(service.store, conn)
        if previous := await repo.replay(operation, checksum):
            saved = await service.store.matching_document(conn, name, data)
            if not saved:
                raise WorkspaceConflict("已处理过这次关联，原件不可用，请核对资料库。")
            return {"project": previous, "file": saved}
        request.app.state.prep.available(key)
        project = await repo.read(key, revision)
        async with service.store.link_document(conn, name, data) as saved:
            command = Command(
                op="link",
                revision=revision,
                operation_id=operation_id,
                library_id=saved["id"],
                library_file=True,
                library_revision=0,
                text=text,
            )
            result = await repo.edit(project, command, saved["id"])
            await repo.record(operation, key, checksum, "link")
            return {"project": result, "file": saved}


@router.post("/{key}/edit")
async def edit(key: str, service: Ready, item: Command, request: Request):
    operation = str(item.operation_id)
    file_id = await file_excerpt(service, item)
    optional = {
        "library_id",
        "library_revision",
        "library_file",
        "insight_id",
        "insight_kind",
        "answer_id",
    }
    exclude = {k for k in optional if getattr(item, k) is None or getattr(item, k) is False}
    if item.kind is None:
        exclude.add("kind")
    checksum = digest(key, "edit", item.model_dump(mode="json", exclude=exclude))
    memory_edit = item.op in {"fragment", "withdraw"}
    async with service.store.transaction(write=True) as conn:
        repo = Records(service.store, conn)
        if previous := await repo.replay(operation, checksum):
            if memory_edit:
                previous["memory_result"] = {"status": "already_applied", "added": 0, "changed": 0}
            return previous
        if item.op not in {"fragment", "resolve", "correct", "withdraw"}:
            request.app.state.prep.available(key)
        project = await repo.read(key, item.revision)
        result = await repo.edit(project, item, file_id)
        await repo.record(operation, key, checksum, item.op)
        if memory_edit:
            result["memory_result"] = {
                "status": "saved",
                "added": int(item.op == "fragment" and item.action == "correct"),
                "changed": 1,
            }
        return result


def _scope(key: str, project: dict, item: Action, model: int, request_id: str):
    payload = materials(project, item)
    # 题目即使同名也不能交换确认。只签本次选定的输入和模型版本。
    selection = (
        item.source_ids,
        item.include_context,
        item.source_excerpt,
        item.previous_answer_id,
    )
    if item.summarize:
        selection += (item.history_ids, item.summary_assistant_ids)
    if item.added_reference_id is not None:
        selection += (item.added_reference_id,)
    checksum = digest(key, item.revision, item.question_id, model, request_id, selection, payload)
    return payload, checksum


@router.post("/{key}/preview")
async def preview(key: str, service: Ready, item: Action, request: Request):
    sessions: Sessions = request.app.state.prep
    sessions.available(key)
    if item.with_experience or item.review_ids:
        return await sessions.grants.preview(service, key, item, request.app.state.assistant)
    async with service.store.transaction() as conn:
        repo = Records(service.store, conn)
        project = await repo.read(key, item.revision)
        sequence = await repo.sequence(key)
    sessions.available(key)
    profile = service.settings.require_profile()
    request_id = str(uuid4())
    try:
        payload, checksum = _scope(key, project, item, profile["revision"], request_id)
    except NeedsSelection:
        # 返回可原地改选的本机状态，不签发授权，不降级到默认范围。
        return {"needs_selection": True, "sources": [], "mode": item.mode}
    chat = item.mode == "prep_chat"
    size = prep_chat.input_size(payload) if chat else input_size(payload)
    too_long = size > MAX_CHARACTERS
    empty = item.summarize and not payload["sources"]
    if (
        too_long
        and not chat
        and not (
            item.mode == "prep_answer"
            and any(
                s["kind"]
                in ("user", "assistant", "unreviewed", "corrected_team", "corrected_personal")
                for s in payload["sources"]
            )
        )
    ):
        raise JobInputError("本次文字过多，未自动截断。请减少补充材料或取消带上历史讨论。")
    token = uuid4().hex
    budget = limits(profile, item.mode)
    if not too_long and not empty:
        grant = SingleGrant(
            project=key,
            model=profile["revision"],
            sequence=sequence,
            operation=request_id,
            purpose=item.mode,
            checksum=checksum,
            budget=budget,
            references=frozenset(s["id"] for s in payload["sources"] if s["kind"] == "reference"),
        )
        sessions.direct.remember(token, grant)
    return {
        **payload,
        **({"summary_scope": summary_scope(project, item)} if item.summarize else {}),
        **({"over_limit": True} if too_long else {}),
        **({"needs_selection": True} if empty else {}),
        "host": urlsplit(profile["base_url"]).netloc,
        "model": profile["model"],
        "request_id": request_id,
        "token": token,
        "characters": size,
        "max_tokens": budget.max_tokens,
        "timeout_seconds": budget.total_seconds,
    }


@router.post("/{key}/revoke")
async def revoke(key: str, service: Ready, item: Revoke, request: Request):
    sessions: Sessions = request.app.state.prep
    if item.token in sessions.direct.pending or item.token in sessions.direct.running:
        return sessions.direct.revoke(key, item)
    return sessions.grants.revoke(key, item)


@router.get("/{key}/receipt/{operation}")
async def status(key: str, service: Ready, operation: UUID):
    return await receipt(service, key, operation)


@router.get("/{key}/receipts")
async def task_history(key: str, service: Ready):
    return await receipts(service, key)


@router.post("/{key}/run")
async def run(key: str, service: Ready, item: Run, request: Request):
    if not item.confirm:
        raise JobInputError("请先核对发送范围与用量，再决定是否继续。")
    sessions: Sessions = request.app.state.prep
    if item.with_experience or item.review_ids:
        return await sessions.grants.run(
            service, key, item, sessions.busy, request.app.state.assistant
        )
    operation = str(item.request_id)
    with sessions.direct.claim(key, item, sessions.busy, item.mode) as held:
        call = SingleCall(service, held)
        call.check()
        async with service.store.transaction(write=True) as conn:
            repo = Records(service.store, conn)
            project = await repo.read(key, item.revision)
            # 仅凭本机仍持有、尚未执行的同一预览认定“未发送”。过期、重放、
            # 并发变更及请求后的冲突仍走原有用量核对路径。
            changed = [
                s for s in project["sources"] if s["id"] in held.references and s.get("unavailable")
            ]
            if changed and await repo.sequence(key) == held.sequence:
                title = changed[0].get("library_title") or "所选材料"
                label = f"「{title}」" + (f"等 {len(changed)} 份材料" if len(changed) > 1 else "")
                return JSONResponse(
                    status_code=409,
                    content={
                        "code": "reference_changed_before_send",
                        "detail": f"未发送。{label}已变化，请重新读取后在「本次参考」中改选。",
                    },
                )
            payload, checksum = _scope(key, project, item, held.model, operation)
            if checksum != held.checksum:
                raise WorkspaceConflict("选题或材料已变化，请重新预览。没有调用模型。")
            if await repo.sequence(key) != held.sequence:
                raise WorkspaceConflict(
                    "预览后本项目已发起过其他请求，可能已计费。请核对记录和用量后重新预览，没有重发。"
                )
            if await repo.replay(operation, checksum):
                raise WorkspaceConflict("这次请求已经处理，请重新打开项目核对。")
            await repo.record(
                operation, key, checksum, item.mode, finished=False, question_id=item.question_id
            )
            await call.reserve(conn, payload)
        # 预占在 SQLite 中提交后再进行外部调用。等待网络时不持有工作区写锁。
        try:
            result = await dispatch(
                request_id=operation,
                mode=item.mode,
                chat=call,
                connection=service.settings.active(held.model),
                payload=payload,
            )
        except Unverified:
            # 返回 JSON 可解析，但业务核验未通过，同样可以核对已知用量。
            raise Unverified(*call.usage) from None
        async with service.store.transaction(write=True) as conn:
            call.check()
            repo = Records(service.store, conn)
            project = await repo.read(key)
            if (
                project["revision"] != item.revision
                or _scope(key, project, item, held.model, operation)[1] != held.checksum
            ):
                raise WorkspaceConflict(
                    "请求后项目已改变，本次结果未写入。可能已计费，请核对平台用量。"
                )
            updated = await repo.apply(project, item, result.fields, payload)
            await conn.execute(
                repo.receipt.update().where(repo.receipt.c.id == operation).values(finished=True)
            )
            # 最后一次核对与关闭撤回窗口之间不让出事件循环，撤回成功则事务回滚。
            call.check()
            held.committing = True
            return updated
