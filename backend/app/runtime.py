"""业务数据和图检查点分库。正式工作区与 D0 演示使用不同目录。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from filelock import FileLock
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from sqlalchemy import URL, event
from sqlalchemy.ext.asyncio import create_async_engine

from app.agent.intake import Intake
from app.agent.selection import SelectionFlow
from app.imports.assistance import ImportAssistance
from app.imports.store import ImportStore
from app.models.chat import Chat
from app.models.settings import Settings, system_vault
from app.modules.jobs.store import JobStore
from app.workspace import Workspace


@asynccontextmanager
async def databases(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    # 独占该目录，应用退出（包括异常退出）时由操作系统释放文件锁。
    with FileLock(directory / "service.lock", timeout=0):
        engine = create_async_engine(
            URL.create("sqlite+aiosqlite", database=str(directory / "app.sqlite")),
            connect_args={"timeout": 5},
        )

        @event.listens_for(engine.sync_engine, "connect")
        def configure(connection, _):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.close()

        try:
            checkpoint_file = str(directory / "checkpoints.sqlite")
            async with AsyncSqliteSaver.from_conn_string(checkpoint_file) as saver:
                await saver.setup()
                yield engine, saver
        finally:
            await engine.dispose()


@asynccontextmanager
async def open_runtime(directory: Path) -> AsyncIterator[SelectionFlow]:
    async with databases(directory) as (engine, saver):
        store = JobStore(engine)
        await store.initialize()
        flow = SelectionFlow(store, saver)
        await flow.recover()
        yield flow


@dataclass
class Services:
    store: Workspace
    intake: Intake
    settings: Settings
    chat: Chat
    imports: ImportStore
    assistance: ImportAssistance


@asynccontextmanager
async def open_workspace(directory: Path, chat: Chat, vault_factory=system_vault):
    async with databases(directory) as (engine, saver):
        store = Workspace(engine, directory)
        await store.initialize()
        settings = Settings(engine, await asyncio.to_thread(vault_factory))
        await settings.initialize()
        intake = Intake(store, saver, engine)
        await intake.initialize()
        imports = ImportStore(store, directory)
        assistance = ImportAssistance(imports, settings, chat)
        await assistance.initialize(engine)
        yield Services(store, intake, settings, chat, imports, assistance)
