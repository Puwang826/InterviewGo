"""一次获准的面试准备任务可用的专员。由主助手选择单项或组合，不创建日程。"""

import json
from collections.abc import Iterable

from .memory.consult import memory_advisor
from .memory.deep import Prior
from .memory.recall import Hits
from .orchestration import Specialist
from .tasks import Request, build


def interview_team(
    goal: str, sources: list[dict], *, hits: Hits | None = None, prior: Iterable[Prior] = ()
) -> dict[str, Specialist]:
    """sources 只含本场获准材料。调用方提供 hits 才开放跨专员使用入选片段。"""
    session = build("session_prep", {"goal": goal, "sources": sources})

    def brief(result: dict) -> str:
        # 原始岗位文本仅给本场专员，主助手只看已核对的建议与临时来源号。
        return json.dumps(
            {
                "question": result["question"],
                "items": [
                    dict(
                        focus=i["focus"], advice=i["advice"], refs=[e["ref"] for e in i["evidence"]]
                    )
                    for i in result["items"]
                ],
            },
            ensure_ascii=False,
        )

    team = {"prepare": Specialist("备面", "只根据本场材料建议准备重点", session, brief)}
    if hits is None:
        return team
    team["memory"] = memory_advisor(goal, hits, prior=prior)

    def informed(inputs: dict[str, str]) -> Request:
        selection = json.loads(inputs["memory"])
        data = session.payload
        # 不转交待核实的归纳和尾问。历史只影响准备方法，不能代替岗位或本场材料。
        for row in [*selection["main"], selection["guide"]]:
            if not row:
                continue
            kind = row["kind"] if row["kind"] in {"method", "difficulty"} else "practice"
            ref = f"history_{row['kind']}_{row['ref']}"
            data["sources"].append(dict(ref=ref, kind=kind, text=row["text"]))
        return build("session_prep", data)

    team["prepare_with_history"] = Specialist(
        "备面",
        "结合已选历史原话与本场材料提出针对性的准备建议，与 prepare 二选一",
        informed,
        brief,
        requires=("memory",),
    )
    return team
