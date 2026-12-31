"""工作台与主助手共用的 Python 接口 v1。首批只允许选择只读操作。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, model_validator

type Key = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^\S+$")]
type Text = Annotated[str, StringConstraints(pattern=r"\S")]


class _Message(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        revalidate_instances="always",
        hide_input_in_errors=True,
    )


class Candidate(_Message):
    # ref 只在本轮有效。业务编号、所属项目和版本由工作台单独保管。
    ref: Key
    action: Literal["resume_question", "lookup_resume"]
    label: Text = Field(repr=False)


class Turn(_Message):
    version: Literal["1"] = "1"
    task_id: Key
    request_id: Key
    entry: Literal["home", "jobs", "library", "prep", "pet"]
    message: Text = Field(repr=False)
    candidates: tuple[Candidate, ...] = ()
    focus: Key | None = None

    @model_validator(mode="after")
    def valid_refs(self) -> Self:
        refs = {c.ref for c in self.candidates}
        if len(refs) != len(self.candidates) or (self.focus is not None and self.focus not in refs):
            raise ValueError("候选引用重复或当前对象不在本轮范围内。")
        return self


class _Reply(_Message):
    version: Literal["1"] = "1"
    request_id: Key


class Select(_Reply):
    kind: Literal["select"] = "select"
    ref: Key


class Clarify(_Reply):
    kind: Literal["clarify"] = "clarify"
    question: Text = Field(max_length=500, repr=False)
    refs: tuple[Key, ...] = ()


class Stop(_Reply):
    kind: Literal["stop"] = "stop"
    reason: Literal["needs_model", "out_of_scope", "insufficient_context", "uncertain"]


type Decision = Annotated[Select | Clarify | Stop, Field(discriminator="kind")]
type Infer = Callable[[str], Awaitable[dict[str, JsonValue]]]


@dataclass(frozen=True, slots=True)
class Ports:
    # 仅接收任务指令。模型、凭据、受权的用户输入和用量控制由应用侧绑定。
    infer: Infer | None = None


type Decide = Callable[[Turn, Ports], Awaitable[Decision]]
