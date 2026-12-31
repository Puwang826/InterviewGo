"""备面片段使用原发言作唯一原文。所有读写均沿用调用者的工作区事务。"""

import re
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
from uuid import uuid4

import sqlalchemy as sa

from app.agent.assistant.memory import (
    Change,
    Hypothesis,
    HypothesisChange,
    Note,
    Source,
    Span,
    Use,
    Version,
)
from app.workspace.store import JobInputError, WorkspaceConflict, now


def _check(condition) -> None:
    if not condition:
        raise WorkspaceConflict("经验或来源已改变，请重新打开本题核对。")


def _version(workspace: str, project_id: str, turn_id: str, revision: int = 1) -> Version:
    # 发言不可原地修改。更正产生一个新来源，原讨论保留原归属。
    return Version(workspace=workspace, project=project_id, source=turn_id, revision=revision)


def _source(workspace: str, project_id: str, turn: dict) -> Source:
    return Source(
        key=_version(workspace, project_id, turn["id"]),
        question=turn["question_id"],
        origin="trial" if turn["style"] == "try" else "user",
        at=datetime.fromisoformat(turn["created_at"]),
        text=turn["text"],
    )


def _digest(source: Source) -> str:
    return sha256(source.text.encode()).hexdigest()


def _note(source: Source, ref: Span, kind: str) -> Note:
    _check(ref.key == source.key and ref.end <= len(source.text))
    _check(source.origin != "trial" or kind == "difficulty")
    return Note(
        ref=ref,
        kind=kind,
        quote=source.text[ref.start : ref.end],
        at=source.at,
        question=source.question,
    )


class _History:
    """用本地编号关联精确出处。已删除片段也保留区间，禁止整轮回退。"""

    def __init__(self, workspace, project_id, fragments, changes, hypotheses):
        self.fragments = {row.id: row for row in fragments}
        self.spans = {
            f.id: Span(
                key=_version(workspace, project_id, f.turn_id, f.revision), start=f.start, end=f.end
            )
            for f in fragments
        }
        self.retired = {}
        self.changes = []
        self.blocked = {f.turn_id for f in fragments}
        self.hypotheses = {row.question_id: row for row in hypotheses}
        self.blocked.update(row.feedback_turn_id for row in hypotheses if row.feedback_turn_id)
        for row in changes:
            evidence = None
            if row.evidence_turn_id:
                self.blocked.add(row.evidence_turn_id)
                evidence = Span(
                    key=_version(
                        workspace, project_id, row.evidence_turn_id, row.evidence_revision
                    ),
                    start=row.evidence_start,
                    end=row.evidence_end,
                )
            self.changes.append(
                Change(
                    action=row.action,
                    target=self.spans[row.target_id],
                    replacement=self.spans[row.replacement_id] if row.replacement_id else None,
                    evidence=evidence,
                )
            )
            self.retired[row.target_id] = row.action

    def active(self, sources: dict[str, Source]) -> dict[str, Note]:
        result = {}
        for key, row in self.fragments.items():
            if key in self.retired or row.turn_id not in sources:
                continue
            source = sources[row.turn_id]
            if row.source_digest == _digest(source) and row.revision == source.key.revision:
                result[key] = _note(source, self.spans[key], row.kind)
        return result

    def remaining(self, sources: dict[str, Source], active: dict[str, Note]) -> list[Span]:
        """只开放与已摘录内容完全分句的本人原话。少发一段也不拼接上下文。"""
        unavailable = {r.feedback_turn_id for r in self.hypotheses.values()}
        for c in self.changes:
            unavailable.update(
                s.key.source for s in (c.target, c.evidence, c.replacement) if s is not None
            )
        by_turn = defaultdict(list)
        for key, row in self.fragments.items():
            if key not in active:
                unavailable.add(row.turn_id)
            else:
                by_turn[row.turn_id].append(active[key].ref)
        pending = []
        for turn, known in by_turn.items():
            if turn in unavailable or sources[turn].origin != "user":
                continue
            source = sources[turn]
            for m in re.finditer(r"[^。！？!?\r\n]+[。！？!?]*", source.text):
                raw = m.group()
                start = m.start() + len(raw) - len(raw.lstrip())
                end = m.start() + len(raw.rstrip())
                if start >= end or any(start < s.end and s.start < end for s in known):
                    continue
                pending.append(Span(key=source.key, start=start, end=end))
        return pending


def _prior(row, active: dict[str, Note], sources: dict[str, Source]) -> Hypothesis | None:
    # 只有每一项依据仍在原题且可核对时才允许回显。推测绝不作为 Note 返回。
    if not row or row.status != "active":
        return None
    refs = []
    for key in row.fragment_ids:
        note = active.get(key)
        if not note or note.question != row.question_id:
            return None
        if sources[note.ref.key.source].origin != "user":
            return None
        refs.append(note.ref)
    return Hypothesis(statement=row.statement, refs=tuple(refs))


class MemoryStore:
    def __init__(self, store, conn):
        self.conn = conn
        self.store = store
        self.scope = store.tables["library_scope"]
        self._workspace = None
        self.turn = store.tables["prep_turn"]
        self.legacy = store.tables["prep_memory"]
        self.fragment = store.tables["prep_fragment"]
        self.change = store.tables["prep_fragment_change"]
        self.usage = store.tables["prep_fragment_usage"]
        self.question = store.tables["prep_question"]
        self.hypotheses = store.tables["prep_hypothesis"]

    async def workspace_id(self) -> str:
        if self._workspace is None:
            ids = (await self.conn.scalars(sa.select(self.scope.c.id))).all()
            _check(len(ids) == 1 and ids[0])
            self._workspace = ids[0]
        return self._workspace

    async def _history(self, project_id, question_id=None) -> _History:
        t = self.turn.c
        scope = [t.project_id == project_id]
        if question_id is not None:
            scope.append(t.question_id == question_id)
        fragments = await self.conn.execute(
            sa.select(self.fragment)
            .join(self.turn)
            .where(*scope)
            .order_by(t.ordinal, self.fragment.c.start)
        )
        changes = await self.conn.execute(
            sa.select(self.change)
            .join(self.fragment, self.fragment.c.id == self.change.c.target_id)
            .join(self.turn, self.turn.c.id == self.fragment.c.turn_id)
            .where(*scope)
            .order_by(sa.literal_column("prep_fragment_change.rowid"))
        )
        query = (
            sa.select(self.hypotheses)
            .join(self.question)
            .where(self.question.c.project_id == project_id)
        )
        if question_id is not None:
            query = query.where(self.question.c.id == question_id)
        hypotheses = await self.conn.execute(query)
        return _History(
            await self.workspace_id(), project_id, fragments.all(), changes.all(), hypotheses.all()
        )

    async def _sources(self, project_id, question_id=None) -> dict[str, Source]:
        # 含旧手写概括的发言只走 D7，不猜引文区间，已停用时也不重新提取。
        t = self.turn.c
        query = sa.select(self.turn).where(
            t.project_id == project_id,
            t.question_id.is_not(None),
            t.role == "user",
            ~sa.exists().where(
                self.legacy.c.question_id == t.question_id, self.legacy.c.turn_id == t.id
            ),
        )
        if question_id is not None:
            query = query.where(t.question_id == question_id)
        result = {}
        workspace = await self.workspace_id()
        for turn in (await self.conn.execute(query.order_by(t.ordinal))).mappings():
            try:
                result[turn["id"]] = _source(workspace, project_id, turn)
            except ValueError:
                # 旧记录没有可核对的时间或正文时仍允许在本机回看。
                continue
        return result

    async def snapshot(
        self, project: dict, question_id: str
    ) -> tuple[list[Source], list[Note], list[Change]]:
        available, notes, changes = await self.snapshot_by_id(project, question_id)
        return available, list(notes.values()), changes

    async def snapshot_by_id(
        self, project: dict, question_id: str
    ) -> tuple[list[Source], dict[str, Note], list[Change]]:
        history = await self._history(project["id"], question_id)
        sources = await self._sources(project["id"], question_id)
        notes = history.active(sources)
        known = {note.ref.key.source for note in notes.values()}
        # 只有变更证据、所有片段已失效或来源不一致时，不能把原话当成新候选。
        available = [s for k, s in sources.items() if k in known or k not in history.blocked]
        return available, notes, history.changes

    async def hypothesis(self, project: dict, question_id: str) -> tuple[bool, Hypothesis | None]:
        """仅在本题已另获授权时使用。关闭后不能将空推测解释成允许重新提议。"""
        history = await self._history(project["id"], question_id)
        row = history.hypotheses.get(question_id)
        if not row:
            return True, None
        sources = await self._sources(project["id"], question_id)
        prior = _prior(row, history.active(sources), sources)
        return prior is not None, prior

    async def withdraw(self, project: dict, question_id: str) -> None:
        """本人直接撤回只关闭推测，不改变本人原话或反馈分类。"""
        history = await self._history(project["id"], question_id)
        row = history.hypotheses.get(question_id)
        _check(row and row.status == "active")
        await self._save_hypothesis(question_id, row, "withdrawn")

    async def _save_hypothesis(
        self,
        question_id,
        previous,
        status,
        *,
        statement=None,
        ids=(),
        feedback=None,
        confirmed=None,
    ) -> None:
        table = self.hypotheses
        fields = dict(
            status=status,
            statement=statement,
            fragment_ids=list(ids),
            feedback_turn_id=feedback.key.source if feedback else None,
            feedback_start=feedback.start if feedback else None,
            feedback_end=feedback.end if feedback else None,
            confirmed_id=confirmed,
            revision=previous.revision + 1 if previous else 1,
            updated_at=now(),
        )
        if not previous:
            await self.conn.execute(table.insert().values(question_id=question_id, **fields))
            return
        result = await self.conn.execute(
            table.update()
            .where(table.c.question_id == question_id, table.c.revision == previous.revision)
            .values(**fields)
        )
        _check(result.rowcount == 1)

    async def _update_hypothesis(
        self, question_id, history, sources, active, current, change: HypothesisChange | None
    ) -> None:
        row = history.hypotheses.get(question_id)
        if change is None:
            if row and row.status == "active" and not _prior(row, current, sources):
                await self._save_hypothesis(question_id, row, "invalidated")
            return
        prior = _prior(row, active, sources)
        action, feedback, proposed = change.action, change.feedback, change.proposed
        ids = {note.ref: key for key, note in current.items()}
        if action == "propose":
            _check(not row and not feedback)
        else:
            _check(action in {"revise", "confirm", "withdraw"} and prior and feedback)
            _check(feedback.key.source == next(reversed(sources)))
            source = sources[feedback.key.source]
            _check(source.origin == "user" and source.key == feedback.key)
            _check(source.key.source not in history.blocked)
            _check(
                feedback.end <= len(source.text)
                and source.text[feedback.start : feedback.end].strip()
            )
            _check(all(source.at >= sources[r.key.source].at for r in prior.refs))
        if action in {"confirm", "withdraw"}:
            _check(proposed is None)
            confirmed = None
            if action == "confirm":
                # 确认只关联本次新提取的偏好原话，不能把上次推测文本写成本人偏好。
                ref = change.confirmed
                _check(ref in ids and ref.key == feedback.key)
                _check(feedback.start <= ref.start and ref.end <= feedback.end)
                confirmed = ids[ref]
                _check(current[confirmed].kind == "preference" and confirmed not in active)
            else:
                _check(change.confirmed is None)
            await self._save_hypothesis(
                question_id,
                row,
                "confirmed" if confirmed else "withdrawn",
                feedback=feedback,
                confirmed=confirmed,
            )
            return

        _check(proposed and not change.confirmed)
        proposed = Hypothesis.model_validate(proposed)
        for ref in proposed.refs:
            _check(ref in ids and sources[ref.key.source].origin == "user")
        if action == "revise":
            _check(set(proposed.refs).intersection(prior.refs))
            _check(
                any(
                    ref.key == feedback.key
                    and feedback.start <= ref.start
                    and ref.end <= feedback.end
                    for ref in proposed.refs
                )
            )
        await self._save_hypothesis(
            question_id,
            row,
            "active",
            statement=proposed.statement,
            ids=[ids[r] for r in proposed.refs],
            feedback=feedback,
        )

    async def review_sources(self, ids, *, strict=True):
        if not ids:
            return {}
        from app.interviews.calendar import get_round
        from app.interviews.journal import insights

        rows = await insights(
            self.conn, self.store.tables["interview_journal"], ids=ids if strict else None
        )
        items = {}
        labels = {}
        for key in ids:
            if key not in rows:
                continue
            row = rows[key]
            ref = row["round_id"]
            if ref not in labels:
                r = await get_round(self.store, self.conn, ref)
                labels[ref] = " · ".join(filter(None, [r["company"], r["title"], r["label"]]))
            items[key] = row | {"label": labels[ref]}
        return items

    async def decorate(self, project: dict) -> None:
        questions = project["questions"]
        if not questions:
            return
        history = await self._history(project["id"])
        usages = await self.conn.execute(
            sa.select(self.usage).join(self.turn).where(self.turn.c.project_id == project["id"])
        )
        by_reply = {row.assistant_turn_id: row for row in usages}
        reviews = await self.review_sources(
            {
                used["id"][7:]
                for usage in by_reply.values()
                for used in usage.adopted
                if used["id"].startswith("review:")
            },
            strict=False,
        )
        sources = await self._sources(project["id"]) if history.fragments else {}
        notes = history.active(sources)
        by_turn = defaultdict(list)
        corrected = {c.replacement for c in history.changes if c.action == "correct"}
        remaining = defaultdict(list)
        for span in history.remaining(sources, notes):
            key = span.key.source
            remaining[key].append(
                {
                    "id": f"excerpt_{key}_{span.start}_{span.end}",
                    "turn_id": key,
                    "start": span.start,
                    "end": span.end,
                    "text": sources[key].text[span.start : span.end],
                }
            )
        for key, row in history.fragments.items():
            if history.retired.get(key) == "delete":
                continue
            note = notes.get(key)
            by_turn[row.turn_id].append(
                dict(
                    id=key,
                    turn_id=row.turn_id,
                    kind=row.kind,
                    text=note.quote if note else "",
                    corrected=note is not None and note.ref in corrected,
                    active=note is not None,
                    status=history.retired.get(key, "active" if note else "unavailable"),
                    created_at=row.created_at,
                )
            )
        for q in questions:
            q["hypothesis"] = None
            if row := history.hypotheses.get(q["id"]):
                prior = _prior(row, notes, sources)
                status = "invalidated" if row.status == "active" and not prior else row.status
                q["hypothesis"] = dict(
                    status=status,
                    statement=prior.statement if prior else "",
                    evidence=[
                        dict(kind=n.kind, text=n.quote, turn_id=n.ref.key.source)
                        for n in (notes[k] for k in row.fragment_ids)
                    ]
                    if prior
                    else [],
                )
            q["fragments"] = []
            q["unprocessed"] = []
            q["blocked_turns"] = []
            for turn in q["turns"]:
                key = turn["id"]
                q["fragments"].extend(by_turn[key])
                q["unprocessed"].extend(remaining[key])
                if key in history.blocked or key in by_reply:
                    q["blocked_turns"].append(key)
                if turn["role"] == "assistant":
                    turn["adopted"] = []
                    if usage := by_reply.get(key):
                        turn["sent_count"] = len(usage.sent_ids)
                        turn["adopted_count"] = len(usage.adopted)
                        turn["adopted"] = [
                            dict(
                                kind=n.kind,
                                text=n.quote,
                                turn_id=n.ref.key.source,
                                effect=used["effect"],
                            )
                            for used in usage.adopted
                            if (n := notes.get(used["id"])) and n.question == q["id"]
                        ]
                        for adopted in usage.adopted:
                            if adopted["id"].startswith("review:") and (
                                item := reviews.get(adopted["id"][7:])
                            ):
                                turn["adopted"].append(
                                    dict(
                                        text=item["text"],
                                        kind=item["kind"],
                                        turn_id=item["source"],
                                        effect="review",
                                        label=item["label"],
                                        round_id=item["round_id"],
                                        created_at=item["created_at"],
                                    )
                                )

    async def apply(
        self,
        project: dict,
        question_id: str,
        notes: tuple[Note, ...],
        changes: tuple[Change, ...],
        *,
        manual: bool = False,
        hypothesis: HypothesisChange | None = None,
        unprocessed: frozenset[Span] = frozenset(),
        batch_evidence: frozenset[Version] = frozenset(),
    ) -> None:
        if not notes and not changes and not hypothesis:
            return
        history = await self._history(project["id"], question_id)
        sources = await self._sources(project["id"], question_id)
        active = history.active(sources)
        permitted = (
            unprocessed.intersection(history.remaining(sources, active)) if unprocessed else ()
        )
        targets = {span: key for key, span in history.spans.items()}
        stamp = now()
        fresh = {}
        fragments = []
        for note in notes:
            ref = note.ref
            source = sources.get(ref.key.source)
            _check(
                source
                and (
                    ref.key.source not in history.blocked
                    or any(
                        span.key == ref.key and span.start <= ref.start and ref.end <= span.end
                        for span in permitted
                    )
                )
            )
            _check(_note(source, ref, note.kind) == note)
            _check(all(r.key != ref.key or r.end <= ref.start or ref.end <= r.start for r in fresh))
            fresh[ref] = uuid4().hex[:16]
            fragments.append(
                dict(
                    id=fresh[ref],
                    turn_id=ref.key.source,
                    revision=ref.key.revision,
                    source_digest=_digest(source),
                    start=ref.start,
                    end=ref.end,
                    kind=note.kind,
                    created_at=stamp,
                )
            )
        updates = []
        for change in changes:
            key = targets.pop(change.target, None)
            deleting = manual and change.action == "delete"
            _check(key in active or (deleting and key and history.retired.get(key) != "delete"))
            if change.action == "resolve" and active[key].kind != "difficulty":
                raise JobInputError("只有卡点可以标为已解决。")
            evidence = change.evidence
            if batch_evidence:
                # 批量整理只接受 checked() 已逐条核对的新增发言作变更依据。
                _check(evidence and evidence.key in batch_evidence)
            elif not manual:
                _check(evidence and evidence.key.source == next(reversed(sources)))
            if evidence:
                feedback = sources.get(evidence.key.source)
                _check(feedback and feedback.key == evidence.key and feedback.origin == "user")
                _check(feedback.key.source not in history.blocked)
                _check(feedback.at >= active[key].at and feedback.key != change.target.key)
                _check(evidence.end <= len(feedback.text))
                _check(feedback.text[evidence.start : evidence.end].strip())
            if replacement := change.replacement:
                _check(replacement in fresh and evidence and replacement.key == evidence.key)
                _check(evidence.start <= replacement.start and replacement.end <= evidence.end)
            updates.append(
                dict(
                    target_id=key,
                    action=change.action,
                    replacement_id=fresh.get(change.replacement),
                    evidence_turn_id=evidence.key.source if evidence else None,
                    evidence_revision=evidence.key.revision if evidence else None,
                    evidence_start=evidence.start if evidence else None,
                    evidence_end=evidence.end if evidence else None,
                    created_at=stamp,
                )
            )
        if fragments:
            await self.conn.execute(self.fragment.insert(), fragments)
        if updates:
            await self.conn.execute(self.change.insert(), updates)
            await self._invalidate_insights(question_id, updates)
        if hypothesis or updates:
            current = {key: n for key, n in active.items() if n.ref in targets}
            current.update((fresh[n.ref], n) for n in notes)
            await self._update_hypothesis(
                question_id, history, sources, active, current, hypothesis
            )

    async def _invalidate_insights(self, question_id, updates):
        table = self.store.tables["prep_insight"]
        retired = {u["target_id"]: u["action"] for u in updates}
        rows = await self.conn.execute(sa.select(table).where(table.c.question_id == question_id))
        for row in rows:
            lost = retired.keys() & set(row.fragment_ids)
            if not lost:
                continue
            values = {}
            if row.status == "active":
                values["status"] = "invalid"
            if any(retired[k] == "delete" for k in lost):
                values["text"] = None
            if values:
                await self.conn.execute(
                    table.update()
                    .where(table.c.id == row.id, table.c.revision == row.revision)
                    .values(**values)
                )

    async def manual(
        self,
        project: dict,
        question_id: str,
        fragment_id: str,
        action: str,
        text: str,
        *,
        new_kind: str | None = None,
    ) -> None:
        history = await self._history(project["id"], question_id)
        target = history.spans.get(fragment_id)
        if not target or action not in {"resolve", "correct", "disable", "delete"}:
            raise JobInputError("请从本题选择要处理的经验。")
        replacement = None
        notes = ()
        if action == "correct":
            if not text or not text.strip() or len(text) > 3000:
                raise JobInputError("请填写更正内容，最多 3000 字。")
            ordinal = await self.conn.scalar(
                sa.select(sa.func.max(self.turn.c.ordinal)).where(
                    self.turn.c.project_id == project["id"]
                )
            )
            turn = dict(
                id=uuid4().hex[:16],
                project_id=project["id"],
                question_id=question_id,
                role="user",
                style="correction",
                text=text,
                ordinal=ordinal + 1,
                source_ids=[],
                created_at=now(),
            )
            await self.conn.execute(self.turn.insert().values(**turn))
            source = _source(await self.workspace_id(), project["id"], turn)
            replacement = Span(key=source.key, start=0, end=len(text))
            notes = (_note(source, replacement, new_kind or history.fragments[fragment_id].kind),)
        change = Change(action=action, target=target, replacement=replacement, evidence=replacement)
        await self.apply(project, question_id, notes, (change,), manual=True)

    async def log_usage(
        self,
        project: dict,
        question_id: str,
        assistant_turn_id: str,
        sent: list[Note],
        used: list[Use],
        review_sent: tuple[str, ...] = (),
        review_used: tuple[str, ...] = (),
    ) -> None:
        t = self.turn.c
        _check(
            await self.conn.scalar(
                sa.select(t.id).where(
                    t.id == assistant_turn_id,
                    t.project_id == project["id"],
                    t.question_id == question_id,
                    t.role == "assistant",
                    t.used_memory.is_(None),
                    ~sa.exists().where(self.usage.c.assistant_turn_id == t.id),
                )
            )
        )
        history = await self._history(project["id"], question_id)
        active = history.active(await self._sources(project["id"], question_id))
        ids = {note.ref: key for key, note in active.items()}
        sent_ids = {}
        for note in sent:
            _check(note.ref in ids and active[ids[note.ref]] == note and note.ref not in sent_ids)
            sent_ids[note.ref] = ids[note.ref]
        _check(len({item.source for item in used}) == len(used))
        adopted = []
        for item in used:
            _check(item.source in sent_ids)
            key = sent_ids[item.source]
            kind = active[key].kind
            _check(
                (kind in {"personal", "team", "idea"} and item.effect == kind)
                or (kind in {"difficulty", "method"} and item.effect == "followup")
                or (kind in {"method", "preference"} and item.effect == "personalize")
            )
            adopted.append(dict(id=key, effect=item.effect))
        _check(len(set(review_used)) == len(review_used) and set(review_used) <= set(review_sent))
        if review_sent:
            await self.review_sources(review_sent)
        adopted.extend(dict(id="review:" + key, effect="review") for key in review_used)
        await self.conn.execute(
            self.usage.insert().values(
                assistant_turn_id=assistant_turn_id,
                sent_ids=[*sent_ids.values(), *("review:" + key for key in review_sent)],
                adopted=adopted,
            )
        )
