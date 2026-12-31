"""收藏和申请共用临时工作区。除明确发起的一句补记外，所有路径均禁止模型调用。"""

import asyncio
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from app.pipeline import Change, Pipeline, Save
from app.workspace import WorkspaceConflict
from tests.test_d4 import commit, download, no_model, upload
from tests.test_excel_store import HEAD, excel, states
from tests.test_models import FORM, INTAKE, SETTINGS, WORK, open_client, reply
from tests.test_workspace import open_workspace

ROOT = "/api/v1/pipeline"
SAVE = ROOT + "/save"
JOBS = "/api/v1/jobs"
ENTRY = "https://careers.example/apply/771"
URL = "https://jobs.example/role(v2)?lang=zh&ref=app#jd"
JD = "职责\n  开发客服助手，参与订单工具设计。\n"


def form(**fields):
    return {
        "operation_id": str(uuid4()),
        "company": "星舟",
        "title": "后端开发",
        "url": URL,
    } | fields


def post(client, url, data):
    response = client.post(url, json=data)
    assert response.is_success, response.text
    return response.json()


def action(job, name, **fields):
    return {"operation_id": str(uuid4()), "action": name, "revision": job["revision"]} | fields


def change(client, job, name, **fields):
    return post(client, ROOT + "/" + job["id"], action(job, name, **fields))["item"]


def detail(client, job):
    response = client.get(ROOT + "/" + job["id"])
    assert response.is_success
    return response.json()


def candidates(choices):
    return [{"id": x["id"], "revision": x["revision"]} for x in choices]


def attach(client, text, kind="resume"):
    response = client.post("/api/v1/files", data={"kind": kind}, files={"file": ("简历.txt", text)})
    assert response.is_success
    return response.json()["files"][0]


def sql(tmp_path, query):
    path = tmp_path / "workspace" / "app.sqlite"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute(query).fetchall()


def test_explicit_start_draft_and_cancel_keep_saved_job(tmp_path):
    with open_client(tmp_path, no_model) as client:
        assert client.post(SAVE, json=form()).status_code == 409
        client.put(SETTINGS, json=FORM).raise_for_status()
        assert client.get(ROOT).json() == {"items": []}
        original = form()
        saved = post(client, SAVE, original)["item"]
        route = ROOT + "/" + saved["id"]
        assert (saved["stage"], saved["status"], saved["submitted"]) == ("saved", "planned", False)
        assert saved["resume_id"] is saved["started_at"] is saved["entry_url"] is None
        assert not saved["has_jd"] and detail(client, saved)["jd"] is None
        assert post(client, SAVE, original) == {"item": saved}
        assert client.get(ROOT).json() == {"items": [saved]}
        assert sql(tmp_path, "SELECT * FROM application") == []
        assert sql(tmp_path, "SELECT * FROM job_description") == []
        assert client.post(SAVE, json=original | {"company": "另一家公司"}).status_code == 409

        start = action(saved, "start", entry_url=ENTRY)
        active = post(client, route, start)["item"]
        assert active["stage"] == "active" and active["entry_url"] == ENTRY
        assert active["url"] == URL and active["started_at"]
        assert change(client, active, "start") == active
        assert client.post(route, json=action(saved, "submit")).status_code == 409
        draft = change(client, active, "draft")
        assert draft["stage"] == "draft" and not draft["submitted"]
        assert draft["entry_url"] == ENTRY and draft["started_at"] == active["started_at"]
        assert draft["status"] == "planned"
        listing = client.get(WORK).json()["jobs"][0]
        assert listing["status"] == "planned" and listing["stage"] == "draft"
        assert sql(tmp_path, "SELECT submitted, applied_on FROM application") == [(0, None)]
    with open_client(tmp_path, no_model) as client:
        assert client.get(ROOT).json() == {"items": [draft]}
        kept = change(client, draft, "cancel")
        assert kept["stage"] == "saved" and kept["url"] == URL
        assert kept["started_at"] is kept["entry_url"] is None
        assert "stage" not in client.get(WORK).json()["jobs"][0]
        # 重放断网前已生效的开始、收藏操作，不恢复草稿或再开申请。
        assert post(client, route, start) == post(client, SAVE, original) == {"item": kept}
        assert client.post(route, json=start | {"action": "draft"}).status_code == 409
        assert client.post(route, json=action(kept, "cancel")).status_code == 409
        submitted = change(client, change(client, kept, "start"), "submit")
        assert submitted["applied_on"] is submitted["resume_id"] is None
        assert sql(tmp_path, "SELECT submitted FROM application") == [(1,)]


def test_resume_version_is_explicit_and_only_for_confirmed_submissions(tmp_path):
    with open_client(tmp_path, no_model) as client:
        client.put(SETTINGS, json=FORM).raise_for_status()
        job = post(client, SAVE, form())["item"]
        route = ROOT + "/" + job["id"]
        first = attach(client, b"v1")
        second = attach(client, b"v2")
        notes = attach(client, b"not a resume", "material")
        assert (
            client.post(route, json=action(job, "resume", resume_id=second["id"])).status_code
            == 409
        )
        draft = change(client, job, "draft", entry_url=ENTRY)
        for invalid in ("unknown", notes["id"]):
            bad = action(draft, "submit", resume_id=invalid)
            assert client.post(route, json=bad).status_code == 422
        assert client.get(ROOT).json()["items"] == [draft]
        request = action(draft, "submit", applied_on="2026-09-01", resume_id=second["id"])
        submitted = post(client, route, request)["item"]
        assert submitted["stage"] == submitted["status"] == "submitted"
        assert submitted["resume_id"] == second["id"] and submitted["entry_url"] == ENTRY
        assert submitted["applied_on"] == "2026-09-01"
        assert change(client, submitted, "submit") == submitted
        for item in (
            action(submitted, "draft"),
            action(submitted, "cancel"),
            action(submitted, "start"),
            action(submitted, "submit", resume_id=first["id"]),
            action(submitted, "submit", applied_on="2026-11-01"),
        ):
            assert client.post(route, json=item).status_code == 409
        assert attach(client, b"v3")["version"] == 3
        assert client.post(route, json=action(submitted, "resume")).status_code == 422
        assert sql(tmp_path, "SELECT submitted, applied_on FROM application") == [(1, "2026-09-01")]
    with open_client(tmp_path, no_model) as client:
        assert detail(client, job)["resume_id"] == second["id"]
        assert client.get("/api/v1/files/" + second["id"]).content == b"v2"
        corrected = change(client, submitted, "resume", resume_id=first["id"])
        assert corrected["resume_id"] == first["id"]
        assert post(client, route, request)["item"] == corrected
        cleared = change(client, corrected, "resume", resume_id=None)
        assert cleared["resume_id"] is None and cleared["stage"] == "submitted"
        linked = change(client, cleared, "resume", resume_id=second["id"])
        for status in ("planned", "submitted"):
            client.patch(
                JOBS + "/" + job["id"], json={"revision": linked["revision"], "status": status}
            ).raise_for_status()
            linked = detail(client, job)
            assert linked["resume_id"] is linked["entry_url"] is linked["started_at"] is None
        assert linked["stage"] == "submitted"
        assert sql(tmp_path, "SELECT count(*) FROM application") == [(1,)]


def test_jd_only_when_chosen_and_duplicate_does_not_replace_it(tmp_path):
    with open_client(tmp_path, no_model) as client:
        client.put(SETTINGS, json=FORM).raise_for_status()
        job = post(client, SAVE, form(url=None))["item"]
        versions = ROOT + "/" + job["id"] + "/descriptions"
        assert client.get(versions).json() == {"versions": []}
        assert client.get(ROOT + "/missing/descriptions").status_code == 404
        duplicate = form(jd=JD)
        options = post(client, SAVE, duplicate)["choices"]
        assert candidates(options) == candidates([job])
        assert not detail(client, job)["has_jd"]
        assert sql(tmp_path, "SELECT count(*) FROM job_description") == [(0,)]
        decision = dict(decision="existing", job_id=job["id"], candidates=candidates(options))
        attached = post(client, SAVE, duplicate | decision)["item"]
        assert attached["has_jd"] and attached["url"] == URL
        assert "jd" not in attached and "jd" not in client.get(ROOT).json()["items"][0]
        first = detail(client, job)
        assert first["jd"] == JD and first["jd_url"] == URL and first["jd_at"]

        old_page = form(url=ENTRY, jd="保存旧页面不覆盖现有描述")
        stale = old_page | decision
        assert client.post(SAVE, json=stale).status_code == 409
        decision["candidates"] = candidates(post(client, SAVE, old_page)["choices"])
        assert post(client, SAVE, old_page | decision)["item"] == attached
        assert detail(client, job) == first
        other = form(company="不同公司", title="不同岗位", url=ENTRY)
        # 显式关联过的另一链接也能命中同一岗位，旧链接不替换当前链接。
        assert candidates(post(client, SAVE, other)["choices"]) == candidates([attached])
        changed = change(client, attached, "jd", jd="更新的职责", jd_url=ENTRY)
        assert change(client, changed, "jd", jd="更新的职责", jd_url=ENTRY) == changed
        assert changed["stage"] == "saved" and detail(client, job)["jd"] == "更新的职责"
        assert sql(tmp_path, "SELECT body, source_url FROM job_description ORDER BY revision") == [
            (JD, URL),
            ("更新的职责", ENTRY),
        ]
        # 只改岗位链接不会改掉旧 JD 的来源地址。
        client.patch(
            JOBS + "/" + job["id"], json={"revision": changed["revision"], "url": None}
        ).raise_for_status()
        assert detail(client, job)["jd_url"] == ENTRY
        assert sql(tmp_path, "SELECT * FROM application") == []
    with open_client(tmp_path, no_model) as client:
        latest, prior = client.get(versions).json()["versions"]
        assert prior == {
            "jd": JD,
            "jd_url": URL,
            "jd_at": first["jd_at"],
            "revision": attached["revision"],
        }
        assert latest == {
            "jd": "更新的职责",
            "jd_url": ENTRY,
            "jd_at": detail(client, job)["jd_at"],
            "revision": changed["revision"],
        }


def test_import_source_alias_new_batch_and_stale_selection(tmp_path):
    with open_client(tmp_path, no_model) as client:
        client.put(SETTINGS, json=FORM).raise_for_status()
        data = excel([HEAD, ["星舟", "后端开发", "已投", URL], ["未明", "分析", None]])
        draft = upload(client, data)
        route = "/api/v1/imports/" + draft["id"] + "/edit"
        change_name = {"revision": draft["revision"], "number": 2, "changes": {"title": "后端研发"}}
        commit(client, post(client, route, change_name), [2, 3])
        jobs = {item["title"]: item for item in client.get(ROOT).json()["items"]}
        assert jobs["分析"]["stage"] == "unknown"
        original = jobs["后端研发"]
        assert original["stage"] == "submitted"
        assert original["source"].endswith("第 2 行")
        assert jobs["分析"]["source"].endswith("第 3 行")
        old_name = form(url=ENTRY, jd=JD)
        options = post(client, SAVE, old_name)["choices"]
        assert len(options) == 1 and options[0]["source"].endswith("第 2 行")
        assert options[0]["id"] == original["id"]
        create = old_name | {"decision": "new", "candidates": candidates(options)}
        assert client.post(SAVE, json=create | {"candidates": []}).status_code == 409
        assert (
            client.post(
                SAVE, json=create | {"decision": "existing", "job_id": jobs["分析"]["id"]}
            ).status_code
            == 422
        )
        sibling = post(client, SAVE, create)["item"]
        assert sibling["id"] != original["id"] and sibling["stage"] == "saved"
        assert detail(client, original)["jd"] is None and detail(client, sibling)["jd"] == JD
        assert client.get(ROOT + "/" + original["id"] + "/descriptions").json() == {"versions": []}
        assert client.post(SAVE, json=create | {"operation_id": str(uuid4())}).status_code == 409
        options = post(client, SAVE, form())["choices"]
        assert {item["id"] for item in options} == {original["id"], sibling["id"]}
        assert states(upload(client, data)) == ["saved", "saved"]
        download(client, 3)
        assert sql(tmp_path, "SELECT count(*) FROM application") == [(1,)]


def test_manual_or_chat_submission_closes_pending_and_preserves_job_identity(tmp_path):
    calls = []

    def respond(request):
        calls.append(request)
        return reply()

    with open_client(tmp_path, respond) as client:
        revision = client.put(SETTINGS, json=FORM).json()["profile"]["revision"]
        saved = post(client, SAVE, form())["item"]
        active = change(client, saved, "start", entry_url=ENTRY)
        route = JOBS + "/" + saved["id"]
        update = {"revision": active["revision"], "url": None}
        client.patch(route, json=update).raise_for_status()
        assert detail(client, saved)["stage"] == "active"
        post(client, JOBS, form_manual := {k: v for k, v in form().items() if k != "url"})
        submitted = detail(client, saved)
        assert submitted["stage"] == "submitted" and submitted["entry_url"] == ENTRY
        assert post(client, JOBS, form_manual)["jobs"][0]["id"] == saved["id"]
        client.patch(
            route, json={"revision": submitted["revision"], "status": "planned"}
        ).raise_for_status()
        change(client, detail(client, saved), "draft")
        text = {"text": "我已经投了星舟的后端开发。", "task_id": str(uuid4()), "revision": revision}
        assert post(client, INTAKE, text)["task"]["status"] == "completed"
        assert post(client, INTAKE, text)["jobs"][0]["id"] == saved["id"]
        assert len(calls) == 1 and detail(client, saved)["stage"] == "submitted"
        assert sql(tmp_path, "SELECT submitted FROM application") == [(1,)]
        assert sql(tmp_path, "SELECT pending FROM application_progress") == [(None,)]


def test_invalid_input_never_writes_jd_or_application(tmp_path):
    with open_client(tmp_path, no_model) as client:
        client.put(SETTINGS, json=FORM).raise_for_status()
        for bad in (
            form(url="javascript:alert(1)"),
            form(jd=" " * 5),
            form(jd="超" * 12001),
            form(url="https://a:b@company.example/job"),
            form(title="岗位（https://jobs.example/conflict）"),
            form(decision="existing", job_id="made-up"),
        ):
            assert client.post(SAVE, json=bad).status_code in (409, 422)
        assert client.get(ROOT).json() == {"items": []}
        saved = post(
            client, SAVE, form(title="平台开发（https://jobs.example/42）（北京）", url=None)
        )["item"]
        assert saved["title"] == "平台开发（北京）" and saved["url"] == "https://jobs.example/42"
        for action_name, kwargs in (
            ("submit", {"applied_on": "2026-02-31"}),
            ("submit", {"jd": JD}),
            ("start", {"resume_id": "invented"}),
            ("start", {"applied_on": "2026-02-10"}),
            ("draft", {"entry_url": "file:///C:/private"}),
            ("jd", {}),
            ("jd", {"jd": JD, "jd_url": "https://u:p@jobs.example/job"}),
        ):
            response = client.post(
                ROOT + "/" + saved["id"], json=action(saved, action_name, **kwargs)
            )
            assert response.status_code == 422
        assert client.get(ROOT).json() == {"items": [saved]}
        assert sql(tmp_path, "SELECT * FROM application") == []
        assert sql(tmp_path, "SELECT * FROM job_description") == []


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_atomic_replay_and_receipt_failure(tmp_path):
    async with open_workspace(tmp_path) as store:

        async def write(request, job_id=None):
            async with store.transaction(write=True) as conn:
                return await Pipeline(store, conn).write(request, job_id)

        create = Save(**form())
        first, second = await asyncio.gather(write(create), write(create))
        assert first == second
        saved = first["item"]
        job_id = saved["id"]
        # 两个并发不同动作只有一个可用同一修订号生效。
        replies = await asyncio.gather(
            write(Change(**action(saved, "start")), job_id),
            write(Change(**action(saved, "draft")), job_id),
            return_exceptions=True,
        )
        assert sum(isinstance(x, WorkspaceConflict) for x in replies) == 1
        active = next(x["item"] for x in replies if isinstance(x, dict))
        async with store.transaction(write=True) as conn:
            await conn.exec_driver_sql(
                "CREATE TRIGGER fail_receipt BEFORE INSERT ON pipeline_receipt "
                "BEGIN SELECT RAISE(ABORT, 'simulated failure'); END"
            )
        with pytest.raises(IntegrityError):
            await write(Change(**action(active, "submit")), job_id)
        async with store.transaction() as conn:
            assert await Pipeline(store, conn).item(job_id) == active
            assert (await conn.exec_driver_sql("SELECT submitted FROM application")).all() == [(0,)]
