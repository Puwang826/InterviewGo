"""对照与网申之间只交接经核验、由本人勾选的成对引文。短时凭据不含原文。"""

from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic
from uuid import uuid4

from fastapi import Request
from pydantic import Field

from app.api import Input
from app.workspace import WorkspaceConflict

from .specialists import Quote, Unverified, serialize


class Selection(Input):
    index: int = Field(strict=True, ge=0, le=7)
    jd: Quote
    resume: Quote


class Handoff(Input):
    token: str = Field(min_length=1, max_length=64)
    selected: list[Selection] = Field(min_length=1, max_length=8)

    def verify_drafts(self, drafts: list[dict]):
        # 拼接后的段落边界不能被当成原简历中连续的一段。
        for draft in drafts:
            if not any(draft["evidence"] in pair.resume for pair in self.selected):
                raise Unverified


def _fingerprint(jd: str, resume: str) -> str:
    return sha256(serialize({"jd": jd, "resume": resume}).encode()).hexdigest()


@dataclass(frozen=True)
class _Receipt:
    job_id: str
    revision: int
    session: str
    expires: float
    pairs: dict[int, str]


def _cache(request: Request) -> OrderedDict[str, _Receipt]:
    state = request.app.state
    if not hasattr(state, "comparison_receipts"):
        state.comparison_receipts = OrderedDict()
    return state.comparison_receipts


def offer(request: Request, session: str, job_id: str, revision: int, items: list[dict]):
    pairs = {
        index: _fingerprint(item["jd"], item["resume"])
        for index, item in enumerate(items)
        if item["kind"] == "match" and item["resume"]
    }
    if not pairs:
        return None
    token = uuid4().hex
    cache = _cache(request)
    cache[token] = _Receipt(job_id, revision, session, monotonic() + 900, pairs)
    while len(cache) > 64:
        cache.popitem(last=False)
    return token


def excerpts(
    request: Request, session: str, job_id: str, revision: int, handoff: Handoff
) -> tuple[str, str]:
    receipt = _cache(request).get(handoff.token)
    if (
        not receipt
        or receipt.expires <= monotonic()
        or (job_id, revision, session) != (receipt.job_id, receipt.revision, receipt.session)
    ):
        raise WorkspaceConflict("岗位已变更或对照已过期，请重新核对。未调用模型。")
    rows = handoff.selected
    if len({r.index for r in rows}) != len(rows) or any(
        receipt.pairs.get(r.index) != _fingerprint(r.jd, r.resume) for r in rows
    ):
        raise WorkspaceConflict("所选引文与原对照不一致，未调用模型。")
    return "\n\n".join(r.jd for r in rows), "\n\n".join(r.resume for r in rows)
