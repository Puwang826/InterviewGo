"""只使用内存生成的工作簿，不打开个人原表或访问招聘页。"""

import json
import xml.etree.ElementTree as ET
from datetime import date, datetime
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import PatternFill

from app.imports import parser
from app.imports.parser import ExcelError, parse, scan


def workbook(*rows):
    book = Workbook()
    sheet = book.active
    sheet.title = "秋招"
    for row in rows:
        sheet.append(row)
    return book


def contents(book: Workbook) -> bytes:
    data = BytesIO()
    book.save(data)
    book.close()
    return data.getvalue()


def test_recognizes_header_and_links_and_skips_summary_template_and_formulas():
    book = workbook(
        ["累计投递", '=COUNTIF(C3:C9,"已投")'],
        ["公司名称", "应聘职位", "投递状态", "投递日期", "岗位链接"],
        ["星舟", "后端开发", "已投", date(2026, 3, 2)],
        ["星舟", '=HYPERLINK("https://jobs.example/2","算法实习")', "已投递", "2026年3月3日"],
        ["云松"],
        ['=IF(B6="","","公司")', '=IF(A6="","","岗位")', '="已投"', "=TODAY()"],
        ["云峰", "测试岗", None, None, "https://jobs.example/3?ref=one&lang=zh#top"],
        [None, None, "待投", "=TODAY()"],
        ["公司名称", "应聘职位", "投递状态"],
        [],
        ["总计", "=COUNTA(A3:A9)"],
    )
    book.active["B3"].hyperlink = "https://jobs.example/1"
    book.active["C7"].fill = PatternFill("solid", fgColor="00FF00")
    data = contents(book)
    assert scan(data) == ["秋招"]
    result = parse(data, "秋招")
    assert result["header_row"] == 2
    assert result["mapping"] == {
        "company": "A",
        "title": "B",
        "status": "C",
        "applied_on": "D",
        "url": "E",
    }
    assert result["skipped"] == 6
    assert [r["number"] for r in result["rows"]] == [3, 4, 5, 7]
    first, second, lead, unknown = result["rows"]
    assert [r["status"] for r in result["rows"]] == ["submitted", "submitted", "lead", "unknown"]
    assert (first["company"], first["title"], first["applied_on"]) == (
        "星舟",
        "后端开发",
        "2026-03-02",
    )
    assert first["url"] == "https://jobs.example/1"
    assert second["url"] == "https://jobs.example/2"
    assert second["title"] == "算法实习" and second["applied_on"] == "2026-03-03"
    assert lead["title"] == "" and lead["company"] == "云松"
    assert unknown["url"] == "https://jobs.example/3?ref=one&lang=zh#top"
    assert json.loads(json.dumps(result)) == result
    original = load_workbook(BytesIO(data))
    assert original.active["B4"].data_type == "f"
    assert original.active["B3"].hyperlink.target == first["url"]
    original.close()


def test_visible_sheets_and_manual_columns():
    book = workbook(
        ["我的表"],
        ["哪里", "做什么", "已发？", "何时", "点这里"],
        ["星\n舟", "产品\t经理", "已投", datetime(2026, 3, 1, 23, 59), "官网"],
    )
    book.active["E3"].hyperlink = "https://example.com/a"
    book.create_sheet("面试")
    book.create_sheet("设置").sheet_state = "hidden"
    book.create_sheet("字典").sheet_state = "veryHidden"
    data = contents(book)
    assert scan(data) == ["秋招", "面试"]
    with pytest.raises(ExcelError):
        parse(data, "设置")
    with pytest.raises(ExcelError):
        parse(data, "不存在")
    assert not parse(data, "面试")["rows"]
    manual = parse(data, "秋招", header_row=2)
    assert not manual["rows"] and manual["warnings"]
    assert manual["columns"][2] == {"id": "C", "label": "已发？"}
    mapped = {"company": "A", "title": "B", "status": None, "applied_on": "D", "url": "E"}
    row = parse(data, "秋招", 2, mapped)["rows"][0]
    assert (row["company"], row["title"]) == ("星 舟", "产品 经理")
    assert row["status"] == "unknown" and row["applied_on"] is None
    assert row["url"] == "https://example.com/a"
    row = parse(data, "秋招", 2, mapped | {"status": "C"})["rows"][0]
    assert row["status"] == "submitted" and row["applied_on"] == "2026-03-01"


def test_only_submitted_when_explicit_and_keep_issues_separate():
    data = contents(
        workbook(
            ["企业名称", "岗位（点击查看）", "进度", "网申时间"],
            ["甲", "开发", "待投递"],
            ["乙", "开发", '="已投"'],
            ["丙", "运营", "一面"],
            ["丁", "运营", "已投", "2026/2/30"],
            ["戊", "设计", "已投", "2026.2.1"],
            ["己", "设计", "待申请", "2026-03-01"],
            ["庚", "", "已投"],
            ["", "算法实习", "已投"],
        )
    )
    rows = parse(data, "秋招")["rows"]
    assert [r["status"] for r in rows] == [
        "planned",
        "unknown",
        "unknown",
        "submitted",
        "submitted",
        "issue",
        "issue",
        "issue",
    ]
    assert "公式" in rows[1]["reason"]
    assert rows[2]["raw_status"] == "一面"
    assert rows[3]["applied_on"] is None and rows[3]["reason"]
    assert rows[4]["applied_on"] == "2026-02-01"
    assert all(row["reason"] for row in rows[5:])


def test_link_targets_must_be_static_and_safe():
    book = workbook(
        ["公司", "岗位", "链接"],
        ["甲", '=HYPERLINK("https://jobs.example/1";"A""B")'],
        ["乙", "产品经理", '=HYPERLINK(A1&"/1","招聘页")'],
        ["丙", "开发", "javascript:alert(1)"],
        ["丁", "研发"],
        ["戊", "实习", "https://user:secret@jobs.example/1"],
        ["己", "运营", "https://example.com:broken/"],
        ["庚", "产品", "https://jobs.example/a"],
    )
    book.active["B5"].hyperlink = "file:///local.xlsx"
    book.active["B8"].hyperlink = "https://jobs.example/b"
    first, *blocked = parse(contents(book), "秋招")["rows"]
    assert first["url"] == "https://jobs.example/1" and first["title"] == 'A"B'
    assert all(r["status"] == "issue" and r["reason"] for r in blocked)
    assert all(r["url"] is None for r in blocked[:-1])


def test_job_name_and_url_are_split_before_title_validation():
    url = "https://jobs.example/intern/inn_test"
    long = url + "?id=" + "1" * 200
    book = workbook(
        ["公司", "岗位", "状态", "链接"],
        ["甲", f"agent开发（[{url}）]({url}）)", "已投"],
        ["乙", f'[研发实习生]({url} "查看招聘页")', "已投"],
        ["丙", f"AI 研发实习生（{long}）", "待投"],
        ["丁", "研发实习生", "已投"],
        ["戊", f'=HYPERLINK("{url}","算法（图像）")', "已投"],
        ["己", f"研发（{url}）", "已投", url],
        ["庚", "算法", "已投", f'[查看招聘页]({url} "岗位链接")'],
    )
    book.active["B5"].hyperlink = url
    book.active["B5"].hyperlink.tooltip = "查看招聘页"
    rows = parse(contents(book), "秋招")["rows"]
    assert [r["title"] for r in rows] == [
        "agent开发",
        "研发实习生",
        "AI 研发实习生",
        "研发实习生",
        "算法（图像）",
        "研发",
        "算法",
    ]
    assert [r["url"] for r in rows] == [url, url, long, url, url, url, url]
    assert [r["status"] for r in rows] == [
        "submitted",
        "submitted",
        "planned",
        *(["submitted"] * 4),
    ]
    assert not any(r["reason"] for r in rows)


def test_native_and_markdown_links_inside_the_job_title_wrapper():
    url = "https://jobs.example/intern/inn_test"
    book = workbook(
        ["公司", "岗位", "状态"],
        ["甲", f"agent开发（{url}）", "已投"],
        ["乙", f"研发（[{url}]({url})）", "已投"],
    )
    book.active["B2"].hyperlink = url + "）"
    first, second = parse(contents(book), "秋招")["rows"]
    assert (first["title"], second["title"]) == ("agent开发", "研发")
    assert all(
        r["status"] == "submitted" and r["url"] == url and not r["reason"] for r in (first, second)
    )


def test_inline_job_link_conflicts_and_unrelated_fields():
    url = "https://jobs.example/1"
    other = "https://jobs.example/2"
    book = workbook(
        ["公司", "岗位", "状态", "链接"],
        ["甲", f"后端（{url}）", "已投", other],
        ["乙", f"前端（{url}）", "已投"],
        [f"公司别名（{url}）", "研发（视频创作）", f"已投（{url}）"],
        ["丙", "[实习](file:///x)", "已投"],
    )
    book.active["B3"].hyperlink = other
    separate, native, untouched, unsafe = parse(contents(book), "秋招")["rows"]
    for row in (separate, native):
        assert row["url"] == other and row["status"] == "issue" and row["reason"]
    assert untouched["company"] == f"公司别名（{url}）"
    assert untouched["title"] == "研发（视频创作）"
    assert untouched["url"] is None and untouched["status"] == "unknown"
    assert unsafe["url"] is None and unsafe["status"] == "issue"


def test_explicit_binary_status_and_cached_formula_are_distinct():
    book = workbook(
        ["公司", "岗位", "是否投递？"],
        ["请填写公司名称", "请输入岗位名称", "请选择"],
        ["甲", "后端", "是"],
        ["乙", "产品", "否"],
        ["丙", "前端", '="已投"'],
        ["丁", "研发", '=HYPERLINK("https://example.com","已投")'],
        ["共 4 条"],
    )
    # 模拟 Excel 保存的上次计算结果。若误用 data_only=True，会把缓存当作正式状态。
    modified = BytesIO()
    with (
        ZipFile(BytesIO(contents(book))) as source,
        ZipFile(modified, "w", ZIP_DEFLATED) as target,
    ):
        for name in source.namelist():
            part = source.read(name)
            if name == "xl/worksheets/sheet1.xml":
                xml = ET.fromstring(part)
                cell = xml.find(".//{*}c[@r='C5']")
                cell.set("t", "str")
                cell.find("{*}v").text = "已投"
                part = ET.tostring(xml, encoding="utf-8")
            target.writestr(name, part)
    rows = parse(modified.getvalue(), "秋招")["rows"]
    assert [r["status"] for r in rows] == ["submitted", "unknown", "unknown", "unknown"]
    assert all("公式" in r["reason"] for r in rows[2:])


def test_ambiguous_header_and_invalid_mapping():
    data = contents(workbook(["公司", "企业", "岗位"], ["星舟", "云松", "运营"]))
    preview = parse(data, "秋招")
    assert not preview["rows"] and not preview["mapping"]["company"]
    assert preview["warnings"]
    assert parse(data, "秋招", 1, {"company": "B", "title": "C"})["rows"][0]["company"] == "云松"
    for header in (0, 3, True, "1"):
        with pytest.raises(ExcelError):
            parse(data, "秋招", header)
    for mapping in (
        {"name": "A"},
        {"company": "Z"},
        {"company": 1},
        {"company": "A", "title": "A"},
        [],
    ):
        with pytest.raises(ExcelError):
            parse(data, "秋招", 1, mapping)


def test_reads_thousand_rows_with_wide_mapping():
    book = workbook(["公司", *([""] * 25), "职位", "投递状态"])
    for i in range(1000):
        book.active.append([f"企业{i}", *([None] * 25), "工程师", "已投"])
    result = parse(contents(book), "秋招")
    assert len(result["rows"]) == 1000
    assert result["mapping"]["title"] == "AA"
    assert result["rows"][-1]["number"] == 1001


def test_broken_or_oversized_content_rejected(monkeypatch):
    with pytest.raises(ExcelError):
        scan(b"invalid")
    with pytest.raises(ExcelError):
        scan(bytes(parser.MAX_BYTES + 1))
    book = workbook(["公司", "岗位"])
    book.active["A20001"] = "大"
    with pytest.raises(ExcelError, match="20,000"):
        scan(contents(book))
    book = workbook(["公司", "岗位"])
    book.active.cell(1, 129, "宽")
    with pytest.raises(ExcelError, match="128"):
        parse(contents(book), "秋招")
    monkeypatch.setattr(parser, "MAX_EXPANDED", 1000)
    with pytest.raises(ExcelError, match="解压"):
        scan(contents(workbook(["公司", "岗位"])))


def test_rejects_unsafe_xml_before_workbook_is_loaded():
    data = BytesIO()
    with ZipFile(data, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<!DOCTYPE workbook><workbook/>")
    with pytest.raises(ExcelError):
        scan(data.getvalue())
