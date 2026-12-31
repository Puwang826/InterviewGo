"""在临时工作区验证工作簿到正式记录的边界，全部数据为合成示例。"""

import asyncio
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from openpyxl import Workbook
from sqlalchemy import URL, create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from app.imports import parser
from app.imports.store import ImportStore
from app.workspace import Workspace, WorkspaceConflict, WorkspaceMissing

pytestmark = pytest.mark.anyio
HEAD = ["公司", "岗位", "状态", "岗位链接", "投递日期"]
URL_A = "https://jobs.example/a?channel=1"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def excel(rows: list, other: list | None = None) -> bytes:
    book = Workbook()
    book.active.title = "秋招"
    for row in rows:
        book.active.append(row)
    if other:
        sheet = book.create_sheet("春招")
        for row in other:
            sheet.append(row)
    content = BytesIO()
    book.save(content)
    book.close()
    return content.getvalue()


@asynccontextmanager
async def workspace(directory: Path) -> AsyncIterator[ImportStore]:
    engine = create_async_engine(
        URL.create("sqlite+aiosqlite", database=str(directory / "app.sqlite"))
    )

    @event.listens_for(engine.sync_engine, "connect")
    def enable_constraints(connection, _):
        connection.execute("PRAGMA foreign_keys = ON")

    try:
        store = Workspace(engine, directory)
        await store.initialize()
        yield ImportStore(store, directory)
    finally:
        await engine.dispose()


@pytest.fixture
async def imports(tmp_path: Path) -> AsyncIterator[ImportStore]:
    async with workspace(tmp_path) as store:
        yield store


def states(batch: dict) -> list[str]:
    return [row["state"] for row in batch["preview"]["rows"]]


async def test_original_and_partial_commit_survive_restart(tmp_path: Path, monkeypatch) -> None:
    content = excel(
        [
            ["投递汇总"],
            HEAD,
            ["星舟", "后端开发", "已投", URL_A, "2026-10-13"],
            ["星舟", "算法实习", "已投"],
            ["云松"],
            [None, "待核对岗位"],
            [None, None, "=1+1"],
        ]
    )
    async with workspace(tmp_path) as store:
        batch = await store.upload("秋招.xlsx", content)
        key = batch["id"]
        assert batch["sheet"] == "秋招"
        assert batch["preview"]["header_row"] == 2
        assert batch["preview"]["mapping"]["company"] == "A"
        assert [row["number"] for row in batch["preview"]["rows"]] == [3, 4, 5, 6]
        assert states(batch) == ["ready", "ready", "ready", "issue"]
        assert await store.workspace.list_jobs() == await store.list_leads() == []
        assert await store.workspace.list_files() == []
        assert (await store.original(key))[1].read_bytes() == content
        with pytest.raises(WorkspaceConflict):
            await store.commit(key, 1, [3, 6])
        assert await store.workspace.list_jobs() == []
        one = await store.commit(key, 1, [3, 5])
        assert one["saved"] == 2 and one["revision"] == 2
        assert one == await store.commit(key, 1, [5, 3])
        with pytest.raises(WorkspaceConflict):
            await store.commit(key, 1, [4])
        assert [lead["company"] for lead in await store.list_leads()] == ["云松"]
        (job,) = await store.workspace.list_jobs()
        assert job["url"] == URL_A and job["applied_on"] == "2026-10-13"
        await store.workspace.rename(job["id"], "平台研发", job["revision"])

    def unexpected(*args, **kwargs):
        pytest.fail("重开同一份原件不应重新解析")

    monkeypatch.setattr(parser, "scan", unexpected)
    monkeypatch.setattr(parser, "parse", unexpected)
    async with workspace(tmp_path) as store:
        reopened = await store.upload("旧表改名.xlsx", content)
        assert reopened == await store.get(key)
        assert states(reopened) == ["saved", "ready", "saved", "issue"]
        assert "平台研发" in reopened["preview"]["rows"][0]["reason"]
        with pytest.raises(WorkspaceConflict):
            await store.preview(key, 2, "秋招", header_row=1)
        final = await store.commit(key, 2, [4])
        assert final["saved"] == 3
        assert await store.commit(key, 1, [3, 5]) == final
        assert len(await store.list_batches()) == 1
        jobs = await store.workspace.list_jobs()
        assert {job["title"] for job in jobs if job["submitted"]} == {"算法实习", "平台研发"}
        assert next(job for job in jobs if job["title"] == "平台研发")["url"] == URL_A
        assert (await store.original(key))[1].read_bytes() == content


async def test_planned_and_unknown_have_no_application_until_confirmed(
    imports: ImportStore, tmp_path: Path
) -> None:
    batch = await imports.upload(
        "岗位.xlsx",
        excel([HEAD, ["星舟", "后端", "待投", URL_A], ["星舟", "算法"], ["云松", "测试", "不详"]]),
    )
    await imports.commit(batch["id"], 1, [2, 3, 4])
    jobs = {job["title"]: job for job in await imports.workspace.list_jobs()}
    assert {k: v["status"] for k, v in jobs.items()} == {
        "后端": "planned",
        "算法": "unknown",
        "测试": "unknown",
    }
    assert not any(job["submitted"] for job in jobs.values())
    db = sqlite3.connect(tmp_path / "app.sqlite")
    try:
        assert db.execute("SELECT count(*) FROM application").fetchone()[0] == 0
        confirmed = await imports.workspace.submit("manual", "星舟", "后端")
        assert confirmed["id"] == jobs["后端"]["id"]
        assert confirmed["status"] == "submitted" and confirmed["revision"] == 2
        assert confirmed["url"] == URL_A
        with pytest.raises(WorkspaceConflict):
            await imports.workspace.rename(confirmed["id"], "平台", 1)
        assert db.execute("SELECT count(*) FROM application").fetchone()[0] == 1
    finally:
        db.close()


async def test_multi_sheet_mapping_and_revision(imports: ImportStore) -> None:
    content = excel([["雇方", "职称", "标记"], ["星舟", "后端", "已投"]], [HEAD, ["云松"]])
    start = await imports.upload("双表.xlsx", content)
    assert start["sheet"] is None and start["preview"] is None
    assert "fresh" not in start
    assert start["sheets"] == ["秋招", "春招"]
    with pytest.raises(parser.ExcelError):
        await imports.preview(start["id"], 1, "隐藏表")
    first = await imports.preview(start["id"], 1, "秋招")
    assert first["fresh"] is True
    assert first["total"] == 0 and first["preview"]["warnings"]
    mapping = {"company": "A", "title": "B", "status": "C", "url": None, "applied_on": None}
    mapped = await imports.preview(first["id"], first["revision"], "秋招", 1, mapping)
    assert mapped["preview"]["mapping"] == mapping
    with pytest.raises(WorkspaceConflict):
        await imports.commit(first["id"], first["revision"], [2])
    saved = await imports.commit(mapped["id"], mapped["revision"], [2])
    second = await imports.preview(saved["id"], saved["revision"], "春招")
    assert second["id"] != first["id"]
    assert second.pop("fresh") is True
    assert (await imports.upload("双表.xlsx", content)) == second
    assert await imports.preview(second["id"], second["revision"], "秋招") == saved
    assert await imports.upload("双表.xlsx", content) == saved
    assert [s["sheet"] for s in await imports.list_batches()] == ["秋招", "春招"]
    assert (await imports.original(first["id"])) == (await imports.original(second["id"]))


async def test_cross_file_alias_link_and_duplicate_rows(imports: ImportStore) -> None:
    first = await imports.upload(
        "投递.xlsx", excel([HEAD, ["星舟", "后端", "已投", URL_A], ["云松"]])
    )
    await imports.commit(first["id"], 1, [2, 3])
    (job,) = await imports.workspace.list_jobs()
    await imports.workspace.rename(job["id"], "平台", 1)
    other = await imports.upload(
        "投递.xlsx",
        excel(
            [
                HEAD,
                ["云松"],
                ["星舟", "平台", "待投"],
                ["星舟", "后端", "已投"],
                ["其他名称", "新名", "已投", URL_A],
                ["星舟", "算法", "已投"],
                ["蓝星", "测试"],
                ["蓝星", "测试"],
            ]
        ),
    )
    assert other["id"] != first["id"]
    assert states(other) == ["duplicate"] * 4 + ["ready", "duplicate", "duplicate"]
    assert all(row["reason"] for row in other["preview"]["rows"] if row["state"] == "duplicate")
    await imports.commit(other["id"], 1, [6])
    jobs = await imports.workspace.list_jobs()
    assert {job["title"] for job in jobs if job["submitted"]} == {"平台", "算法"}


async def test_concurrent_ingest_and_late_manual_collision(
    imports: ImportStore, tmp_path: Path
) -> None:
    content = excel([HEAD, ["星舟", "后端", "已投"], ["星舟", "算法", "已投"]])
    a, b = await asyncio.gather(
        imports.upload("A.xlsx", content), imports.upload("B.xlsx", content)
    )
    assert sum(batch.pop("fresh", False) for batch in (a, b)) == 1
    assert a == b and len(list((tmp_path / "files").iterdir())) == 1
    await imports.workspace.submit("manual", "星舟", "算法")
    with pytest.raises(WorkspaceConflict):
        await imports.commit(a["id"], 1, [2, 3])
    assert len(await imports.workspace.list_jobs()) == 1
    assert states(await imports.get(a["id"])) == ["ready", "duplicate"]
    left, right = await asyncio.gather(
        imports.commit(a["id"], 1, [2]), imports.commit(a["id"], 1, [2])
    )
    assert left == right and left["revision"] == 2
    assert len(await imports.workspace.list_jobs()) == 2


async def test_bulk_commit_thousand_rows(imports: ImportStore) -> None:
    content = excel([HEAD, *[["星舟", f"岗位 {i}", "已投"] for i in range(1000)]])
    batch = await imports.upload("校招.xlsx", content)
    final = await imports.commit(batch["id"], 1, list(range(2, 1002)))
    assert final["total"] == final["saved"] == 1000
    assert await imports.get(batch["id"]) == final
    assert len(await imports.workspace.list_jobs()) == 1000


async def test_failed_receipt_leaves_nothing_partially_saved(
    imports: ImportStore, tmp_path: Path
) -> None:
    batch = await imports.upload("表.xlsx", excel([HEAD, ["星舟", "开发", "已投"], ["云松"]]))
    db = sqlite3.connect(tmp_path / "app.sqlite")
    try:
        db.execute(
            "CREATE TRIGGER fail BEFORE INSERT ON import_receipt "
            "BEGIN SELECT RAISE(ABORT, 'simulated'); END"
        )
        with pytest.raises(IntegrityError):
            await imports.commit(batch["id"], 1, [2, 3])
        assert batch.pop("fresh") is True
        assert await imports.get(batch["id"]) == batch
        for table in ("application", "opportunity", "lead", "import_resolution", "import_receipt"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    finally:
        db.close()


async def test_original_validation(imports: ImportStore, tmp_path: Path) -> None:
    content = excel([HEAD, ["星舟", "开发", "已投"]])
    for name, data in [("../表.xlsx", content), ("表.xls", content), ("表.xlsx", b"bad")]:
        with pytest.raises(parser.ExcelError):
            await imports.upload(name, data)
    assert not list((tmp_path / "files").iterdir()) and not await imports.list_batches()
    batch = await imports.upload("表.xlsx", content)
    _, path = await imports.original(batch["id"])
    path.write_bytes(b"changed")
    with pytest.raises(WorkspaceConflict):
        await imports.preview(batch["id"], 1, "秋招", 1)
    path.unlink()
    with pytest.raises(WorkspaceMissing):
        await imports.original(batch["id"])


async def test_d1_migration_keeps_jobs_and_receipts(tmp_path: Path) -> None:
    url = URL.create("sqlite", database=str(tmp_path / "app.sqlite"))
    engine = create_engine(url)
    config = Config()
    scripts = Path(__file__).resolve().parents[1] / "app" / "workspace" / "migrations"
    config.set_main_option("script_location", str(scripts).replace("%", "%%"))
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "0001_workspace")
        conn.exec_driver_sql(
            "INSERT INTO opportunity VALUES ('o','春风','研发','春风','研发',2,'t')"
        )
        conn.exec_driver_sql("INSERT INTO application VALUES ('a','o',1,NULL)")
        conn.exec_driver_sql(
            "INSERT INTO submission_receipt VALUES ('old','a','digest',?)",
            (
                '{"id":"o","company":"春风","title":"测试","revision":1,"submitted":true,"applied_on":null}',
            ),
        )
        for i, invalid in enumerate(
            [b"\xff", "[]", '{"id":"o","title":1}', '{"id":"other","title":"算法"}']
        ):
            conn.exec_driver_sql(
                "INSERT INTO submission_receipt VALUES (?, 'a','digest',?)",
                (f"bad{i}", invalid),
            )
    engine.dispose()
    async with workspace(tmp_path) as store:
        (job,) = await store.workspace.list_jobs()
        assert job["status"] == "submitted" and job["url"] is None
        assert await store.workspace.receipt("old") == dict(job, title="测试", revision=1)
        assert await store.list_batches() == []
        sheet = await store.upload(
            "旧表.xlsx", excel([HEAD, ["春风", "测试"], ["春风", "研发"], ["春风", "算法"]])
        )
        assert states(sheet) == ["duplicate", "duplicate", "ready"]
