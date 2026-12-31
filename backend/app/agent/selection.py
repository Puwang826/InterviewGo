"""D0 仅用固定意图替身，验证真实 interrupt、resume 及跨库断点恢复。"""

import asyncio
from typing import Literal, TypedDict
from uuid import uuid4

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langsmith import tracing_context

from app.modules.jobs.store import ConflictError, JobStore

Status = Literal["waiting", "completed", "conflict"]


class Selection(TypedDict):
    id: str
    status: Status
    job_id: str | None


class GraphState(Selection):
    revisions: dict[str, int]


def choose_job(state: GraphState) -> dict:
    # 恢复时节点从头执行。这里不能改库，也不能有任何付费推理。
    choice = interrupt({"question": "星舟的哪个岗位已投递？", "choices": list(state["revisions"])})
    return {"job_id": choice}


def build_graph(store: JobStore, saver: AsyncSqliteSaver):
    async def resolve_demo_intent(_: GraphState) -> dict:
        # 固定输入「星舟已经投了」，两条候选全属同一公司。
        jobs = await store.list_jobs()
        return {"revisions": {job["id"]: job["revision"] for job in jobs}}

    async def commit(state: GraphState) -> dict:
        job_id = state["job_id"]
        if not job_id or job_id not in state["revisions"]:
            raise ValueError("选择的岗位不在候选范围内。")
        try:
            # 一个 D0 任务只有一次业务写入，任务 ID 同时是稳定操作编号。
            await store.confirm(state["id"], job_id, state["revisions"][job_id])
        except ConflictError:
            return {"status": "conflict"}
        return {"status": "completed"}

    graph = StateGraph(GraphState)
    graph.add_node("resolve", resolve_demo_intent)
    graph.add_node("choose", choose_job)
    graph.add_node("commit", commit)
    graph.add_edge(START, "resolve")
    graph.add_edge("resolve", "choose")
    graph.add_edge("choose", "commit")
    graph.add_edge("commit", END)
    return graph.compile(checkpointer=saver)


def config_for(task_id: str) -> dict:
    return {"configurable": {"thread_id": task_id}}


class SelectionFlow:
    def __init__(self, store: JobStore, saver: AsyncSqliteSaver) -> None:
        self.store = store
        self.graph = build_graph(store, saver)
        self._lock = asyncio.Lock()

    async def _snapshot(self, task_id: str):
        snapshot = await self.graph.aget_state(config_for(task_id))
        if snapshot.values.get("id") != task_id:
            raise ConflictError("选岗检查点缺失，请核对数据目录。")
        return snapshot

    async def recover(self) -> None:
        """只允许完成有明确本地回执的提交，普通等待状态永远不自动选岗。"""
        async with self._lock:
            task_id = await self.store.current_task()
            if not task_id:
                return
            snapshot = await self._snapshot(task_id)
            receipt = await self.store.receipt(task_id)
            if snapshot.next == ("commit",) and receipt:
                if snapshot.values["job_id"] != receipt["job_id"]:
                    raise ConflictError("回执与选岗结果不一致，已停止恢复。")
                # 仅重入幂等的 commit。业务库读取原回执，图补上完成检查点。
                with tracing_context(enabled=False):
                    await self.graph.ainvoke(None, config_for(task_id), durability="sync")

    async def read(self) -> Selection | None:
        async with self._lock:
            task_id = await self.store.current_task()
            if not task_id:
                return None
            values = (await self._snapshot(task_id)).values
            return Selection(id=task_id, status=values["status"], job_id=values["job_id"])

    async def start(self) -> None:
        async with self._lock:
            current = await self.store.current_task()
            if current and (await self._snapshot(current)).values["status"] == "waiting":
                return
            task_id = uuid4().hex
            state = GraphState(id=task_id, status="waiting", job_id=None, revisions={})
            with tracing_context(enabled=False):
                await self.graph.ainvoke(state, config_for(task_id), durability="sync")
            await self.store.remember_task(task_id)

    async def resume(self, task_id: str, job_id: str) -> None:
        async with self._lock:
            if await self.store.current_task() != task_id:
                raise ConflictError("这项任务已经失效，请刷新。")
            snapshot = await self._snapshot(task_id)
            state = snapshot.values
            if job_id not in state["revisions"]:
                raise ValueError("请选择当前任务的候选岗位。")
            if state["status"] == "completed" and state["job_id"] == job_id:
                return
            if state["status"] != "waiting" or state["job_id"] not in (None, job_id):
                raise ConflictError("这项任务已处理或内容已变更，请刷新。")
            if snapshot.next == ("choose",):
                request = Command(resume=job_id)
            elif snapshot.next == ("commit",) and state["job_id"] == job_id:
                request = None  # 已选择但上次在提交时中断。用户再次确认同一项。
            else:
                raise ConflictError("任务状态需核对，未提交。")
            with tracing_context(enabled=False):
                result = await self.graph.ainvoke(request, config_for(task_id), durability="sync")
            if result["status"] == "conflict":
                raise ConflictError("选岗期间岗位已更新，未记录投递。请重新发起核对。")
