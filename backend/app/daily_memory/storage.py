"""同一工作区内的原话、片段偏移和归纳版本。不持久化第二份模型输入。"""

from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

import sqlalchemy as sa

from app.agent.assistant.memory import Note, Source, Span, Version
from app.agent.assistant.memory.batch import Batch
from app.agent.assistant.memory.deep import Prior
from app.workspace.store import WorkspaceConflict, now

PRIORITIES = ("low", "normal", "high", "urgent")


@dataclass
class Snapshot:
    workspace: str
    sources: dict[str, Source]
    pending: list[Source]
    notes: dict[Span, Note]
    ids: dict[Span, str]
    prior: list[Prior]
    changed: list[Span]
    comparisons: list[Span]
    priorities: dict[str, str]

    def view(self):
        queued = {p.key.source for p in self.pending}
        return dict(
            sources=[
                dict(
                    id=s.key.source,
                    revision=s.key.revision,
                    at=s.at.isoformat(),
                    text=s.text,
                    pending=s.key.source in queued,
                    priority=self.priorities[s.key.source],
                )
                for s in reversed(self.sources.values())
            ],
            notes=[
                dict(
                    id=self.ids[r],
                    revision=r.key.revision,
                    text=n.quote,
                    kind=n.kind,
                    source_id=r.key.source,
                    start=r.start,
                    end=r.end,
                )
                for r, n in reversed(self.notes.items())
            ],
            insights=[
                dict(
                    id=i.key,
                    revision=i.revision,
                    text=i.text,
                    level=i.level,
                    source_ids=list(dict.fromkeys(r.key.source for r in i.refs)),
                    note_ids=[self.ids[r] for r in i.refs],
                )
                for i in self.prior
            ],
        )


class Records:
    def __init__(self, store, conn):
        self.conn = conn
        tables = store.tables
        self.workspace = tables["library_scope"]
        self.grant = tables["daily_grant"]
        self.call = tables["daily_call"]
        self.source = tables["daily_source"]
        self.note = tables["daily_note"]
        self.insight = tables["daily_insight"]

    async def permission(self):
        return (await self.conn.execute(sa.select(self.grant))).one()

    async def change_version(self):
        await self.conn.execute(self.grant.update().values(version=self.grant.c.version + 1))

    async def used(self, day):
        return await self.conn.scalar(
            sa.select(sa.func.count()).where(self.call.c.day == day, ~self.call.c.extra)
        )

    async def extras(self, day):
        return await self.conn.scalar(
            sa.select(sa.func.count()).where(self.call.c.day == day, self.call.c.extra)
        )

    async def counts(self, scope):
        # 后台轮询只按当前授权读队列和增量计数，不加载历史正文。
        s, n = self.source.c, self.note.c
        rank = sa.case({p: i for i, p in enumerate(PRIORITIES)}, value=s.priority, else_=1)
        count, chars, latest, highest = (
            await self.conn.execute(
                sa.select(
                    sa.func.count(),
                    sa.func.sum(sa.func.length(s.text)),
                    sa.func.max(s.at),
                    sa.func.max(rank),
                ).where(s.scope == scope, s.pending, s.text.is_not(None))
            )
        ).one()
        changed, reflect = (
            await self.conn.execute(
                sa.select(
                    sa.func.count(), sa.func.max(sa.func.coalesce(n.deep_requested, True))
                ).where(
                    n.source_id == s.id,
                    n.revision == s.revision,
                    s.scope == scope,
                    s.text.is_not(None),
                    n.status == "active",
                    ~n.reflected,
                )
            )
        ).one()
        priority = PRIORITIES[highest] if count else "normal"
        return count, chars, latest, priority, changed, bool(reflect)

    async def read(self, scope=None):
        space = await self.conn.scalar(sa.select(self.workspace.c.id))
        s, n = self.source.c, self.note.c
        query = sa.select(self.source).where(s.text.is_not(None)).order_by(s.at, s.ordinal)
        if scope is not None:
            query = query.where(s.scope == scope)
        sources, pending, priorities = {}, [], {}
        for row in await self.conn.execute(query):
            key = Version(workspace=space, project="daily", source=row.id, revision=row.revision)
            source = Source(
                key=key, origin="user", at=datetime.fromisoformat(row.at), text=row.text
            )
            sources[row.id] = source
            priorities[row.id] = row.priority
            if row.pending:
                pending.append(source)
        notes, ids, refs, changed, comparisons = {}, {}, {}, [], []
        query = (
            sa.select(self.note)
            .where(
                n.status == "active",
                n.source_id == s.id,
                n.revision == s.revision,
                s.text.is_not(None),
            )
            .order_by(s.at, s.ordinal, n.start)
        )
        if scope is not None:
            query = query.where(s.scope == scope)
        for row in await self.conn.execute(query):
            source = sources[row.source_id]
            ref = Span(key=source.key, start=row.start, end=row.end)
            notes[ref] = Note(
                ref=ref,
                kind=row.kind,
                at=source.at,
                question=None,
                quote=source.text[row.start : row.end],
            )
            ids[ref], refs[row.id] = row.id, ref
            if not row.reflected:
                changed.append(ref)
            elif not row.supported:
                comparisons.append(ref)
        i = self.insight.c
        prior = []
        for row in await self.conn.execute(
            sa.select(self.insight).where(i.status == "active").order_by(i.at.desc(), i.id)
        ):
            if refs.keys() >= set(row.note_ids):
                prior.append(
                    Prior(
                        key=row.id,
                        revision=row.revision,
                        level=row.level,
                        text=row.text,
                        refs=tuple(refs[k] for k in row.note_ids),
                    )
                )
        return Snapshot(
            space, sources, pending, notes, ids, prior, changed, comparisons, priorities
        )

    async def retire(self, keys, status, operation=None):
        if not keys:
            return
        table = self.note
        await self.conn.execute(
            table.update()
            .where(table.c.id.in_(keys), table.c.status == "active")
            .values(status=status, changed_by=operation)
        )
        table = self.insight
        affected = [
            r.id
            for r in await self.conn.execute(
                sa.select(table.c.id, table.c.note_ids).where(table.c.status == "active")
            )
            if not keys.isdisjoint(r.note_ids)
        ]
        if affected:
            await self.conn.execute(
                table.update().where(table.c.id.in_(affected)).values(status="invalid", text=None)
            )

    async def edit(self, grant, item):
        stale = WorkspaceConflict("这条记忆已变化，请重新核对。")
        table = getattr(self, item.type)
        row = (
            await self.conn.execute(
                sa.select(table).where(table.c.id == item.id, table.c.revision == item.revision)
            )
        ).one_or_none()
        if not row or (item.type != "source" and row.status != "active"):
            raise stale
        if item.type == "source":
            if row.text is None:
                raise stale
            keys = set(
                await self.conn.scalars(
                    sa.select(self.note.c.id).where(
                        self.note.c.source_id == item.id, self.note.c.status == "active"
                    )
                )
            )
            await self.retire(keys, item.action)
            fresh = item.action == "correct" and grant.enabled
            await self.conn.execute(
                table.update()
                .where(table.c.id == item.id)
                .values(
                    revision=item.revision + 1,
                    text=item.text,
                    at=now(),
                    pending=fresh,
                    priority="urgent" if fresh else "normal",
                    urgent=fresh,
                    operation_id=None,
                    scope=grant.scope if fresh else "",
                )
            )
        elif item.type == "note":
            await self.retire({item.id}, "delete")
        else:
            await self.conn.execute(
                table.update().where(table.c.id == item.id).values(status="deleted", text=None)
            )
        await self.change_version()

    async def apply(self, state, req, outcome, operation, *, reflect=None):
        if isinstance(req, Batch):
            cursor, plan = outcome
            # 高优先级批次可能跳过排队较早的原话，只消费实际送审且通过核验的来源。
            processed = [p.span.key.source for p in req.packet.pieces if p.kind is None]
            if len(processed) != cursor - req.cursor:
                raise WorkspaceConflict("整理范围已变化。")
            for item in plan.changes:
                await self.retire({state.ids[item.target]}, item.action, operation)
            for n in plan.notes:
                r = n.ref
                await self.conn.execute(
                    self.note.insert().values(
                        id=uuid4().hex,
                        source_id=r.key.source,
                        revision=r.key.revision,
                        start=r.start,
                        end=r.end,
                        kind=n.kind,
                        operation_id=operation,
                        status="active",
                        reflected=False,
                        deep_requested=reflect,
                        supported=False,
                    )
                )
            await self.conn.execute(
                self.source.update()
                .where(self.source.c.id.in_(processed))
                .values(pending=False, operation_id=operation)
            )
        else:
            for edit in outcome:
                old, new = edit.previous, edit.proposed
                if old:
                    await self.conn.execute(
                        self.insight.update()
                        .where(
                            self.insight.c.id == old.key, self.insight.c.revision == old.revision
                        )
                        .values(status="revised" if new else "withdrawn", text=None)
                    )
                if new:
                    keys = [state.ids[r] for r in new.refs]
                    await self.conn.execute(
                        self.insight.insert().values(
                            id=old.key if old else uuid4().hex,
                            revision=old.revision + 1 if old else 1,
                            operation_id=operation,
                            level=new.level,
                            text=new.text,
                            note_ids=keys,
                            status="active",
                            at=now(),
                        )
                    )
                    await self.conn.execute(
                        self.note.update().where(self.note.c.id.in_(keys)).values(supported=True)
                    )
            await self.conn.execute(
                self.note.update()
                .where(self.note.c.id.in_([state.ids[r] for r in req.changed]))
                .values(reflected=True)
            )
        await self.change_version()
