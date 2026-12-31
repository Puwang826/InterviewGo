"""仅在本进程内保留用户按题授权的自动整理。用量、进度和归纳沿用本题回执。"""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

import sqlalchemy as sa
from fastapi import APIRouter, Request
from pydantic import Field, StrictBool

from app.agent.assistant.memory.batch import due
from app.api import Input, Ready
from app.models.chat import ModelError
from app.workspace.store import JobInputError, WorkspaceConflict

from .experience_scope import Grant
from .learning import Learning, LearningTask, learning_scope
from .learning_store import read_state
from .records import Records, find_question
from .scope import Key, Revision, digest
from .specialists import MAX_TOKENS

router = APIRouter(prefix="/{key}/learning/automatic/{question_id}")
POLL_SECONDS = 30


class Stop(Input):
    token: Key


class Enable(Stop):
    revision: Revision
    minutes: int = Field(ge=30, le=240, strict=True)
    max_calls: int = Field(ge=1, le=12, strict=True)
    confirm: StrictBool


def _token():
    return uuid4().hex


@dataclass
class Permission:
    project: str
    question: str
    model: int
    token: str = field(default_factory=_token)
    enabled: bool = False
    expires: float = 0
    expires_at: str | None = None
    max_calls: int = 0
    used: int = 0
    operation_id: str | None = None
    message: str = ""
    task: LearningTask | None = None
    started_at: str = ""

    def stop(self, message):
        if not self.enabled:
            return
        self.enabled = False
        self.token = _token()
        self.message = message
        if self.task:
            if self.task.grant.committing:
                self.message += "本次已进入保存，请查看记录。"
            else:
                self.task.grant.revoked = True
                self.message += "已发请求仍可能计费，请核对用量。"

    def check(self, profile):
        if self.model != profile["revision"]:
            self.stop("模型配置已变化，已关闭自动整理。")
            self.model = profile["revision"]
            self.token = _token()
        if self.enabled and monotonic() >= self.expires:
            self.stop("授权已到期，已关闭自动整理。")

    def view(self, profile):
        self.check(profile)
        return dict(
            enabled=self.enabled,
            running=self.task.action.mode if self.task else None,
            token=self.token,
            host=urlsplit(profile["base_url"]).netloc,
            model=profile["model"],
            max_tokens=MAX_TOKENS,
            max_calls=self.max_calls,
            used=self.used + (len(self.task.stages) if self.task else 0),
            expires_at=self.expires_at,
            message=self.message,
            operation_id=(
                self.task.grant.operation if self.task and self.task.reserved else self.operation_id
            ),
        )


class AutomaticLearning:
    def __init__(self, service, sessions):
        self.service = service
        self.sessions = sessions
        self.permissions: dict[tuple[str, str], Permission] = {}
        self.wake = asyncio.Event()
        self.closed = False

    def profile(self):
        return self.service.settings.view()["profile"] or dict(revision=0, base_url="", model="")

    def revoke_all(self):
        # 切档时连未提交的旧表单令牌也作废。已发送的操作仍保留用量回执。
        for permit in self.permissions.values():
            if permit.enabled:
                permit.stop("助手权限已变化，本题自动整理已关闭。")
            else:
                permit.token = _token()
        self.wake.set()

    def match(self, key, question_id, token):
        permit = self.permissions.get((key, question_id))
        if permit:
            permit.check(self.profile())
        if not permit or permit.token != token or self.closed:
            raise WorkspaceConflict("本题授权已变化，请刷新并重新核对。")
        return permit

    async def run(self):
        while not self.closed:
            # 没有授权时不读任何项目，直至用户主动开启。
            active = any(p.enabled for p in self.permissions.values())
            try:
                await asyncio.wait_for(self.wake.wait(), POLL_SECONDS if active else None)
            except TimeoutError:
                pass
            self.wake.clear()
            for permit in list(self.permissions.values()):
                if not permit.enabled:
                    continue
                try:
                    await self.step(permit)
                except ModelError as exc:
                    permit.stop("本次自动整理未完成，已停止。" + exc.public_message)
                except Exception:
                    # 不把模型或个人正文写入消息。无论是否收到响应，不自动重试。
                    permit.stop("本次自动整理未完成，已停止。请核对记录和用量。")

    async def step(self, permit: Permission):
        key, question = permit.project, permit.question
        permit.check(self.profile())
        if not permit.enabled or permit.task or key in self.sessions.busy:
            return
        store = self.service.store
        async with store.transaction() as conn:
            repo = Records(store, conn)
            project = await repo.read(key)
            state = await read_state(repo, project, question)
            latest = max((s.at for s in state.pending), default=datetime.now(UTC))
            mode = due(
                pending_count=len(state.pending),
                pending_chars=sum(len(s.text) for s in state.pending),
                idle_seconds=max(0, (datetime.now(UTC) - latest).total_seconds()),
                changed_count=len(state.changed),
            )
            if not mode:
                return
            # 授权后若前台同题请求结果未知，不能由后台替用户重新尝试。
            r = repo.receipt.c
            unknown = await conn.scalar(
                sa.select(r.id).where(
                    r.project_id == key,
                    r.question_id == question,
                    r.created_at >= permit.started_at,
                    r.finished.is_(False),
                )
            )
            sequence = await repo.sequence(key)
        permit.check(self.profile())
        if not permit.enabled or permit.task or key in self.sessions.busy:
            return
        if unknown:
            permit.stop("本题有未完成的请求，已停止自动整理。请核对记录和用量。")
            return
        if permit.used >= permit.max_calls:
            permit.stop("已达到调用上限，自动整理已关闭。")
            return
        item = Learning(revision=project["revision"], question_id=question, mode=mode)
        grant = Grant(
            key,
            permit.model,
            sequence,
            purpose=mode,
            expires=permit.expires,
            prior_calls=permit.used,
            task=digest("automatic", permit.token),
        )
        grant.checksum = learning_scope(state, item, grant).checksum
        # 预占和关闭撤销窗口沿用前台任务。后台授权不注册到前台确认令牌表。
        task = permit.task = LearningTask(self.service, item, grant)
        self.sessions.busy.add(key)
        try:
            result = await task.execute(digest("automatic", grant.operation, grant.checksum))
        finally:
            self.sessions.busy.discard(key)
            permit.used += len(task.stages)
            if task.reserved:
                permit.operation_id = grant.operation
            permit.task = None
        if permit.enabled:
            permit.message = result["learning_result"]["message"]
            if permit.used >= permit.max_calls:
                permit.stop(permit.message + "已达到调用上限，自动整理已关闭。")
            else:
                # 只在已成功提交的进度上再次判定，归纳不复用上一笔的授权或回执。
                self.wake.set()


@asynccontextmanager
async def worker(service, sessions):
    manager = AutomaticLearning(service, sessions)
    background = asyncio.create_task(manager.run())
    try:
        yield manager
    finally:
        manager.closed = True
        for permit in manager.permissions.values():
            permit.stop("服务已停止。")
        manager.wake.set()
        await background


@router.get("")
async def status(key: str, question_id: str, request: Request, service: Ready):
    manager = request.app.state.automatic_learning
    if (key, question_id) not in manager.permissions:
        async with service.store.transaction() as conn:
            q = Records(service.store, conn).q.c
            if not await conn.scalar(
                sa.select(q.id).where(q.project_id == key, q.id == question_id)
            ):
                raise JobInputError("请从当前项目选择一道题。")
        manager.permissions.setdefault(
            (key, question_id), Permission(key, question_id, manager.profile()["revision"])
        )
    return manager.permissions[key, question_id].view(manager.profile())


@router.post("")
async def enable(key: str, question_id: str, item: Enable, request: Request, service: Ready):
    if not item.confirm:
        raise JobInputError("请核对本题自动整理的范围、时限及调用上限。")
    manager = request.app.state.automatic_learning
    # 先取与权限切换同一把锁。仅在核对和授权时持有，后台请求不占用。
    async with service.settings._lock:
        if service.settings.agent_mode not in {"auto", "custom"}:
            raise WorkspaceConflict("当前助手权限未开放自动整理，可手动整理本题。")
        async with service.store.transaction() as conn:
            project = await Records(service.store, conn).read(key, item.revision)
            find_question(project, question_id)
        previous = manager.match(key, question_id, item.token)
        if previous.enabled or previous.task:
            raise WorkspaceConflict("本题已有自动整理授权或请求尚未结束，请先核对。")
        manager.sessions.available(key)
        service.settings.active(previous.model)
        now = datetime.now(UTC)
        permit = Permission(
            key,
            question_id,
            previous.model,
            enabled=True,
            expires=monotonic() + item.minutes * 60,
            expires_at=(now + timedelta(minutes=item.minutes)).isoformat(),
            max_calls=item.max_calls,
            started_at=now.isoformat(timespec="microseconds"),
        )
        manager.permissions[key, question_id] = permit
        manager.wake.set()
        return permit.view(manager.profile())


@router.post("/stop")
async def stop(key: str, question_id: str, item: Stop, request: Request, service: Ready):
    manager = request.app.state.automatic_learning
    permit = manager.match(key, question_id, item.token)
    permit.stop("本题自动整理已关闭。")
    return permit.view(manager.profile())
