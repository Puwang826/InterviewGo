"""M1 授权按单题任务绑定。请求预占、实际响应和业务写入分别核对。"""

from collections import OrderedDict
from contextlib import contextmanager
from uuid import UUID, uuid4

import sqlalchemy as sa

from app.agent.assistant.memory import InvalidProposal, Plan, adopted, analyze
from app.api import Input
from app.models.chat import BadOutput, ModelError
from app.workspace.store import JobInputError, WorkspaceConflict, now

from .experience_scope import LIMIT, Discussion, Grant, Payload, Scope, scope
from .records import Records, uid
from .scope import Action, Key, Run, digest
from .specialists import MAX_TOKENS, Unverified


class Revoke(Input):
    token: Key
    request_id: UUID


class Grants:
    def __init__(self):
        self.pending: OrderedDict[str, Grant] = OrderedDict()
        self.running: dict[str, Grant] = {}

    def remember(self, token, grant):
        self.pending[token] = grant
        while len(self.pending) > 64:
            self.pending.popitem(last=False)

    @contextmanager
    def claim(self, key, item, busy, purpose):
        grant = self.pending.get(item.token)
        if (
            not grant
            or grant.operation != str(item.request_id)
            or grant.project != key
            or grant.purpose != purpose
        ):
            raise WorkspaceConflict("授权与本次预览不符或已失效，没有重发。")
        if key in busy:
            raise WorkspaceConflict("本项目正在处理其他备面请求，没有重复发送。")
        self.running[item.token] = self.pending.pop(item.token)
        busy.add(key)
        try:
            yield grant
        finally:
            self.running.pop(item.token, None)
            busy.discard(key)

    def revoke(self, key: str, item: Revoke):
        active = self.running.get(item.token)
        grant = active or self.pending.get(item.token)
        if (
            not grant
            or grant.committing
            or grant.operation != str(item.request_id)
            or grant.project != key
        ):
            raise WorkspaceConflict("该授权已结束或已失效，请刷新核对本题结果。")
        grant.revoked = True
        self.pending.pop(item.token, None)
        return {"revoked": True}

    async def preview(self, service, key: str, item: Action, lookup):
        profile = service.settings.require_profile()
        async with service.store.transaction() as conn:
            repo = Records(service.store, conn)
            project = await repo.read(key, item.revision)
            grant = Grant(key, profile["revision"], await repo.sequence(key))
            if item.lookup_request_id:
                grant.task, grant.prior_calls = lookup.continuation(
                    item.lookup_request_id, key, item.question_id
                )
                calls = service.store.tables["prep_call"]
                if await conn.scalar(sa.select(calls.c.id).where(calls.c.task_id == grant.task)):
                    raise WorkspaceConflict("这次续接已有用量记录。请先核对，未重复发起。")
            allowed = await scope(repo.fragments, project, item, grant)
        grant.checksum = allowed.checksum
        token = uuid4().hex
        preview = allowed.preview(profile, token, grant, item.memory_only)
        self.remember(token, grant)
        return preview

    async def run(self, service, key: str, item: Run, busy: set[str], lookup):
        operation = str(item.request_id)
        signature = digest("experience", key, item.model_dump(mode="json"))
        async with service.store.transaction() as conn:
            if replay := await Records(service.store, conn).replay(operation, signature):
                r = service.store.tables["prep_receipt"]
                kind = await conn.scalar(sa.select(r.c.kind).where(r.c.id == operation))
                return replay | {
                    "last_experience_request": operation,
                    "memory_result": {
                        "status": "no_change" if kind == "experience_empty" else "already_applied",
                        "added": 0,
                        "changed": 0,
                    },
                }
        with self.claim(key, item, busy, "experience") as grant:
            if item.lookup_request_id:
                target = lookup.continuation(item.lookup_request_id, key, item.question_id)
                if target != (grant.task, grant.prior_calls):
                    raise WorkspaceConflict("原题已改变，请重新预览。")
            task = _Task(service, item, grant)
            return await task.execute(signature)


class ControlledTask:
    """同一授权下的预占、用量、撤权和提交保护。具体任务提供范围和调用上限。"""

    def __init__(self, service, action, grant: Grant, *, stages, limit, lookup=None):
        self.service = service
        self.store = service.store
        self.calls = service.store.tables["prep_call"]
        self.action = action
        self.grant = grant
        self.reserved = False
        self.stages: set[str] = set()
        self.allowed_stages = stages
        self.limit = limit
        self.lookup = lookup

    def check(self):
        self.grant.check(self.service.settings.view()["profile"])

    async def refresh(self, repo: Records):
        self.check()
        g = self.grant
        p = await repo.read(g.project, self.action.revision)
        current = await self.rebuild(repo, p)
        if current.checksum != g.checksum or await repo.sequence(g.project) != g.sequence + int(
            self.reserved
        ):
            raise WorkspaceConflict("本次内容或用量记录已变化，已停止。请重新核对，没有自动重发。")
        self.check()
        return p, current

    async def call(self, data: Payload, *, max_tokens: int = MAX_TOKENS):
        if not 0 < max_tokens <= MAX_TOKENS:
            raise ValueError("本次输出额度超出限制。")
        g = self.grant
        if (
            data.stage in self.stages
            or data.size > LIMIT
            or data.stage not in self.allowed_stages
            or len(self.stages) >= self.limit
        ):
            raise WorkspaceConflict("本次调用已使用或超出预算，请核对用量。")
        self.stages.add(data.stage)
        call_id = str(uuid4())
        async with self.store.transaction(write=True) as conn:
            await self.refresh(Records(self.store, conn))
            await conn.execute(
                self.calls.insert().values(
                    id=call_id,
                    operation_id=g.operation,
                    task_id=g.task,
                    snapshot_id=g.snapshot,
                    lookup_request_id=self.lookup,
                    prior_calls=g.prior_calls,
                    stage=data.stage,
                    model_revision=g.model,
                    input_digest=digest(data.instruction, data.text),
                    refs=data.refs,
                    max_tokens=max_tokens,
                    created_at=now(),
                )
            )
        self.check()
        connection = self.service.settings.active(g.model)
        # 旧授权中的阶段名及逐次输出上限不变。这里只映射每一步的等待档位。
        task = {
            "memory": "organize",
            "discussion": "prep_discuss",
            "coach_memory": "coach",
            "coach_practice": "coach",
        }.get(data.stage, data.stage)
        try:
            result = await self.service.chat.request_json(
                connection, data.instruction, data.text, max_tokens=max_tokens, task=task
            )
        except ModelError as exc:
            if (
                not isinstance(exc, BadOutput)
                and exc.input_tokens is None
                and exc.output_tokens is None
            ):
                raise
            result = exc
        # 即使授权期间发生变化，也保留已发生的用量。没有收到结果时保持未知。
        async with self.store.transaction(write=True) as conn:
            await conn.execute(
                self.calls.update()
                .where(self.calls.c.id == call_id)
                .values(
                    received_at=now(),
                    input_tokens=result.input_tokens,
                    output_tokens=result.output_tokens,
                )
            )
        if isinstance(result, ModelError):
            if result.code == "invalid_output":
                raise Unverified(result.input_tokens, result.output_tokens) from None
            raise result
        async with self.store.transaction() as conn:
            await self.refresh(Records(self.store, conn))
        return result.fields

    async def reserve(self, signature):
        g = self.grant
        async with self.store.transaction(write=True) as conn:
            repo = Records(self.store, conn)
            _, allowed = await self.refresh(repo)
            self.service.settings.active(g.model)
            await repo.record(
                g.operation,
                g.project,
                signature,
                "experience",
                finished=False,
                question_id=self.action.question_id,
            )
        self.reserved = True
        return allowed


class _Task(ControlledTask):
    def __init__(self, service, action: Run, grant: Grant):
        stages = {"memory"} if action.with_experience else set()
        if not action.memory_only:
            stages.add("discussion")
        super().__init__(
            service,
            action,
            grant,
            stages=stages,
            limit=len(stages),
            lookup=action.lookup_request_id,
        )

    async def rebuild(self, repo, project):
        return await scope(repo.fragments, project, self.action, self.grant)

    async def propose(self, allowed: Scope) -> Plan:
        async def infer(instruction, payload):
            # 注入端口只接受本人预览过的材料，不能借用来处理另一个任务。
            expected = allowed.analysis()
            if instruction != expected.instruction or payload != allowed.packet.payload():
                raise WorkspaceConflict("记忆分析与本次授权不符，已停止。")
            return await self.call(expected)

        try:
            plan = await analyze(allowed.packet, infer=infer)
        except InvalidProposal:
            raise Unverified from None
        if plan.hypothesis and (
            not allowed.packet.task.allow_hypothesis
            or (
                plan.hypothesis.feedback
                and plan.hypothesis.feedback.key != allowed.packet.task.current
            )
        ):
            raise Unverified
        if plan.packet != allowed.packet or any(
            c.evidence is None or c.evidence.key != allowed.packet.task.current
            for c in plan.changes
        ):
            raise Unverified
        return plan

    async def execute(self, signature: str):
        g = self.grant
        allowed = await self.reserve(signature)
        plan = await self.propose(allowed) if self.action.with_experience else Plan(allowed.packet)
        reply = None
        sent = []
        declared = []
        review_used = ()
        if not self.action.memory_only:
            body = allowed.answer(plan)
            sent = list(body.ref_map.values())
            try:
                reply = Discussion.model_validate(await self.call(body))
                if len(set(reply.used_refs)) != len(reply.used_refs):
                    raise Unverified
                review_used = tuple(
                    body.review_map[ref] for ref in reply.used_refs if ref in body.review_map
                )
                declared = [
                    body.ref_map[ref] for ref in reply.used_refs if ref not in body.review_map
                ]
            except (ValueError, KeyError):
                raise Unverified from None
            # 未采用分工时仍允许空回执。若用了分工，不能选择性略过同时提供的更正。
            if any(ref != "guide" for ref in declared) and not body.corrected_facts.issubset(
                declared
            ):
                raise Unverified
        async with self.store.transaction(write=True) as conn:
            repo = Records(self.store, conn)
            project, refreshed = await self.refresh(repo)
            try:
                uses = adopted(plan, refreshed.packet, declared, sent_refs=sent)
            except ValueError:
                raise Unverified from None
            updated = await self.save(repo, project, allowed, plan, reply, uses, review_used)
            updated["last_experience_request"] = g.operation
            kind = (
                "experience_empty"
                if updated["memory_result"]["status"] == "no_change"
                else "experience"
            )
            await conn.execute(
                repo.receipt.update()
                .where(repo.receipt.c.id == g.operation)
                .values(finished=True, kind=kind)
            )
            self.check()
            # 最后一次检查与关闭撤回窗口在同一事件循环步完成。提交中只能查询结果。
            g.committing = True
            return updated

    async def save(self, repo: Records, project, allowed, plan, reply, uses, review_used):
        g, action = self.grant, self.action
        q = action.question_id
        notes = plan.notes
        if action.memory_only:
            # 只执行明确针对旧片段的变更。不顺手收录其他历史，也不虚构助手回复。
            replacements = {c.replacement for c in plan.changes}
            notes = tuple(n for n in notes if n.ref in replacements)
            if not plan.changes:
                return project | {
                    "memory_result": {"status": "no_change", "added": 0, "changed": 0}
                }
        ordinal = len(project["interview"]) + sum(len(x["turns"]) for x in project["questions"])
        base = dict(project_id=g.project, question_id=q, style=action.style)
        if action.message:
            await repo.conn.execute(
                repo.turn.insert().values(
                    **base,
                    id=g.turn,
                    ordinal=ordinal,
                    role="user",
                    text=action.message,
                    created_at=g.at,
                    source_ids=[],
                )
            )
            ordinal += 1
        if action.with_experience:
            await repo.fragments.apply(
                project,
                q,
                notes,
                plan.changes,
                hypothesis=plan.hypothesis,
                unprocessed=frozenset(
                    piece.span
                    for piece in allowed.packet.pieces
                    if piece.kind is None and piece.span.key != allowed.packet.task.current
                ),
            )
        if reply:
            key = uid()
            inputs = [s["id"] for s in allowed.direct["sources"]]
            if action.message:
                inputs.append(g.turn)
            await repo.conn.execute(
                repo.turn.insert().values(
                    **base,
                    id=key,
                    ordinal=ordinal,
                    role="assistant",
                    text=reply.reply,
                    created_at=now(),
                    source_ids=inputs,
                )
            )
            provided = [*plan.main, *([plan.guide] if plan.guide else [])]
            await repo.fragments.log_usage(
                project, q, key, provided, list(uses), tuple(allowed.reviews), review_used
            )
        updated = await repo.bump(project, q if reply else project["current_id"])
        updated["memory_result"] = {
            "status": "saved",
            "added": len(notes),
            "changed": len(plan.changes),
        }
        return updated


def _status(row) -> str:
    if not row.finished:
        return "unknown"
    return "no_change" if row.kind == "experience_empty" else "saved"


def experience_query(table, key: str):
    r = table.c
    return (
        sa.select(r.id, r.question_id, r.kind, r.created_at, r.finished)
        .where(r.project_id == key, r.kind.in_(("experience", "experience_empty")))
        .order_by(r.created_at.desc(), r.id.desc())
    )


async def receipts(service, key: str):
    """按需查询本项目全部记忆任务，包括未收到结果且未能写入讨论的任务。"""
    async with service.store.transaction() as conn:
        repo = Records(service.store, conn)
        if not await conn.scalar(sa.select(repo.p.c.id).where(repo.p.c.id == key)):
            raise JobInputError("未找到本项目。")
        rows = await conn.execute(experience_query(repo.receipt, key))
        return {
            "items": [
                {
                    "operation_id": row.id,
                    "question_id": row.question_id,
                    "created_at": row.created_at,
                    "status": _status(row),
                }
                for row in rows
            ]
        }


async def receipt(service, key: str, operation: UUID):
    """重启后仅核对状态和已知用量，不加载正文或重新请求模型。"""
    async with service.store.transaction() as conn:
        repo = Records(service.store, conn)
        r = repo.receipt
        row = (
            await conn.execute(
                sa.select(r).where(
                    r.c.id == str(operation),
                    r.c.project_id == key,
                )
            )
        ).first()
        if not row:
            raise JobInputError("未找到本项目的操作记录。")
        calls = service.store.tables["prep_call"].c
        usage = list(
            (
                await conn.execute(
                    sa.select(
                        calls.id,
                        calls.stage,
                        calls.received_at,
                        calls.input_tokens,
                        calls.output_tokens,
                        calls.prior_calls,
                    )
                    .where(calls.operation_id == row.id)
                    .order_by(calls.created_at)
                )
            ).mappings()
        )
        return {
            "operation_id": row.id,
            "project_id": key,
            "prior_calls": usage[0].prior_calls if usage else 0,
            "status": _status(row),
            "calls": [dict(c) for c in usage],
        }
