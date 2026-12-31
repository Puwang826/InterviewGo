"""主动整理本题并用原话续练。预览和送出共享同一份临时输入。"""

from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from pydantic import Field, StrictBool

from app.agent.assistant import orchestration
from app.agent.assistant.memory import Task, prepare
from app.agent.assistant.memory.batch import Batch, Pending, organize, schedule
from app.agent.assistant.memory.deep import DeepRequest, prepare_deep, reflect
from app.agent.assistant.memory.practice import Practice, practice_request
from app.agent.assistant.memory.recall import RecallIndex
from app.api import Input, Ready
from app.workspace.store import JobInputError, WorkspaceConflict

from .experience import ControlledTask
from .experience_scope import LIMIT, Grant, Payload, encode
from .learning_store import LearningState, read_state, retire, revise_insights
from .records import Records
from .scope import Key, Revision, digest
from .specialists import MAX_TOKENS, Unverified

router = APIRouter(prefix="/{key}/learning")
LABELS = dict(
    personal="本人工作",
    team="团队工作",
    difficulty="卡点",
    method="方法",
    preference="偏好",
    idea="想法",
    episode="经历",
    user="本人发言",
    trial="试答",
)


class Learning(Input):
    revision: Revision
    question_id: Key
    mode: Literal["organize", "reflect", "practice"]
    goal: str = Field(default="", max_length=500)


class Execute(Learning):
    token: Key
    request_id: UUID
    confirm: StrictBool


class Retire(Input):
    revision: Revision
    question_id: Key
    id: Key
    insight_revision: Revision
    action: Literal["disable", "delete"]
    operation_id: UUID


def _task(state, grant, purpose, goal, refs, turns=()):
    keys = {s.key for s in turns}
    return Task(
        request_id=grant.snapshot,
        workspace=state.workspace,
        project=state.project,
        question=state.question["id"],
        goal=goal,
        purpose=purpose,
        allowed=frozenset(keys | {r.key for r in refs}),
        sendable=frozenset(keys | set(refs)),
        window_chars=24000,
        max_chars=16000,
    )


def _request(state, grant, action):
    if action.mode == "organize":
        if not state.pending:
            raise JobInputError("本题没有尚待整理的新发言。")
        # 留足第一条最长发言的空间，旧片段用于定位明确更正，不取回已作废原话。
        history = []
        for note in reversed(state.notes.values()):
            if len(history) >= 16 or sum(len(n.quote) for n in history) + len(note.quote) > 8000:
                break
            history.append(note)
        turns = state.pending[:15]
        task = _task(state, grant, "project", "整理本题新增发言", [n.ref for n in history], turns)
        return schedule(
            task,
            [Pending(position=i, source=s) for i, s in enumerate(turns, state.cursor + 1)],
            cursor=state.cursor,
            on_demand=True,
            history=[state.sources[k] for k in dict.fromkeys(n.ref.key.source for n in history)],
            notes=history,
            changes=state.changes,
        )

    practice = action.mode == "practice"
    refs = list(dict.fromkeys(r for item in state.prior for r in item.refs))
    if practice:
        if not refs:
            raise JobInputError("尚无有效归纳可供本题练习。")
        goal = action.goal or "请根据本题经验给我一道具体追问。"
        topic = "followup"
    else:
        if not state.changed:
            raise JobInputError("本题没有新增的有效本人片段。")
        goal, topic = "根据本题新增片段更新归纳", "project"
        refs = state.changed[:16] + state.comparisons + refs
    task = _task(state, grant, topic, goal, refs)
    packet = prepare(
        task,
        [state.sources[k] for k in dict.fromkeys(r.key.source for r in refs)],
        state.changes,
        notes=[state.notes[r] for r in refs],
    )
    index = RecallIndex([packet])
    if practice:
        hits = index.search(goal, recent=refs, limit=16, max_chars=16000)
        request = practice_request(state.question["text"], hits, prior=state.prior, goal=goal)
        if not request.payload["prior"]:
            raise JobInputError("当前可用原话不足以核对归纳，未发起练习。")
        return request
    changed = [s for s in state.changed[:16] if index.get(s)]
    if not changed:
        raise JobInputError("无法完整核对本批新增原话，未发起整理。")
    related = [
        p.span
        for p in index.search(
            recent=(s for item in state.prior for s in item.refs),
            ranked=reversed(state.comparisons),
            limit=8,
            max_chars=5000,
        ).pieces
    ]
    return prepare_deep(index, changed=changed, prior=state.prior, related=related, max_chars=LIMIT)


@dataclass
class Scope:
    state: LearningState
    request: Batch | DeepRequest | Practice
    body: Payload
    checksum: str
    sources: list[dict]


async def _scope(repo, project, action, grant):
    state = await read_state(repo, project, action.question_id)
    return learning_scope(state, action, grant)


def learning_scope(state: LearningState, action: Learning, grant: Grant) -> Scope:
    """前台预览和独立获准的后台整理共用原件、版本及发送边界。"""
    try:
        req = _request(state, grant, action)
    except JobInputError:
        raise
    except ValueError:
        raise JobInputError("无法完整核对本批原话和依据，未发送。请先检查本题经验。") from None
    if isinstance(req, Batch):
        instruction, payload, pieces = req.instruction(), req.payload(), req.packet.pieces
    else:
        instruction, payload = req.instruction, req.payload
        pieces = req.hits.pieces if isinstance(req, Practice) else req.pieces
    body = Payload(action.mode, instruction, encode(payload), [p.span.model_dump() for p in pieces])
    if body.size > LIMIT:
        raise JobInputError("本次内容超出上限，未发送。")
    shown = [
        dict(kind=label, text=payload[key])
        for key, label in (("question", "原题"), ("goal", "本次目标"))
        if key in payload
    ]
    shown.extend(dict(kind=LABELS[p.kind or p.origin], text=p.text) for p in pieces)
    shown.extend(dict(kind="助手归纳", text=p["text"]) for p in payload.get("prior", []))
    checksum = digest(
        grant.operation,
        grant.model,
        grant.snapshot,
        state.cursor,
        action.model_dump(include=set(Learning.model_fields)),
        body.instruction,
        body.text,
        body.refs,
        [(p.key, p.revision) for p in state.prior],
    )
    return Scope(state, req, body, checksum, shown)


class LearningTask(ControlledTask):
    def __init__(self, service, action, grant):
        super().__init__(service, action, grant, stages={action.mode}, limit=1)

    async def rebuild(self, repo, project):
        return await _scope(repo, project, self.action, self.grant)

    async def execute(self, signature):
        scope = await self.reserve(signature)
        req, body = scope.request, scope.body

        async def infer(instruction, payload):
            if instruction != body.instruction or encode(payload) != body.text:
                raise WorkspaceConflict("本次请求与预览不符，已停止。")
            return await self.call(body)

        try:
            if isinstance(req, Batch):
                result = await organize(req, infer=infer)
            elif isinstance(req, DeepRequest):
                result = await reflect(req, infer=infer)
            else:
                outcome = await orchestration.run(
                    req.goal,
                    infer=infer,
                    direct="practice",
                    skills={
                        "practice": orchestration.Specialist("备面", "根据有效经验练习原题", req)
                    },
                    budget=orchestration.Budget(max_calls=1, max_steps=1, max_chars=body.size),
                )
                result = outcome.results["practice"]
        except (ValueError, KeyError):
            raise Unverified from None
        async with self.store.transaction(write=True) as conn:
            repo = Records(self.store, conn)
            project, fresh = await self.refresh(repo)
            try:
                if isinstance(req, Practice):
                    req.check(fresh.request)
                else:
                    result = result.checked(fresh.request)
            except ValueError:
                raise WorkspaceConflict("本题来源已变化，未采用结果。请核对用量。") from None
            return await self.save(repo, project, fresh, result)

    async def save(self, repo, project, scope, result):
        state, req, g = scope.state, scope.request, self.grant
        q = state.question["id"]
        log = dict(operation_id=g.operation, question_id=q, reflected=[], adopted=[])
        evidence = []
        if isinstance(req, Batch):
            cursor, plan = result
            keys = frozenset(p.span.key for p in req.packet.pieces[: req.count])
            log.update(
                cursor=cursor,
                last_ordinal=max(
                    t["ordinal"]
                    for t in state.question["turns"]
                    if t["id"] in {k.source for k in keys}
                ),
            )
            await repo.fragments.apply(
                project,
                q,
                plan.notes,
                plan.changes,
                batch_evidence=keys,
            )
            changed = bool(plan.notes or plan.changes)
            message = f"已核对 {req.count} 条发言，新增 {len(plan.notes)} 条经验，更新 {len(plan.changes)} 条。"
        elif isinstance(req, DeepRequest):
            log["reflected"] = [state.ids[r] for r in req.changed]
            await revise_insights(repo, state, result, g.operation)
            changed = bool(result)
            message = f"已核对 {len(req.changed)} 条新经验，归纳有 {len(result)} 处更新。"
        else:
            refs = req.hits.references()
            adopted = [refs[k].span for k in result.used_refs]
            log["adopted"] = [state.ids[s] for s in adopted]
            evidence = [state.evidence(s) for s in adopted]
            message = result.reply
            changed = False
        await repo.conn.execute(self.store.tables["prep_learning"].insert().values(**log))
        updated = await repo.bump(project, project["current_id"]) if changed else project
        await repo.conn.execute(
            repo.receipt.update()
            .where(repo.receipt.c.id == g.operation)
            .values(finished=True, kind="experience" if changed else "experience_empty")
        )
        self.check()
        g.committing = True
        return updated | dict(
            last_experience_request=g.operation,
            learning_result=dict(message=message, evidence=evidence),
        )


@router.get("/{question_id}")
async def status(key: str, question_id: str, service: Ready):
    async with service.store.transaction() as conn:
        repo = Records(service.store, conn)
        return (await read_state(repo, await repo.read(key), question_id)).view()


@router.post("/preview")
async def preview(key: str, item: Learning, service: Ready, request: Request):
    sessions = request.app.state.prep
    sessions.available(key)
    profile = service.settings.require_profile()
    async with service.store.transaction() as conn:
        repo = Records(service.store, conn)
        project = await repo.read(key, item.revision)
        grant = Grant(key, profile["revision"], await repo.sequence(key), purpose=item.mode)
        scope = await _scope(repo, project, item, grant)
    grant.checksum = scope.checksum
    token = uuid4().hex
    sessions.grants.remember(token, grant)
    return dict(
        token=token,
        request_id=grant.operation,
        host=urlsplit(profile["base_url"]).netloc,
        model=profile["model"],
        characters=scope.body.size,
        max_tokens=MAX_TOKENS,
        max_calls=1,
        sources=scope.sources,
    )


@router.post("/run")
async def execute(key: str, item: Execute, service: Ready, request: Request):
    if not item.confirm:
        raise JobInputError("请先核对本次发送范围和用量。")
    sessions = request.app.state.prep
    operation = str(item.request_id)
    signature = digest("learning", key, item.model_dump(mode="json"))
    async with service.store.transaction() as conn:
        if replay := await Records(service.store, conn).replay(operation, signature):
            return replay | dict(
                last_experience_request=operation,
                learning_result=dict(
                    message="本次已经处理，未重复发送。",
                    evidence=[],
                ),
            )
    with sessions.grants.claim(key, item, sessions.busy, item.mode) as grant:
        return await LearningTask(service, item, grant).execute(signature)


@router.post("/retire")
async def stop(key: str, item: Retire, service: Ready):
    operation = str(item.operation_id)
    signature = digest("retire", key, item.model_dump(mode="json"))
    async with service.store.transaction(write=True) as conn:
        repo = Records(service.store, conn)
        if replay := await repo.replay(operation, signature):
            return replay
        project = await repo.read(key, item.revision)
        updated = await retire(repo, project, item)
        await repo.record(operation, key, signature, "retire_insight", question_id=item.question_id)
        return updated
