"""D1 用临时文件、真实检查点与固定模型输出，完全离线。"""

import asyncio
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import create_async_engine

from app.agent.intake import Intake, IntakeConflict
from app.workspace import Workspace

FIELDS = {"company": "星舟", "title": "算法实习", "applied_on": None, "submitted": True}
TEXT = "刚投了星舟的算法实习"


@asynccontextmanager
async def opened(directory: Path):
    engine = create_async_engine(URL.create("sqlite+aiosqlite", database=str(directory / "app.db")))
    try:
        store = Workspace(engine, directory)
        await store.initialize()
        async with AsyncSqliteSaver.from_conn_string(str(directory / "graph.db")) as saver:
            await saver.setup()
            intake = Intake(store, saver, engine)
            await intake.initialize()
            yield intake
    finally:
        await engine.dispose()


def test_start_is_idempotent_and_deduplicates_new_requests(tmp_path: Path):
    async def run():
        model = AsyncMock(return_value=FIELDS | {"applied_on": "2026-03-01"})
        text = f"2026-03-01 {TEXT}"
        async with opened(tmp_path) as flow:
            assert await flow.current() is None
            first, repeated = await asyncio.gather(
                *(flow.start("one", text, model) for _ in range(2))
            )
            assert first == repeated
            assert first["status"] == "completed"
            assert first["job"]["applied_on"] == "2026-03-01"
            assert first["job"]["submitted"] is True
            with pytest.raises(IntakeConflict):
                await flow.start("one", "投了另一家公司", model)
            model.assert_awaited_once_with(text)
            second = await flow.start("two", text, model)
            assert second["job"] == first["job"]
            assert await flow.store.list_jobs() == [first["job"]]

    asyncio.run(run())


def test_interrupt_survives_restart_and_only_accepts_candidate(tmp_path: Path):
    async def run():
        model = AsyncMock(return_value=FIELDS | {"title": None})
        async with opened(tmp_path) as flow:
            a = await flow.store.submit("a", "星舟", "算法实习")
            b = await flow.store.submit("b", "星舟", "后端")
            c = await flow.store.submit("c", "云松", "运营")
            task = await flow.start("choice", "星舟已经投了", model)
            assert task["status"] == "waiting"
            assert {j["id"] for j in task["choices"]} == {a["id"], b["id"]}
            with pytest.raises(IntakeConflict):
                await flow.start("another", TEXT, model)
        async with opened(tmp_path) as flow:
            assert await flow.current() == task
            with pytest.raises(IntakeConflict):
                await flow.choose("choice", c["id"])
            assert await flow.current() == task
            result = await flow.choose("choice", b["id"])
            assert result["status"] == "completed" and result["job"] == b
            assert await flow.choose("choice", b["id"]) == result
            with pytest.raises(IntakeConflict):
                await flow.choose("choice", a["id"])
            assert len(await flow.store.list_jobs()) == 3
        model.assert_awaited_once()

    asyncio.run(run())


def test_cancel_and_stale_candidate_do_not_submit(tmp_path: Path):
    async def run():
        model = AsyncMock(return_value=FIELDS | {"title": None})
        async with opened(tmp_path) as flow:
            job = await flow.store.submit("seed", "星舟", "算法实习")
            await flow.start("cancel", "星舟已投", model)
            assert (await flow.cancel("cancel"))["status"] == "cancelled"
            with pytest.raises(IntakeConflict):
                await flow.choose("cancel", job["id"])
            await flow.start("stale", "星舟已投", model)
            latest = await flow.store.rename(job["id"], "推荐算法", job["revision"])
            result = await flow.choose("stale", job["id"])
            assert result["status"] == "conflict"
            assert result["job"] is None
            assert await flow.store.list_jobs() == [latest]
            assert await flow.store.receipt("intake:stale") is None

    asyncio.run(run())


@pytest.mark.parametrize(
    ("text", "override"),
    [
        (TEXT, {"submitted": False}),
        ("星舟算法实习还没投", {}),
        ("星舟算法实习已经投了吗？", {}),
        ("如果我投了星舟算法实习", {}),
        ("我不确定自己投了星舟算法实习", {}),
        ("星舟已投", {"title": None}),
        ("星舟已投", {"title": "已投"}),
        (TEXT, {"company": "云松"}),
        (TEXT, {"title": "星舟"}),
        (TEXT, {"title": "平台研发"}),
        (TEXT, {"applied_on": "2026-03-01"}),
        (TEXT, {"action": "delete"}),
    ],
)
def test_uncertain_or_invented_fields_do_not_write(tmp_path: Path, text: str, override: dict):
    async def run():
        async with opened(tmp_path) as flow:
            result = await flow.start("one", text, AsyncMock(return_value=FIELDS | override))
            assert result["status"] == "needs_input"
            assert await flow.store.list_jobs() == []

    asyncio.run(run())


def test_validated_partial_fields_only_and_redacted_provider_failure(tmp_path: Path):
    async def run():
        async with opened(tmp_path) as flow:
            text = "我投递了星 舟的算法实习，备注：personalsentinel"
            result = await flow.start("good", text, AsyncMock(return_value=FIELDS))
            assert result["status"] == "completed"
            failed = await flow.start(
                "bad", text, AsyncMock(side_effect=RuntimeError("key-sentinel"))
            )
            assert failed["status"] == "failed"
            assert "key-sentinel" not in failed["message"]

    asyncio.run(run())
    for file in tmp_path.glob("*.db*"):
        data = file.read_bytes()
        assert b"personalsentinel" not in data
        assert b"key-sentinel" not in data


def test_model_failure_never_persists_exception_or_retries(tmp_path: Path):
    class InvalidKey(RuntimeError):
        public_message = "请检查本机模型密钥。"

    async def run():
        text = f"{TEXT} private-input-sentinel"
        model = AsyncMock(side_effect=InvalidKey("provider-secret-sentinel"))
        async with opened(tmp_path) as flow:
            failed = await flow.start("id", text, model)
            assert failed["status"] == "failed"
            assert failed["message"] == InvalidKey.public_message
        async with opened(tmp_path) as flow:
            assert await flow.current() == failed
            assert await flow.start("id", text, model) == failed
            assert await flow.store.list_jobs() == []
        model.assert_awaited_once()

    asyncio.run(run())
    for file in tmp_path.glob("*.db*"):
        data = file.read_bytes()
        assert b"private-input-sentinel" not in data
        assert b"provider-secret-sentinel" not in data


async def _crash(directory: Path, when: str):
    async with opened(directory) as flow:

        async def extract(_: str):
            if when == "inference":
                os._exit(71)
            return FIELDS

        submit = flow.store.submit

        async def interrupted(*args, **kwargs):
            await submit(*args, **kwargs)
            os._exit(72)

        flow.store.submit = interrupted
        await flow.start("crash", TEXT, extract)


@pytest.mark.parametrize(("when", "exit_code"), [("inference", 71), ("saved", 72)])
def test_restart_does_not_repeat_inference_or_write(tmp_path: Path, when: str, exit_code: int):
    child = subprocess.run(
        [sys.executable, "-m", "tests.test_intake", str(tmp_path), when],
        cwd=Path(__file__).resolve().parents[1],
        timeout=45,
        check=False,
    )
    assert child.returncode == exit_code

    async def run():
        model = AsyncMock(return_value=FIELDS)
        async with opened(tmp_path) as flow:
            current = await flow.current()
            assert current["status"] == ("failed" if when == "inference" else "completed")
            assert await flow.start("crash", TEXT, model) == current
            model.assert_not_awaited()
            assert await flow.store.list_jobs() == ([] if when == "inference" else [current["job"]])

    asyncio.run(run())


if __name__ == "__main__":
    asyncio.run(_crash(Path(sys.argv[1]), sys.argv[2]))
