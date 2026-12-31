"""L01 首页与本人发起的今日安排。只选择应用提供的条目和操作。"""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from .base import Record, Ref, Spec, Text

type Minutes = Annotated[int, Field(ge=1, le=1440)]
type Brief = Annotated[Text, Field(max_length=180)]


class Item(Record):
    ref: Ref
    label: Text
    text: Text | None = None


class Card(Item):
    kind: Literal["job", "prep", "before", "after", "interview", "material"]
    actions: list[Ref] = Field(default_factory=list, max_length=12)
    pair: Ref | None = None


class Home(Record):
    goal: Text | None = None
    items: list[Card] = Field(max_length=200)

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len({i.ref for i in self.items}) != len(self.items):
            raise ValueError("首页项重复。")
        for item in self.items:
            if len(set(item.actions)) != len(item.actions):
                raise ValueError("入口重复。")
        return self


class Module(Record):
    layout: Literal["list", "resume", "compare", "empty"]
    title: Brief
    refs: list[Ref] = Field(max_length=8)
    actions: list[Ref] = Field(max_length=4)
    reason: Brief


def _home(data: Home, result: Module) -> None:
    visible = {i.ref: i for i in data.items}
    selected = [visible[ref] for ref in result.refs]
    if len(set(result.refs)) != len(selected):
        raise ValueError("重复展示。")
    actions = {ref for item in selected for ref in item.actions}
    if len(set(result.actions)) != len(result.actions) or not set(result.actions) <= actions:
        raise ValueError("未提供该操作。")
    if result.layout == "empty":
        if selected:
            raise ValueError("空状态不得引用材料。")
        return
    if not selected:
        raise ValueError("不能凭空展示。")
    if result.layout == "compare":
        if [i.kind for i in selected] != ["before", "after"]:
            raise ValueError("需一组有顺序的对照。")
        a, b = selected
        if a.pair != b.pair or (
            not a.pair and sum(i.kind in {"before", "after"} for i in data.items) != 2
        ):
            raise ValueError("不能拼接无关版本。")
    elif any(i.kind in {"before", "after"} for i in selected):
        raise ValueError("对照材料不可拆分。")
    elif result.layout == "resume" and (len(selected) != 1 or selected[0].kind != "prep"):
        raise ValueError("只从一个已有备面位置继续。")


class Work(Item):
    minutes: Minutes | None = None


class Day(Record):
    goal: Text | None = None
    items: list[Work] = Field(min_length=1, max_length=100)
    previous: list[Ref] = Field(default_factory=list)
    minutes: Minutes | None = None

    @model_validator(mode="after")
    def valid_order(self) -> Self:
        available = {i.ref for i in self.items}
        if len(available) != len(self.items) or not set(self.previous) <= available:
            raise ValueError("今天可用的任务已变化。")
        if len(set(self.previous)) != len(self.previous):
            raise ValueError("旧计划有重复任务。")
        return self


class Step(Record):
    ref: Ref
    minutes: Minutes | None
    reason: Brief


class Plan(Record):
    steps: list[Step] = Field(max_length=100)
    deferred: list[Ref] = Field(max_length=100)
    question: Brief | None


def _today(data: Day, result: Plan) -> None:
    if result.question:
        if result.steps or result.deferred:
            raise ValueError("澄清时不替换原计划。")
        return
    refs = [step.ref for step in result.steps] + result.deferred
    if len(refs) != len(data.items) or set(refs) != {i.ref for i in data.items}:
        raise ValueError("任务重复、遗漏或未经授权。")
    if not result.steps:
        raise ValueError("需要给出首选，或先请本人澄清。")
    total = sum(step.minutes or 0 for step in result.steps)
    if total > 1440 or (
        data.minutes
        and (total > data.minutes or any(step.minutes is None for step in result.steps))
    ):
        raise ValueError("超出可用时间或缺少用时。")


_HOME = """从现有材料选择一个可忽略的首页模块，按本次目标和实际进度判断最有帮助的呈现。
输出 {"layout":"list","title":"简短标题","refs":["条目编号"],"actions":["操作编号"],"reason":"一句有依据的理由"}。
list 展示一至八项，只有岗位也可看已有投递。resume 只选一个 prep 从停下处继续。
compare 只选同一对 before、after 并按此顺序列出。原文、名称和链接由应用展示。
没有合适材料用 empty，两个数组都空。最多列四个选中项明确开放的操作，不生成链接。
不要从频次、收藏或点击猜测意愿、能力、邀约、JD 或练习结果。不能将未确认的推测作事实。
不要安排今天、自动开始任务或声称已操作。"""

_TODAY = """仅给本人主动请求的今日计划或调整建议。依据本次目标、可用时间、任务说明和上版剩余顺序。
输出 {"steps":[{"ref":"任务编号","minutes":20,"reason":"此时做它的理由"}],"deferred":[],"question":null}。
步骤有序，首项即当前重点。临时换任务、换顺序或压缩时间时先满足最新要求，再统筹其余事项。
所有 items 的 ref 在 steps 与 deferred 两处合计各一次。没有安排的项目列编号放入 deferred。
每个步骤的分钟是建议值，未给可用时间时可为 null，无需先问时间。有总时长时逐项给正整数且合计不超限。
不要求邀约、学习记录或汇报进度，不创建任务。确有影响做法的歧义才在 question 问一句，两个数组都空。"""

SPECS = {
    "home": Spec(Home, Module, _HOME, _home),
    "today": Spec(Day, Plan, _TODAY, _today),
}
