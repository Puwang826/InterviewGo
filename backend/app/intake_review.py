"""首次导入的本机回顾、单次评估取材和本人确认的求职概况。"""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from app.agent.assistant.memory import Note, Source, Span, Version
from app.api import Input, Ready
from app.daily_memory.storage import Records
from app.intake_sources import catalog, read_selected, read_source, recommendation_inputs, revisions
from app.prep.scope import digest
from app.workspace import WorkspaceConflict
from app.workspace.store import JobInputError, now

router = APIRouter(prefix="/api/v1/intake")
STALE = "求职概况已变化，请重新打开核对。"
type Depth = Literal["quick", "deep"]
# 建议轮数、最多已答问题、推荐文本量、推荐段数。本人改选仍按总授权核对。
PROFILES = {"quick": (3, 5, 12000, 90), "deep": (6, 10, 24000, 135)}


class Original(BaseModel):
    # 与原文逐字比对，不能先裁掉两端空格或换行。
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=128)
    revision: str


class Material(Original):
    text: str = Field(min_length=1, max_length=60000)
    start: int | None = Field(default=None, ge=0, strict=True)
    end: int | None = Field(default=None, gt=0, strict=True)
    reason: str = Field(default="", max_length=1000)


class Recommend(Input):
    mode: Depth


class Reply(Input):
    question: str = Field(max_length=1000)
    text: str = Field(min_length=1, max_length=60000)
    correction: StrictBool


class Selection(Input):
    revision: int = Field(ge=0, strict=True)
    materials: list[Material] = Field(max_length=200)
    replies: list[Reply] = Field(default_factory=list, max_length=20)
    mode: Depth | None = None
    finish: StrictBool = False


class Revision(Input):
    revision: int = Field(ge=0, strict=True)


class Edit(Input):
    index: int = Field(ge=0, strict=True)
    text: str | None = Field(min_length=1, max_length=1000)


class Confirm(Revision):
    request_id: UUID
    assessment: dict
    selected: list[Edit] = Field(max_length=5)
    arrange: list[Original] = Field(default_factory=list, max_length=200)


class Modify(Revision):
    changes: list[Edit] = Field(min_length=1, max_length=5)


@router.get("/catalog")
async def materials(service: Ready):
    async with service.store.transaction() as conn:
        return {"items": await catalog(service.store, conn)}


@router.get("/source/{source_id}")
async def material(service: Ready, source_id: str):
    async with service.store.transaction() as conn:
        return await read_source(service.store, conn, source_id)


def _locate(original: dict, part: Material) -> tuple[int, int]:
    text, excerpt = original["text"], part.text
    start, end = part.start, part.end
    if start is None and end is None:
        start = text.find(excerpt)
        if start < 0 or text.find(excerpt, start + 1) >= 0:
            raise WorkspaceConflict("原文已变化或这段文字出现多次，请在原文中重新选段。未发送。")
        end = start + len(excerpt)
    if (
        start is None
        or end is None
        or not excerpt.strip()
        or end != start + len(excerpt)
        or text[start:end] != excerpt
        or (original["kind"] == "jobs" and text != excerpt)
    ):
        raise WorkspaceConflict("原文与选段不一致，请重新选择。未发送。")
    return start, end


def _reserve_span(spans, key, start, end):
    used = spans.setdefault(key, [])
    if any(start < right and left < end for left, right in used):
        raise JobInputError("同一份资料里有选段重叠，请保留一份。未发送。")
    used.append((start, end))


@router.post("/recommend")
async def recommendations(service: Ready, item: Recommend):
    from app.intake_sampling import recommend

    target, limit, chars, count = PROFILES[item.mode]
    async with service.store.transaction() as conn:
        items, originals = await recommendation_inputs(service.store, conn)
    proposals = await asyncio.to_thread(
        recommend, list(originals.values()), mode=item.mode, max_chars=chars, max_parts=count
    )
    parts, spans = [], {}
    for proposed in proposals:
        source = originals[proposed["id"]]
        a, b = proposed["start"], proposed["end"]
        text = source["text"][a:b]
        part = Material(
            id=source["id"],
            revision=source["revision"],
            text=text,
            start=a,
            end=b,
            reason=proposed["reason"],
        )
        _reserve_span(spans, part.id, *_locate(source, part))
        parts.append(part)
    return dict(items=items, parts=parts, mode=item.mode, target=target, limit=limit)


@dataclass(frozen=True)
class Scope:
    revision: int
    signature: dict
    excerpts: dict[str, str]
    finish: bool


def _quotes(result):
    for item in [*result["findings"], result["priority"], *result["memories"]]:
        yield from item["evidence"]


def attach_sources(result, scope):
    for quote in _quotes(result):
        ref = quote["ref"]
        source = scope.signature[ref]
        quote.update(source)
        if "start" in source:
            # Agent 已核验这段引文在选段中唯一。仅在本机换算到原件的绝对位置。
            offset = source["start"] + scope.excerpts[ref].index(quote["quote"])
            quote.update(start=offset, end=offset + len(quote["quote"]))
    if scope.finish:
        result["question"] = None


async def _current(store, conn, revision=None):
    table = store.tables["intake_record"]
    row = (await conn.execute(table.select().where(table.c.id == 1))).one()
    if revision is not None and row.revision != revision:
        raise WorkspaceConflict(STALE)
    return row


async def prepare(store, conn, payload):
    try:
        chosen = Selection.model_validate(payload)
    except ValidationError:
        raise JobInputError(
            "请核对资料和补充内容的长度，单次最多 200 段、六万字。未发送。"
        ) from None
    await _current(store, conn, chosen.revision)
    if not 1 <= len(chosen.materials) + len(chosen.replies) <= 200:
        raise JobInputError("请为本次评估选择 1 至 200 段内容。未发送。")
    sources, mapping = [], {}
    asked = [reply.question for reply in chosen.replies if reply.question]
    if chosen.mode and len(asked) > PROFILES[chosen.mode][1]:
        raise JobInputError("已达到本次了解的提问上限，请核对已有结果。未发送。")
    originals = await read_selected(store, conn, {part.id for part in chosen.materials})
    spans = {}
    for part in chosen.materials:
        item = originals[part.id]
        if not item["available"] or item["revision"] != part.revision:
            raise WorkspaceConflict("资料已变化，请重选后再核对。未发送。")
        start, end = _locate(item, part)
        _reserve_span(spans, part.id, start, end)
        ref = f"s{len(sources) + 1}"
        sources.append(dict(ref=ref, kind=item["kind"], text=part.text))
        mapping[ref] = dict(
            source_id=part.id, revision=part.revision, label=item["label"], start=start, end=end
        )
    for i, answer in enumerate(chosen.replies, 1):
        ref = f"s{len(sources) + 1}"
        kind = "correction" if answer.correction else "answer"
        sources.append(dict(ref=ref, kind=kind, text=answer.text))
        label = "本人纠正" if answer.correction else "本人补充"
        mapping[ref] = dict(label=f"{label} · 第 {i} 次")
        if chosen.mode and answer.question:
            sources[-1]["question"] = answer.question
    data = dict(sources=sources, asked=asked)
    finish = chosen.finish
    if chosen.mode:
        finish |= len(asked) == PROFILES[chosen.mode][1]
        data.update(depth=chosen.mode, finish=finish)
    return data, Scope(chosen.revision, mapping, {s["ref"]: s["text"] for s in sources}, finish)


async def _mark_changes(store, conn, body):
    refs = [q for q in _quotes(body) if "source_id" in q]
    current = await revisions(store, conn, {q["source_id"] for q in refs})
    for q in refs:
        if current.get(q["source_id"]) != q["revision"]:
            q["stale"] = True
    for memory in body["memories"]:
        if any(q.get("stale") for q in memory["evidence"]):
            memory["stale"] = True
    return any(q.get("stale") for q in refs)


@router.get("/record")
async def record(service: Ready):
    store = service.store
    async with store.transaction() as conn:
        row = await _current(store, conn)
        if row.body:
            await _mark_changes(store, conn, row.body)
        return dict(revision=row.revision, assessment=row.body, updated_at=row.updated_at)


async def _write(store, conn, revision, body):
    table = store.tables["intake_record"]
    at = now()
    changed = await conn.execute(
        table.update()
        .where(table.c.id == 1, table.c.revision == revision)
        .values(revision=revision + 1, body=body, updated_at=at)
    )
    if changed.rowcount != 1:
        raise WorkspaceConflict(STALE)
    # 令已读取旧概况的前台任务重新核对，不改授权、队列或额度。
    await Records(store, conn).change_version()
    return dict(revision=revision + 1, assessment=body, updated_at=at)


def _edit(body, edits, *, choosing):
    previous = body["memories"]
    changes = {e.index: e.text for e in edits}
    if len(changes) != len(edits) or any(i >= len(previous) for i in changes):
        raise JobInputError("请重新核对选中的记录。")
    saved = []
    for i, memory in enumerate(previous):
        if i not in changes:
            if not choosing:
                saved.append(memory)
            continue
        if changes[i] is not None:
            if memory.get("stale"):
                raise WorkspaceConflict("这条记录的来源已变化，请重新评估。")
            if changes[i] != memory["text"]:
                memory.update(text=changes[i], edited=True)
            saved.append(memory)
    body["memories"] = saved


@router.put("/record")
async def confirm(service: Ready, item: Confirm):
    store = service.store
    tasks = store.tables["semantic_task"]
    key = str(item.request_id)
    async with store.transaction(write=True) as conn:
        await _current(store, conn, item.revision)
        check = await conn.scalar(
            tasks.select()
            .with_only_columns(tasks.c.assessment_digest)
            .where(tasks.c.id == key, tasks.c.mode == "assessment", tasks.c.state == "delivered")
        )
        if not check or check != digest(key, item.revision, item.assessment):
            raise WorkspaceConflict("不能核对原评估，请重新查看结果。")
        if await _mark_changes(store, conn, item.assessment):
            raise WorkspaceConflict("评估所用的资料已变化，请重新选择。")
        _edit(item.assessment, item.selected, choosing=True)
        prepared = []
        if item.arrange:
            from app.intake_prep import prepare_entries

            ids = {source.id for source in item.arrange}
            if len(ids) != len(item.arrange) or any(i.startswith("job:") for i in ids):
                raise JobInputError("整理备面时请选择不重复的简历或资料。")
            originals = await read_selected(store, conn, ids)
            for picked in item.arrange:
                source = originals[picked.id]
                if not source["available"] or source["revision"] != picked.revision:
                    raise WorkspaceConflict("整理用的原件已变化，未保存。请重新核对。")
            prepared = await prepare_entries(store, conn, [originals[p.id] for p in item.arrange])
        saved = await _write(store, conn, item.revision, item.assessment)
        return saved | {"prepared": prepared}


@router.patch("/record")
async def modify(service: Ready, item: Modify):
    store = service.store
    async with store.transaction(write=True) as conn:
        row = await _current(store, conn, item.revision)
        if not row.body:
            raise WorkspaceConflict(STALE)
        await _mark_changes(store, conn, row.body)
        _edit(row.body, item.changes, choosing=False)
        return await _write(store, conn, item.revision, row.body)


@router.delete("/record")
async def delete(service: Ready, item: Revision):
    async with service.store.transaction(write=True) as conn:
        return await _write(service.store, conn, item.revision, None)


async def include_confirmed(store, conn, state) -> dict[Span, str]:
    """仅在获准前台查找时投影本人确认的条目。绝不加入后台整理队列。"""
    confirmed = {}
    row = await _current(store, conn)
    if not row.body or not row.body["memories"]:
        return confirmed
    await _mark_changes(store, conn, row.body)
    at = datetime.fromisoformat(row.updated_at)
    for i, memory in enumerate(row.body["memories"]):
        if memory.get("stale"):
            continue
        text = memory["text"]
        key = Version(
            workspace=state.workspace,
            project="daily",
            source=f"intake-{row.revision}-{i}",
            revision=row.revision,
        )
        source = Source(key=key, at=at, origin="user", text=text)
        ref = Span(key=key, start=0, end=len(text))
        kind = "preference" if memory["kind"] in {"goal", "preference", "plan"} else "personal"
        state.sources[key.source] = source
        state.notes[ref] = Note(ref=ref, kind=kind, at=at, question=None, quote=text)
        confirmed[ref] = memory["kind"]
    return confirmed
