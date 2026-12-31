"""书桌主助手及兼容的 v1 查询。按已授权范围只读，业务写入单独确认。"""

import json
from collections import OrderedDict
from dataclasses import dataclass, field
from hashlib import sha256
from time import monotonic
from typing import Literal
from uuid import uuid4

import sqlalchemy as sa
from fastapi import APIRouter, Request
from pydantic import Field, StrictBool, model_validator
from sqlalchemy.dialects.sqlite import insert

from app import assistant_lookup as lookup
from app import desk_autonomy
from app.agent.assistant import daily, decide
from app.agent.assistant.dialog import Intent
from app.agent.assistant.orchestration import BudgetExceeded
from app.agent_contract import Candidate, Clarify, Select, Stop, Turn
from app.api import Input, Ready
from app.assistant_bridge import consult
from app.desk_assistant_calendar import Advice, CalendarView, answer
from app.desk_assistant_queries import Scope, ambiguous_targets, candidates
from app.models.catalog import SettingsError
from app.models.chat import ModelError
from app.models.limits import limits
from app.runtime import Services
from app.workspace import WorkspaceConflict
from app.workspace.store import JobInputError, now

router = APIRouter(prefix="/api/v1/assistant")
MAX_INPUT = desk_autonomy.INPUT_LIMIT
MAX_OUTPUT = desk_autonomy.OUTPUT_LIMIT
TTL_SECONDS = 15 * 60
EXPIRED = "此轮已取消、已使用或已过期。没有重发，若已确认发送，请先核对平台用量。"
CHANGED = "候选、配置或授权已变化，本轮结果作废。若已发送可能计费，请先核对用量。"
STOP = {
    "needs_model": "没有可用的模型授权。可以直接选择本机记录。",
    "insufficient_context": "当前范围没有足够的依据，请核对投递记录或讨论题目。",
    "out_of_scope": "这里只能查实际投递版简历或找回原题，未执行其他操作。",
    "uncertain": "无法确定本次要找的记录，请核对原话和范围。本轮没有执行其他操作。",
}


class ChatLine(Input):
    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=4000, pattern=r"\S", repr=False)


class Query(Input):
    entry: Literal["home", "jobs", "library", "prep", "interviews"] = "home"
    message: str = Field(min_length=1, max_length=3000)
    scope: Scope | Literal["dialog"] = "all"
    calendar: CalendarView | None = None
    history: list[ChatLine] = Field(default_factory=list, max_length=8, repr=False)
    include_history: StrictBool = False
    request_access: StrictBool = False
    grant_revision: int | None = Field(None, ge=0, strict=True)
    memory_scope: str | None = Field(None, min_length=1, max_length=128, repr=False)

    @model_validator(mode="after")
    def check_view(self):
        if self.request_access and self.scope != "dialog":
            raise ValueError("本轮查阅仅适用于书桌对话。")
        if self.entry == "interviews" and self.scope != "dialog":
            raise ValueError("日历仅在书桌对话中可用。")
        if self.calendar and self.entry != "interviews":
            raise ValueError("当前页面没有可用的日历上下文。")
        if self.include_history != bool(self.history) or self.history and (
            self.scope != "dialog" or len(self.history) % 2
            or any(row.role != ("user", "assistant")[i % 2] for i, row in enumerate(self.history))
        ):
            raise ValueError("请重新核对本次一起发送的完整问答。")
        return self

    def approved_lines(self):
        return [row.model_dump() for row in self.history]


class Reference(Input):
    request_id: str = Field(min_length=1, max_length=64)


class Choose(Reference):
    ref: str = Field(min_length=1, max_length=64)


class Confirm(Reference):
    consent: StrictBool


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _digest(value) -> str:
    return sha256(_json(value).encode()).hexdigest()


@dataclass
class Pending:
    query: Query = field(repr=False)
    model_revision: int
    request_id: str = field(default_factory=lambda: uuid4().hex)
    task_id: str = field(default_factory=lambda: uuid4().hex)
    expires: float = field(default_factory=lambda: monotonic() + TTL_SECONDS)
    checksum: str = ""
    attempt: str = ""
    sequence: int = 0
    can_send: bool = False
    calls: int = 0
    busy: bool = False
    choices: tuple[str, ...] | None = None
    intent: Intent | None = field(default=None, repr=False)
    literal: Literal["exact", "partial"] | None = None
    context: str = ""
    grant: desk_autonomy.Grant | None = None
    last_usage: dict | None = None

    def scope(self, rows: list[dict]) -> tuple[Turn | None, dict[str, dict]]:
        # 引用只在该轮有效，不能由编号反推出业务对象。原始映射按同一快照重建。
        targets = {_digest([self.task_id, i])[:16]: row for i, row in enumerate(rows)}
        if self.query.scope == "dialog":
            # 自由对话不构造 v1 的候选模型输入，日历入口也不扩展旧协议。
            return None, targets
        turn = Turn(
            task_id=self.task_id,
            request_id=self.request_id,
            entry=self.query.entry,
            message=self.query.message,
            candidates=tuple(
                Candidate(ref=ref, action=row["action"], label=row["label"])
                for ref, row in targets.items()
            ),
        )
        return turn, targets


@dataclass(frozen=True, slots=True)
class Continuation:
    task_id: str
    project_id: str
    question_id: str
    calls: int
    expires: float


class Sessions:
    def __init__(self):
        self.pending: OrderedDict[str, Pending] = OrderedDict()
        self.sending: set[str] = set()
        self._opened: dict[str, Continuation] = {}
        self.advice: OrderedDict[str, Advice] = OrderedDict()

    def selected(self, item: Pending, target: dict) -> dict:
        result = target["result"]
        if target["action"] == "resume_question" and result["question_id"] is not None:
            # 仅传递定位账目。原话、候选、模型和发送授权均不进入后续任务。
            current = monotonic()
            self._opened = {k: v for k, v in self._opened.items() if v.expires > current}
            self._opened[item.request_id] = Continuation(
                item.task_id,
                result["project_id"],
                result["question_id"],
                item.calls,
                current + TTL_SECONDS,
            )
        extra = {}
        if item.query.scope == "dialog":
            extra = dict(handoff=bool(item.intent and item.intent.handoff))
        return _reply(
            item, kind="select", action=target["action"], label=target["label"], **result, **extra
        )

    def continuation(self, request_id: str, project_id: str, question_id: str) -> tuple[str, int]:
        """取消备面预览后可再次核对，不延长有效期。备面另行授权、登记并防重。"""
        opened = self._opened.get(request_id)
        if (
            not opened
            or opened.expires <= monotonic()
            or opened.project_id != project_id
            or opened.question_id != question_id
        ):
            raise WorkspaceConflict("原题定位已失效或不匹配，请重新核对目标及已有用量。")
        return opened.task_id, opened.calls

    def cancel(self, key: str):
        self.pending.pop(key, None)
        self._opened.pop(key, None)
        self.advice.pop(key, None)

    def add(self, item: Pending):
        for key in tuple(self.pending):
            if self.pending[key].expires <= monotonic():
                self.pending.pop(key)
        self.pending[item.request_id] = item
        while len(self.pending) > 64:
            self.pending.popitem(last=False)

    def check(self, key: str) -> Pending:
        item = self.pending.get(key)
        if not item or item.expires <= monotonic():
            raise WorkspaceConflict(EXPIRED)
        return item

    def claim(self, key: str, *, send=False) -> Pending:
        item = self.check(key)
        if item.busy or (send and item.choices is not None):
            raise WorkspaceConflict(EXPIRED)
        if send:
            if item.attempt in self.sending:
                raise WorkspaceConflict("同一请求仍在等待结果，未重复发送。")
            self.sending.add(item.attempt)
        item.busy = True
        return item


def _payload(turn: Turn) -> str:
    return _json(turn.model_dump(include={"entry", "message", "focus", "candidates"}))


def _options(targets: dict, refs) -> list[dict]:
    # 本机核对线索只出现在界面选项中，不拼到 Turn 的候选标签。
    fields = ("action", "label", "detail", "local_context")
    return [
        dict(ref=ref, **{k: targets[ref][k] for k in fields if k in targets[ref]}) for ref in refs
    ]


def _reply(item: Pending, **data) -> dict:
    return dict(request_id=item.request_id, message=item.query.message, **data)


async def _sequence(service, conn, item):
    attempts = service.store.tables["advice_request"]
    return await conn.scalar(sa.select(sa.func.count()).where(attempts.c.digest == item.attempt))


async def _read(service: Services, conn, item: Pending, *, initial=False):
    store = service.store
    workspace = await conn.scalar(sa.select(store.tables["library_scope"].c.id))
    if item.query.scope == "dialog":
        # 授权的识别请求不带本机候选。等模型给出条件，再读取适用的记录。
        context = _digest([workspace, lookup.snapshot_day()])
        if item.context and item.context != context:
            raise WorkspaceConflict(CHANGED)
        item.context = context
        if item.intent:
            rows = await lookup.matches(store, conn, item.intent)
        elif item.literal:
            rows = await lookup.local_matches(
                store, conn, item.query.message, exact=item.literal == "exact"
            )
        else:
            rows = []
    else:
        rows = await candidates(store, conn, item.query.scope)
    checksum = _digest([workspace, rows])
    if initial:
        item.checksum = checksum
        # 即便两窗口的临时引用或入口不同，同一句话也要拦住旧授权二次扣费。
        item.attempt = _digest(["assistant", workspace, item.query.message])
        item.sequence = await _sequence(service, conn, item)
    elif item.checksum != checksum:
        raise WorkspaceConflict(CHANGED)
    return item.scope(rows)


def _dialog_result(sessions: Sessions, item: Pending, targets: dict):
    if not targets:
        detail = (
            lookup.no_match(item.intent)
            if item.intent else "本机没有同名记录。理解这句话需要先设置模型。"
        )
        return _reply(item, kind="stop", reason="no_match", detail=detail)
    if len(targets) == 1:
        return sessions.selected(item, next(iter(targets.values())))
    item.choices = tuple(targets)
    return _reply(
        item, kind="clarify", question="你指的是哪一条？", candidates=_options(targets, targets)
    )


def _main_request(item: Pending):
    q = item.query
    return daily.request(q.entry, q.message, history=q.approved_lines())


async def _dialog_preview(sessions: Sessions, service, item: Pending, profile, manager):
    try:
        service.settings.active(item.model_revision)
    except SettingsError:
        item.literal = "partial"
    async with service.store.transaction() as conn:
        if not item.literal and not item.query.history and await lookup.exact_title(
            service.store, conn, item.query.message
        ):
            item.literal = "exact"
        _, targets = await _read(service, conn, item, initial=True)
        if not item.literal:
            item.grant = await desk_autonomy.snapshot(
                service, manager, conn, profile, request_access=item.query.request_access
            )
    if item.literal:
        result = _dialog_result(sessions, item, targets)
        if item.choices:
            sessions.add(item)
        return result
    grant = item.grant
    if (
        item.query.grant_revision is not None and grant.revision != item.query.grant_revision
        or grant.tools and item.query.grant_revision is None and not item.query.request_access
        or item.query.memory_scope != grant.marker
    ):
        raise WorkspaceConflict(desk_autonomy.CHANGED)
    if grant.active:
        plan = desk_autonomy.AuthorizedTask(service, manager, grant, item, sessions).initial
    else:
        plan = _main_request(item)
    chars = len(plan.instruction) + len(_json(plan.payload))
    if chars > MAX_INPUT:
        raise JobInputError("本次内容过长，请减少前文后再发送。")
    item.can_send = True
    sessions.add(item)
    return _reply(
        item, kind="preview", model=profile["model"], endpoint=profile["base_url"],
        revision=item.model_revision, repeated=bool(item.sequence), max_tokens=grant.max_tokens,
        timeout_seconds=limits(profile, grant.task, baseline=grant.max_tokens).total_seconds,
        chars=chars, history_count=len(item.query.history),
        grant_revision=grant.revision, memory_scope=grant.marker, max_calls=grant.max_calls,
        request_access=item.query.request_access, tools=grant.tools, include_jd=grant.include_jd,
        use_pending=grant.use_pending, max_chars=MAX_INPUT,
    )


@router.post("/preview")
async def preview(request: Request, service: Ready, query: Query):
    settings = service.settings.view()
    if query.request_access and settings["agent_mode"] != "ask":
        raise WorkspaceConflict(desk_autonomy.CHANGED)
    profile = settings["profile"]
    item = Pending(query, settings["model_revision"])
    if query.scope == "dialog":
        return await _dialog_preview(
            request.app.state.assistant, service, item, profile, request.app.state.daily_memory
        )
    async with service.store.transaction() as conn:
        turn, targets = await _read(service, conn, item, initial=True)
    size = len(_payload(turn))
    budget = limits(profile, "desk_lookup", baseline=MAX_OUTPUT) if profile else None
    try:
        service.settings.active(item.model_revision)
    except SettingsError:
        notice = "模型设置已变化或缺少凭据，可以在本机直接选择。"
    else:
        if not targets:
            notice = STOP["insufficient_context"]
        elif size > MAX_INPUT:
            notice = "候选过多，未截断或发送。请缩小范围，或在本机直接选择。"
        else:
            item.can_send = True
            notice = (
                f"仅识别一次，发送原话、入口及下列候选标签和临时编号。"
                f"用户数据 {size} 字符，另含固定指令，输出上限 {budget.max_tokens} tokens。"
                f"模型请求最多等待 {budget.total_seconds} 秒，实际耗时、用量与费用不确定。"
                "本次只定位，其他要求尚未执行。本机点选不调用模型。"
            )
            if item.sequence:
                notice = "相同原话曾发起过识别，请先核对用量。再次确认可能另计费。" + notice
    request.app.state.assistant.add(item)
    return _reply(
        item,
        kind="preview",
        candidates=_options(targets, targets),
        model=profile["model"] if profile else "",
        endpoint=profile["base_url"] if profile else "",
        chars=size,
        max_tokens=budget.max_tokens if budget else 0,
        timeout_seconds=budget.total_seconds if budget else 0,
        notice=notice,
        can_send=item.can_send,
    )


@router.post("/cancel")
async def cancel(request: Request, service: Ready, body: Reference):
    request.app.state.assistant.cancel(body.request_id)
    return {"ok": True}


@router.post("/select")
async def choose(request: Request, service: Ready, body: Choose):
    sessions: Sessions = request.app.state.assistant
    item = sessions.claim(body.request_id)
    try:
        async with service.store.transaction() as conn:
            _, targets = await _read(service, conn, item)
        sessions.check(item.request_id)
        if item.model_revision != service.settings.view()["model_revision"]:
            raise WorkspaceConflict(CHANGED)
        if body.ref not in targets or (item.choices is not None and body.ref not in item.choices):
            raise WorkspaceConflict("请从本轮展示的候选中选择。")
        return sessions.selected(item, targets[body.ref])
    finally:
        sessions.pending.pop(item.request_id, None)


async def _reserve(service: Services, sessions: Sessions, item: Pending, *, manager=None):
    # 复核全量候选和先前请求数后在同一短事务中预占。等待模型时不持锁。
    attempts = service.store.tables["advice_request"]
    async with service.store.transaction(write=True) as conn:
        if manager is not None:
            profile = service.settings.view()["profile"]
            if await desk_autonomy.snapshot(
                service, manager, conn, profile, request_access=item.query.request_access
            ) != item.grant:
                raise WorkspaceConflict(desk_autonomy.CHANGED)
        turn, _ = await _read(service, conn, item)
        if await _sequence(service, conn, item) != item.sequence:
            raise WorkspaceConflict("预览后已发起过同一请求，请先核对结果和用量。没有重发。")
        sessions.check(item.request_id)
        service.settings.active(item.model_revision)
        reserved = await conn.execute(
            insert(attempts)
            .values(request_id=item.request_id, digest=item.attempt, created_at=now())
            .on_conflict_do_nothing()
        )
        if not reserved.rowcount:
            raise WorkspaceConflict(EXPIRED)
    return turn


def _failed(item: Pending, exc: Exception):
    # 兼容既有 stop 语义，单独标出结束原因。只回传平台提供的数字，不返回模型残稿。
    if isinstance(exc, ModelError):
        feedback = exc.feedback()
    else:
        feedback = dict(
            model_error="invalid_result",
            detail="没有收到能核实的结果，未执行操作。此次可能计费，未重发。",
        )
        if item.last_usage:
            feedback["usage"] = item.last_usage
    return _reply(item, kind="stop", reason="uncertain", **feedback)


async def _resolve_dialog(service: Services, sessions: Sessions, item: Pending, manager):
    approved = _main_request(item)

    async def infer(instruction: str, payload: dict):
        if item.calls or instruction != approved.instruction or payload != approved.payload:
            raise WorkspaceConflict(CHANGED)
        return await desk_autonomy.metered_step(
            service, sessions, item, instruction, _json(payload)
        )

    async def execute(intent: Intent) -> dict:
        sessions.check(item.request_id)
        return await _execute_dialog_tool(service, sessions, item, intent)

    try:
        await _reserve(service, sessions, item, manager=manager)
        if item.grant.active:
            task = desk_autonomy.AuthorizedTask(service, manager, item.grant, item, sessions)
            result = await task.run(execute, _read)
        else:
            result = await daily.start(
                item.query.entry, item.query.message, infer=infer, execute=execute,
                history=item.query.approved_lines(),
            )
        sessions.check(item.request_id)
        if item.model_revision != service.settings.view()["model_revision"]:
            raise WorkspaceConflict(CHANGED)
        if result["kind"] in ("answer", "collaborate"):
            if not item.grant.active:
                async with service.store.transaction() as conn:
                    await _read(service, conn, item)
            sessions.check(item.request_id)
            return _reply(item, **result)
        return result
    except WorkspaceConflict:
        raise
    except SettingsError:
        raise WorkspaceConflict(CHANGED) from None
    except BudgetExceeded:
        return _reply(
            item, kind="stop", reason="budget",
            detail=f"本次已发起 {item.calls} 次调用，达到授权上限，未追加调用。",
        )
    except (ModelError, ValueError, TimeoutError) as exc:
        sessions.check(item.request_id)
        return _failed(item, exc)


async def _execute_dialog_tool(
    service: Services, sessions: Sessions, item: Pending, decision: Intent
):
    async with service.store.transaction() as conn:
        await _read(service, conn, item)
        if decision.action in ("resume_question", "lookup_resume"):
            item.intent = decision
            _, targets = await _read(service, conn, item, initial=True)
        elif decision.action == "interviews":
            view = item.query.calendar
            previous = sessions.advice.get(view.previous) if view and view.previous else None
            result, advice = await answer(
                service.store, conn, decision, view, previous,
                context=item.context, expires=item.expires,
            )
    sessions.check(item.request_id)
    if item.model_revision != service.settings.view()["model_revision"]:
        raise WorkspaceConflict(CHANGED)
    if item.intent:
        return _dialog_result(sessions, item, targets)
    if decision.action == "interviews":
        if advice:
            sessions.advice[item.request_id] = advice
            while len(sessions.advice) > 64:
                sessions.advice.popitem(last=False)
        return _reply(item, **result)
    if decision.action == "navigate":
        return _reply(item, kind="navigate", section=decision.section)
    if decision.action == "record":
        return _reply(item, kind="record", revision=item.model_revision)
    if decision.action == "clarify":
        return _reply(item, kind="clarify", question=decision.question, candidates=[])
    return _reply(item, kind="stop", reason="out_of_scope", detail="这件事暂时无法代办。")


async def _resolve(service: Services, sessions: Sessions, item: Pending, manager):
    if item.query.scope == "dialog":
        return await _resolve_dialog(service, sessions, item, manager)
    async with service.store.transaction() as conn:
        turn, _ = await _read(service, conn, item)

    async def infer(instruction):
        checked = await _reserve(service, sessions, item)
        return await desk_autonomy.metered_step(
            service, sessions, item, instruction, _payload(checked)
        )

    try:
        decision = await consult(turn, decide=decide, infer=infer if item.can_send else None)
    except WorkspaceConflict:
        raise
    except SettingsError:
        raise WorkspaceConflict(CHANGED) from None
    except (ModelError, ValueError, TimeoutError) as exc:
        sessions.check(item.request_id)
        return _failed(item, exc)
    async with service.store.transaction() as conn:
        _, targets = await _read(service, conn, item)
    sessions.check(item.request_id)
    if item.model_revision != service.settings.view()["model_revision"]:
        raise WorkspaceConflict(CHANGED)
    if isinstance(decision, Stop):
        return _reply(item, kind="stop", reason=decision.reason, detail=STOP[decision.reason])
    refs = (decision.ref,) if isinstance(decision, Select) else decision.refs
    refs = ambiguous_targets(targets, refs)
    if isinstance(decision, Select) and len(refs) == 1:
        return sessions.selected(item, targets[decision.ref])
    if isinstance(decision, Clarify):
        question = decision.question
    elif targets[decision.ref]["action"] == "resume_question":
        question = "同一天讨论过不止一道同名题，你想打开哪一道？"
    else:
        question = "请核对要查的是哪一次投递。"
    item.choices = refs
    return _reply(item, kind="clarify", question=question, candidates=_options(targets, refs))


@router.post("/decide")
async def resolve(request: Request, service: Ready, body: Confirm):
    if not body.consent:
        raise JobInputError("请先核对本次发送的资料和用量，或直接在本机点选。")
    sessions: Sessions = request.app.state.assistant
    item = sessions.claim(body.request_id, send=True)
    try:
        return await _resolve(service, sessions, item, request.app.state.daily_memory)
    finally:
        sessions.sending.discard(item.attempt)
        item.busy = False
        if item.choices is None:
            sessions.pending.pop(item.request_id, None)
