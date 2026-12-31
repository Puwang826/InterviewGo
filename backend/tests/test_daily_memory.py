"""隔离工作区与模型替身，核对日常记忆自动整理与单独读取的边界。"""

import asyncio
import json
import time
from functools import partial
from threading import Event
from uuid import uuid4

import pytest

from tests.test_experience import Model
from tests.test_models import SETTINGS, open_client
from tests.test_prep import CONFIG

API = "/api/v1/daily-memory"
FACT = "我负责线下回访。"
OTHER = "这次我想先听一个例子。"
QUOTE = "我先打电话。" + FACT
NOTE = dict(ref="n1", kind="personal", source="s1", quote=FACT)
SHORT = dict(reviewed=["s1"], notes=[NOTE], changes=[])
DEEP = dict(edits=[dict(target=None, level="topic", text="线下回访", refs=["s1"])])


def status(client):
    return client.get(API).raise_for_status().json()


def enable(client, calls=2):
    state = status(client)
    config = dict(
        enabled=True,
        revision=state["revision"],
        model_revision=state["model_revision"],
        max_calls=calls,
        confirm=True,
    )
    client.post(API, json=config).raise_for_status()
    manager = client.app.state.daily_memory
    marker = client.portal.call(manager.marker, state["model_revision"])
    assert marker
    return marker


def disable(client):
    return (
        client.post(API, json=dict(revision=status(client)["revision"], enabled=False))
        .raise_for_status()
        .json()
    )


def queue(client, marker, text=QUOTE, *, urgent=False, key=None):
    return client.portal.call(
        partial(
            client.app.state.daily_memory.enqueue,
            marker,
            key or uuid4().hex,
            text,
            urgent=urgent,
        )
    )


def recall(client, query="回访"):
    return json.loads(client.portal.call(client.app.state.daily_memory.recall, query))


def change(client, item, kind="source", text=None):
    body = dict(
        type=kind,
        id=item["id"],
        revision=item["revision"],
        confirm=True,
        action="correct" if text else "delete",
        text=text,
    )
    return client.post(API + "/change", json=body)


def until(client, condition):
    deadline = time.monotonic() + 4
    while True:
        state = status(client)
        if not state["running"] and condition(state):
            return state
        if time.monotonic() > deadline:
            pytest.fail(str(state))
        time.sleep(0.02)


def test_grant_incremental_recall_then_reopen_correct_and_delete(tmp_path):
    model = Model(SHORT, DEEP)
    with open_client(tmp_path, model) as c:
        c.put(SETTINGS, json=CONFIG).raise_for_status()
        initial = status(c)
        assert not initial["enabled"] and initial["used"] == 0
        assert not queue(c, None)
        assert (
            c.post(
                API, json=dict(enabled=True, revision=0, model_revision=1, max_calls=2)
            ).status_code
            == 422
        )
        grant = enable(c)
        key = uuid4().hex
        assert queue(c, grant, key=key)
        assert not queue(c, grant, key=key)
        assert not model.sent and status(c)["pending"] == 1
        pending = recall(c)["sources"]
        assert [(r["text"], r["use"]) for r in pending] == [(QUOTE, "pending")]
    with open_client(tmp_path, model) as c:
        assert status(c)["enabled"]
        assert not queue(c, grant, key=key)
        # 更早的原话与新一次发言合为一批，起草/前台均不复用这里的额度。
        model.queue[0] = SHORT | {"reviewed": ["s1", "s2"]}
        assert queue(c, grant, OTHER, urgent=True)
        state = until(c, lambda s: s["used"] == 2 or not s["enabled"])
        assert state["enabled"] and not state["pending"] and not state["changed"], state
        assert [r["text"] for r in model.sent[0]["sources"]] == [QUOTE, OTHER]
        assert [r["text"] for r in model.sent[1]["sources"]] == [FACT]
        assert state["notes"][0]["start"] == QUOTE.index(FACT)
        assert state["insights"][0]["note_ids"] == [state["notes"][0]["id"]]
        recalled = recall(c)
        assert [(r["text"], r["use"]) for r in recalled["sources"]] == [(FACT, "personal")]
        assert recalled["prior"][0]["use"] == "tip"
        assert key not in json.dumps(recalled)
        assert recall(c, "*")["sources"]
        assert not recall(c, "不相干的事情")["sources"]
        with pytest.raises(ValueError):
            recall(c, "")
        old = next(s for s in state["sources"] if s["id"] == key)
        corrected = change(c, old, text="线下回访由同事负责。").raise_for_status().json()
        assert not corrected["notes"] and not corrected["insights"] and corrected["pending"] == 1
        assert change(c, old).status_code == 409
        assert recall(c)["sources"][0]["use"] == "pending"
        deleted = change(c, corrected["sources"][0]).raise_for_status().json()
        assert not deleted["pending"] and not recall(c)["sources"]
        assert not queue(c, grant, key=key) and len(model.sent) == 2


def test_revocation_and_setting_switch_do_not_migrate_pending(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        c.put(SETTINGS, json=CONFIG).raise_for_status()
        old = enable(c)
        assert queue(c, old)
        assert not disable(c)["pending"]
        marker = enable(c)
        assert not queue(c, old) and not recall(c)["sources"]
        assert queue(c, marker, OTHER)
        c.put(SETTINGS, json=CONFIG | {"revision": 1, "model": "different"}).raise_for_status()
        assert not queue(c, marker, urgent=True)
        assert not status(c)["enabled"] and not model.sent


def test_limit_rollover_no_repeated_reflection(tmp_path, monkeypatch):
    model = Model(SHORT, DEEP)
    monkeypatch.setattr("app.daily_memory.manager.today", lambda: "2030-02-01")
    with open_client(tmp_path, model) as c:
        c.put(SETTINGS, json=CONFIG).raise_for_status()
        assert queue(c, enable(c, 1), urgent=True)
        state = until(c, lambda s: s["used"] == 1)
        assert state["enabled"] and state["changed"] == 1
    monkeypatch.setattr("app.daily_memory.manager.today", lambda: "2030-02-02")
    with open_client(tmp_path, model) as c:
        state = until(c, lambda s: s["used"] == 1)
        assert state["enabled"] and state["insights"]
        change(c, state["insights"][0], "insight").raise_for_status()
        assert not recall(c)["prior"] and recall(c)["sources"]
        change(c, state["notes"][0], "note").raise_for_status()
        assert not recall(c)["sources"]
        assert disable(c)["sources"][0]["text"] == QUOTE
        enable(c, 1)
        assert status(c)["used"] == 1 and len(model.sent) == 2


def test_unverifiable_charged_once_then_stopped(tmp_path):
    model = Model(SHORT | {"notes": [NOTE | {"quote": "杜撰的细节"}]})
    with open_client(tmp_path, model) as c:
        c.put(SETTINGS, json=CONFIG).raise_for_status()
        grant = enable(c)
        assert queue(c, grant, urgent=True)
        state = until(c, lambda s: not s["enabled"])
        assert state["used"] == 1 and "未自动重发" in state["message"]
        assert not state["notes"] and not state["insights"]
    with open_client(tmp_path, model) as c:
        assert not status(c)["enabled"]
        enable(c)
        assert not status(c)["pending"] and len(model.sent) == 1


@pytest.mark.parametrize("revoke", [False, True])
def test_inflight_new_message_or_revocation(tmp_path, revoke):
    started, release = Event(), asyncio.Event()
    model = Model(SHORT)

    async def waiting(request):
        started.set()
        await asyncio.wait_for(release.wait(), 4)
        return model(request)

    with open_client(tmp_path, waiting) as c:
        c.put(SETTINGS, json=CONFIG).raise_for_status()
        grant = enable(c)
        assert queue(c, grant, urgent=True)
        assert started.wait(3)
        try:
            if revoke:
                assert not disable(c)["enabled"]
            else:
                assert queue(c, grant, OTHER)
        finally:
            c.portal.call(release.set)
        state = until(c, lambda s: s["used"] == 1)
        assert len(model.sent) == 1
        assert [p["text"] for p in model.sent[0]["sources"]] == [QUOTE]
        if revoke:
            assert not state["enabled"] and not state["notes"] and not state["pending"]
        else:
            assert state["enabled"] and state["pending"] == 1
            assert state["notes"][0]["text"] == FACT
            assert state["sources"][0]["pending"] and state["sources"][0]["text"] == OTHER
            assert not recall(c, "股票")["sources"]
