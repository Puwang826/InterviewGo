"""桌宠的单句问答和只读日程。与书桌共用防重账目，日历上下文只在本机。"""

from dataclasses import dataclass, field
from time import monotonic
from urllib.parse import urlsplit

import sqlalchemy as sa

from app import assistant_lookup as lookup
from app import desk_assistant as desk
from app.agent.assistant import pet
from app.agent.assistant.dialog import Intent
from app.agent.assistant.local import compact
from app.desk_assistant_calendar import CalendarView, answer
from app.models.catalog import SettingsError
from app.models.chat import ModelError
from app.workspace import WorkspaceConflict
from app.workspace.store import JobInputError


@dataclass(frozen=True)
class Offer:
    message: str = field(repr=False)
    host: str
    model: str
    revision: int
    repeated: bool


class PetQuery:
    def __init__(self, state):
        self.state = state
        self._offer = self._pending = None
        self._clear_view()

    def _clear_view(self):
        self._view = self._advice = self._context = None
        self._until = 0

    def cancel(self):
        if self._pending:
            self.state.assistant.cancel(self._pending.request_id)
        self._offer = self._pending = None

    def reset(self):
        self.cancel()
        self._clear_view()

    async def calendar(self, period, operation="list"):
        """按键直接查本机，不要求浏览器、模型或先前的发送授权。"""
        store = self.state.services.store
        intent = Intent(action="interviews", period=period, operation=operation)
        async with store.transaction() as conn:
            workspace = await conn.scalar(sa.select(store.tables["library_scope"].c.id))
            context = desk._digest([workspace, lookup.snapshot_day()])
            result = await self._schedule(conn, intent, context)
        return self._remember(result, context)

    async def _schedule(self, conn, intent, context):
        current = context == self._context and monotonic() < self._until
        return await answer(
            self.state.services.store,
            conn,
            intent,
            self._view if current else None,
            self._advice if current else None,
            context=context,
            expires=monotonic() + desk.TTL_SECONDS,
        )

    def _remember(self, pair, context):
        result, self._advice = pair
        if result["kind"] == "calendar":
            self._context = context
            self._view = CalendarView(day=result["date"], week=result["week"])
            self._until = monotonic() + desk.TTL_SECONDS
        return result

    async def preview(self, message: str) -> Offer:
        service = self.state.services
        if self._pending and self._pending.busy:
            raise WorkspaceConflict("正在等待本次结果，请勿重复发送。")
        self.cancel()
        message = message.strip()
        if len(message) > 3000 or not compact(message):
            raise JobInputError("请输入 1 至 3000 字。")
        profile = service.settings.view()["profile"]
        if not profile:
            raise SettingsError("请先到工作台设置模型。")
        service.settings.active(profile["revision"])
        query = desk.Query(scope="dialog", message=message)
        item = self._pending = desk.Pending(query, profile["revision"])
        async with service.store.transaction() as conn:
            await desk._read(service, conn, item, initial=True)
        if self._pending is not item:
            raise WorkspaceConflict(desk.EXPIRED)
        self._offer = Offer(
            query.message,
            urlsplit(profile["base_url"]).netloc,
            profile["model"],
            item.model_revision,
            bool(item.sequence),
        )
        return self._offer

    async def send(self, offer: Offer):
        """仅消费界面刚确认的预览。抢占、撤销及请求摘要与书桌共用。"""
        item, service, sessions = self._pending, self.state.services, self.state.assistant
        if not item or not self._offer or self._offer is not offer or item.expires <= monotonic():
            raise WorkspaceConflict(desk.EXPIRED)
        self._offer = None
        sessions.add(item)
        try:
            sessions.claim(item.request_id, send=True)
            await desk._reserve(service, sessions, item)
            sessions.check(item.request_id)
            try:
                response = await service.chat.request_json(
                    service.settings.active(item.model_revision),
                    pet.instruction(),
                    desk._json({"message": offer.message}),
                    max_tokens=desk.MAX_OUTPUT,
                )
                decision = pet.interpret(offer.message, response.fields)
            except SettingsError:
                raise WorkspaceConflict(desk.CHANGED) from None
            except (ValueError, TimeoutError):
                raise ModelError() from None
            sessions.check(item.request_id)
            action = decision["action"]
            async with service.store.transaction() as conn:
                await desk._read(service, conn, item)
                if action == "interviews":
                    result = await self._schedule(conn, Intent(**decision), item.context)
            sessions.check(item.request_id)
            if item.model_revision != service.settings.view()["profile"]["revision"]:
                raise WorkspaceConflict(desk.CHANGED)
            if action == "interviews":
                return self._remember(result, item.context)
            self._clear_view()
            if action == "answer":
                return dict(kind="answer", reply=decision["reply"])
            if action == "navigate":
                return dict(kind="navigate", section=decision["section"])
            raise ModelError()
        finally:
            if item.busy:
                sessions.sending.discard(item.attempt)
            sessions.cancel(item.request_id)
            if self._pending is item:
                self._pending = None
