"""本机桌宠确认浏览器连接。当前扩展只参与读页通道，旧版会话另行限权。"""

import asyncio
import re
import secrets
import time
from contextlib import suppress
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import Field

from app.api import Input, Ready

router = APIRouter(prefix="/api/v1/bridge")
ORIGIN = re.compile(r"chrome-extension://[a-p]{32}")
ACCESS = re.compile(r"/api/v1/(pipeline(?:/[^/]+)?|advice/(?:preview|run)|bridge/context)")
CODE_SECONDS = 300
SESSION_SECONDS = 12 * 3600
APPROVAL_SECONDS = 60


@dataclass
class _Approval:
    code: str
    expires: float
    accepted: bool | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.get_running_loop)

    def answer(self, accepted: bool) -> None:
        self.accepted = accepted
        self.loop.call_soon_threadsafe(self.wake.set)


@dataclass
class Pairing:
    code: str = ""
    expires: float = 0
    attempts: int = 0
    origin: str = ""
    token: str = ""
    until: float = 0
    desktop_only: bool = False
    _approval: _Approval | None = None
    _recent: dict[str, float] = field(default_factory=dict)

    def _clear(self) -> None:
        if self._approval:
            self._approval.answer(False)
            self._approval = None

    def _begin(self) -> _Approval:
        # 同一时刻只保留一个请求。防止旧卡片上的确认误落在下一次请求。
        self._clear()
        now = time.monotonic()
        self._recent = {key: end for key, end in self._recent.items() if end > now}
        if len(self._recent) >= 10000:
            raise ValueError("连接请求过多")
        start = secrets.randbelow(10000)
        for i in range(len(self._recent) + 1):
            code = f"{(start + i) % 10000:04d}"
            if code not in self._recent:
                break
        self._recent[code] = now + APPROVAL_SECONDS
        self._approval = _Approval(code, self._recent[code])
        return self._approval

    def pending(self) -> str | None:
        candidate = self._approval
        if candidate and candidate.accepted is None and time.monotonic() < candidate.expires:
            return candidate.code
        return None

    def decide(self, code: str, accept: bool) -> bool:
        candidate = self._approval
        if not candidate or not code or self.pending() != code or type(accept) is not bool:
            return False
        candidate.answer(accept)
        return True

    def revoke(self) -> None:
        self._clear()
        self.code = self.token = self.origin = ""
        self.until = self.expires = self.attempts = 0
        self.desktop_only = False

    def _grant(self, origin: str, *, desktop_only: bool) -> str:
        self.revoke()
        self.origin = origin
        self.desktop_only = desktop_only
        self.token = secrets.token_urlsafe(32)
        self.until = time.monotonic() + SESSION_SECONDS
        return self.token

    def new_code(self) -> str:
        if self.desktop_only and self.status()["connected"]:
            raise HTTPException(409, "如需更换连接，请先在桌宠断开插件。")
        self.code = f"{secrets.randbelow(100_000_000):08d}"
        self.expires = time.monotonic() + CODE_SECONDS
        self.attempts = 5
        return self.code

    def status(self) -> dict:
        return {"connected": self.until > time.monotonic() and bool(self.token)}

    def pair(self, origin: str, code: str) -> str:
        if not ORIGIN.fullmatch(origin):
            raise HTTPException(403, "请在浏览器插件中配对。")
        if not self.attempts or time.monotonic() >= self.expires:
            raise HTTPException(403, "请回工作台重新生成配对码。")
        self.attempts -= 1
        if not secrets.compare_digest(self.code, code):
            raise HTTPException(403, "配对码不正确，请重新核对。")
        return self._grant(origin, desktop_only=False)

    def check(self, request: Request) -> bool:
        origin = request.headers.get("origin", "")
        authorization = request.headers.get("authorization", "")
        path = request.url.path
        if path == "/api/v1/bridge/pair":
            return bool(ORIGIN.fullmatch(origin))
        if not authorization and not origin.startswith("chrome-extension:"):
            # 主应用、独立测试为同源请求。普通网页没有跨站读权限。
            return request.headers.get("sec-fetch-site") not in {"same-site", "cross-site"} and (
                not origin or origin == str(request.base_url).rstrip("/")
            )
        # Chromium 的只读请求可能没有 Origin，仍需专用配对凭证。
        return bool(
            not self.desktop_only
            and ACCESS.fullmatch(path)
            and self.status()["connected"]
            and (not origin or origin == self.origin)
            and authorization.isascii()
            and secrets.compare_digest(authorization, "Bearer " + self.token)
        )


async def _confirmed(socket: WebSocket, approval: _Approval) -> bool:
    # 等待桌宠本人点击，提前断线或浏览器尝试代替本人确认都取消本次请求。
    received = asyncio.create_task(socket.receive())
    decided = asyncio.create_task(approval.wake.wait())
    try:
        while (remaining := approval.expires - time.monotonic()) > 0:
            done, _ = await asyncio.wait(
                {received, decided}, timeout=min(remaining, 20), return_when=asyncio.FIRST_COMPLETED
            )
            if received in done:
                return False
            if decided in done:
                return approval.accepted is True
            if remaining > 20:
                await socket.send_json({"waiting": True})
        return False
    finally:
        for task in (received, decided):
            task.cancel()
        await asyncio.gather(received, decided, return_exceptions=True)


@router.websocket("/connect")
async def request_connection(socket: WebSocket):
    state = socket.app.state
    origin = socket.headers.get("origin", "")
    if not ORIGIN.fullmatch(origin) or not state.services.settings.workspace_ready:
        await socket.close(code=1008)
        return
    await socket.accept()
    pairing: Pairing = state.pairing
    approval = None
    token = None
    try:
        approval = pairing._begin()
        await socket.send_json({"code": approval.code})
        if (
            not await _confirmed(socket, approval)
            or pairing._approval is not approval
            or time.monotonic() >= approval.expires
            or not state.services.settings.workspace_ready
        ):
            return
        token = pairing._grant(origin, desktop_only=True)
        await socket.send_json({"token": token})
    except (ValueError, OSError, RuntimeError, WebSocketDisconnect):
        if token and token == pairing.token:
            pairing.revoke()
    finally:
        if pairing._approval is approval:
            pairing._clear()
        with suppress(OSError, RuntimeError, WebSocketDisconnect):
            await socket.close()


class Pair(Input):
    code: str = Field(pattern=r"^[0-9]{8}$")


@router.get("")
async def status(request: Request, service: Ready):
    return request.app.state.pairing.status()


@router.post("/code")
async def generate(request: Request, service: Ready):
    return {"code": request.app.state.pairing.new_code(), "expires_in": CODE_SECONDS}


@router.post("/pair")
async def connect(request: Request, service: Ready, form: Pair):
    origin = request.headers.get("origin", "")
    return {"token": request.app.state.pairing.pair(origin, form.code)}


@router.delete("/context")
@router.delete("")
async def revoke(request: Request, service: Ready):
    if not request.app.state.pairing.check(request):
        raise HTTPException(403, "配对已变化，请到工作台核对。")
    request.app.state.pairing.revoke()
    return {"connected": False}


@router.get("/context")
async def context(service: Ready):
    profile = service.settings.view()["profile"] or {}
    return {
        "resumes": [f for f in await service.store.list_files() if f["kind"] == "resume"],
        "model": profile.get("model", ""),
        "host": urlsplit(profile.get("base_url", "")).netloc,
        "revision": profile.get("revision", 0),
    }
