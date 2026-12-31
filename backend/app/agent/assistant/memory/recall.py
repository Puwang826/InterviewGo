"""在应用为同一次分析准备的有限材料内检索。只读、无持久化，不将候选视为采用。"""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from itertools import chain, islice, zip_longest

from ..local import compact
from .context import Packet, Piece
from .types import Span, Task, Version


def _use(task: Task, piece: Piece) -> str:
    if piece.kind is None:
        return "pending"
    if piece.origin == "user":
        if piece.kind in {"personal", "team"} or (piece.kind == "idea" and task.purpose == "draft"):
            return piece.kind
        if task.purpose == "personalize" and piece.kind in {"preference", "method"}:
            return "guide"
    if (
        task.purpose == "followup"
        and task.question == piece.question
        and piece.kind in {"difficulty", "method"}
    ):
        return "guide"
    return "tip" if task.purpose == "project" and task.allow_tip else "context"


@dataclass(frozen=True, slots=True)
class Hits:
    pieces: tuple[Piece, ...] = field(repr=False)
    partial: bool
    _index: "RecallIndex" = field(repr=False)

    def references(self) -> dict[str, Piece]:
        return {f"m{i}": p for i, p in enumerate(self.pieces, 1)}

    def payload(self) -> dict:
        """只暴露本次临时分组。pending 仍待辨明归属，context 不可直接作为回答依据。"""
        projects, questions, sources = {}, {}, []
        for ref, p in self.references().items():
            task = self._index._tasks[p.span]
            project = projects.setdefault(task.project, f"p{len(projects) + 1}")
            question = None
            if p.question:
                question = questions.setdefault((project, p.question), f"q{len(questions) + 1}")
            sources.append(
                dict(
                    ref=ref,
                    project=project,
                    question=question,
                    at=p.at.isoformat(),
                    current=task.current == p.span.key,
                    origin=p.origin,
                    kind=p.kind,
                    use=_use(task, p),
                    text=p.text,
                )
            )
        return {"partial": self.partial, "sources": sources}

    def check(self, current: "RecallIndex | Hits") -> None:
        if isinstance(current, Hits):
            if self.pieces != current.pieces or self.partial != current.partial:
                raise ValueError("检索结果的范围或顺序已变化。")
            current = current._index
        if not self._index.equivalent(current):
            raise ValueError("本次检索所用来源或授权已变化。")

    @property
    def allow_tip(self) -> bool:
        return self._index.allow_tip

    @property
    def for_followup(self) -> bool:
        """题号相同也不能把仅供归纳、起草的检索结果转交给续练专员。"""
        return bool(self.pieces) and all(
            piece.question is not None
            and self._index.get(piece.span) == piece
            and self._index._tasks[piece.span].purpose == "followup"
            for piece in self.pieces
        )


def _check_piece(task: Task, piece: Piece, grants: dict[Version, list[Span]]) -> None:
    span, key = piece.span, piece.span.key
    sendable = key in task.sendable or any(
        s.start <= span.start and span.end <= s.end for s in grants[key]
    )
    if (
        (key.workspace, key.project) != (task.workspace, task.project)
        or key not in task.allowed
        or not sendable
        or piece.question not in {None, task.question}
        or piece.origin not in {"user", "trial"}
        or (piece.origin == "trial" and piece.kind not in {None, "difficulty"})
        or len(piece.text) != span.end - span.start
    ):
        raise ValueError("检索片段超出本次用途或授权范围。")


class RecallIndex:
    """仅为当前请求建一次字面倒排表。长期索引、实体关系和向量排序由应用传入。"""

    def __init__(self, packets: Iterable[Packet]):
        self._packets = frozenset(packets)
        scopes = {(p.task.workspace, p.task.request_id, p.task.purpose) for p in self._packets}
        if len(scopes) != 1:
            raise ValueError("须提供同一工作区、同一任务与用途的记忆包。")
        self._workspace, _, purpose = scopes.pop()
        if purpose not in {"project", "draft", "followup", "personalize"}:
            raise ValueError("本次用途不允许检索普通记忆。")
        self._tasks: dict[Span, Task] = {}
        self._pieces: dict[Span, Piece] = {}
        scopes_seen, revisions = set(), {}
        for packet in self._packets:
            task = packet.task
            scope = (task.project, task.question)
            if scope in scopes_seen or not packet._state:
                raise ValueError("请为每个范围提供一份最新的已核验快照。")
            scopes_seen.add(scope)
            grants = defaultdict(list)
            for grant in task.sendable:
                if isinstance(grant, Span):
                    grants[grant.key].append(grant)
            if task.current and not any(p.span.key == task.current for p in packet.pieces):
                raise ValueError("缺少本轮反馈，暂停使用旧记忆。")
            for p in packet.pieces:
                _check_piece(task, p, grants)
                key = p.span.key
                version = revisions.setdefault((key.project, key.source), key.revision)
                if version != key.revision or self._pieces.setdefault(p.span, p) != p:
                    raise ValueError("不同快照中的片段或版本冲突。")
                prev = self._tasks.setdefault(p.span, task)
                if (prev.current == key, prev.allow_tip) != (task.current == key, task.allow_tip):
                    raise ValueError("同一记忆的当前身份或用途冲突。")

        self._texts: dict[Span, str] = {}
        self._postings: dict[str, list[Span]] = defaultdict(list)
        for span in sorted(self._pieces, key=self._order):
            text = self._texts[span] = compact(self._pieces[span].text)
            for token in set(text).union(text[i : i + 2] for i in range(len(text) - 1)):
                self._postings[token].append(span)
        self._current = tuple(s for s in self._texts if self._tasks[s].current == s.key)
        self._max_chars = min(p.task.max_chars for p in self._packets)
        self._partial = any(p.omitted for p in self._packets)
        self.allow_tip = purpose == "project" and all(p.task.allow_tip for p in self._packets)
        self.can_review = purpose == "project" and not self._current
        self.window_chars = min(p.task.window_chars for p in self._packets)

    def _order(self, span: Span) -> tuple:
        return (-self._pieces[span].at.timestamp(), span.key.project, span.key.source, span.start)

    @property
    def workspace(self) -> str:
        return self._workspace

    def equivalent(self, other: "RecallIndex") -> bool:
        return self._packets == other._packets

    def get(self, span: Span) -> Piece | None:
        return self._pieces.get(span)

    def _literal(self, term: str) -> Iterator[Span]:
        text = compact(term)
        if not text:
            return
        # 选最短倒排表再核对整串。规范化只影响召回，不改动原话与偏移。
        tokens = (text[i : i + 2] for i in range(max(1, len(text) - 1)))
        candidates = min((self._postings.get(t, ()) for t in tokens), key=len)
        yield from (span for span in candidates if text in self._texts[span])

    def search(
        self,
        query: str = "",
        *,
        recent: Iterable[Span] = (),
        ranked: Iterable[Span] = (),
        entities: Iterable[str] = (),
        limit: int = 5,
        max_chars: int = 1200,
    ) -> Hits:
        """引用、应用排序与字面结果交替入选。空查询不自动返回最新历史。"""
        if (
            type(limit) is not int
            or not 1 <= limit <= 16
            or type(max_chars) is not int
            or max_chars < 0
        ):
            raise ValueError("检索条数或字符预算无效。")
        budget = min(max_chars, self._max_chars)
        terms = (entities,) if isinstance(entities, str) else tuple(islice(entities, 9))
        partial = self._partial or len(terms) > 8
        matches = [self._literal(term) for term in terms[:8]]
        lanes = zip_longest(recent, ranked, self._literal(query), *matches)
        selected: dict[Span, Piece] = {}
        for span in chain(self._current, chain.from_iterable(lanes)):
            if span is None or span in selected or span not in self._pieces:
                continue
            piece = self._pieces[span]
            if len(selected) >= limit or len(piece.text) > budget:
                # 可能有明确更正，不能丢掉当前反馈后单独提供旧说法。
                if span in self._current:
                    return Hits((), True, self)
                partial = True
                if len(selected) >= limit or not budget:
                    break
                continue
            selected[span] = piece
            budget -= len(piece.text)
        return Hits(tuple(selected.values()), partial, self)
