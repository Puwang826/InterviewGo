"""书桌日常记忆。只投影本次检索获准的片段，不在此读取或写入工作区。"""

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from datetime import date
from math import fsum

from ..local import compact
from .consult import grounded_prior
from .deep import Prior
from .recall import Hits
from .types import Note, Source, Span


def _grams(text: str) -> Iterator[str]:
    for size in (2, 3):
        for i in range(len(text) - size + 1):
            gram = text[i : i + size]
            if gram.isalnum():
                yield gram


def candidates(
    notes: Iterable[Note],
    queries: Iterable[str],
    *,
    limit: int = 16,
    max_chars: int = 8000,
    recent: bool = True,
) -> tuple[Note, ...]:
    """在 prepare 截窗前选取应用已授权的有效原话。字面相似不表示同一事项或更正。"""
    if type(limit) is not int or type(max_chars) is not int or min(limit, max_chars) < 0:
        raise ValueError("请核对候选条数与字符预算。")
    if not limit or not max_chars:
        return ()
    terms, singles = set(), set()
    for query in (queries,) if isinstance(queries, str) else queries:
        text = compact(query)
        if len(text) == 1 and text.isalnum():
            singles.add(text)
        terms.update(_grams(text))
    if not recent and not terms and not singles:
        return ()

    # 所有查询共用一份短串集合，每段原话只扫描一次。常见片段按命中的原话数降权。
    pool: dict[Span, Note] = {}
    matches: dict[Span, set[str]] = {}
    counts: Counter[str] = Counter()
    for item in notes:
        if len(item.quote) > max_chars:
            continue
        if item.ref in pool:
            if pool[item.ref] != item:
                raise ValueError("同一原话的授权版本不一致。")
            continue
        pool[item.ref] = item
        if terms or singles:
            text = compact(item.quote)
            common = {gram for gram in _grams(text) if gram in terms}
            if singles:
                common.update(singles.intersection(text))
            if common:
                matches[item.ref] = common
                counts.update(common)

    latest = sorted(pool, key=lambda ref: pool[ref].at, reverse=True)
    ranked = sorted(
        (ref for ref in latest if ref in matches),
        key=lambda ref: fsum(1 / counts[g] for g in matches[ref]),
        reverse=True,
    )
    selected: dict[Span, Note] = {}

    def available(order: Iterable[Span]) -> Iterator[Note]:
        for ref in order:
            if ref not in selected and len(pool[ref].quote) <= max_chars:
                yield pool[ref]

    first, second = available(ranked), available(latest if recent else ())
    while len(selected) < limit:
        item = next(first, None) or next(second, None)
        if item is None:
            break
        selected[item.ref] = item
        max_chars -= len(item.quote)
        first, second = second, first
    return tuple(selected.values())


class PendingOverflow(ValueError):
    """命中的原话与核对改口所需的后文无法一同返回。调用方不能退回旧摘录。"""


def pending_candidates(
    pending: Iterable[Source], query: str, *, limit: int = 3, max_chars: int = 3000
) -> tuple[Source, ...]:
    """只检索应用已核准的未处理日常原话。结果按时间排列，最后一条交给 current。"""
    if not isinstance(query, str) or not (term := compact(query)):
        raise ValueError("请提供检索原词或用 * 查近期发言。")
    if (
        type(limit) is not int
        or not 0 <= limit <= 3
        or type(max_chars) is not int
        or not 0 <= max_chars <= 3000
    ):
        raise ValueError("待整理原话限三条、共 3000 字。")
    # 先选定最新版本，再核对匹配与容量，避免新版超长或改口后旧版重新入选。
    workspace = None
    versions: dict[str, tuple[int, Source]] = {}
    for i, item in enumerate(pending):
        key = item.key
        if (
            key.project != "daily"
            or item.question is not None
            or item.origin != "user"
            or (workspace is not None and key.workspace != workspace)
        ):
            raise ValueError("只能检索同一工作区的日常本人发言。")
        workspace = key.workspace
        old = versions.get(key.source)
        if old is None or key.revision > old[1].key.revision:
            versions[key.source] = i, item
        elif key == old[1].key and item != old[1]:
            raise ValueError("同一版本的发言不一致。")

    ordered = sorted(versions.values(), key=lambda p: (p[1].at, p[0]), reverse=True)
    latest = query.strip() == "*"
    matches = (i for i, (_, item) in enumerate(ordered) if latest or term in compact(item.text))
    first = next(matches, None)
    if first is None:
        return ()
    # 较晚的发言可能没重复原词就纠正了先前说法。最近两句连同命中整组交给模型核实。
    selected = [item for _, item in ordered[: min(first, 2)]] + [ordered[first][1]]
    remaining = max_chars - sum(len(item.text) for item in selected)
    if len(selected) > limit or remaining < 0:
        raise PendingOverflow("待整理原话和较新的发言无法同时放入本次范围。")
    while len(selected) < limit and remaining and (i := next(matches, None)) is not None:
        item = ordered[i][1]
        if len(item.text) > remaining:
            break
        selected.append(item)
        remaining -= len(item.text)
    return tuple(reversed(selected))


def _check_provisional(hits: Hits) -> None:
    selected = hits.pieces
    if (
        len(selected) > 6
        or sum(len(p.text) for p in selected) > 3000
        or sum(p.kind is None for p in selected) > 3
        or len({p.span for p in selected}) != len(selected)
    ):
        raise ValueError("日常记忆范围超限或重复。")
    for piece in selected:
        key = piece.span.key
        task = hits._index._tasks[piece.span]
        if (
            key.workspace != hits._index.workspace
            or key.project != "daily"
            or task.question is not None
            or piece.question is not None
            or piece.origin != "user"
        ):
            raise ValueError("本轮只可临时参考获准的日常本人发言。")
        if piece.kind is None and (
            key not in task.sendable
            or piece.span.start != 0
            or any(s.key == key and s != piece.span for s in hits._index._tasks)
        ):
            raise ValueError("待整理发言需要整句原话和完整授权。")


def recall_payload(
    hits: Hits,
    *,
    prior: Iterable[Prior] = (),
    use_pending: bool = False,
    correction_only: bool = False,
    source_offset: int = 0,
    confirmed: Mapping[Span, str] | None = None,
) -> dict:
    """归纳仅可提示一个可选尾问。当前改口与旧说法的冲突由主助手据原话判断。"""
    # 复用临时编号和用途。不能把为起草或续练开放的原话另行用于日常对话。
    for piece in hits.pieces:
        if (
            hits._index.get(piece.span) != piece
            or hits._index._tasks[piece.span].purpose != "project"
        ):
            raise ValueError("日常回忆需要本次获准的原话。")
    if type(use_pending) is not bool or type(correction_only) is not bool:
        raise ValueError("需要明确是否允许临时参考。")
    if type(source_offset) is not int or source_offset < 0 or source_offset + len(hits.pieces) > 6:
        raise ValueError("日常原话编号超出本轮范围。")
    data = hits.payload()
    if use_pending:
        _check_provisional(hits)
        # “今天”“这两个月”要能对照发言当天和本次查询日期。跨日重建也会触发应用复核。
        if hits.pieces:
            data["local_date"] = date.today().isoformat()
        for row, piece in zip(data["sources"], hits.pieces, strict=True):
            row["at"] = piece.at.astimezone().isoformat()
            if row["use"] == "pending" and not correction_only:
                row["use"] = "provisional"
            elif row["kind"] == "preference" and row["use"] == "tip":
                # 整理后仍由模型对照原话，区分硬性条件和一般偏好。
                row["use"] = "preference"
    if confirmed:
        # 应用只投影本人确认、版本及原件仍有效的概况。只给已命中的同一段加来源，
        # 不按稳定编号猜测，未命中的内容与映射都不进入模型上下文。
        for row, piece in zip(data["sources"], hits.pieces, strict=True):
            if piece.span not in confirmed or row["use"] == "context":
                continue
            area = confirmed[piece.span]
            task = hits._index._tasks[piece.span]
            if (
                task.project != "daily"
                or task.question is not None
                or piece.origin != "user"
                or piece.question is not None
                or not (
                    (area in ("goal", "plan", "preference") and piece.kind == "preference")
                    or (
                        area in ("progress", "experience", "performance")
                        and piece.kind == "personal"
                    )
                )
            ):
                raise ValueError("求职概况与本次获准的日常记忆片段不符。")
            row["intake_kind"] = area
            row["use"] = piece.kind
    summaries = grounded_prior(hits, prior) if hits.allow_tip else []
    if source_offset:
        # 在应用核验之前一次性编号。后续只操作投影，不改 Hits、原话位置或本机归纳。
        names = {}
        for i, row in enumerate(data["sources"], source_offset + 1):
            ref = f"m{i}"
            names[row["ref"]] = ref
            row["ref"] = ref
        for item in summaries:
            item["refs"] = [names[key] for key in item["refs"]]
    return {
        **data,
        "allow_tip": hits.allow_tip,
        "prior": [item | {"use": "tip"} for item in summaries],
    }
