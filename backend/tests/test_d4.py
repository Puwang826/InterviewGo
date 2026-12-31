"""导出与重导。通过正式接口和隔离的临时工作区走完整流程。"""

from datetime import date
from io import BytesIO
from urllib.parse import unquote
from uuid import uuid4

import pytest
from openpyxl import load_workbook

from app.imports import parser
from app.imports.export import JOB_SHEET
from tests.test_excel_store import HEAD, URL_A, excel, states
from tests.test_import_api import ROOT
from tests.test_import_assistance import answer
from tests.test_models import FORM, SETTINGS, WORK, Vault, open_client
from tools.excel_sample import sample

EXPORT = "/api/v1/exports/excel"


def no_model(_):
    pytest.fail("导出、重导、手动核对与修改不应触发模型调用")


def upload(client, content):
    response = client.post(ROOT, files={"file": ("重新命名.xlsx", content)})
    assert response.status_code == 200, response.text
    return response.json()


def commit(client, batch, numbers):
    response = client.post(
        f"{ROOT}/{batch['id']}/commit", json={"revision": batch["revision"], "numbers": numbers}
    )
    assert response.status_code == 200, response.text
    return response.json()


def download(client, count, **options):
    response = client.post(EXPORT, json=options)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    disposition = unquote(response.headers["content-disposition"])
    assert disposition.startswith("attachment; filename*=UTF-8''InterviewGo-投递记录-")
    assert disposition.endswith(".xlsx")
    assert ("筛选结果" in disposition) == (options.get("scope") == "filtered")
    assert response.headers["x-interviewgo-job-count"] == str(count)
    assert response.headers["cache-control"] == "no-store"
    assert "x-interviewgo-import-limit" not in response.headers
    return response.content


def test_suggestion_restart_reupload_export_and_later_edits(tmp_path):
    calls = []

    def correction(request):
        calls.append(request)
        return answer({"changes": {"title": "后端研发"}})

    vault = Vault()
    source = sample()
    with open_client(tmp_path, correction, vault) as client:
        profile = client.put(SETTINGS, json=FORM | {"persistent": True}).json()["profile"]
        batch = upload(client, source)
        route = f"{ROOT}/{batch['id']}"
        preview = client.post(
            route + "/preview", json={"sheet": "秋招", "revision": batch["revision"]}
        ).json()
        row = {"number": 3, "revision": preview["revision"]}
        suggestion = client.post(
            route + "/suggest",
            json=row
            | {
                "model_revision": profile["revision"],
                "text": "岗位改成后端研发",
                "request_id": str(uuid4()),
            },
        ).json()
        assert suggestion == {"changes": {"title": "后端研发"}}
        edited = client.post(route + "/edit", json=row | suggestion).json()
        assert commit(client, edited, [3, 4, 5])["saved"] == 3
        assert len(calls) == 1

    with open_client(tmp_path, no_model, vault) as client:
        resumed = upload(client, source)
        assert resumed["id"] == batch["id"] and not resumed.get("fresh")
        assert resumed["saved"] == 3 and resumed["total"] == 7
        assert states(resumed)[:4] == ["saved", "saved", "saved", "ready"]
        snapshot = client.get(WORK).json()
        assert len(snapshot["jobs"]) == 2 and len(snapshot["leads"]) == 1
        assert all(job["submitted"] for job in snapshot["jobs"])
        content = download(client, 2, scope="all")
        book = load_workbook(BytesIO(content))
        sheet = book[JOB_SHEET]
        assert sheet.max_row == 3
        assert [cell.value for cell in sheet["B"][1:]] == ["后端研发", "算法实习"]
        assert sheet["D2"].value == date(2026, 8, 12) and sheet["D3"].value is None
        for row, suffix in [(2, "1"), (3, "2")]:
            assert sheet[f"A{row}"].value == "星舟"
            assert sheet[f"B{row}"].hyperlink.target == f"https://jobs.example/{suffix}"
            assert sheet[f"E{row}"].value == sheet[f"E{row}"].hyperlink.target
        book.close()
        assert client.get(route + "/original").content == source
        assert client.get(WORK).json() == snapshot

        first = next(job for job in snapshot["jobs"] if job["title"] == "后端研发")
        changes = {
            "company": "新星舟",
            "title": "平台工程师",
            "status": "planned",
            "applied_on": None,
            "url": URL_A,
        }
        updated = client.patch(
            "/api/v1/jobs/" + first["id"], json={"revision": first["revision"]} | changes
        ).json()

    with open_client(tmp_path, no_model, vault) as client:
        assert upload(client, content) == {"exported_jobs": 2}
        row = upload(client, source)["preview"]["rows"][0]
        assert row["state"] == "saved" and changes.items() <= row.items()
        assert client.get(WORK).json() == updated
        filtered = download(client, 1, scope="filtered", query="新星  平台", status="planned")
        assert upload(client, filtered) == {"exported_jobs": 1}
        (result,) = parser.parse(filtered, JOB_SHEET)["rows"]
        assert changes.items() <= result.items()

    # 另一工作区没有回执，仍能正常迁入同一份文件，显式保存前不入账。
    with open_client(tmp_path / "other", no_model) as client:
        client.put(SETTINGS, json=FORM)
        draft = upload(client, content)
        assert draft["fresh"] and states(draft) == ["ready", "ready"]
        assert not client.get(WORK).json()["jobs"]
        assert commit(client, draft, [2, 3])["saved"] == 2
        assert {j["url"] for j in client.get(WORK).json()["jobs"]} == {
            "https://jobs.example/1",
            "https://jobs.example/2",
        }


def test_reordered_export_has_candidates_and_one_new_job(tmp_path):
    with open_client(tmp_path, no_model) as client:
        client.put(SETTINGS, json=FORM)
        initial = excel([HEAD, ["星舟", "后端", "已投", URL_A], ["星舟", "算法", "待投"]])
        commit(client, upload(client, initial), [2, 3])
        book = load_workbook(BytesIO(download(client, 2)))
        # 在最前面加新岗位，并在外部把旧行改成「进度未知」。
        book.active.insert_rows(2)
        for col, value in enumerate(["云松", "产品", "已投"], 1):
            book.active.cell(2, col, value)
        book.active["C3"] = book.active["C4"] = "进度未知"
        buffer = BytesIO()
        book.save(buffer)
        book.close()
        draft = upload(client, buffer.getvalue())
        assert states(draft) == ["ready", "duplicate", "duplicate"]
        assert commit(client, draft, [2])["saved"] == 1
        assert {j["title"]: j["status"] for j in client.get(WORK).json()["jobs"]} == {
            "产品": "submitted",
            "后端": "submitted",
            "算法": "planned",
        }


def test_scope_status_search_and_limits(tmp_path, monkeypatch):
    with open_client(tmp_path, no_model) as client:
        assert client.post(EXPORT, json={}).status_code == 409
        client.put(SETTINGS, json=FORM)
        assert client.post(EXPORT, json={}, headers={"X-InterviewGo": ""}).status_code == 403
        assert client.post(EXPORT, json={}).status_code == 422
        data = excel(
            [
                HEAD,
                ["星舟"],
                ["星舟", "ＡI 开发"],
                ["星舟", "AI 助手", "已投", URL_A, "2026-10-17"],
                ["新星", "Ai 开发", "已投", None, "2026-01-01"],
                ["星舟", "AI 开发实习", "待投"],
            ]
        )
        leads = commit(client, upload(client, data), [2])
        assert client.post(EXPORT, json={}).status_code == 422
        commit(client, leads, [3, 4, 5, 6])
        full = parser.parse(download(client, 4), JOB_SHEET)["rows"]
        assert [row["applied_on"] for row in full] == ["2026-10-17", "2026-01-01", None, None]
        hits = download(client, 2, scope="filtered", query="Ａｉ　开发  星舟")
        assert {row["status"] for row in parser.parse(hits, JOB_SHEET)["rows"]} == {
            "unknown",
            "planned",
        }
        one = download(client, 1, scope="filtered", query="星舟 ai", status="unknown")
        (row,) = parser.parse(one, JOB_SHEET)["rows"]
        assert row["title"] == "ＡI 开发" and row["status"] == "unknown" and not row["reason"]
        for invalid in [
            {"scope": "filtered"},
            {"scope": "filtered", "query": "不存在"},
            {"scope": "all", "query": "星舟"},
            {"scope": "all", "status": "planned"},
            {"scope": "all", "jobs": []},
            {"scope": "page"},
            {"scope": "filtered", "status": "lead"},
        ]:
            assert client.post(EXPORT, json=invalid).status_code == 422
        monkeypatch.setattr(parser, "MAX_CELLS", 24)
        result = client.post(EXPORT, json={})
        assert result.headers["x-interviewgo-import-limit"] == "1"
        assert result.headers["x-interviewgo-job-count"] == "4"
        assert load_workbook(BytesIO(result.content)).active.max_row == 5
