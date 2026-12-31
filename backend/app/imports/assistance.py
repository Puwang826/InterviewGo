"""把本次允许发送的内容与当前草稿、模型版本绑定，拒绝重复的计费请求。"""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

from sqlalchemy import Column, MetaData, String, Table
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.models.chat import Chat
from app.models.settings import Settings
from app.workspace import WorkspaceConflict

from . import assistant, review
from .parser import ExcelError
from .store import ImportStore

_attempts = Table(
    "import_model_attempt",
    MetaData(),
    Column("operation_id", String, primary_key=True),
)


@dataclass(frozen=True)
class Scope:
    batch_id: str
    revision: int
    model_revision: int
    sample: dict
    expires: float


class ImportAssistance:
    def __init__(self, imports: ImportStore, settings: Settings, chat: Chat):
        self.imports, self.settings, self.chat = imports, settings, chat
        self._samples: OrderedDict[str, Scope] = OrderedDict()

    async def initialize(self, engine: AsyncEngine):
        async with engine.begin() as conn:
            await conn.run_sync(_attempts.metadata.create_all)

    async def _reserve(self, operation_id: str):
        # 即使发送后异常退出，也不能由页面刷新或请求重放引起再次扣费。
        async with self.imports.workspace.transaction(write=True) as conn:
            result = await conn.execute(
                insert(_attempts).values(operation_id=operation_id).on_conflict_do_nothing()
            )
            if not result.rowcount:
                raise WorkspaceConflict(
                    "这次请求已处理或结果不明。请刷新草稿核对，未再次请求模型。"
                )

    async def _current(self, batch_id: str, revision: int) -> dict:
        batch = await self.imports.get(batch_id)
        if batch["revision"] != revision or not batch["preview"]:
            raise WorkspaceConflict("当前工作表或草稿已变动，请重新打开核对。")
        return batch

    @staticmethod
    def _check_initial(batch: dict):
        if batch["saved"] or batch["preview"].get("locked"):
            raise WorkspaceConflict("已核对过的工作表保留现有结果。")

    async def prepare(self, batch_id: str, revision: int) -> dict:
        batch = await self._current(batch_id, revision)
        self._check_initial(batch)
        model_revision = self.settings.require_profile()["revision"]
        _, path = await self.imports.original(batch_id)
        sample = await asyncio.to_thread(
            lambda: assistant.build_sample(path.read_bytes(), batch["sheet"])
        )
        token = uuid4().hex
        self._samples[token] = Scope(batch_id, revision, model_revision, sample, monotonic() + 1800)
        while len(self._samples) > 12:
            self._samples.popitem(last=False)
        return {"sample": sample, "token": token}

    async def identify(self, batch_id: str, revision: int, model_revision: int, token: str):
        scope = self._samples.pop(token, None)
        if (
            not scope
            or scope.expires <= monotonic()
            or (batch_id, revision, model_revision)
            != (scope.batch_id, scope.revision, scope.model_revision)
        ):
            raise WorkspaceConflict("识别范围已过期或改变，请核对当前草稿。没有发送新请求。")
        batch = await self._current(batch_id, revision)
        self._check_initial(batch)
        connection = self.settings.active(model_revision)
        await self._reserve("identify:" + batch_id)
        self.settings.active(model_revision)
        result = await assistant.identify(self.chat, connection, scope.sample)
        self.settings.active(model_revision)
        # 模型只提供表头与列的提议。使用本地原件重新解析，再按旧修订号核对。
        return await self.imports.preview(batch_id, revision, batch["sheet"], **result)

    async def suggest(
        self, batch_id: str, revision: int, model_revision: int, number: int, text: str, request_id
    ):
        batch = await self._current(batch_id, revision)
        row = next((r for r in batch["preview"]["rows"] if r["number"] == number), None)
        if not row or row["state"] in ("saved", "skipped"):
            raise ExcelError("请选择仍在核对的草稿行。")
        connection = self.settings.active(model_revision)
        await self._reserve(f"suggest:{request_id}")
        self.settings.active(model_revision)
        changes = await assistant.correction(self.chat, connection, text, number)
        self.settings.active(model_revision)
        await self._current(batch_id, revision)
        review.edited(row, changes)
        return {"changes": changes}
