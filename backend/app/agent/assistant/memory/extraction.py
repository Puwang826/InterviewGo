"""一次受控的模型提议。指令和获准材料分离，应用绑定接收方、额度与回执。"""

from collections.abc import Awaitable, Callable
from typing import Literal

from pydantic import Field

from app.agent_contract import Key, Text

from . import hypothesis as hypotheses
from .context import Packet, Piece
from .policy import Plan, Tip
from .types import Change, Kind, Note, Span, _Value

type MemoryInfer = Callable[[str, dict], Awaitable[dict]]


class NeedsModel(RuntimeError):
    """无获准模型，保留任务，不在本机猜测。"""


class InvalidProposal(ValueError):
    """无法核对模型结果，不保存、不重发。"""


class _Extract(_Value):
    ref: Key
    source: Key
    kind: Kind
    quote: Text = Field(repr=False)


class _Update(_Value):
    target: Key
    action: Literal["correct", "resolve", "disable", "delete"]
    source: Key
    quote: Text = Field(repr=False)
    replacement: Key | None


class _Suggestion(_Value):
    refs: list[Key] = Field(min_length=1, max_length=4)
    question: Text = Field(max_length=72, repr=False)
    inferred: bool


class _Proposal(_Value):
    notes: list[_Extract] = Field(max_length=32)
    changes: list[_Update] = Field(max_length=16)
    main: list[Key] = Field(max_length=4)
    guide: Key | None
    tip: _Suggestion | None
    review: list[Key] = Field(max_length=4)
    hypothesis: hypotheses.Suggestion | None = None


def _notes(packet: Packet, proposal: _Proposal) -> tuple[dict[str, Note], dict[str, Note]]:
    sources = packet.references()
    known = {ref: p.note(p.kind, p.text) for ref, p in sources.items() if p.kind is not None}
    fresh: dict[str, Note] = {}
    for index, item in enumerate(proposal.notes, 1):
        piece = sources[item.source]
        if item.ref != f"n{index}" or piece.kind is not None:
            raise ValueError("不能重复提取或变更已有片段的类别。")
        note = piece.note(item.kind, item.quote)
        if any(
            n.ref.key == note.ref.key and n.ref.start < note.ref.end and note.ref.start < n.ref.end
            for n in fresh.values()
        ):
            raise ValueError("同一出处的提议存在重叠。")
        fresh[item.ref] = note
    return known, fresh


def _correction_evidence(feedback: Piece, item: _Update, target: Note, replacement: Note) -> Span:
    """保留模型给定的更正关系。只接受完整引文或同一片段内紧邻的两段本人分工。"""
    evidence = feedback.locate(item.quote)
    new = replacement.ref
    if new.key == evidence.key and evidence.start <= new.start and new.end <= evidence.end:
        return evidence

    # 两段都必须已由模型明确引用且唯一定位。逗号只核对原文位置，不用来判断更正意图。
    if (
        item.action == "correct"
        and target.kind == replacement.kind == "personal"
        and new.key == evidence.key
        and new.start == evidence.end + 1
        and new.end <= feedback.span.end
    ):
        separator = feedback.text[evidence.end - feedback.span.start]
        if separator in {"，", ","} and not any(
            c in "。！？.!?；;\r\n" for c in item.quote + replacement.quote[:-1]
        ):
            return feedback.locate(item.quote + separator + replacement.quote)
    raise ValueError("替代片段必须来自本次明确纠正的原话。")


def _changes(
    packet: Packet, proposal: _Proposal, known: dict[str, Note], fresh: dict[str, Note]
) -> tuple[Change, ...]:
    sources = packet.references()
    changes = []
    seen: set[Span] = set()
    for item in proposal.changes:
        target = known[item.target]
        feedback = sources[item.source]
        if (
            feedback.span.key != packet.task.current
            or feedback.origin != "user"
            or feedback.at < target.at
            or target.ref.key == feedback.span.key
            or target.ref in seen
            or (item.action == "resolve" and target.kind != "difficulty")
        ):
            raise ValueError("变更缺少当前本人反馈或目标不适用。")
        seen.add(target.ref)
        new = fresh[item.replacement] if item.replacement else None
        evidence = (
            _correction_evidence(feedback, item, target, new)
            if new
            else feedback.locate(item.quote)
        )
        changes.append(
            Change(
                action=item.action,
                target=target.ref,
                replacement=new.ref if new else None,
                evidence=evidence,
            )
        )
    # 防止把用户要求删除或否定时复述的部分又存成新条目。
    # 另一个独立区间的陈述不受影响，纠正时只保留明确的替代片段。
    replacements: set[Span] = set()
    for change in changes:
        if change.replacement:
            if change.replacement in replacements:
                raise ValueError("同一新片段不能替换多个目标。")
            replacements.add(change.replacement)
        if any(
            note.ref != change.replacement
            and (e := change.evidence) is not None
            and e.key == note.ref.key
            and e.start < note.ref.end
            and note.ref.start < e.end
            for note in fresh.values()
        ):
            raise ValueError("不能将变更证据同时作为新陈述提取。")
    return tuple(changes)


def validate(packet: Packet, raw: dict) -> Plan:
    """只接受当前片段和本轮提议的编号。任何一处无效则不交付部分更新。"""
    try:
        if not isinstance(raw, dict) or (
            "hypothesis" in raw and hypotheses.context(packet) is None
        ):
            raise ValueError("本轮未开放推测分析。")
        proposal = _Proposal.model_validate(raw)
        known, fresh = _notes(packet, proposal)
        notes = known | fresh
        tip = proposal.tip
        if tip and (
            len(tip.question.splitlines()) != 1
            or not tip.question.endswith(("？", "?"))
            or tip.question.count("？") + tip.question.count("?") != 1
        ):
            raise ValueError("尾部建议只允许一句简短提问。")
        changes = _changes(packet, proposal, known, fresh)
        change = (
            hypotheses.evaluate(packet, proposal.hypothesis, notes, changes)
            if proposal.hypothesis
            else None
        )
        guide = notes[proposal.guide] if proposal.guide else None
        main = proposal.main
        # 同题续练的困难只能用于练法。只收窄已明确选择的同一编号，不推测、不通用去重。
        if (
            packet.task.purpose == "followup"
            and guide is not None
            and guide.kind == "difficulty"
            and guide.question == packet.task.question
            and main.count(proposal.guide) == 1
        ):
            main = [ref for ref in main if ref != proposal.guide]
        result = Plan(
            packet=packet,
            notes=tuple(fresh.values()),
            changes=changes,
            main=tuple(notes[ref] for ref in main),
            guide=guide,
            tip=Tip(tip.question, tuple(notes[ref].ref for ref in tip.refs), tip.inferred)
            if tip
            else None,
            review=tuple(notes[ref] for ref in proposal.review),
            hypothesis=change,
        )
        return result
    except (KeyError, ValueError):
        raise InvalidProposal("记忆提议无法核对，未采用任何变更。") from None


async def analyze(packet: Packet, *, infer: MemoryInfer | None = None) -> Plan:
    """每次至多调用一个应用提供的受控端口，不借用 v1 的入口识别授权。"""
    if not packet.pieces:
        return Plan(packet)
    if infer is None:
        raise NeedsModel("需要获准的记忆模型，未分析原话。")
    raw = await infer(packet.instruction(), packet.payload())
    return validate(packet, raw)
