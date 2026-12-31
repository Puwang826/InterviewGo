"""v1 工作台 → 全量业务候选 → 受控 Agent → 本机只读结果。全部使用隔离临时库。"""

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from threading import Event
from uuid import uuid4

import httpx
import pytest

from app.workspace import WorkspaceConflict
from tests.assistant_cases import CONTINUE, RESUME
from tests.test_d6_workspace import pair
from tests.test_models import FORM, SETTINGS, WORK, open_client
from tests.test_prep import CONFIG, PREP, create_body, edit, endpoint, post

BASE = "/api/v1/assistant/"
PIPE = "/api/v1/pipeline/"
JOBS = "/api/v1/jobs"
ASK = "接着昨天的退款题，再追问我，先别提示。"


class Model:
    def __init__(self):
        self.sent = []
        self.reply = {"reason": "out_of_scope"}
        self.wait = False
        self.started = Event()
        self.finish = Event()

    async def __call__(self, request):
        assert str(request.url) == CONFIG["base_url"] + "/chat/completions"
        body = json.loads(request.content)
        assert body["max_tokens"] == 1024
        instruction, message = body["messages"]
        assert instruction["role"] == "system" and message["role"] == "user"
        payload = json.loads(message["content"])
        assert set(payload) == {"entry", "message", "focus", "candidates"}
        assert payload["focus"] is None
        for candidate in payload["candidates"]:
            assert set(candidate) == {"ref", "label", "action"}
        self.sent.append(payload)
        if self.wait:
            self.started.set()
            assert await asyncio.to_thread(self.finish.wait, 10)
        if self.reply is None:
            raise httpx.ReadTimeout("合成丢回执")
        content = json.dumps(self.reply)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def prepare(c, message=RESUME.message, **extra):
    return post(c, BASE + "preview", dict(message=message, **extra))


def decide(c, view, status=200, consent=True):
    params = dict(request_id=view["request_id"], consent=consent)
    return post(c, BASE + "decide", params, status)


def choose(c, view, option, status=200):
    params = dict(request_id=view["request_id"], ref=option["ref"])
    return post(c, BASE + "select", params, status)


def pick(model, *options):
    model.reply = dict(action=options[0]["action"], refs=[item["ref"] for item in options])


def job(c, company="星舟科技", applied_on=None, *, resume=None):
    save = dict(
        operation_id=str(uuid4()),
        company=company,
        title="后端开发",
        url=f"https://example.org/secret/{uuid4().hex}",
    )
    result = post(c, PIPE + "save", save)
    if "choices" in result:
        known = [dict(id=i["id"], revision=i["revision"]) for i in result["choices"]]
        result = post(c, PIPE + "save", save | dict(decision="new", candidates=known))
    saved = result["item"]
    params = dict(
        operation_id=str(uuid4()),
        revision=saved["revision"],
        action="submit",
        applied_on=applied_on,
        resume_id=resume,
    )
    return post(c, PIPE + saved["id"], params)["item"]


def seed_turns(tmp_path, project, questions):
    # 同一题多次发言、今天也聊过。日期按本地日历构造后转回应用保存格式。
    with closing(sqlite3.connect(tmp_path / "workspace/app.sqlite")) as connection:
        for ordinal, (question, offset, minute) in enumerate(questions):
            stamp = datetime.combine(date.today() + timedelta(days=offset), time(0, minute))
            connection.execute(
                "INSERT INTO prep_turn (id,project_id,question_id,role,style,text,ordinal,"
                "created_at,source_ids) VALUES (?,?,?,'user','try','私人原话',?,?,'[]')",
                (uuid4().hex, project["id"], question, ordinal, stamp.astimezone(UTC).isoformat()),
            )
        connection.commit()


def test_latest_unknown_not_earlier_version_or_library_latest(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        for text in (b"V1", b"V2", b"V3"):
            files = c.post(
                "/api/v1/files",
                files={"file": ("private.md", text)},
                data={"kind": "resume"},
            ).json()["files"]
        second = next(f for f in files if f["version"] == 2)
        latest = job(c, applied_on="2026-12-10")
        old = job(c, applied_on="2026-12-01", resume=second["id"])
        for n in range(9):
            job(c, f"其他公司 {n}", "2026-11-15")
        post(c, PIPE + "save", dict(operation_id=str(uuid4()), company="未投", title="前端"))
        before = c.get(WORK).json()
        assert latest["id"] not in {i["id"] for i in c.get(WORK + "/recent").json()["items"]}
        view = prepare(c, entry="jobs", scope="lookup_resume")
        assert view["can_send"] and len(view["candidates"]) == 11
        first, earlier = view["candidates"][:2]
        assert "2026-12-10" in first["label"] and latest["url"] in first["detail"]
        assert "2026-12-01" in earlier["label"] and not model.sent
        pick(model, first)
        result = decide(c, view)
        assert result["job_id"] == latest["id"] and result["resume"] is None
        assert result["applied_on"] == "2026-12-10" and result["revision"] == latest["revision"]
        [payload] = model.sent
        assert payload["entry"] == "jobs" and payload["message"] == RESUME.message
        serialized = json.dumps(payload, ensure_ascii=False)
        for value in ("https:", "private.md", old["id"], view["request_id"], "未投"):
            assert value not in serialized
        decide(c, view, 409)
        direct = prepare(c)
        found = choose(c, direct, direct["candidates"][1])
        assert found["resume"] == dict(id=second["id"], version=2, name="private.md")
        assert found["job_id"] == old["id"]
        assert c.get(WORK).json() == before and len(model.sent) == 1


@pytest.mark.parametrize("earlier_date", ["2026-11-03", None])
def test_same_day_or_unknown_requires_click_and_rechecks_authorized_options(tmp_path, earlier_date):
    model = Model()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        job(c, applied_on="2026-11-03")
        job(c, applied_on=earlier_date)
        job(c, "别家")
        view = prepare(c)
        matches = [r for r in view["candidates"] if "星舟" in r["label"]]
        pick(model, matches[0])
        ask = decide(c, view)
        assert ask["kind"] == "clarify" and ask["candidates"] == matches
        assert len({r["detail"] for r in matches}) == 2
        decide(c, view, 409)
        assert choose(c, ask, matches[-1])["kind"] == "select" and len(model.sent) == 1
        view = prepare(c)
        matches = [r for r in view["candidates"] if "星舟" in r["label"]]
        pick(model, *matches)
        ask = decide(c, view)
        choose(c, ask, next(r for r in view["candidates"] if "别家" in r["label"]), 409)
        assert len(model.sent) == 2


def test_actual_discussion_days_outside_home_no_side_effects_and_restart(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        p = post(c, PREP, create_body(name="智能客服"))
        p = edit(c, p, "question", text="退款请求超时能否重试")
        refund = p["current_id"]
        turns = [(refund, -1, 5), (refund, -1, 50), (refund, 0, 1)]
        for n in range(9):
            p = edit(c, p, "question", text=f"昨天设计的缓存方案 {n}")
            turns.append((p["current_id"], 0, n + 10))
        p = edit(c, p, "question", text="未聊过 https://example.org/secret")
        seed_turns(tmp_path, p, turns)
        before = c.get(endpoint(p)).json()
        assert not before["questions"][0]["memories"]
        assert refund not in {i.get("question_id") for i in c.get(WORK + "/recent").json()["items"]}
        view = prepare(c, ASK, scope="resume_question")
        [item] = [r for r in view["candidates"] if "退款" in r["label"]]
        assert item["label"].count("昨天") == 1 and item["label"].count("今天") == 1
        assert (date.today() - timedelta(days=1)).isoformat() in item["label"]
        pick(model, item)
        result = decide(c, view)
        assert result["message"] == ASK and result["project_id"] == p["id"]
        assert result["question_id"] == refund and result["revision"] == p["revision"]
        assert c.get(endpoint(p)).json() == before
        text = json.dumps(model.sent, ensure_ascii=False)
        for value in ("私人原话", "https:", refund, p["id"], "项目创建于"):
            assert value not in text
        stale = prepare(c, ASK)
    with open_client(tmp_path, model) as c:
        decide(c, stale, 409)
        view = prepare(c, ASK)
        assert "再次确认" in view["notice"]
        [target] = [r for r in view["candidates"] if "退款" in r["label"]]
        assert choose(c, view, target)["question_id"] == refund
        assert len(model.sent) == 1 and c.get(endpoint(p)).json() == before


def test_duplicate_projects_local_detail_and_stale_selection(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        projects = []
        for _ in range(2):
            p = edit(c, post(c, PREP, create_body()), "question", text="退款超时怎么办")
            seed_turns(tmp_path, p, [(p["current_id"], -1, 20)])
            projects.append(p)
        view = prepare(c, CONTINUE.message)
        pick(model, view["candidates"][0])
        ask = decide(c, view)
        first, other = ask["candidates"]
        assert first["label"] == other["label"] and first["detail"] != other["detail"]
        found = choose(c, ask, first)
        assert found["project_id"][:8] in first["detail"]
        view = prepare(c, CONTINUE.message)
        pick(model, *view["candidates"])
        ask = decide(c, view)
        edit(c, projects[0], "question", text="新题")
        choose(c, ask, ask["candidates"][0], 409)
        assert len(model.sent) == 2


def twin(c, tmp_path, original, statements, *, pieces=()):
    """同一时刻创建，同名项目同题号。仅在合成库中设置历史发言时间及已存片段。"""
    body = create_body(name="穗桥屋面巡检", project=original, supplement="不用于区分的私人补充")
    project = edit(c, post(c, PREP, body), "question", text="巡检时怎样确认漏拍？")
    key = project["id"]
    question = project["current_id"]
    with closing(sqlite3.connect(tmp_path / "workspace/app.sqlite")) as db:
        db.execute(
            "UPDATE prep_project SET created_at='2026-12-01T12:30:00+00:00' WHERE id=?", (key,)
        )
        for i, (day, role, text) in enumerate(statements):
            turn = uuid4().hex[:16]
            at = datetime.combine(date.today() + timedelta(days=day), time(0, i))
            stamp = at.astimezone(UTC).isoformat()
            db.execute(
                "INSERT INTO prep_turn (id,project_id,question_id,role,style,text,ordinal,"
                "created_at,source_ids) VALUES (?,?,?,?,'together',?,?,?,'[]')",
                (turn, key, question, role, text, i, stamp),
            )
            for piece in pieces if i == 0 else ():
                start = text.index(piece)
                db.execute(
                    "INSERT INTO prep_fragment (id,turn_id,revision,source_digest,start,end,kind,"
                    "created_at) VALUES (?,?,1,?,?,?,'personal',?)",
                    (
                        uuid4().hex[:16],
                        turn,
                        sha256(text.encode()).hexdigest(),
                        start,
                        start + len(piece),
                        stamp,
                    ),
                )
        db.commit()
    return c.get(endpoint(project)).json()


def test_same_minute_twins_can_be_distinguished_locally_by_yesterdays_words_only(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        original = "使用无人机辅助查验屋面铺设情况。"
        a, b = "我只复核南区的航线照片", "我只负责北区的点位登记"
        south = twin(c, tmp_path, original, [(-1, "user", a), (0, "user", "今天才收到第二批")])
        twin(c, tmp_path, original, [(-1, "user", b), (-1, "assistant", "助手复述")])
        twin(c, tmp_path, original, [(0, "user", "无关记录")])
        message = "昨儿说到照片漏拍那一段，翻出来继续问，先别给答案。"
        view = prepare(c, message, scope="yesterday")
        first, second = view["candidates"]
        assert first["label"] == second["label"]
        assert {v["local_context"] for v in (first, second)} == {
            f"本人发言 · {a}",
            f"本人发言 · {b}",
        }
        chosen = next(row for row in (first, second) if a in row["local_context"])
        pick(model, second)
        ask = decide(c, view)
        assert ask["kind"] == "clarify" and ask["candidates"] == view["candidates"]
        assert choose(c, ask, chosen)["project_id"] == south["id"]
        [sent] = model.sent
        assert sent["candidates"] == [
            {k: v for k, v in row.items() if k in ("ref", "action", "label")}
            for row in (first, second)
        ]
        assert not any(
            s in json.dumps(sent, ensure_ascii=False)
            for s in (a, b, "今天才收到", "助手复述", "无关记录", original, "私人补充")
        )
        all_questions = prepare(c, message, scope="resume_question")["candidates"]
        assert any("今天才收到" in v.get("local_context", "") for v in all_questions)
        assert len(model.sent) == 1


def test_local_excerpt_never_revives_retired_or_deleted_turn_and_rechecks_before_click(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        first, second = "南区我负责", "北区我复核"
        text = first + "，" + second + "，未提取的私人文字"
        p = twin(c, tmp_path, "南侧仓库原文", [(-1, "user", text)], pieces=(first, second))
        twin(c, tmp_path, "北侧仓库原文", [(-1, "user", "现场登记照片")])
        question = p["current_id"]
        a, b = p["questions"][0]["fragments"]
        p = edit(c, p, "fragment", question, memory_id=a["id"], action="disable")
        shown = prepare(c, ASK, scope="yesterday")
        row = next(v for v in shown["candidates"] if p["id"][:8] in v["detail"])
        assert row["local_context"] == "本人发言 · " + second
        assert first not in str(shown) and "未提取" not in str(shown)
        edit(c, p, "fragment", question, memory_id=b["id"], action="delete")
        choose(c, shown, row, 409)
        fresh = prepare(c, ASK, scope="yesterday")
        assert all(s not in str(fresh) for s in (first, second, "未提取", "私人补充"))
        assert "项目原文 · 南侧仓库原文" in str(fresh)
        assert not model.sent


def test_local_excerpt_respects_corrections_and_legacy_unlocated_summaries(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        old = "原先的个人分工"
        p = twin(c, tmp_path, "南侧项目", [(-1, "user", old)], pieces=(old,))
        q = p["questions"][0]
        edit(
            c,
            p,
            "fragment",
            q["id"],
            memory_id=q["fragments"][0]["id"],
            action="correct",
            text="现在的个人分工",
        )
        p = twin(c, tmp_path, "北侧项目", [(-1, "user", "过往旧发言")])
        q = p["questions"][0]
        p = edit(c, p, "memory", q["id"], turn_id=q["turns"][0]["id"], text="旧版手写概括")
        edit(c, p, "resolve", q["id"], memory_id=p["questions"][0]["memories"][0]["id"])
        yesterday = prepare(c, ASK, scope="yesterday")
        current = prepare(c, ASK, scope="resume_question")
        for response in (yesterday, current):
            assert all(s not in str(response) for s in (old, "过往旧发言", "旧版手写概括"))
            assert "项目原文 · 北侧项目" in str(response)
        assert "现在的个人分工" not in str(yesterday)
        assert "项目原文 · 南侧项目" in str(yesterday)
        assert "本人发言 · 现在的个人分工" in str(current)
        assert not model.sent


def test_yesterday_includes_cross_day_once_and_no_other_days_or_apps(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        job(c)
        p = post(c, PREP, create_body())
        for title in ("跨天退款题", "昨晚看过", "仅今天", "仅前天", "未讨论题"):
            p = edit(c, p, "question", text=title)
        a, b, d, e, _ = [q["id"] for q in p["questions"]]
        seed_turns(
            tmp_path, p, [(a, -1, 0), (a, -1, 1), (a, 0, 0), (b, -1, 3), (d, 0, 1), (e, -2, 0)]
        )
        view = prepare(c, ASK, scope="yesterday")
        first, second = view["candidates"]
        assert "跨天退款题" in first["label"] and "昨晚看过" in second["label"]
        pick(model, first)
        assert decide(c, view)["question_id"] == a
        [sent] = model.sent
        assert sent["candidates"] == [
            {k: v for k, v in target.items() if k != "detail"} for target in (first, second)
        ]
        for candidate in sent["candidates"]:
            assert "昨天" in candidate["label"] and "今天" not in candidate["label"]
        all_items = prepare(c, ASK)["candidates"]
        assert len(all_items) == 6
        assert any("尚无讨论" in r["label"] for r in all_items)
        assert len(model.sent) == 1


def test_same_title_same_day_different_projects_even_if_model_omits_second(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        for name, days in [("客服", [-1, 0]), ("支付", [-1]), ("检索", [-2])]:
            p = edit(c, post(c, PREP, create_body(name=name)), "question", text="退款超时处理")
            seed_turns(tmp_path, p, [(p["current_id"], offset, 5) for offset in days])
        for scope in ("all", "yesterday"):
            view = prepare(c, CONTINUE.message, scope=scope)
            chosen = next(row for row in view["candidates"] if "客服" in row["label"])
            pick(model, chosen)
            ask = decide(c, view)
            assert ask["kind"] == "clarify"
            assert len(ask["candidates"]) == 2
            assert {row["label"].split()[0] for row in ask["candidates"]} == {"客服", "支付"}
            assert choose(c, ask, chosen)["kind"] == "select"
        assert len(model.sent) == 2


def test_old_name_two_existing_applications_same_job_and_changed_scope(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        target = job(c, applied_on="2026-12-01")
        body = dict(company="未来科技", revision=target["revision"])
        assert c.patch(JOBS + "/" + target["id"], json=body).is_success
        stale = prepare(c)
        old = stale["candidates"][0]
        assert "星舟科技" in old["label"] and "未来科技" in old["label"]
        with closing(sqlite3.connect(tmp_path / "workspace/app.sqlite")) as conn:
            conn.execute(
                "INSERT INTO application (id,job_id,submitted,applied_on) VALUES (?,?,1,?)",
                (uuid4().hex, target["id"], "2026-12-10"),
            )
            conn.commit()
        decide(c, stale, 409)
        assert not model.sent
        fresh = prepare(c)
        newest, previous = fresh["candidates"]
        assert newest["ref"] != previous["ref"] and newest["detail"] != previous["detail"]
        assert "2026-12-10" in newest["label"] and "2026-12-01" in previous["label"]
        pick(model, newest)
        assert decide(c, fresh)["applied_on"] == "2026-12-10"
        assert len(model.sent) == 1


def test_continuation_bound_to_selected_question_not_authorization(tmp_path, monkeypatch):
    model = Model()
    clock = 10_000
    monkeypatch.setattr("app.desk_assistant.monotonic", lambda: clock)
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        job(c)
        p = edit(c, post(c, PREP, create_body()), "question", text="退款超时")
        p = edit(c, p, "question", text="查询重试")
        q, other = (question["id"] for question in p["questions"])
        sessions = c.app.state.assistant
        read = sessions.continuation
        view = prepare(c, ASK, scope="resume_question")
        key = view["request_id"]
        initial_task = sessions.pending[key].task_id
        with pytest.raises(WorkspaceConflict):
            read(key, p["id"], q)
        first = choose(c, view, view["candidates"][0])
        assert first["request_id"] == key
        assert read(key, p["id"], q) == (initial_task, 0)
        assert not model.sent and key not in sessions.pending
        for project_id, question_id in [(p["id"], other), ("wrong", q)]:
            with pytest.raises(WorkspaceConflict):
                read(key, project_id, question_id)
        post(c, BASE + "cancel", dict(request_id=key))
        with pytest.raises(WorkspaceConflict):
            read(key, p["id"], q)

        job_view = prepare(c, scope="lookup_resume")
        job_result = choose(c, job_view, job_view["candidates"][0])
        with pytest.raises(WorkspaceConflict):
            read(job_result["request_id"], p["id"], q)

        view = prepare(c, ASK, scope="resume_question")
        pick(model, *view["candidates"])
        ask = decide(c, view)
        key = ask["request_id"]
        with pytest.raises(WorkspaceConflict):
            read(key, p["id"], q)
        selected = choose(c, ask, ask["candidates"][1])
        assert selected["question_id"] == other
        task_id, calls = read(key, p["id"], other)
        assert task_id != initial_task and calls == 1
        assert ASK not in repr(sessions._opened)
        clock += 899
        assert read(key, p["id"], other) == (task_id, 1)
        clock += 1
        with pytest.raises(WorkspaceConflict):
            read(key, p["id"], other)

        view = prepare(c, ASK, scope="resume_question")
        key = view["request_id"]
        pick(model, view["candidates"][0])
        result = decide(c, view)
        assert result["kind"] == "select" and result["request_id"] == key
        assert read(key, p["id"], q)[1] == 1
        assert len(model.sent) == 2
    with open_client(tmp_path, model) as c:
        with pytest.raises(WorkspaceConflict):
            c.app.state.assistant.continuation(key, p["id"], q)
        assert len(model.sent) == 2


def test_limit_and_scoped_recheck_cannot_send_truncated_list(tmp_path, monkeypatch):
    model = Model()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        job(c)
        job(c, "不同公司")
        monkeypatch.setattr("app.desk_assistant.MAX_INPUT", 10)
        view = prepare(c)
        assert not view["can_send"] and len(view["candidates"]) == 2
        assert decide(c, view)["kind"] == "stop"
        view = prepare(c)
        assert choose(c, view, view["candidates"][1])["kind"] == "select"
        assert not model.sent


def test_empty_scope_consent_stop_and_never_intake(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        empty = prepare(c)
        assert not empty["can_send"] and not empty["candidates"]
        assert decide(c, empty)["reason"] == "insufficient_context" and not model.sent
        job(c)
        before = c.get(WORK).json()
        message = "我刚投了另一家公司的前端岗"
        view = prepare(c, message)
        decide(c, view, 422, False)
        decide(c, view, 422, 1)
        assert not model.sent
        result = decide(c, view)
        assert result["reason"] == "out_of_scope" and result["message"] == message
        model.reply = dict(action="lookup_resume", refs=["forged"])
        assert decide(c, prepare(c))["reason"] == "uncertain"
        assert len(model.sent) == 2 and c.get(WORK).json() == before
        headers = pair(c)
        assert c.post(BASE + "preview", json={"message": ASK}, headers=headers).status_code == 403


def test_profile_missing_and_direct_selection_without_a_key(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=FORM).is_success
        current = job(c)
        stale = prepare(c)
        assert c.delete(SETTINGS + "/key/1").is_success
        decide(c, stale, 409)
        view = prepare(c)
        assert not view["can_send"] and decide(c, view)["reason"] == "needs_model"
        view = prepare(c)
        assert choose(c, view, view["candidates"][0])["job_id"] == current["id"]
        assert not model.sent


def test_unknown_billing_blocks_other_window_replay_and_old_refs(tmp_path):
    model = Model()
    model.reply = None
    with open_client(tmp_path, model) as c:
        assert c.put(SETTINGS, json=CONFIG).is_success
        job(c)
        left, right = prepare(c), prepare(c, entry="jobs")
        stopped = decide(c, left)
        assert stopped["kind"] == "stop" and "计费" in stopped["detail"]
        decide(c, right, 409)
        decide(c, left, 409)
        assert len(model.sent) == 1
        view = prepare(c)
        choose(c, view, left["candidates"][0], 409)
    with open_client(tmp_path, model) as c:
        decide(c, right, 409)
        assert "核对用量" in prepare(c)["notice"]
        assert len(model.sent) == 1


@pytest.mark.parametrize("during", ["cancel", "revision", "model"])
def test_cancel_or_changes_while_waiting_reject_late_result(tmp_path, during):
    model = Model()
    model.wait = True
    with open_client(tmp_path, model) as c, ThreadPoolExecutor() as pool:
        assert c.put(SETTINGS, json=CONFIG).is_success
        current = job(c)
        view = prepare(c)
        pick(model, *view["candidates"])
        pending = pool.submit(decide, c, view, 409)
        try:
            assert model.started.wait(5)
            decide(c, view, 409)
            if during == "cancel":
                post(c, BASE + "cancel", {"request_id": view["request_id"]})
            elif during == "model":
                assert c.put(SETTINGS, json=CONFIG | dict(model="d8", revision=1)).is_success
            else:
                body = dict(revision=current["revision"], title="新岗位名")
                assert c.patch(JOBS + "/" + current["id"], json=body).is_success
        finally:
            model.finish.set()
        assert "detail" in pending.result(timeout=5)
        assert len(model.sent) == 1
