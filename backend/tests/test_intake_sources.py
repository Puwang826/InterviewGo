"""AG02 只读取材，临时库和合成原件，不调用模型或访问网页。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.intake_sources import catalog, read_source, revisions
from app.library import Entry, put
from app.pipeline import Change, Pipeline, Save
from app.workspace import WorkspaceMissing
from tests.test_workspace import open_workspace

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def test_job_progress_uses_current_record_in_same_transaction(tmp_path):
    async with open_workspace(tmp_path) as store:
        job = await store.submit("manual", "图书馆", "编辑实习", "2026-12-28")
        await store.rename(job["id"], "编辑", 1)
        key = "job:" + job["id"]
        async with store.transaction(write=True) as conn:
            pipe = Pipeline(store, conn)
            saved = (
                await pipe.write(
                    Save(
                        operation_id=uuid4(),
                        company="星舟",
                        title="运营",
                        url="https://jobs.example.org/position/111",
                        jd="未选择的岗位原文",
                    )
                )
            )["item"]
            other = "job:" + saved["id"]
            items = {i["id"]: i for i in await catalog(store, conn)}
            assert set(items) == {key, other}
            assert items[key]["stage"] == "submitted"
            assert items[other]["stage"] == "saved"
            assert "text" not in items[key]
            assert (await read_source(store, conn, key))["text"] == (
                "公司　图书馆\n岗位　编辑\n进度　已投\n投递日期　2026-12-28"
            )
            await pipe.write(
                Change(operation_id=uuid4(), revision=saved["revision"], action="draft"),
                saved["id"],
            )
            draft = await read_source(store, conn, other)
            assert draft["stage"] == "draft" and draft["applied_on"] is None
            assert draft["text"] == "公司　星舟\n岗位　运营\n进度　申请草稿"
            assert "https" not in str(draft) and "未选择" not in str(draft)
            assert await revisions(store, conn, {key, "job:missing"}) == {key: "2"}


async def test_unchanged_files_and_only_saved_web_text(tmp_path):
    async with open_workspace(tmp_path) as store:
        service = SimpleNamespace(store=store)
        first = await store.save_file("resume", "经历.md", b"v1")
        latest = await store.save_file("resume", "新版.md", b"v2", previous_id=first["id"])
        material = await store.save_file("material", "记录.txt", b"line 1\r\nline 2")
        await put(
            service, first["id"], Entry(kind="resume", title="经历.md", revision=0, tags=["自填"])
        )
        page, note = uuid4().hex, uuid4().hex
        web = dict(kind="web", title="博文", url="https://example.org/private")
        await put(service, page, Entry(**web, revision=0))
        body = "第一段\n  缩进和空格  "
        await put(service, note, Entry(kind="note", title="笔记", body=body, revision=0))
        a, b, c = ["file:" + item["id"] for item in (first, latest, material)]
        n, p = "entry:" + note, "entry:" + page
        async with store.transaction() as conn:
            items = await catalog(store, conn)
            assert len(items) == 5 and all("text" not in item for item in items)
            assert "example.org" not in str(items)
            r1, r2 = [await read_source(store, conn, key) for key in (a, b)]
            assert r1["series_id"] == r2["series_id"] == first["series_id"]
            assert (r1["text"], r2["text"], r2["label"]) == ("v1", "v2", "新版.md · V2")
            assert (await read_source(store, conn, c))["text"] == "line 1\nline 2"
            assert (await read_source(store, conn, n))["text"] == body
            empty = await read_source(store, conn, p)
            assert empty["text"] == "" and not empty["available"] and empty["reason"]
            assert await revisions(store, conn, {a, b, p, n}) == {a: "1", b: "2", n: "1"}
        await put(service, page, Entry(**web, revision=1, body=body, keep_body=True))
        async with store.transaction() as conn:
            item = await read_source(store, conn, p)
            assert item["text"] == body and item["available"] and "example.org" not in str(item)
            assert await revisions(store, conn, {p}) == {p: "2"}


async def test_missing_incomplete_or_unreadable_files_never_yield_partial_text(tmp_path):
    async with open_workspace(tmp_path) as store:
        long = await store.save_file("material", "长文.txt", b"x" * 16001)
        damaged = await store.save_file("resume", "简历.txt", b"not complete")
        (store._files / damaged["id"]).write_bytes(b"not")
        key = "file:" + damaged["id"]
        async with store.transaction() as conn:
            complete = await read_source(store, conn, "file:" + long["id"])
            assert complete["available"] and complete["text"] == "x" * 16001
            item = await read_source(store, conn, key)
            assert not item["available"] and item["reason"] and item["text"] == ""
            assert await revisions(store, conn, {key, "file:missing", "bad:id"}) == {}
            with pytest.raises(WorkspaceMissing):
                await read_source(store, conn, "file:missing")
