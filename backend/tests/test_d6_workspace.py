"""D6 本机工作区、资料库、配对和跨专员授权边界。"""

import asyncio
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.agent.collaboration import dispatch
from app.models.chat import Completion, ModelError
from app.organizer import NoSuggestion, verify_extract, verify_outline
from tests.test_models import HEADERS, SETTINGS, WORK
from tools.d6 import ADDRESS, create_d6_app, run_directory

LIB = "/api/v1/library"
BRIDGE = "/api/v1/bridge"
PIPE = "/api/v1/pipeline"
EXT = {"Origin": "chrome-extension://" + "a" * 32}
CONFIG = {"provider": "custom", "model": "d6", "base_url": ADDRESS, "revision": 0}


def connect(folder):
    return TestClient(create_d6_app(folder), headers=HEADERS)


def issue(client):
    result = client.post(BRIDGE + "/code")
    assert result.is_success, result.text
    return result.json()["code"]


def pair(client):
    code = issue(client)
    grant = client.post(BRIDGE + "/pair", json={"code": code}, headers=EXT)
    assert grant.is_success, grant.text
    assert client.post(BRIDGE + "/pair", json={"code": code}, headers=EXT).status_code == 403
    return EXT | {"Authorization": "Bearer " + grant.json()["token"]}


def test_desktop_accepts_only_current_paired_extension_and_local_clicks(tmp_path):
    folder = run_directory(tmp_path, None)
    path = BRIDGE + "/desktop"
    with connect(folder) as client:
        assert client.put(SETTINGS, json=CONFIG).is_success
        relay = client.app.state.desktop
        assert not relay.connected()
        token = pair(client)["Authorization"].split()[1]
        for headers in (
            {},
            {"Origin": "https://jobs.example"},
            {"Origin": "chrome-extension://" + 32 * "b"},
        ):
            with (
                pytest.raises(WebSocketDisconnect),
                client.websocket_connect(path, headers=headers),
            ):
                pytest.fail("untrusted caller")
        with client.websocket_connect(path, headers=EXT) as ws:
            ws.send_text("wrong")
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
        with client.websocket_connect(path, headers=EXT) as ws:
            ws.send_text(token)
            assert ws.receive_text() == "ready"
            ws.send_text("ping")
            assert relay.connected()
            pending = client.portal.start_task_soon(relay.read, "anchor")
            request = ws.receive_json()
            assert set(request) == {"id", "kind"} and request["kind"] == "anchor"
            ws.send_json(
                {**request, "host": "test.example", "url": "", "nodes": [], "truncated": False}
            )
            assert pending.result(timeout=2)["page"] == request["id"]
            assert client.get(PIPE).json()["items"] == []
            assert client.delete(BRIDGE).is_success
            assert not relay.connected()
            ws.send_text("ping")
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
        assert not relay.connected()
        assert client.get("/__d6").json()["events"] == []


def test_pairing_single_connection_restricted_scope_expiry_and_revoke(tmp_path):
    folder = run_directory(tmp_path, None)
    with connect(folder) as client:
        assert client.post(BRIDGE + "/code").status_code == 409
        client.put(SETTINGS, json=CONFIG)
        for headers in [EXT, {"Origin": "https://example.org"}, {"Sec-Fetch-Site": "cross-site"}]:
            assert client.get(PIPE, headers=headers).status_code == 403
            assert client.post(BRIDGE + "/code", headers=headers).status_code == 403
        code = issue(client)
        other = "11111111" if code != "11111111" else "00000000"
        for _ in range(5):
            assert (
                client.post(BRIDGE + "/pair", json={"code": other}, headers=EXT).status_code == 403
            )
        assert client.post(BRIDGE + "/pair", json={"code": code}, headers=EXT).status_code == 403
        auth = pair(client)
        for url in [LIB, WORK, SETTINGS, BRIDGE]:
            assert client.get(url, headers=auth).status_code == 403
        assert client.get(PIPE, headers=auth).is_success
        assert (
            client.get(
                PIPE, headers=auth | {"Origin": "chrome-extension://" + "b" * 32}
            ).status_code
            == 403
        )
        ctx = client.get(BRIDGE + "/context", headers=auth).json()
        assert ctx == {"host": "127.0.0.1:18316", "model": "d6", "revision": 1, "resumes": []}
        fresh = pair(client)
        assert client.delete(BRIDGE + "/context", headers=auth).status_code == 403
        assert client.get(PIPE, headers=fresh).is_success
        assert client.delete(BRIDGE + "/context", headers=fresh).is_success
        assert client.get(PIPE, headers=fresh).status_code == 403
        fresh = pair(client)
        client.app.state.pairing.until = 0
        assert client.get(PIPE, headers=fresh).status_code == 403
        fresh = pair(client)
    with connect(folder) as client:
        assert client.get(PIPE, headers=fresh).status_code == 403
        assert client.get(BRIDGE).json() == {"connected": False}


def test_library_without_jobs_full_note_history_and_limited_web_save(tmp_path):
    folder = run_directory(tmp_path, None)
    note_id = uuid4().hex
    note_path = LIB + "/" + note_id
    note = dict(kind="note", title="项目", revision=0, body="  原话\n\n", tags=["项目", "项目"])
    with connect(folder) as client:
        client.put(SETTINGS, json=CONFIG)
        scope = client.get(LIB).json()["scope"]
        assert len(scope) == 32
        f = client.post(LIB + "/folders", json={"name": "资料"}).json()
        assert client.post(LIB + "/folders", json={"name": " 资料 "}).status_code == 409
        old = client.put(note_path, json=note).json()
        assert old["tags"] == ["项目"] and old["body"] == note["body"]
        web_path = LIB + "/" + uuid4().hex
        web = dict(
            kind="web",
            title="参考资料",
            url="https://example.org/a?q=1",
            revision=0,
            related=[note_id],
            folder_id=f["id"],
        )
        assert client.put(web_path, json=web | {"body": "不应留存"}).status_code == 422
        assert client.put(web_path, json=web | {"url": "file:///C:/example.txt"}).status_code == 422
        link = client.put(web_path, json=web).json()
        assert link["body"] == ""
        assert client.put(
            web_path, json=web | {"body": "本人提供的节选", "revision": 1, "keep_body": True}
        ).is_success
        assert client.put(note_path, json=note | {"revision": 1, "body": "新版"}).is_success
        assert client.put(note_path, json=note | {"revision": 1, "body": "旧页"}).status_code == 409
        assert client.get(WORK).json()["jobs"] == []
    with connect(folder) as client:
        assert client.get(LIB).json()["scope"] == scope
        assert client.get(note_path + "/history").json()["versions"] == [old]
        indexed = {e["id"]: e for e in client.get(LIB).json()["entries"]}
        assert indexed[note_id]["body"] == "新版"
        assert indexed[link["id"]]["body"] == "本人提供的节选"
        assert indexed[link["id"]]["related"] == [note_id]
        assert client.get("/__d6").json()["events"] == []
    with connect(run_directory(tmp_path, None)) as other:
        other.put(SETTINGS, json=CONFIG)
        assert other.get(LIB).json()["scope"] != scope


def test_library_same_name_versions_link_to_exact_job(tmp_path):
    with connect(run_directory(tmp_path, None)) as client:
        client.put(SETTINGS, json=CONFIG)
        files = "/api/v1/files"
        for text in (b"version 1", b"version 2"):
            upload = client.post(
                files, files={"file": ("resume.md", text)}, data={"kind": "resume"}
            )
            assert upload.is_success, upload.text
        original = next(f for f in upload.json()["files"] if f["version"] == 1)
        item = client.post(
            PIPE + "/save", json={"company": "星舟", "title": "研发", "operation_id": str(uuid4())}
        ).json()["item"]
        data = dict(kind="resume", title="resume.md", revision=0, job_ids=[item["id"]])
        url = LIB + "/" + original["id"]
        assert client.put(url, json=data | {"title": "test"}).status_code == 422
        assert client.put(url, json=data | {"body": "replaced"}).status_code == 422
        assert client.put(url, json=data | {"related": [uuid4().hex]}).status_code == 404
        assert client.put(url, json=data).is_success
        assert client.get(LIB + "/linked/" + item["id"]).json() == {
            "entries": [{"id": original["id"], "title": "resume.md"}]
        }
        assert client.get(files + "/" + original["id"]).content == b"version 1"
        assert client.get(PIPE + "/" + item["id"]).json()["resume_id"] is None
        assert not client.get(WORK).json()["jobs"][0]["submitted"]


def test_no_implicit_organization_or_duplicate_billing(tmp_path):
    folder = run_directory(tmp_path, None)
    args = {
        "title": "项目记录",
        "model_revision": 1,
        "request_id": str(uuid4()),
        "folders": ["项目"],
        "related": ["候选 A"],
        "text": "一段摘录",
    }
    with connect(folder) as client:
        client.put(SETTINGS, json=CONFIG)
        assert client.post(LIB + "/organize", json=args).status_code == 422
        assert client.post(LIB + "/organize", json=args | {"confirm": False}).status_code == 422
        assert client.get("/__d6").json()["events"] == []
        args["confirm"] = True
        response = client.post(LIB + "/organize", json=args)
        assert response.is_success, response.text
        assert response.json()["related"] == ["候选 A"]
        assert client.get(LIB).json()["entries"] == []
    with connect(folder) as client:
        assert client.post(LIB + "/organize", json=args).status_code == 409
        assert client.get("/__d6").json()["events"] == ["organize"]
    for db in (folder / "workspace").glob("*.sqlite"):
        assert "一段摘录".encode() not in db.read_bytes()


def test_reading_only_does_not_save_or_invent_web_text(tmp_path):
    folder = run_directory(tmp_path, None)
    text = "临时阅读材料不入库。\n第二点另有条件。"
    with connect(folder) as client:
        client.put(SETTINGS, json=CONFIG)
        url = LIB + "/extract"
        args = dict(request_id=str(uuid4()), model_revision=1, confirm=True, text=text)
        for invalid in ({"text": ""}, {"url": "https://example.org"}, {"confirm": False}):
            assert client.post(url, json=args | invalid).status_code == 422
        assert client.get("/__d6").json()["events"] == []
        assert client.post(url, json=args).json() == {"quotes": [text.splitlines()[0]]}
        assert client.post(url, json=args).status_code == 409
        assert client.get("/__d6").json()["events"] == ["extract"]
        assert client.get(LIB).json()["entries"] == []
    for db in (folder / "workspace").glob("*.sqlite"):
        assert "临时阅读材料不入库".encode() not in db.read_bytes()
    with pytest.raises(NoSuggestion):
        verify_extract("extract", {"text": text}, {"quotes": ["根据标题猜测的内容"]})
    original = text.splitlines()
    result = verify_extract(
        "extract", {"text": text}, {"quotes": list(reversed(original)) + original}
    )
    assert result["quotes"] == original


def test_outline_requires_consent_preserves_notes_and_rejects_replay(tmp_path):
    with connect(run_directory(tmp_path, None)) as client:
        client.put(SETTINGS, json=CONFIG)
        url = LIB + "/outline"
        args = dict(request_id=str(uuid4()), model_revision=1, confirm=False, text="段一\n\n段二")
        assert client.post(url, json=args).status_code == 422
        args["confirm"] = True
        assert client.post(url, json=args | {"text": "段落\n\n" * 201}).status_code == 422
        assert client.get("/__d6").json()["events"] == []
        response = client.post(url, json=args)
        assert response.json() == {"sections": [{"start": 1, "heading": "练习要点"}]}
        assert client.get(LIB).json()["entries"] == []
        assert client.post(url, json=args).status_code == 409
        assert client.get("/__d6").json()["events"] == ["outline"]


def test_outline_rejects_extra_content_and_invalid_boundaries():
    payload = {"paragraphs": ["一", "二", "三"]}
    start = {"start": 1, "heading": "笔记"}
    for rows in (
        [],
        [start, start],
        [start | {"start": 2}],
        [start, start | {"start": 4}],
        [start, start | {"start": 3}, start | {"start": 2}],
        [start | {"body": "改写"}],
        [start | {"heading": "[链接](https://example.org)"}],
    ):
        with pytest.raises(NoSuggestion):
            verify_outline("outline", payload, {"sections": rows})


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_agents_parallel_handoffs_isolated_and_verified():
    calls = []

    class Fake:
        async def request_json(self, conn, instruction, text, *, max_tokens):
            payload = json.loads(text)
            calls.append(payload)
            await asyncio.sleep(0)
            match payload["mode"]:
                case "organize":
                    fields = {"folder": None, "tags": ["项目"], "related": [], "reason": "项目标题"}
                case "compare":
                    fields = {
                        "items": [
                            {"kind": "match", "jd": "工具", "resume": "接口", "reason": "示例"}
                        ]
                    }
                case _:
                    fields = {
                        "drafts": [{"text": "本人测试", "evidence": "测试", "field": "项目"}],
                        "review": [],
                    }
            return Completion(fields, 1, None, None)

    async def run(mode, **params):
        return await dispatch(
            mode=mode,
            payload=dict(mode=mode, **params),
            request_id=str(uuid4()),
            chat=Fake(),
            connection=None,
        )

    compare, form, organize = await asyncio.gather(
        run("compare", jd="工具", resume="接口"),
        run(
            "form",
            job={"company": "岗位乙", "title": "测试"},
            jd="测试",
            resume="测试",
            prompt="核对经历",
        ),
        run("organize", title="笔记", folders=[], related=[], text="不要外传"),
    )
    assert len(calls) == 3 and len({c["mode"] for c in calls}) == 3
    assert "items" in compare.fields and "drafts" in form.fields and "tags" in organize.fields
    assert all("不要外传" not in str(c) for c in calls if c["mode"] != "organize")
    with pytest.raises(ValueError):
        await run("compare", jd="工具", resume="接口", history="范围外")
    with pytest.raises(ValueError):
        await run("form", job={"company": "岗位乙", "title": "测试", "history": "范围外"})
    assert len(calls) == 3
    with pytest.raises(ModelError):
        await run("compare", jd="工具", resume="没有提及")
    assert len(calls) == 4
