"""AG02 本人确认与记忆查阅分开授权。复用隔离的评估和书桌模型替身。"""

import json

from tests.test_daily_memory import status
from tests.test_desk_assistant import decide
from tests.test_desk_autonomy import ACCESS, grant, preview, read
from tests.test_experience import Model
from tests.test_intake_review import (
    GOAL,
    QUESTION,
    RECORD,
    TASKS,
    assessment,
    rename_job,
    seed,
)
from tests.test_intake_review import grant as review_grant
from tests.test_models import open_client
from tests.test_prep import post

PREFERENCE = "只考虑本地岗位"
PLAN = "下周计划整理作品集"
MESSAGE = "按我之前确认的目标和计划，接下来该做什么？"


def review(payload):
    result = assessment(payload)
    answer = next(s for s in payload["sources"] if s["kind"] == "answer")
    for kind, text in (("preference", PREFERENCE), ("plan", PLAN)):
        evidence = [dict(ref=answer["ref"], quote=text)]
        result["findings"].append(dict(area=kind, status="known", text=text, evidence=evidence))
        result["memories"].append(dict(kind=kind, text=text, evidence=evidence))
    result["question"] = None
    return result


def recall(c, model, access, expected):
    decision = decide(c, preview(c, access, MESSAGE))
    assert decision["refs"] == ["memory"]
    assert decision["usage"] == dict(calls=2, read=["memory"])
    first, second = model.sent[-2:]
    assert not first.get("history") and "results" not in first
    data = json.loads(second["results"]["memory"])
    assert not data["prior"]
    rows = data["sources"]
    assert {r["intake_kind"]: r["text"] for r in rows} == expected
    assert all(
        r["use"] == r["kind"] == ("personal" if r["intake_kind"] == "progress" else "preference")
        for r in rows
    )
    assert [r["ref"] for r in rows] == [f"m{i + 1}" for i in range(len(expected))]
    assert all("intake-" not in str(p) and "source_id" not in str(p) for p in (first, second))
    state = status(c)
    assert not state["enabled"] and not state["sources"] and state["used"] == 0


def test_reopen_recall_only_selected_current_intake_without_history_or_collection(tmp_path):
    answer = dict(action="answer", reply="下周可先整理面向本地策展岗位的作品集。", refs=["memory"])
    model = Model(review, read(memory="*"), answer, read(memory="*"), answer)
    with open_client(tmp_path, model) as c:
        task = seed(c)
        access = grant(c, "memory")
        reply = dict(question=QUESTION, text=f"{GOAL}，{PREFERENCE}，{PLAN}。", correction=False)
        task["payload"].update(mode="quick", replies=[reply])
        delivered = post(c, TASKS + "/run", review_grant(c, task))
        result = delivered["result"]
        expected = {m["kind"]: m["text"] for m in result["memories"] if m["kind"] != "experience"}
        assert set(expected) == {"goal", "preference", "plan", "progress"}
        selected = [
            dict(index=i, text=m["text"])
            for i, m in enumerate(result["memories"])
            if m["kind"] in expected
        ]
        body = dict(
            revision=0, assessment=result, request_id=delivered["request_id"], selected=selected
        )
        c.put(RECORD, json=body).raise_for_status()
        assert c.get(ACCESS).json() == access and len(model.sent) == 1

    with open_client(tmp_path, model) as c:
        assert c.get(ACCESS).json() == access and not access["use_pending"]
        recall(c, model, access, expected)
        pending = preview(c, access, MESSAGE)
        off = post(c, ACCESS, dict(enabled=False, revision=access["revision"]))
        decide(c, pending, 409)
        assert len(model.sent) == 3
        rename_job(c, task)
        del expected["progress"]
        updated = post(
            c,
            ACCESS,
            dict(
                enabled=True,
                tools=["memory"],
                use_pending=True,
                confirm=True,
                revision=off["revision"],
                model_revision=off["model_revision"],
            ),
        )
        recall(c, model, updated, expected)
        assert len(model.sent) == 5
        for item in task["payload"]["materials"]:
            assert item["id"] not in str(model.sent[1:])
