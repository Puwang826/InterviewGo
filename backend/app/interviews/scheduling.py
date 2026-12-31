"""本机日历计算。区间左闭右开，未知时长不补成一场固定长度的面试。"""

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, model_validator

from app.api import Input, Name
from app.workspace.store import JobInputError


def _local(value: str) -> str:
    # datetime-local 输入采用本机墙上时间。避免把带时区的值静默截断。
    if datetime.fromisoformat(value).isoformat(timespec="minutes") != value:
        raise ValueError("请按本机时间核对到分钟。")
    return value


Local = Annotated[
    str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}$"), AfterValidator(_local)
]


class Slot(Input):
    start: Local
    end: Local

    @model_validator(mode="after")
    def chronological(self) -> Self:
        if self.start >= self.end:
            raise ValueError("结束时间须在开始之后。")
        return self


Slots = Annotated[list[Slot], Field(min_length=1, max_length=64)]


class Selection(Input):
    round_id: Name | None = None
    slots: Slots


class Suggestion(Selection):
    prefer: Literal["early", "late", "morning", "afternoon", "none"] = "none"
    daily_limit: int | None = Field(default=None, ge=1, le=99, strict=True)
    duration_minutes: int | None = Field(default=None, ge=1, le=1440, strict=True)


@dataclass(frozen=True)
class Block:
    kind: str
    item: dict
    start: str
    end: str | None

    @property
    def bound(self) -> str:
        # 同日较晚的时段需要核对实际结束时间。此上界只用于查找可能的冲突，
        # 不写回日历，不向用户表示到午夜都有占用。
        return self.end or self.start[:10] + "T24:00"

    def conflict(self, start: str, end: str | None) -> dict | None:
        if start >= self.bound or (end or start[:10] + "T24:00") <= self.start:
            return None
        left = max(start, self.start)
        right = min(end, self.end) if self.end and end else None
        minutes = None
        if right:
            overlap = datetime.fromisoformat(right) - datetime.fromisoformat(left)
            minutes = overlap // timedelta(minutes=1)
        return {
            "kind": self.kind if self.end else "unknown",
            "id": self.item["id"],
            "company": self.item.get("company", ""),
            "title": self.item.get("title", ""),
            "label": self.item.get("label", ""),
            # 未知时长没有可展示的重叠区间，提示用户核对原面试的开始时间。
            "start": left if self.end else self.start,
            "end": right,
            "minutes": minutes,
        }


def blocks(rounds: list[dict], busy: list[dict], skip: str | None = None) -> Iterator[Block]:
    for item in busy:
        yield Block("busy", item, item["start"], item["end"])
    for item in rounds:
        if item["id"] == skip:
            continue
        if item["status"] == "confirmed":
            yield Block("confirmed", item, item["start"], item["end"])
        for hold in item["holds"]:
            yield Block("hold", item, **hold)


def attach_conflicts(rounds: list[dict], busy: list[dict]) -> None:
    """双方都能看到冲突。协商改期时同一轮自己的暂留不和原约定打架。"""
    active: list[Block] = []
    for item in rounds + busy:
        item["conflicts"] = []
    for block in sorted(blocks(rounds, busy), key=lambda b: b.start):
        # 日历只标出能证实的重叠。没有结束时间时，只确定开始那一刻。
        # 找空档继续使用 bound，避免把尚未核实的时间推荐为可用。
        active = [
            old
            for old in active
            if (old.end > block.start if old.end else old.start == block.start)
        ]
        for old in active:
            if old.item is not block.item:
                old.item["conflicts"].append(block.conflict(old.start, old.end))
                block.item["conflicts"].append(old.conflict(block.start, block.end))
        active.append(block)


def _choices(window: Slot, duration: int, occupied: list[Block]) -> Iterator[Slot]:
    """核对本人给的可用窗口。只尝试窗口端点、已知安排两侧及日界、午界。"""
    first, last = map(datetime.fromisoformat, (window.start, window.end))
    length = timedelta(minutes=duration)
    if last - first < length:
        return
    if last - first > timedelta(days=31):
        raise JobInputError("请按一个月以内的窗口查找空档。")
    latest = last - length
    starts = {first, latest}
    for b in occupied:
        if window.start < b.start <= window.end:
            before = datetime.fromisoformat(b.start)
            if before - first >= length:
                starts.add(before - length)
        if b.end and window.start <= b.end < window.end:
            starts.add(datetime.fromisoformat(b.end))
    for d in range((last.date() - first.date()).days + 1):
        midnight = first.replace(hour=0, minute=0) + timedelta(days=d)
        for point in (midnight, midnight.replace(hour=12)):
            starts.add(point)
            if point - first >= length:
                starts.add(point - length)
    for start in sorted(starts):
        if first <= start <= latest:
            yield Slot(
                start=start.isoformat(timespec="minutes"),
                end=(start + length).isoformat(timespec="minutes"),
            )


def _rank(option: dict, request: Suggestion) -> tuple:
    start = datetime.fromisoformat(option["start"])
    risk = bool(option["conflicts"])
    limit = request.daily_limit
    full = limit is not None and option["daily_count"] >= limit
    off_preference = (request.prefer == "morning" and start.hour >= 12) or (
        request.prefer == "afternoon" and not 12 <= start.hour < 18
    )
    minute = start.toordinal() * 1440 + start.hour * 60 + start.minute
    return (
        not option["available"],
        risk,
        full,
        off_preference,
        -minute if request.prefer == "late" else minute,
    )


def _assess(slot: Slot, occupied: list[Block], count: int, request: Suggestion) -> dict:
    conflicts = [c for b in occupied if (c := b.conflict(slot.start, slot.end))]
    kinds = {c["kind"] for c in conflicts}
    available = not (kinds - {"hold"})
    reasons = []
    if kinds & {"busy", "confirmed"}:
        reasons.append("与不可用时间或已约面试重叠")
    if "unknown" in kinds:
        reasons.append("已约面试时长未定，请先核对")
    if "hold" in kinds:
        reasons.append("与已报出的暂留时段重叠，请留意协调")
    if not kinds:
        reasons.append("与已登记事项无冲突")
    if request.daily_limit and count >= request.daily_limit:
        reasons.append(f"当天已有 {count} 场，达到本次偏好上限")
    if available and request.prefer != "none" and not kinds:
        reasons.append(
            {
                "morning": "本次优先上午",
                "afternoon": "本次优先下午",
                "early": "本次优先较早的时间",
                "late": "本次优先较晚的时间",
            }[request.prefer]
        )
    return slot.model_dump() | {
        "conflicts": conflicts,
        "available": available,
        "daily_count": count,
        "reason": "。".join(reasons),
    }


def suggestions(request: Suggestion, rounds: list[dict], busy: list[dict]) -> list[dict]:
    counts = Counter(
        r["start"][:10]
        for r in rounds
        if r["id"] != request.round_id and r["start"] and r["status"] in ("confirmed", "finished")
    )
    occupied = list(blocks(rounds, busy, request.round_id))
    options = {}
    for window in request.slots:
        inside = [b for b in occupied if window.start < b.bound and window.end > b.start]
        if request.duration_minutes:
            slots = _choices(window, request.duration_minutes, inside)
        else:
            slots = [window]
        choices = [_assess(s, inside, counts[s.start[:10]], request) for s in slots]
        if not choices:
            # 一个不足时长的窗口不能妨碍其他时段继续核对。
            short = _assess(window, inside, counts[window.start[:10]], request)
            short.update(available=False, reason=f"这个时段不足 {request.duration_minutes} 分钟")
            choices.append(short)
        choices.sort(key=lambda item: _rank(item, request))
        # 每个窗口保留首选和备选。找不到空档时保留冲突依据。
        for option in choices[:3]:
            options[option["start"], option["end"]] = option
    return sorted(options.values(), key=lambda item: _rank(item, request))


def draft(slots: list[dict]) -> str:
    """只能从已核对时段生成内容，不引用日历细节或其他公司信息。"""
    if not slots:
        return "您好，感谢您的邀请！这些时间不太方便，可以再协调其他时段吗？"
    times = []
    for slot in slots:
        start = slot["start"].replace("T", " ")
        end = slot["end"].replace("T", " ")
        times.append(start + " 至 " + (end[11:] if start[:10] == end[:10] else end))
    return "您好，感谢您的邀请！我这边方便的时间是 " + "、".join(times) + "，您看方便安排吗？"
