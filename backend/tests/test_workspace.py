"""D1 正式工作区自检，只使用临时目录和合成数据。"""

import asyncio
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from sqlalchemy import URL, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from app.workspace import Workspace, WorkspaceConflict, WorkspaceMissing

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@asynccontextmanager
async def open_workspace(directory: Path) -> AsyncIterator[Workspace]:
    engine = create_async_engine(
        URL.create("sqlite+aiosqlite", database=str(directory / "app.sqlite"))
    )

    @event.listens_for(engine.sync_engine, "connect")
    def enable_constraints(connection, _):
        connection.execute("PRAGMA foreign_keys = ON")

    try:
        workspace = Workspace(engine, directory)
        await workspace.initialize()
        yield workspace
    finally:
        await engine.dispose()


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[Workspace]:
    async with open_workspace(tmp_path) as workspace:
        yield workspace


async def test_fresh_workspace_and_restart(tmp_path: Path) -> None:
    database = tmp_path / "app.sqlite"
    db = sqlite3.connect(database)
    try:
        db.execute("CREATE TABLE unrelated (value TEXT)")
        db.execute("INSERT INTO unrelated VALUES ('keep')")
        db.commit()
    finally:
        db.close()
    async with open_workspace(tmp_path) as store:
        assert await store.list_jobs() == []
        assert await store.list_files() == []
        assert await store.receipt("op") is None
        job = await store.submit("op", "星舟", "算法实习")
        assert job == {
            "id": job["id"],
            "company": "星舟",
            "title": "算法实习",
            "revision": 1,
            "status": "submitted",
            "url": None,
            "submitted": True,
            "applied_on": None,
        }
        renamed = await store.rename(job["id"], "推荐算法", 1)
        assert renamed == dict(job, title="推荐算法", revision=2)
    async with open_workspace(tmp_path) as store:
        assert await store.receipt("op") == job
        assert await store.submit("op", "星舟", "算法实习") == job
        assert await store.list_jobs() == [renamed]
        with pytest.raises(WorkspaceConflict):
            await store.submit("op", "星舟", "推荐算法")
    db = sqlite3.connect(database)
    try:
        assert db.execute("SELECT value FROM unrelated").fetchone() == ("keep",)
        assert db.execute("SELECT count(*) FROM application").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM workspace_alembic_version").fetchone() == (1,)
    finally:
        db.close()


async def test_edit_keeps_one_application_and_history_per_revision(store: Workspace) -> None:
    original = await store.submit("manual", "云松", "技术实习", "2026-11-18")
    job_id = original["id"]
    async with store.transaction() as conn:
        first_id = (await conn.exec_driver_sql("SELECT id FROM application")).scalar_one()
    change = {
        "company": "云山",
        "title": "平台研发",
        "url": "https://jobs.example/1",
        "status": "planned",
    }
    planned = await store.edit_job(job_id, 1, change)
    assert not planned["submitted"] and planned["applied_on"] is None
    assert await store.edit_job(job_id, 2, change) == planned
    with pytest.raises(WorkspaceConflict):
        await store.edit_job(job_id, 1, {"status": "submitted"})
    final = await store.edit_job(job_id, 2, {"status": "submitted", "applied_on": "2026-12-01"})
    assert final["id"] == job_id and final["revision"] == 3
    assert await store.receipt("manual") == original
    async with store.transaction() as conn:
        assert (
            await conn.exec_driver_sql("SELECT id,submitted,applied_on FROM application")
        ).one() == (first_id, 1, "2026-12-01")
        assert (
            await conn.exec_driver_sql(
                "SELECT revision,company,title,status,applied_on,url FROM job_edit ORDER BY revision"
            )
        ).all() == [
            (1, "云松", "技术实习", "submitted", "2026-11-18", None),
            (2, "云山", "平台研发", "planned", None, change["url"]),
        ]


async def test_edit_rolls_back_all_fields_on_application_failure(store: Workspace) -> None:
    before = await store.submit("item", "青园", "软件研发", "2026-12-04")
    async with store.transaction(write=True) as conn:
        await conn.exec_driver_sql(
            "CREATE TRIGGER fail_update BEFORE UPDATE ON application "
            "BEGIN SELECT RAISE(ABORT, 'simulated failure'); END"
        )
    with pytest.raises(IntegrityError):
        await store.edit_job(
            before["id"],
            1,
            {"company": "青原", "status": "unknown", "url": "https://jobs.example/8"},
        )
    assert await store.list_jobs() == [before]
    async with store.transaction() as conn:
        assert (await conn.exec_driver_sql("SELECT count(*) FROM job_edit")).scalar_one() == 0


async def test_same_title_and_duplicate_clicks(store: Workspace) -> None:
    args = ("星舟", "后端开发", "2026-01-02")
    original, replay, other = await asyncio.gather(
        store.submit("one", *args),
        store.submit("one", *args),
        store.submit("two", *args),
    )
    assert original == replay == other
    assert original["applied_on"] == "2026-01-02"
    assert await store.submit("three", " 星舟 ", "后端开发") == original
    assert await store.receipt("two") == original
    assert await store.list_jobs() == [original]
    with pytest.raises(WorkspaceConflict):
        await store.submit("different", "星舟", "后端开发", "2026-01-03")
    assert await store.receipt("different") is None
    sibling = await store.submit("sibling", "星舟", "算法实习")
    assert sibling["id"] != original["id"]
    with pytest.raises(WorkspaceConflict):
        await store.rename(sibling["id"], "后端开发", 1)
    assert len(await store.list_jobs()) == 2


async def test_revision_and_selected_job(store: Workspace) -> None:
    saved = await store.submit("first", "云松", "平台研发")
    target = {"job_id": saved["id"], "expected_revision": saved["revision"]}
    assert await store.submit("checked", "云松", "平台研发", **target) == saved
    with pytest.raises(WorkspaceConflict):
        await store.submit("wrong", "云松", "开发", **target)
    changes = await asyncio.gather(
        store.rename(saved["id"], "开发", 1),
        store.rename(saved["id"], "研发", 1),
        return_exceptions=True,
    )
    assert sum(isinstance(result, WorkspaceConflict) for result in changes) == 1
    assert await store.submit("checked", "云松", "平台研发", **target) == saved
    with pytest.raises(WorkspaceConflict):
        await store.submit("stale", "云松", "平台研发", **target)
    assert await store.receipt("stale") is None
    assert (await store.list_jobs())[0]["revision"] == 2
    with pytest.raises(WorkspaceMissing):
        await store.rename("other", "开发", 1)
    with pytest.raises(WorkspaceMissing):
        await store.submit("missing", "云松", "开发", job_id="missing", expected_revision=1)


async def test_failed_receipt_rolls_back_application(store: Workspace, tmp_path: Path) -> None:
    db = sqlite3.connect(tmp_path / "app.sqlite")
    try:
        db.execute(
            "CREATE TRIGGER reject_receipt BEFORE INSERT ON submission_receipt "
            "BEGIN SELECT RAISE(ABORT, 'simulated failure'); END"
        )
        with pytest.raises(IntegrityError):
            await store.submit("abort", "星舟", "算法实习")
        assert await store.receipt("abort") is None
        assert await store.list_jobs() == []
        assert db.execute("SELECT count(*) FROM application").fetchone() == (0,)
    finally:
        db.close()


async def test_versions_survive_restart_without_creating_jobs(tmp_path: Path) -> None:
    async with open_workspace(tmp_path) as store:
        first = await store.save_file("resume", "简历.md", b"one")
        second = await store.save_file("resume", "简历.md", b"two")
        notes = await store.save_file("material", "简历.md", b"notes")
        assert [f["version"] for f in (first, second, notes)] == [1, 2, 1]
        assert first["id"] != second["id"]
    async with open_workspace(tmp_path) as store:
        files = await store.list_files()
        assert {f["id"] for f in files} == {first["id"], second["id"], notes["id"]}
        for record, data in [(first, b"one"), (second, b"two"), (notes, b"notes")]:
            info, path = await store.get_file(record["id"])
            assert info == record
            assert path.parent == tmp_path.resolve() / "files"
            assert path.name != record["name"]
            assert path.read_bytes() == data
            assert record["size"] == len(data)
        assert await store.list_jobs() == []
        with pytest.raises(WorkspaceMissing):
            await store.get_file("../app.sqlite")
        _, path = await store.get_file(first["id"])
        path.unlink()
        with pytest.raises(WorkspaceMissing):
            await store.get_file(first["id"])


async def test_file_validation_and_concurrent_versions(store: Workspace, tmp_path: Path) -> None:
    for name in ("../x.txt", r"C:\x.txt", "x.txt:stream", "CON.txt", "x.exe", "x.txt\n"):
        with pytest.raises(ValueError):
            await store.save_file("resume", name, b"fake")
    for kind, name, content in [
        ("other", "x.txt", b"test"),
        ("resume", "x.pdf", b""),
        ("resume", "x.pdf", b"not a pdf"),
        ("resume", "x.docx", b"not a docx"),
        ("material", "x.md", b"\x00"),
    ]:
        with pytest.raises(ValueError):
            await store.save_file(kind, name, content)
    assert not list((tmp_path / "files").iterdir())
    buffer = BytesIO()
    with ZipFile(buffer, "w") as package:
        package.writestr("[Content_Types].xml", "<Types/>")
        package.writestr("word/document.xml", "<document/>")
    saved = await asyncio.gather(
        store.save_file("resume", "Test.docx", buffer.getvalue()),
        store.save_file("resume", "test.docx", buffer.getvalue()),
    )
    assert sorted(f["version"] for f in saved) == [1, 2]
