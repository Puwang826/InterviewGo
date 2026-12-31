"""同一次导入只允许一次识别。用本机 HTTP 替身验证范围、过期和中断。"""

import json
from io import BytesIO
from uuid import uuid4

import httpx
from openpyxl import Workbook

from tests.test_import_api import ROOT
from tests.test_models import FORM, SETTINGS, WORK, open_client
from tools.excel_sample import sample

LAYOUT = {
    "header_row": 2,
    "mapping": {"company": "A", "title": "B", "status": "C", "applied_on": "D", "url": "E"},
}


def answer(fields):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(fields)}}]})


def prepare(client):
    profile = client.put(SETTINGS, json=FORM).json()["profile"]
    upload = client.post(ROOT, files={"file": ("内部投递.xlsx", sample())}).json()
    assert upload["preview"] is None
    draft = client.post(
        ROOT + "/" + upload["id"] + "/preview",
        json={"revision": upload["revision"], "sheet": "秋招"},
    ).json()
    assert draft["fresh"]
    endpoint = ROOT + "/" + draft["id"]
    initial = {"revision": draft["revision"]}
    sample_info = client.post(endpoint + "/sample", json=initial).json()
    return (
        endpoint,
        initial | {"model_revision": profile["revision"], "token": sample_info["token"]},
        sample_info["sample"],
    )


def test_model_maps_a_new_single_sheet_that_local_rules_cannot_parse(tmp_path):
    book = Workbook()
    book.active.append(["今年秋招，个人备注"])
    book.active.append(["东家", "做什么", "投了没", "私人联系方式"])
    book.active.append(["星舟", "平台研发", "已投", "synthetic@example.test"])
    stream = BytesIO()
    book.save(stream)
    calls = []

    def choose_columns(request):
        calls.append(json.loads(request.content)["messages"][1]["content"])
        return answer(
            {"header_row": 2, "mapping": LAYOUT["mapping"] | {"applied_on": None, "url": None}}
        )

    with open_client(tmp_path, choose_columns) as client:
        model = client.put(SETTINGS, json=FORM).json()["profile"]
        batch = client.post(ROOT, files={"file": ("样例.xlsx", stream.getvalue())}).json()
        assert batch["fresh"] and batch["preview"]["rows"] == []
        path = ROOT + "/" + batch["id"]
        current = {"revision": batch["revision"]}
        scope = client.post(path + "/sample", json=current).json()
        headings = scope["sample"]["headers"][0]["columns"]
        assert [c["label"] for c in headings] == ["东家", "做什么", "投了没"]
        assert not calls
        result = client.post(
            path + "/identify",
            json=current | {"model_revision": model["revision"], "token": scope["token"]},
        )
        assert result.status_code == 200, result.text
        assert len(calls) == 1 and json.loads(calls[0]) == scope["sample"]
        (row,) = result.json()["preview"]["rows"]
        assert (row["number"], row["company"], row["title"], row["status"]) == (
            3,
            "星舟",
            "平台研发",
            "submitted",
        )
        assert not client.get(WORK).json()["jobs"]


def test_authorized_columns_and_explicit_correction(tmp_path):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content)["messages"][1]["content"])
        return answer(LAYOUT if len(calls) == 1 else {"changes": {"title": "后端研发"}})

    with open_client(tmp_path, handler) as client:
        endpoint, auth, preview = prepare(client)
        assert not calls
        assert not client.get(endpoint).json().get("fresh")
        identified = client.post(endpoint + "/identify", json=auth)
        assert identified.status_code == 200, identified.text
        assert len(calls) == 1 and json.loads(calls[0]) == preview
        for private in ("内部投递", "星舟", "后端开发", "秋招", "jobs.example", "2026-08"):
            assert private not in calls[0]
        assert client.post(endpoint + "/identify", json=auth).status_code == 409
        draft = identified.json()
        data = {"number": 3, "revision": draft["revision"]}
        message = data | {
            "model_revision": auth["model_revision"],
            "text": "岗位改成后端研发",
            "request_id": str(uuid4()),
        }
        proposal = client.post(endpoint + "/suggest", json=message)
        assert proposal.json() == {"changes": {"title": "后端研发"}}
        assert client.post(endpoint + "/suggest", json=message).status_code == 409
        assert client.get(endpoint).json()["preview"]["rows"][0]["title"] == "后端开发"
        edit = client.post(endpoint + "/edit", json=data | proposal.json()).json()
        assert edit["preview"]["rows"][0]["title"] == "后端研发"
        assert (
            client.post(
                endpoint + "/suggest", json=message | {"request_id": str(uuid4())}
            ).status_code
            == 409
        )
        assert client.get(WORK).json()["jobs"] == []
        assert (
            client.post(endpoint + "/sample", json={"revision": edit["revision"]}).status_code
            == 409
        )
        assert len(calls) == 2 and calls[1] == message["text"]


def test_model_change_invalidates_consent(tmp_path):
    def unexpected(request):
        raise AssertionError("不能把原授权转给另一个模型")

    with open_client(tmp_path, unexpected) as client:
        endpoint, auth, _ = prepare(client)
        assert client.put(
            SETTINGS, json=FORM | {"revision": auth["model_revision"], "model": "another"}
        ).is_success
        assert client.post(endpoint + "/identify", json=auth).status_code == 409


def test_even_after_bad_output_and_restart_no_second_charge(tmp_path):
    calls = []

    def bad(request):
        calls.append(1)
        return answer({"header_row": 3000, "mapping": {}})

    with open_client(tmp_path, bad) as client:
        endpoint, auth, _ = prepare(client)
        before = client.get(endpoint).json()
        assert client.post(endpoint + "/identify", json=auth).status_code == 422
        assert client.get(endpoint).json() == before
        original = client.get(endpoint + "/original").content
        assert not client.post(ROOT, files={"file": ("改名.xlsx", original)}).json().get("fresh")
    with open_client(tmp_path, bad) as client:
        revision = client.get(SETTINGS).json()["profile"]["revision"]
        updated = client.put(SETTINGS, json=FORM | {"revision": revision}).json()["profile"]
        token = client.post(endpoint + "/sample", json={"revision": auth["revision"]}).json()[
            "token"
        ]
        assert (
            client.post(
                endpoint + "/identify",
                json=auth | {"token": token, "model_revision": updated["revision"]},
            ).status_code
            == 409
        )
        assert calls == [1]
