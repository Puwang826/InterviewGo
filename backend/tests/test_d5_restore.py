"""D5 升级和停服恢复演练。数据、模拟凭据和工作区均在测试内创建。"""

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import URL, create_engine

from app.imports import parser
from app.imports.export import JOB_SHEET
from tests.test_d4 import commit, download, no_model, upload
from tests.test_excel_store import HEAD, URL_A, excel, states
from tests.test_import_api import ROOT
from tests.test_import_assistance import answer
from tests.test_models import FORM, INTAKE, SETTINGS, WORK, Vault, open_client

MIGRATIONS = Path(__file__).resolve().parents[1] / "app" / "workspace" / "migrations"


def _check_schema(root: Path, expected: str = "head") -> None:
    if expected == "head":
        expected = ScriptDirectory(str(MIGRATIONS)).get_current_head()
        assert expected
    path = root / "workspace" / "app.sqlite"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT version_num FROM workspace_alembic_version").fetchone() == (
            expected,
        )
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert ("excel_export" in tables) == (expected != "0004_job_edits")
        assert ("application_progress" in tables) == (expected != "0004_job_edits")


def test_upgrade_preserves_corrected_job_and_history(tmp_path: Path) -> None:
    """从真实旧版迁移脚本建库，在副本上执行应用启动时的升级。"""
    old = tmp_path / "升级前"
    db_path = old / "workspace" / "app.sqlite"
    db_path.parent.mkdir(parents=True)
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS).replace("%", "%%"))
    engine = create_engine(URL.create("sqlite", database=str(db_path)))
    try:
        with engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "0004_job_edits")
            conn.exec_driver_sql(
                "INSERT INTO opportunity VALUES ('j','星舟','平台研发','星舟','平台研发',2,'t',?,0)",
                (URL_A,),
            )
            conn.exec_driver_sql("INSERT INTO application VALUES ('a','j',1,'2026-08-12')")
            conn.exec_driver_sql(
                "INSERT INTO job_edit VALUES ('j',1,'星舟','后端开发','planned',NULL,NULL,'t')"
            )
    finally:
        engine.dispose()
    _check_schema(old, "0004_job_edits")
    upgraded = shutil.copytree(old, tmp_path / "升级副本")
    with open_client(upgraded, no_model) as client:
        assert client.put(SETTINGS, json=FORM).status_code == 200
        (job,) = client.get(WORK).json()["jobs"]
        assert job == {
            "id": "j",
            "revision": 2,
            "company": "星舟",
            "title": "平台研发",
            "url": URL_A,
            "status": "submitted",
            "submitted": True,
            "applied_on": "2026-08-12",
        }
        # 只有旧名相同，需借助上一版保留的编辑历史才能找回候选。
        draft = upload(client, excel([HEAD, ["星舟", "后端开发", "待投"]]))
        assert states(draft) == ["duplicate"]
        (candidate,) = draft["preview"]["rows"][0]["candidates"]
        assert candidate["id"] == job["id"] and candidate["title"] == job["title"]
        content = download(client, 1)
        (row,) = parser.parse(content, JOB_SHEET)["rows"]
        assert (row["title"], row["url"], row["applied_on"]) == ("平台研发", URL_A, "2026-08-12")
    _check_schema(upgraded)
    _check_schema(old, "0004_job_edits")


def test_stopped_workspace_copy_resumes_draft_and_waiting_task(tmp_path: Path) -> None:
    source = tmp_path / "合成工作区"
    calls = []

    def model(request):
        calls.append(request)
        return answer({"company": "星舟", "title": None, "applied_on": None, "submitted": True})

    original = excel(
        [HEAD, ["星舟", "后端", "已投", URL_A], ["星舟", "算法", "待投"], ["云松", "测试"]]
    )
    task_id = str(uuid4())
    with open_client(source, model, Vault()) as client:
        profile = client.put(SETTINGS, json=FORM | {"persistent": True}).json()["profile"]
        saved = commit(client, upload(client, original), [2, 3])
        route = f"{ROOT}/{saved['id']}"
        client.post(
            route + "/edit",
            json={"revision": saved["revision"], "number": 4, "changes": {"title": "测试开发"}},
        ).raise_for_status()
        jobs = {j["title"]: j for j in client.get(WORK).json()["jobs"]}
        job = jobs["后端"]
        client.patch(
            "/api/v1/jobs/" + job["id"],
            json={"revision": job["revision"], "title": "平台研发"},
        ).raise_for_status()
        resume = b"D5 synthetic resume"
        client.post(
            "/api/v1/files", data={"kind": "resume"}, files={"file": ("resume.txt", resume)}
        ).raise_for_status()
        exported = download(client, 2)
        waiting = client.post(
            INTAKE,
            json={"task_id": task_id, "revision": profile["revision"], "text": "星舟已经投了"},
        ).json()
        assert len(calls) == 1 and waiting["task"]["status"] == "waiting"
        assert {j["title"] for j in waiting["task"]["choices"]} == {"平台研发", "算法"}
        draft = client.get(route).json()
        assert states(draft) == ["saved", "saved", "ready"]
        assert [row["title"] for row in draft["preview"]["rows"]] == [
            "平台研发",
            "算法",
            "测试开发",
        ]

    # TestClient 退出后业务库和检查点库均已关闭。保留备份原件，另复制到新目录使用。
    backup = shutil.copytree(source, tmp_path / "停服备份")
    restored = shutil.copytree(backup, tmp_path / "恢复目录")
    _check_schema(restored)
    with open_client(restored, no_model, Vault()) as client:
        assert not client.get(SETTINGS).json()["profile"]["has_key"]
        assert client.get(WORK).json() == waiting
        assert client.get(route + "/original").content == original
        assert client.get("/api/v1/files/" + waiting["files"][0]["id"]).content == resume
        assert upload(client, original) == draft
        assert upload(client, exported) == {"exported_jobs": 2}
        choice = {"job_id": jobs["算法"]["id"]}
        choose = f"{INTAKE}/{task_id}/choose"
        completed = client.post(choose, json=choice).json()
        assert completed["task"]["status"] == "completed"
        assert completed["task"]["job"]["id"] == choice["job_id"]
        assert len(completed["jobs"]) == 2 and all(j["submitted"] for j in completed["jobs"])
        assert client.post(choose, json=choice).json() == completed
        assert commit(client, draft, [4])["saved"] == 3
        final = client.get(WORK).json()
        assert {j["title"] for j in final["jobs"]} == {"平台研发", "算法", "测试开发"}

    with open_client(restored, no_model, Vault()) as client:
        assert client.get(WORK).json() == final
        assert client.post(choose, json=choice).json() == final
    with open_client(source, no_model, Vault()) as client:
        assert client.get(WORK).json() == waiting
        assert client.get(route).json() == draft
