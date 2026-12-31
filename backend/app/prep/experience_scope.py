"""单题记忆任务的本地预览与实际发送边界。原话不进持久化授权记录。"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from time import monotonic
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.agent.assistant.memory import Packet, Plan, Source, Span, Task, Version, prepare
from app.workspace.store import JobInputError, WorkspaceConflict, now

from .memory_store import MemoryStore
from .records import find_question, uid
from .scope import Action, digest, materials
from .specialists import _COMMON, DISCUSSION_GROUNDING, MAX_TOKENS

# 两次调用分别有上限。正文的增量引文受 Task.max_chars 限制。
LIMIT = 60000
DISCUSSION = (
    "只讨论这道题。goal 和本次发言的明确要求优先于 style、练习习惯与下列默认出题规则。"
    "这次明确要直接讲解时就直接讲，不额外追问。要求按习惯练习时按已提供的 guide 调整，"
    "若要本人先答，只出题并等待，不示范、不代答、不先透露分工或解法。"
    "先试答时留出空间。goal 中要求结合历史、个人分工或困难，不能证明这些内容存在。"
    "讲解时说明关键条件并回到原题。不要声称已保存、删除、更新或完成操作。"
    "沿用原题和引文的关键术语。输出前核对用词，不引入无关概念。"
)
_ASSIGNMENT = (
    "说明分工时，只说有效原话明确归给各方的职责。某人“只做”一项，仅限定这个人的职责，"
    "不能推断其余工作由他人承担。要求两句话讲清双方分工且双方都有依据时，"
    "各用一句，可直接沿用本人原话，不另写项目背景。"
)
_CORRECTION = (
    "corrected_refs 标明在本次 memories 中由本人明确更正后有效的引用。"
    "同一事项上这些更正优先于 sources 中早期的项目或补充记录。"
    "直接给出当前有效结论。不回顾更正过程，连解释作废时也不要重复旧说法，除非本人明确要求回顾。"
    "不能将不同归属合并。若更正之间仍冲突，先请本人核对。"
    "用更正限制了分工、排除旧说法或设计问题也算采用，在 used_refs 中列出对应 ref。"
)
_RECEIPT = (
    "你只起草讨论正文，生成时应用尚未提交，保存状态由应用提交后的回执单独展示。"
    "即使用户要求记住或更正，也直接用“本次分工是……”或“你希望的练法是……”概括内容，"
    "不要用“已记下”“已更新”等操作确认开场，也不要承诺以后一定执行。"
    "输出前在内部核对本次明确的篇幅要求，必要时改写至符合句数和字数，不输出核对过程。"
    '只返回 JSON 对象 {"reply":"本题回应","used_refs":[]}。'
    "used_refs 必填，只能逐字填写本次 memories 中实际影响回答的 ref（m 加数字）。"
    "purpose 只说明用途，main 为正文，guide 为练法。sources 是原始材料，不参与记忆回执。"
    "只列实际采用的 memories[].ref，不填写用途、类别或自行编号。"
)


def _evidence_instruction(plan: Plan) -> str:
    # 只按实际给回答的证据类型和发言身份分流。不从用户的措辞推断历史。
    task, guide = plan.packet.task, plan.guide
    if not plan.main and not guide:
        rule = "memories 为空。没有获准的旧困难或个人分工记忆，used_refs 必须是空数组。"
        if task.purpose == "followup":
            return rule + (
                "先简短说明仅凭本次材料无法确认之前的困难和实际分工。"
                "只按原题和已知项目条件给一道通用变式，若需解释动机，只解释新条件考察什么。"
                "不得暗示用户曾卡在某处，也不以常见难点代替用户历史。"
            )
        return rule + "只依据本次材料回应。需要过往依据时坦言无法确认，不能暗示用户曾卡在某处。"

    if guide and guide.kind == "difficulty" and guide.ref.key != task.current:
        return (
            "仅当实际采用 guide 用途的片段并在 used_refs 中列出该片段的编号，才可说明上次困难。"
            "换条件追问时针对该处改变一个条件，只问一个具体问题。不推断今天仍不懂，不评价长期能力。"
        )
    if task.purpose == "followup" and any(note.kind == "personal" for note in plan.main):
        return (
            "未提供此前的困难证据。仅在本次确实要练习时直接出题，不回顾或猜测旧困难，不解释缺少的历史。"
            "从最新有效 personal 原话中选一项本人实际工作作为唯一主考点。"
            "原题仅作背景，team 仅界定协作边界，不考团队负责的工作。"
            "在本人工作的环节只改变一个条件，只问一个具体问题，"
            "用一句“假设……，你会如何……？”即可。不要列多问、附加核实问题或给答案。"
            "出题前自查，若去掉本人这项工作问题仍然成立，就重新聚焦到本人工作。"
        )
    if task.purpose == "personalize" and guide:
        return (
            "本轮练法按 guide 执行，不用它判定用户的能力或历史困难。练习时一次只问一个问题。"
            "要求换情境时，先在内部找出本人实际工作最依赖的一项条件，改变它再提问。"
            "自查若互换双方职责后仍能原样发问，就改为针对本人工作产出的一项具体取舍或异常。"
            "把变化放在情境里，不点明谁负责什么、不替本人回答。"
        )
    return (
        "未提供此前的困难证据。当前发言、分工、方法和偏好均不能证明上次卡在哪里。"
        "若需要旧困难请坦言无法确认，换条件时从原题设计变式。"
    )


class Discussion(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    reply: str = Field(min_length=1, max_length=3600, pattern=r"\S")
    used_refs: list[str] = Field(max_length=17)


@dataclass
class Grant:
    project: str
    model: int
    sequence: int
    operation: str = field(default_factory=lambda: str(uuid4()))
    task: str = field(default_factory=uid)
    snapshot: str = field(default_factory=uid)
    turn: str = field(default_factory=uid)
    at: str = field(default_factory=now)
    expires: float = field(default_factory=lambda: monotonic() + 900)
    checksum: str = ""
    revoked: bool = False
    committing: bool = False
    prior_calls: int = 0
    purpose: str = "experience"

    def check(self, profile):
        if self.revoked or monotonic() > self.expires or profile["revision"] != self.model:
            raise WorkspaceConflict("本次授权已失效或模型已更换，已停止。请核对已发请求的用量。")


@dataclass(frozen=True)
class Payload:
    stage: str
    instruction: str = field(repr=False)
    text: str = field(repr=False)
    refs: list[dict] = field(repr=False)
    corrected_facts: frozenset[str] = frozenset()
    ref_map: dict[str, str] = field(default_factory=dict, repr=False)
    review_map: dict[str, str] = field(default_factory=dict, repr=False)

    @property
    def size(self):
        return len(self.instruction) + len(self.text)


def encode(data) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class Scope:
    packet: Packet
    direct: dict = field(repr=False)
    checksum: str
    replacements: frozenset[Span] = field(default_factory=frozenset, repr=False)
    reviews: dict = field(default_factory=dict, repr=False)

    def analysis(self) -> Payload:
        return Payload(
            "memory",
            self.packet.instruction(),
            encode(self.packet.payload()),
            [p.span.model_dump() for p in self.packet.pieces],
        )

    def answer(self, plan: Plan) -> Payload:
        notes = [*plan.main, *([plan.guide] if plan.guide else [])]
        # 发出前即固定编号。回执只能逐项查此表，不能按编号位置推断未发送的引用。
        memories = []
        ref_map = {}
        for number, item in enumerate(plan.model_inputs(), 1):
            ref = f"m{number}"
            ref_map[ref] = item["ref"]
            purpose = "guide" if item["ref"] == "guide" else "main"
            memories.append(item | {"ref": ref, "purpose": purpose})
        # 覆盖本次反馈和历史已提交的更正。只发真正选中的临时编号，绝不发旧值和变更证据。
        replacements = self.replacements.union(
            c.replacement for c in plan.changes if c.action == "correct" and c.replacement
        )
        corrected = [
            item["ref"]
            for note, item in zip(notes, memories, strict=True)
            if note.ref in replacements
        ]
        review_map = {}
        for key, item in self.reviews.items():
            ref = f"m{len(memories) + 1}"
            review_map[ref] = key
            memories.append(dict(ref=ref, purpose="review", kind=item["kind"], quote=item["text"]))
        body = self.direct | {
            # 保留本机原件编号用于核对和来源失效检查。主答只能回执已发送的记忆。
            "sources": [{"kind": s["kind"], "text": s["text"]} for s in self.direct["sources"]],
            "memories": memories,
        }
        if corrected:
            body["corrected_refs"] = corrected
        return Payload(
            "discussion",
            _COMMON
            + DISCUSSION_GROUNDING
            + DISCUSSION
            + plan.instruction()
            + (
                _evidence_instruction(plan)
                if not self.reviews
                else (
                    "purpose=review 是本人在另一次面试复盘中明确说过的卡点或有效方法。"
                    "按本次目标、本人新反馈及当前题目判断适用性。相关时先说明引用哪条复盘原话，"
                    "用它具体改变这次解释、追问条件或练法。要求先答时只问一个具体问题，不提前揭示答案。"
                    "复盘不能证明项目分工或当前仍不会。无关就略过。采用只列实际影响本次回答的编号。"
                )
            )
            + (_ASSIGNMENT if plan.main else "")
            + (_CORRECTION if corrected else "")
            + _RECEIPT,
            encode(body),
            [n.ref.model_dump() for n in notes],
            frozenset(
                ref_map[item["ref"]]
                for item in memories
                if item["kind"] in {"team", "personal"} and item["ref"] in corrected
            ),
            ref_map,
            review_map,
        )

    def costs(self, only: bool) -> tuple[int, int]:
        analysis = self.analysis().size if self.packet.pieces else 0
        answer = 0 if only else self.answer(Plan(self.packet)).size
        # 每个原文字符 JSON 编码最多 6 字符，另留提示及引用字段容量。
        if analysis and answer:
            answer += self.packet.task.max_chars * 6 + 2000
        if max(analysis, answer) > LIMIT:
            raise JobInputError("这次材料较长，请缩小范围后重新预览。没有发起请求。")
        return analysis + answer, int(bool(analysis)) + int(bool(answer))

    def preview(self, profile, token, grant, only):
        from urllib.parse import urlsplit

        size, count = self.costs(only)
        extra = self.packet.payload().get("hypothesis")
        previous = extra and extra.get("prior")
        return {
            **self.direct,
            "sources": [] if only else self.direct["sources"],
            "reviews": list(self.reviews.values()),
            "experience": [
                {"id": ref, "kind": piece.kind or piece.origin, "text": piece.text}
                for ref, piece in self.packet.references().items()
            ],
            "partial": bool(self.packet.omitted),
            "hypothesis_allowed": extra is not None,
            **({"prior_hypothesis": previous["statement"]} if previous else {}),
            "host": urlsplit(profile["base_url"]).netloc,
            "model": profile["model"],
            "request_id": grant.operation,
            "token": token,
            "characters": size,
            "max_tokens": MAX_TOKENS * count,
            "max_calls": count,
            "prior_calls": grant.prior_calls,
        }


async def scope(memory: MemoryStore, project: dict, item: Action, grant: Grant) -> Scope:
    direct = materials(project, item)
    reviews = await memory.review_sources(item.review_ids)
    if item.memory_only and (not item.message or item.style != "together"):
        raise JobInputError("请说明要更正或停用的内容。")
    # 复盘引用沿用撤回、来源复核与采用回执；只有单独获准才进入本题记忆分析。
    sources, notes, changes = (
        await memory.snapshot(project, item.question_id) if item.with_experience else ([], [], [])
    )
    workspace = await memory.workspace_id()
    current = None
    if item.message and item.with_experience:
        current = Version(workspace=workspace, project=project["id"], source=grant.turn, revision=1)
        sources = [
            *sources,
            Source(
                key=current,
                at=datetime.fromisoformat(grant.at),
                question=item.question_id,
                origin="trial" if item.style == "try" else "user",
                text=item.message,
            ),
        ]
    allowed = frozenset(s.key for s in sources)
    goal = (
        "只处理本人本次明确的记忆更正，不要提取无关经历。" if item.memory_only else direct["style"]
    )
    allow, prior = False, None
    if item.allow_hypothesis:
        allow, prior = await memory.hypothesis(project, item.question_id)
    task = Task(
        request_id=grant.snapshot,
        workspace=workspace,
        project=project["id"],
        question=item.question_id,
        current=current,
        allow_hypothesis=allow,
        prior_hypothesis=prior,
        purpose="followup"
        if item.style == "followup"
        else ("personalize" if item.personalize else "project"),
        goal="\n".join([goal, direct["question"], item.goal]).strip(),
        allowed=allowed,
        sendable=allowed,
    )
    versions = {s.key.source: s.key for s in sources}
    remaining = [
        Span(key=versions[r["turn_id"]], start=r["start"], end=r["end"])
        for r in find_question(project, item.question_id).get("unprocessed", ())
        if r["turn_id"] in versions and not item.memory_only
    ]
    packet = prepare(task, sources, changes, notes=notes, unprocessed=remaining)
    if item.memory_only and not any(p.kind for p in packet.pieces):
        raise JobInputError("当前没有可定位的旧片段。请先核对原题中保存的经验。")
    # 包含窗口之外的修订、变更和手动操作。原文只在本轮内存中参与计算。
    stamp = digest(
        grant.operation,
        grant.task,
        grant.snapshot,
        grant.model,
        grant.sequence,
        reviews,
        item.model_dump(mode="json", include=set(Action.model_fields)),
        project,
        packet.payload(),
        [s.model_dump(mode="json") for s in sources],
        sorted(encode(n.model_dump(mode="json")) for n in notes),
        sorted(encode(c.model_dump(mode="json")) for c in changes),
    )
    active = {n.ref for n in notes}
    replacements = frozenset(
        c.replacement
        for c in changes
        if c.action == "correct" and c.replacement is not None and c.replacement in active
    )
    return Scope(packet, direct, stamp, replacements, reviews)
