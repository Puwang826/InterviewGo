"""书桌每项任务的读取授权和用量。本机校验与网络等待分开。"""

import json
from dataclasses import dataclass
from functools import partial
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import sqlalchemy as sa
from fastapi import APIRouter, Request
from pydantic import Field, StrictBool, model_validator
from sqlalchemy.dialects.sqlite import insert

from app import desk_read_tools
from app.agent.assistant import autonomy
from app.agent.assistant.orchestration import Budget, BudgetExceeded, ReadTool
from app.api import Input, Ready
from app.desk_assistant_calendar import local_now
from app.models.catalog import SettingsError
from app.models.chat import ModelError
from app.models.limits import limits
from app.workspace import WorkspaceConflict
from app.workspace.store import JobInputError, now

router = APIRouter(prefix="/api/v1/assistant")
Tool = Literal["calendar", "jobs", "prep", "memory"]
MODE_TOOLS = ("calendar", "jobs", "prep", "memory")
MODE_CALLS = 3
INPUT_LIMIT = 60_000
OUTPUT_LIMIT = 1024
CHANGED = "授权、模型或本次资料已变化，请重新核对。未追加请求。"
MEMORY_PURPOSE = "按相关关键词查日常经验、偏好与有据归纳。只有明确需要回顾近期时用 *。"
CHECK_PENDING = "pending 仅用于核对改口，不能采作事实。"
PROVISIONAL_PURPOSE = (
    "按关键词查相关日常记忆。* 取近期本人要求和偏好，可与岗位一起查。"
    "provisional 为本人待整理原话，仅作本次约束或明确补充，不作已确认事实。"
)


class Configure(Input):
    enabled: StrictBool
    revision: int = Field(ge=0, strict=True)
    model_revision: int | None = Field(None, ge=0, strict=True)
    tools: list[Tool] = Field(default_factory=list, max_length=4)
    include_jd: StrictBool = False
    use_pending: StrictBool = False
    max_calls: int = Field(MODE_CALLS, ge=2, le=5, strict=True)
    max_tokens: int = Field(OUTPUT_LIMIT, ge=OUTPUT_LIMIT, le=4096, strict=True)
    confirm: StrictBool = False

    @model_validator(mode="after")
    def checked(self):
        if self.use_pending and (not self.enabled or "memory" not in self.tools):
            raise ValueError("请先选择日常记忆，再允许使用待整理原话。")
        if self.enabled and (not self.confirm or not self.tools or self.model_revision is None):
            raise ValueError("请选择范围、核对模型和每项调用上限。")
        if len(self.tools) != len(set(self.tools)) or self.include_jd and "jobs" not in self.tools:
            raise ValueError("请核对工具范围和岗位描述授权。")
        return self


@dataclass(frozen=True)
class Grant:
    revision: int
    model_revision: int
    tools: tuple[str, ...]
    include_jd: bool
    max_calls: int
    marker: str | None
    stale: bool = False
    use_pending: bool = False
    max_tokens: int = OUTPUT_LIMIT

    @property
    def task(self):
        return "desk_autonomy" if self.tools else "desk_dialog"

    @property
    def active(self):
        return bool(self.tools or self.marker)


async def snapshot(service, manager, conn, profile, *, request_access=False) -> Grant:
    table = service.store.tables["desk_grant"]
    row = (await conn.execute(sa.select(table).where(table.c.id == 1))).first()
    config = row.config if row else {}
    revision = profile["revision"] if profile else 0
    if request_access:
        # 本轮授权只保留在 Pending 中。确认、每次读写和交付前均重新核对档位。
        if not profile or service.settings.agent_mode != "ask" or config:
            raise WorkspaceConflict(CHANGED)
        if await manager.marker(revision, conn):
            raise WorkspaceConflict(CHANGED)
        return Grant(row.revision if row else 0, revision, MODE_TOOLS, True, MODE_CALLS, None)
    stale = bool(config) and (
        not profile or revision != config["model_revision"]
        or profile["base_url"] != config["endpoint"]
        or profile["model"] != config["model"]
    )
    if config and not stale:
        try:
            service.settings.active(revision)
        except SettingsError:
            stale = True
    # 历史授权和旧客户端没有输出档位，不能用今天的推荐值替代当时的同意。
    approved = config.get("max_tokens", OUTPUT_LIMIT)
    if type(approved) is not int or approved not in (OUTPUT_LIMIT, recommended(profile)):
        stale = True
    if stale:
        config = {}
    return Grant(
        row.revision if row else 0,
        revision,
        tuple(config.get("tools", ())),
        config.get("include_jd", False),
        config.get("max_calls", 1),
        await manager.marker(revision, conn),
        stale,
        use_pending=config.get("use_pending") is True and "memory" in config.get("tools", ()),
        max_tokens=config.get("max_tokens", OUTPUT_LIMIT),
    )


def recommended(profile):
    if not profile:
        return OUTPUT_LIMIT
    return limits(profile, "desk_autonomy", baseline=OUTPUT_LIMIT).max_tokens


def public(profile, g):
    return dict(
        enabled=bool(g.tools),
        revision=g.revision,
        model_revision=g.model_revision,
        model=profile["model"] if profile else "",
        host=urlsplit(profile["base_url"]).netloc if profile else "",
        tools=g.tools,
        include_jd=g.include_jd,
        use_pending=g.use_pending,
        max_calls=g.max_calls if g.tools else MODE_CALLS,
        max_tokens=g.max_tokens,
        recommended_tokens=recommended(profile),
        timeout_seconds=limits(profile, "desk_autonomy").total_seconds if profile else 0,
        max_chars=INPUT_LIMIT,
        memory_enabled=bool(g.marker),
        memory_scope=g.marker,
        message="模型配置已变化，需要重新授权。" if g.stale else "",
    )


@router.get("/autonomy")
async def read_access(service: Ready, request: Request):
    async with service.store.transaction() as conn:
        profile = service.settings.view()["profile"]
        g = await snapshot(service, request.app.state.daily_memory, conn, profile)
    return public(profile, g)


async def _write_grant(service, conn, config):
    table = service.store.tables["desk_grant"]
    await conn.execute(
        insert(table)
        .values(id=1, revision=1, config=config)
        .on_conflict_do_update(
            index_elements=[table.c.id], set_=dict(revision=table.c.revision + 1, config=config)
        )
    )


def _config(profile, *, tools, include_jd, max_calls, max_tokens=OUTPUT_LIMIT, use_pending=False):
    return dict(
        tools=tools,
        max_calls=max_calls,
        max_tokens=max_tokens,
        include_jd=include_jd,
        use_pending=use_pending,
        endpoint=profile["base_url"],
        model=profile["model"],
        model_revision=profile["revision"],
    )


async def apply_mode(service, conn, *, enabled: bool, profile: dict | None):
    """与档位、模型修订和后台授权在同一事务中提交。"""
    config = {}
    if enabled:
        if not profile:
            raise JobInputError("请先配置模型。")
        config = _config(profile, tools=MODE_TOOLS, include_jd=True, max_calls=MODE_CALLS)
    await _write_grant(service, conn, config)


@router.post("/autonomy")
async def change_access(service: Ready, request: Request, item: Configure):
    from app.permissions import customize

    manager = request.app.state.daily_memory
    async with customize(service, enabled=item.enabled) as conn:
        profile = service.settings.view()["profile"]
        current = await snapshot(service, manager, conn, profile)
        if current.revision != item.revision:
            raise WorkspaceConflict(CHANGED)
        config = {}
        if item.enabled:
            service.settings.active(item.model_revision)
            if current.model_revision != item.model_revision:
                raise WorkspaceConflict(CHANGED)
            if item.max_tokens not in (OUTPUT_LIMIT, recommended(profile)):
                raise JobInputError("请核对当前模型支持的每次输出上限。")
            config = _config(
                profile,
                tools=item.tools,
                max_calls=item.max_calls,
                max_tokens=item.max_tokens,
                include_jd=item.include_jd,
                use_pending=item.use_pending,
            )
        await _write_grant(service, conn, config)
        result = await snapshot(service, manager, conn, profile)
    return public(profile, result)


async def metered_step(service, sessions, item, instruction, body, *, sources=(), verify=None):
    """单次与多步共用逐次预占。撤销只影响结果交付，不抹掉已发生的用量。"""
    steps = service.store.tables["desk_step"]
    key = uuid4().hex
    grant = item.grant
    usage = dict(
        characters=len(instruction) + len(body),
        max_tokens=grant.max_tokens if grant else OUTPUT_LIMIT,
        sources=list(sources),
    )
    async with service.store.transaction(write=True) as conn:
        if verify:
            await verify(conn)
        sessions.check(item.request_id)
        result = await conn.execute(
            insert(steps)
            .values(
                id=key,
                request_id=item.request_id,
                step=item.calls + 1,
                revision=grant.revision if grant else 0,
                usage=usage,
                created_at=now(),
            )
            .on_conflict_do_nothing()
        )
        if not result.rowcount:
            raise WorkspaceConflict(CHANGED)
    sessions.check(item.request_id)
    model = service.settings.active(item.model_revision)
    item.calls += 1
    try:
        response = await service.chat.request_json(
            model, instruction, body, max_tokens=usage["max_tokens"],
            task=grant.task if grant else "desk_lookup",
        )
    except ModelError as exc:
        response = exc
        usage["error"] = exc.code
    item.last_usage = dict(input_tokens=response.input_tokens, output_tokens=response.output_tokens)
    usage.update(item.last_usage)
    async with service.store.transaction(write=True) as conn:
        await conn.execute(steps.update().where(steps.c.id == key).values(usage=usage))
    sessions.check(item.request_id)
    if verify:
        async with service.store.transaction() as conn:
            await verify(conn)
    if isinstance(response, ModelError):
        raise response
    return response.fields


class AuthorizedTask:
    """仅在这轮请求内保留查询条件和正文。数据库只记调用、预算与结果键。"""

    def __init__(self, service, manager, grant, item, sessions):
        self.service, self.manager, self.grant = service, manager, grant
        self.item, self.sessions = item, sessions
        self.reads = {}
        self.memory_window = []
        self.size = 0
        self.calendar_day = local_now().date() if "calendar" in grant.tools else None
        memory_purpose = MEMORY_PURPOSE
        if grant.use_pending:
            memory_purpose = PROVISIONAL_PURPOSE
        elif service.settings.legacy_corrections:
            memory_purpose += CHECK_PENDING
        self.tools = {
            name: ReadTool(
                memory_purpose
                if name == "memory"
                else desk_read_tools.purpose(
                    name, include_jd=grant.include_jd, today=self.calendar_day
                ),
                partial(self.read, name),
            )
            for name in grant.tools
        }
        self.params = dict(
            tools=self.tools,
            history=item.query.approved_lines(),
            memory_enabled=bool(grant.marker),
            use_pending=grant.use_pending,
            budget=Budget(max_calls=grant.max_calls, max_steps=8, max_chars=INPUT_LIMIT),
        )
        self.initial = autonomy.request(item.query.entry, item.query.message, **self.params)

    async def _lookup(self, conn, name, query, window):
        if name == "memory":
            return await self.manager.recall(
                query, conn=conn, use_pending=self.grant.use_pending, window=window
            )
        return await desk_read_tools.read_tool(
            self.service, name, query, include_jd=self.grant.include_jd, conn=conn
        )

    async def read(self, name, query):
        if name not in self.tools or (name, query) in self.reads or len(self.reads) >= 8:
            raise WorkspaceConflict(CHANGED)
        async with self.service.store.transaction() as conn:
            await self.check(conn, verify=False)
            value = await self._lookup(conn, name, query, self.memory_window)
            # 紧接取材记录次序。并查或换词后的核对也按同样次序共享这轮取材上限。
            self.sessions.check(self.item.request_id)
            self.reads[name, query] = value
        return value

    async def check(self, conn, *, verify=True):
        self.sessions.check(self.item.request_id)
        if self.calendar_day and self.calendar_day != local_now().date():
            raise WorkspaceConflict(CHANGED)
        profile = self.service.settings.view()["profile"]
        if self.grant != await snapshot(
            self.service, self.manager, conn, profile, request_access=self.item.query.request_access
        ):
            raise WorkspaceConflict(CHANGED)
        if verify:
            window = []
            for (name, query), text in self.reads.items():
                if text != await self._lookup(conn, name, query, window):
                    raise WorkspaceConflict(CHANGED)
        self.service.settings.active(self.item.model_revision)
        self.sessions.check(self.item.request_id)

    async def infer(self, instruction, payload):
        item = self.item
        if item.calls == 0:
            if instruction != self.initial.instruction or payload != self.initial.payload:
                raise WorkspaceConflict(CHANGED)
        else:
            results = payload.get("results", {})
            verified = {(name, v) for (name, _), v in self.reads.items()}
            if not results or any(
                (k.split("_")[0], value) not in verified for k, value in results.items()
            ):
                raise WorkspaceConflict(CHANGED)
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        chars = len(instruction) + len(body)
        if item.calls >= self.grant.max_calls or self.size + chars > INPUT_LIMIT:
            raise BudgetExceeded("超出本次预算。")
        self.size += chars
        return await metered_step(
            self.service, self.sessions, item, instruction, body,
            sources=payload.get("results", {}), verify=self.check,
        )

    def usage(self):
        usage = dict(calls=self.item.calls, read=sorted({k for k, _ in self.reads}))
        provisional = sum(
            row["use"] == "provisional"
            for (name, _), value in self.reads.items()
            if name == "memory"
            for row in json.loads(value)["sources"]
        )
        if provisional:
            usage["provisional_count"] = provisional
        return usage

    async def run(self, execute, verify):
        q = self.item.query
        result = await autonomy.start(
            q.entry, q.message, infer=self.infer, execute=execute, **self.params
        )
        urgent = result.pop("memory_urgent", False)
        priority = result.pop("memory_priority", "urgent" if urgent else "normal")
        include = bool(self.grant.marker and result["kind"] != "stop")
        enqueued = False
        async with self.service.store.transaction(write=include) as conn:
            await verify(self.service, conn, self.item)
            await self.check(conn)
            if include:
                enqueued = await self.manager.enqueue(
                    self.grant.marker,
                    self.item.request_id,
                    q.message,
                    priority=priority,
                    conn=conn,
                    check=lambda: self.sessions.check(self.item.request_id),
                )
                if not enqueued:
                    raise WorkspaceConflict(CHANGED)
        if enqueued:
            self.manager.wake.set()
        return dict(result, usage=self.usage())
