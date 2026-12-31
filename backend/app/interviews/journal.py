"""同一轮的现场记录与事后讨论分开。授权以轮次、内容修订和所选来源为界。"""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import APIRouter
from pydantic import Field, StrictBool

from app.advice.reading import read_resume
from app.agent.assistant.memory import Note, Source, Span, Task, Version, prepare
from app.agent.assistant.tasks.review import memory_plan
from app.api import Input, Ready
from app.prep.memory_store import MemoryStore
from app.prep.scope import digest
from app.workspace import WorkspaceConflict, WorkspaceMissing
from app.workspace.store import JobInputError, job_view, now

from .calendar import get_round
from .recordings import public

router = APIRouter(prefix="/api/v1/interviews")


class Binding(Input):
    round_id: str = Field(min_length=1, max_length=64)
    revision: int = Field(strict=True, ge=0)
    round_revision: int = Field(strict=True, gt=0)
    selected: list[str] = Field(default_factory=list, max_length=160)
    goal: str = Field(default="", max_length=3000)
    experience: str = Field(default="", max_length=12000)
    whole: StrictBool = False
    requested: StrictBool = False
    include_discussion: StrictBool = False
    include_memories: StrictBool = False


class Edit(Input):
    operation_id: UUID
    revision: int = Field(strict=True, ge=0)
    action: Literal["segment", "correct", "disable", "resolve", "delete"]
    target: str = ""
    kind: Literal["note", "transcript"] = "note"
    text: str = Field(default="", max_length=40000)
    speaker: Literal["interviewer", "candidate", "unknown"] = "unknown"
    uncertain: StrictBool = False
    recording_id: str | None = None
    start_ms: int | None = Field(default=None, ge=0, le=86400000)
    end_ms: int | None = Field(default=None, ge=0, le=86400000)


def _id():
    return uuid4().hex


def _active(journal):
    # 只存回指本人发言的区间。已更正、删除、解决的条目不因重新打开再次提供。
    events = {e["id"]: e for e in journal["activity"]}
    items = {}
    for f in journal["fragments"]:
        if f.get("retired"):
            continue
        event = events[f["source"]]
        text = event["goal"][f["start"] : f["end"]]
        items[f["id"]] = {**f, "text": text, "created_at": event["created_at"]}
    return items


async def _read(store, conn, key):
    table = store.tables["interview_journal"]
    row = (await conn.execute(table.select().where(table.c.round_id == key))).mappings().first()
    return (
        dict(row) if row else dict(round_id=key, revision=0, segments=[], activity=[], fragments=[])
    )


async def _write(store, conn, value):
    table = store.tables["interview_journal"]
    old = value["revision"]
    value["revision"] += 1
    if old:
        result = await conn.execute(
            table.update()
            .where(table.c.round_id == value["round_id"], table.c.revision == old)
            .values(**value)
        )
        if result.rowcount != 1:
            raise WorkspaceConflict("复盘记录已更新，请重新打开核对。")
    else:
        await conn.execute(table.insert().values(**value))


async def insights(conn, table, *, ids=None):
    rows = await conn.execute(sa.select(table))
    result = {}
    for row in rows.mappings():
        for key, f in _active(row).items():
            if ids is None or key in ids:
                result[key] = {**f, "round_id": row["round_id"]}
    if ids is not None and set(result) != set(ids):
        raise WorkspaceConflict("已选的复盘经验已更改或停用，请重新核对。")
    return result


@router.get("/insights")
async def list_insights(service: Ready):
    store = service.store
    async with store.transaction() as conn:
        notes = await insights(conn, store.tables["interview_journal"])
        rounds = {}
        for item in notes.values():
            key = item["round_id"]
            if key not in rounds:
                detail = await get_round(store, conn, key)
                rounds[key] = _label(detail)
            item["label"] = rounds[key]
    return sorted(notes.values(), key=lambda f: f["created_at"], reverse=True)


def _label(detail):
    return " · ".join(x for x in (detail["company"], detail["title"], detail["label"]) if x)


@router.get("/prep-notes")
async def prep_notes(service: Ready):
    """供本机备面提示使用，仅返回本人留下的面后笔记。"""
    store = service.store
    journal = store.tables["interview_journal"]
    rounds = store.tables["interview_round"]
    job = store.tables["opportunity"]
    rows = (
        sa.select(
            journal.c.round_id,
            journal.c.segments,
            rounds.c.label,
            job.c.company,
            job.c.title,
            job.c.url,
        )
        .select_from(journal.join(rounds).join(store.tables["application"]).join(job))
        .order_by(rounds.c.start.desc(), rounds.c.updated_at.desc())
    )
    notes = []
    async with store.transaction() as conn:
        for row in (await conn.execute(rows)).mappings():
            label = _label(job_view(dict(row)))
            for segment in reversed(row["segments"]):
                if segment["kind"] != "note":
                    continue
                notes.append(
                    {
                        "round_id": row["round_id"],
                        "label": label,
                        **{k: segment[k] for k in ("id", "text", "uncertain", "speaker")},
                    }
                )
                if len(notes) == 50:
                    return notes
    return notes


async def _materials(store, conn, detail):
    t = store.tables
    jd = t["job_description"].c
    desc = await conn.scalar(
        sa.select(jd.body)
        .where(jd.job_id == detail["job_id"])
        .order_by(jd.revision.desc())
        .limit(1)
    )
    progress, files = t["application_progress"], t["material_version"]
    resume = (
        await conn.execute(
            sa.select(files.c.id, files.c.name, files.c.version)
            .select_from(files.join(progress, progress.c.resume_id == files.c.id))
            .where(progress.c.application_id == detail["application_id"], files.c.kind == "resume")
        )
    ).first()
    sources = {"job": dict(kind="job", label="本场岗位", text=_label(detail))}
    if desc:
        sources["jd"] = dict(kind="jd", label="岗位原文", text=desc)
    if resume:
        sources[resume.id] = dict(kind="resume", label=f"{resume.name} · V{resume.version}")
    return sources


async def _options(store, conn, detail):
    options = await _materials(store, conn, detail)
    a, q, p = (store.tables[k] for k in ("prep_answer", "prep_question", "prep_project"))
    # 每个原题只提供最近确认稿。草稿和已被替换的个人稿不自动送出。
    seen = set()
    rows = await conn.execute(
        sa.select(a.c.id, a.c.text, a.c.question_id, q.c.text.label("title"), p.c.name)
        .select_from(a.join(q).join(p))
        .where(a.c.confirmed)
        .order_by(a.c.created_at.desc())
    )
    for row in rows:
        if row.question_id not in seen:
            seen.add(row.question_id)
            options[row.id] = dict(kind="answer", text=row.text, label=f"{row.name} · {row.title}")
    notes = await insights(conn, store.tables["interview_journal"])
    for key, note in notes.items():
        origin = await get_round(store, conn, note["round_id"])
        options[key] = dict(kind=note["kind"], text=note["text"], label="复盘 · " + _label(origin))
    return options


@router.get("/rounds/{key}/materials")
async def materials(service: Ready, key: str):
    async with service.store.transaction() as conn:
        detail = await get_round(service.store, conn, key)
        return await _options(service.store, conn, detail)


@router.get("/rounds/{key}/journal")
async def journal(service: Ready, key: str):
    store = service.store
    async with store.transaction() as conn:
        detail = await get_round(store, conn, key)
        record = await _read(store, conn, key)
        audio = store.tables["interview_recording"]
        files = await conn.execute(
            audio.select().where(audio.c.round_id == key).order_by(audio.c.created_at)
        )
        return record | {
            "fragments": list(_active(record).values()),
            "recordings": [public(row) for row in files.mappings()],
            "materials": await _materials(store, conn, detail),
        }


def _remember(record, key, kind, goal, start, end):
    fragment = dict(id=_id(), kind=kind, source=key, start=start, end=end)
    if not goal[start:end].strip():
        raise JobInputError("请填写新的原话。")
    record["fragments"].append(fragment)
    return fragment["id"]


def _retire(record, key, action, origin, replacement=None):
    for f in record["fragments"]:
        if f["id"] == key and "retired" not in f:
            if action == "resolve" and f["kind"] != "difficulty":
                raise JobInputError("只有具体卡点可以标记已解决。")
            f.update(retired=action, changed_by=origin, replacement=replacement)
            return
    raise WorkspaceConflict("该经验已变化，请重新打开。")


@router.post("/rounds/{key}/journal")
async def edit(service: Ready, key: str, command: Edit):
    store = service.store
    receipt = store.tables["interview_receipt"]
    operation = str(command.operation_id)
    signature = digest("journal", key, command.model_dump(mode="json"))
    async with store.transaction(write=True) as conn:
        await get_round(store, conn, key)
        record = await _read(store, conn, key)
        prior = await conn.scalar(
            sa.select(receipt.c.request_digest).where(receipt.c.operation_id == operation)
        )
        if prior:
            if prior != signature:
                raise WorkspaceConflict("请勿对不同内容使用同一个操作编号。")
            return {"revision": record["revision"]}
        if record["revision"] != command.revision:
            raise WorkspaceConflict("本轮材料已更新，请重新核对。")
        if command.action == "segment":
            if not command.text:
                raise JobInputError("请填写笔记或转写。")
            if command.recording_id:
                t = store.tables["interview_recording"].c
                if not await conn.scalar(
                    sa.select(t.id).where(t.round_id == key, t.id == command.recording_id)
                ):
                    raise WorkspaceMissing("请选择本轮的录音。")
            if command.end_ms is not None and (
                command.start_ms is None or command.end_ms <= command.start_ms
            ):
                raise JobInputError("结束位置必须晚于开始位置。")
            segment = command.model_dump(exclude={"operation_id", "revision", "action", "target"})
            segment["id"] = _id()
            record["segments"].append(segment)
            record["segments"].sort(key=lambda s: (s["start_ms"] is None, s["start_ms"] or 0))
        else:
            target = _active(record).get(command.target)
            if not target:
                raise WorkspaceConflict("该经验已变化，请重新打开。")
            replacement = None
            if command.action == "correct":
                if not command.text or len(command.text) > 3000:
                    raise JobInputError("请用不超过 3000 字更正经验。")
                replacement = _remember(
                    record, operation, target["kind"], command.text, 0, len(command.text)
                )
            _retire(record, command.target, command.action, operation, replacement)
            record["activity"].append(
                dict(
                    id=operation,
                    mode="feedback",
                    action=command.action,
                    goal=command.text if replacement else "",
                    created_at=now(),
                )
            )
        await _write(store, conn, record)
        await conn.execute(
            receipt.insert().values(
                operation_id=operation, request_digest=signature, target_id=key, created_at=now()
            )
        )
        return {"revision": record["revision"]}


@dataclass
class ReviewScope:
    record: dict
    proposal: dict
    refs: dict
    signature: str


def _segments(record, selected):
    found = [item for item in record["segments"] if item["id"] in selected]
    if len(found) != len(selected):
        raise WorkspaceConflict("选段已变动或不属于本轮。")
    return {f"s{i}": s for i, s in enumerate(found, 1)}


def _discussion(record):
    # 历史回看保留原讨论。撤回、更正后，旧发言与基于旧依据的答复不再作为新输入。
    blocked = {f["source"] for f in record["fragments"] if f.get("retired")}
    events = []
    for item in record["activity"]:
        if item["id"] in blocked or item.get("result", {}).get("changes"):
            events.clear()
        elif item["mode"] == "review_discuss":
            events.append(item)
    return [
        dict(ref=f"d{i}", role="user", text=event["goal"]) for i, event in enumerate(events[-8:], 1)
    ]


async def preparation(store, conn, mode, raw):
    item = Binding.model_validate(raw)
    detail = await get_round(store, conn, item.round_id)
    record = await _read(store, conn, item.round_id)
    if (detail["revision"], record["revision"]) != (item.round_revision, item.revision):
        raise WorkspaceConflict("面试安排或材料已更新。请先重开核对，已发请求可能计费。")
    if len(set(item.selected)) != len(item.selected):
        raise JobInputError("请勿重复选择同一材料。")
    refs = {}
    if mode == "session_prep":
        options = await _options(store, conn, detail)
        if "job" not in item.selected or set(item.selected) - options.keys():
            raise WorkspaceConflict("本场岗位或所选资料已变化，请重新核对。")
        chosen = [(key, options[key]) for key in item.selected]
        if item.experience:
            chosen.append(
                ("example", dict(kind="experience", label="本次提供的面经", text=item.experience))
            )
        sources = []
        for i, (key, s) in enumerate(chosen, 1):
            if s["kind"] == "resume":
                file, path = await store.get_file(key)
                text = await asyncio.to_thread(read_resume, path, file["name"])
            else:
                text = s["text"]
            ref = f"p{i}"
            refs[ref] = dict(id=key, kind=s["kind"], label=s["label"])
            sources.append(dict(ref=ref, kind=s["kind"], text=text))
        data = {"sources": sources, "goal": item.goal or None}
    else:
        inputs = _segments(record, item.selected)
        segments = []
        for ref, seg in inputs.items():
            refs[ref] = dict(id=seg["id"], kind=seg["kind"])
            segments.append(
                {k: v for k, v in seg.items() if k not in ("recording_id", "id")} | {"ref": ref}
            )
        data = dict(
            segments=segments,
            partial=not (item.whole and segments and len(segments) == len(record["segments"])),
        )
        if item.include_discussion and mode != "review_outline":
            data["discussion"] = _discussion(record)
        if mode == "review_report":
            if not item.requested:
                raise JobInputError("请先明确选择制作报告。")
            data["requested"] = True
        if mode == "review_discuss":
            memories = []
            if item.include_memories:
                for i, (key, note) in enumerate(_active(record).items(), 1):
                    ref = f"m{i}"
                    refs[ref] = dict(id=key, kind=note["kind"])
                    memories.append(dict(ref=ref, kind=note["kind"], quote=note["text"]))
            data.update(goal=item.goal, memories=memories)
    return data, ReviewScope(record, data, refs, digest(detail["job_revision"], refs))


async def _memory_changes(store, conn, scope, key, at, result):
    record = scope.record
    project = record["round_id"]
    workspace = await MemoryStore(store, conn).workspace_id()

    def source(id, when, text):
        return Source(
            key=Version(workspace=workspace, project=project, source=id, revision=1),
            question=project,
            at=datetime.fromisoformat(when),
            origin="user",
            text=text,
        )

    user = source(key, at, scope.proposal["goal"])
    active = _active(record)
    events = {e["id"]: e for e in record["activity"]}
    sources = {key: user}
    spans, notes = {}, []
    for previous in scope.proposal["memories"]:
        ref = previous["ref"]
        f = active[scope.refs[ref]["id"]]
        event = events[f["source"]]
        old = source(f["source"], event["created_at"], event["goal"])
        sources[f["source"]] = old
        span = Span(key=old.key, start=f["start"], end=f["end"])
        notes.append(Note(ref=span, at=old.at, question=project, kind=f["kind"], quote=f["text"]))
        spans[ref] = span
    task = Task(
        request_id=key,
        workspace=workspace,
        project=project,
        question=project,
        purpose="project",
        goal=user.text,
        current=user.key,
        allowed=frozenset(s.key for s in sources.values()),
        sendable=frozenset([user.key, *spans.values()]),
        window_chars=60000,
    )
    plan = memory_plan(prepare(task, sources.values(), notes=notes), scope.proposal, result, spans)
    new = {}
    for note in plan.notes:
        new[note.ref] = _remember(record, key, note.kind, user.text, note.ref.start, note.ref.end)
    mapped = {span: scope.refs[ref]["id"] for ref, span in spans.items()}
    for change in plan.changes:
        _retire(record, mapped[change.target], change.action, key, new.get(change.replacement))


async def save_result(store, conn, scope, mode, key, result):
    at = now()
    record = scope.record
    if mode == "review_discuss":
        try:
            await _memory_changes(store, conn, scope, key, at, result)
        except (KeyError, ValueError):
            raise WorkspaceConflict(
                "复盘经验与本次原话不符，未采用。可能已计费，没有自动重发。"
            ) from None
    # 不缓存整份外发简历或旧经验。只保存本轮产出、出处与发言，片段从本人发言读取。
    answer = {k: v for k, v in result.items() if k not in ("notes", "changes")}
    if result.get("changes"):
        answer["changes"] = [c["action"] for c in result["changes"]]
    record["activity"].append(
        dict(
            id=key,
            mode=mode,
            goal=scope.proposal.get("goal") or "",
            refs=scope.refs,
            result=answer,
            created_at=at,
        )
    )
    await _write(store, conn, record)
