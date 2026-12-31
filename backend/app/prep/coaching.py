"""书桌委派的单题协作。预览后仅核对所选原话和可选场次，不改讨论或日程。"""

from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import APIRouter, Request
from pydantic import Field, StrictBool

from app.agent.assistant import daily
from app.agent.assistant.memory import Task, prepare
from app.agent.assistant.memory.coaching import Coaching as Proposal
from app.agent.assistant.memory.coaching import prepare_coaching
from app.agent.assistant.memory.recall import Hits, RecallIndex
from app.api import Input, Ready
from app.models.catalog import SettingsError
from app.workspace.store import JobInputError, WorkspaceConflict, job_view

from .experience import ControlledTask
from .experience_scope import Grant, Payload, encode
from .learning import LABELS
from .learning_store import LearningState, read_state
from .records import Records
from .scope import Key, Revision, digest
from .specialists import Unverified

router = APIRouter()
KINDS = ("personal", "team", "method", "difficulty")
STAGES = ("coach_memory", "coach_practice")
MAX_OUTPUT = 2048
MAX_INPUT = 24000


class Coaching(Input):
    revision: Revision
    question_id: Key
    goal: str = Field(min_length=1, max_length=3000)
    round_id: Key | None = None
    include_jd: StrictBool = False


class Execute(Coaching):
    token: Key
    request_id: UUID
    confirm: StrictBool


def _sessions(store):
    rounds, applications, jobs, jd = (
        store.tables[k]
        for k in ("interview_round", "application", "opportunity", "job_description")
    )
    r, j = rounds.c, jobs.c
    return (
        sa.select(
            r.id,
            r.revision,
            r.label,
            r.start,
            j.id.label("job_id"),
            j.company,
            j.title,
            j.url,
            j.revision.label("job_revision"),
            sa.exists().where(jd.c.job_id == j.id).label("has_jd"),
        )
        .select_from(rounds.join(applications).join(jobs))
        .where(r.status == "confirmed", r.start > datetime.now().isoformat(timespec="minutes"))
        .order_by(r.start, r.id)
    )


def _session_label(row):
    return dict(
        company=row.company,
        title=job_view(dict(row))["title"],
        label=row.label,
        start=row.start,
    )


@router.get("/coaching/options")
async def options(service: Ready):
    # 只取候选题名和未来场次。选定原题后再核对片段版本、勘误和可用的直接依据。
    store = service.store
    p, q, t, f, change = (
        store.tables[k].c
        for k in (
            "prep_project",
            "prep_question",
            "prep_turn",
            "prep_fragment",
            "prep_fragment_change",
        )
    )
    query = (
        sa.select(p.id.label("project_id"), p.name, p.revision, q.id.label("question_id"), q.text)
        .where(
            p.id == q.project_id,
            sa.exists().where(
                t.question_id == q.id,
                t.role == "user",
                t.id == f.turn_id,
                f.kind.in_(KINDS),
                ~sa.exists().where(change.target_id == f.id),
            ),
        )
        .order_by(p.updated_at.desc(), p.id, q.ordinal)
    )
    async with store.transaction() as conn:
        questions = (await conn.execute(query)).mappings().all()
        sessions = (await conn.execute(_sessions(store))).mappings()
        return dict(
            questions=[dict(row) for row in questions],
            sessions=[
                dict(id=row.id, has_jd=row.has_jd, **_session_label(row)) for row in sessions
            ],
        )


async def _session(repo, action):
    if not action.round_id:
        if action.include_jd:
            raise JobInputError("请先选择面试，再决定是否带上岗位描述。")
        return None, None
    rounds = repo.store.tables["interview_round"]
    query = _sessions(repo.store).where(rounds.c.id == action.round_id)
    row = (await repo.conn.execute(query)).mappings().first()
    if not row:
        raise WorkspaceConflict("所选面试不再是待参加的已约场次，请重新选择。")
    session = _session_label(row) | {"jd": ""}
    origin = dict(
        round_id=row.id, revision=row.revision, job_id=row.job_id, job_revision=row.job_revision
    )
    if action.include_jd:
        jd = repo.store.tables["job_description"].c
        latest = (
            sa.select(jd.body, jd.revision)
            .where(jd.job_id == row.job_id)
            .order_by(jd.revision.desc())
            .limit(1)
        )
        description = (await repo.conn.execute(latest)).first()
        if not description:
            raise WorkspaceConflict("这个岗位没有可用的岗位描述，请重新核对。")
        session["jd"] = description.body
        origin["jd_revision"] = description.revision
    return session, origin


def _recall(state: LearningState, grant: Grant, goal: str) -> Hits:
    refs = [r for r, n in state.notes.items() if n.kind in KINDS]
    task = Task(
        request_id=grant.snapshot,
        workspace=state.workspace,
        project=state.project,
        question=state.question["id"],
        goal=goal,
        purpose="followup",
        allowed=frozenset(r.key for r in refs),
        sendable=frozenset(refs),
        window_chars=MAX_INPUT,
        max_chars=8000,
    )
    packet = prepare(
        task,
        [state.sources[k] for k in dict.fromkeys(r.key.source for r in refs)],
        state.changes,
        notes=[state.notes[r] for r in refs],
    )
    return RecallIndex([packet]).search(
        goal, recent=(p.span for p in packet.pieces), limit=16, max_chars=task.max_chars
    )


@dataclass
class Scope:
    state: LearningState
    proposal: Proposal
    preview: dict
    origin: dict | None
    checksum: str

    def sources(self):
        data = self.preview
        shown = [
            dict(kind="本次目标", text=data["goal"]),
            dict(kind="原题", text=data["question"]),
        ]
        shown.extend(dict(kind=LABELS[m["kind"]], text=m["text"]) for m in data["memories"])
        shown.extend(dict(kind="助手归纳", text=r["text"]) for r in data["prior"])
        if session := data["session"]:
            label = " · ".join(
                session[k] for k in ("company", "title", "label", "start") if session[k]
            )
            shown.append(dict(kind="目标面试", text=label))
            if session["jd"]:
                shown.append(dict(kind="岗位描述", text=session["jd"]))
        return shown


async def _scope(repo, project, action, grant):
    state = await read_state(repo, project, action.question_id)
    session, origin = await _session(repo, action)
    try:
        hits = _recall(state, grant, action.goal)
        if not hits.pieces:
            raise JobInputError("没有可用的本题经验，请先回原题核对或整理。")
        proposal = prepare_coaching(
            state.question["text"], hits, goal=action.goal, prior=state.prior, session=session
        )
        preview = proposal.preview()
    except JobInputError:
        raise
    except ValueError:
        raise JobInputError("本题经验或面试材料无法完整核对，请缩短目标或不带岗位描述。") from None
    checksum = digest(
        grant.operation,
        grant.model,
        grant.snapshot,
        action.model_dump(include=set(Coaching.model_fields)),
        preview,
        origin,
        state.cursor,
        [p.span.model_dump() for p in hits.pieces],
        [(p.key, p.revision) for p in state.prior],
    )
    return Scope(state, proposal, preview, origin, checksum)


@router.post("/{key}/coaching/preview")
async def preview(key: str, item: Coaching, service: Ready, request: Request):
    sessions = request.app.state.prep
    sessions.available(key)
    profile = service.settings.require_profile()
    async with service.store.transaction() as conn:
        repo = Records(service.store, conn)
        project = await repo.read(key, item.revision)
        grant = Grant(key, profile["revision"], await repo.sequence(key), purpose="coaching")
        scope = await _scope(repo, project, item, grant)
    grant.checksum = scope.checksum
    token = uuid4().hex
    sessions.grants.remember(token, grant)
    return dict(
        token=token,
        request_id=grant.operation,
        host=urlsplit(profile["base_url"]).netloc,
        model=profile["model"],
        characters=scope.preview["max_chars"],
        max_tokens=MAX_OUTPUT,
        max_calls=len(STAGES),
        sources=scope.sources(),
        pending=len(scope.state.pending),
        partial=scope.proposal.hits.partial,
    )


class CoachingTask(ControlledTask):
    def __init__(self, service, action, grant):
        super().__init__(service, action, grant, stages=STAGES, limit=len(STAGES))

    async def rebuild(self, repo, project):
        return await _scope(repo, project, self.action, self.grant)

    async def execute(self, signature):
        scope = await self.reserve(signature)
        proposal = scope.proposal
        expected = proposal.first
        refs = proposal.hits.references()
        remaining = scope.preview["max_chars"]

        async def infer(instruction, payload):
            # 记忆专员只能看原题和原话。第二次只转交核准子集，场次仅在这一步送出。
            nonlocal expected, remaining
            if not expected or instruction != expected.instruction or payload != expected.payload:
                raise WorkspaceConflict("协作请求超出本次预览，已停止。请核对用量。")
            step = len(self.stages)
            sent = [refs[m["ref"]].span.model_dump() for m in payload["memories"]]
            if step and scope.origin:
                sent.append(scope.origin)
            body = Payload(STAGES[step], instruction, encode(payload), sent)
            if body.size > min(MAX_INPUT, remaining):
                raise WorkspaceConflict("本次协作超出已确认的用量，已停止。")
            remaining -= body.size
            raw = await self.call(body, max_tokens=MAX_OUTPUT)
            expected = proposal.second(proposal.first.validate(raw)) if not step else None
            return raw

        try:
            result = await daily.coach(
                scope.state.question["text"],
                proposal.hits,
                goal=self.action.goal,
                prior=scope.state.prior,
                session=scope.preview["session"],
                infer=infer,
            )
            if expected is not None or len(self.stages) != result.calls:
                raise Unverified
            adopted = [refs[k].span for k in result.used_refs]
        except (JobInputError, SettingsError):
            raise
        except (KeyError, ValueError):
            raise Unverified from None

        async with self.store.transaction(write=True) as conn:
            repo = Records(self.store, conn)
            _, fresh = await self.refresh(repo)
            try:
                proposal.check(fresh.proposal)
            except ValueError:
                raise WorkspaceConflict("本题依据已变化，未采用结果。请核对用量。") from None
            operation = self.grant.operation
            await conn.execute(
                self.store.tables["prep_learning"]
                .insert()
                .values(
                    operation_id=operation,
                    question_id=self.action.question_id,
                    reflected=[],
                    adopted=[fresh.state.ids[ref] for ref in adopted],
                )
            )
            await conn.execute(
                repo.receipt.update()
                .where(repo.receipt.c.id == operation)
                .values(finished=True, kind="experience_empty")
            )
            self.check()
            self.grant.committing = True
            return dict(
                last_experience_request=operation,
                learning_result=dict(
                    message=result.reply,
                    evidence=[fresh.state.evidence(ref) for ref in adopted],
                    session_quotes=result.session_quotes,
                ),
            )


@router.post("/{key}/coaching/run")
async def execute(key: str, item: Execute, service: Ready, request: Request):
    if not item.confirm:
        raise JobInputError("请先核对本次协作的发送范围和用量。")
    operation = str(item.request_id)
    signature = digest("coaching", key, item.model_dump(mode="json"))
    async with service.store.transaction() as conn:
        if await Records(service.store, conn).replay(operation, signature):
            return dict(
                last_experience_request=operation,
                learning_result=dict(
                    message="本次已经处理，未重复发送。", evidence=[], session_quotes=[]
                ),
            )
    sessions = request.app.state.prep
    with sessions.grants.claim(key, item, sessions.busy, "coaching") as grant:
        return await CoachingTask(service, item, grant).execute(signature)
