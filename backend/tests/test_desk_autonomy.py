"""书桌授权在 HTTP 任务、专员、持久化和后台之间的边界。仅用临时库和模型替身。"""

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import URL, create_engine

from tests.test_d5_restore import MIGRATIONS, _check_schema
from tests.test_daily_memory import DEEP, FACT, QUOTE, SHORT, disable, enable, status, until
from tests.test_desk_assistant import BASE, decide, prepare
from tests.test_desk_calendar import confirmed
from tests.test_desk_calendar import thursday as thursday
from tests.test_experience import Model
from tests.test_models import SETTINGS, open_client
from tests.test_prep import CONFIG, post

ACCESS = BASE + "autonomy"
ASK = "下周的面试要怎么准备？"
ANSWER = dict(action="answer", reply="可以先讲一次经历。")


def read(**queries):
    return dict(action="read", requests=[dict(name=n, query=q) for n, q in queries.items()])


def grant(c, *tools, calls=3):
    state = c.get(ACCESS).raise_for_status().json()
    return post(
        c,
        ACCESS,
        dict(
            enabled=True,
            confirm=True,
            tools=list(tools),
            max_calls=calls,
            model_revision=state["model_revision"],
            revision=state["revision"],
        ),
    )


def preview(c, access, text=ASK, **other):
    return prepare(
        c,
        text,
        scope="dialog",
        grant_revision=access["revision"],
        memory_scope=access["memory_scope"],
        **other,
    )


def test_multistep_reads_and_delegates_only_selected_results(tmp_path):
    model = Model(
        read(calendar="next_week", jobs="星舟"),
        dict(action="delegate", name="interview", refs=["jobs"], final=True),
        dict(reply="先准备星舟的岗位问题。", refs=["jobs"]),
        dict(action="interviews", period="next_week", operation="list"),
    )
    with open_client(tmp_path, model) as c:
        c.put(SETTINGS, json=CONFIG).raise_for_status()
        confirmed(c, "星舟", "2030-12-30T09:00")
        access = grant(c, "jobs", "calendar")
        post(c, BASE + "preview", dict(message=ASK, scope="dialog"), 409)
        v = preview(c, access)
        assert v["max_calls"] == 3 and not model.sent
        result = decide(c, v)
        assert result["kind"] == "answer" and result["refs"] == ["jobs"], result
        assert result["usage"] == dict(calls=3, read=["calendar", "jobs"])
        assert "results" not in model.sent[0] and set(model.sent[0]["tools"]) == {
            "jobs",
            "calendar",
        }
        rows = model.sent[1]["results"]
        assert "星舟" in rows["jobs"] and "星舟" in rows["calendar"]
        assert "不进入对话" not in str(rows) and "jd" not in rows["jobs"]
        assert model.sent[2] == dict(goal=ASK, results={"jobs": rows["jobs"]})
        decide(c, v, 409)
        assert len(model.sent) == 3
        with closing(sqlite3.connect(tmp_path / "workspace/app.sqlite")) as db:
            steps = db.execute("SELECT step,usage FROM desk_step ORDER BY step").fetchall()
        assert [(n, json.loads(u)["input_tokens"]) for n, u in steps] == [(1, 71), (2, 71), (3, 71)]
        again = decide(c, preview(c, access, "下周面试有哪些？"))
        assert again["kind"] == "calendar" and len(model.sent) == 4


def test_budget_and_denied_source_stop_before_extra_inference(tmp_path):
    model = Model(read(jobs="*"), read(prep="*"), read(memory="*"))
    with open_client(tmp_path, model) as c:
        c.put(SETTINGS, json=CONFIG).raise_for_status()
        access = grant(c, "jobs", "prep", calls=2)
        stopped = decide(c, preview(c, access))
        assert stopped["reason"] == "budget" and len(model.sent) == 2
        assert decide(c, preview(c, access, "看下我的记忆"))["kind"] == "stop"
        assert len(model.sent) == 3
        c.put(SETTINGS, json=CONFIG | dict(model="different", revision=1)).raise_for_status()
        state = c.get(ACCESS).json()
        assert not state["enabled"] and not state["tools"] and state["message"]


@pytest.mark.parametrize("cancel", ["access", "task", "model"])
def test_revoke_during_first_call(tmp_path, cancel):
    started, finish = Event(), Event()
    model = Model(read(jobs="*"))

    async def paused(req):
        started.set()
        assert await asyncio.to_thread(finish.wait, 10)
        return model(req)

    with open_client(tmp_path, paused) as c, ThreadPoolExecutor(1) as pool:
        c.put(SETTINGS, json=CONFIG).raise_for_status()
        enable(c)
        access = grant(c, "jobs")
        v = preview(c, access)
        result = pool.submit(decide, c, v, 409)
        try:
            assert started.wait(5)
            if cancel == "access":
                post(c, ACCESS, dict(enabled=False, revision=access["revision"]))
            elif cancel == "task":
                c.post(BASE + "cancel", json=dict(request_id=v["request_id"])).raise_for_status()
            else:
                c.put(
                    SETTINGS, json=CONFIG | dict(model="different", revision=1)
                ).raise_for_status()
        finally:
            finish.set()
        result.result(timeout=5)
        assert not status(c)["sources"] and len(model.sent) == 1


def test_single_sentence_queued_once_background_to_recall(tmp_path):
    model = Model(
        ANSWER | dict(memory_urgent=True),
        SHORT,
        DEEP,
        read(memory="回访"),
        dict(action="answer", reply="你提过线下回访。", refs=["memory"]),
    )
    with open_client(tmp_path, model) as c:
        c.put(SETTINGS, json=CONFIG).raise_for_status()
        enable(c)
        only = c.get(ACCESS).json()
        assert not only["enabled"] and only["memory_enabled"]
        history = [dict(role="user", text="历史内容"), dict(role="assistant", text="不是本人发言")]
        v = preview(c, only, QUOTE, history=history, include_history=True)
        assert v["max_calls"] == 1
        assert decide(c, v)["kind"] == "answer"
        decide(c, v, 409)
        state = until(c, lambda s: s["used"] == 2 or not s["enabled"])
        assert [s["text"] for s in state["sources"]] == [QUOTE]
        assert state["insights"] and state["notes"][0]["text"] == FACT
        old = preview(c, only)
        disable(c)
        decide(c, old, 409)
        access = grant(c, "memory")
    with open_client(tmp_path, model) as c:
        assert c.get(ACCESS).json() == access and len(model.sent) == 3
        result = decide(c, preview(c, access, "上次的回访是谁做的？"))
        assert result["refs"] == ["memory"]
        assert FACT in model.sent[-1]["results"]["memory"]
        assert len(status(c)["sources"]) == 1 and len(model.sent) == 5


def test_upgrade_keeps_old_receipts_and_both_permissions_off(tmp_path):
    path = tmp_path / "workspace/app.sqlite"
    path.parent.mkdir()
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS).replace("%", "%%"))
    engine = create_engine(URL.create("sqlite", database=str(path)))
    try:
        with engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "0021_prep_learning")
            conn.exec_driver_sql(
                "INSERT INTO advice_request (request_id,digest,created_at) VALUES ('before','digest','t')"
            )
    finally:
        engine.dispose()
    _check_schema(tmp_path, "0021_prep_learning")
    model = Model()
    with open_client(tmp_path, model) as c:
        c.put(SETTINGS, json=CONFIG).raise_for_status()
        state = c.get(ACCESS).raise_for_status().json()
        assert not state["enabled"] and not state["memory_enabled"]
        assert not status(c)["sources"] and not model.sent
    _check_schema(tmp_path, "0024_intake")
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT request_id FROM advice_request").fetchall() == [("before",)]
