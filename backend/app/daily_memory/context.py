"""只向记忆专员开放本次授权期内的片段。前台调用方另行核对读取授权。"""

import json
from dataclasses import replace

from app.agent.assistant.local import compact
from app.agent.assistant.memory import Task, prepare
from app.agent.assistant.memory.batch import Batch, Pending, schedule
from app.agent.assistant.memory.conversation import (
    PendingOverflow,
    candidates,
    pending_candidates,
    recall_payload,
)
from app.agent.assistant.memory.deep import prepare_deep
from app.agent.assistant.memory.recall import RecallIndex

MAX_CHARS = 60000
MAX_TOKENS = 4096


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _task(state, operation, refs, pending=(), *, tip=False, current=None):
    keys = {s.key for s in pending}
    return Task(
        request_id=operation,
        workspace=state.workspace,
        project="daily",
        purpose="project",
        goal="查找相关日常记忆" if tip else "整理新增的本人发言",
        allowed=frozenset(keys | {r.key for r in refs}),
        sendable=frozenset(keys | set(refs)),
        current=current,
        allow_tip=tip,
        window_chars=24000,
        max_chars=16000,
    )


def _sources(state, refs):
    return [state.sources[k] for k in dict.fromkeys(r.key.source for r in refs)]


def batch_page(state):
    # 优先让急需的整句入窗，仍按发言时间交给整理专员，避免调换改口前后的顺序。
    order = {"urgent": 0, "high": 1, "normal": 2, "low": 3}
    selected = set()
    remaining = 16000  # 24,000 字的窗口另留 8,000 字供核对历史摘录
    for source in sorted(state.pending, key=lambda s: order[state.priorities[s.key.source]]):
        if len(selected) == 15:
            break
        if len(source.text) <= remaining:
            selected.add(source.key)
            remaining -= len(source.text)
    return [s for s in state.pending if s.key in selected]


def request(state, mode, operation):
    if mode == "organize":
        page = batch_page(state)
        history = candidates(state.notes.values(), [s.text for s in page])
        refs = [n.ref for n in history]
        # 每条发言单独记已消费状态，重组连续队列时可安全跳过本人已删的原话。
        return schedule(
            _task(state, operation, refs, page),
            [Pending(position=i, source=s) for i, s in enumerate(page, 1)],
            history=_sources(state, refs),
            notes=history,
            on_demand=True,
        )

    if state.pending:
        return None
    changed = []
    size = 0
    for ref in state.changed:
        if len(changed) >= 16 or size + len(state.notes[ref].quote) > 16000:
            break
        changed.append(ref)
        size += len(state.notes[ref].quote)

    # 已删除或失效归纳的旧依据不能单凭“最近”再进入比较池。
    eligible = dict.fromkeys([*state.comparisons, *(r for i in state.prior for r in i.refs)])
    matches = candidates(
        [state.notes[r] for r in eligible],
        [state.notes[r].quote for r in changed],
        limit=4,
        max_chars=22000 - size,
        recent=False,
    )
    related = []
    for ref in [*(n.ref for n in matches), *reversed(state.comparisons[-4:])]:
        # 命中归纳尽量带齐全组原话，不允许用不完整的依据外发旧归纳。
        group = next((i.refs for i in state.prior if ref in i.refs), (ref,))
        extra = [r for r in group if r not in related]
        weight = sum(len(state.notes[r].quote) for r in extra)
        if len(related) + len(extra) <= 8 and size + weight <= 22000:
            related.extend(extra)
            size += weight
    refs = changed + related
    packet = prepare(
        _task(state, operation, refs), _sources(state, refs), notes=[state.notes[r] for r in refs]
    )
    return prepare_deep(
        RecallIndex([packet]),
        changed=changed,
        prior=state.prior,
        related=related,
        max_chars=MAX_CHARS,
    )


def wire(req):
    if isinstance(req, Batch):
        return req.instruction(), encode(req.payload()), req.packet.pieces
    return req.instruction, encode(req.payload), req.pieces


def lookup(
    state, query, *, use_pending=False, window=None, confirmed=None, allow_corrections=True
):
    if not isinstance(query, str) or not query.strip():
        raise ValueError("请提供检索词，或用 * 查近期记录。")
    query = query.strip()
    notes = candidates(
        state.notes.values(), [query], limit=64, max_chars=14000, recent=query == "*"
    )
    correction_only = False
    if use_pending:
        try:
            pending = pending_candidates(state.pending, query)
            if query != "*" and notes and not pending:
                pending = pending_candidates(state.pending, "*", limit=2)
                # 仅因旧摘录命中而补入的近两句，只帮助排除失效说法。
                correction_only = bool(pending)
        except PendingOverflow:
            # 命中旧说法与更新的原话无法整组提供，不跳过潜在更正。
            pending, notes = (), ()
    elif allow_corrections:
        pending = state.pending[-3:]
        if query != "*" and not notes:
            term = compact(query)
            pending = [s for s in pending if term and term in compact(s.text)]
    else:
        pending = ()
    current = pending[-1].key if pending else None
    refs = [n.ref for n in notes]
    task = _task(state, "daily-read", refs, pending, tip=True, current=current)
    sources = [*_sources(state, refs), *pending]
    packet = prepare(task, sources, notes=notes)
    omitted = (len(state.notes) - len(notes)) + (len(state.pending) - len(pending))
    if omitted:
        packet = replace(packet, omitted=packet.omitted + omitted)
    index = RecallIndex([packet])
    recents = [p.span for p in packet.pieces if p.kind is None]
    if use_pending:
        hits = index.search(recent=[*recents, *refs], limit=6, max_chars=3000)
    else:
        hits = index.search(query, recent=recents, ranked=refs, limit=6, max_chars=3000)
    # 同一轮内换词查找只补充尚未发过的片段。若新的改口放不下，不单发旧说法。
    if window is None:
        window = []
    seen = {span for span, _, _ in window}
    chars = 3000 - sum(size for _, size, _ in window)
    slots = 3 - sum(raw for _, _, raw in window)
    fresh = []
    for piece in hits.pieces:
        if piece.span in seen:
            continue
        if (
            len(window) + len(fresh) >= 6
            or len(piece.text) > chars
            or (piece.kind is None and not slots)
        ):
            if piece.kind is None:
                fresh.clear()
                break
            continue
        slots -= piece.kind is None
        fresh.append(piece)
        chars -= len(piece.text)
    if len(fresh) != len(hits.pieces):
        hits = replace(hits, pieces=tuple(fresh), partial=True)
    data = recall_payload(
        hits,
        prior=state.prior,
        use_pending=use_pending,
        correction_only=correction_only,
        source_offset=sum(span is not None for span, _, _ in window),
        confirmed=confirmed,
    )
    window.extend((p.span, len(p.text), p.kind is None) for p in fresh)
    # 已有归纳只作提示，优先保留原话。归纳正文也计入本轮的条数和字数。
    for i, prior in enumerate(data["prior"]):
        size = len(prior["text"])
        if len(window) >= 6 or size > chars:
            data["partial"] = True
            data["prior"] = data["prior"][:i]
            break
        chars -= size
        window.append((None, size, False))
    return encode(data)
