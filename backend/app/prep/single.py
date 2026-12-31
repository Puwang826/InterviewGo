"""一次性备面请求。沿用按操作撤回与计量，模型结果核验失败也保留已知用量。"""

from dataclasses import dataclass
from time import monotonic

from app.models.chat import BadOutput, Chat, DeadlineExpired, ModelError
from app.models.limits import Limits, limits
from app.workspace.store import WorkspaceConflict, now

from .experience_scope import Grant
from .scope import digest


@dataclass(kw_only=True)
class SingleGrant(Grant):
    budget: Limits
    references: frozenset[str]


class SingleCall(Chat):
    """只在本次派发使用，先记录调用再把结果交给专员核验。"""

    def __init__(self, service, grant: SingleGrant):
        self.service = service
        self.grant = grant
        self.calls = service.store.tables["prep_call"]
        self.deadline = monotonic() + grant.budget.total_seconds
        self.sent = False
        self.usage = (None, None)

    def check(self):
        self.grant.check(self.service.settings.view()["profile"])
        if monotonic() >= self.deadline:
            raise DeadlineExpired(*self.usage)

    async def reserve(self, conn, payload):
        grant = self.grant
        self.check()
        if limits(self.service.settings.active(grant.model).profile, grant.purpose) != grant.budget:
            raise WorkspaceConflict("本次用量上限已变化，未发送。请重新预览。")
        # 与 prep_receipt 同事务预占。同一任务只允许这一条调用，不写请求正文。
        await conn.execute(
            self.calls.insert().values(
                id=grant.operation,
                operation_id=grant.operation,
                task_id=grant.task,
                snapshot_id=grant.snapshot,
                prior_calls=0,
                stage=grant.purpose,
                model_revision=grant.model,
                input_digest=digest(payload),
                refs=[{"id": s["id"], "kind": s["kind"]} for s in payload["sources"]],
                max_tokens=grant.budget.max_tokens,
                created_at=now(),
            )
        )
        self.check()

    async def _record(self, result):
        self.usage = (result.input_tokens, result.output_tokens)
        async with self.service.store.transaction(write=True) as conn:
            await conn.execute(
                self.calls.update()
                .where(self.calls.c.id == self.grant.operation)
                .values(
                    received_at=now(),
                    input_tokens=result.input_tokens,
                    output_tokens=result.output_tokens,
                )
            )

    async def request_json(self, connection, instruction, text, *, max_tokens, task):
        self.check()
        if (
            self.sent
            or connection is not self.service.settings.active(self.grant.model)
            or task != self.grant.purpose
            or max_tokens != self.grant.budget.max_tokens
        ):
            raise WorkspaceConflict("本次请求已发起或与预览不符，没有重发。请核对用量。")
        self.sent = True
        try:
            result = await self.service.chat.request_json(
                connection, instruction, text, max_tokens=max_tokens, task=task
            )
        except ModelError as exc:
            if (
                isinstance(exc, BadOutput)
                or exc.input_tokens is not None
                or exc.output_tokens is not None
            ):
                await self._record(exc)
            raise
        # 包括后来撤回、模型已换或无法通过引文核验的返回。用量与业务写入分开。
        await self._record(result)
        self.check()
        return result
