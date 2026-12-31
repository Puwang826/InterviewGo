"""只保存单题进度、归纳版本与 M1 片段编号。引用正文每次回到原话读取。"""

from dataclasses import dataclass

import sqlalchemy as sa

from app.agent.assistant.memory import Change, Note, Source, Span
from app.agent.assistant.memory.deep import Prior
from app.workspace.store import WorkspaceConflict, now

from .records import Records, find_question, uid


@dataclass
class LearningState:
    workspace: str
    project: str
    question: dict
    cursor: int
    pending: list[Source]
    sources: dict[str, Source]
    notes: dict[Span, Note]
    ids: dict[Span, str]
    changes: list[Change]
    changed: list[Span]
    comparisons: list[Span]
    prior: list[Prior]

    def evidence(self, span):
        note = self.notes[span]
        return dict(
            text=note.quote,
            kind=note.kind,
            at=note.at.isoformat(),
            turn_id=span.key.source,
            start=span.start,
            end=span.end,
            revision=span.key.revision,
        )

    def view(self):
        return dict(
            pending=len(self.pending),
            changed=len(self.changed),
            insights=[
                dict(
                    id=p.key,
                    revision=p.revision,
                    level=p.level,
                    text=p.text,
                    evidence=[self.evidence(ref) for ref in p.refs],
                )
                for p in self.prior
            ],
        )


async def read_state(repo: Records, project: dict, question_id: str) -> LearningState:
    q = find_question(project, question_id)
    log = repo.store.tables["prep_learning"]
    cursor, ordinal, reviewed = 0, -1, set()
    for step in await repo.conn.execute(sa.select(log).where(log.c.question_id == question_id)):
        if step.cursor is not None and step.cursor > cursor:
            cursor, ordinal = step.cursor, step.last_ordinal
        reviewed.update(step.reflected)

    # M1 原件、变更和摘要遮蔽沿用同一个读取口径。条目左侧的手动纠正
    # 另有原文位置，不重发相交片段，也不擅自将条目补充转为本题原话。
    memory = repo.fragments
    sources, available, changes = await memory.snapshot_by_id(project, question_id)
    by_turn = {s.key.source: s for s in sources}
    replaced = [
        part
        for row in project["sources"]
        if row["kind"] == "correction"
        for part in row.get("replaces", [])
    ]
    replaced_ids = {part["source"] for part in replaced}
    blocked = set(q["blocked_turns"]) | replaced_ids
    pending = [
        by_turn[t["id"]]
        for t in q["turns"]
        if t["ordinal"] > ordinal and t["id"] not in blocked and t["id"] in by_turn
    ]
    ids = {}
    notes = {}
    # 以精确的原件版本及区间连接原有 M1 编号，避免相同短句之间误配。
    for key, n in available.items():
        ref = n.ref
        if key in replaced_ids or any(
            part["source"] == ref.key.source and part["start"] < ref.end and ref.start < part["end"]
            for part in replaced
        ):
            continue
        ids[ref] = key
        notes[ref] = n

    valid = {key: ref for ref, key in ids.items() if by_turn[ref.key.source].origin == "user"}
    table = repo.store.tables["prep_insight"]
    query = (
        sa.select(table)
        .where(table.c.question_id == question_id)
        .order_by(table.c.created_at.desc(), table.c.id)
    )
    records = (await repo.conn.execute(query)).all()
    # 曾支持任何归纳的原话不走补充通道，尤其不能重建用户已经停用或删除的认识。
    unused = reviewed.difference(k for row in records for k in row.fragment_ids)
    prior = [
        Prior(
            key=r.id,
            revision=r.revision,
            level=r.level,
            text=r.text,
            refs=tuple(valid[k] for k in r.fragment_ids),
        )
        for r in records
        if r.status == "active"
        and r.text
        and r.fragment_ids
        and valid.keys() >= set(r.fragment_ids)
    ]
    return LearningState(
        await memory.workspace_id(),
        project["id"],
        q,
        cursor,
        pending,
        by_turn,
        notes,
        ids,
        changes,
        [ref for key, ref in valid.items() if key not in reviewed],
        [ref for key, ref in valid.items() if key in unused][-4:],
        prior,
    )


async def revise_insights(repo, state, edits, operation):
    table = repo.store.tables["prep_insight"]
    for edit in edits:
        old, new = edit.previous, edit.proposed
        if old:
            result = await repo.conn.execute(
                table.update()
                .where(
                    table.c.question_id == state.question["id"],
                    table.c.id == old.key,
                    table.c.revision == old.revision,
                    table.c.status == "active",
                )
                .values(status="revised" if new else "withdrawn")
            )
            if result.rowcount != 1:
                raise WorkspaceConflict("本题归纳已更新，请重新核对。")
        if new:
            await repo.conn.execute(
                table.insert().values(
                    id=old.key if old else uid(),
                    revision=old.revision + 1 if old else 1,
                    question_id=state.question["id"],
                    operation_id=operation,
                    level=new.level,
                    text=new.text,
                    fragment_ids=[state.ids[ref] for ref in new.refs],
                    status="active",
                    created_at=now(),
                )
            )


async def retire(repo, project, item):
    state = await read_state(repo, project, item.question_id)
    if not any(p.key == item.id and p.revision == item.insight_revision for p in state.prior):
        raise WorkspaceConflict("该归纳已改变或失效，请重新核对。")
    table = repo.store.tables["prep_insight"]
    stmt = table.update().where(table.c.id == item.id, table.c.question_id == item.question_id)
    if item.action == "delete":
        # 同一归纳的历史版本一同清掉，原发言和本人已核对的片段不受影响。
        stmt = stmt.values(status="deleted", text=None)
    else:
        stmt = stmt.where(table.c.revision == item.insight_revision).values(status="disabled")
    await repo.conn.execute(stmt)
    return await repo.bump(project, project["current_id"])
