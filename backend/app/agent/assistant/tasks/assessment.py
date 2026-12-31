"""AG02。一次只读评估，按本次原件重建判断，给本人可核对的复用提议。"""

import re
from typing import Literal, Self

from pydantic import ConfigDict, Field, ValidationError, model_serializer, model_validator

from ..local import compact
from .base import Evidence, Record, Ref, Spec, Text, check_evidence

_ROUNDS = {"quick": (3, 5), "deep": (6, 10)}
_PERSON = {"answer", "correction"}
_EVIDENCE_LIMIT = 5
_SPACE = re.compile(r"\s+")


class Source(Record):
    ref: Ref
    kind: Literal[
        "goal", "jobs", "interview", "resume", "note", "prep", "performance", "answer", "correction"
    ]
    text: Text = Field(repr=False)
    question: str | None = Field(default=None, max_length=1000, repr=False)


class Materials(Record):
    sources: list[Source] = Field(min_length=1, max_length=200)
    asked: list[Text] = Field(default_factory=list, max_length=20, repr=False)
    depth: Literal["quick", "deep"] | None = None
    finish: bool = False

    @property
    def closing(self) -> bool:
        return self.finish or (self.depth is not None and len(self.asked) >= _ROUNDS[self.depth][1])

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if len({s.ref for s in self.sources}) != len(self.sources):
            raise ValueError("材料编号重复。")
        if any(len(q) > 1000 for q in self.asked):
            raise ValueError("此前问题过长。")
        if self.depth is None and self.finish:
            raise ValueError("需要指定本次了解的深度。")
        if self.depth and len(self.asked) > _ROUNDS[self.depth][1]:
            raise ValueError("本次了解已达追问上限。")
        # 只按本轮应用传入的已答问题计数。独立补充和主动纠正不占轮数。
        paired = [s for s in self.sources if s.question]
        if paired and (
            not self.depth
            or any(s.kind not in _PERSON for s in paired)
            or [s.question for s in paired] != self.asked
        ):
            raise ValueError("本人回答与已答问题不符。")
        return self

    @model_serializer(mode="wrap")
    def _wire(self, serialize):
        data = serialize(self)
        for source in data["sources"]:
            if not source["question"]:
                del source["question"]
        if self.depth is None:
            del data["depth"], data["finish"]
        else:
            data["finish"] = self.closing
        return data


class Quote(Evidence):
    quote: Text = Field(max_length=240)


class Finding(Record):
    area: Literal["goal", "progress", "experience", "coverage", "performance", "preference", "plan"]
    status: Literal["known", "inferred", "unknown"]
    text: Text = Field(max_length=240)
    evidence: list[Quote] = Field(default_factory=list, max_length=_EVIDENCE_LIMIT)
    # 模型在已给出处的判断上提议复用。应用仍只收到展开并核验过的 memories。
    reuse: bool = Field(default=False, exclude=True)
    # 由同一次语义判断定位已被本人纠正的旧片段，绝不把旧话附到新结论上。
    replaces: list[Quote] = Field(default_factory=list, max_length=3, exclude=True)


class Priority(Record):
    text: Text = Field(max_length=160)
    reason: Text = Field(max_length=240)
    evidence: list[Quote] = Field(max_length=_EVIDENCE_LIMIT)


class Memory(Record):
    kind: Literal["goal", "progress", "experience", "performance", "preference", "plan"]
    text: Text = Field(max_length=240)
    evidence: list[Quote] = Field(min_length=1, max_length=_EVIDENCE_LIMIT)


class _Response(Record):
    """外层只分出各独立部分。内层仍按严格类型、逐字出处和本人纠正核对。"""

    model_config = ConfigDict(extra="ignore")
    findings: object = None
    priority: object = None
    question: object = None
    memories: object = None
    reply: object = None


class Assessment(Record):
    findings: list[Finding] = Field(min_length=5, max_length=10)
    priority: Priority
    question: Text | None = Field(default=None, max_length=240)
    memories: list[Memory] = Field(default_factory=list, max_length=5)
    reply: str | None = Field(default=None, repr=False)

    @model_serializer(mode="wrap")
    def _wire(self, serialize):
        data = serialize(self)
        if self.reply is None:
            del data["reply"]
        return data


# 限定各类已知项的直接来源。是否为当下目标、确切分工或真实表现由模型看原文判断。
_KNOWN = {
    "goal": _PERSON | {"goal", "resume"},
    "progress": _PERSON | {"jobs", "interview"},
    "experience": _PERSON | {"resume"},
    "coverage": _PERSON | {"resume", "note", "prep", "performance"},
    "performance": _PERSON | {"performance"},
}
_EXTRA = {"plan": _PERSON, "preference": _PERSON}


def _original(item: Quote, text: str) -> Quote:
    """只折叠已有的连续空白，不增删词间边界。返回同一段原件的连续切片。"""
    if not _SPACE.search(item.quote):
        return item
    key = _SPACE.sub(" ", item.quote)
    flat = _SPACE.sub(" ", text)
    start = flat.find(key)
    if start < 0:
        raise ValueError("引文未逐字命中。")
    if flat.find(key, start + 1) >= 0:
        raise ValueError("引文在折叠空白后重复出现。")
    end = start + len(key)
    # 每个空白段在 flat 中只占一位。分别补回起点前和终点前被折叠的长度。
    left, offset = start, 0
    for gap in _SPACE.finditer(text):
        position = gap.start() - offset
        if position >= end:
            break
        extra = gap.end() - gap.start() - 1
        if position < start:
            left += extra
        offset += extra
    return Quote(ref=item.ref, quote=text[left : end + offset])


def _check_quotes(
    quotes: list[Quote], sources: dict[str, str], field: str = "evidence"
) -> list[Quote]:
    checked = []
    for i, item in enumerate(quotes):
        if item.ref not in sources:
            raise ValueError(f"{field}[{i}].ref 不属于本次来源。")
        try:
            item = _original(item, sources[item.ref])
        except ValidationError:
            raise ValueError(f"{field}[{i}].quote 原文超出引文长度限制。") from None
        except ValueError as exc:
            raise ValueError(f"{field}[{i}].quote {exc}") from None
        try:
            check_evidence(item, sources)
        except ValueError:
            reason = "引文重复出现。" if item.quote in sources[item.ref] else "引文未逐字命中。"
            raise ValueError(f"{field}[{i}].quote {reason}") from None
        if item in checked:
            raise ValueError(f"{field}[{i}] 同一结论的依据重复。")
        checked.append(item)
    return checked


def _follow_up(question: str | None, asked: list[str]) -> str | None:
    if not question:
        return None
    # 只去掉排版差异和明显多问。语义是否已回答，由同一次评估结合全部材料决定。
    key = compact(question)
    if key.count("?") > 1 or not key.rstrip("?"):
        return None
    if any(key.rstrip("?") == compact(old).rstrip("?") for old in asked):
        return None
    return question.strip()


def _check_item(item: Finding, data: Materials, kinds: dict[str, str]) -> None:
    allowed = _KNOWN | _EXTRA if data.depth else _KNOWN
    if item.area not in allowed:
        raise ValueError("本次未开放该评估项。")
    if item.status == "unknown":
        return
    if not item.evidence:
        raise ValueError("事实和推测需要依据。")
    origins = {kinds[q.ref] for q in item.evidence}
    if item.area == "performance" and (
        origins.isdisjoint(_KNOWN["performance"])
        or (data.depth and not origins <= _KNOWN["performance"])
    ):
        raise ValueError("来源不足以判断实际表现。")
    if item.status == "known" and not origins <= allowed[item.area]:
        raise ValueError("来源类型不支持该事实。")


def _replaced(
    item: Finding, data: Materials, sources: dict[str, str], order: dict[str, int]
) -> list[tuple[str, int, int]]:
    if not item.replaces:
        return []
    replaced = _check_quotes(item.replaces, sources, "replaces")
    updates = [order[q.ref] for q in item.evidence if data.sources[order[q.ref]].kind in _PERSON]
    if not data.depth or not updates or item.status == "inferred":
        raise ValueError("替代旧说法必须有本人明确补充或纠正。")
    removed = []
    for old in replaced:
        if order[old.ref] >= max(updates):
            raise ValueError("本人更正只能替代此前的记录。")
        start = sources[old.ref].index(old.quote)
        removed.append((old.ref, start, start + len(old.quote)))
    return removed


def _memories(
    response: _Response, findings: list[Finding], kinds: dict[str, str], sources: dict[str, str]
) -> list[Memory]:
    # 先排除有问题的结论，再从保留的已知项核对两种复用提议，不能从旧清单复活。
    supported = set()
    selected = []
    for item in findings:
        if item.status != "known" or item.area == "coverage":
            continue
        if item.area == "goal" and all(kinds[q.ref] == "resume" for q in item.evidence):
            continue
        supported.add((item.area, item.text, frozenset(item.evidence)))
        if item.reuse:
            selected.append(Memory(kind=item.area, text=item.text, evidence=item.evidence))

    # 旧清单即使为空或格式有误，也不自动扩大为内联提议。
    if "memories" in response.model_fields_set:
        selected = []
        if isinstance(response.memories, list):
            for raw in response.memories:
                try:
                    entry = Memory.model_validate(raw)
                    evidence = _check_quotes(entry.evidence, sources)
                    selected.append(entry.model_copy(update={"evidence": evidence}))
                except ValueError:
                    continue
    memories = []
    for proposal in selected:
        key = (proposal.kind, proposal.text, frozenset(proposal.evidence))
        if key in supported and len(key[2]) == len(proposal.evidence):
            supported.remove(key)
            memories.append(proposal)
            if len(memories) == 5:
                break
    return memories


def _problem(path: str, exc: ValueError) -> str:
    # 诊断仅返回受控字段名和错误类别，不记录材料、引文或模型原文。
    if isinstance(exc, ValidationError):
        first = exc.errors(include_input=False, include_context=False, include_url=False)[0]
        for name in first["loc"]:
            if isinstance(name, int):
                path += f"[{name}]"
            elif name in {
                "area",
                "status",
                "text",
                "evidence",
                "ref",
                "quote",
                "reuse",
                "replaces",
                "reason",
            }:
                path += "." + name
        return f"{path} {first['type']}"
    separator = "." if str(exc).startswith(("evidence[", "replaces[")) else " "
    return f"{path}{separator}{exc}"


def _review(data: Materials, response: _Response, issues: list[str]) -> Assessment:
    sources = {s.ref: s.text for s in data.sources}
    kinds = {s.ref: s.kind for s in data.sources}
    jobs = {s.ref for s in data.sources if s.kind == "jobs"}
    order = {s.ref: i for i, s in enumerate(data.sources)}
    candidates = []
    removed = []
    wrong_origins = set()
    unsupported_claims = set()
    latest = next((s.ref for s in reversed(data.sources) if s.kind == "correction"), None)
    rows = response.findings if isinstance(response.findings, list) else []
    for i, raw in enumerate(rows):
        # 同一结论的多段引文必须整组通过，不能剪掉一段后冒充仍有完整依据。
        if isinstance(raw, dict) and "reuse" in raw and type(raw["reuse"]) is not bool:
            # 标记本身不构成事实。错误标记只取消这一项的内联复用提议。
            raw = raw | {"reuse": False}
            issues.append(f"findings[{i}].reuse 不是布尔值。")
        try:
            item = Finding.model_validate(raw)
            item = item.model_copy(update={"evidence": _check_quotes(item.evidence, sources)})
            removed.extend(_replaced(item, data, sources, order))
        except ValueError as exc:
            issues.append(_problem(f"findings[{i}]", exc))
            continue
        try:
            _check_item(item, data, kinds)
        except ValueError as exc:
            issues.append(_problem(f"findings[{i}]", exc))
            # 不受支持的是该判断及错用的出处。两份简历仍可分别核对版本差异。
            unsupported_claims.add(item.text)
            allowed = _KNOWN.get(item.area, _EXTRA.get(item.area, set()))
            wrong_origins.update(q for q in item.evidence if kinds[q.ref] not in allowed)
            continue
        if item.area == "progress" and item.status == "known":
            cited = {q.ref for q in item.evidence}
            # 一条 jobs 是一个岗位。仅凭多个岗位的局部样本，不能确认整体进度。
            # 严格子集不包含本人补充、纠正或独立邀约依据。
            if len(cited) > 1 and cited < jobs:
                issues.append(f"findings[{i}] 跨岗位判断仅引用部分岗位，降为推测。")
                unsupported_claims.add(item.text)
                item = item.model_copy(update={"status": "inferred", "reuse": False})
        candidates.append((i, item))

    def outdated(quotes: list[Quote]) -> bool:
        for q in quotes:
            start = sources[q.ref].index(q.quote)
            if any(
                ref == q.ref and start < end and begin < start + len(q.quote)
                for ref, begin, end in removed
            ):
                return True
        return False

    findings = []
    for i, item in candidates:
        if outdated(item.evidence):
            issues.append(f"findings[{i}] 引用了已被本人纠正的旧片段。")
            continue
        findings.append(item)

    # 缺失本人最新纠正时无法界定哪些旧结论仍然成立，不能把整批旧话当现状。
    if latest and not any(q.ref == latest for f in findings for q in f.evidence):
        raise ValueError("本次评估未核对最近的本人纠正。")

    try:
        priority = Priority.model_validate(response.priority)
        if not priority.evidence:
            raise ValueError("推荐缺少依据。")
        priority = priority.model_copy(
            update={"evidence": _check_quotes(priority.evidence, sources)}
        )
        if (
            outdated(priority.evidence)
            or wrong_origins.intersection(priority.evidence)
            or priority.reason in unsupported_claims
            or priority.text in unsupported_claims
        ):
            raise ValueError("推荐沿用了已失效或不支持结论的依据。")
    except ValueError as exc:
        issues.append(_problem("priority", exc))
        priority = Priority(
            text="暂时无法确定优先项",
            reason="本次建议的依据未能核实，已保留可核对的内容。",
            evidence=[],
        )

    # 保持既有五类输出。缺项的占位不含原断言、出处或复用标志。
    missing = [area for area in _KNOWN if not any(f.area == area for f in findings)]
    if len(findings) + len(missing) > 10:
        issues.append("findings 超出条数上限。")
        required = {
            next(i for i, f in enumerate(findings) if f.area == area)
            for area in _KNOWN
            if area not in missing
        }
        if latest:
            required.add(
                next(i for i, f in enumerate(findings) if any(q.ref == latest for q in f.evidence))
            )
        slots = 10 - len(missing) - len(required)
        rest = [i for i in range(len(findings)) if i not in required]
        keep = required.union(rest[:slots])
        findings = [f for i, f in enumerate(findings) if i in keep]
    for area in missing:
        issues.append(f"findings.{area} 缺少有效判断。")
        findings.append(Finding(area=area, status="unknown", text="这一项暂时无法核实。"))
    if not priority.evidence and not any(f.evidence for f in findings):
        raise ValueError("整份评估没有可核对的依据。")

    question = response.question
    if data.closing or not isinstance(question, str) or len(question) > 240:
        question = None
    # 口头概括没有自己的逐条引用。部分失败时不让它把被剔除的判断重新带回对话。
    reply = response.reply.strip() if isinstance(response.reply, str) else ""
    if issues or not data.depth or len(reply) > 240 or "?" in compact(reply):
        reply = ""
    return Assessment(
        findings=findings,
        priority=priority,
        memories=_memories(response, findings, kinds, sources),
        question=_follow_up(question, data.asked),
        reply=reply or None,
    )


def _check(data: Materials, response: _Response) -> Assessment:
    return _review(data, response, [])


def diagnose(payload: dict, raw: dict) -> tuple[str, ...]:
    """供已解析回包本机排查。复用交付核验，不触发推理，不返回个人内容。"""
    data = Materials.model_validate(payload)
    issues = []
    try:
        _review(data, _Response.model_validate(raw), issues)
    except ValueError as exc:
        issues.append(_problem("assessment", exc))
    return tuple(issues)


_INSTRUCTION = """你是陪本人求职的助手。综合这次授权的全部 sources，用简洁的第二人称说明现在到哪、最值得先补什么。不要预设研发岗、必有邀约或必须模拟。先交叉核对材料，已有答案就用上，勿把能查清的事抛回给本人。

每次重做当前评估。answer 是本人补充，correction 是本人纠正，按先后理解，结合回答更新判断和优先项。相同对象以最新明确说法为准，撤回的旧结论不要复活，不受影响的事实继续保留。最近一条 correction 必须在对应 finding 引原话，只有否定而无新事实时该点写 unknown。asked 只是已问的问题，不能当答案或引文。区分引用他人、团队、试答设想与本人实际行为。

findings 分五方面，每方面一条为主，已知与缺口确需分开时可拆，合计5至10条。status 用 known（直接证据）、inferred（有线索，写清不确定性）、unknown（本次无法核实，别说成没做过）。下列 known 来源均可另用本人 answer 或 correction。
goal 看本人目标 goal 或简历 resume 明示的意向，旧简历只说明该版。岗位频次最多支持推测。
progress 看 jobs 和 interview。分清收藏待投、实际已投、收到邀约、已定场次、已面。按这批记录的范围和时点说清口径，岗位、公司和轮次分别看，同岗多轮不重复算岗位。无邀约记录不能推出没收到，除非本人明说。定量结论优先按完整投递表列分子、分母和统计范围。个例只说明对应记录，不外推比例或趋势，不把概括当长期事实复用。
experience 看 resume 的具体行动、分工、结果和证据边界。简历写法不能自动归为个人独立贡献。
coverage 看 note、prep、resume、performance 中哪些题、经历或材料已有准备依据，指出与目标的关系。链接标题不代表读过正文。
performance 只看实际表现 performance 或本人对具体作答的自述，注明场景。只有笔记、草稿、题单、场次或简历时用 unknown，不能据此推测掌握程度。一次表现不外推长期能力。

priority 给一个能开始的具体行动和为什么先做，直接引用相关材料。若仍有会改变优先顺序的缺口或矛盾，只在 question 问最关键的一件事。别连问、重复 asked 或追问已答过的同义问题。没有必要就给 null。不要在其他字段夹带追问。
供本人核对后复用的已知项在对应 finding 内标 "reuse":true，其余省略。可不选，至多5条。保留对象和时间范围。不选 coverage、单凭简历的目标、推测、未知、建议或被更正的旧话。不再另抄一遍结论和引文。
每条 evidence 是数组，一般用1至3段原文，确需交叉核对时最多5段，每段都要核实。无法核实时写 unknown 和 []，不硬凑依据。每段选材有独立 ref，quote 必须在该 ref 的 text 中连续且唯一，保留原标点、空格和换行，尽量短，最多240字。不要用省略号拼接、改写或跨段引用。优先项单独引能支撑行动的原文，不能引用未核实的判断。示例仅示格式，不借用示例事实或编号：
{"findings":[
{"area":"goal","status":"known","text":"这次主投展陈策划","evidence":[{"ref":"s1","quote":"主投展陈策划"}]},
{"area":"progress","status":"known","text":"青禾策划岗已投，邀约情况待核实","evidence":[{"ref":"s2","quote":"青禾策划岗 已投"}]},
{"area":"experience","status":"known","text":"你负责春展动线设计","evidence":[{"ref":"s1","quote":"春展动线由我设计"}],"reuse":true},
{"area":"coverage","status":"known","text":"已有动线取舍的复盘提纲","evidence":[{"ref":"s3","quote":"动线取舍复盘提纲"}]},
{"area":"performance","status":"unknown","text":"还看不出脱稿能否讲清取舍","evidence":[]}],
"priority":{"text":"用春展练一次取舍说明","reason":"这能把提纲里的设计选择讲成具体决策","evidence":[{"ref":"s3","quote":"动线取舍复盘提纲"}]},
"""

_QUESTION = '"question":"你试过不看提纲讲清春展动线的取舍吗？"}'
_RESPONSE = '"reply":"春展的动线由你设计，取舍也有提纲了。接下来可以拿这段经历练口述。",'

_DIALOGUE = """
这是初次了解中的一轮。只据本轮所选片段，不能声称看过全文。本人回复里的 question 只是当时的提问，
可帮理解简答，不作本人表态或引用。先消化最后一次回复，更新整份评估。按本人目标串起岗位、材料、经历与准备，
不要把不同对象拼成一件事。职责不明就保留未知。笔记、错题、旧试答和后来补过的答案只说明准备过程，
不证明现在会或不会。本人说“上次没说清”也只代表那一次。不要默认从技术题、投递数或测验问起。
本人纠正了选中材料里的旧话时，在更新后的 finding 用 evidence 引本人新说法，另用 replaces 数组
标出被推翻的旧分句，格式同 evidence。只标能定位的冲突部分，不引用被推翻的旧话作为现状或建议依据。

除必需五方面，明确时可另列 area=preference（本人习惯、限制）或 plan（本人已决定接下来做的事）。
仅本人 answer 或 correction 里的明确表态能作这两类事实。计划用将来时，保留期限，勿把计划写成已完成。
临时指令、转贴、你的建议都不算。优先标记下次真能改变选岗、准备或练法的 reuse，写清对象和条件。
例如本人决定“下次先独立讲一遍”，只作为下一次的练习计划。

除 findings、priority、question 外，给一个简短 reply。用一两句话自然回应刚了解到的关键信息，
首轮说出从材料看见的具体情况，之后说哪一点发生了变化、接下来怎么用。只说有依据的事，别复读整表、
宣称保存或在 reply 里提问。追问只放在 question。比较不同答案会怎样改变眼下行动，
只问影响最大的一件事，不把几问串成一句，不重复已答或跳过的话题。不影响下一步的未知留到以后。
"""


def _instruction(data: dict) -> str:
    depth = data.get("depth")
    if not depth:
        return _INSTRUCTION + _QUESTION
    example = _INSTRUCTION + _RESPONSE
    answered = len(data["asked"])
    target, limit = _ROUNDS[depth]
    if data["finish"]:
        return (
            example
            + '"question":null}'
            + _DIALOGUE
            + "本次已经结束追问。把最后回答和更正纳入判断、复用提议与下一步，"
            '直接收口，所有字段都不再向本人提问，"question" 必须为 null。'
        )
    focus = (
        "快速了解。先让本人可以马上开始一件具体的事，不展开次要细节。"
        if depth == "quick"
        else "深入了解。交叉核对目标与岗位、经历分工和练习反馈，优先澄清影响选择的矛盾。"
    )
    pace = (
        "已到目标轮数，默认收口。只有不澄清就会选错对象、方向或下一步时才再问。"
        if answered >= target
        else "目标不是必问题数。已足够行动、本人希望结束或没有关键缺口，即使首轮也直接收口。"
    )
    return (
        example
        + _QUESTION
        + _DIALOGUE
        + focus
        + f"已答 {answered} 个问题，目标 {target} 个，最多还可追问 {limit - answered} 个。"
        + pace
        + "本轮至多问一个问题，收口用 question=null。"
    )


SPECS = {"assessment": Spec(Materials, _Response, _instruction, _check)}
