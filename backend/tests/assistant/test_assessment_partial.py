"""完全虚构的 1 份简历、3 段资料，复用同一组字段扰动比较两版核验。"""

import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from app.agent.assistant.tasks import build, propose
from app.agent.assistant.tasks.assessment import diagnose

DATA = {
    "depth": "deep",
    "asked": [],
    "sources": [
        dict(ref="s1", kind="resume", text="求职意向为品牌策划。我负责书展的客流分析。"),
        dict(ref="s2", kind="note", text="访谈提纲有三个模块：需求、选择、流失。"),
        dict(ref="s3", kind="note", text="抽样题：按时段抽样，复核时段分布。"),
        dict(ref="s4", kind="note", text="讨论过门店选址，交通数据还要补。"),
    ],
}


def case(fault=None):
    exp = dict(ref="s1", quote="我负责书展的客流分析")
    proposal = dict(
        findings=[
            dict(
                area="goal",
                status="known",
                text="这版简历投向品牌策划",
                evidence=[dict(ref="s1", quote="求职意向为品牌策划")],
            ),
            dict(area="progress", status="unknown", text="尚未核实投递情况", evidence=[]),
            dict(
                area="experience",
                status="known",
                text="你负责书展客流分析",
                evidence=[exp],
                reuse=True,
            ),
            dict(
                area="coverage",
                status="known",
                text="已有访谈提纲和抽样题",
                evidence=[
                    dict(ref="s2", quote="访谈提纲有三个模块"),
                    dict(ref="s3", quote="按时段抽样"),
                ],
            ),
            dict(area="performance", status="unknown", text="没有本次演练的反馈", evidence=[]),
        ],
        priority=dict(text="先练书展经历", reason="你做过客流分析", evidence=[exp.copy()]),
        question="目前主投的方向还是品牌策划吗？",
        reply="你有书展客流分析经历，可以先从这里准备。",
    )
    if fault == "ambiguous":
        proposal["findings"][3]["evidence"][1]["quote"] = "时段"
    if fault == "kind":
        proposal["findings"][4].update(
            status="known",
            text="你已掌握选址",
            reuse=True,
            evidence=[dict(ref="s4", quote="讨论过门店选址")],
        )
    if fault == "schema":
        proposal["findings"][1]["evidence"] = "无"
    if fault == "priority":
        proposal["priority"]["evidence"][0]["ref"] = "s9"
    if fault == "missing":
        del proposal["findings"][3]
    if fault == "unsupported":
        proposal["priority"]["evidence"] = []
        proposal["findings"] = [proposal["findings"][1], proposal["findings"][4]]
    return proposal


@pytest.mark.parametrize("fault", ["ambiguous", "kind", "schema", "priority", "missing"])
def test_one_bad_field_keeps_independent_evidence_question_and_memory(fault):
    raw = case(fault)
    untouched = deepcopy(raw)
    infer = AsyncMock(return_value=raw)
    checked = asyncio.run(propose("assessment", DATA, infer=infer))
    infer.assert_awaited_once()
    assert raw == untouched
    assert checked["question"] == raw["question"]
    assert len(checked["findings"]) == 5
    assert checked["memories"] == [
        dict(kind="experience", text="你负责书展客流分析", evidence=raw["findings"][2]["evidence"])
    ]
    assert "reply" not in checked
    if fault == "priority":
        assert not checked["priority"]["evidence"] and "s9" not in str(checked)
    else:
        assert checked["priority"] == raw["priority"]
        area = {
            "ambiguous": "coverage",
            "kind": "performance",
            "schema": "progress",
            "missing": "coverage",
        }[fault]
        [dropped] = [row for row in checked["findings"] if row["area"] == area]
        assert dropped["status"] == "unknown" and not dropped["evidence"]
        assert "你已掌握选址" not in str(checked)


@pytest.mark.parametrize("raw", [None, [], "{}", {}, case("unsupported")])
def test_no_evidence_is_not_an_assessment(raw):
    with pytest.raises(ValueError):
        build("assessment", DATA).validate(raw)


def test_no_quote_from_wrong_source_can_escape_through_legacy_memory_or_summary():
    raw = case("kind")
    bad = raw["findings"][4]
    good = raw["findings"][2]
    raw["memories"] = [
        dict(kind=row["area"], text=row["text"], evidence=row["evidence"]) for row in [bad, good]
    ]
    raw["priority"] = dict(text="跳过选址", reason=bad["text"], evidence=bad["evidence"])
    raw["reply"] = bad["text"]
    result = build("assessment", DATA).validate(raw)
    assert bad["text"] not in str(result) and "跳过选址" not in str(result)
    assert result["memories"] == raw["memories"][1:]
    assert not result["priority"]["evidence"]
    assert result["question"] == raw["question"]


def test_withdrawn_evidence_cannot_be_reintroduced_by_another_claim_or_priority():
    raw = case("schema")
    data = DATA | {
        "sources": [*DATA["sources"], dict(ref="s5", kind="correction", text="我只做了复访。")]
    }
    current = dict(
        area="experience",
        status="known",
        text="只做复访",
        reuse=True,
        evidence=[dict(ref="s5", quote="我只做了复访")],
        replaces=[dict(ref="s1", quote="客流分析")],
    )
    raw["findings"].append(current)
    result = build("assessment", data).validate(raw)
    assert "客流分析" not in str(result)
    assert result["memories"] == [
        dict(kind="experience", text=current["text"], evidence=current["evidence"])
    ]
    assert raw["findings"][0] in result["findings"]  # 同份简历的其他部分仍可用。
    assert not result["priority"]["evidence"]
    assert build("assessment", data | {"finish": True}).validate(raw)["question"] is None


def test_optional_invalid_fields_do_not_enable_use_or_hide_a_valid_finding():
    raw = case()
    raw["findings"][2]["reuse"] = "true"
    raw.update(reply=["未核实"], question=["第一问", "第二问"])
    checked = build("assessment", DATA).validate(raw)
    assert not checked["memories"] and not checked["question"] and "reply" not in checked
    assert checked["findings"][2]["evidence"] == raw["findings"][2]["evidence"]


def test_diagnostics_expose_field_paths_but_no_model_or_source_text():
    assert diagnose(DATA, case()) == ()
    assert "findings[3].evidence[1].quote" in diagnose(DATA, case("ambiguous"))[0]
    assert "findings[1].evidence" in diagnose(DATA, case("schema"))[0]
    assert "priority.evidence[0].ref" in diagnose(DATA, case("priority"))[0]
    raw = case()
    raw["findings"][2]["evidence"][0]["quote"] = "虚构引文"
    problems = str(diagnose(DATA, raw))
    assert "未逐字命中" in problems and "虚构引文" not in problems and "书展" not in problems


def test_no_independent_grounding_is_one_unsuccessful_call():
    infer = AsyncMock(return_value=case("unsupported"))
    with pytest.raises(ValueError):
        asyncio.run(propose("assessment", DATA, infer=infer))
    infer.assert_awaited_once()


NUMBERS = "客流从\r\n  41 增至 57 人"
RESUME = {
    "ref": "s5",
    "kind": "resume",
    "text": "冬季书展\r\n\n排班表\t  调整后，" + NUMBERS + "。",
}
OTHER = {"ref": "s6", "kind": "resume", "text": "二版书展客流从 41 增至 63 人。核对了问卷。"}
BOTH = DATA | {"sources": [*DATA["sources"], RESUME, OTHER]}


def numbers():
    return [
        dict(ref="s5", quote="客流从 41 增至 57 人"),
        dict(ref="s6", quote="客流从 41 增至 63 人"),
        dict(ref="s5", quote="排班表 调整后"),
        dict(ref="s6", quote="核对了问卷"),
        dict(ref="s1", quote="我负责书展的客流分析"),
    ]


@pytest.mark.parametrize("count", [4, 5])
@pytest.mark.parametrize("legacy", [True, False])
def test_fully_checked_groups_restore_original_offsets_for_each_citation(count, legacy):
    raw = case()
    item = raw["findings"][2]
    item["evidence"] = numbers()[:count]
    raw["priority"]["evidence"] = numbers()[:count]
    if legacy:
        raw["memories"] = [dict(kind=item["area"], text=item["text"], evidence=numbers()[:count])]
        raw["memories"][0]["evidence"][0]["quote"] = NUMBERS
    result = build("assessment", BOTH).validate(raw)
    expected = numbers()[:count]
    expected[0]["quote"] = NUMBERS
    expected[2]["quote"] = "排班表\t  调整后"
    for row in (result["findings"][2], result["priority"], result["memories"][0]):
        assert row["evidence"] == expected
    assert diagnose(BOTH, raw) == ()
    assert raw["findings"][2]["evidence"][0]["quote"] != NUMBERS


def test_independent_comparison_survives_bad_mixed_experience_sharing_two_quotes():
    raw = case()
    raw["findings"][2].update(
        text="你独立设计访谈问卷", evidence=numbers()[:4] + [dict(ref="s2", quote="访谈提纲")]
    )
    raw["priority"] = dict(
        text="核对两版客流数字",
        reason="两份简历的统计结果不同",
        evidence=numbers()[:2] + [dict(ref="s4", quote="交通数据还要补")],
    )
    checked = build("assessment", BOTH).validate(raw)
    assert "你独立设计访谈问卷" not in str(checked) and not checked["memories"]
    assert checked["priority"]["text"] == "核对两版客流数字"
    assert checked["priority"]["evidence"][0]["quote"] == NUMBERS
    assert checked["priority"]["evidence"][1:] == raw["priority"]["evidence"][1:]
    assert checked["question"] == raw["question"] and "reply" not in checked


@pytest.mark.parametrize(
    "invalid",
    [
        dict(ref="s5", quote="客流从 41 增至 58 人"),  # 数字不符
        dict(ref="s5", quote="调整后,客流从 41"),  # 标点不符
        dict(ref="s5", quote="客流从41 增至 57 人"),  # 删除空白
        dict(ref="s5", quote="客流 从 41 增至 57 人"),  # 添加边界
        dict(ref="s5", quote="客流从 41 增至 63 人"),  # 另一版本
        dict(ref="s5", quote="冬季书展 客流从 41"),  # 跨段拼接
        dict(ref="s5", quote=NUMBERS),  # 还原后与第一条重复
    ],
)
def test_one_bad_quote_rejects_the_whole_group_without_affecting_other_findings(invalid):
    raw = case()
    raw["findings"][2]["evidence"] = numbers()[:4] + [invalid]
    raw["priority"]["evidence"] = numbers()[:4] + [invalid]
    result = build("assessment", BOTH).validate(raw)
    assert not result["memories"] and not result["priority"]["evidence"]
    assert raw["findings"][3] in result["findings"]
    assert raw["findings"][2]["text"] not in str(result)


def test_no_trimming_sixth_quote_or_matching_one_of_two_layout_variants():
    raw = case()
    raw["findings"][2]["evidence"] = numbers() + [dict(ref="s5", quote="冬季书展")]
    raw["priority"]["evidence"] = numbers()[:1]
    duplicate = RESUME | {"text": RESUME["text"] + numbers()[0]["quote"]}
    data = DATA | {"sources": [*DATA["sources"], duplicate, OTHER]}
    result = build("assessment", data).validate(raw)
    assert not result["memories"] and not result["priority"]["evidence"]
    assert "too_long" in diagnose(data, raw)[0]
    assert any("重复出现" in err for err in diagnose(data, raw))


def test_replacement_uses_restored_original_span_and_cannot_revive_old_number():
    data = BOTH | {
        "sources": [
            *BOTH["sources"],
            dict(ref="s7", kind="correction", text="我确认客流是 63 人。"),
        ]
    }
    raw = case()
    raw["findings"][2]["evidence"] = [dict(ref="s5", quote="57 人")]
    raw["findings"].append(
        dict(
            area="experience",
            status="known",
            text="客流为63人",
            evidence=[dict(ref="s7", quote="我确认客流是 63 人")],
            replaces=numbers()[:1],
            reuse=True,
        )
    )
    raw["priority"]["evidence"] = [dict(ref="s5", quote=NUMBERS)]
    result = build("assessment", data).validate(raw)
    assert [m["text"] for m in result["memories"]] == ["客流为63人"]
    assert not result["priority"]["evidence"] and "57 人" not in str(result)


def test_multi_job_sample_is_not_a_confirmed_total_but_single_job_and_user_are_kept():
    jobs = [
        dict(ref=f"j{i}", kind="jobs", text=f"书店{i} " + ("已投" if i < 20 else "待投"))
        for i in range(35)
    ]
    answer = dict(ref="a1", kind="answer", text="我已经投了20份。")
    data = DATA | {"sources": [*DATA["sources"], *jobs, answer]}
    quotes = [dict(ref=s["ref"], quote=s["text"]) for s in jobs[:4]]
    sample = dict(area="progress", status="known", text="几乎都投过了", evidence=quotes, reuse=True)
    single = sample | {"text": "书店0 已投", "evidence": quotes[:1]}
    stated = sample | {"text": "本人说已投20份", "evidence": [dict(ref="a1", quote=answer["text"])]}
    raw = case()
    raw["findings"][1:2] = [sample, single, stated]
    result = build("assessment", data).validate(raw)
    assert [f["status"] for f in result["findings"] if f["area"] == "progress"] == [
        "inferred",
        "known",
        "known",
    ]
    assert [m["text"] for m in result["memories"] if m["kind"] == "progress"] == [
        single["text"],
        stated["text"],
    ]
