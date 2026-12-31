from uuid import uuid4

import pytest

from tests.test_models import FORM, SETTINGS, WORK, open_client
from tools.excel_sample import sample

ROOT = "/api/v1/imports"


def test_import_preview_commit_resume_and_rename(tmp_path):
    def no_outgoing(_):
        pytest.fail("Excel 不能触发模型调用")

    content = sample()
    with open_client(tmp_path, no_outgoing) as client:
        assert client.put(SETTINGS, json=FORM).status_code == 200
        draft = client.post(ROOT, files={"file": ("测试.xlsx", content)}).json()
        assert draft["preview"] is None
        endpoint = ROOT + "/" + draft["id"]
        assert client.get(endpoint + "/original").content == content
        batch = client.post(
            endpoint + "/preview", json={"revision": draft["revision"], "sheet": "秋招"}
        ).json()
        assert batch["total"] == 7 and batch["saved"] == 0
        assert batch["preview"]["header_row"] == 2
        endpoint = ROOT + "/" + batch["id"]
        assert client.get(WORK).json()["jobs"] == []
        mapping = batch["preview"]["mapping"]
        revised = client.post(
            endpoint + "/preview",
            json={
                "revision": batch["revision"],
                "sheet": "秋招",
                "header_row": 2,
                "mapping": mapping,
            },
        ).json()
        assert revised["revision"] > batch["revision"]
        assert (
            client.post(
                endpoint + "/commit", json={"revision": batch["revision"], "numbers": [3]}
            ).status_code
            == 409
        )
        selection = {"revision": revised["revision"], "numbers": [3, 4, 5, 7, 8, 10]}
        saved = client.post(endpoint + "/commit", json=selection).json()
        assert saved["saved"] == 6
        assert client.post(endpoint + "/commit", json=selection).json() == saved
        snapshot = client.get(WORK).json()
        assert len(snapshot["leads"]) == 1
        assert len(snapshot["jobs"]) == 5
        assert sum(j["submitted"] for j in snapshot["jobs"]) == 3
        job = next(j for j in snapshot["jobs"] if j["title"] == "后端开发")
        assert job["url"] == "https://jobs.example/1"
        assert (
            client.patch(
                "/api/v1/jobs/" + job["id"], json={"revision": job["revision"], "title": "后端研发"}
            ).status_code
            == 200
        )
    with open_client(tmp_path, no_outgoing) as client:
        result = client.post(ROOT, files={"file": ("另存的名称.xlsx", content)}).json()
        assert result["id"] == saved["id"] and result["saved"] == 6
        assert "后端研发" in result["preview"]["rows"][0]["reason"]
        assert client.get(endpoint + "/original").content == content
        assert len(client.get(WORK).json()["jobs"]) == 5
        # 手动确认一个原表中进度不明的岗位，不新建第二个岗位。
        request = {"operation_id": str(uuid4()), "company": "云峰", "title": "测试开发"}
        snapshot = client.post("/api/v1/jobs", json=request).json()
        assert len(snapshot["jobs"]) == 5 and sum(r["submitted"] for r in snapshot["jobs"]) == 4


def test_bad_upload_does_not_publish_or_dispatch(tmp_path):
    with open_client(tmp_path, lambda _: pytest.fail("禁止外发")) as client:
        assert client.put(SETTINGS, json=FORM).status_code == 200
        for name in ["bad.xlsx", "macro.xlsm", "wrong.xls"]:
            answer = client.post(ROOT, files={"file": (name, b"not a workbook")})
            assert answer.status_code == 422
        assert client.get(WORK).json()["imports"] == []
