"""本人点选「针对本场准备」后的建议。轮次绑定和材料有效性由应用负责。"""

from typing import Literal, Self

from pydantic import Field, model_validator

from .base import Evidence, Record, Ref, Spec, Text, check_evidence


class Material(Record):
    ref: Ref
    kind: Literal[
        "job",
        "jd",
        "resume",
        "experience",
        "answer",
        "practice",
        "difficulty",
        "method",
        "feedback",
    ]
    text: Text


class Session(Record):
    goal: Text | None = None
    sources: list[Material] = Field(min_length=1, max_length=160)

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len({s.ref for s in self.sources}) != len(self.sources):
            raise ValueError("材料编号重复。")
        return self


class Focus(Record):
    focus: Text = Field(max_length=120)
    action: Literal["reuse", "add", "deepen", "practice"]
    advice: Text = Field(max_length=600)
    evidence: list[Evidence] = Field(min_length=1, max_length=8)


class Suggestions(Record):
    items: list[Focus] = Field(max_length=16)
    question: Text | None = Field(default=None, max_length=140)


def _check(data: Session, result: Suggestions) -> None:
    sources = {s.ref: s.text for s in data.sources}
    categories = {s.ref: s.kind for s in data.sources}
    if not result.items and not result.question:
        raise ValueError("缺少可用依据时请说明需要核对什么。")
    for item in result.items:
        if len({(e.ref, e.quote) for e in item.evidence}) != len(item.evidence):
            raise ValueError("不能重复计入同一引文。")
        for e in item.evidence:
            check_evidence(e, sources)
        kinds = {categories[e.ref] for e in item.evidence}
        if not kinds.intersection({"job", "jd", "resume", "experience", "answer"}):
            raise ValueError("经验不能单独充当本场考点依据。")
        if item.action == "reuse" and "answer" not in kinds:
            raise ValueError("复用需有已有回答。")


_INSTRUCTION = """只为当前岗位的这一轮面试给本人准备建议。按当前目标选材，不改日程、原稿或清单。
只返回 {"items":[{"focus":"考察点","action":"add","advice":"具体做法与理由","evidence":[{"ref":"材料编号","quote":"原话"}]}],"question":null}。
每项用 job 岗位背景、jd 本岗要求、resume 本版简历、experience 相关面经或 answer 已有回答中的直接引文支撑。
优先本场 JD 和相关面经，岗位名不能证明具体要求。面经不等于本人经历、必考题或目标公司原问。
按实际价值排序。reuse 须引已有回答并说明哪部分仍适用，add 用于补充有据的新考点，deepen 说明深入到哪一层。
practice 给一个具体变式或练法。practice 材料是练习记录，difficulty 和 method 是有依据的历史卡点与做法。
练习引用 history_team_ 是他人或团队工作，history_personal_ 是本人陈述，history_preference_ 仅影响练法。
若曾在条件变化时没能用上原理，可换一个条件让本人先判断，点明依据。已澄清是没听清时改为练习复述确认。
采用过往经验时同时引用该条及本场直接依据。最新本人 feedback 和本次目标优先，不因旧表现断定现在不会。
区分做过、讨论过与设想。不得推断长期弱项。仅给可核对的建议，缺材料时不编造，必要时在 question 简短问一句。"""

SPECS = {"session_prep": Spec(Session, Suggestions, _INSTRUCTION, _check)}
