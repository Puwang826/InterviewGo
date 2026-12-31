"""R51 取材回归。只读合成种子，在临时库中验证预览与模拟模型的实际输入。"""

from pathlib import Path
from runpy import run_path
from uuid import uuid4

from app.prep.records import _mark_unavailable_inputs, uid
from tests.test_experience import Model
from tests.test_models import SETTINGS, open_client
from tests.test_prep import CONFIG, PREP, create_body, edit, endpoint, post, preview, setup, task
from tests.test_prep_understanding import CLAIM, summary

seed = run_path(str(Path(__file__).resolve().parents[2] / "docs/testing/r51_materials.py"))
Shelf, md, HIT = seed["Shelf"], seed["md"], seed["HIT"]
ASK = "我应该怎么讲？"


def populate(c, shelf, root):
    c.put(SETTINGS, json=CONFIG).raise_for_status()
    shelf.seed(c, root)
    p = c.get(shelf.path).raise_for_status().json()
    trial = next(s for s in p["sources"] if HIT in s["text"])
    assert trial["text"] == md(2, 6750) and trial["text"].index(HIT) > 5760
    return p, {k: trial[k] for k in ("id", "kind", "text")}


def only_trial(packet, trial):
    assert packet["sources"] == [trial]
    assert not packet.get("questions") and not packet.get("question")
    assert not packet.get("understanding") and "只限原件" not in str(packet)


def test_unrecorded_and_one_time_sources_do_not_imply_removal():
    old, new, fragment, memory, message = (uid() for _ in range(5))
    refs = [old, message, fragment, memory, "answer:" + uid(), "excerpt_" + message + "_0_5"]
    turns = [
        dict(role="user", id=message),
        dict(role="assistant", id=uid(), source_ids=None),
        dict(role="assistant", id=uid(), source_ids=refs),
    ]
    q = dict(
        turns=turns,
        memories=[dict(id=memory, active=True)],
        fragments=[dict(id=fragment, active=True)],
        blocked_turns=[message],
    )
    p = dict(interview=[], questions=[q], sources=[dict(id=old), dict(id=new)])
    _mark_unavailable_inputs(p)
    assert not any("source_unavailable" in t for t in turns)
    q["memories"][0]["active"] = False
    _mark_unavailable_inputs(p)
    assert [t.get("source_unavailable") for t in turns] == [None, None, True]


def test_only_replies_with_unavailable_direct_sources_are_marked_on_reopen(tmp_path):
    # 三次回复字面相同，只有实际读过失效资料的两次应有标记。
    model = Model(*[dict(reply="可以讨论押金核对流程。") for _ in range(3)])
    with open_client(tmp_path, model) as c:
        p = setup(c)
        key = uuid4().hex
        path = "/api/v1/library/" + key
        note = dict(revision=0, kind="note", title="门店细则", body="核对押金。其余不选。")
        c.put(path, json=note).raise_for_status()
        p = edit(c, p, "link", library_id=key, library_revision=1, text="核对押金。")
        base, extra, linked = p["sources"]
        p = task(c, p, "chat", message=ASK, source_ids=[linked["id"]])
        p = edit(c, p, "question", text="押金核对流程？")
        for source in (base, extra):
            p = task(c, p, "chat", p["current_id"], message=ASK, source_ids=[source["id"]])
        entry, turns = p["interview"], p["questions"][0]["turns"]
        assert not any("source_unavailable" in t for t in entry + turns)
        c.put(path, json=note | dict(revision=1, body="修改口径。")).raise_for_status()
        fresh = c.get(endpoint(p)).json()
        assert fresh["interview"] == [entry[0], entry[1] | dict(source_unavailable=True)]
        assert fresh["questions"][0]["turns"] == turns
        p = edit(c, fresh, "remove", source_id=linked["id"])
        p = edit(c, p, "amend", source_id=extra["id"], text="分工有变。")
    with open_client(tmp_path, model) as c:
        saved = c.get(endpoint(p)).json()
        assert saved["interview"] == fresh["interview"]
        assert saved["questions"][0]["turns"] == [
            *turns[:3],
            turns[3] | dict(source_unavailable=True),
        ]
        assert len(model.sent) == 3


def test_explicit_added_reference_preserves_question_and_checks_scope(tmp_path):
    model = Model(dict(reply="我们先练这个问题。"), dict(reply="你怎样判断是否需要退款？"))
    with open_client(tmp_path, model) as c:
        question = "预约过期怎么处理？"
        p = edit(c, setup(c), "question", text=question)
        qid = p["current_id"]
        p = task(c, p, "chat", qid, message="我先核对预约记录。")
        key = uuid4().hex
        quote = "改期已经登记，保留原预约号。"
        note = dict(revision=0, kind="note", title="北堤分铺履约细则", body=quote + "未选内容。")
        c.put("/api/v1/library/" + key, json=note).raise_for_status()
        p = edit(c, p, "link", library_id=key, library_revision=1, text=quote)
        linked = p["sources"][-1]["id"]
        message = "参考刚才关联的流程笔记，提醒我一个值得准备的追问。"
        _, base = preview(c, p, "chat", qid, message=message)
        assert quote not in str(base) and "我先核对预约记录。" in str(base)
        args = dict(message=message, added_reference_id=linked)
        req, extra = preview(c, p, "chat", qid, **args)
        assert extra["question"] == base["question"] == question
        assert [s for s in extra["sources"] if s["id"] != linked] == base["sources"]
        assert [s["text"] for s in extra["sources"] if s["kind"] == "reference"] == [quote]
        assert "未选内容" not in str(extra)
        # 预览后不可偷换追加范围。本人明示的只用、其他条目来源和主动梳理也不混入。
        post(c, endpoint(p, "/run"), req | {"added_reference_id": None}, 409)
        preview(c, p, "chat", qid, source_ids=[p["sources"][0]["id"]], status=422, **args)
        preview(c, p, "chat", summarize=True, added_reference_id=linked, status=422)
        for invalid in (
            dict(message="只参考这份简历", added_reference_id=linked),
            dict(message=message, added_reference_id=uid()),
            dict(message=message, added_reference_id=p["sources"][0]["id"]),
        ):
            action = dict(mode="prep_chat", revision=p["revision"], question_id=qid)
            blocked = post(c, endpoint(p, "/preview"), action | invalid)
            assert blocked["needs_selection"] and not blocked.get("token")
        assert len(model.sent) == 1
        p = task(c, p, "chat", qid, **args)
        assert len(model.sent) == 2 and model.sent[-1]["question"] == question
        assert quote in str(model.sent[-1]) and "未选内容" not in str(model.sent[-1])
        p = edit(c, p, "remove", source_id=linked)
        turns = p["questions"][0]["turns"]
        assert [t.get("source_unavailable") for t in turns] == [None, None, None, True]


def test_automatic_scope_long_notes_and_explicit_overflow(tmp_path):
    shelf = Shelf()
    with open_client(tmp_path, shelf.mock) as c:
        p, trial = populate(c, shelf, tmp_path)
        request, shown = preview(c, p, "chat", message=seed["TASK"])
        only_trial(shown, trial)
        p = post(c, endpoint(p, "/run"), request)
        assert shelf.calls[0]["sources"] == [seed["small"](trial)]

        # 原 trace.json 第 17、21 步分别为 57,755 字符和 422。无需读取旧工作区。
        docs = {d["name"]: d["id"] for d in c.get("/api/v1/workspace").json()["files"]}
        for i, before in ((6, "57755"), (7, "HTTP 422")):
            p = edit(
                c,
                p,
                "link",
                library_file=True,
                library_revision=0,
                library_id=docs[seed["TITLES"][i] + ".md"],
                text=md(i, 6750),
            )
            request, shown = preview(c, p, "chat", message=ASK)
            print(f"{i + 1} 份笔记，旧 {before}，新 {shown['characters']} 字符")
            texts = {s["text"] for s in shown["sources"]}
            extra = next(s["text"] for s in p["sources"] if s["kind"] == "supplement")
            assert {md(-1, 4350), extra} <= texts
            assert texts.isdisjoint(s["text"] for s in p["sources"] if s.get("library_file"))
            assert not any(s["kind"] == "entry_assistant" for s in shown["sources"])
            assert request["token"] and not shown.get("over_limit")
            assert 4350 <= shown["characters"] < 57755 - 6 * 6750

        all_ids = [s["id"] for s in p["sources"] if not s.get("link_only")]
        action = dict(
            mode="prep_chat",
            revision=p["revision"],
            message=ASK,
            source_ids=all_ids,
            include_context=True,
        )
        full = post(c, endpoint(p, "/preview"), action)
        assert full["over_limit"] and full["characters"] > 60000
        assert set(all_ids) <= {s["id"] for s in full["sources"]}
        if full.get("token"):
            data = dict(action, token=full["token"], request_id=full["request_id"], confirm=True)
            post(c, endpoint(p, "/run"), data, 409)
        request, reduced = preview(c, p, "chat", message=ASK, source_ids=[trial["id"]])
        only_trial(reduced, trial)
        assert request["token"] and not reduced.get("over_limit") and len(shelf.calls) == 1


def test_exact_scope_isolated_from_context_and_bound_to_preview(tmp_path):
    def note_fact(data):
        fact = dict(
            kind="context",
            text=HIT,
            evidence=[dict(source=data["sources"][0]["id"], quote=HIT)],
        )
        return dict(reply=HIT, understanding=dict(facts=[fact], suggestions=[]))

    model = Model(dict(reply="之前的回答", understanding=summary("message", CLAIM)), note_fact)
    with open_client(tmp_path, model) as c:
        p, trial = populate(c, Shelf(), tmp_path)
        p = task(c, p, "chat", message=CLAIM)
        p = edit(c, p, "question", text="之前的题目是什么？")
        assert p["understanding"]["facts"] and p["questions"] and p["interview"]
        selection = dict(source_ids=[trial["id"]])
        for options in (dict(message=seed["TASK"]), dict(summarize=True, **selection)):
            _, shown = preview(c, p, "chat", **options)
            only_trial(shown, trial)
        unclear = dict(mode="prep_chat", revision=p["revision"], message="只参考那份笔记。")
        choice = post(c, endpoint(p, "/preview"), unclear)
        assert choice["needs_selection"] and not choice["sources"] and not choice.get("token")
        for message in ("只用两句话概括我的分工。", "我只用了半小时。这点该怎么讲？"):
            _, ordinary = preview(c, p, "chat", message=message)
            assert "question" not in ordinary and not ordinary.get("needs_selection")
            assert any(s["kind"] == "project" for s in ordinary["sources"])
        _, excerpt = preview(c, p, "chat", message=ASK, source_excerpt=HIT, **selection)
        only_trial(excerpt, trial | {"text": HIT})
        stitched = HIT + seed["OLD"]
        preview(c, p, "chat", message=ASK, source_excerpt=stitched, status=422, **selection)
        for change in (
            dict(source_ids=[p["sources"][0]["id"]]),
            dict(include_context=True),
            dict(source_excerpt=HIT),
        ):
            request, _ = preview(c, p, "chat", message=ASK, **selection)
            post(c, endpoint(p, "/run"), request | change, 409)
        p = task(c, p, "chat", message=ASK, **selection)
        only_trial(model.sent[-1], trial)
        assert {CLAIM, HIT} <= {fact["text"] for fact in p["understanding"]["facts"]}
        assert CLAIM not in str(model.sent[-1]) and "之前的回答" not in str(model.sent[-1])

        note = next(s for s in p["sources"] if s["text"] == seed["OLD"])
        request, _ = preview(c, p, "chat", message=ASK, source_ids=[note["id"]])
        c.put(
            "/api/v1/library/" + note["library_id"],
            json=dict(kind="note", title=note["library_title"], revision=1, body=seed["NEW"]),
        ).raise_for_status()
        stopped = post(c, endpoint(p, "/run"), request, 409)
        assert stopped["code"] == "reference_changed_before_send"
        assert note["library_title"] in stopped["detail"] and "未发送" in stopped["detail"]
        assert "code" not in post(c, endpoint(p, "/run"), request, 409)
        foreign = post(c, PREP, create_body())["sources"][0]
        bookmark = next(s for s in p["sources"] if s.get("link_only"))
        for invalid, status in ((foreign, 422), (bookmark, 422), (note, 409)):
            ids = [trial["id"], invalid["id"]]
            preview(c, p, "chat", message=ASK, source_ids=ids, status=status)
        assert len(model.sent) == 2
