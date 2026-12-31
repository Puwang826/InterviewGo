"""本人授权的条目理解。只校验本轮依据及来源权限，不推断句意或维护存储。"""

from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import Field

from .assistant.tasks.base import Record

type _Line = Annotated[str, Field(min_length=1, max_length=240, pattern=r"\S")]
type _Sources = Mapping[str, tuple[str, str]]
_SPEECH = {"message", "user", "entry_user", "related_user", "unreviewed", "correction"}
_FIRST_HAND = _SPEECH | {"supplement", "corrected_personal", "corrected_team"}
_MATERIAL = _FIRST_HAND | {"project"}
_QUESTION = _MATERIAL | {"topic", "jd", "experience", "reference"}
_EVENTS = {"context", "contribution", "detail", "team"}


class _Citation(Record):
    source: str
    quote: str = Field(min_length=2, max_length=1200, pattern=r"\S")


class _Grounded(Record):
    text: _Line
    evidence: list[_Citation] = Field(min_length=1)

    def check(self, sources: _Sources) -> set[str]:
        kinds = set()
        seen = set()
        for item in self.evidence:
            key = (item.source, item.quote)
            if key in seen or item.source not in sources:
                raise ValueError("引文重复或超出本轮材料。")
            seen.add(key)
            kind, text = sources[item.source]
            start = text.find(item.quote)
            if start < 0 or text.find(item.quote, start + 1) >= 0:
                raise ValueError("引文无法唯一定位。")
            kinds.add(kind)
        return kinds


class _Fact(_Grounded):
    kind: Literal["context", "contribution", "detail", "team", "idea", "inference", "open"]
    # 仅应用输入有权标记本人更正。返回建议时不传递控制字段。
    corrected: bool = Field(default=False, exclude=True)

    def validate_sources(self, sources: _Sources) -> None:
        kinds = self.check(sources)
        if self.corrected and (
            kinds != {"correction"}
            or len(self.evidence) != 1
            or self.text != self.evidence[0].quote
        ):
            raise ValueError("本人更正必须对应本次提供的纠正原文。")
        if self.kind == "context" and kinds == {"reference"}:
            return
        if not kinds <= (_QUESTION if self.kind == "open" else _MATERIAL):
            raise ValueError("岗位、面经、主题或助手回复不能作为经历依据。")
        if self.kind == "contribution" and "corrected_team" in kinds:
            raise ValueError("已更正为他人负责，不能归到本人。")
        if self.kind == "team" and "corrected_personal" in kinds:
            raise ValueError("已更正为本人负责，不能归到他人。")
        if self.kind == "detail" and not kinds.intersection(_FIRST_HAND):
            raise ValueError("讨论新增的细节要有本人补充。")
        if self.kind == "idea" and not kinds.intersection(_SPEECH | {"supplement"}):
            raise ValueError("本人观点需要本人的表达。")


class _ProposedFact(_Fact):
    # 判断针对这一项的引文，不能把同一发言中的另一段真实经历一起归为试答。
    basis: Literal["actual", "practice"] | None = Field(default=None, exclude=True)

    def reviewed(
        self, sources: _Sources, in_question: bool, disputed: set[_Citation]
    ) -> _Fact | None:
        if self.corrected:
            return None
        if self.kind == "detail" and len(self.evidence) == 1 and self.basis is None:
            # 旧回包把手册原文放进了个人细节。只收已核验的短原文作资料背景，
            # 不把模型对该段的推断或任何个人归属一起带入。
            ref = self.evidence[0]
            if ref.source in sources and sources[ref.source][0] == "reference":
                self.check(sources)
                return _Fact(kind="context", text=f"参考资料原文「{ref.quote}」", evidence=[ref])
        self.validate_sources(sources)
        if self.basis == "practice":
            disputed.update(
                e for e in self.evidence if sources[e.source][0] in _SPEECH - {"correction"}
            )
            if self.kind not in {"open", "idea"}:
                return None
        elif self.kind in _EVENTS and self.basis != "actual":
            # 当前题、本人作答后归题的消息、以及以后重新引用的同一段发言须同等核验。
            turns = {"user", "related_user", "unreviewed"}
            if in_question:
                turns.add("message")
            unchecked = [e for e in self.evidence if sources[e.source][0] in turns]
            if unchecked:
                disputed.update(unchecked)
                return None
        return _Fact.model_validate(self.model_dump())


class _Suggestion(_Grounded):
    reason: _Line
    next: _Line

    def validate_sources(self, sources: _Sources) -> None:
        if not self.check(sources) <= _QUESTION:
            raise ValueError("继续练习的建议缺少本次依据。")


class Understanding(Record):
    facts: list[_Fact]
    suggestions: list[_Suggestion] = Field(max_length=2)

    def validate_sources(self, sources: _Sources) -> None:
        for items in (self.facts, self.suggestions):
            for item in items:
                item.validate_sources(sources)
            if len({item.text.strip() for item in items}) != len(items):
                raise ValueError("同一项理解或建议重复。")


class PriorUnderstanding(Understanding):
    resolved: list[_Suggestion] = Field(default_factory=list, max_length=5)

    def validate_sources(self, sources: _Sources) -> None:
        super().validate_sources(sources)
        for item in self.resolved:
            item.validate_sources(sources)


class _Retire(Record):
    # 仅限本次提交的原有条目和当前本人原话。不用相似度猜测要更正哪一项。
    text: _Line
    quote: str = Field(min_length=2, max_length=1200, pattern=r"\S")


def _retirements(rows: object, sources: _Sources, previous: PriorUnderstanding | None) -> set[str]:
    if not previous or "message" not in sources or not isinstance(rows, list):
        raise ValueError("增量更新只用于已提供上一版理解的普通对话。")
    available = {item.text for item in previous.facts if not item.corrected}
    retired = set()
    for row in rows:
        item = _Retire.model_validate(row)
        if item.text not in available or item.text in retired:
            raise ValueError("未提供这项旧理解，或它是本人手动更正。")
        evidence = _Citation(source="message", quote=item.quote)
        _Grounded(text=item.text, evidence=[evidence]).check(sources)
        retired.add(item.text)
    return retired


def _question_key(text: str) -> str:
    # 只核对同一句追问的显示差异，改述由模型结合本轮目标辨别。
    return "".join(text.split()).casefold().rstrip("?？")


def _current_facts(facts: list[_Fact]) -> list[_Fact]:
    """仅折叠同类、同一组逐字引文上的排版差异。数值、版本号和引文本身不做归一化。"""
    current = {}
    pending = None
    for fact in facts:
        if fact.kind == "open":
            # 沿用模型给的优先顺序，待确认项不与已知内容争位置。
            pending = pending or fact
            continue
        text = fact.text.strip()
        key = "".join(
            ch
            for i, ch in enumerate(text)
            if not (
                ch in "，,"
                and 0 < i < len(text) - 1
                and all(
                    not c.isascii() and c.isalpha() and not c.isnumeric()
                    for c in (text[i - 1], text[i + 1])
                )
            )
        )
        current[fact.kind, frozenset(fact.evidence), key] = fact
    result = list(current.values())
    if pending:
        result.append(pending)
    return result


def reviewed_snapshot(
    raw: object, sources: _Sources, previous: PriorUnderstanding | None, *, in_question: bool
) -> Understanding | None:
    """逐项核对模型提议。输入的历史快照仍由 _Chat 在发出前严格整体验证。"""
    if not isinstance(raw, dict) or raw.keys() - Understanding.model_fields.keys() - {"retire"}:
        return None
    delta = "retire" in raw
    try:
        retired = _retirements(raw["retire"], sources, previous) if delta else set()
    except ValueError:
        return None
    pinned = [item for item in previous.facts if item.corrected] if previous else []
    if raw == {"facts": [], "suggestions": []}:
        return Understanding(facts=pinned, suggestions=[])

    groups = {}
    incomplete = set()
    disputed: set[_Citation] = set()
    for name in ("facts", "suggestions"):
        rows = raw.get(name)
        items = {}
        if not isinstance(rows, list):
            incomplete.add(name)
        else:
            for row in rows:
                try:
                    if name == "facts":
                        item = _ProposedFact.model_validate(row).reviewed(
                            sources, in_question, disputed
                        )
                        if item is None:
                            incomplete.add(name)
                            continue
                    else:
                        item = _Suggestion.model_validate(row)
                        item.validate_sources(sources)
                except ValueError:
                    # 同一条的引文必须全部可信，不能裁掉坏引文后继续使用结论。
                    incomplete.add(name)
                    continue
                items.setdefault(item.text.strip(), item)
        groups[name] = items
    if not any(groups.values()) and not retired:
        return None
    if len(groups["suggestions"]) > 2:
        incomplete.add("suggestions")
    if delta and previous:
        # 不把缺字段或引用错误当作移除许可。输出仍是应用已有的完整快照。
        if "facts" in incomplete:
            return None
        existing = {item.text.strip(): item for item in previous.facts if item.text not in retired}
        if any(key in existing and existing[key] != item for key, item in groups["facts"].items()):
            return None
        groups["facts"] = existing | groups["facts"]
        if "suggestions" in incomplete:
            groups["suggestions"] = {s.text.strip(): s for s in previous.suggestions}
    elif previous and incomplete:
        # 缺失、残缺或空的一组不能据此删除旧项。完整非空的一组仍可独立更新，
        # 尤其不能因建议有误把本人已更正的旧分工合并回来。
        for name, items in groups.items():
            if name in incomplete or not items:
                # 不能借另一项核验失败，把同一段尚未证实的试答重新补成经历。
                old = {
                    item.text.strip(): item
                    for item in getattr(previous, name)
                    if name != "facts"
                    or (
                        (item.kind != "open" or not items)
                        and (item.kind not in _EVENTS or disputed.isdisjoint(item.evidence))
                    )
                }
                groups[name] = old | items
    # 在旧项回填后核对，避免部分无效的回包重新带回已解决追问或改写本人更正。
    corrected_ids = {fact.evidence[0].source for fact in pinned}
    corrected_text = {fact.text.strip() for fact in pinned}
    resolved = previous.resolved if previous else []
    answered = {_question_key(tip.next) for tip in resolved}
    titles = {_question_key(tip.text) for tip in resolved}
    facts = [
        item
        for item in groups["facts"].values()
        if item.text.strip() not in corrected_text
        and not any(e.source in corrected_ids for e in item.evidence)
        and not (item.kind == "open" and _question_key(item.text) in answered)
    ]
    tips = [
        tip
        for tip in groups["suggestions"].values()
        if _question_key(tip.next) not in answered and _question_key(tip.text) not in titles
    ]
    if not facts and not tips and not retired:
        return None
    return Understanding(facts=[*pinned, *_current_facts(facts)], suggestions=tips[:2])


INCREMENTAL = """本次普通对话已有 understanding。只更新受影响的理解，不重写整页。
有变化时在返回的 understanding 内同时给 facts、retire 和 suggestions。facts 只列新项或修订后的项。
retire 列出本轮本人明确更正、撤回或解决的旧项，例如 [{"text":"逐字复制旧项的 text","quote":"逐字引用本轮纠正原话"}]。
纯新增时 retire 为 []。不能撤销本人手改项。没有列在 retire 的旧项由程序保留。建议只返回仍有必要的完整短清单。
未提供的新信息不能推翻旧结论。无变化就省略 understanding。"""


INSTRUCTION = """reply 直接回应当下问题。understanding 只归纳本次有依据的内容，不在 reply 重复整页。
条目情况只依据本次 sources 和普通聊天的当前 message。标题、题面、旧回复和旧理解不能代替原文。不要声称读过未提供的资料，也不能推断它不存在、已作废或据此撤销旧结论。
只看指定材料时按原文说明出处，不能把材料的表述说成本人已确认。工作归属有歧义就保留不确定，确实影响回答时只澄清一点。
能答的先答。只有缺少关键材料才简短指出缺哪一处，提示在「本次参考」选入相关资料或贴出原文。没有可核实的更新时别用空数组覆盖。
首次有足够材料、本人补充做法/分工/条件/结果、纠正或解决疑点时，必须同时返回 understanding。即使同一句还在问怎么讲、可能被追问什么，也要提取新增细节。
对照本次原文和最近本人发言，补上此前遗漏但仍有效的细节，保留已有依据的重要内容，替换已纠正的说法，去掉过期建议。普通聊天确无变化才省略 understanding。
例如，原文 m1 是“团队重排了入场流程”，普通对话本人说“我比较了调整前后的排队时长，可能会被问什么？”，返回：
{"reply":"可能会问你怎么选对比时段，才能减少客流量差异的影响。","understanding":{"facts":[{"kind":"team","text":"团队调整入场流程","evidence":[{"source":"m1","quote":"团队重排了入场流程"}]},
{"kind":"contribution","basis":"actual","text":"本人比较了调整前后的排队时长","evidence":[{"source":"message","quote":"我比较了调整前后的排队时长"}]}],
"suggestions":[{"text":"比较口径","reason":"还没说明怎样排除客流量不同的影响","next":"你选了哪些时段做前后对比？",
"evidence":[{"source":"message","quote":"我比较了调整前后的排队时长"}]}]}}。例子只示意结构。
facts 每条只说一件具体的事。context 背景，contribution 本人实际工作，team 他人或团队贡献，
detail 讨论补充的真实做法、条件或结果，idea 本人明确提出的观点或设想，inference 助手有依据但待证实的判断，
同一事实和依据只保留一条。没有变化就沿用原句，有更正就用有效新证据替换旧说法，保留不同数字、版本和条件。
open 最多一条，只留本人明确想核实或当前确实阻碍作答的具体疑点，放在事实之后。没提及的信息不列清单，不重复 suggestions。推测只能作可选核实，不可决定主体回答。
先读每条引文所在的完整发言，逐项区分实际经历和练习，旧理解也要重新核对。试答中的拟议做法不因说得具体、重复出现或截掉前提就变成经历。
引用题内发言（本题或本轮归题的 message、user、related_user、unreviewed）写 context、contribution、team、detail，必须有明确的实际经历，并在该项写 "basis":"actual"。
例如“现场我曾清点过人数。如果重做，我会分批放行”，只有清点是已做。设想只留在讨论中，或以 "basis":"practice" 记为 idea 或 open，注明仍在试答或待核实。不要替用户实施方案。
suggestions 最多 2 条，每条必须有 text、具体原因 reason、可接着问的 next 和自身的 evidence。没有合适建议或缺依据时给 []，照常返回 facts。
已答清或本人说明已解决就移除。题单只说明列过题，不能推断做过、已掌握或已有个人稿。
每项 evidence 引用本次原件或本人发言的真实 id，quote 连续逐字且唯一，含主语、否定和限制。
上轮曾用 message 引用的内容，重引时请复制这次 sources 对应的实际 id，别指到本轮新消息。
本次普通对话用户原话用保留编号 message，不能用 reply、助手旧话或前次归纳作证。
reference 中仍有效且与当前条目有关的规定可单独作 context，写清资料出处，引用当前版本原文，不归入本人或团队经历。JD、面经和主题只可用于 open。转贴在本人消息里也一样。
沿用有效更正，不用旧材料反推。涉及本人观点或新增细节必须引用本人表达。明确全部清除时才同时给两个空数组。"""
