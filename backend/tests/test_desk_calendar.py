"""R52 书桌对话 → 本机日历。隔离工作区，语义输出使用 HTTP 替身。"""

from datetime import datetime

import pytest

from tests.test_desk_assistant import BASE, decide, prepare
from tests.test_experience import Model
from tests.test_interview_calendar import ROUNDS, calendar, invite, modify, saved, slot
from tests.test_models import SETTINGS, open_client
from tests.test_prep import CONFIG, post

NEXT = dict(action="interviews", period="next_week", operation="prioritize")
WHY = dict(action="interviews", period=None, operation="explain")
ASK = "下周有哪些面试，先准备哪家？"


@pytest.fixture(autouse=True)
def thursday(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls):
            return cls(2030, 12, 26, 12, 0)

    monkeypatch.setattr("app.desk_assistant_calendar.datetime", Clock)
    monkeypatch.setattr("app.assistant_lookup.snapshot_day", lambda: "2030-12-26")


def confirmed(c, name, start):
    return post(c, ROUNDS, invite(
        saved(c, name), status="confirmed", start=start, label="复试", location="不进入对话",
    ))["item"]


def ask(c, message, **view):
    preview = prepare(c, message, scope="dialog", entry="interviews", calendar=view)
    return decide(c, preview)


def test_next_week_and_same_view_follow_up_are_local_only(tmp_path):
    model = Model(NEXT, WHY, WHY, WHY)
    with open_client(tmp_path, model) as c:
        c.put(SETTINGS, json=CONFIG).raise_for_status()
        confirmed(c, "本周日", "2030-12-29T23:59")
        late = confirmed(c, "云山", "2031-01-05T23:59")
        first = confirmed(c, "岭北", "2030-12-30T09:00")
        confirmed(c, "再下周", "2031-01-06T00:00")
        modify(c, confirmed(c, "已结束", "2030-12-30T08:00"), "finish")
        modify(c, confirmed(c, "已取消", "2030-12-30T07:00"), "cancel")
        pending = post(c, ROUNDS, invite(saved(c, "待定")))["item"]
        modify(c, pending, "hold", holds=[slot("2030-12-30", "06:00", "09:00")])
        before = calendar(c)
        preview = prepare(c, ASK, scope="dialog")
        assert not model.sent and "appointments" not in preview
        decide(c, preview, 422, consent=False)
        assert not model.sent
        result = decide(c, preview)
        assert result["kind"] == "calendar" and result["week"] and result["date"] == "2030-12-30"
        assert result["focus_id"] == first["id"]
        assert [a["id"] for a in result["appointments"]] == [first["id"], late["id"]]
        assert "不进入对话" not in str(result)
        decide(c, preview, 409)
        view = dict(day="2031-01-02", week=True, previous=result["request_id"])
        why = ask(c, "为什么优先这家？", **view)
        assert why["operation"] == "explain" and why["focus_id"] == first["id"]
        assert model.sent == [
            dict(entry="home", message=ASK), dict(entry="interviews", message="为什么优先这家？"),
        ]
        assert calendar(c) == before
        assert ask(c, "换到另一周为什么？", **(view | {"day": "2031-01-06"}))["kind"] == "clarify"
        again = prepare(c, "刚才为什么推荐它？", scope="dialog", entry="interviews", calendar=view)
        modify(c, first, "confirm", start="2031-01-02T14:00")
        changed = decide(c, again)
        assert changed["kind"] == "clarify" and "变化" in changed["question"]


def test_visible_scope_tied_time_and_no_fabricated_explanation(tmp_path):
    model = Model(NEXT | dict(period="today"), WHY, NEXT | dict(period="visible", operation="list"),
                  NEXT | dict(period="this_week"), NEXT | dict(period=None), dict(action="navigate", section="prep"))
    with open_client(tmp_path, model) as c:
        c.put(SETTINGS, json=CONFIG).raise_for_status()
        confirmed(c, "已开始", "2030-12-26T12:00")
        confirmed(c, "甲方", "2030-12-26T14:00")
        confirmed(c, "乙方", "2030-12-26T14:00")
        confirmed(c, "周末", "2030-12-28T10:00")
        today = decide(c, prepare(c, "今天先练哪家？", scope="dialog"))
        assert today["date"] == "2030-12-26" and not today["week"]
        assert len(today["appointments"]) == 2 and today["focus_id"] is None
        view = dict(day=today["date"], week=False, previous=today["request_id"])
        assert ask(c, "为什么是这家？", **view)["kind"] == "clarify"
        empty = ask(c, "这里还有面试吗？", day="2031-01-16", week=True)
        assert empty["appointments"] == [] and empty["date"] == "2031-01-13"
        this = ask(c, "本周呢？", day="2031-01-16", week=True)
        assert len(this["appointments"]) == 3 and this["date"] == "2030-12-23"
        assert ask(c, "先准备谁？", day=today["date"], week=True, id="another")["kind"] == "clarify"
        assert ask(c, "打开备面", **view)["section"] == "prep"
        post(c, BASE + "preview", dict(
            message="不复用日历", entry="jobs", scope="dialog", calendar=view,
        ), 422)
