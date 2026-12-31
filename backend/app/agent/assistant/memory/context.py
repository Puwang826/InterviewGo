"""按来源、版本、权限和容量组织材料。程序不从正文猜测含义。"""

import hashlib
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from itertools import chain, zip_longest

from . import hypothesis
from .prompt import HYPOTHESIS_INSTRUCTION, INSTRUCTION, PERSONALIZE_INSTRUCTION
from .types import Change, Kind, Note, Source, Span, Task, Version


@dataclass(frozen=True)
class Piece:
    span: Span
    at: datetime
    origin: str
    question: str | None
    kind: Kind | None
    text: str = field(repr=False)

    def locate(self, quote: str) -> Span:
        # 引文必须能唯一映射回收到的片段。遇到重复短语可由模型给出更长的原话。
        start = self.text.find(quote)
        if start < 0 or self.text.find(quote, start + 1) >= 0:
            raise ValueError("引文无法唯一定位。")
        start += self.span.start
        return Span(key=self.span.key, start=start, end=start + len(quote))

    def note(self, kind: Kind, quote: str) -> Note:
        if self.origin == "trial" and kind != "difficulty":
            raise ValueError("不能用试答作为项目事实或长期偏好。")
        return Note(
            ref=self.locate(quote),
            at=self.at,
            question=self.question,
            kind=kind,
            quote=quote,
        )


@dataclass(frozen=True)
class Packet:
    task: Task = field(repr=False)
    pieces: tuple[Piece, ...] = field(repr=False)
    omitted: int = 0
    # 只参与本机快照比较。未入选的正文、已失效原话及其副本均不随包保留。
    _state: bytes = field(default=b"", repr=False)

    def references(self) -> dict[str, Piece]:
        return {f"s{i}": piece for i, piece in enumerate(self.pieces, start=1)}

    def instruction(self) -> str:
        """应用预览、估算与分析共用同一条指令。默认与既有 M1 端口一致。"""
        instruction = INSTRUCTION
        if self.task.purpose == "personalize":
            instruction += PERSONALIZE_INSTRUCTION
        if hypothesis.context(self) is not None:
            instruction += HYPOTHESIS_INSTRUCTION
        return instruction

    def payload(self) -> dict:
        """只返回本次获准的模型输入。原始标识、偏移和未入选正文留在本机。"""
        payload = {
            "goal": self.task.goal,
            "purpose": self.task.purpose,
            "allow_tip": self.task.allow_tip,
            "max_chars": self.task.max_chars,
            "partial": bool(self.omitted),
            "sources": [
                {
                    "ref": ref,
                    "scope": "project" if piece.question is None else "question",
                    "current": piece.span.key == self.task.current,
                    "at": piece.at.isoformat(),
                    "origin": piece.origin,
                    "kind": piece.kind,
                    "text": piece.text,
                }
                for ref, piece in self.references().items()
            ],
        }
        extra = hypothesis.context(self)
        if extra is not None:
            payload["hypothesis"] = extra
        return payload


def _in_project(task: Task, key: Version) -> bool:
    return (key.workspace, key.project) == (task.workspace, task.project)


def _latest(
    task: Task, sources: Iterable[Source], notes: frozenset[Note], changes: frozenset[Change]
) -> dict[str, Source]:
    # 新修订可能仅见于授权、已存片段或变更记录，不能因缺少正文又采用旧版。
    revisions = defaultdict(int)
    keys = chain(
        task.allowed,
        (n.ref.key for n in notes),
        (s.key for c in changes for s in (c.target, c.replacement, c.evidence) if s),
    )
    for key in keys:
        if _in_project(task, key):
            revisions[key.source] = max(revisions[key.source], key.revision)

    latest: dict[str, Source] = {}
    for source in sources:
        key = source.key
        if not _in_project(task, key) or key.revision < revisions[key.source]:
            continue
        previous = latest.get(key.source)
        if previous and previous.key == key and previous != source:
            raise ValueError("同一来源版本有不同内容。")
        if previous is None or key.revision > previous.key.revision:
            latest[key.source] = source
    return latest


def _state(
    latest: dict[str, Source],
    notes: frozenset[Note],
    changes: frozenset[Change],
    pieces: list[Piece],
) -> bytes:
    # 规范化集合顺序，重复记录不影响比较。仅对可送模的片段核对正文变化，
    # 失效来源只参与版本、身份和位置核对。应用仍需核对撤权历史及外部依赖。
    digest = hashlib.sha256()
    for rows in (
        (s.model_dump_json(exclude={"text"}) for s in latest.values()),
        (n.model_dump_json(exclude={"quote"}) for n in notes),
        (c.model_dump_json() for c in changes),
    ):
        for row in sorted(rows):
            digest.update(row.encode() + b"\n")
        digest.update(b"\n")
    for piece in pieces:
        digest.update(piece.span.model_dump_json().encode() + b"\n")
        digest.update(hashlib.sha256(piece.text.encode()).digest())
    return digest.digest()


def _available(
    task: Task,
    latest: dict[str, Source],
    changes: frozenset[Change],
    notes: frozenset[Note],
    unprocessed: Iterable[Span],
) -> Iterator[Piece]:
    retired = defaultdict(set)
    replacements = set()
    processed = defaultdict(set)
    revised = set()
    for change in changes:
        retired[change.target.key].add(change.target)
        if change.replacement:
            replacements.add(change.replacement)
        # 已处理的反馈也可能引用被删除的说法，不能退回整句重新提取。
        for span in (change.target, change.replacement, change.evidence):
            if span is not None:
                key = span.key
                processed[key].add(span)
                if key.source in latest and key != latest[key.source].key:
                    revised.add(key.source)

    indexed: dict[Version, dict[Span, Note]] = defaultdict(dict)
    for note in notes:
        group = indexed[note.ref.key]
        if note.ref in group and group[note.ref] != note:
            raise ValueError("同一片段有冲突的记忆版本。")
        group[note.ref] = note
    grants = defaultdict(set)
    for item in task.sendable:
        if isinstance(item, Span):
            grants[item.key].add(item)
    pending: dict[Version, set[Span]] = defaultdict(set)
    for span in unprocessed:
        if span.key in task.allowed:
            pending[span.key].add(Span.model_validate(span))

    for source in latest.values():
        key = source.key
        if key not in task.allowed or source.question not in {None, task.question}:
            continue
        if source.origin not in {"user", "trial"}:
            continue

        # 默认只交接已知片段。应用另列的独立原句仍须逐段通过下方的外发授权和范围校验。
        known = indexed.get(key, {})
        if known:
            ranges = set(known)
            if (
                key in pending
                and source.origin == "user"
                and key != task.current
                and key not in processed
                and key.source not in revised
            ):
                # 即使已存部分未获外发授权，也不能借相交的原句将其带出。
                ranges.update(
                    span
                    for span in pending[key]
                    if not any(span.start < n.end and n.start < span.end for n in known)
                )
        elif key in pending:
            # 已存依据缺失，不因请求补全几个区间而回退到整轮。
            continue
        elif key in task.sendable and key not in processed and key.source not in revised:
            ranges = {Span(key=key, start=0, end=len(source.text))}
        else:
            ranges = grants[key]
        # 确认过的替代片段可直接使用。没有片段记录时，不从变更原话重建旧判断。
        blocked = retired[key] if known else processed[key]
        if any(g.end > len(source.text) for g in grants[key]):
            raise ValueError("授权片段超出原文范围。")
        previous_end = 0
        for span in sorted(ranges, key=lambda s: (s.start, s.end)):
            if key not in task.sendable and not any(
                g.start <= span.start and span.end <= g.end for g in grants[key]
            ):
                continue
            if key.source in revised and span not in replacements:
                continue
            if any(span.start < old.end and old.start < span.end for old in blocked):
                continue
            if span.end > len(source.text) or span.start < previous_end:
                raise ValueError("引用越界或重叠。")
            previous_end = span.end
            text = source.text[span.start : span.end]
            note = known.get(span)
            piece = Piece(
                span, source.at, source.origin, source.question, note.kind if note else None, text
            )
            if note and piece.note(note.kind, text) != note:
                raise ValueError("已保存的记忆与当前原话不一致。")
            yield piece


def prepare(
    task: Task,
    sources: Iterable[Source],
    changes: Iterable[Change] = (),
    *,
    notes: Iterable[Note] = (),
    unprocessed: Iterable[Span] = (),
) -> Packet:
    """本次发言优先。已整理片段与未整理原话交替取材，长记录整条略过并标明不完整。"""
    task = Task.model_validate(task)
    if task.purpose == "original":
        return Packet(task, ())
    if task.purpose == "compare" and not task.allow_tip:
        return Packet(task, ())

    accepted = frozenset(c for c in changes if _in_project(task, c.target.key))
    saved = frozenset(n for n in notes if _in_project(task, n.ref.key))
    latest = _latest(task, sources, saved, accepted)
    pieces = sorted(
        _available(task, latest, accepted, saved, unprocessed),
        key=lambda p: (-p.at.timestamp(), p.span.key.source, p.span.start, p.span.end),
    )
    state = _state(latest, saved, accepted, pieces)
    current, known, raw = [], [], []
    for p in pieces:
        if p.span.key == task.current:
            current.append(p)
        elif p.kind:
            known.append(p)
        else:
            raw.append(p)
    remaining = task.window_chars - sum(len(p.text) for p in current)
    # 如果本次反馈按多个片段授权，不能只因其中一个有效，就假定其余反馈也已交接。
    missing = (
        task.current is not None
        and task.current not in task.sendable
        and any(
            isinstance(grant, Span)
            and grant.key == task.current
            and not any(grant.start <= p.span.start and p.span.end <= grant.end for p in current)
            for grant in task.sendable
        )
    )
    if task.current and (not current or remaining < 0 or missing):
        # 本轮可能纠正了历史。无法完整交接获准的本次发言时，不单独提交旧材料。
        return Packet(task, (), len(pieces) + int(not current), state)
    selected = current
    for p in chain.from_iterable(zip_longest(known, raw)):
        if p and len(p.text) <= remaining:
            selected.append(p)
            remaining -= len(p.text)
    return Packet(task, tuple(selected), len(pieces) - len(selected), state)
