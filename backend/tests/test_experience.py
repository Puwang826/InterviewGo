"""从工作台 HTTP 入口验证真实事务、重开、授权和模拟模型发送内容。"""

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from uuid import uuid4

import httpx
import pytest

from tests.test_models import open_client
from tests.test_prep import PREP, create_body, edit, endpoint, post, preview, setup

ROLE = "查询重试是我做的"
GAP = "退款超时我还没想清"
TEXT = ROLE + "，" + GAP + "。"
QUESTION = "退款超时后如何确认？"
API = "/api/v1/assistant"


def proposal(**fields):
    return dict(notes=[], changes=[], main=[], guide=None, tip=None, review=[]) | fields


def extract(source="s1"):
    return [
        dict(ref="n1", kind="personal", source=source, quote=ROLE),
        dict(ref="n2", kind="difficulty", source=source, quote=GAP),
    ]


def discuss(*refs):
    return {"reply": "如果退款成功但回调晚到，怎样确认结果？", "used_refs": list(refs)}


class Model:
    def __init__(self, *queue):
        self.queue = list(queue)
        self.sent = []
        self.instructions = []

    def __call__(self, request):
        assert "authorization" not in request.headers
        message = json.loads(request.content)
        body = json.loads(message["messages"][1]["content"])
        self.instructions.append(message["messages"][0]["content"])
        self.sent.append(body)
        result = self.queue.pop(0)
        if callable(result):
            result = result(body)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(result)}}],
                "usage": {"prompt_tokens": 71, "completion_tokens": 19},
            },
        )


def initial(c):
    return edit(c, setup(c), "question", text=QUESTION)


def pre(c, p, **opts):
    return preview(
        c, p, "discuss", p["current_id"], with_experience=True, **(dict(style="followup") | opts)
    )


def run(c, p, **opts):
    data, _ = pre(c, p, **opts)
    return post(c, endpoint(p, "/run"), data)


def change(c, p, index, action, **opts):
    q = p["questions"][0]
    return edit(
        c, p, "fragment", q["id"], memory_id=q["fragments"][index]["id"], action=action, **opts
    )


def lookup(c):
    data = post(c, API + "/preview", {"message": "接着那道退款题聊", "scope": "resume_question"})
    return post(
        c, API + "/select", {"request_id": data["request_id"], "ref": data["candidates"][0]["ref"]}
    )


@pytest.mark.parametrize("from_home", [True, False])
def test_unmarked_history_project_home_prep_restart_and_no_return(tmp_path, from_home):
    model = Model(
        {"reply": "先想一想。", "used_memory": None},
        proposal(notes=extract(), main=["n1"], guide="n2"),
        discuss("m1", "m2"),
    )
    with open_client(tmp_path, model) as c:
        p = initial(c)
        first, _ = preview(c, p, "discuss", p["current_id"], style="together", message=TEXT)
        p = post(c, endpoint(p, "/run"), first)
        data, shown = pre(c, p)
        assert shown["max_calls"] == 2 and shown["experience"][0]["text"] == TEXT
        assert len(model.sent) == 1
        p = post(c, endpoint(p, "/run"), data)
        q = p["questions"][0]
        assert [x["text"] for x in q["turns"][-1]["adopted"]] == [ROLE, GAP]
        assert q["turns"][-1]["sent_count"] == 2
        assert model.sent[-1]["memories"][1]["quote"] == GAP
        assert "仅当实际采用 guide" in model.instructions[-1]
        for packet in model.sent[-2:]:
            assert p["id"] not in str(packet) and q["id"] not in str(packet)
        if from_home:
            assert lookup(c)["question_id"] == q["id"]
        p = change(c, p, 1, "resolve")
    with open_client(tmp_path, model) as c:
        if not from_home:
            assert lookup(c)["question_id"] == q["id"]
        restored = c.get(endpoint(p)).json()
        assert restored["revision"] == p["revision"]
        assert len(model.sent) == 3
        assert restored["last_experience_request"] == data["request_id"]
        status = c.get(endpoint(p, "/receipt/" + data["request_id"])).json()
        assert status["status"] == "saved"
        assert len({r["id"] for r in status["calls"]}) == 2
        assert all(r["input_tokens"] == 71 for r in status["calls"])
        model.queue.extend([proposal(main=["s1"]), discuss()])
        p = run(c, restored, style="explain")
        assert model.sent[-2]["purpose"] == "project"
        assert GAP not in str(model.sent[-2:]) and ROLE in str(model.sent[-1])
        assert "未提供此前的困难证据" in model.instructions[-1]
        assert "不能推断其余工作由他人承担" in model.instructions[-1]
        last = p["questions"][0]["turns"][-1]
        assert last["sent_count"] == 1 and last["adopted"] == []
        _, legacy = preview(c, p, "discuss", q["id"], style="explain", use_history=True)
        assert GAP not in str(legacy) and "回调晚到" not in str(legacy)
        _, draft = preview(c, p, "answer", q["id"])
        assert GAP not in str(draft) and ROLE in str(draft)


def seed(c, model):
    model.queue.extend([proposal(notes=extract()), discuss()])
    return run(c, initial(c), message=TEXT)


# R47 首轮三份合成输入。测试不依赖外部报告，回复仅为模拟，不据此评估模型语义。
ROAD = "路测设备会短暂离线。采集端重连后按批补传带采样时间的温度读数，服务端生成日曲线。"
CURVE = "离线补传时怎样避免日曲线失真？"
FOLLOW_GOAL = "结合我之前的困难和实际分工，换个条件追问一句，简短说明为什么这样问，不给答案。"


@pytest.mark.parametrize(
    "project,question,message,reply",
    [
        (
            "地方博物馆巡展，团队需要在换展当天完成展柜交接并重新开放。",
            "如何说明换展当天的交接安排？",
            "展品估值由保险顾问负责。我只核对封签流水号。我卡在借展方代表迟到时，怎样安排双人见证。",
            "你只核对封签流水号。代表迟到是实际发生过的情况，还是预想中的情况？",
        ),
        (
            ROAD,
            CURVE,
            "我写了批次校验器。设备时钟校准由硬件组负责。我还没想清跨午夜的迟到读数应该算在哪一天。"
            "改用双时钟只是我事后的设想，实际没有上线。",
            "你写了批次校验器。它在哪个环节运行？",
        ),
    ],
)
def test_first_discussion_without_handwritten_memory(tmp_path, project, question, message, reply):
    model = Model({"reply": reply})
    with open_client(tmp_path, model) as c:
        p = edit(c, setup(c, project=project, supplement=""), "question", text=question)
        data, shown = preview(
            c,
            p,
            "discuss",
            p["current_id"],
            style="together",
            message=message,
            goal="先一起梳理，不要替我补经历。",
        )
        result = post(c, endpoint(p, "/run"), data)
        turns = result["questions"][0]["turns"]
        assert [t["text"] for t in turns] == [message, reply]
        assert turns[1]["used_memory"] is None
        (body,) = model.sent
        (instruction,) = model.instructions
        assert body["message"] == message and body["sources"] == shown["sources"]
        assert "memory_id" not in body and "used_memory" not in instruction
        assert "部署位置" in instruction and "问本人核实" in instruction
        assert "用户没表达过的观点" in instruction and "资格要求" in instruction
        assert "每句都提供实质信息" in instruction
        assert shown["characters"] == len(instruction) + len(
            json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        )
        post(c, endpoint(p, "/run"), data, 409)
        assert len(model.sent) == 1


@pytest.mark.parametrize("refs", [[], None, ["guide"]])
def test_no_previous_evidence_uses_generic_variant_and_requires_empty_receipt(tmp_path, refs):
    reply = {"reply": "无法确认你之前的困难和实际分工。若补传跨过午夜，应如何划分日期？"}
    if refs is not None:
        reply["used_refs"] = refs
    model = Model(reply)
    with open_client(tmp_path, model) as c:
        p = edit(c, setup(c, project=ROAD, supplement=""), "question", text=CURVE)
        data, shown = pre(c, p, goal=FOLLOW_GOAL)
        assert shown["max_calls"] == 1 and not shown["experience"]
        post(c, endpoint(p, "/run"), data, 200 if refs == [] else 502)
        (body,) = model.sent
        (instruction,) = model.instructions
        assert body["goal"] == FOLLOW_GOAL and body["memories"] == []
        assert "无法确认之前的困难和实际分工" in instruction
        assert "通用变式" in instruction and "点明上次卡点" not in instruction
        assert "used_refs 必填" in instruction and "部署位置" in instruction
        assert shown["characters"] == len(instruction) + len(
            json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        )
        turns = c.get(endpoint(p)).json()["questions"][0]["turns"]
        if refs == []:
            assert turns[-1]["adopted_count"] == turns[-1]["sent_count"] == 0
        else:
            assert not turns


@pytest.mark.parametrize("kind", ["difficulty", "method"])
def test_current_guide_does_not_imply_past_difficulty(tmp_path, kind):
    quote = GAP if kind == "difficulty" else "从失败情境入手比较好理解"
    note = dict(ref="n1", kind=kind, source="s1", quote=quote)
    model = Model(proposal(notes=[note], guide="n1"), discuss("m1"))
    with open_client(tmp_path, model) as c:
        p = run(c, initial(c), message=quote)
        assert len(model.sent) == 2
        assert "未提供此前的困难证据" in model.instructions[-1]
        assert model.sent[-1]["memories"][0]["purpose"] == "guide"
        assert p["questions"][0]["turns"][-1]["adopted_count"] == 1


def test_approved_corrections_take_precedence_on_this_turn_and_after_restart(tmp_path):
    # 旧项目补充原样保留。只有获准的新归属可以取代它，同次新增的其他事实不是更正。
    old = "我负责这次广告投放。"
    habit = "以后练项目分工题，请先让我自己答完，再点评，别一开始就示范。"
    team = "广告投放从头到尾都是外部代理商做的。"
    own = "我只设计了那份询问缺席原因的问卷。"
    proof = "把我上次说反的职责更正一下。" + team
    original = "这次招生的广告投放由我负责。"
    first = proposal(
        notes=[
            dict(ref="n1", source="s1", kind="personal", quote=old),
            dict(ref="n2", source="s1", kind="preference", quote=habit),
        ],
        main=["n1"],
    )
    fix = proposal(
        notes=[
            dict(ref="n1", source="s1", kind="team", quote=team),
            dict(ref="n2", source="s1", kind="personal", quote=own),
        ],
        changes=[dict(action="correct", target="s2", source="s1", quote=proof, replacement="n1")],
        main=["n1", "n2"],
    )
    model = Model(first, discuss("m1"), fix, {"reply": own + team, "used_refs": ["m2", "m1"]})
    with open_client(tmp_path, model) as c:
        p = edit(
            c,
            setup(c, project="夜校活动组做了渠道推广与缺席原因调研。", supplement=original),
            "question",
            text="从吸引报名到了解缺席原因，你和合作方各自做了什么？",
        )
        p = run(c, p, style="together", message=old + habit)
        assert "corrected_refs" not in model.sent[-1]
        assert "保存状态由应用提交后的回执单独展示" in model.instructions[-1]
        p = run(
            c,
            p,
            goal="今天破例直接用两句话讲清分工，不用等我试答，别再追问。",
            message="刚核对了交接单，" + proof + own,
        )
        assert model.sent[-1]["corrected_refs"] == ["m1"]
        assert "优先于 style" in model.instructions[-1]
        assert "句数和字数" in model.instructions[-1]
        assert "不能推断其余工作由他人承担" in model.instructions[-1]
        assert "各用一句，可直接沿用本人原话" in model.instructions[-1]
        assert [m["quote"] for m in model.sent[-1]["memories"]] == [team, own]
        assert p["questions"][0]["turns"][-1]["text"] == own + team
        assert "不回顾更正过程" in model.instructions[-1]
        assert habit not in str(model.sent[-1]["memories"])
        assert old not in str(model.sent[-1])
        assert p["sources"][1]["text"] == original

    def personalize(packet):
        refs = {s["text"]: s["ref"] for s in packet["sources"]}
        assert set(refs) == {team, own, habit}
        return proposal(main=[refs[own], refs[team]], guide=refs[habit])

    with open_client(tmp_path, model) as c:
        p = c.get(endpoint(p)).json()
        options = dict(personalize=True, style="together", goal="按我平常的练法，换个情境。")
        model.queue.extend([personalize, discuss("m1", "m3")])
        data, _ = pre(c, p, **options)
        post(c, endpoint(p, "/run"), data, 502)
        post(c, endpoint(p, "/run"), data, 409)
        assert c.get(endpoint(p)).json()["revision"] == p["revision"]
        model.queue.extend([personalize, discuss("m1", "m2", "m3")])
        p = run(c, p, **options)
        body = model.sent[-1]
        assert body["corrected_refs"] == ["m2"] and body["memories"][1]["quote"] == team
        assert [(m["ref"], m["purpose"]) for m in body["memories"]] == [
            ("m1", "main"),
            ("m2", "main"),
            ("m3", "guide"),
        ]
        assert body["sources"][1]["text"] == original
        assert "更正优先于 sources" in model.instructions[-1]
        assert "不示范" in model.instructions[-1]
        assert "互换双方职责" in model.instructions[-1]
        assert "不能只改名称" in model.instructions[-1]
        assert all(s not in str(body) for s in (old, proof, p["id"], p["current_id"]))
        assert p["questions"][0]["turns"][-1]["adopted_count"] == 3
        assert len(model.sent) == 8
        key = p["current_id"]
        _, only = preview(c, p, "answer", key, materials_only=True)
        assert [s["kind"] for s in only["sources"]] == ["project", "supplement"]
        data, shown = preview(c, p, "answer", key)
        assert [s["text"] for s in shown["sources"] if s["kind"] == "corrected_team"] == [team]
        assert own in str(shown) and old not in str(shown) and habit not in str(shown)
        assert proof not in str(shown) and team not in str(only)
        model.queue.append(draft_from("supplement"))
        p = post(c, endpoint(p, "/run"), data)
        assert p["questions"][0]["draft"]["needs_review"]
        assert "早期项目说明与补充不能推翻更正" in model.instructions[-1]
        p = edit(c, p, "discard", key)
        model.queue.append(draft_from("corrected_team"))
        p = post(c, endpoint(p, "/run"), preview(c, p, "answer", key)[0])
        assert not p["questions"][0]["draft"]["needs_review"]
        assert p["sources"][1]["text"] == original


def test_manual_correction_only_marks_selected_current_assignment(tmp_path):
    model = Model(proposal(notes=extract()), discuss())
    with open_client(tmp_path, model) as c:
        p = edit(c, setup(c, project=ROAD, supplement=""), "question", text=CURVE)
        p = run(c, p, message=TEXT)
        new = "我实际只做了回放验证。"
        p = change(c, p, 0, "correct", text=new)
        p = change(c, p, 1, "resolve")
        model.queue.extend([proposal(), discuss(), proposal(main=["s1"]), discuss("m1")])
        p = run(c, p)
        assert model.sent[-1]["memories"] == [] and "corrected_refs" not in model.sent[-1]
        run(c, p, goal="按更正后的本人工作换个条件再练一题，别再练已解决的问题。")
        assert model.sent[-1]["corrected_refs"] == ["m1"]
        assert model.sent[-1]["memories"][0]["quote"] == new
        assert all(x not in str(model.sent[-4:]) for x in (ROLE, GAP))
        p = c.get(endpoint(p)).json()
        _, shown = preview(c, p, "answer", p["current_id"])
        assert [s["text"] for s in shown["sources"] if s["kind"] == "corrected_personal"] == [new]
        assert ROLE not in str(shown) and GAP not in str(shown)
        assert (
            "唯一主考点" in model.instructions[-1] and "只问一个具体问题" in model.instructions[-1]
        )


ACT = "我逐帧比对了录像和地感线圈的记录。"
PUZZLE = "两辆车紧跟时我还分不清先漏了哪一辆。"


def partial(c, model, text, known, kind, style="together"):
    project = setup(c, project="停车场对驶入车辆做人工抽核，记录设备读数异常。", supplement="")
    p = edit(c, project, "question", text="入口识别漏记时怎样排查？")
    model.queue.extend(
        [
            {"reply": "先说说你能核实的记录。", "used_memory": None},
            proposal(notes=[dict(ref="n1", source="s1", kind=kind, quote=known)]),
            discuss(),
        ]
    )
    p = post(
        c,
        endpoint(p, "/run"),
        preview(c, p, "discuss", p["current_id"], style=style, message=text)[0],
    )
    return run(c, p)


def test_partial_discussion_is_available_to_draft_and_next_analysis_after_restart(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        p = partial(c, model, ACT + PUZZLE, PUZZLE, "difficulty")
        assert model.sent[-1]["memories"] == []
    with open_client(tmp_path, model) as c:
        p = c.get(endpoint(p)).json()
        key = p["current_id"]
        _, only = preview(c, p, "answer", key, materials_only=True)
        assert [s["kind"] for s in only["sources"]] == ["project"]
        _, legacy = preview(c, p, "discuss", key, style="together", use_history=True)
        assert ACT not in str(legacy) and PUZZLE not in str(legacy)
        data, seen = preview(c, p, "answer", key)
        (snippet,) = (s for s in seen["sources"] if s["kind"] == "unreviewed")
        assert snippet["text"] == ACT and PUZZLE not in str(seen)
        assert len(model.sent) == 3
        model.queue.append({"draft": ACT, "evidence": [dict(source=snippet["id"], quote=ACT)]})
        p = post(c, endpoint(p, "/run"), data)
        draft = p["questions"][0]["draft"]
        assert not draft["needs_review"] and draft["evidence"][0]["source"].startswith("excerpt_")
        assert "部分满足" in model.instructions[-1] and "不武断二分" in model.instructions[-1]
        assert "现有材料无法确认" in model.instructions[-1]
        assert "excerpt_" not in str(model.sent[-1])
        data, seen = pre(c, p, style="explain")
        assert {s["text"] for s in seen["experience"]} == {ACT, PUZZLE}
        ref = next(s["id"] for s in seen["experience"] if s["text"] == ACT)
        model.queue.extend(
            [
                proposal(
                    notes=[dict(ref="n1", source=ref, kind="personal", quote=ACT)], main=["n1"]
                ),
                discuss("m1"),
            ]
        )
        p = post(c, endpoint(p, "/run"), data)
        assert model.sent[-1]["memories"] == [
            dict(ref="m1", purpose="main", kind="personal", quote=ACT)
        ]
        q = p["questions"][0]
        assert q["unprocessed"] == [] and q["draft"]["needs_review"]
        assert {f["text"] for f in q["fragments"]} == {ACT, PUZZLE}
        assert q["turns"][0]["text"] == ACT + PUZZLE
        assert q["turns"][-1]["adopted"][0]["text"] == ACT


@pytest.mark.parametrize("action", ["delete", "disable", "resolve", "correct"])
def test_no_raw_fallback_from_partially_retired_turn(tmp_path, action):
    model = Model()
    with open_client(tmp_path, model) as c:
        p = partial(c, model, ACT + PUZZLE, PUZZLE, "difficulty")
        data, before = pre(c, p)
        assert ACT in str(before["experience"])
        update = {"text": "我不确定哪个入口"} if action == "correct" else {}
        p = change(c, p, 0, action, **update)
        post(c, endpoint(p, "/run"), data, 409)
        _, seen = pre(c, p)
        _, draft = preview(c, p, "answer", p["current_id"])
        for rendered in (seen, draft):
            assert ACT not in str(rendered) and PUZZLE not in str(rendered)
        assert len(model.sent) == 3


@pytest.mark.parametrize(
    ("style", "text"),
    [
        ("try", ACT + PUZZLE),
        ("together", "我逐帧比对过录像，" + PUZZLE),
    ],
)
def test_no_unprocessed_fallback_for_trial_or_same_sentence(tmp_path, style, text):
    model = Model()
    with open_client(tmp_path, model) as c:
        p = partial(c, model, text, PUZZLE, "difficulty", style)
        _, seen = pre(c, p)
        _, draft = preview(c, p, "answer", p["current_id"])
        assert "逐帧" not in str(seen) + str(draft) and PUZZLE not in str(draft)


def test_partial_preserves_remaining_difficulty_without_calling_it_personal_work(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        p = partial(c, model, PUZZLE + ACT, ACT, "personal")
        _, seen = pre(c, p)
        kinds = {s["text"]: s["kind"] for s in seen["experience"]}
        assert kinds == {ACT: "personal", PUZZLE: "user"}
        _, draft = preview(c, p, "answer", p["current_id"])
        assert {s["text"]: s["kind"] for s in draft["sources"][1:]} == {
            ACT: "user",
            PUZZLE: "unreviewed",
        }


@pytest.mark.parametrize("forged", [None, "m4", "guide", "m0", "p4"])
def test_role_and_coaching_refs_use_only_numbers_assigned_before_sending(tmp_path, forged):
    team = "设备时钟校准由硬件组负责。"
    role = "我写了批次校验器。"
    gap = "我还没想清跨午夜的迟到读数应该算在哪一天。"
    notes = [
        dict(ref=f"n{i}", source="s1", kind=kind, quote=text)
        for i, (kind, text) in enumerate(
            [("personal", role), ("team", team), ("difficulty", gap)], 1
        )
    ]
    model = Model(
        {"reply": "先梳理分工。"},
        proposal(notes=notes, main=["n1", "n2"], guide="n3"),
        discuss("m1", "m2", forged or "m3"),
    )
    with open_client(tmp_path, model) as c:
        p = edit(c, setup(c, project=ROAD, supplement=""), "question", text=CURVE)
        p = post(
            c,
            endpoint(p, "/run"),
            preview(c, p, "discuss", p["current_id"], style="together", message=role + team + gap)[
                0
            ],
        )
        data, shown = pre(c, p, goal=FOLLOW_GOAL)
        post(c, endpoint(p, "/run"), data, 502 if forged else 200)
        assert shown["sources"] and all(s["id"] for s in shown["sources"])
        assert model.sent[-1]["sources"] == [
            {"kind": s["kind"], "text": s["text"]} for s in shown["sources"]
        ]
        assert "sources 是原始材料" in model.instructions[-1]
        assert [(m["ref"], m["purpose"]) for m in model.sent[-1]["memories"]] == [
            ("m1", "main"),
            ("m2", "main"),
            ("m3", "guide"),
        ]
        saved = c.get(endpoint(p)).json()
        if forged:
            assert saved["revision"] == p["revision"] and not saved["questions"][0]["fragments"]
            post(c, endpoint(p, "/run"), data, 409)
        else:
            answer = saved["questions"][0]["turns"][-1]
            uses = answer["adopted"]
            with closing(sqlite3.connect(tmp_path / "workspace" / "app.sqlite")) as db:
                (local_ids,) = db.execute(
                    "SELECT source_ids FROM prep_turn WHERE id=?", (answer["id"],)
                ).fetchone()
            assert json.loads(local_ids) == [s["id"] for s in shown["sources"]]
            assert [(u["text"], u["effect"]) for u in uses] == [
                (role, "personal"),
                (team, "team"),
                (gap, "followup"),
            ]
        assert len(model.sent) == 3


@pytest.mark.parametrize("action", ["resolve", "delete", "disable", "correct"])
def test_conversational_change_and_replay(tmp_path, action):
    model = Model()
    with open_client(tmp_path, model) as c:
        p = seed(c, model)
        correction = "我没想清楚的是回调签名" if action == "correct" else "请更新刚才的卡点"
        fixing = action == "correct"
        notes = [dict(ref="n1", source="s1", kind="difficulty", quote=correction)] if fixing else []
        model.queue.append(
            proposal(
                notes=notes,
                changes=[
                    dict(
                        action=action,
                        target="s3",
                        source="s1",
                        quote=correction,
                        replacement="n1" if fixing else None,
                    )
                ],
            )
        )
        data, shown = pre(c, p, memory_only=True, style="together", message=correction)
        assert shown["sources"] == [] and shown["max_calls"] == 1
        updated = post(c, endpoint(p, "/run"), data)
        assert updated["memory_result"]["changed"] == 1
        assert len(model.sent) == 3 and "项目原文" not in str(model.sent[-1])
        replay = post(c, endpoint(p, "/run"), data)
        assert replay["memory_result"]["status"] == "already_applied"
        post(c, endpoint(p, "/run"), data | {"message": "changed"}, 409)
        _, shown = pre(c, updated)
        assert GAP not in str(shown)
        assert (correction in str(shown)) == fixing
        assert ROLE in str(shown)
        assert len(model.sent) == 3


@pytest.mark.parametrize("race", ["revoke", "correct"])
@pytest.mark.parametrize("stage", ["memory", "discussion"])
def test_late_model_cannot_overwrite_changes(tmp_path, race, stage):
    entered, release = Event(), Event()
    model = Model()

    def wait(_):
        entered.set()
        assert release.wait(timeout=20)
        return proposal() if stage == "memory" else discuss()

    async def handle(request):
        return await asyncio.to_thread(model, request)

    with open_client(tmp_path, handle) as c, ThreadPoolExecutor(1) as pool:
        p = seed(c, model)
        model.queue.extend([wait] if stage == "memory" else [proposal(), wait])
        data, _ = pre(c, p)
        task = pool.submit(c.post, endpoint(p, "/run"), json=data)
        try:
            assert entered.wait(timeout=20)
            if race == "correct":
                p = change(c, p, 1, "correct", text="我暂时没搞懂订单撤销")
            else:
                post(c, endpoint(p, "/revoke"), {k: data[k] for k in ("token", "request_id")})
        finally:
            release.set()
        assert task.result().status_code == 409
        after = c.get(endpoint(p)).json()
        assert after["revision"] == p["revision"]
        post(c, endpoint(p, "/run"), data, 409)
        receipt = c.get(endpoint(p, "/receipt/" + data["request_id"])).json()
        assert receipt["status"] == "unknown"
        assert len(model.sent) == (3 if stage == "memory" else 4)


@pytest.mark.parametrize("invalid", [{"reply": "无回执"}, discuss("m1", "m1"), discuss("unknown")])
def test_bad_adoption_commits_nothing(tmp_path, invalid):
    model = Model(proposal(notes=extract(), main=["n1"]), invalid)
    with open_client(tmp_path, model) as c:
        p = initial(c)
        data, _ = pre(c, p, message=TEXT)
        post(c, endpoint(p, "/run"), data, 502)
        post(c, endpoint(p, "/run"), data, 409)
        assert not c.get(endpoint(p)).json()["questions"][0]["turns"]
        assert len(model.sent) == 2


@pytest.mark.parametrize("reason", ["length", "stop"])
def test_earlier_unfinished_receipt_retains_known_usage_after_another_question(tmp_path, reason):
    sent = []

    def handle(request):
        sent.append(request)
        content = "不应展示" if len(sent) == 1 else json.dumps(discuss())
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": reason if len(sent) == 1 else "stop",
                        "message": {"content": content},
                    }
                ],
                "usage": {"prompt_tokens": 65, "completion_tokens": 24},
            },
        )

    with open_client(tmp_path, handle) as c:
        p = initial(c)
        first = p["current_id"]
        attempt, _ = pre(c, p)
        post(c, endpoint(p, "/run"), attempt, 502)
        p = edit(c, p, "question", text="缓存如何更新？")
        p = run(c, p)
        last = p["last_experience_request"]
    with open_client(tmp_path, handle) as c:
        assert c.get(endpoint(p)).json()["last_experience_request"] == last
        items = c.get(endpoint(p, "/receipts")).json()["items"]
        assert [(row["question_id"], row["operation_id"], row["status"]) for row in items] == [
            (p["current_id"], last, "saved"),
            (first, attempt["request_id"], "unknown"),
        ]
        check = "/receipt/" + items[1]["operation_id"]
        receipt = c.get(endpoint(p, check)).json()
        (call,) = receipt["calls"]
        assert call["received_at"] and (call["input_tokens"], call["output_tokens"]) == (65, 24)
        assert "不应展示" not in str(receipt) + str(items)
        other = post(c, PREP, create_body())
        assert c.get(endpoint(other, "/receipts")).json()["items"] == []
        assert c.get(endpoint(other, check)).status_code == 422
        assert len(sent) == 2


def test_manual_shared_receipt_and_no_model(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        p = seed(c, model)
        q = p["questions"][0]
        cmd = dict(
            operation_id=str(uuid4()),
            revision=p["revision"],
            op="fragment",
            memory_id=q["fragments"][1]["id"],
            question_id=q["id"],
            action="disable",
        )
        a = post(c, endpoint(p, "/edit"), cmd)
        assert a["memory_result"] == {"status": "saved", "added": 0, "changed": 1}
        replay = post(c, endpoint(p, "/edit"), cmd)
        assert replay["revision"] == a["revision"]
        assert replay["memory_result"]["status"] == "already_applied"
        receipt = c.get(endpoint(p, "/receipt/" + cmd["operation_id"])).json()
        assert receipt["status"] == "saved" and receipt["calls"] == []
        post(c, endpoint(p, "/edit"), cmd | {"action": "delete"}, 409)
        b = change(c, a, 1, "delete")
        assert len(b["questions"][0]["fragments"]) == 1
        edit(c, b, "memory", q["id"], status=422, turn_id=q["turns"][0]["id"])
        assert len(model.sent) == 2


@pytest.mark.parametrize("remove", ["withdraw", "delete"])
def test_scoped_hypothesis_evidence_withdraw_and_no_resurrection(tmp_path, remove):
    first = "换个订单场景我才理解"
    second = "对照两个失败场景帮到了我"
    guess = "举不同失败情境可能有帮助"
    model = Model(
        proposal(notes=[dict(ref="n1", kind="method", quote=first, source="s1")]),
        discuss(),
        proposal(
            notes=[dict(ref="n1", kind="method", quote=second, source="s1")],
            hypothesis=dict(
                action="propose", statement=guess, refs=["s2", "n1"], source=None, quote=None
            ),
        ),
        discuss(),
    )
    with open_client(tmp_path, model) as c:
        p = run(c, initial(c), style="together", message=first)
        assert "hypothesis" not in model.sent[0]
        data, shown = pre(c, p, style="together", message=second, allow_hypothesis=True)
        assert shown["max_calls"] == 2 and shown["hypothesis_allowed"]
        p = post(c, endpoint(p, "/run"), data)
        h = p["questions"][0]["hypothesis"]
        assert h["statement"] == guess and h["status"] == "active"
        assert {e["text"] for e in h["evidence"]} == {first, second}
        assert len(model.sent) == 4 and guess not in str(model.sent[-1])
    with open_client(tmp_path, model) as c:
        p = c.get(endpoint(p)).json()
        assert guess not in str(pre(c, p)[1])
        data, shown = pre(c, p, allow_hypothesis=True)
        assert shown["prior_hypothesis"] == guess
        if remove == "withdraw":
            p = edit(c, p, "withdraw", p["current_id"])
            expected = "withdrawn"
        else:
            p = change(c, p, 0, "delete")
            expected = "invalidated"
        post(c, endpoint(p, "/run"), data, 409)
        assert p["questions"][0]["hypothesis"]["status"] == expected
        assert guess not in str(p)
        next_data, after = pre(c, p, allow_hypothesis=True, personalize=True, style="together")
        assert not after["hypothesis_allowed"]
        model.queue.extend([proposal(), discuss()])
        post(c, endpoint(p, "/run"), next_data)
        assert "hypothesis" not in model.sent[-2] and guess not in str(model.sent[-2:])
        assert model.sent[-2]["purpose"] == "personalize"


def test_one_budget_no_extra_analysis_or_unapproved_scope(tmp_path):
    model = Model(discuss())
    with open_client(tmp_path, model) as c:
        p = initial(c)
        data, shown = pre(c, p)
        assert shown["max_calls"] == 1 and not shown["experience"]
        post(c, endpoint(p, "/run"), data | {"confirm": False}, 422)
        a, _ = pre(c, p, message=TEXT)
        post(c, endpoint(p, "/run"), a | {"allow_hypothesis": True}, 409)
        b, _ = pre(c, p)
        post(c, endpoint(p, "/run"), data)
        post(c, endpoint(p, "/run"), b, 409)
        assert len(model.sent) == 1 and "memories" in model.sent[0]


def test_no_change_receipt_and_no_auto_apply(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        p = seed(c, model)
        model.queue.append(proposal())
        data, _ = pre(c, p, memory_only=True, style="together", message="这次算了")
        result = post(c, endpoint(p, "/run"), data)
        assert result["memory_result"]["status"] == "no_change"
        assert result["revision"] == p["revision"]
        assert c.get(endpoint(p, "/receipt/" + data["request_id"])).json()["status"] == "no_change"
        assert len(model.sent) == 3


@pytest.mark.parametrize("use_model", [True, False])
def test_lookup_continuation_budget_and_explicit_reauth(tmp_path, use_model):
    model = Model()
    with open_client(tmp_path, model) as c:
        p = initial(c)
        prompt = "接着那道退款题聊，给我换个条件追问。"
        view = post(c, API + "/preview", dict(message=prompt, scope="resume_question"))
        choice = view["candidates"][0]
        if use_model:
            model.queue.append(dict(action="resume_question", refs=[choice["ref"]]))
            selected = post(c, API + "/decide", dict(request_id=view["request_id"], consent=True))
        else:
            selected = post(
                c, API + "/select", dict(request_id=view["request_id"], ref=choice["ref"])
            )
        assert selected["question_id"] == p["current_id"]
        handoff = selected["request_id"]
        data, shown = pre(c, p, lookup_request_id=handoff, message=prompt)
        assert shown["prior_calls"] == len(model.sent) == int(use_model)
        assert shown["max_calls"] == 2
        post(c, endpoint(p, "/run"), data | {"confirm": False}, 422)
        model.queue.extend([proposal(), discuss()])
        updated = post(c, endpoint(p, "/run"), data)
        assert len(model.sent) == int(use_model) + 2
        receipt = c.get(endpoint(p, "/receipt/" + data["request_id"])).json()
        assert receipt["prior_calls"] == int(use_model)
        pre(c, updated, lookup_request_id=handoff, status=409)


def draft_from(kind):
    def respond(payload):
        source = next(s for s in payload["sources"] if s["kind"] == kind)
        return {
            "draft": "先确认查询结果。",
            "evidence": [{"source": source["id"], "quote": source["text"]}],
        }

    return respond


@pytest.mark.parametrize("action", ["delete", "disable", "correct"])
def test_draft_requires_explicit_review_when_fragment_changes(tmp_path, action):
    model = Model()
    with open_client(tmp_path, model) as c:
        p = seed(c, model)
        q = p["current_id"]
        fragment = p["questions"][0]["fragments"][0]["id"]
        model.queue.extend([draft_from("user"), draft_from("user")])
        p = post(c, endpoint(p, "/run"), preview(c, p, "answer", q)[0])
        assert not p["questions"][0]["draft"]["needs_review"]
        assert fragment not in str(model.sent[-1])
        p = edit(c, p, "confirm", q, text="之前的历史稿")
        historical = p["questions"][0]["answers"][0]
        p = post(c, endpoint(p, "/run"), preview(c, p, "answer", q)[0])
        draft = p["questions"][0]["draft"]
        assert draft["evidence"][0]["source"] == fragment
        replacement = (
            dict(text="查询重试由团队完成", new_kind="team") if action == "correct" else {}
        )
        p = change(c, p, 0, action, **replacement)
        if action == "correct":
            assert p["questions"][0]["fragments"][-1]["kind"] == "team"
    with open_client(tmp_path, model) as c:
        p = c.get(endpoint(p)).json()
        now = p["questions"][0]["draft"]
        assert now["needs_review"] and now["text"] == draft["text"]
        edit(c, p, "confirm", q, status=409, text=draft["text"])
        edit(c, p, "confirm", q, status=409, text="新稿", reviewed_draft_id=historical["id"])
        p = edit(c, p, "confirm", q, text="重新核对后提交", reviewed_draft_id=draft["id"])
        assert p["questions"][0]["answers"][1] == historical
        assert p["questions"][0]["answers"][0]["text"] == "重新核对后提交"
        assert len(model.sent) == 4


@pytest.mark.parametrize("source_kind", ["user", "assistant", "project"])
@pytest.mark.parametrize("legacy", [False, True])
def test_draft_recheck_includes_unquoted_and_upstream_inputs(tmp_path, source_kind, legacy):
    model = Model({"reply": "先看看退款状态", "used_memory": None}, draft_from(source_kind))
    with open_client(tmp_path, model) as c:
        p = initial(c)
        q = p["current_id"]
        p = post(
            c, endpoint(p, "/run"), preview(c, p, "discuss", q, style="together", message=TEXT)[0]
        )
        p = edit(c, p, "memory", q, turn_id=p["questions"][0]["turns"][0]["id"], text="手写概括")
        p = post(c, endpoint(p, "/run"), preview(c, p, "answer", q)[0])
        assert not p["questions"][0]["draft"]["needs_review"]
    # 旧工作区仅有引文和当时发言的来源记录，不能凭空补齐整份草稿的发送清单。
    if legacy:
        with closing(sqlite3.connect(tmp_path / "workspace" / "app.sqlite")) as db:
            db.execute("UPDATE prep_answer SET source_ids=NULL")
            db.commit()
    with open_client(tmp_path, model) as c:
        reloaded = c.get(endpoint(p)).json()
        assert reloaded["questions"][0]["draft"]["needs_review"] == legacy
        p = edit(c, p, "resolve", q, memory_id=p["questions"][0]["memories"][0]["id"])
        assert p["questions"][0]["draft"]["needs_review"]
        edit(c, p, "confirm", q, text="不应保存", status=409)
        assert len(model.sent) == 2
