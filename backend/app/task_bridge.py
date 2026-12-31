"""一次语义请求对应一次预览、一张授权和一条持久回执。"""

import json
from dataclasses import dataclass, replace
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from pydantic import Field, StrictBool

from app.agent.assistant.tasks import build
from app.api import Input, Ready
from app.models.chat import BadOutput, ModelError
from app.models.limits import Limits, limits
from app.prep.scope import digest
from app.workspace import WorkspaceConflict, WorkspaceMissing
from app.workspace.store import JobInputError, now

router = APIRouter(prefix="/api/v1/tasks")
ROUND_MODES = {"session_prep", "review_outline", "review_discuss", "review_report"}
BASELINES = {"busy": 1024, "route": 1024, "invitation": 2048, "reply_draft": 1024, "home": 1024}


class Task(Input):
    mode: Literal[
        "home",
        "today",
        "route",
        "invitation",
        "busy",
        "rank_slots",
        "reply_draft",
        "session_prep",
        "review_outline",
        "review_discuss",
        "review_report",
        "assessment",
    ]
    payload: dict


class Run(Task):
    request_id: UUID
    token: str = Field(min_length=16, max_length=64)
    confirm: StrictBool


@dataclass(frozen=True)
class Grant:
    signature: str
    revision: int
    expires: float
    budget: Limits
    running: bool = False


class InvalidResult(BadOutput):
    public_message = "返回结构或依据不符，未采用。请求可能已计费，没有重发，请先核对用量。"


def _budget(profile, mode):
    return limits(profile, mode, baseline=BASELINES.get(mode, 4096))


async def _prepare(store, conn, item, model, key):
    scope = None
    data = item.payload
    if item.mode in ROUND_MODES:
        from .interviews.journal import preparation

        data, scope = await preparation(store, conn, item.mode, item.payload)
    elif item.mode == "assessment":
        from .intake_review import prepare

        data, scope = await prepare(store, conn, item.payload)
    try:
        task = build(item.mode, data)
    except ValueError:
        raise JobInputError("请核对任务、所选材料和必填内容。未发送。") from None
    text = json.dumps(task.payload, ensure_ascii=False, separators=(",", ":"))
    size = len(text) + len(task.instruction)
    if size > 60000:
        raise JobInputError("本次内容超过六万字符，请减少选段。未发送。")
    signature = digest(
        key,
        model,
        item.mode,
        item.payload,
        task.instruction,
        task.payload,
        scope.signature if scope else None,
    )
    return task, text, size, signature, scope


@router.post("/preview")
async def preview(request: Request, service: Ready, item: Task):
    profile = service.settings.require_profile()
    key = str(uuid4())
    async with service.store.transaction() as conn:
        task, _, size, signature, _ = await _prepare(
            service.store, conn, item, profile["revision"], key
        )
    pending = request.app.state.semantic_grants
    for old in list(pending):
        if not pending[old].running and (pending[old].expires < monotonic() or len(pending) >= 100):
            pending.pop(old)
    token = uuid4().hex
    budget = _budget(profile, item.mode)
    pending[token] = Grant(signature, profile["revision"], monotonic() + 900, budget)
    return dict(
        token=token,
        request_id=key,
        payload=task.payload,
        characters=size,
        model=profile["model"],
        host=urlsplit(profile["base_url"]).netloc,
        max_calls=1,
        max_tokens=budget.max_tokens,
        timeout_seconds=budget.total_seconds,
    )


@router.post("/cancel/{token}")
async def cancel(request: Request, service: Ready, token: str):
    return {"cancelled": request.app.state.semantic_grants.pop(token, None) is not None}


@router.get("/receipt/{key}")
async def receipt(service: Ready, key: UUID):
    table = service.store.tables["semantic_task"]
    async with service.store.transaction() as conn:
        row = (await conn.execute(table.select().where(table.c.id == str(key)))).mappings().first()
    if not row:
        raise WorkspaceMissing("未找到本次调用。")
    return {k: v for k, v in row.items() if k not in {"scope_digest", "assessment_digest"}}


@router.post("/run")
async def run(request: Request, service: Ready, item: Run):
    pending = request.app.state.semantic_grants
    grant = pending.get(item.token)
    if not grant or grant.running:
        raise WorkspaceConflict("本次确认已失效或正在处理，未重复发送。请先核对回执。")
    if not item.confirm or grant.expires < monotonic():
        pending.pop(item.token)
        raise WorkspaceConflict("请重新预览并确认，未重复发送。")
    # 第一次 await 前占用令牌。撤销不能追回已发请求，但能阻止迟到结果入库。
    pending[item.token] = grant = replace(grant, running=True)
    try:
        return await _execute(service, item, pending, grant)
    finally:
        pending.pop(item.token, None)


async def _execute(service, item, pending, grant):
    def active():
        profile = service.settings.view()["profile"]
        return (
            pending.get(item.token) is grant and profile and profile["revision"] == grant.revision
        )

    store, key = service.store, str(item.request_id)
    table = store.tables["semantic_task"]
    async with store.transaction(write=True) as conn:
        if await conn.scalar(table.select().where(table.c.id == key)):
            raise WorkspaceConflict("本次已处理，请查看回执。")
        task, text, _, signature, _ = await _prepare(store, conn, item, grant.revision, key)
        if signature != grant.signature:
            raise WorkspaceConflict("本次内容已变，请重新核对。未发送。")
        connection = service.settings.active(grant.revision)
        budget = _budget(connection.profile, item.mode)
        if budget != grant.budget:
            raise WorkspaceConflict("本次输出或等待上限已变化，请重新核对。未发送。")
        await conn.execute(
            table.insert().values(
                id=key, mode=item.mode, scope_digest=signature, state="unknown", created_at=now()
            )
        )
    usage = {}
    delivered = False
    update = table.update().where(table.c.id == key)
    try:
        if not active() or grant.expires < monotonic():
            usage = dict(input_tokens=0, output_tokens=0)
            raise WorkspaceConflict("授权已撤销或失效，未发送。")
        answer = await service.chat.request_json(
            connection, task.instruction, text, max_tokens=grant.budget.max_tokens, task=item.mode
        )
        usage = dict(input_tokens=answer.input_tokens, output_tokens=answer.output_tokens)
        try:
            result = task.validate(answer.fields)
        except ValueError:
            raise InvalidResult(**usage) from None
        async with store.transaction(write=True) as conn:
            if not active():
                raise WorkspaceConflict("授权已撤销或配置已更改。未采用返回内容，请先核对用量。")
            if item.mode in ROUND_MODES:
                from .interviews.journal import save_result

                _, _, _, check, scope = await _prepare(store, conn, item, grant.revision, key)
                if check != signature:
                    raise WorkspaceConflict("材料已变，未采用本次结果。可能已计费，请先核对。")
                await save_result(store, conn, scope, item.mode, key, result)
            elif item.mode == "assessment":
                from .intake_review import attach_sources

                try:
                    _, _, _, check, scope = await _prepare(store, conn, item, grant.revision, key)
                except (WorkspaceMissing, WorkspaceConflict, JobInputError):
                    check = None
                if check != signature:
                    raise WorkspaceConflict(
                        "资料或概况已变化，未采用本次结果。可能已计费，请先核对。"
                    )
                attach_sources(result, scope)
                update = update.values(assessment_digest=digest(key, scope.revision, result))
            await conn.execute(update.values(state="delivered", **usage))
            if not active():
                raise WorkspaceConflict("授权已撤销或配置已更改。未采用返回内容，请先核对用量。")
            # 进入提交后不能再保证撤销成功。
            pending.pop(item.token)
        delivered = True
        return {"result": result, "request_id": key, **usage}
    except ModelError as exc:
        if (
            isinstance(exc, BadOutput)
            or exc.input_tokens is not None
            or exc.output_tokens is not None
        ):
            usage = dict(input_tokens=exc.input_tokens, output_tokens=exc.output_tokens)
        if type(exc) is BadOutput:
            raise InvalidResult(**usage) from None
        raise
    finally:
        if usage and not delivered:
            async with store.transaction(write=True) as conn:
                await conn.execute(
                    update.where(table.c.state == "unknown").values(state="not_applied", **usage)
                )
