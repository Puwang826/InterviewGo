"""声明语义任务的输入、输出及来源约束。这里没有服务连接或执行权限。"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, StringConstraints

type Ref = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
]
type Text = Annotated[str, StringConstraints(min_length=1, max_length=60000, pattern=r"\S")]


class Record(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        revalidate_instances="always",
    )


class Evidence(Record):
    ref: Ref
    quote: Text


def check_evidence(evidence: Evidence, sources: dict[str, str]) -> None:
    text = sources.get(evidence.ref, "")
    start = text.find(evidence.quote)
    if start < 0 or text.find(evidence.quote, start + 1) != -1:
        raise ValueError("引文无法唯一定位到本次授权材料。")


@dataclass(frozen=True)
class Spec:
    inputs: type[Record]
    outputs: type[Record]
    instruction: str | Callable[[dict], str]
    # 核验可返回去掉重复提问或未获支持的可选提议后的结果，返回 None 时沿用原结果。
    check: Callable[[Any, Any], Record | None]
