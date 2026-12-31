"""AG02 用虚构材料和模拟回包核对边界，不据此判断真实模型效果。"""

import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from app.agent.assistant.tasks import build, propose, verify


def source(n, kind, text):
    return dict(ref=f"s{n}", kind=kind, text=text)


def quote(n, text):
    return dict(ref=f"s{n}", quote=text)


def finding(area, status, text, *evidence):
    return dict(area=area, status=status, text=text, evidence=list(evidence))


def memory(item):
    return dict(kind=item["area"], text=item["text"], evidence=item["evidence"])


SOURCES = [
    source(1, "resume", "夏日书市由团队策划，简历写我负责签到和复访。"),
    source(2, "jobs", "云帆｜活动运营｜已投"),
    source(3, "jobs", "云帆｜会员运营｜待投"),
    source(4, "interview", "云帆活动运营已约二面"),
    source(5, "note", "复访提纲：样本、复访周期、样本偏差。"),
]
QUESTION = "书市的签到和复访分别由谁负责？"


def first():
    return dict(
        findings=[
            finding("goal", "inferred", "可能在看活动运营", quote(2, "活动运营｜已投")),
            finding(
                "progress",
                "known",
                "云帆活动运营已投，已约二面",
                quote(2, "活动运营｜已投"),
                quote(4, "云帆活动运营已约二面"),
            ),
            finding("experience", "known", "简历写你负责签到和复访", quote(1, "我负责签到和复访")),
            finding("coverage", "known", "已有复访提纲", quote(5, "复访提纲")),
            finding("performance", "unknown", "还无法判断能否脱稿说明样本偏差"),
        ],
        priority=dict(
            text="先分清自己在书市的具体工作",
            reason="二面可用这段经历，但需要能讲清分工",
            evidence=[quote(1, "夏日书市由团队策划"), quote(4, "活动运营已约二面")],
        ),
        question=QUESTION,
        memories=[],
    )


def test_one_call_combines_authorized_sources_and_separates_coverage_from_performance():
    sent = []
    payload = dict(sources=deepcopy(SOURCES))
    request = build("assessment", payload)
    payload["sources"].clear()
    assert request.payload == dict(sources=SOURCES, asked=[])

    async def infer(instruction, data):
        assert SOURCES[0]["text"] not in instruction
        sent.append(data)
        return first()

    result = asyncio.run(propose("assessment", request.payload, infer=infer))
    assert sent == [request.payload]
    assert result == first()


def test_inline_reuse_has_the_same_checked_result_without_copying_facts_and_quotes():
    payload = dict(sources=SOURCES)
    legacy = first()
    legacy["memories"] = [memory(f) for f in legacy["findings"][1:3]]
    compact = first()
    del compact["memories"]
    for item in compact["findings"]:
        item["reuse"] = True  # 即使误选，也不会把推测、覆盖或未知变成个人事实。
    assert verify("assessment", payload, compact) == verify("assessment", payload, legacy) == legacy
    assert verify("assessment", payload, compact | {"memories": []}) == first()


def test_inline_reuse_requires_the_same_correction_and_authorized_verbatim_evidence():
    data = dict(sources=[*SOURCES, source(6, "correction", "签到是同事负责，我只做复访。")])
    report = first()
    del report["memories"]
    report["findings"][2]["reuse"] = True
    with pytest.raises(ValueError):
        verify("assessment", data, report)
    corrected = finding("experience", "known", "你只做复访", quote(6, "我只做复访"))
    report["findings"][2] = corrected | {"reuse": True}
    report["question"] = None
    assert verify("assessment", data, report)["memories"] == [memory(corrected)]
    report["findings"][2]["evidence"] = [quote(6, "签到和复访都是我做的")]
    with pytest.raises(ValueError):
        verify("assessment", data, report)


def test_correction_reassesses_with_actual_self_report_and_drops_stale_or_unverified_proposals():
    sources = [
        *SOURCES,
        source(6, "answer", "现在想做会员运营。昨天演练时没讲清抽样偏差。"),
        source(7, "correction", "上次写错了，签到由同事负责，我只做复访分析。"),
    ]
    payload = dict(sources=sources, asked=[QUESTION])
    report = first()
    with pytest.raises(ValueError):
        verify("assessment", payload, report)
    facts = report["findings"]
    old = memory(facts[2])
    facts[0] = finding("goal", "known", "主攻会员运营", quote(6, "现在想做会员运营"))
    facts[2] = finding("experience", "known", "你只做复访分析", quote(7, "我只做复访分析"))
    facts[4] = finding(
        "performance", "known", "你说昨天演练没讲清抽样偏差", quote(6, "昨天演练时没讲清抽样偏差")
    )
    report["priority"] = dict(
        text="用复访分析练一次抽样偏差的解释",
        reason="昨天演练时卡在这里",
        evidence=[quote(6, "昨天演练时没讲清抽样偏差"), quote(7, "我只做复访分析")],
    )
    current = memory(facts[2])
    report["memories"] = [
        old,
        current,
        {**current, "text": "你还负责签到"},
        current,
        memory(facts[4]),
    ]
    report["question"] = "书市的签到和复访 分别由谁负责?"
    result = verify("assessment", payload, report)
    assert result["memories"] == [current, memory(facts[4])]
    assert result["question"] is None
    assert result["findings"] == facts
    assert result["priority"] == report["priority"]


def test_single_note_can_support_preparation_without_claiming_other_knowledge():
    data = dict(sources=[SOURCES[4]])
    report = first()
    report["findings"] = [
        f if f["area"] == "coverage" else finding(f["area"], "unknown", "本次材料无法核实")
        for f in report["findings"]
    ]
    report["priority"] = dict(
        text="先确认目标岗位", reason="才能选择复访提纲的侧重点", evidence=[quote(5, "复访提纲")]
    )
    report["question"] = None
    assert verify("assessment", data, report) == report
    report["findings"][4] = finding("performance", "inferred", "可能已熟练", quote(5, "复访提纲"))
    kept = verify("assessment", data, report)
    assert "可能已熟练" not in str(kept) and kept["memories"] == []
    assert report["findings"][3] in kept["findings"]


def test_only_direct_known_items_can_be_offered_for_reuse():
    report = first()
    items = report["findings"]
    report["memories"] = [
        memory(items[0]),
        memory(items[3]),
        memory(items[4]),
        dict(memory(items[2]), evidence=[quote(8, "未授权的原话")]),
        memory(items[1]),
    ]
    report["question"] = "主投哪类岗位？之前做过几次？"
    result = verify("assessment", {"sources": SOURCES}, report)
    assert result["memories"] == [memory(items[1])]
    assert result["question"] is None


@pytest.mark.parametrize(
    ("index", "evidence"),
    [
        (0, quote(2, "活动运营｜已投")),
        (1, quote(1, "夏日书市")),
        (2, quote(3, "会员运营｜待投")),
        (4, quote(4, "已约二面")),
        (4, quote(5, "复访提纲")),
    ],
)
def test_known_requires_the_right_source_kind(index, evidence):
    report = first()
    report["findings"][index].update(status="known", evidence=[evidence])
    bad = report["findings"][index]
    report["memories"] = [memory(bad)]
    result = verify("assessment", dict(sources=SOURCES), report)
    assert bad not in result["findings"] and result["memories"] == []
    assert all(item in result["findings"] for item in report["findings"] if item != bad)
    [placeholder] = [item for item in result["findings"] if item["area"] == bad["area"]]
    assert placeholder["status"] == "unknown" and not placeholder["evidence"]


@pytest.mark.parametrize(
    "evidence",
    [
        [],
        [quote(5, "样本")],
        [quote(1, "我独自策划")],
        [quote(6, QUESTION)],
        [quote(2, "已投"), quote(2, "已投")],
    ],
)
def test_evidence_is_verbatim_unambiguous_and_scoped_even_for_a_priority_or_inference(evidence):
    data = dict(sources=SOURCES, asked=[QUESTION])
    for target in ("priority", "inference"):
        result = first()
        item = result["priority"] if target == "priority" else result["findings"][0]
        item["evidence"] = evidence
        kept = verify("assessment", data, result)
        assert kept["question"] is None  # 已经问过，部分成功不能再次追问。
        if target == "priority":
            assert not kept["priority"]["evidence"] and kept["priority"]["text"] != item["text"]
            assert kept["findings"] == result["findings"]
        else:
            assert item not in kept["findings"] and kept["priority"] == result["priority"]


@pytest.mark.parametrize("sources", [[], [SOURCES[0]] * 2, [source(1, "assistant", "建议")]])
def test_invalid_input_cannot_start_a_call(sources):
    with pytest.raises(ValueError):
        build("assessment", dict(sources=sources))


def dialogue(depth, answered=0):
    # 同一个问题也可能答过两次。自发补充没有 question，不能一并算作追问。
    asked = ["这家岗位目前走到哪一步了？"] * answered
    additions = [source(6, "answer", "还有一点，我一般在晚上练习。")]
    additions.extend(
        source(i, "answer", "还在等消息。") | {"question": q} for i, q in enumerate(asked, 7)
    )
    return dict(depth=depth, sources=[*SOURCES, *additions], asked=asked)


@pytest.mark.parametrize(("depth", "target", "limit"), [("quick", 3, 5), ("deep", 6, 10)])
def test_depth_target_is_not_a_minimum_or_a_hard_stop(depth, target, limit):
    initial = build("assessment", {"depth": depth, "sources": SOURCES})
    assert not initial.payload["finish"] and not initial.payload["asked"]
    assert initial.validate(first() | {"question": None})["question"] is None
    for count in (target, limit - 1):
        data = dialogue(depth, count)
        req = build("assessment", data)
        assert req.payload == data | {"finish": False}
        assert f"已答 {count} 个问题" in req.instruction and "默认收口" in req.instruction
        assert req.validate(first())["question"] == QUESTION
        assert req.validate(first() | {"question": data["asked"][0]})["question"] is None
    with pytest.raises(ValueError):
        build("assessment", dialogue(depth, limit + 1))


@pytest.mark.parametrize(
    ("depth", "count", "finish"), [("quick", 5, False), ("deep", 10, False), ("deep", 1, True)]
)
def test_closing_consumes_the_last_correction_once_without_an_extra_question(depth, count, finish):
    data = dialogue(depth, count) | {"finish": finish}
    last = data["sources"][-1]
    last.update(kind="correction", text="上次写错了，签到是同事做的，我只负责复访。")
    current = finding(
        "experience", "known", "书市里你只负责复访", dict(ref=last["ref"], quote="我只负责复访")
    )
    report = first()
    del report["memories"]
    report["findings"][2] = current | {"reuse": True, "replaces": [quote(1, "我负责签到和复访")]}
    report["findings"].append(
        finding("experience", "known", "书市由团队策划", quote(1, "夏日书市由团队策划"))
    )
    report["priority"].update(
        text="先练习说明复访周期", reason="这是你负责的部分", evidence=current["evidence"]
    )
    report["reply"] = "清楚了，后面只讲复访。签到具体谁做的？"
    infer = AsyncMock(return_value=report)
    result = asyncio.run(propose("assessment", data, infer=infer))
    infer.assert_awaited_once()
    instruction, payload = infer.await_args.args
    assert payload["finish"] and payload["sources"][-1] == last
    assert last["text"] not in instruction and "不再向本人提问" in instruction
    assert result["question"] is None and "reply" not in result
    assert result["findings"][2] == current and result["memories"] == [memory(current)]
    # 同一原件的团队背景仍可用。不能在别处把已指明撤回的分句再引回来。
    report["findings"].append(finding("experience", "known", "负责签到", quote(1, "负责签到")))
    assert verify("assessment", data, report) == result


def test_preferences_and_plans_keep_scope_and_must_come_from_the_user():
    data = dialogue("quick")
    data["sources"].append(
        source(7, "answer", "下次我打算先练书市的复访分析。") | {"question": QUESTION}
    )
    data["asked"].append(QUESTION)
    report = first()
    del report["memories"]
    plan = finding(
        "plan", "known", "下次先练书市复访分析", quote(7, "下次我打算先练书市的复访分析")
    )
    pref = finding("preference", "known", "一般在晚上练习", quote(6, "我一般在晚上练习"))
    report["findings"].extend([plan | {"reuse": True}, pref | {"reuse": True}])
    report["reply"] = "下次可以从书市复访开始。"
    result = verify("assessment", data, report)
    assert result["reply"] == report["reply"] and result["question"] is None
    assert result["memories"] == [memory(plan), memory(pref)]
    # R53 不向旧客户端返回新类型。
    legacy = deepcopy(data["sources"])
    del legacy[-1]["question"]
    old = verify("assessment", dict(sources=legacy), report)
    assert old["findings"] == first()["findings"] and not old["memories"]
    for bad in (quote(7, QUESTION), quote(5, "复访提纲"), quote(2, "活动运营｜已投")):
        report["findings"][-2]["evidence"] = [bad]
        checked = verify("assessment", data, report)
        assert checked["memories"] == [memory(pref)]
        assert all(row["area"] != "plan" for row in checked["findings"])


def test_turn_question_is_neither_evidence_nor_an_unchecked_pairing():
    data = dialogue("deep", 1)
    data["sources"][-1]["question"] = "从未问过的另一件事"
    with pytest.raises(ValueError):
        build("assessment", data)
    data = dialogue("quick")
    report = first()
    report["findings"][4] = finding(
        "performance", "inferred", "现在已经会回答", quote(5, "复访提纲"), quote(6, "晚上练习")
    )
    checked = verify("assessment", data, report)
    assert "现在已经会回答" not in str(checked)
    assert report["findings"][3] in checked["findings"]
