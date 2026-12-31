"""首次导入本地选段。只用生成的岗位、笔记和临时文本。"""

import pytest

from app.intake_sampling import read_text, recommend
from app.workspace.store import JobInputError


def source(key, text, kind="note"):
    return dict(id=key, kind=kind, text=text)


def pick(items, mode="quick", limits=None):
    chars, parts = limits or ((12000, 90) if mode == "quick" else (24000, 135))
    result = recommend(items, mode=mode, max_chars=chars, max_parts=parts)
    assert len(result) <= parts
    assert sum(r["end"] - r["start"] for r in result) <= chars
    originals = {item["id"]: item["text"] for item in items}
    intervals = {}
    for row in result:
        assert set(row) == {"id", "start", "end", "reason"} and row["reason"]
        start, end = row["start"], row["end"]
        text = originals[row["id"]]
        assert 0 <= start < end <= len(text) and text[start:end].strip()
        if row["id"].startswith("job:"):
            assert text[start:end] == text
        seen = intervals.setdefault(row["id"], [])
        assert all(a >= end or b <= start for a, b in seen)
        seen.append((start, end))
    return result


def excerpts(text, parts):
    return "\n".join(text[p["start"] : p["end"]] for p in parts if p["id"] == "note")


def test_markdown_without_role_matches_keeps_later_correction_and_context():
    lines = []
    for section in range(14):
        lines.append(f"# 主题 {section}")
        for number in range(12):
            lines.extend([f"## {section * 12 + number + 1}. 演练", "~~~python"])
            lines.append("x = x + 1  # 第一次循环不会被删除\n" * 25)
            if (section, number) == (11, 2):
                lines.extend(
                    [
                        "x=2 # 当时没想清重复值应该怎么处理",
                        "x=3\n" * 65,
                        "# 后来改成先排序再去重，复写已经能独立完成",
                    ]
                )
            lines.append("~~~")
    text = "\n".join(lines)
    items = [
        source("job:1", "公司　风铃\n岗位　活动执行\n进度　待投", "jobs"),
        source("note", text),
    ]
    quick, deep = pick(items), pick(items, "deep")
    brief = excerpts(text, quick)
    assert "当时没想清重复值" in brief and "后来改成先排序再去重" in brief
    assert len(excerpts(text, deep)) > len(brief)
    for q in quick:
        assert any(
            d["id"] == q["id"] and d["start"] <= q["start"] and d["end"] >= q["end"] for d in deep
        )
    chapter_starts = [text.index(f"# 主题 {i}\n") for i in range(14)]
    assert (
        len({sum(a <= q["start"] for a in chapter_starts) for q in quick if q["id"] == "note"})
        >= 10
    )


def test_two_questions_do_not_fabricate_a_pair_and_paths_are_excluded():
    text = (
        "## 1. 运营案例\n我没能解释参与率的分母。\n"
        "![旧笔记](./相册/记录.png)\n"
        "## 2. 销售案例\n后来改为每周拜访。\n"
        "参考 C:\\Users\\Demo\\私藏.txt\n"
        "https://example.invalid/私藏\n"
        "纪要 /Users/Demo/私藏\n"
        "答复记录\n" * 40
    )
    for mode in ("quick", "deep"):
        parts = pick([source("note", text)], mode)
        chosen = excerpts(text, parts)
        assert "运营案例" in chosen and "销售案例" in chosen
        assert "私藏" not in chosen and "![" not in chosen
        assert all("后续修正" not in p["reason"] for p in parts)


def test_short_document_stays_whole_and_unsafe_rows_never_expand():
    text = "🧭 目标是城市规划。\n  先帮我看这份作品集。"
    full = source("cv", text, "resume")
    dirty = source("note", "第一行\n![图](assets/image.png)\n第二行\nwww.example.invalid\n第三行")
    docs = [full, dirty, source("job:2", "公司　墨石\n岗位　设计\n进度　已投", "jobs")]
    for mode in ("quick", "deep"):
        parts = pick(docs, mode)
        assert [(p["start"], p["end"]) for p in parts if p["id"] == "cv"] == [(0, len(text))]
        assert excerpts(dirty["text"], parts).split() == ["第一行", "第二行", "第三行"]
    assert pick([docs[-1]], limits=(5, 1)) == []


def test_plain_prose_and_numbered_fenced_notes_respect_shared_limits():
    sales = source(
        "note", ("线下活动的意向沟通和邀约记录。" * 1100) + "初次接待很紧张，我忘了确认预期。"
    )
    bare = source(
        "bare",
        "123 数据清洗\n"
        + "```"
        + "python\n# 我第一遍没考虑空值。\n"
        + "x=3\n" * 780
        + "# 更正后我已能独立处理空样本。\n"
        + "```",
    )
    jobs = [
        source(f"job:{i}", f"公司　青石{i}\n岗位　销售\n进度　已投", "jobs") for i in range(130)
    ]
    items = [*jobs, sales, bare]
    quick = pick(items)
    assert "我忘了确认预期" in excerpts(sales["text"], quick)
    chosen = "".join(bare["text"][p["start"] : p["end"]] for p in quick if p["id"] == "bare")
    assert "第一遍没考虑" in chosen and "独立处理" in chosen
    assert pick([bare], limits=(3000, 1)) == []
    assert pick(items, limits=(0, 5)) == []


def test_single_paragraph_keeps_both_observations_and_reaches_the_last_pages():
    text = "初次面谈时我没讲清预算。" + "同事补充了数据。" * 21 + "后来能独立说明口径了。"
    text += "会议摘要详见附件。" * 5300
    parts = pick([source("note", text)])
    material = excerpts(text, parts)
    assert "没讲清预算" in material and "后来能独立说明口径" in material
    assert max(p["end"] for p in parts) > len(text) * 0.9


def test_utf8_and_gb18030_preserve_normalized_offsets(tmp_path):
    text = "  记录\r\n复盘\r修改\f结束 \n" * 12000
    for encoding in ("utf-8-sig", "gb18030"):
        path = tmp_path / "示例.md"
        path.write_bytes(text.encode(encoding))
        assert read_text(path) == text.strip().replace("\r\n", "\n").replace("\r", "\n").replace(
            "\f", "\n"
        )
    for bad in (b" ", b"\x00", b"\xff"):
        path.write_bytes(bad)
        with pytest.raises(JobInputError):
            read_text(path)
