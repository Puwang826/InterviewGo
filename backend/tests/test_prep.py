"""在独立 SQLite 工作区贯通备面，拦截真实发送边界核对授权与跨次记录。"""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import URL, create_engine

from tests.test_d5_restore import MIGRATIONS, _check_schema
from tests.test_d6_workspace import pair
from tests.test_models import SETTINGS, open_client
from tools.d7 import ADDRESS, BLOCKER, CORRECTION, PROJECT, QUERY, REFUND, SUPPLEMENT, mock_result

PREP = "/api/v1/prep"
CONFIG = {"provider": "custom", "model": "d7", "base_url": ADDRESS, "revision": 0}
FOLLOW = dict(style="followup", use_memory=True)


class Capture:
    def __init__(self):
        self.sent = []
        self.response = mock_result

    def __call__(self, request):
        assert str(request.url) == ADDRESS + "/chat/completions"
        assert "authorization" not in request.headers
        body = json.loads(request.content)
        assert body["max_tokens"] == 4096
        payload = json.loads(body["messages"][-1]["content"])
        self.sent.append(payload)
        fields = self.response(payload)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(fields)}}]})


def create_body(**extras):
    return (
        dict(operation_id=str(uuid4()), name="售后", project=PROJECT, supplement=SUPPLEMENT)
        | extras
    )


def endpoint(p, part=""):
    return PREP + "/" + p["id"] + part


def post(client, url, body, status=200):
    response = client.post(url, json=body)
    assert response.status_code == status, response.text
    return response.json()


def setup(client, **extras):
    response = client.put(SETTINGS, json=CONFIG)
    assert response.is_success, response.text
    return post(client, PREP, create_body(**extras))


def edit(client, p, op, question_id=None, status=200, **extras):
    cmd = dict(operation_id=str(uuid4()), revision=p["revision"], op=op, question_id=question_id)
    return post(client, endpoint(p, "/edit"), cmd | extras, status)


def preview(client, p, mode, question_id=None, status=200, **extras):
    action = dict(revision=p["revision"], mode="prep_" + mode, question_id=question_id) | extras
    shown = post(client, endpoint(p, "/preview"), action, status)
    if status != 200:
        return
    assert shown["host"] == "127.0.0.1:18317" and shown["model"] == "d7"
    return action | dict(
        request_id=shown.pop("request_id"), token=shown.pop("token"), confirm=True
    ), shown


def task(client, p, mode, question_id=None, **extras):
    data, _ = preview(client, p, mode, question_id, **extras)
    return post(client, endpoint(p, "/run"), data)


def test_selected_resume_then_interview_checklist_and_two_questions_after_restart(tmp_path):
    model = Capture()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        original = "未选的联系方式\n" + PROJECT + "\n未选的二号项目"
        for text in (original, "这是另一个版本"):
            files = c.post(
                "/api/v1/files",
                files={"file": ("resume.md", text.encode())},
                data={"kind": "resume"},
            ).json()["files"]
        first, second = sorted(files, key=lambda f: f["version"])
        assert c.get(PREP + "/resume/" + first["id"]).json()["text"] == original
        post(c, PREP, create_body(resume_id=second["id"]), 422)
        p = post(c, PREP, create_body(resume_id=first["id"], supplement=""))
        assert p["resume_label"].endswith("V1")
        assert not model.sent
        p = task(c, p, "interview")
        assert [s["text"] for s in model.sent[-1]["sources"]] == [PROJECT]
        p = edit(c, p, "supplement", text=SUPPLEMENT)
        p = task(c, p, "checklist")
        assert [s["text"] for s in model.sent[-1]["sources"]] == [PROJECT, SUPPLEMENT]
        assert [q["depth"] for q in p["questions"]] == ["deep", "deep", "explain", "overview"]
        assert [q["text"] for q in p["questions"][:2]] == [QUERY, REFUND]
        assert p["questions"][1]["kind"] == "scenario"
        preview(c, p, "checklist", status=422)
        a, b = [q["id"] for q in p["questions"][:2]]
        p = task(c, p, "discuss", a, style="try", message="查询重试要先看剩余时间")
        p = task(c, p, "discuss", b, style="together", message=BLOCKER)
        qa, qb = p["questions"][:2]
        edit(c, p, "memory", b, turn_id=qb["turns"][1]["id"], status=422)
        edit(c, p, "memory", b, turn_id=qa["turns"][0]["id"], status=422)
        p = edit(c, p, "memory", b, turn_id=qb["turns"][0]["id"])
        data, _ = preview(c, p, "discuss", b, **FOLLOW)
    with open_client(tmp_path, model) as c:
        [home] = c.get(PREP).json()["items"]
        assert (home["count"], home["discussed"], home["organized"]) == (4, 2, 0)
        assert (home["current_id"], home["title"], home["last_turn"]) == (b, REFUND, BLOCKER)
        assert "sources" not in home and not home["has_draft"]
        assert c.get(endpoint(p)).json() == p
        post(c, endpoint(p, "/run"), data, 409)
        assert len(model.sent) == 4
        data, shown = preview(c, p, "discuss", b, **FOLLOW)
        assert len(model.sent) == 4
        p = post(c, endpoint(p, "/run"), data)
        sent = model.sent[-1]
        assert sent == {
            k: v
            for k, v in shown.items()
            if k not in ("model", "host", "characters", "max_tokens", "timeout_seconds")
        }
        assert sent["memory_id"] == p["questions"][1]["memories"][0]["id"]
        assert sent["sources"][-1]["text"] == BLOCKER
        assert "接口也超时" in p["questions"][1]["turns"][-1]["text"]
        p = task(c, p, "answer", b)
        assert c.get(PREP).json()["items"][0]["has_draft"]
        assert not p["questions"][1]["answers"] and p["questions"][1]["draft"]["evidence"]
        preview(c, p, "answer", b, status=422)
        p = edit(c, p, "confirm", b, text="我会先查原单。")
        assert p["questions"][0] == qa
        assert c.get(PREP).json()["items"][0]["saved_answer"] == "我会先查原单。"
        assert len(model.sent) == 6
        p = task(c, p, "answer", b)
        p = edit(c, p, "confirm", b, text="核对成功回执。")
        p = task(c, p, "answer", b)
        p = edit(c, p, "discard", b)
    with open_client(tmp_path, model) as c:
        [home] = c.get(PREP).json()["items"]
        assert (home["organized"], home["saved_answer"], home["has_draft"]) == (
            1,
            "核对成功回执。",
            False,
        )
        reread = c.get(endpoint(p)).json()
        assert reread["questions"][0] == qa
        assert [a["text"] for a in reread["questions"][1]["answers"]] == [
            "核对成功回执。",
            "我会先查原单。",
        ]
        assert len(model.sent) == 8


def test_no_history_changed_goal_then_correct_disable_and_protect_source(tmp_path):
    m = Capture()
    with open_client(tmp_path, m) as c:
        p = edit(c, setup(c), "question", text=REFUND)
        q = p["current_id"]
        preview(c, p, "discuss", q, **FOLLOW, status=422)
        p = task(c, p, "discuss", q, style="followup")
        assert "memory_id" not in m.sent[-1]
        p = task(c, p, "discuss", q, style="try", message=BLOCKER)
        turn = p["questions"][0]["turns"][1]
        p = edit(c, p, "memory", q, turn_id=turn["id"])
        p = task(c, p, "discuss", q, **FOLLOW)
        old = m.sent[-1]["memory_id"]
        p = task(c, p, "discuss", q, style="explain", goal="今天只听思路")
        assert m.sent[-1]["goal"] == "今天只听思路"
        assert "memory_id" not in m.sent[-1] and BLOCKER not in str(m.sent[-1])
        p = edit(c, p, "correct", q, memory_id=old, text=CORRECTION)
        p = task(c, p, "discuss", q, use_history=True, **FOLLOW)
        new = m.sent[-1]["memory_id"]
        assert old != new and CORRECTION in str(m.sent[-1])
        assert BLOCKER not in str(m.sent[-1]) and "接口也超时" not in str(m.sent[-1])
        assert "回调" in p["questions"][0]["turns"][-1]["text"]
        assert p["questions"][0]["turns"][1] == turn
        assert p["questions"][0]["turns"][3]["used_memory"] == old
        edit(c, p, "resolve", q, memory_id=old, status=422)
        p = edit(c, p, "resolve", q, memory_id=new)
        preview(c, p, "discuss", q, **FOLLOW, status=422)
        p = task(c, p, "discuss", q, use_history=True, style="followup")
        p = task(c, p, "answer", q)
        for data in m.sent[-2:]:
            assert not any(
                text in str(data)
                for text in (BLOCKER, CORRECTION, "同一笔退款", "第一次退款", "接口也超时")
            )


def test_scope_conflict_replay_and_stale_project(tmp_path):
    m = Capture()
    with open_client(tmp_path, m) as c:
        p = setup(c, jd="指定的要求", experience="指定的面经")
        body = create_body(name="另一个项目")
        other = post(c, PREP, body)
        assert post(c, PREP, body) == other
        post(c, PREP, body | {"name": "改名"}, 409)
        other = edit(c, other, "question", text=REFUND)
        preview(c, p, "discuss", other["current_id"], style="try", status=422)
        edit(c, p, "select", other["current_id"], status=422)
        edit(c, p, "remove", source_id=p["sources"][0]["id"], status=422)
        edit(c, p, "remove", source_id=other["sources"][1]["id"], status=422)
        data, shown = preview(c, p, "interview")
        assert [s["kind"] for s in shown["sources"]] == [
            "project",
            "supplement",
            "jd",
            "experience",
        ]
        p = edit(c, p, "amend", source_id=p["sources"][1]["id"], text="修改后的分工")
        post(c, endpoint(p, "/run"), data, 409)
        _, shown = preview(c, p, "interview")
        assert SUPPLEMENT not in str(shown)
        p = edit(c, p, "remove", source_id=p["sources"][1]["id"])
        a = edit(c, p, "question", text=REFUND)
        b = edit(c, a, "question", text=REFUND)
        data, _ = preview(c, b, "discuss", a["current_id"], style="explain")
        post(c, endpoint(b, "/run"), data | {"question_id": b["current_id"]}, 409)
        data, _ = preview(c, b, "interview")
        post(c, endpoint(b, "/run"), data | {"confirm": False}, 422)
        post(c, endpoint(b, "/run"), data | {"goal": "换个要求"}, 409)
        assert not m.sent
        cmd = dict(
            operation_id=str(uuid4()),
            revision=b["revision"],
            op="select",
            question_id=a["current_id"],
        )
        p = post(c, endpoint(b, "/edit"), cmd)
        assert p == post(c, endpoint(b, "/edit"), cmd)
        assert c.get(PREP, headers=pair(c)).status_code == 403
        data, shown = preview(c, p, "interview")
        assert "修改后的分工" not in str(shown)
        post(c, endpoint(p, "/run"), data)
        post(c, endpoint(p, "/run"), data, 409)
        assert len(m.sent) == 1


@pytest.mark.parametrize("failure", ["malformed", "network"])
def test_invalid_or_lost_completion_preserves_workspace_without_retry(tmp_path, failure):
    m = Capture()

    def fail(payload):
        if failure == "network":
            raise httpx.ReadError("simulated drop")
        return {"reply": "上次你卡在这里。", "used_memory": None}

    m.response = fail
    with open_client(tmp_path, m) as c:
        p = edit(c, setup(c), "question", text=REFUND)
        data, _ = preview(c, p, "discuss", p["current_id"], style="try", message="我先试答。")
        second, _ = preview(c, p, "discuss", p["current_id"], style="try", message="我先试答。")
        post(c, endpoint(p, "/run"), data, 502)
        post(c, endpoint(p, "/run"), data, 409)
        assert "可能已计费" in post(c, endpoint(p, "/run"), second, 409)["detail"]
        assert len(m.sent) == 1
        assert c.get(endpoint(p)).json() == p


def test_busy_project_blocks_second_request_but_other_projects_are_writable(tmp_path):
    m = Capture()
    started = Event()
    release = Event()

    def wait(payload):
        started.set()
        assert release.wait(8)
        return mock_result(payload)

    m.response = wait

    async def handle(request):
        return await asyncio.to_thread(m, request)

    with open_client(tmp_path, handle) as c, ThreadPoolExecutor(max_workers=1) as pool:
        p = setup(c)
        other = post(c, PREP, create_body())
        data, _ = preview(c, p, "interview")
        duplicate, _ = preview(c, p, "interview")
        pending = pool.submit(post, c, endpoint(p, "/run"), data)
        try:
            assert started.wait(5)
            post(c, endpoint(p, "/run"), duplicate, 409)
            edit(c, p, "question", text=QUERY, status=409)
            assert edit(c, other, "question", text=QUERY)["current_id"]
        finally:
            release.set()
        assert pending.result()["interview"]
        assert len(m.sent) == 1


def test_removing_supplement_excludes_derived_interview_and_downstream_replies(tmp_path):
    m = Capture()
    with open_client(tmp_path, m) as c:
        p = setup(c)
        m.response = lambda _: {"reply": "旧补充的复述"}
        p = task(c, p, "interview")
        p = edit(c, p, "question", text=REFUND)
        q = p["current_id"]
        m.response = lambda _: {"reply": "退款是由本人负责的", "used_memory": None}
        p = task(c, p, "discuss", q, style="try", message="我负责退款")
        p = task(c, p, "discuss", q, style="together", use_history=True, message="下一步呢")
        assert "退款是由本人" in str(m.sent[-1])
        p = edit(c, p, "memory", q, turn_id=p["questions"][0]["turns"][0]["id"])
        p = edit(
            c, p, "correct", q, memory_id=p["questions"][0]["memories"][0]["id"], text="只是练习"
        )
        _, brief = preview(c, p, "answer", q)
        assert [s["text"] for s in brief["sources"]] == [PROJECT, SUPPLEMENT, "下一步呢"]
        _, brief = preview(c, p, "discuss", q, style="try", use_history=True)
        assert "退款是由本人" not in str(brief)
        p = edit(c, p, "remove", source_id=p["sources"][1]["id"])
        _, brief = preview(c, p, "interview")
        assert [s["text"] for s in brief["sources"]] == [PROJECT]
        assert p["interview"][0]["text"] == "旧补充的复述"
        assert len(p["questions"][0]["turns"]) == 4


def test_filtered_last_exchange_can_still_draft_from_materials_without_new_discussion(tmp_path):
    m = Capture()
    with open_client(tmp_path, m) as c:
        p = edit(c, setup(c), "question", text=REFUND)
        q = p["current_id"]
        p = task(c, p, "discuss", q, style="try", message=BLOCKER)
        p = edit(c, p, "memory", q, turn_id=p["questions"][0]["turns"][0]["id"])
        p = edit(c, p, "resolve", q, memory_id=p["questions"][0]["memories"][0]["id"])
        p = task(c, p, "answer", q)
        assert p["questions"][0]["draft"]
        assert len(m.sent) == 2 and [s["text"] for s in m.sent[-1]["sources"]] == [
            PROJECT,
            SUPPLEMENT,
        ]


def test_long_discussion_requires_a_new_preview_before_narrower_draft(tmp_path):
    import app.prep

    m = Capture()
    with open_client(tmp_path, m) as c, pytest.MonkeyPatch.context() as patch:
        p = edit(c, setup(c), "question", text=REFUND)
        q = p["current_id"]
        p = task(c, p, "discuss", q, style="try", message="示例" * 1450)
        patch.setattr(app.prep, "MAX_CHARACTERS", 2400)
        over, shown = preview(c, p, "answer", q)
        assert shown["over_limit"]
        post(c, endpoint(p, "/run"), over, 409)
        data, shown = preview(c, p, "answer", q, materials_only=True)
        assert "over_limit" not in shown
        post(c, endpoint(p, "/run"), data | {"materials_only": False}, 409)
        assert len(m.sent) == 1
        p = task(c, p, "answer", q, materials_only=True)
        assert p["questions"][0]["draft"]
        assert [s["kind"] for s in m.sent[-1]["sources"]] == ["project", "supplement"]
        assert len(m.sent) == 2


@pytest.mark.parametrize("version", ["0008_library_scope", "0009_project_prep"])
def test_upgrade_from_existing_library_preserves_identity_and_project_sources(tmp_path, version):
    db_path = tmp_path / "workspace" / "app.sqlite"
    db_path.parent.mkdir(parents=True)
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS).replace("%", "%%"))
    engine = create_engine(URL.create("sqlite", database=str(db_path)))
    try:
        with engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, version)
            identity = conn.exec_driver_sql("SELECT id FROM library_scope").scalar_one()
            if version == "0009_project_prep":
                conn.exec_driver_sql(
                    "INSERT INTO prep_project (id,name,sources,revision,created_at,updated_at) "
                    "VALUES ('old','售后',?,1,'2026-01-01','2026-01-01')",
                    (json.dumps([dict(id="item", kind="project", text=PROJECT)]),),
                )
                conn.exec_driver_sql(
                    "INSERT INTO prep_turn (id,project_id,role,style,text,ordinal,created_at) "
                    "VALUES ('old-turn','old','assistant','','历史回复',0,'2026-01-01')"
                )
    finally:
        engine.dispose()
    m = Capture()
    with open_client(tmp_path, m) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        assert c.get("/api/v1/library").json()["scope"] == identity
        if version == "0008_library_scope":
            assert c.get(PREP).json()["items"] == []
        else:
            p = c.get(PREP + "/old").json()
            assert p["interview"][0]["text"] == "历史回复"
            _, data = preview(c, p, "interview")
            assert [s["text"] for s in data["sources"]] == [PROJECT]
        assert not m.sent
    _check_schema(tmp_path)
