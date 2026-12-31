"""Agent 内部的不可变材料快照。稳定引用只在本机使用，不扩展公共 Turn。"""

from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.agent_contract import Key, Text

type Kind = Literal["personal", "team", "idea", "difficulty", "method", "preference", "episode"]
type Purpose = Literal[
    "original", "compare", "project", "draft", "followup", "personalize", "external"
]


class _Value(BaseModel):
    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
        revalidate_instances="always",
    )


class Version(_Value):
    workspace: Key
    project: Key
    source: Key
    revision: int = Field(ge=1)


class Source(_Value):
    key: Version
    at: AwareDatetime
    question: Key | None = None
    origin: Literal["user", "trial", "assistant", "derived"]
    text: Text = Field(repr=False)


class Span(_Value):
    key: Version
    start: int = Field(ge=0)
    end: int = Field(gt=0)

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.start >= self.end:
            raise ValueError("原话片段范围无效。")
        return self


class Note(_Value):
    ref: Span
    at: AwareDatetime
    question: Key | None
    kind: Kind
    quote: Text = Field(repr=False)


class Change(_Value):
    action: Literal["correct", "resolve", "disable", "delete"]
    target: Span
    replacement: Span | None = None
    evidence: Span | None = None

    @model_validator(mode="after")
    def check_change(self) -> Self:
        if (self.action == "correct") != (self.replacement is not None):
            raise ValueError("仅纠正需要提供替代片段。")
        if self.evidence:
            old, new = self.target.key, self.evidence.key
            if (old.workspace, old.project) != (new.workspace, new.project):
                raise ValueError("反馈与旧依据不在同一项目。")
        if self.replacement:
            old, new = self.target.key, self.replacement.key
            if (old.workspace, old.project) != (new.workspace, new.project) or old == new:
                raise ValueError("纠正必须来自同一项目的新来源或修订。")
        return self


class Hypothesis(_Value):
    """待验证的协作方式推测。只记录本人证据的出处，不能充当本人原话。"""

    statement: Text = Field(max_length=160, repr=False)
    refs: tuple[Span, ...] = Field(min_length=2, max_length=4)

    @model_validator(mode="after")
    def check_refs(self) -> Self:
        if len({ref.key.source for ref in self.refs}) != len(self.refs):
            raise ValueError("每条推测依据须来自不同发言。")
        if len({(ref.key.workspace, ref.key.project) for ref in self.refs}) != 1:
            raise ValueError("推测依据须属于同一工作区和项目。")
        return self


class Task(_Value):
    request_id: Key
    workspace: Key
    project: Key
    question: Key | None = None
    purpose: Purpose
    # 应用按本次用途提供明确白名单。可本机参考和可对模型披露分别判断。
    allowed: frozenset[Version] = frozenset()
    sendable: frozenset[Version | Span] = frozenset()
    # 由应用绑定已获准的本次请求，历史正文不能通过 goal 绕过白名单。
    goal: Text = Field(repr=False, max_length=3000)
    current: Version | None = None
    allow_tip: bool = False
    max_chars: int = Field(default=1200, ge=0)
    window_chars: int = Field(default=12000, ge=0)
    # 仅在应用另行核对推测及其全部依据可供本次分析时启用。默认保持 M1 的六项输出。
    allow_hypothesis: bool = False
    prior_hypothesis: Hypothesis | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def check_task(self) -> Self:
        if any(
            (item.key if isinstance(item, Span) else item) not in self.allowed
            for item in self.sendable
        ):
            raise ValueError("模型可用来源超出本次范围。")
        if self.purpose in {"draft", "followup"} and self.question is None:
            raise ValueError("整理和续练需要定位到原题。")
        if self.current and self.current not in self.allowed:
            raise ValueError("本次发言不在获准范围。")
        if self.prior_hypothesis and (
            not self.allow_hypothesis
            or any(
                (ref.key.workspace, ref.key.project) != (self.workspace, self.project)
                or (ref.key not in self.sendable and ref not in self.sendable)
                for ref in self.prior_hypothesis.refs
            )
        ):
            raise ValueError("上次推测或其依据未获本次授权。")
        return self
