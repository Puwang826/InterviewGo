"""S01–S03 的本机日程。隔离临时库，不接入外部日历、消息或模型。"""

from uuid import uuid4

from tests.test_d4 import no_model
from tests.test_models import FORM, SETTINGS, open_client
from tests.test_pipeline import SAVE, candidates, change, detail, post, sql

BASE = "/api/v1/interviews"
ROUNDS = BASE + "/rounds"
BUSY = BASE + "/busy"
WED = "2031-02-05"
THU = "2031-02-06"
FRI = "2031-02-07"


def op(**body):
    return {"operation_id": str(uuid4()), **body}


def slot(day, start, end):
    return {"start": day + "T" + start, "end": day + "T" + end}


def saved(client, name="星舟", title="研发"):
    return post(client, SAVE, op(company=name, title=title))["item"]


def invite(job, **body):
    return op(job_id=job["id"], job_revision=job["revision"], **body)


def modify(client, item, action, **body):
    path = ROUNDS + "/" + item["id"]
    return post(client, path, op(revision=item["revision"], action=action, **body))["item"]


def calendar(client):
    response = client.get(BASE + "/calendar")
    assert response.is_success, response.text
    return response.json()


def test_invitation_never_submits_or_creates_a_phantom_interview(tmp_path):
    with open_client(tmp_path, no_model) as client:
        assert client.get(BASE + "/calendar").status_code == 409
        client.put(SETTINGS, json=FORM).raise_for_status()
        job = saved(client)
        assert calendar(client) == {"rounds": [], "busy": []}
        text = "下周什么时候方便？"
        request = invite(job, invitation=text)
        first = post(client, ROUNDS, request)["item"]
        assert first["status"] == "invited" and first["invitation"] == text
        assert first["start"] is first["end"] is None
        assert first["format"] == first["label"] == first["location"] == ""
        assert first["holds"] == [] and detail(client, job)["stage"] == "saved"
        assert client.post(ROUNDS, json=request | {"label": "其他"}).status_code == 409
        assert client.post(ROUNDS, json=invite(job, invitation=text)).status_code == 409
        assert client.post(ROUNDS, json=invite(job, status="confirmed")).status_code == 422
        first = modify(client, first, "edit", label="一面", format="视频")
        assert first["invitation"] == text
        path = ROUNDS + "/" + first["id"]
        assert client.post(path, json=op(revision=1, action="cancel")).status_code == 409
        assert post(client, ROUNDS, request)["item"] == first
        applied = change(client, job, "submit", applied_on="2031-01-16")
        assert client.post(ROUNDS, json=invite(job, label="二面")).status_code == 409
        finished = modify(client, first, "finish")
        final = modify(client, finished, "edit", result="通过", follow_up="等待二面")
        assert final["status"] == "finished" and final["start"] is None
        other = saved(client, title="设计")
        wrong = invite(other, application_id=final["application_id"])
        assert client.post(ROUNDS, json=wrong).status_code == 409
        second = post(client, ROUNDS, invite(applied, label="二面"))["item"]
        assert second["application_id"] == first["application_id"]
        assert sql(tmp_path, "SELECT submitted, applied_on FROM application") == [(1, "2031-01-16")]
    with open_client(tmp_path, no_model) as client:
        assert calendar(client)["rounds"] == [second, final]
        assert post(client, ROUNDS, request)["item"] == final
        assert detail(client, applied)["stage"] == "submitted"


def test_hold_for_two_employers_confirm_reschedule_release_and_replay(tmp_path):
    wed = slot(WED, "10:00", "12:00")
    thu = slot(THU, "14:00", "16:00")
    overlap = slot(WED, "11:30", "12:30")
    free = slot(FRI, "10:00", "11:00")
    with open_client(tmp_path, no_model) as client:
        client.put(SETTINGS, json=FORM).raise_for_status()
        a = post(client, ROUNDS, invite(saved(client), label="一面"))["item"]
        b = post(client, ROUNDS, invite(saved(client, name="云松")))["item"]
        original = calendar(client)
        choices = {"round_id": a["id"], "slots": [wed, thu]}
        draft = post(client, BASE + "/reply", choices)["reply"]
        assert WED in draft and THU in draft and calendar(client) == original
        held = modify(client, a, "hold", holds=[wed, thu, wed])
        assert held["holds"] == [wed, thu] and held["start"] is None
        query = {"round_id": b["id"], "slots": [overlap, free]}
        result = post(client, BASE + "/suggest", query)
        best, risk = result["options"]
        assert best["start"] == free["start"] and best["available"] and not best["conflicts"]
        assert risk["available"] and risk["daily_count"] == 0
        assert risk["conflicts"] == [
            {
                "kind": "hold",
                "id": a["id"],
                "company": "星舟",
                "title": "研发",
                "label": "一面",
                "minutes": 30,
                **slot(WED, "11:30", "12:00"),
            }
        ]
        assert "星舟" not in result["reply"] and FRI in result["reply"]
        b = modify(client, b, "hold", holds=[overlap])
        assert b["conflicts"] == risk["conflicts"]
        assert all(r["conflicts"] for r in calendar(client)["rounds"])
        formal = slot(THU, "14:30", "15:15")
        path = ROUNDS + "/" + held["id"]
        request = op(revision=held["revision"], action="confirm", **formal)
        confirmed = post(client, path, request)["item"]
        assert confirmed["status"] == "confirmed" and confirmed["holds"] == []
        assert post(client, path, request)["item"] == confirmed
        b = next(r for r in calendar(client)["rounds"] if r["id"] == b["id"])
        assert b["holds"] == [overlap] and not b["conflicts"]
        still = modify(client, confirmed, "hold", holds=[free])
        assert still["start"] == formal["start"]
        moved = modify(client, still, "confirm", **free)
        assert moved["history"] == [formal] and moved["holds"] == []
        assert post(client, path, request)["item"] == moved
        options = post(client, BASE + "/suggest", {"slots": [formal, free]})["options"]
        assert options[0]["available"] and not options[1]["available"]
        assert options[1]["conflicts"][0]["kind"] == "confirmed"
        assert post(client, BASE + "/suggest", choices)["options"][0]["available"]
        cancelled = modify(client, b, "cancel")
        assert cancelled["status"] == "cancelled" and not cancelled["holds"]
    with open_client(tmp_path, no_model) as client:
        assert next(r for r in calendar(client)["rounds"] if r["id"] == moved["id"]) == moved
        released = modify(client, moved, "reopen")
        assert released["start"] is None and released["history"] == [formal, free]
        slots = {"slots": query["slots"]}
        assert all(o["available"] for o in post(client, BASE + "/suggest", slots)["options"])
        for action in ("/suggest", "/reply"):
            assert client.post(BASE + action, json=query).status_code == 409


def test_fixed_busy_conflicts_and_explicit_removal(tmp_path):
    with open_client(tmp_path, no_model) as client:
        client.put(SETTINGS, json=FORM).raise_for_status()
        request = op(**slot(WED, "14:00", "16:00"))
        assert client.post(BUSY, json=request | {"reason": "私事"}).status_code == 422
        busy = post(client, BUSY, request)["item"]
        assert post(client, BUSY, request)["item"] == busy
        choices = {"slots": [slot(WED, "15:30", "16:30"), slot(WED, "16:00", "17:00")]}
        good, bad = post(client, BASE + "/suggest", choices)["options"]
        assert good["available"] and not bad["available"]
        assert bad["conflicts"][0]["minutes"] == 30 and bad["conflicts"][0]["kind"] == "busy"
        assert client.post(BASE + "/reply", json=choices).status_code == 409
        window = {"slots": [slot(WED, "13:30", "17:00")], "duration_minutes": 60}
        assert post(client, BASE + "/suggest", window)["options"][0] == good
        confirmed = invite(saved(client), status="confirmed", **slot(WED, "16:30", "17:15"))
        item = post(client, ROUNDS, confirmed)["item"]
        path = BUSY + "/" + busy["id"]
        edit = op(revision=1, action="edit", **slot(WED, "15:00", "17:00"))
        moved = post(client, path, edit)["item"]
        assert moved["conflicts"][0]["id"] == item["id"]
        assert calendar(client)["rounds"][0]["conflicts"][0]["minutes"] == 30
        assert client.post(path, json=op(revision=1, action="remove")).status_code == 409
        remove = op(revision=2, action="remove")
        assert post(client, path, remove) == {"item": None}
        assert post(client, BUSY, request) == post(client, path, remove) == {"item": None}
        assert calendar(client) == {"rounds": [item], "busy": []}
        blocked = post(client, BASE + "/suggest", {"slots": [choices["slots"][1]]})
        assert not blocked["options"][0]["available"] and "协调" in blocked["reply"]


def test_calendar_shows_only_proven_overlap_but_keeps_unknowns_out_of_free_slots(tmp_path):
    with open_client(tmp_path, no_model) as client:
        client.put(SETTINGS, json=FORM).raise_for_status()
        for name, time in [("青石出版", "10:30"), ("野渡教育", "21:30")]:
            job = saved(client, name=name)
            post(client, ROUNDS, invite(job, status="confirmed", start=WED + "T" + time))
        assert not any(item["conflicts"] for item in calendar(client)["rounds"])
        later = slot(WED, "13:00", "14:00")
        suggested = post(client, BASE + "/suggest", {"slots": [later]})["options"][0]
        assert not suggested["available"]
        [unknown] = suggested["conflicts"]
        assert unknown["kind"] == "unknown" and unknown["start"] == WED + "T10:30"
        busy = post(client, BUSY, op(**later))["item"]
        assert not busy["conflicts"]
        post(client, BUSY, op(**slot(WED, "10:00", "11:00")))
        [collision] = [r for r in calendar(client)["rounds"] if r["conflicts"]]
        assert collision["company"] == "青石出版"
        job = saved(client, name="晓风")
        other = invite(job, status="confirmed", start=WED + "T21:30")
        assert post(client, ROUNDS, other)["item"]["conflicts"][0]["company"] == "野渡教育"


def test_preferences_are_soft_and_local_to_the_request(tmp_path):
    with open_client(tmp_path, no_model) as client:
        client.put(SETTINGS, json=FORM).raise_for_status()
        job = saved(client)
        exact = slot(WED, "10:00", "11:00")
        first = post(client, ROUNDS, invite(job, status="confirmed", **exact))["item"]
        own = {"slots": [exact], "round_id": first["id"]}
        candidate = post(client, BASE + "/suggest", own)["options"][0]
        assert candidate["daily_count"] == 0 and candidate["available"]
        modify(client, first, "finish")
        unknown = invite(job, status="confirmed", start=WED + "T17:00")
        second = post(client, ROUNDS, unknown)["item"]
        assert second["end"] is None
        wed = slot(WED, "13:00", "14:00")
        late = slot(WED, "17:30", "18:00")
        thu = slot(THU, "10:00", "11:00")
        selections = {"slots": [wed, late, thu]}
        normal = post(client, BASE + "/suggest", selections)["options"]
        assert normal[0]["start"] == wed["start"] and normal[0]["daily_count"] == 2
        assert not normal[-1]["available"] and normal[-1]["conflicts"][0]["kind"] == "unknown"
        assert normal[-1]["conflicts"][0]["minutes"] is None
        for preferences in ({"daily_limit": 2}, {"prefer": "morning"}, {"prefer": "late"}):
            options = post(client, BASE + "/suggest", selections | preferences)["options"]
            assert options[0]["start"] == thu["start"] and options[1]["available"]
        assert post(client, BASE + "/suggest", selections)["options"] == normal
        assert modify(client, second, "cancel")["history"] == [
            {"start": unknown["start"], "end": None}
        ]
        options = post(client, BASE + "/suggest", selections)["options"]
        assert options[0]["daily_count"] == 1 and all(o["available"] for o in options)


def test_strict_times_and_cross_midnight_overlap(tmp_path):
    with open_client(tmp_path, no_model) as client:
        client.put(SETTINGS, json=FORM).raise_for_status()
        night = slot(WED, "23:30", "23:59") | {"end": THU + "T00:35"}
        for end in (WED + "T23:00", WED + "T23:30", "2031-02-30T00:00", THU + "T01:00Z"):
            assert client.post(BUSY, json=op(**night) | {"end": end}).status_code == 422
        assert calendar(client)["busy"] == []
        post(client, BUSY, op(**night))
        options = {"slots": [slot(THU, "00:10", "01:00")]}
        overlap = post(client, BASE + "/suggest", options)["options"][0]["conflicts"][0]
        assert overlap["minutes"] == 25


def test_short_window_does_not_hide_other_choices_and_closed_rounds_stop_drafting(tmp_path):
    with open_client(tmp_path, no_model) as client:
        client.put(SETTINGS, json=FORM).raise_for_status()
        item = post(client, ROUNDS, invite(saved(client)))["item"]
        short, full = slot(WED, "14:00", "14:30"), slot(THU, "10:00", "11:00")
        request = {"round_id": item["id"], "slots": [short, full], "duration_minutes": 60}
        result = post(client, BASE + "/suggest", request)
        yes, no = result["options"]
        assert yes["available"] and yes["start"] == full["start"]
        assert not no["available"] and no["start"] == short["start"] and "不足" in no["reason"]
        assert THU in result["reply"] and WED not in result["reply"]
        modify(client, item, "finish")
        assert client.post(BASE + "/suggest", json=request).status_code == 409
        reply = {"round_id": item["id"], "slots": [full]}
        assert client.post(BASE + "/reply", json=reply).status_code == 409


def test_quick_calendar_job_is_atomic_and_never_submits(tmp_path):
    job = dict(company="候鸟", title="活动策划")
    request = op(job=job, status="confirmed", start=WED + "T14:00", label="初面", format="线上")
    with open_client(tmp_path, no_model) as client:
        client.put(SETTINGS, json=FORM).raise_for_status()
        for invalid in ({"start": None}, {"status": "invited"}, {"end": WED + "T13:00"}):
            assert client.post(ROUNDS, json=request | invalid).status_code == 422
        assert sql(tmp_path, "SELECT id FROM opportunity") == []
        assert sql(tmp_path, "SELECT id FROM application") == []
        first = post(client, ROUNDS, request)["item"]
        assert first["status"] == "confirmed" and first["start"] == request["start"]
        assert first["end"] is None and first["format"] == "线上"
        assert first["company"] == job["company"] and first["title"] == job["title"]
        assert first["label"] == request["label"] and not first["invitation"]
        assert sql(tmp_path, "SELECT submitted, applied_on FROM application") == [(0, None)]
        assert sql(tmp_path, "SELECT planned FROM opportunity") == [(0,)]
        assert client.post(ROUNDS, json=request | {"label": "终面"}).status_code == 409
    with open_client(tmp_path, no_model) as client:
        assert post(client, ROUNDS, request)["item"] == first
        later = op(job=job, status="confirmed", start=THU + "T14:00")
        choices = post(client, ROUNDS, later)["choices"]
        assert len(choices) == 1 and choices[0]["id"] == first["job_id"]
        assert choices[0]["status"] == "unknown" and calendar(client)["rounds"] == [first]
        batch = later | {"job": job | {"new_batch": candidates(choices)}}
        current = change(client, choices[0], "submit", applied_on="2031-01-16")
        assert client.post(ROUNDS, json=batch).status_code == 409
        same = post(client, ROUNDS, invite(current, status="confirmed", start=FRI + "T10:00"))
        assert same["item"]["application_id"] == first["application_id"]
        choices = post(client, ROUNDS, later)["choices"]
        batch = later | {"job": job | {"new_batch": candidates(choices)}}
        other = post(client, ROUNDS, batch)["item"]
        assert other["job_id"] != first["job_id"]
        assert post(client, ROUNDS, batch)["item"] == other
        assert len(calendar(client)["rounds"]) == 3
        assert detail(client, current)["stage"] == "submitted"


def test_time_and_location_change_together_without_overwriting_other_rounds(tmp_path):
    with open_client(tmp_path, no_model) as client:
        client.put(SETTINGS, json=FORM).raise_for_status()
        job = saved(client)
        a = post(client, ROUNDS, invite(job, label="一面", invitation="原消息"))["item"]
        b = post(client, ROUNDS, invite(job, status="confirmed", start=FRI + "T15:00"))["item"]
        first = slot(WED, "10:00", "11:00")
        held = modify(client, a, "hold", holds=[first])
        changed = modify(client, held, "confirm", **first, format="线下", location="会客厅")
        assert not changed["holds"] and changed["invitation"] == "原消息"
        assert changed["format"] == "线下" and changed["label"] == "一面"
        assert changed["location"] == "会客厅" and changed["history"] == []
        same_time = op(revision=changed["revision"], action="confirm", start=b["start"])
        assert client.post(ROUNDS + "/" + a["id"], json=same_time).status_code == 409
        updated = modify(client, changed, "confirm", start=THU + "T16:00", label="加试")
        assert updated["history"] == [first] and updated["label"] == "加试"
        assert updated["end"] is None and updated["location"] == "会客厅"
        assert calendar(client)["rounds"] == [updated, b]
