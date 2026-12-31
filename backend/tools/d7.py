"""R46 项目备面开发自检。只处理约定的合成项目，无外部模型、系统凭据或共享数据。"""

import argparse
import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from fastapi import Request
from fastapi.responses import JSONResponse

ROOT = Path(__file__).resolve().parents[2] / ".tools" / "d7"
WEB_ROOT = ROOT.parent / "d7-web"
PORT = 18317
ADDRESS = f"http://127.0.0.1:{PORT}/v1"
MODES = ("prep_interview", "prep_checklist", "prep_discuss", "prep_answer")
PROJECT = "基于 LangGraph 开发售后 Agent，支持查订单和发起退款。我负责工具路由和失败重试。"
SUPPLEMENT = "查询重试是我做的，退款转人工是团队决定。"
QUERY = "查询重试上限怎么定？"
REFUND = "退款超时能直接重试吗？"
BLOCKER = "我还没想清超时后怎么确认退款到底有没有成功。"
CORRECTION = "我要练的是重复回调的处理。"


def mock_result(data: dict) -> dict:
    """按实际送达的来源作答。不查库、不按步骤号模拟记忆。"""
    mode = data["mode"]
    sources = data["sources"]
    if "未选" in json.dumps(data, ensure_ascii=False):
        return {}

    def source(kind: str, text: str):
        return next(s["id"] for s in sources if s["kind"] == kind and s["text"] == text)

    project = source("project", PROJECT)
    if mode == "prep_interview":
        return {"reply": "你具体承担了哪些工作？查询失败和退款超时分别由谁决定处理方式？"}
    supplement = source("supplement", SUPPLEMENT)
    if mode == "prep_checklist":
        return {
            "questions": [
                {
                    "topic": "查询重试",
                    "text": QUERY,
                    "kind": "experience",
                    "depth": "deep",
                    "reason": "你明确负责查询重试，需要解释上限的取舍。",
                    "criteria": "能结合延迟预算说明何时停止重试。",
                    "evidence": [{"source": supplement, "quote": "查询重试是我做的"}],
                },
                {
                    "topic": "退款超时",
                    "text": REFUND,
                    "kind": "scenario",
                    "depth": "deep",
                    "reason": "项目包含退款。转人工由团队决定，可推演结果未知时的风险。",
                    "criteria": "能区分请求失败和结果未知，说明如何避免重复退款。",
                    "evidence": [
                        {"source": project, "quote": "发起退款"},
                        {"source": supplement, "quote": "退款转人工是团队决定"},
                    ],
                },
                {
                    "topic": "工具路由",
                    "text": "意图模糊时怎样路由？",
                    "kind": "experience",
                    "depth": "explain",
                    "reason": "项目明确写了本人承担的工作。",
                    "criteria": "举例说明何时需要澄清。",
                    "evidence": [{"source": project, "quote": "我负责工具路由"}],
                },
                {
                    "topic": "框架作用",
                    "text": "LangGraph 在这条链路里做什么？",
                    "kind": "experience",
                    "depth": "overview",
                    "reason": "原文只说明用过该框架。",
                    "criteria": "能说清框架在项目中的用途。",
                    "evidence": [{"source": project, "quote": "基于 LangGraph 开发售后 Agent"}],
                },
            ]
        }

    question = data["question"]
    if question == REFUND and any("查询重试要先看剩余时间" in s["text"] for s in sources):
        return {}
    memory = data.get("memory_id")
    if mode == "prep_answer" and question == REFUND:
        if memory or any(s["kind"] == "memory" for s in sources):
            return {}
        return {
            "draft": SUPPLEMENT + "如果由我改进，我会先查原退款状态，结果未知时避免再次提交。",
            "evidence": [{"source": supplement, "quote": SUPPLEMENT}],
        }
    if mode != "prep_discuss":
        return {}
    if memory:
        selected = next(s for s in sources if s["kind"] == "memory")
        if question != REFUND or selected["id"] != memory:
            return {}
        if selected["text"] == BLOCKER:
            reply = "你上次提到难以确认首次退款的结果。如果查询退款状态的接口也超时了，如何避免重复退款？"
        elif selected["text"] == CORRECTION:
            reply = "你更正了练习重点。如果同一笔退款的成功回调到达两次，该怎样处理？"
        else:
            return {}
    elif any(s["kind"] == "memory" for s in sources):
        return {}
    elif question == QUERY:
        reply = "如果剩余时间只够再请求一次，你会如何决定？"
    elif question == REFUND and data.get("message") == BLOCKER:
        reply = "第一次退款已成功，但记录晚几秒才可见。这时再退一次会怎样？"
    elif question == REFUND:
        reply = "如果用户连续点击两次退款，你会怎样避免重复执行？"
    else:
        return {}
    return {"reply": reply, "used_memory": memory}


def create_d7_app(folder: Path):
    from app.main import create_app
    from app.models.chat import Chat
    from tools.d5 import EVENTS

    events = folder / EVENTS

    def receive(request: httpx.Request) -> httpx.Response:
        kind, fields, dropped = "unsupported", {}, False
        try:
            body = json.loads(request.content)
            if (
                str(request.url) == ADDRESS + "/chat/completions"
                and "authorization" not in request.headers
                and body["model"] in ("d7", "d7-drop")
            ):
                _, user = body["messages"]
                data = json.loads(user["content"])
                if data["mode"] in MODES:
                    kind = data["mode"]
                    dropped = body["model"] == "d7-drop"
                    fields = mock_result(data)
        except (KeyError, TypeError, ValueError, StopIteration):
            pass
        # 计数发生在收到请求之后，包括不支持的请求和回执丢失。不落盘请求正文或凭据。
        with events.open("a", encoding="ascii") as log:
            log.write(kind + ("-drop" if dropped else "") + "\n")
        if dropped:
            raise httpx.ReadError("D7 simulated response loss", request=request)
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
        if request.method == "GET" and request.url.path == "/__d7":
            return JSONResponse(
                {"run": folder.name, "events": events.read_text(encoding="ascii").splitlines()},
                headers={"Cache-Control": "no-store"},
            )
        return await call_next(request)

    return app


async def serve(folder: Path) -> None:
    server = uvicorn.Server(
        uvicorn.Config(create_d7_app(folder), host="127.0.0.1", port=PORT, access_log=False)
    )
    marker = folder / "stop"
    previous = marker.read_bytes() if marker.exists() else None
    print(f"D7 run {folder.name}  http://127.0.0.1:{PORT}/  (mock only)", flush=True)
    task = asyncio.create_task(server.serve())
    while not task.done():
        await asyncio.wait([task], timeout=0.5)
        if marker.exists() and marker.read_bytes() != previous:
            server.should_exit = True
    await task


def main():
    for prefix in ("LANGSMITH", "LANGCHAIN"):
        for name in ("TRACING_V2", "TRACING"):
            os.environ[f"{prefix}_{name}"] = "false"
    from tools.d5 import run_directory

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resume", metavar="ID", help="重开该编号的合成工作区")
    mode.add_argument("--stop", metavar="ID", help="仅请求该编号的服务退出")
    args = parser.parse_args()
    if args.stop is None and not all(
        path.resolve() == path and path.is_file()
        for path in (WEB_ROOT / "index.html", WEB_ROOT / "d7.txt")
    ):
        parser.error("请先执行 d7.cmd build 准备隔离页面。")
    try:
        folder = run_directory(ROOT, args.stop if args.stop is not None else args.resume)
    except ValueError as exc:
        parser.error(str(exc).replace("D5", "D7"))
    if args.stop is not None:
        (folder / "stop").write_text(uuid4().hex, encoding="ascii")
        print(f"Stop requested for D7 run {folder.name}.")
        return
    try:
        asyncio.run(serve(folder))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
