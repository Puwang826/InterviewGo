"""AG02 经真实应用路由和临时 SQLite 核对一次授权、按来源复核和本人选择。"""

from copy import deepcopy
from dataclasses import replace
from uuid import uuid4

from tests.test_daily_memory import recall
from tests.test_experience import Model
from tests.test_models import INTAKE, SETTINGS, open_client
from tests.test_prep import CONFIG, post

TASKS = "/api/v1/tasks"
JOBS = "/api/v1/jobs"
RECORD = INTAKE + "/record"
SEGMENT = "我负责街区展览的导览设计"
QUESTION = "这次优先准备哪类岗位？"
GOAL = "我想做展览策划"


def seed(c):
    assert c.put(SETTINGS, json=CONFIG).is_success
    post(c, JOBS, dict(operation_id=str(uuid4()), company="青屿", title="展览策划"))
    resume = "未选择的联系方式\n" + SEGMENT + "\n未选择的经历"
    assert c.post(
        "/api/v1/files",
        files={"file": ("本机原件.md", resume.encode())},
        data={"kind": "resume"},
    ).is_success
    items = c.get(INTAKE + "/catalog").json()["items"]
    assert {item["type"] for item in items} == {"job", "resume"}
    materials = []
    for item in items:
        assert item["available"] and "text" not in item
        original = c.get(INTAKE + "/source/" + item["id"]).json()
        text = original["text"]
        if item["type"] == "resume":
            assert text == resume
            text = SEGMENT
        materials.append(dict(id=item["id"], revision=item["revision"], text=text))
    return dict(mode="assessment", payload=dict(revision=0, materials=materials, replies=[]))


def grant(c, task):
    preview = post(c, TASKS + "/preview", task)
    assert preview["max_calls"] == 1
    payload = preview["payload"]
    assert all(m["id"] not in str(payload) for m in task["payload"]["materials"])
    assert "未选择" not in str(payload) and "本机原件" not in str(payload)
    return dict(task, token=preview["token"], request_id=preview["request_id"], confirm=True)


def assessment(payload):
    sources = {s["kind"]: s for s in payload["sources"]}
    assert sources["resume"]["text"] == SEGMENT
    findings, memories = [], []

    def known(area, source, quote, text):
        evidence = [dict(ref=sources[source]["ref"], quote=quote)]
        findings.append(dict(area=area, status="known", text=text, evidence=evidence))
        if area != "coverage":
            memories.append(dict(kind=area, text=text, evidence=evidence))

    known("progress", "jobs", "已投", "已投青屿的展览策划")
    known("experience", "resume", SEGMENT, "负责街区展览的导览设计")
    known("coverage", "resume", "导览设计", "简历有导览设计案例")
    if "answer" in sources:
        assert QUESTION in payload["asked"]
        known("goal", "answer", GOAL, "希望做展览策划")
    else:
        findings.append(dict(area="goal", status="unknown", text="待确认求职意向"))
    findings.append(dict(area="performance", status="unknown", text="还没有实际表现依据"))
    priority = dict(
        text="准备导览案例", reason="有本人负责的实例", evidence=findings[1]["evidence"]
    )
    return dict(findings=findings, priority=priority, question=QUESTION, memories=memories)


def save_body(reply):
    selected = [
        dict(index=i, text=m["text"]) for i, m in enumerate(reply["result"]["memories"][:2])
    ]
    return dict(
        revision=0, assessment=reply["result"], request_id=reply["request_id"], selected=selected
    )


def rename_job(c, task):
    job = next(x for x in task["payload"]["materials"] if x["id"].startswith("job:"))
    assert c.patch(
        JOBS + "/" + job["id"].split(":", 1)[1],
        json=dict(revision=int(job["revision"]), title="策展执行"),
    ).is_success


def test_review_only_selected_claims_survive_reopen_edit_source_change_and_delete(tmp_path):
    model = Model(assessment, assessment)
    with open_client(tmp_path, model) as c:
        task = seed(c)
        previewed = grant(c, task)
        assert not model.sent
        first = post(c, TASKS + "/run", previewed)["result"]
        assert first["question"] == QUESTION and len(first["findings"]) == 5
        assert first["priority"]["evidence"][0]["label"]
        task["payload"]["replies"] = [dict(question=QUESTION, text=GOAL, correction=False)]
        second = post(c, TASKS + "/run", grant(c, task))
        assert second["result"]["question"] is None
        assert len(second["result"]["memories"]) == 3
        assert c.get(RECORD).json()["assessment"] is None
        assert not recall(c, "*")["sources"]
        body = save_body(second)
        assert c.put(RECORD, json=body).is_success
        assert c.put(RECORD, json=body).status_code == 409
    with open_client(tmp_path, model) as c:
        saved = c.get(RECORD).json()
        assert [m["text"] for m in saved["assessment"]["memories"]] == [
            s["text"] for s in body["selected"]
        ]
        assert {m["text"] for m in recall(c, "*")["sources"]} == {
            s["text"] for s in body["selected"]
        }
        edited = "我负责街区展览的中文导览"
        patch = dict(revision=saved["revision"], changes=[dict(index=1, text=edited)])
        assert c.patch(RECORD, json=patch).is_success
        assert c.patch(RECORD, json=patch).status_code == 409
        assert {m["text"] for m in recall(c, "*")["sources"]} == {
            body["selected"][0]["text"],
            edited,
        }
        rename_job(c, task)
        current = c.get(RECORD).json()
        progress, role = current["assessment"]["memories"]
        assert progress["stale"] and progress["evidence"][0]["stale"]
        assert role["text"] == edited and role["edited"] and not role.get("stale")
        assert [m["text"] for m in recall(c, "*")["sources"]] == [edited]
        assert c.request("DELETE", RECORD, json=dict(revision=saved["revision"])).status_code == 409
        assert c.request("DELETE", RECORD, json=dict(revision=current["revision"])).is_success
        assert c.get(RECORD).json()["assessment"] is None
        assert c.put(RECORD, json=body).status_code == 409
        assert not recall(c, "*")["sources"]
        assert len(model.sent) == 2


def test_reject_unread_text_expired_or_reused_grant_and_altered_assessment(tmp_path):
    model = Model(assessment)
    with open_client(tmp_path, model) as c:
        task = seed(c)
        for index in range(len(task["payload"]["materials"])):
            forged = deepcopy(task)
            forged["payload"]["materials"][index]["text"] += "编造"
            assert c.post(TASKS + "/preview", json=forged).status_code in (409, 422)
        expired = grant(c, task)
        grants = c.app.state.semantic_grants
        grants[expired["token"]] = replace(grants[expired["token"]], expires=0)
        post(c, TASKS + "/run", expired, 409)
        denied = grant(c, task)
        post(c, TASKS + "/run", dict(denied, confirm=False), 409)
        assert not model.sent
        ready = grant(c, task)
        body = save_body(post(c, TASKS + "/run", ready))
        post(c, TASKS + "/run", ready, 409)
        forged = deepcopy(body)
        forged["assessment"]["findings"][0]["text"] = "已经拿到录用通知"
        assert c.put(RECORD, json=forged).status_code in (409, 422)
        assert c.get(RECORD).json()["assessment"] is None
        other = grant(c, task)
        rename_job(c, task)
        post(c, TASKS + "/run", other, 409)
        assert c.put(RECORD, json=body).status_code == 409
        assert c.get(RECORD).json()["assessment"] is None and len(model.sent) == 1


def test_keep_independent_findings_when_one_shared_quote_is_invented(tmp_path):
    invented = "我独立负责全城布展"

    def partial(data):
        result = assessment(data)
        # 推荐、经历和对应的记忆引用同一句。进度和覆盖分别有独立依据。
        result["priority"]["evidence"][0]["quote"] = invented
        result["reply"] = invented
        return result

    model = Model(partial)
    with open_client(tmp_path, model) as c:
        task = seed(c)
        task["payload"]["mode"] = "quick"  # R54 对话路径才会回显可用的 reply。
        approved = grant(c, task)
        reply = post(c, TASKS + "/run", approved)
        post(c, TASKS + "/run", approved, 409)
        assert len(model.sent) == 1
        result = reply["result"]
        assert invented not in str(result) and not result.get("reply")
        assert result["question"] == QUESTION
        findings = {f["area"]: f for f in result["findings"]}
        assert set(findings) == {"progress", "experience", "coverage", "goal", "performance"}
        for area, quote in (("progress", "已投"), ("coverage", "导览设计")):
            finding = findings[area]
            assert finding["status"] == "known"
            assert finding["evidence"][0]["quote"] == quote
            assert finding["evidence"][0]["label"]
        assert findings["experience"]["status"] == "unknown"
        assert not findings["experience"]["evidence"]
        assert result["priority"]["evidence"] == []
        assert result["priority"]["text"] != "准备导览案例"
        assert [m["kind"] for m in result["memories"]] == ["progress"]
        assert not recall(c, "*")["sources"]
        c.put(RECORD, json=save_body(reply)).raise_for_status()
        assert invented not in c.get(RECORD).text
        assert [s["text"] for s in recall(c, "*")["sources"]] == [findings["progress"]["text"]]


def test_reject_assessment_without_any_verified_evidence(tmp_path):
    def unsupported(data):
        result = assessment(data)
        for item in [*result["findings"], result["priority"], *result["memories"]]:
            for evidence in item.get("evidence", []):
                evidence["quote"] = "我独立负责全城布展"
        return result

    model = Model(unsupported)
    with open_client(tmp_path, model) as c:
        task = seed(c)
        approved = grant(c, task)
        post(c, TASKS + "/run", approved, 502)
        post(c, TASKS + "/run", approved, 409)
        receipt = c.get(TASKS + "/receipt/" + approved["request_id"]).raise_for_status().json()
        assert receipt["state"] == "not_applied"
        assert (receipt["input_tokens"], receipt["output_tokens"]) == (71, 19)
        assert c.get(RECORD).json()["assessment"] is None and len(model.sent) == 1
