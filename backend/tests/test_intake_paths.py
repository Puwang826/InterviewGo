"""AG02 · 同份原件多段取材与按已答问题数收口。只使用临时库及进程内模型替身。"""

from copy import deepcopy

import pytest

from tests.test_experience import Model
from tests.test_intake_review import (
    GOAL,
    QUESTION,
    RECORD,
    SEGMENT,
    TASKS,
    assessment,
    grant,
    save_body,
    seed,
)
from tests.test_models import INTAKE, SETTINGS, open_client
from tests.test_prep import CONFIG, post


def test_same_file_distinct_excerpts_bind_exact_locations_and_permission(tmp_path):
    first = "春展由我负责导览设计"
    original = f"🪧 未选择的联系方式\n{first}\n{SEGMENT}\n未选择的内容\n{SEGMENT}"
    quote = "导览设计"

    def evaluate(payload):
        sources = payload["sources"]
        assert [(s["ref"], s["text"]) for s in sources] == [("s1", first), ("s2", SEGMENT)]
        assert "未选择" not in str(payload) and "本机原件" not in str(payload)
        findings = [
            dict(area=area, status="unknown", text="本次无法核实")
            for area in ("goal", "progress", "performance")
        ]
        for area, ref in [("experience", "s1"), ("coverage", "s2")]:
            findings.append(
                dict(
                    area=area,
                    status="known",
                    text="简历中有导览设计案例",
                    evidence=[dict(ref=ref, quote=quote)],
                    reuse=area == "experience",
                )
            )
        priority = dict(text="准备导览案例", reason="有职责描述", evidence=findings[-1]["evidence"])
        return dict(findings=findings, priority=priority, question=None)

    model = Model(evaluate)
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        assert c.post(
            "/api/v1/files",
            files={"file": ("本机原件.md", original.encode())},
            data={"kind": "resume"},
        ).is_success
        (item,) = c.get(INTAKE + "/catalog").json()["items"]
        assert c.get(INTAKE + "/source/" + item["id"]).json()["text"] == original
        key = dict(id=item["id"], revision=item["revision"])
        one = dict(key, text=first)  # 唯一片段无需另给偏移。
        start = original.rindex(SEGMENT)
        two = dict(key, text=SEGMENT, start=start, end=start + len(SEGMENT), reason="本机推荐")
        task = dict(mode="assessment", payload=dict(revision=0, mode="quick", materials=[one, two]))
        for invalid in [
            [dict(key, text=SEGMENT)],
            [dict(two, start=start - 1, end=two["end"] - 1)],
            [two, dict(key, text=quote, start=original.rindex(quote), end=len(original))],
        ]:
            bad = dict(task, payload=dict(task["payload"], materials=invalid))
            assert c.post(TASKS + "/preview", json=bad).status_code in (409, 422)

        # 即使逐字内容相同，授权后改成另一处出处也要重新预览。
        altered = deepcopy(grant(c, task))
        earlier = original.index(SEGMENT)
        altered["payload"]["materials"][1].update(start=earlier, end=earlier + len(SEGMENT))
        post(c, TASKS + "/run", altered, 409)
        assert not model.sent
        reply = post(c, TASKS + "/run", grant(c, task))
        assert len(model.sent) == 1 and reply["result"]["question"] is None
        assert c.put(RECORD, json=save_body(reply)).is_success
        saved = c.get(RECORD).json()["assessment"]
        assert len(saved["memories"]) == 1
        locations = {"s1": original.index(quote), "s2": original.rindex(quote)}
        for field in [*saved["findings"], saved["priority"], *saved["memories"]]:
            for evidence in field["evidence"]:
                pos = locations[evidence["ref"]]
                assert (evidence["start"], evidence["end"]) == (pos, pos + len(quote))
                assert original[pos : evidence["end"]] == evidence["quote"] == quote
                assert evidence["source_id"] == key["id"] and evidence["label"]
                assert evidence["revision"] == key["revision"]


@pytest.mark.parametrize(("mode", "target", "limit"), [("quick", 3, 5), ("deep", 6, 10)])
def test_only_answered_questions_count_and_last_answer_is_used(tmp_path, mode, target, limit):
    next_question = "最近一次实际面试中，你怎样解释设计取舍？"

    def evaluate(payload):
        return dict(assessment(payload), question=next_question)

    model = Model(assessment, evaluate, evaluate, evaluate)
    with open_client(tmp_path, model) as c:
        task = seed(c)
        payload = task["payload"]
        payload["mode"] = mode
        first = post(c, TASKS + "/run", grant(c, task))["result"]
        assert first["question"] == QUESTION and not model.sent[0]["asked"]
        for count, finish in [(1, True), (target, False), (limit, False)]:
            # 主动补充不计轮次，回答了相同问题也不去重少计。
            replies = [dict(question="", text="我在考虑转行", correction=False)]
            replies.extend(
                dict(question=QUESTION, text=GOAL if i == count else "还不确定", correction=False)
                for i in range(1, count + 1)
            )
            payload.update(replies=replies, finish=finish)
            result = post(c, TASKS + "/run", grant(c, task))["result"]
            body = model.sent[-1]
            assert body["depth"] == mode and body["asked"] == [QUESTION] * count
            if finish:
                assert body["finish"]
            answers = [src for src in body["sources"] if src["kind"] == "answer"]
            assert not answers[0].get("question") and answers[-1]["text"] == GOAL
            assert [a["question"] for a in answers[1:]] == body["asked"]
            goal = next(f for f in result["findings"] if f["area"] == "goal")
            (evidence,) = goal["evidence"]
            assert evidence["ref"] == answers[-1]["ref"] and evidence["quote"] == GOAL
            assert "source_id" not in evidence
            assert result["question"] == (None if finish or count == limit else next_question)
        payload["replies"].append(dict(question=next_question, text="没有试过", correction=False))
        assert c.post(TASKS + "/preview", json=task).status_code == 422
        assert len(model.sent) == 4 and c.get(RECORD).json()["assessment"] is None
