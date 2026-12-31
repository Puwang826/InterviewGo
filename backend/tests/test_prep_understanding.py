"""在临时工作区验证理解、来源撤换与归纳边界。不访问外部模型。"""

from uuid import uuid4

import pytest

from app.prep.specialists import Unverified, verify, verify_chat_questions
from tests.test_experience import Model
from tests.test_models import open_client
from tests.test_prep import edit, endpoint, post, preview, setup, task

CLAIM = "我负责现场效果评估。"
UPDATE = "现场人流是同事统计的，我做去重和复访分析。"


def cite(source, quote):
    return [dict(source=source, quote=quote)]


def interview_question(source, quote):
    return dict(
        topic="复访评估",
        text="评估时如何区分重复到场？",
        kind="experience",
        depth="explain",
        reason="多场活动有重复到场的人。",
        criteria="明确统计口径。",
        evidence=cite(source, quote),
    )


def test_chat_questions_trace_original_user_and_reject_out_of_scope(tmp_path):
    def ask(data):
        turn = next(s for s in data["sources"] if s["kind"] == "entry_user")
        return {"reply": "重点在统计口径。", "questions": [interview_question(turn["id"], CLAIM)]}

    model = Model({"reply": "你分析了哪些数据？"}, ask)
    with open_client(tmp_path, model) as c:
        p = task(c, setup(c), "chat", message=CLAIM)
        p = task(c, p, "chat", message="出一道题")
        assert len(model.sent) == 2
    with open_client(tmp_path, model) as c:
        saved = c.get(endpoint(p)).json()
        assert saved["questions"][0]["evidence"] == cite(saved["interview"][0]["id"], CLAIM)
        assert len(saved["interview"]) == 4
    # 旧版材料清单仍只接受原始材料，不给旧接口增加历史对话的权限。
    sources = [dict(kind="project", id="p", text="社区活动"), dict(kind="user", id="u", text=CLAIM)]
    questions = [interview_question("u", CLAIM)]
    with pytest.raises(Unverified):
        verify(
            "prep_checklist",
            dict(mode="prep_checklist", sources=sources, goal=""),
            dict(questions=questions),
        )
    for kind in ("user", "entry_user", "corrected_personal"):
        row = dict(kind=kind, id="u", text=CLAIM)
        assert verify_chat_questions([row], questions)["questions"] == questions
        for text in ("换个话题。", "如果" + CLAIM, "示例：" + CLAIM, "同事说：" + CLAIM):
            with pytest.raises(Unverified):
                verify_chat_questions([dict(row, text=text)], questions)
    for kind in ("entry_assistant", "assistant", "unreviewed", "corrected_team", "related_user"):
        with pytest.raises(Unverified):
            verify_chat_questions([dict(kind=kind, id="u", text=CLAIM)], questions)


def summary(source, quote):
    evidence = cite(source, quote)
    return dict(
        facts=[dict(kind="contribution", basis="actual", text=quote, evidence=evidence)],
        suggestions=[
            dict(
                text="核对统计口径",
                reason="两次活动可能统计了重复到场的人。",
                next="重复参与怎么处理？",
                evidence=evidence,
            )
        ],
    )


def test_restart_and_manual_correction_without_charge(tmp_path):
    model = Model(
        dict(reply="评估用的是什么指标？", understanding=summary("message", CLAIM)),
        dict(reply="继续聊复访。", understanding=summary("unknown", "无来源结论")),
    )
    with open_client(tmp_path, model) as c:
        p = setup(c)
        assert not p["understanding"] and not model.sent
        p = task(c, p, "chat", message=CLAIM)
        state = p["understanding"]
        assert state["facts"][0]["evidence"] == cite(p["interview"][0]["id"], CLAIM)
        assert len(model.sent) == 1
    with open_client(tmp_path, model) as c:
        assert c.get(endpoint(p)).json()["understanding"] == state
        assert len(model.sent) == 1
        p = edit(c, p, "revise_fact", insight_id=state["facts"][0]["id"], text=UPDATE)
        fact = p["understanding"]["facts"][0]
        assert fact["corrected"] and fact["text"] == UPDATE
        assert not p["understanding"]["suggestions"] and p["interview"][0]["text"] == CLAIM
        assert fact["evidence"] == cite(p["sources"][-1]["id"], UPDATE)
        data, shown = preview(c, p, "chat", message="继续")
        assert [s["text"] for s in shown["sources"] if s["kind"] == "correction"] == [UPDATE]
        assert shown["understanding"]["facts"][0]["text"] == UPDATE
        assert "dismissed" not in str(shown)
        p = post(c, endpoint(p, "/run"), data)
        assert p["understanding"]["facts"] == [fact] and len(model.sent) == 2
        assert p["interview"][-1]["text"] == "继续聊复访。"
        p = edit(c, p, "dismiss", insight_id=fact["id"])
        assert not p["understanding"]["facts"]
        assert not any(s["kind"] == "correction" for s in p["sources"])


def test_resolved_tip_follows_authorized_sources_and_restores_when_still_valid(tmp_path):
    model = Model(dict(reply="描述如何核对。", understanding=summary("message", CLAIM)))
    with open_client(tmp_path, model) as c:
        p = task(c, setup(c), "chat", message=CLAIM)
        tip = p["understanding"]["suggestions"][0]
        p = edit(c, p, "dismiss", insight_id=tip["id"])
    with open_client(tmp_path, model) as c:
        p = c.get(endpoint(p)).json()
        assert p["understanding"]["resolved"] == [tip]
        assert not p["understanding"]["suggestions"]
        _, shown = preview(c, p, "chat", message="继续")
        assert shown["understanding"]["resolved"] == [
            {key: value for key, value in tip.items() if key != "id"}
        ]
        _, limited = preview(c, p, "chat", message="继续", source_ids=[p["sources"][0]["id"]])
        assert tip["text"] not in str(limited) and "resolved" not in str(limited)
        p = edit(c, p, "restore_tip", insight_id=tip["id"])
        assert p["understanding"]["suggestions"] == [tip]
        assert not p["understanding"]["resolved"]
        p = edit(c, p, "dismiss", insight_id=tip["id"])
        p = edit(c, p, "revise_fact", insight_id=p["understanding"]["facts"][0]["id"], text=UPDATE)
        assert not p["understanding"]["resolved"]
        edit(c, p, "restore_tip", insight_id=tip["id"], status=422)
        assert len(model.sent) == 1


def test_reworded_old_claim_and_renamed_tip_do_not_override_correction(tmp_path):
    old = "我负责签到和复访分析。"
    other = "我核对了两场活动的票号。"
    correction = "签到由同事负责，我只做复访分析。"
    followup = "跨时段如何去重？"

    def result(data, stale=False):
        source = data["sources"][0]["id"]
        snapshot = summary(source, old)
        if stale:
            snapshot["facts"][0].update(
                text="本人承担了签到工作。", evidence=cite(source, "负责签到")
            )
            snapshot["facts"].append(
                dict(kind="contribution", text=other, evidence=cite(source, other))
            )
        snapshot["suggestions"][0].update(
            text="回看客流" if stale else "票号口径", next=followup, evidence=cite(source, other)
        )
        return dict(reply="可以继续练习。", understanding=snapshot)

    def single(data):
        source = data["sources"][0]["id"]
        return dict(
            reply="这是简历中写的分工。",
            understanding={
                "facts": [dict(kind="contribution", text="我做签到。", evidence=cite(source, old))],
                "suggestions": [],
            },
        )

    model = Model(result, lambda data: result(data, True), single)
    with open_client(tmp_path, model) as c:
        p = setup(c, project="活动记录。" + old + other, supplement="")
        p = task(c, p, "chat", message="梳理一下")
        state = p["understanding"]
        tip = state["suggestions"][0]
        p = edit(c, p, "dismiss", insight_id=tip["id"])
        for text in ("我主要负责复访。", correction):
            p = edit(c, p, "revise_fact", insight_id=state["facts"][0]["id"], text=text)

    with open_client(tmp_path, model) as c:
        p = c.get(endpoint(p)).json()
        data, shown = preview(c, p, "chat", message="再梳理")
        assert shown["understanding"]["facts"][0]["corrected"] is True
        assert shown["understanding"]["resolved"][0]["next"] == followup
        assert "replaces" not in str(shown) and tip["id"] not in str(shown)
        p = post(c, endpoint(p, "/run"), data)
        assert model.sent[-1]["understanding"] == shown["understanding"]
        assert "replaces" not in str(model.sent[-1])
        saved = p["understanding"]
        assert {f["text"] for f in saved["facts"]} == {other, correction}
        assert saved["resolved"] == [tip] and not saved["suggestions"]
        p = task(
            c,
            p,
            "chat",
            message="仅参考选段",
            source_ids=[p["sources"][0]["id"]],
            source_excerpt=old,
        )
        sent = model.sent[-1]
        assert "understanding" not in sent and [s["text"] for s in sent["sources"]] == [old]
        assert all(text not in str(sent) for text in [correction, other, followup, "replaces"])
        assert p["understanding"]["facts"] == saved["facts"]
        p = edit(c, p, "restore_tip", insight_id=tip["id"])
        assert p["understanding"]["suggestions"] == [tip]
        assert not p["understanding"]["resolved"] and len(model.sent) == 3


def test_explicit_summary_includes_other_questions_only_with_consent(tmp_path):
    model = Model(
        {"reply": "如何区分两次来访？"},
        lambda data: dict(
            reply="结论",
            understanding=summary(
                next(s["id"] for s in data["sources"] if s["text"] == CLAIM), CLAIM
            ),
        ),
        {"reply": "不重复发送别题内容。", "understanding": {"facts": [], "suggestions": []}},
    )
    with open_client(tmp_path, model) as c:
        p = edit(c, setup(c), "question", text="如何评估？")
        first = p["current_id"]
        p = task(c, p, "chat", first, message=CLAIM)
        p = edit(c, p, "question", text="下次如何优化？")
        second = p["current_id"]
        _, plain = preview(c, p, "chat", second, message="再问")
        assert CLAIM not in str(plain)
        request, shown = preview(c, p, "chat", summarize=True)
        assert len(model.sent) == 1
        assert any(s["text"] == CLAIM and s["kind"] == "related_user" for s in shown["sources"])
        saved = post(c, endpoint(p, "/run"), request)
        assert saved["summary_updated"] and saved["current_id"] == second and len(model.sent) == 2
        assert saved["understanding"]["facts"][0]["text"] == CLAIM
        assert "basis" not in saved["understanding"]["facts"][0]
        assert saved["interview"] == p["interview"] and saved["questions"] == p["questions"]
        saved = task(c, saved, "chat", second, message="下一轮")
        assert CLAIM not in str(model.sent[-1])
        assert saved["understanding"]["facts"][0]["text"] == CLAIM
        saved = edit(c, saved, "dismiss", insight_id=saved["understanding"]["suggestions"][0]["id"])
        assert not saved["understanding"]["suggestions"]
        saved = edit(
            c, saved, "memory", first, turn_id=saved["questions"][0]["turns"][0]["id"], text=CLAIM
        )
        saved = edit(
            c, saved, "resolve", first, memory_id=saved["questions"][0]["memories"][0]["id"]
        )
        assert not saved["understanding"]["facts"]
        _, shown = preview(c, saved, "chat", summarize=True)
        assert CLAIM not in str(shown)


def test_linked_sources_excerpts_revision_change_and_local_bookmark(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        p = setup(c)
        doc = c.post(
            "/api/v1/files",
            data={"kind": "material"},
            files={"file": ("外部资料.md", "公开口径。未选的第二段。".encode())},
        ).json()["files"][0]
        file = dict(library_file=True, library_id=doc["id"], library_revision=0)
        edit(c, p, "link", text="不在文档里", status=422, **file)
        p = edit(c, p, "link", text="公开口径。", **file)
        ref = p["sources"][-1]
        assert ref["library_file"] and ref["kind"] == "reference"
        link = uuid4().hex
        path = "/api/v1/library/"
        c.put(
            path + link,
            json=dict(revision=0, kind="web", title="仅本地", url="https://fixture.invalid/post"),
        ).raise_for_status()
        p = edit(c, p, "link", library_id=link, library_revision=1, text="")
        key = uuid4().hex
        note = dict(
            revision=0, kind="note", title="准备材料", body="现场的复访口径。另一个未选段落。"
        )
        c.put(path + key, json=note).raise_for_status()
        text = "现场的复访口径。"
        p = edit(c, p, "link", library_id=key, library_revision=1, text=text)
        evidence = cite(p["sources"][-1]["id"], text)
        model.queue.append(
            dict(
                reply="可以讨论口径。",
                understanding={
                    "facts": [dict(kind="open", text="口径是否适用？", evidence=evidence)],
                    "suggestions": [],
                },
            )
        )
        selected = [ref["id"], p["sources"][-1]["id"]]
        p = task(c, p, "chat", source_ids=selected, message="如何解读？")
        assert len(p["understanding"]["facts"]) == 1
        sent = str(model.sent[-1])
        assert text in sent and "公开口径" in sent
        assert "未选" not in sent and "fixture.invalid" not in sent and "library_" not in sent
        request, _ = preview(c, p, "chat", source_ids=selected, message="接着讲")
        c.put(path + key, json=note | dict(revision=1, body="新版本")).raise_for_status()
        post(c, endpoint(p, "/run"), request, 409)
        saved = c.get(endpoint(p)).json()
        assert saved["sources"][-1]["unavailable"] and not saved["understanding"]["facts"]
        _, shown = preview(c, saved, "chat", message="改完之后")
        assert text not in str(shown) and "可以讨论口径" not in str(shown)
        assert len(model.sent) == 1
        saved = edit(c, saved, "remove", source_id=ref["id"])
        assert c.get("/api/v1/files/" + doc["id"]).is_success
        assert all(s["id"] != ref["id"] for s in saved["sources"])
