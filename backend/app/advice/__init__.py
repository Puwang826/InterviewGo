"""投前对照和网申辅助入口。本地预览绑定本次材料、模型与岗位，确认后才向专员派发。"""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, StrictBool
from sqlalchemy.dialects.sqlite import insert

from app.api import Input, Name, Ready
from app.runtime import Services
from app.workspace import WorkspaceConflict
from app.workspace.store import JobInputError, now

from .handoff import Handoff, excerpts, offer
from .reading import MAX_TEXT, read_resume
from .specialists import MAX_TOKENS, check_question, input_size, serialize

router = APIRouter(prefix="/api/v1/advice")
Identifier = Annotated[str, Field(min_length=1, max_length=64)]


class JobContext(Input):
    company: Name
    title: Name


class Proposal(Input):
    mode: Literal["compare", "form"]
    job_id: Identifier | None = None
    job_context: JobContext | None = None
    jd: str = Field(default="", max_length=MAX_TEXT)
    resume_id: Identifier | None = None
    resume_text: str | None = Field(default=None, min_length=1, max_length=MAX_TEXT)
    prompt: str = Field(default="", max_length=4000)
    handoff: Handoff | None = None


class Run(Proposal):
    request_id: UUID
    token: Identifier
    confirm: StrictBool


@dataclass(frozen=True)
class _Scope:
    job: dict
    revision: int | None
    payload: dict
    model_revision: int
    digest: str


async def _scope(request: Request | None, service: Services, item: Proposal) -> _Scope:
    if item.handoff and (
        item.mode != "form" or not item.job_id or item.jd or item.resume_text or item.resume_id
    ):
        raise JobInputError("只能使用所选匹配引文起草本岗位的网申回答，不可混入其他资料。")
    if item.mode == "compare":
        if not item.job_id or not item.jd:
            raise JobInputError("请选定一个岗位，并提供该岗位的描述原文。")
    else:
        if not item.prompt:
            raise JobInputError("请提供想核对的经历或本次开放题。")
        check_question(item.prompt)
    if bool(item.job_id) == bool(item.job_context):
        raise JobInputError("请选定一个已有岗位，或提供本次临时岗位。")
    revision = None
    if item.job_context:
        job = item.job_context.model_dump()
    else:
        async with service.store.transaction() as conn:
            row = await service.store._job(conn, item.job_id)
            job = {"company": row["company"], "title": row["title"]}
            revision = row["revision"]

    jd, text = item.jd, item.resume_text
    if item.handoff:
        if request is None:
            raise JobInputError("请在工作台核对引用。")
        jd, text = excerpts(request, _session(request), item.job_id, revision, item.handoff)
    elif item.resume_id:
        material, path = await service.store.get_file(item.resume_id)
        if material["kind"] != "resume":
            raise JobInputError("请选择简历，不能用其他资料版本代替。")
        if text is None:
            text = await asyncio.to_thread(read_resume, path, material["name"])
    if not text:
        raise JobInputError("请选择简历或粘贴本次要用的简历文字。")
    # 对照时公司、标题仅用于界面核对。不能用标题补写要求或从历史经历找依据。
    payload = {"mode": item.mode, "jd": jd, "resume": text}
    if item.mode == "form":
        payload["job"] = job
    if item.prompt:
        payload["prompt"] = item.prompt
    model_revision = service.settings.require_profile()["revision"]
    identity = {
        "job_id": item.job_id,
        "job": job,
        "revision": revision,
        "resume_id": item.resume_id,
        "pasted": item.resume_text is not None,
        "model_revision": model_revision,
        "payload": payload,
    }
    if item.handoff:
        identity["handoff"] = item.handoff.model_dump()
    digest = sha256(serialize(identity).encode()).hexdigest()
    return _Scope(job, revision, payload, model_revision, digest)


def _previews(request: Request) -> OrderedDict[str, tuple[float, str, str]]:
    # 仅留短时凭据与摘要。避免缓存、日志或检查点持久化外部网页或简历文字。
    state = request.app.state
    if not hasattr(state, "advice_previews"):
        state.advice_previews = OrderedDict()
    return state.advice_previews


def _session(request: Request) -> str:
    # 中间件通过后，读取文件、等待事务期间插件也可能被撤销或重新配对。
    if not request.app.state.pairing.check(request):
        raise HTTPException(403, "本次配对已失效，请重新连接。")
    return sha256(request.headers.get("authorization", "").encode()).hexdigest()


@router.post("/preview")
async def preview(request: Request, service: Ready, item: Proposal):
    scope = await _scope(request, service, item)
    profile = service.settings.require_profile()
    token = uuid4().hex
    cache = _previews(request)
    cache[token] = monotonic() + 900, scope.digest, _session(request)
    while len(cache) > 64:
        cache.popitem(last=False)
    return {
        "token": token,
        "job_context": scope.job,
        "resume_text": scope.payload["resume"],
        "jd": scope.payload["jd"],
        "host": urlsplit(profile["base_url"]).netloc,
        "model": profile["model"],
        "model_revision": scope.model_revision,
        "characters": input_size(scope.payload),
        "max_tokens": MAX_TOKENS,
    }


async def _reserve(service: Services, item: Run, scope: _Scope):
    await reserve_attempt(
        service, item.request_id, scope.digest, job_id=item.job_id, revision=scope.revision
    )


async def reserve_attempt(
    service: Services, request_id: UUID, digest: str, *, job_id=None, revision=None
):
    """跨任务共用的一次性扣费防重记录。仅保存请求号、摘要和时间。"""
    attempts = service.store.tables["advice_request"]
    async with service.store.transaction(write=True) as conn:
        if job_id:
            job = await service.store._job(conn, job_id)
            if job["revision"] != revision:
                raise WorkspaceConflict("岗位已改变，请重新核对。没有发送新请求。")
        result = await conn.execute(
            insert(attempts)
            .values(request_id=str(request_id), digest=digest, created_at=now())
            .on_conflict_do_nothing()
        )
        if not result.rowcount:
            raise WorkspaceConflict("请求已处理或结果未知，请先核对用量。没有再次调用模型。")


async def preview_pet(service: Services, item: Proposal) -> dict:
    """只有本机桌宠持有核对结果和一次性摘要，扩展不接收简历或模型信息。"""
    if item.mode != "form" or item.handoff:
        raise JobInputError("此处只能核对网申材料。")
    scope = await _scope(None, service, item)
    profile = service.settings.require_profile()
    return dict(
        **scope.payload,
        digest=scope.digest,
        model=profile["model"],
        host=urlsplit(profile["base_url"]).netloc,
        characters=input_size(scope.payload),
        max_tokens=MAX_TOKENS,
    )


async def generate_pet(service: Services, item: Run, verify_page) -> dict:
    from app.agent.collaboration import dispatch

    if item.mode != "form" or item.handoff or not item.confirm:
        raise JobInputError("请先核对网申材料。")
    scope = await _scope(None, service, item)
    if scope.digest != item.token:
        raise WorkspaceConflict("岗位、经历或模型已变化，请重新预览。没有发送。")
    service.settings.active(scope.model_revision)
    await _reserve(service, item, scope)
    await verify_page()
    result = await dispatch(
        request_id=str(item.request_id),
        mode=item.mode,
        chat=service.chat,
        connection=service.settings.active(scope.model_revision),
        payload=scope.payload,
    )
    return result.fields


@router.post("/run")
async def run(request: Request, service: Ready, item: Run):
    from app.agent.collaboration import dispatch

    if not item.confirm:
        raise JobInputError("请先核对发送范围和本次可能产生的费用。")
    pending = _previews(request).pop(item.token, None)
    if not pending or pending[0] <= monotonic() or pending[2] != _session(request):
        raise WorkspaceConflict("预览已失效或已使用，请核对后重新预览。没有发送新请求。")
    scope = await _scope(request, service, item)
    if scope.digest != pending[1]:
        raise WorkspaceConflict("岗位、简历、发送内容或模型已改变，请重新预览。没有发送新请求。")
    service.settings.active(scope.model_revision)
    # 先在本机提交占位，再发起唯一一次可能计费的调用。失败、断线或重启均不撤销占位。
    await _reserve(service, item, scope)
    _session(request)
    result = await dispatch(
        request_id=str(item.request_id),
        mode=item.mode,
        chat=service.chat,
        connection=service.settings.active(scope.model_revision),
        payload=scope.payload,
    )
    session = _session(request)
    extra = {}
    if item.mode == "compare":
        token = offer(request, session, item.job_id, scope.revision, result.fields["items"])
        if token:
            extra["handoff_token"] = token
    elif item.handoff:
        item.handoff.verify_drafts(result.fields["drafts"])
    return {
        "mode": item.mode,
        **extra,
        **result.fields,
        "usage": {
            "duration_ms": result.duration_ms,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
        },
    }
