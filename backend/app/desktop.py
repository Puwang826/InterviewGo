"""桌宠向已配对的扩展按次请求当前页。只读，连接内一次只接受一条对应回执。"""

import asyncio
import json
import re
import secrets
from dataclasses import dataclass
from ipaddress import IPv6Address
from socket import inet_aton
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field

from app.agent.webpage import PageNode
from app.bridge import ORIGIN
from app.job_links import safe_url

router = APIRouter(prefix="/api/v1/bridge")
READ_SECONDS = 8
PAGE_SECONDS = 300
_START = ("listing", "application", "anchor")
_CONTROLS = ("input", "textarea", "editor")
_ERROR = {
    "workbench": "当前是本机工作台，请先切到招聘网页。",
    "changed": "页面或岗位已变化，请重新读取当前页。",
    "denied": "尚未授权读取网页，请在浏览器插件中开启网页访问。",
    "unavailable": "请先打开已配对浏览器中的招聘网页。",
    "missing": "这一栏为空或无法安全读取，可以自行粘贴内容。",
    "large": "网页内容过长，本次未读取。请缩小范围后再试。",
}
_OFFLINE = "浏览器连接已断开，请检查插件配对和网页访问权限。"
_INVALID = "未能核对浏览器返回的内容，请检查插件版本和当前页面。"


class DesktopError(ValueError):
    """桌宠只显示本机的固定提示，不展示网页或扩展提供的异常。"""


class DesktopAway(DesktopError):
    """核对时暂离原窗口或标签。仅允许继续核对同一份原始快照。"""


class _Data(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Node(PageNode):
    # 可点击地址只留在本机，网页理解专员的 PageNode 不含此字段。
    url: str | None = Field(default=None, max_length=4096)


class _Snapshot(_Data):
    host: str = Field(min_length=1, max_length=320)
    url: str = Field(max_length=4096)
    nodes: list[_Node] = Field(max_length=320)
    truncated: bool


class _SelectedValue(_Data):
    value: str = Field(max_length=3500)


class _Check(_Data):
    ok: bool


def validate_address(url: str, port: int | None = 8000) -> None:
    """网页候选和手动修改都不接收本机工作台作为岗位原址。"""
    if not safe_url(url):
        raise DesktopError(_INVALID)
    parsed = urlsplit(url)
    host = parsed.hostname.rstrip(".").lower()
    if not host or "%" in host:
        raise DesktopError(_INVALID)
    if parsed.port not in (8000, port) or parsed.port is None:
        return
    local = host == "localhost" or host.endswith(".localhost")
    if ":" in host:
        addr = IPv6Address(host)
        local = addr.is_loopback or bool(addr.ipv4_mapped and addr.ipv4_mapped.is_loopback)
    elif re.fullmatch(r"[0-9a-fx.]+", host):
        try:
            # 浏览器也接受 127.1、十进制或十六进制形式的本机地址。
            local = inet_aton(host)[0] == 127
        except OSError:
            pass
    if local:
        raise DesktopError(_ERROR["workbench"])


def _verify(kind: str, payload: dict, port: int | None) -> dict:
    if set(payload) == {"error"} and isinstance(payload["error"], str):
        raise DesktopError(_ERROR.get(payload["error"], _INVALID))
    if kind in _START:
        info = _Snapshot.model_validate(payload)
        if not re.fullmatch(r"(?:[a-zA-Z0-9_.-]+|\[[a-fA-F0-9:]+\])(?::[0-9]+)?", info.host):
            raise DesktopError(_INVALID)
        validate_address("https://" + info.host, port)
        if kind == "anchor" and (info.nodes or info.truncated):
            raise DesktopError(_INVALID)
        if info.url:
            validate_address(info.url, port)
            if urlsplit(info.url).netloc.lower() != info.host.lower():
                raise DesktopError(_INVALID)
        for expected, node in enumerate(info.nodes, 1):
            if node.id != expected or "\x00" in node.text:
                raise DesktopError(_INVALID)
            if node.max is not None and node.kind not in _CONTROLS:
                raise DesktopError(_INVALID)
            if node.url is not None and node.kind != "link":
                raise DesktopError(_INVALID)
            if node.url:
                validate_address(node.url, port)
        return info.model_dump(exclude_none=True)
    if kind == "value":
        if "\x00" in _SelectedValue.model_validate(payload).value:
            raise DesktopError(_INVALID)
    elif not _Check.model_validate(payload).ok:
        raise DesktopError(_ERROR["changed"])
    return payload


def _unique(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


@dataclass
class _Pending:
    id: str
    reply: asyncio.Future[dict | None]


class DesktopRelay:
    def __init__(self):
        self.socket: WebSocket | None = None
        self._token = ""
        self._last_seen = 0.0
        self._pending: _Pending | None = None
        self._page: str | None = None
        self._controls: set[int] = set()
        self._expires = 0.0

    @staticmethod
    def _valid(socket: WebSocket, token: str) -> bool:
        pairing = socket.app.state.pairing
        return (
            pairing.status()["connected"]
            and pairing.origin == socket.headers.get("origin")
            and token.isascii()
            and secrets.compare_digest(pairing.token, token)
        )

    def connected(self) -> bool:
        return (
            self.socket is not None
            and self._valid(self.socket, self._token)
            and monotonic() - self._last_seen < 55
        )

    def _detach(self, socket: WebSocket):
        if self.socket is not socket:
            return
        self.socket = self._page = None
        self._controls.clear()
        self._token = ""
        pending, self._pending = self._pending, None
        if pending and not pending.reply.done():
            pending.reply.set_result(None)

    def _receive(self, message: str) -> bool:
        # 回执只交给相应的读取任务。持续等心跳的协程不持有表单和原文。
        if message == "ping":
            return True
        data = json.loads(message, object_pairs_hook=_unique)
        if not isinstance(data, dict):
            raise ValueError
        pending = self._pending
        if not pending or data.get("id") != pending.id or pending.reply.done():
            return False
        pending.reply.set_result(data)
        return True

    async def read(self, kind: str, page: str | None = None, index: int = 0) -> dict:
        """仅由同进程桌宠调用。页面凭据绑定一次选页、一个连接，不缓存网页或表单。"""
        socket = self.socket
        if socket is None or not self.connected():
            raise DesktopError(_OFFLINE)
        if self._pending:
            raise DesktopError("正在读取当前页，请稍候。")
        if type(index) is not int or kind not in (*_START, "value", "check"):
            raise DesktopError(_INVALID)
        request_id = uuid4().hex
        request = {"id": request_id, "kind": kind}
        if kind in _START:
            if page is not None or index != 0:
                raise DesktopError(_INVALID)
            self._page = None
            self._controls.clear()
        else:
            if (
                not page
                or self._page != page
                or (kind == "check" and index != 0)
                or (kind == "value" and index not in self._controls)
                or monotonic() >= self._expires
            ):
                raise DesktopError(_ERROR["changed"])
            request.update(page=page, index=index)
        pending = self._pending = _Pending(request_id, asyncio.get_running_loop().create_future())
        try:
            async with asyncio.timeout(READ_SECONDS):
                await socket.send_json(request)
                data = await pending.reply
            if data is None or self.socket is not socket or not self.connected():
                raise DesktopError(_OFFLINE)
            if data.pop("id") != request_id or data.pop("kind", None) != kind:
                raise DesktopError(_INVALID)
            if kind == "check" and data == {"error": "away"}:
                # 暂离不是核对成功。保持原凭据和原到期时间，不主动读取其它页面。
                if monotonic() >= self._expires:
                    self._page = None
                    raise DesktopError(_ERROR["changed"])
                raise DesktopAway("请切回原来的招聘标签页，再核对本次任务。")
            # 只在明确的成功回执上更新页凭据，错误消息和未知字段一律不透传。
            if "error" in data and data["error"] not in ("missing", "large"):
                self._page = None
            payload = _verify(kind, data, socket.url.port)
            if kind in _START:
                self._page = request_id
                if kind == "application":
                    self._controls = {n["id"] for n in payload["nodes"] if n["kind"] in _CONTROLS}
                self._expires = monotonic() + PAGE_SECONDS
                payload["page"] = request_id
            elif monotonic() >= self._expires:
                raise DesktopError(_ERROR["changed"])
            return {"id": request_id, "kind": kind, **payload}
        except TimeoutError:
            if self.socket is socket:
                self._page = None
            raise DesktopError("读取超时，已停止。请重载扩展并重新连接。") from None
        except DesktopError:
            raise
        except ValueError:
            raise DesktopError(_INVALID) from None
        except (OSError, RuntimeError, WebSocketDisconnect):
            self._detach(socket)
            raise DesktopError(_OFFLINE) from None
        finally:
            if self._pending is pending:
                self._pending = None

    async def listen(self, socket: WebSocket):
        origin = socket.headers.get("origin", "")
        pairing = socket.app.state.pairing
        if (
            not ORIGIN.fullmatch(origin)
            or origin != pairing.origin
            or not pairing.status()["connected"]
        ):
            await socket.close(code=1008)
            return
        await socket.accept()
        try:
            # 令牌仅在连接内校验一次，不进 URL、访问日志和异常文案。
            token = await asyncio.wait_for(socket.receive_text(), timeout=5)
            if not self._valid(socket, token):
                await socket.close(code=1008)
                return
            previous = self.socket
            if previous is not None:
                self._detach(previous)
            self.socket, self._token, self._last_seen = socket, token, monotonic()
            if previous is not None:
                try:
                    await previous.close(code=1000)
                except (OSError, RuntimeError, WebSocketDisconnect):
                    pass
            await socket.send_text("ready")
            while self.socket is socket:
                message = await asyncio.wait_for(socket.receive_text(), timeout=55)
                if self.socket is not socket or not self._valid(socket, token):
                    await socket.close(code=1008)
                    break
                if len(message.encode("utf-8")) >= 96 * 1024:
                    await socket.close(code=1009)
                    break
                if self._receive(message):
                    self._last_seen = monotonic()
                del message
        except (ValueError, RecursionError):
            await socket.close(code=1008)
        except (OSError, RuntimeError, KeyError, WebSocketDisconnect):
            pass
        finally:
            self._detach(socket)


@router.websocket("/desktop")
async def desktop(socket: WebSocket):
    await socket.app.state.desktop.listen(socket)
