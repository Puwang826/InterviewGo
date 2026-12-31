"""D1 单笔已投录入。模型只拆出原文中的字段，流程决定能否记账。"""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from typing import TypedDict

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from langsmith import tracing_context
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, Column, Integer, MetaData, String, Table, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.workspace import Workspace, WorkspaceConflict, WorkspaceMissing
from app.workspace.store import JobInputError, ReviewRequired
from app.workspace.store import name_key as _key

Extract = Callable[[str], Awaitable[dict]]
_messages = {
    "running": "正在核对这笔投递。",
    "waiting": "你投递的是哪个岗位？请选一个确认。",
    "completed": "这笔投递已记录。",
    "needs_input": "还不能确定一笔已投的申请。请说明公司、岗位和投递结果，或手动录入。",
    "conflict": "岗位信息已变化，这次未保存。请刷新清单后重新核对。",
    "cancelled": "已取消，这次没有记录投递。",
    "failed": "处理未完成，模型请求可能已经消耗额度。没有自动重试，请先核对清单。",
}

# 先登记再发送。原话只在本次调用的内存中，重开后不能重新发起推理。
_requests = Table(
    "intake_requests",
    MetaData(),
    Column("seq", Integer, primary_key=True),
    Column("task_id", String, nullable=False, unique=True),
    Column("fingerprint", String, nullable=False),
    Column("status", String, nullable=False),
    Column("proposal", JSON),
    Column("public_message", String),
)


class IntakeConflict(Exception):
    """任务与本次请求不匹配，需重新核对。"""


@dataclass(frozen=True)
class _Input:
    text: str = ""
    extract: Extract | None = None
    manual: dict | None = None


class _State(TypedDict):
    task_id: str
    status: str
    job_id: str | None


class _Fields(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    company: str | None = Field(max_length=120)
    title: str | None = Field(max_length=120)
    applied_on: str | None
    submitted: bool


def _validate(text: str, raw: dict) -> _Fields | None:
    """拒绝不确定的陈述，以及模型自行添加的名称、日期和动作。"""
    fields = _Fields.model_validate(raw)
    source = _key(text).replace(" ", "")
    if not fields.submitted or not fields.company:
        return None
    if re.search(
        r"[?吗]|了么|过么|是否|能否|是不是|有没有|尚未|未投|未曾|没|不[要是会想能确定清知]|"
        r"别投|待投|失败|草稿|撤回|取消|投了吧|可能|大概|好像|忘了|记不清|"
        r"假如|如果|假设|要是|准备|计划|打算|想投|帮我投|替我投|朋友投|同学投|"
        r"haven't|didn't|not(?:yet)?(?:applied|submitted)|neverapplied|unsubmitted",
        source,
    ):
        return None
    # 公司、岗位要各自能在原文中定位，不接受模型用公司名补出一个岗位名。
    evidence = source
    for value in (fields.company, fields.title):
        if value is None:
            continue
        part = _key(value).replace(" ", "")
        if not part or part not in evidence:
            return None
        evidence = evidence.replace(part, " ", 1)
    if not re.search(
        r"已(?:经)?(?:成功)?投|刚(?:刚)?投|投(?:递)?(?:成功|了|完|过|给了)|"
        r"申请了|已(?:经)?申请|提交(?:成功|了)|已(?:经)?提交|完成(?:了)?网申|"
        r"递了简历|applied|submitted",
        evidence,
    ):
        return None
    if fields.applied_on is not None:
        day = fields.applied_on
        if day not in source or date.fromisoformat(day).isoformat() != day:
            return None
    return fields


def _operation(task_id: str) -> str:
    return f"intake:{task_id}"


def _new_job(proposal: dict) -> dict | None:
    # 老版本只保存了选岗候选，没有本次另记的完整提议。
    if not (proposal.get("review") and proposal["company"] and proposal["title"]):
        return None
    return {k: proposal[k] for k in ("company", "title", "applied_on", "url")}


def _config(task_id: str) -> dict:
    return {"configurable": {"thread_id": _operation(task_id)}}


def _choose(_: _State) -> dict:
    # 本节点恢复时会从头运行。选择范围由服务端的提议快照限定。
    return {"job_id": interrupt({"kind": "choose_job"})}


class Intake:
    def __init__(self, store: Workspace, saver: AsyncSqliteSaver, engine: AsyncEngine):
        self.store = store
        self._engine = engine
        self._lock = asyncio.Lock()
        graph = StateGraph(_State, context_schema=_Input)
        graph.add_node("extract", self._extract)
        graph.add_node("choose", _choose)
        graph.add_node("commit", self._commit)
        graph.add_edge(START, "extract")
        graph.add_conditional_edges(
            "extract",
            lambda state: state["status"],
            {"waiting": "choose", "running": "commit", "needs_input": END, "failed": END},
        )
        graph.add_edge("choose", "commit")
        graph.add_edge("commit", END)
        self.graph = graph.compile(checkpointer=saver)

    async def initialize(self) -> None:
        async with self._engine.begin() as conn:
            await conn.run_sync(_requests.metadata.create_all)
        # 重启只读回执和检查点。没有回执不自动提交，也不重新执行模型节点。
        task = await self._get()
        if task and task["status"] in ("running", "waiting"):
            await self._settle(task["task_id"])

    async def _get(self, task_id: str | None = None) -> dict | None:
        query = select(_requests).order_by(_requests.c.seq.desc()).limit(1)
        if task_id is not None:
            query = query.where(_requests.c.task_id == task_id)
        async with self._engine.connect() as conn:
            row = (await conn.execute(query)).mappings().first()
            return dict(row) if row else None

    async def _save(self, task_id: str, **changes) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                _requests.update().where(_requests.c.task_id == task_id).values(**changes)
            )

    async def _extract(self, state: _State, runtime: Runtime[_Input]) -> dict:
        task_id = state["task_id"]
        if runtime.context.manual is not None:
            # 手工录入已在写事务中发现冲突，只复用选岗与提交，不再请求模型。
            await self._save(task_id, proposal=runtime.context.manual)
            return {"status": "waiting"}
        try:
            raw = await runtime.context.extract(runtime.context.text)
        except Exception as exc:
            # 不向检查点抛出供应商异常，不读取异常参数或响应正文。
            public = getattr(type(exc), "public_message", None)
            if isinstance(exc, RuntimeError) and isinstance(public, str):
                await self._save(task_id, public_message=public)
            return {"status": "failed"}
        try:
            fields = _validate(runtime.context.text, raw)
        except (ValueError, TypeError):
            fields = None
        if not fields:
            return {"status": "needs_input"}

        try:
            async with self.store.transaction() as conn:
                proposal = await self.store.proposal(
                    conn, fields.company, fields.title, fields.applied_on
                )
        except JobInputError:
            return {"status": "needs_input"}
        candidates = proposal["choices"]
        if not candidates and not fields.title:
            return {"status": "needs_input"}
        await self._save(task_id, proposal=proposal)
        if proposal["review"]:
            return {"status": "waiting"}
        return {"job_id": candidates[0]["id"] if candidates else None}

    async def _commit(self, state: _State) -> dict:
        task_id = state["task_id"]
        proposal = (await self._get(task_id))["proposal"]
        selected = next((j for j in proposal["choices"] if j["id"] == state["job_id"]), None)
        separate = state["job_id"] == "new" and _new_job(proposal) is not None
        if (
            not selected
            and not separate
            and (state["job_id"] or proposal["choices"] or not proposal["title"])
        ):
            return {"status": "conflict"}
        day = proposal["applied_on"]
        if selected and selected.get("submitted"):
            day = selected["applied_on"]
        try:
            await self.store.submit(
                _operation(task_id),
                selected["company"] if selected else proposal["company"],
                selected["title"] if selected else proposal["title"],
                day,
                job_id=selected["id"] if selected else None,
                expected_revision=selected["revision"] if selected else None,
                new_batch=proposal["choices"] if separate else None,
                batch_url=proposal.get("url") if not selected else None,
                resume_id=proposal.get("resume_id"),
            )
        except (WorkspaceConflict, WorkspaceMissing) as exc:
            if proposal.get("resume_id") and isinstance(exc, WorkspaceConflict):
                await self._save(task_id, public_message=str(exc))
            return {"status": "conflict"}
        except Exception:
            # 写入可能已完成，随后由 _settle 读业务回执决定结果。
            return {"status": "failed"}
        return {"status": "completed"}

    async def _settle(self, task_id: str) -> dict:
        completed_new = False
        if await self.store.receipt(_operation(task_id)):
            status = "completed"
            completed_new = (await self.graph.aget_state(_config(task_id))).values.get(
                "job_id"
            ) == "new"
        else:
            snapshot = await self.graph.aget_state(_config(task_id))
            status = snapshot.values.get("status")
            waiting = status == "waiting" and (
                (snapshot.next == ("choose",) and snapshot.interrupts)
                or (snapshot.next == ("commit",) and snapshot.values.get("job_id"))
            )
            if not waiting and status not in ("needs_input", "conflict"):
                status = "failed"
        # 核对结束后不再保留候选列表或模型提议，已投信息从业务回执读取。
        if status == "waiting":
            await self._save(task_id, status=status)
        else:
            await self._save(
                task_id, status=status, proposal={"new": True} if completed_new else None
            )
        return await self._view(await self._get(task_id))

    async def _view(self, task: dict) -> dict:
        task_id, status = task["task_id"], task["status"]
        job = await self.store.receipt(_operation(task_id)) if status == "completed" else None
        offer = _new_job(task["proposal"]) if status == "waiting" else None
        return {
            "id": task_id,
            "status": status,
            "message": task["public_message"]
            or ("找到可能是同一笔投递的记录，请核对。" if offer else _messages[status]),
            "choices": task["proposal"]["choices"] if status == "waiting" else [],
            "new_job": offer,
            **(
                {"resume_id": task["proposal"]["resume_id"]}
                if status == "waiting" and task["proposal"].get("resume_id")
                else {}
            ),
            "job": job,
        }

    async def current(self) -> dict | None:
        task = await self._get()
        return await self._view(task) if task else None

    async def _run(self, task_id: str, request, context: _Input | None = None) -> dict:
        try:
            with tracing_context(enabled=False):
                await self.graph.ainvoke(
                    request, _config(task_id), context=context, durability="sync"
                )
        finally:
            result = await self._settle(task_id)
        return result

    async def start(self, task_id: str, text: str, extract: Extract) -> dict:
        digest = sha256(text.encode()).hexdigest()
        async with self._lock:
            existing = await self._get(task_id)
            if existing:
                if digest != existing["fingerprint"]:
                    raise IntakeConflict("这次请求的文字已变化，请重新发起。")
                return await self._view(existing)
            return await self._begin(task_id, digest, _Input(text, extract))

    async def manual(
        self,
        task_id: str,
        company: str,
        title: str,
        applied_on: str | None,
        *,
        resume_id: str | None = None,
    ) -> None:
        fields = ["manual", company, title, applied_on]
        if resume_id is not None:
            fields.append(resume_id)
        digest = sha256(json.dumps(fields).encode()).hexdigest()
        async with self._lock:
            existing = await self._get(task_id)
            if existing:
                if existing["fingerprint"] != digest:
                    raise IntakeConflict("这次请求的内容已变化，请重新发起。")
                return
            try:
                await self.store.submit(
                    f"manual:{task_id}", company, title, applied_on, resume_id=resume_id
                )
            except ReviewRequired as exc:
                await self._begin(task_id, digest, _Input(manual=exc.proposal))

    async def _begin(self, task_id: str, digest: str, context: _Input) -> dict:
        active = await self._get()
        if active and active["status"] in ("waiting", "running"):
            raise IntakeConflict("请先完成或取消当前的投递核对。")
        async with self._engine.begin() as conn:
            await conn.execute(
                _requests.insert().values(task_id=task_id, fingerprint=digest, status="running")
            )
        state = _State(task_id=task_id, status="running", job_id=None)
        return await self._run(task_id, state, context)

    async def choose(self, task_id: str, job_id: str) -> dict:
        async with self._lock:
            task = await self._get(task_id)
            if task and task["status"] == "completed":
                view = await self._view(task)
                if (view["job"] and view["job"]["id"] == job_id) or (
                    job_id == "new" and task["proposal"] == {"new": True}
                ):
                    return view
            if not task or task["status"] != "waiting":
                raise IntakeConflict("该任务已处理或已失效，请刷新。")
            if job_id == "new":
                if not _new_job(task["proposal"]):
                    raise IntakeConflict("请先明确公司和岗位，再核对是否属于新批次。")
            elif not any(j["id"] == job_id for j in task["proposal"]["choices"]):
                raise IntakeConflict("请选择此次核对中的候选岗位。")
            snapshot = await self.graph.aget_state(_config(task_id))
            if snapshot.next == ("choose",) and snapshot.interrupts:
                request = Command(resume=job_id)
            elif snapshot.next == ("commit",) and snapshot.values["job_id"] == job_id:
                request = None  # 已选但提交中断，无回执时须用户再次确认原选择。
            else:
                raise IntakeConflict("核对进度已变，请刷新后确认原选择或取消。")
            return await self._run(task_id, request)

    async def cancel(self, task_id: str) -> dict:
        async with self._lock:
            task = await self._get(task_id)
            if not task or task["status"] not in ("waiting", "cancelled"):
                raise IntakeConflict("该任务已处理或已失效，请刷新。")
            await self._save(task_id, status="cancelled", proposal=None)
            return await self._view(await self._get(task_id))
