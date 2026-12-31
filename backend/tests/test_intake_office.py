import json
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook

from app import intake_office
from app.intake_office import read_material
from app.library import read_document
from app.workspace.files import validate_original
from app.workspace.store import JobInputError


def xlsx(book):
    data = BytesIO()
    book.save(data)
    return data.getvalue()


def xmind(part, text):
    data = BytesIO()
    with ZipFile(data, "w", ZIP_DEFLATED) as archive:
        archive.writestr(part, text)
        archive.writestr("resources/extra.txt", "内部附件")
    return data.getvalue()


def check_material(tmp_path, data, name, expected):
    validate_original("material", name, data)
    with pytest.raises(ValueError):
        validate_original("resume", name, data)
    original = tmp_path / "stored_original"
    original.write_bytes(data)
    assert read_document(data, name) == read_document(original, name) == expected
    assert original.read_bytes() == data


def test_xlsx_study_cards_keep_only_visible_values(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = "学习卡"
    sheet.append(["问题", "错题数", "内部标签", "私密备注"])
    sheet.append(["如何看留存？", 0, "隐藏", "私密", "=1+1"])
    sheet["A2"].hyperlink = "https://example.invalid/private"
    sheet["F4"].hyperlink = "https://example.invalid/nolabel"
    sheet["A3"] = "隐藏行"
    sheet.row_dimensions[3].hidden = True
    sheet.column_dimensions.group("C", "D", hidden=True)
    hidden = book.create_sheet("隐藏表")
    hidden["A1"] = "隐藏内容"
    hidden.sheet_state = "veryHidden"
    book.create_sheet("复习")["B3"] = 3.25
    check_material(
        tmp_path,
        xlsx(book),
        "学习卡.XLSX",
        "# 学习卡\n第 1 行　问题 ｜ 错题数\n第 2 行　如何看留存？ ｜ 0\n# 复习\n第 3 行　3.25",
    )


def test_xmind_uses_topic_paths_and_plain_notes(tmp_path):
    root = {
        "title": "用户增长",
        "href": "file:///private",
        "children": {
            "attached": [
                {
                    "title": "活动",
                    "children": {
                        "attached": [
                            {
                                "title": "去重",
                                "notes": {"plain": {"content": "两个入口共用报名编号"}},
                            }
                        ]
                    },
                }
            ],
            "detached": [{"title": "复盘"}],
        },
    }
    data = xmind("content.json", json.dumps([{"title": "运营", "rootTopic": root}]))
    check_material(
        tmp_path,
        data,
        "笔记.xmind",
        "# 运营\n用户增长 › 活动 › 去重\n两个入口共用报名编号\n用户增长 › 复盘",
    )


def test_legacy_xmind_and_no_dtd():
    xml = """<xmap-content xmlns="urn:xmind">
      <sheet><title>实习</title><topic><title>运营</title>
      <children><topics type="attached"><topic><title>复盘</title><notes><plain>留存率</plain></notes></topic></topics></children>
      </topic></sheet></xmap-content>"""
    assert read_material(xmind("content.xml", xml), "旧版.xmind") == "# 实习\n运营 › 复盘\n留存率"
    with pytest.raises(JobInputError):
        read_material(xmind("content.xml", "<!DOCTYPE xmap-content>" + xml), "旧版.xmind")


def test_malformed_empty_or_over_limit(monkeypatch):
    book = Workbook()
    book.active["A20001"] = "超出投递表的同一限制"
    for content, name in [
        (xlsx(book), "过长.xlsx"),
        (b"broken", "损坏.xmind"),
        (xmind("content.json", "[]"), "空.xmind"),
    ]:
        with pytest.raises(JobInputError):
            read_material(content, name)
    monkeypatch.setattr(intake_office, "_MAX_CONTENT", 128)
    data = xmind("content.json", json.dumps([{"rootTopic": {"title": "a" * 512}}]))
    with pytest.raises(JobInputError):
        read_material(data, "过长.xmind")
