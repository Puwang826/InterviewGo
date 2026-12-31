from datetime import date
from io import BytesIO
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from app.imports import export, parser
from app.imports.export import JOB_SHEET, build_workbook

_JOB = {
    "id": "private-job-id",
    "revision": 7,
    "company": "星舟",
    "title": "研发实习生",
    "status": "submitted",
    "submitted": True,
    "applied_on": "2024-02-29",
    "url": "https://example.com/p/(ai)?lang=中文&from=https://other.example/path#岗位(1)",
}


def test_export_is_filterable_and_round_trips_only_visible_job_fields():
    jobs = [
        _JOB,
        _JOB | {"company": "北辰", "status": "planned", "submitted": False, "applied_on": None},
        _JOB | {"status": "unknown", "submitted": False, "applied_on": None, "url": None},
        _JOB | {"title": "大模型应用开发工程师" * 5, "applied_on": None},
    ]
    content = build_workbook(jobs)
    assert parser.scan(content) == [JOB_SHEET]
    sheet = load_workbook(BytesIO(content)).active
    assert sheet.freeze_panes == "A2"
    assert sheet.auto_filter.ref == "A1:E5"
    assert sheet.row_dimensions[5].height > sheet.row_dimensions[2].height
    assert [c.value for c in sheet[1]] == [
        "公司名称",
        "岗位名称",
        "投递状态",
        "投递日期",
        "岗位链接",
    ]
    assert [c.value for c in sheet["C"][1:]] == ["已投", "待投", "进度未知", "已投"]
    assert sheet["D2"].is_date and sheet["D2"].value == date(2024, 2, 29)
    assert [c.value for c in sheet["D"][2:]] == [None, None, None]
    assert sheet["B2"].value == _JOB["title"]
    assert sheet["E2"].value == _JOB["url"]
    for col in ("B", "E"):
        assert sheet[f"{col}2"].hyperlink.target == _JOB["url"]
        assert sheet[f"{col}4"].hyperlink is None
    assert sheet["E4"].value is None
    with ZipFile(BytesIO(content)) as archive:
        assert all(b"private-job-id" not in archive.read(name) for name in archive.namelist())

    result = parser.parse(content, JOB_SHEET)
    assert result["header_row"] == 1 and result["skipped"] == 0
    fields = ("company", "title", "status", "applied_on", "url")
    assert [[r[k] for k in fields] for r in result["rows"]] == [
        [j[k] for k in fields] for j in jobs
    ]


def test_formula_and_error_lookalikes_are_literal_strings_even_with_a_hyperlink():
    company = '=HYPERLINK("https://not-the-job.example/","公司")'
    jobs = [_JOB | {"company": company, "title": "#N/A"}, _JOB | {"company": "+1", "title": "=1+1"}]
    sheet = load_workbook(BytesIO(build_workbook(jobs))).active
    for i, job in enumerate(jobs, 2):
        for col, field in (("A", "company"), ("B", "title")):
            assert sheet[f"{col}{i}"].data_type == "s"
            assert sheet[f"{col}{i}"].value == job[field]
        assert sheet[f"A{i}"].hyperlink is None
        assert sheet[f"B{i}"].hyperlink.target == _JOB["url"]


def test_long_link_and_boundary_dates_are_not_truncated():
    url = "https://example.com/".ljust(4096, "a")
    days = ["0001-01-01", "1900-01-01", "9999-12-31"]
    content = build_workbook([_JOB | {"url": url, "applied_on": day} for day in days])
    sheet = load_workbook(BytesIO(content)).active
    assert sheet["E2"].value == sheet["E2"].hyperlink.target == sheet["B2"].hyperlink.target == url
    rows = parser.parse(content, JOB_SHEET)["rows"]
    assert [(row["applied_on"], row["url"]) for row in rows] == [(day, url) for day in days]


def test_export_splits_at_sheet_capacity_without_skipping_or_reordering(monkeypatch):
    assert export.JOBS_PER_SHEET == parser.MAX_ROWS - 1
    monkeypatch.setattr(export, "JOBS_PER_SHEET", 2)
    content = build_workbook([_JOB | {"title": f"岗位{i}"} for i in range(5)])
    sheets = parser.scan(content)
    assert sheets == ["投递记录", "投递记录 2", "投递记录 3"]
    pages = [parser.parse(content, name)["rows"] for name in sheets]
    assert [[row["title"] for row in page] for page in pages] == [
        ["岗位0", "岗位1"],
        ["岗位2", "岗位3"],
        ["岗位4"],
    ]


@pytest.mark.parametrize(
    "changes",
    [
        {"url": "file:///private.xlsx"},
        {"url": "https://example.com/".ljust(4097, "a")},
        {"title": "岗位\x00名称"},
        {"company": "长" * 32768},
        {"status": "invalid"},
        {"applied_on": "2025-02-29"},
    ],
)
def test_invalid_job_rejects_entire_workbook_without_leaking_content(changes):
    with pytest.raises(parser.ExcelError, match="第 3 行") as caught:
        build_workbook([_JOB, _JOB | changes])
    assert _JOB["company"] not in str(caught.value)
    assert next(iter(changes.values())) not in str(caught.value)


def test_empty_export_is_rejected():
    with pytest.raises(parser.ExcelError, match="没有"):
        build_workbook([])
