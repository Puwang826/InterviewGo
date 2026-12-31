"""D5 交接专用入口。真实页面与业务服务，独立目录、模拟模型、禁用系统凭据库。"""

import argparse
import asyncio
import json
import re
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from fastapi import Request
from fastapi.responses import JSONResponse

from app.imports.assistant import _CORRECT, _IDENTIFY
from app.main import create_app
from app.models.chat import INSTRUCTION, SAMPLE, Chat

ROOT = Path(__file__).resolve().parents[2] / ".tools" / "d5"
WEB_ROOT = ROOT.parent / "d5-web"
PORT = 18315
ADDRESS = f"http://127.0.0.1:{PORT}/v1"
EVENTS = "model-events.txt"
MAPPING = {"company": "A", "title": "B", "status": "C", "applied_on": "D", "url": "E"}


def run_directory(root: Path, run_id: str | None) -> Path:
    """只允许新建或重开本工具创建的目录。无任意路径、清空和覆盖选项。"""
    if run_id is not None and not re.fullmatch("[a-f0-9]{12}", run_id):
        raise ValueError("无效的 D5 运行编号。")
    folder = root / (run_id or uuid4().hex[:12])
    if folder.resolve() != folder:
        raise ValueError("无效的 D5 运行编号或数据路径。")
    if run_id is None:
        folder.mkdir(parents=True, exist_ok=False)
        (folder / EVENTS).touch(exist_ok=False)
    elif not (folder / EVENTS).is_file():
        raise ValueError("没有找到对应的 D5 运行编号。")
    for name in ("workspace", "d0", EVENTS, "stop"):
        path = folder / name
        if path.resolve() != path:
            raise ValueError("D5 目录中不应包含指向其他位置的路径。")
    return folder


def reply(instruction: str, text: str) -> tuple[str, dict]:
    # 只演示交接文档约定的几句输入。非约定内容不能伪造识别成功。
    if instruction == _IDENTIFY:
        headers = json.loads(text).get("headers", [])
        if any(h["row"] == 2 and [c["id"] for c in h["columns"]] == list("ABCDE") for h in headers):
            return "identify", {"header_row": 2, "mapping": MAPPING}
    if instruction == _CORRECT and text == "岗位改成后端研发":
        return "suggest", {"changes": {"title": "后端研发"}}
    if instruction == INSTRUCTION and text in {
        SAMPLE,
        "我已经投了星舟。",
        "我还没投星舟的后端开发。",
    }:
        return "intake", {
            "company": "星舟",
            "title": "后端开发" if "后端开发" in text else None,
            "applied_on": None,
            "submitted": "没投" not in text,
        }
    return "unsupported", {}


def create_d5_app(folder: Path):
    events = folder / EVENTS

    def receive(request: httpx.Request) -> httpx.Response:
        data = json.loads(request.content)
        model = data["model"]
        kind, fields = "unsupported", {}
        if (
            str(request.url) == ADDRESS + "/chat/completions"
            and "authorization" not in request.headers
            and model in ("d5", "d5-drop")
        ):
            system, user = data["messages"]
            kind, fields = reply(system["content"], user["content"])
        dropped = model == "d5-drop" and bool(fields)
        # 计数点位于模型收到请求之后。仅保留事件种类，重启后仍可核对是否重发。
        with events.open("a", encoding="ascii") as log:
            log.write(kind + ("-drop" if dropped else "") + "\n")
        if dropped:
            raise httpx.ReadError("D5 simulated response loss", request=request)
        if not fields:
            return httpx.Response(400)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(fields)}}]})

    app = create_app(
        folder,
        chat=Chat(httpx.MockTransport(receive)),
        vault_factory=lambda: None,
        web_root=WEB_ROOT,
    )

    @app.middleware("http")
    async def audit(request: Request, call_next):
        if request.method == "GET" and request.url.path == "/__d5":
            return JSONResponse(
                {"run": folder.name, "events": events.read_text(encoding="ascii").splitlines()},
                headers={"Cache-Control": "no-store"},
            )
        return await call_next(request)

    return app


async def serve(folder: Path) -> None:
    config = uvicorn.Config(create_d5_app(folder), host="127.0.0.1", port=PORT, access_log=False)
    server = uvicorn.Server(config)
    stop = folder / "stop"
    # 标记只属于本轮进程，重启沿用同一份测试数据时忽略上一轮停止标记。
    previous = stop.read_bytes() if stop.exists() else None
    print(f"D5 run {folder.name}  http://127.0.0.1:{PORT}/  (mock only)", flush=True)
    task = asyncio.create_task(server.serve())
    while not task.done():
        await asyncio.wait([task], timeout=0.5)
        if stop.exists() and stop.read_bytes() != previous:
            server.should_exit = True
    await task


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resume", metavar="ID", help="重开该编号的 D5 合成工作区")
    mode.add_argument("--stop", metavar="ID", help="仅请求该编号的 D5 服务正常退出")
    args = parser.parse_args()
    try:
        folder = run_directory(ROOT, args.resume if args.resume is not None else args.stop)
        if args.stop is not None:
            (folder / "stop").write_text(uuid4().hex, encoding="ascii")
            print(f"Stop requested for D5 run {folder.name}.")
            return
        if not (WEB_ROOT / "index.html").is_file() or not (WEB_ROOT / "d5-fixes.txt").is_file():
            parser.error("缺少独立测试构建，请先在项目根目录运行 d5.cmd build。")
        asyncio.run(serve(folder))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
