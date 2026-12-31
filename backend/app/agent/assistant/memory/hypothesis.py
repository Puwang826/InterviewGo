"""可选的跨次协作推测。只交付提议与可核对的证据，不接管保存或授权。"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from app.agent_contract import Key, Text

from .types import Change, Hypothesis, Note, Span, _Value

if TYPE_CHECKING:
    from .context import Packet

type _Action = Literal["propose", "revise", "withdraw", "confirm"]


@dataclass(frozen=True)
class HypothesisChange:
    action: _Action
    proposed: Hypothesis | None
    feedback: Span | None
    confirmed: Span | None = None


class Suggestion(_Value):
    action: _Action
    statement: Text | None = Field(max_length=160, repr=False)
    refs: list[Key] = Field(max_length=4)
    source: Key | None
    quote: Text | None = Field(repr=False)


def context(packet: "Packet") -> dict | None:
    """上次推测需有独立授权，且所有依据必须以有效、已存片段完整入选。"""
    task = packet.task
    if (
        not packet.pieces
        or not task.allow_hypothesis
        or task.purpose not in {"project", "personalize", "followup"}
    ):
        return None
    prior = task.prior_hypothesis
    if not prior:
        return {"prior": None}
    active = {
        piece.span: ref
        for ref, piece in packet.references().items()
        if piece.origin == "user" and piece.kind is not None
    }
    if not set(prior.refs).issubset(active):
        return None
    return {"prior": {"statement": prior.statement, "refs": [active[r] for r in prior.refs]}}


def evaluate(
    packet: "Packet", suggestion: Suggestion, notes: dict[str, Note], changes: tuple[Change, ...]
) -> HypothesisChange:
    if context(packet) is None:
        raise ValueError("没有获准的推测任务或原依据不完整。")
    prior = packet.task.prior_hypothesis
    action = suggestion.action
    sources = packet.references()
    evidence = [notes[ref] for ref in suggestion.refs]
    refs = tuple(n.ref for n in evidence)
    users = {piece.span.key for piece in sources.values() if piece.origin == "user"}
    if any(r.key not in users for r in refs) or set(refs).intersection(c.target for c in changes):
        raise ValueError("推测不能依赖模拟作答或本轮停用的依据。")

    feedback = None
    if action == "propose":
        if prior or suggestion.source is not None or suggestion.quote is not None:
            raise ValueError("首次提议不能覆盖既有推测。")
    else:
        if not prior or not suggestion.source or not suggestion.quote:
            raise ValueError("变更须有已获准的推测与当前反馈。")
        piece = sources[suggestion.source]
        if (
            piece.origin != "user"
            or piece.span.key != packet.task.current
            or piece.kind is not None
            or any(r.key == piece.span.key for r in prior.refs)
            or any(p.span in prior.refs and p.at > piece.at for p in packet.pieces)
        ):
            raise ValueError("只能用本次本人新反馈核对上次推测。")
        feedback = piece.locate(suggestion.quote)
        if action == "withdraw":
            if suggestion.statement is not None or refs:
                raise ValueError("撤回不产生新的推测或偏好。")
            return HypothesisChange(action, None, feedback)
        matching = [
            n
            for n in evidence
            if n.ref.key == feedback.key
            and feedback.start <= n.ref.start
            and n.ref.end <= feedback.end
        ]
        if action == "confirm":
            if (
                suggestion.statement is not None
                or len(refs) != 1
                or not matching
                or matching[0].kind != "preference"
            ):
                raise ValueError("确认必须单独引用本人新明确表达的持续偏好。")
            return HypothesisChange(action, None, feedback, matching[0].ref)
        if not matching or not set(refs).intersection(prior.refs):
            raise ValueError("修订须同时引用上次仍有效的依据和当前反馈。")

    if not suggestion.statement:
        raise ValueError("缺少待求证的推测。")
    proposed = Hypothesis(statement=suggestion.statement, refs=refs)
    return HypothesisChange(action, proposed, feedback)
