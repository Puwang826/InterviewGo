"""后台原话整理。授权可跨重启，前台及本题额度均不在此复用。"""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy.dialects.sqlite import insert

from app.agent.assistant.memory.batch import daily_due, organize
from app.agent.assistant.memory.deep import reflect
from app.models.catalog import SettingsError
from app.models.chat import BadOutput, ModelError
from app.workspace.store import WorkspaceConflict, now

from .context import MAX_CHARS, MAX_TOKENS, encode, lookup, request, wire
from .storage import PRIORITIES, Records

STALE = "授权、资料或模型已变化，请重新核对。"
UNKNOWN = "上次整理未能核实结果，已停止。请核对平台用量，未自动重发。"


def today():
    return date.today().isoformat()


class Manager:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.wake = asyncio.Event()
        self.closed = False
        self.running = None
        self._step_lock = asyncio.Lock()
        self.enabled = False

    @asynccontextmanager
    async def records(self, conn=None, *, write=False):
        if conn is not None:
            yield Records(self.store, conn)
        else:
            async with self.store.transaction(write=write) as cx:
                yield Records(self.store, cx)

    async def initialize(self):
        async with self.records(write=True) as repo:
            await repo.conn.execute(
                insert(repo.grant)
                .values(
                    id=1,
                    revision=0,
                    version=0,
                    enabled=False,
                    model_revision=0,
                    scope="",
                    max_calls=2,
                    message="",
                )
                .on_conflict_do_nothing()
            )
            g = await repo.permission()
            # 失去进程内结果后无法断言平台是否已扣费，不自动补跑。
            result = await repo.conn.execute(
                repo.call.update().where(repo.call.c.status == "pending").values(status="unknown")
            )
            if result.rowcount and g.enabled:
                await self._stop(repo, UNKNOWN)
            else:
                self.enabled = (await self._current(repo)).enabled

    @staticmethod
    async def _reset_scope(repo, message, *, auto_revision=None):
        # 切档只结束旧队列，不删原话、摘录和按日计量。重新放行只接新发言。
        g = repo.grant.c
        auto = auto_revision is not None
        options = (
            dict(model_revision=auto_revision, max_calls=2, reserve_last=False) if auto else {}
        )
        await repo.conn.execute(
            repo.grant.update().values(
                enabled=auto,
                scope=uuid4().hex if auto else "",
                revision=g.revision + 1,
                version=g.version + 1,
                message=message,
                **options,
            )
        )
        await repo.conn.execute(
            repo.source.update().where(repo.source.c.pending).values(pending=False)
        )

    async def _stop(self, repo, message):
        await self._reset_scope(repo, message)
        self.enabled = False

    async def apply_mode(self, conn, mode, model_revision):
        """与书桌授权共用写事务。提交前不改进程内调度状态。"""
        if mode == "auto":
            profile = self.service.settings.view()["profile"]
            if not profile or profile["revision"] + 1 != model_revision:
                raise WorkspaceConflict(STALE)
        elif mode not in {"ask", "local"}:
            raise WorkspaceConflict(STALE)
        await self._reset_scope(
            Records(self.store, conn),
            "已发出的请求仍可能计费。" if self.running else "",
            auto_revision=model_revision if mode == "auto" else None,
        )

    def mode_committed(self, mode):
        self.enabled = mode == "auto"
        self.wake.set()

    def matches(self, g):
        if self.closed or not g.enabled:
            return False
        try:
            self.service.settings.active(g.model_revision)
            return True
        except SettingsError:
            return False

    async def _current(self, repo):
        g = await repo.permission()
        if (
            g.enabled
            and not self.closed
            and not self.service.settings.changing_permissions
            and not self.matches(g)
        ):
            await self._stop(repo, "模型设置或凭据已变化，日常整理已关闭。")
            g = await repo.permission()
        return g

    async def marker(self, model_revision, conn=None):
        async with self.records(conn) as repo:
            g = await repo.permission()
            return g.scope if g.model_revision == model_revision and self.matches(g) else None

    async def version(self, conn=None):
        async with self.records(conn) as repo:
            return (await repo.permission()).version

    async def enqueue(
        self, marker, request_id, message, *, urgent=False, priority="normal", conn=None, check=None
    ):
        """传入本轮事务时，由调用者在提交成功后再唤醒后台。"""
        if not marker or self.closed or priority not in PRIORITIES:
            return False
        if urgent:
            priority = "urgent"
        async with self.records(conn, write=True) as repo:
            g = await self._current(repo)
            if not g.enabled or marker != g.scope:
                return False
            result = await repo.conn.execute(
                insert(repo.source)
                .values(
                    id=str(request_id),
                    revision=1,
                    scope=g.scope,
                    text=message,
                    at=now(),
                    pending=True,
                    urgent=priority == "urgent",
                    priority=priority,
                )
                .on_conflict_do_nothing()
            )
            if not result.rowcount:
                return False
            await repo.change_version()
            if check:
                check()
        if conn is None:
            self.wake.set()
        return True

    async def recall(self, query, *, conn=None, use_pending=False, window=None):
        # 调用者另行检查前台读取授权，暂停整理不删除已有记忆。
        from app.intake_review import include_confirmed

        async with self.records(conn) as repo:
            state = await repo.read()
            confirmed = await include_confirmed(self.store, repo.conn, state)
            return lookup(
                state,
                query,
                use_pending=use_pending,
                window=window,
                confirmed=confirmed,
                allow_corrections=self.service.settings.legacy_corrections,
            )

    async def status(self):
        async with self.records(write=True) as repo:
            g = await self._current(repo)
            day = today()
            used = await repo.used(day)
            state = await repo.read()
            priority, changed, reflect = None, 0, False
            if g.enabled:
                _, _, _, priority, changed, reflect = await repo.counts(g.scope)
            profile = self.service.settings.view()["profile"] or {}
            message = g.message
            if g.enabled and used >= g.max_calls and not self.running:
                message = "今日常规次数已用完，明天恢复。"
            return dict(
                enabled=g.enabled,
                revision=g.revision,
                version=g.version,
                day=day,
                model_revision=profile.get("revision", 0),
                model=profile.get("model", ""),
                host=urlsplit(profile.get("base_url", "")).netloc,
                max_calls=g.max_calls,
                reserve_last=g.reserve_last,
                max_tokens=MAX_TOKENS,
                used=used,
                extra_used=await repo.extras(day),
                running=self.running,
                priority=priority if state.pending else None,
                reflect=reflect,
                pending=len(state.pending),
                changed=changed,
                message=message,
                **state.view(),
            )

    async def configure(self, item):
        from app.permissions import customize

        async with customize(self.service, enabled=item.enabled) as conn:
            repo = Records(self.store, conn)
            g = await repo.permission()
            if g.revision != item.revision:
                raise WorkspaceConflict(STALE)
            if item.enabled:
                if self.running or g.enabled and g.model_revision != item.model_revision:
                    raise WorkspaceConflict(STALE)
                self.service.settings.active(item.model_revision)
                await repo.conn.execute(
                    repo.grant.update().values(
                        revision=g.revision + 1,
                        version=g.version + 1,
                        enabled=True,
                        scope=g.scope if g.enabled else uuid4().hex,
                        model_revision=item.model_revision,
                        max_calls=item.max_calls,
                        reserve_last=item.reserve_last,
                        message="",
                    )
                )
            else:
                await self._reset_scope(
                    repo, "已关闭整理。已发出的请求仍可能计费。" if self.running else ""
                )
        self.enabled = item.enabled
        self.wake.set()

    async def change(self, item):
        async with self.records(write=True) as repo:
            await repo.edit(await self._current(repo), item)
        self.wake.set()

    async def _reserve(self, operation, manual):
        async with self.records(write=True) as repo:
            g = await self._current(repo)
            day = today()
            remaining = g.max_calls - await repo.used(day)
            extra = manual is not None and manual.extra
            manual_id = manual.request_id.hex if manual else None
            if manual:
                if (
                    self.closed
                    or not g.enabled
                    or day != manual.day
                    or g.model_revision != manual.model_revision
                    or g.revision != manual.revision
                    or g.version != manual.version
                    or extra != (remaining <= 0)
                ):
                    raise WorkspaceConflict(STALE)
                if await repo.conn.scalar(
                    repo.call.select().where(repo.call.c.manual_id == manual_id)
                ):
                    raise WorkspaceConflict("这次整理已处理，未重复调用。")
            if self.closed or not g.enabled or (remaining <= 0 and not extra):
                return
            count, chars, latest, priority, changed, reflect = await repo.counts(g.scope)
            idle = (
                (datetime.now(UTC) - datetime.fromisoformat(latest)).total_seconds() if count else 0
            )
            mode = daily_due(
                pending_count=count,
                pending_chars=chars or 0,
                idle_seconds=max(0, idle),
                priority=priority,
                changed_count=changed,
                reflect=reflect,
                manual=manual is not None,
                remaining=1 if extra else remaining,
                daily_limit=g.max_calls,
                reserve_last=g.reserve_last,
            )
            if not mode:
                return
            state = await repo.read(g.scope)
            req = request(state, mode, operation)
            # 固定本批的原话及版本。等待模型期间追加的发言交给下一批。
            instruction, text, pieces = wire(req)
            page = frozenset(p.span.key for p in pieces if p.kind is None)
            if len(instruction) + len(text) > MAX_CHARS:
                raise ValueError("整理范围超限。")
            if not self.matches(g) or day != today():
                raise WorkspaceConflict(STALE)
            await repo.conn.execute(
                repo.call.insert().values(
                    id=operation,
                    scope=g.scope,
                    day=day,
                    mode=mode,
                    created_at=now(),
                    status="pending",
                    extra=extra,
                    manual_id=manual_id,
                    model_revision=g.model_revision,
                    refs=[p.span.model_dump() for p in pieces],
                )
            )
            self.running = mode
            return g, req, instruction, text, day, page

    async def step(self, *, manual=None):
        # 手动与自动共用一个单飞入口。不能让第二次点击排队消费下一批。
        if self.closed or self.running:
            if manual:
                raise WorkspaceConflict("正在整理，请稍后查看结果。")
            return False
        async with self._step_lock:
            try:
                return await self._step(manual)
            finally:
                self.running = None

    async def _step(self, manual):
        operation = uuid4().hex
        usage = None
        sent = False
        reserved = None
        try:
            reserved = await self._reserve(operation, manual)
            if not reserved:
                return False
            grant, req, instruction, text, day, page = reserved

            async def refresh(repo):
                state = await repo.read(grant.scope)
                state.pending = [s for s in state.pending if s.key in page]
                return state, request(state, self.running, operation)

            async def infer(prompt, payload):
                nonlocal sent, usage
                if sent or (prompt, encode(payload)) != (instruction, text):
                    raise WorkspaceConflict(STALE)
                async with self.records() as repo:
                    current = await repo.permission()
                    if current.version != grant.version:
                        _, latest = await refresh(repo)
                        if req != latest:
                            raise WorkspaceConflict(STALE)
                if (
                    current.scope != grant.scope
                    or current.revision != grant.revision
                    or day != today()
                    or not self.matches(current)
                    or not self.enabled
                ):
                    raise WorkspaceConflict(STALE)
                sent = True
                result = await self.service.chat.request_json(
                    self.service.settings.active(grant.model_revision),
                    instruction,
                    text,
                    max_tokens=MAX_TOKENS,
                    task=self.running,
                )
                usage = dict(input=result.input_tokens, output=result.output_tokens)
                return result.fields

            act = organize if self.running == "organize" else reflect
            result = await act(req, infer=infer)
            async with self.records(write=True) as repo:
                current = await repo.permission()
                if (
                    current.scope != grant.scope
                    or current.revision != grant.revision
                    or not self.matches(current)
                ):
                    raise WorkspaceConflict(STALE)
                state, latest = await refresh(repo)
                checked = result.checked(latest)
                await repo.apply(
                    state,
                    req,
                    checked,
                    operation,
                    reflect=result.reflect if self.running == "organize" else None,
                )
                await repo.conn.execute(
                    repo.call.update()
                    .where(repo.call.c.id == operation)
                    .values(status="saved", usage=usage)
                )
                if not self.matches(current):
                    raise WorkspaceConflict(STALE)
            return self.running
        except Exception as exc:
            if not reserved and isinstance(exc, WorkspaceConflict):
                if manual:
                    raise
                return False
            message = UNKNOWN
            if sent and isinstance(exc, ModelError):
                if (
                    isinstance(exc, BadOutput)
                    or exc.input_tokens is not None
                    or exc.output_tokens is not None
                ):
                    usage = dict(input=exc.input_tokens, output=exc.output_tokens)
                message = "日常整理已停止。" + exc.public_message
            async with self.records(write=True) as repo:
                g = await repo.permission()
                if sent:
                    await repo.conn.execute(
                        repo.call.update()
                        .where(repo.call.c.id == operation)
                        .values(status="unknown" if not usage else "discarded", usage=usage)
                    )
                else:
                    await repo.conn.execute(repo.call.delete().where(repo.call.c.id == operation))
                if g.enabled and (not reserved or g.scope == grant.scope):
                    await self._stop(
                        repo, message if sent else "整理范围有变化，已停止，未发出请求。"
                    )
            return False

    async def run(self):
        while not self.closed:
            if self.enabled and await self.step():
                continue
            try:
                await asyncio.wait_for(self.wake.wait(), 30 if self.enabled else None)
            except TimeoutError:
                pass
            self.wake.clear()


@asynccontextmanager
async def worker(service):
    manager = Manager(service)
    await manager.initialize()
    background = asyncio.create_task(manager.run())
    try:
        yield manager
    finally:
        manager.closed = True
        manager.wake.set()
        await background
