"""D0 用两个星舟合成岗位验证修订冲突与投递确认的恢复。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import Boolean, Column, ForeignKey, Integer, MetaData, String, Table, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine


class ConflictError(Exception):
    """提交依据已变更，或操作编号已被其他请求使用。"""


class JobNotFoundError(Exception):
    """找不到指定岗位。"""


metadata = MetaData()
active_selection = Table(
    "d0_active_selection",
    metadata,
    Column("slot", Integer, primary_key=True),
    Column("task_id", String, nullable=False),
)
jobs = Table(
    "d0_jobs",
    metadata,
    Column("id", String, primary_key=True),
    Column("title", String, nullable=False),
    Column("revision", Integer, nullable=False, default=1),
    Column("submitted", Boolean, nullable=False, default=False),
)
receipts = Table(
    "d0_receipts",
    metadata,
    Column("operation_id", String, primary_key=True),
    Column("job_id", ForeignKey(jobs.c.id), nullable=False),
    Column("expected_revision", Integer, nullable=False),
    Column("revision", Integer, nullable=False),
)


class JobStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    @asynccontextmanager
    async def _write(self) -> AsyncIterator[AsyncConnection]:
        async with self._engine.begin() as conn:
            # 先取得写锁，避免并发请求同时读到「尚无回执」。
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            yield conn

    async def initialize(self) -> None:
        async with self._write() as conn:
            await conn.run_sync(metadata.create_all)
            if await conn.scalar(select(jobs.c.id).limit(1)) is None:
                await conn.execute(
                    jobs.insert(),
                    [
                        {"id": "backend", "title": "后端开发"},
                        {"id": "algorithm", "title": "算法实习"},
                    ],
                )

    async def list_jobs(self) -> list[dict[str, Any]]:
        async with self._engine.connect() as conn:
            rows = await conn.execute(select(jobs).order_by(jobs.c.id.desc()))
            return [dict(row) for row in rows.mappings()]

    async def current_task(self) -> str | None:
        async with self._engine.connect() as conn:
            return await conn.scalar(select(active_selection.c.task_id))

    async def remember_task(self, task_id: str) -> None:
        # D0 仅有一项可恢复的选岗任务。先等图停在选岗节点，再发布它的 ID。
        async with self._write() as conn:
            stmt = insert(active_selection).values(slot=1, task_id=task_id)
            await conn.execute(
                stmt.on_conflict_do_update(
                    index_elements=[active_selection.c.slot], set_={"task_id": task_id}
                )
            )

    async def rename(self, job_id: str, title: str, revision: int) -> None:
        async with self._write() as conn:
            result = await conn.execute(
                jobs.update()
                .where(jobs.c.id == job_id, jobs.c.revision == revision)
                .values(title=title, revision=jobs.c.revision + 1)
            )
            if result.rowcount == 0:
                if await conn.scalar(select(jobs.c.id).where(jobs.c.id == job_id)) is None:
                    raise JobNotFoundError("找不到该岗位。")
                raise ConflictError("岗位已更新，请刷新后再修改。")

    async def confirm(self, operation_id: str, job_id: str, revision: int) -> dict[str, Any]:
        async with self._write() as conn:
            # 已生效的操作按原请求回放，岗位后续改名也不改变历史回执。
            previous = (
                await conn.execute(select(receipts).where(receipts.c.operation_id == operation_id))
            ).one_or_none()
            if previous is not None:
                if previous.job_id != job_id or previous.expected_revision != revision:
                    raise ConflictError("该操作编号已用于其他请求。")
                return {"job_id": job_id, "revision": previous.revision}

            job = (await conn.execute(select(jobs).where(jobs.c.id == job_id))).one_or_none()
            if job is None:
                raise JobNotFoundError("找不到该岗位。")
            if job.revision != revision:
                raise ConflictError("岗位已更新，请重新核对。")

            saved_revision = revision
            if not job.submitted:
                saved_revision += 1
                await conn.execute(
                    jobs.update()
                    .where(jobs.c.id == job_id)
                    .values(submitted=True, revision=saved_revision)
                )
            await conn.execute(
                receipts.insert().values(
                    operation_id=operation_id,
                    job_id=job_id,
                    expected_revision=revision,
                    revision=saved_revision,
                )
            )
            return {"job_id": job_id, "revision": saved_revision}

    async def receipt(self, operation_id: str) -> dict[str, Any] | None:
        async with self._engine.connect() as conn:
            result = await conn.execute(
                select(receipts.c.job_id, receipts.c.revision).where(
                    receipts.c.operation_id == operation_id
                )
            )
            row = result.mappings().one_or_none()
            return dict(row) if row is not None else None
