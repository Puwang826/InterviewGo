"""J04–J07 与插件开发自检。独立端口、凭据、页面、数据和模拟模型。"""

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

from app.desktop import DesktopAway, DesktopError
from app.main import create_app
from app.models.chat import Chat
from app.pet_actions import PetActions
from app.workspace import WorkspaceConflict
from tools.d5 import EVENTS, reply, run_directory

ROOT = Path(__file__).resolve().parents[2] / ".tools" / "d6"
WEB_ROOT = ROOT.parent / "d6-web"
PORT = 18316
ADDRESS = f"http://127.0.0.1:{PORT}/v1"

TITLE = "Agent 应用开发实习"
DESCRIPTION = "负责工具路由和失败重试。\n需要操作审计经验。"
EXCERPT = "智能客服项目，负责工具路由和失败重试。"
OTHER_TITLE = "Platform Engineering Intern"
OTHER_JD = "Build deployment tools."
PAGES = {
    "card": ("save", "detail"),
    "other": ("save", "second-listing"),
    "form": ("help", "form"),
    "nested": ("help", "nested-application"),
}
PRIVATE = (
    "不可读取",
    "退款系统维护",
    "智能客服",
    "演练中搭建了检索服务",
    "内部检索项目",
    "未勾选的经历",
)
SHEET_LABELS = {
    "nested": (
        "项目描述",
        "实习职责",
        "自我评价",
        "申请理由",
        "What are your strengths?",
        "项目名称",
        "实习公司",
    ),
    "form": (
        "工作描述",
        "个人职责",
        "项目名称",
        "成果",
        "个人优势",
        "请描述你的项目里最困难的挑战",
    ),
}


class _PetDemo:
    """仅供合成工作区执行固定样例。拒绝自定义网址、脚本、写入内容和模型输入。"""

    def __init__(self, state):
        self.state = state
        self.task = None
        self.step = ""
        self.source = ""
        self.token = None
        self.lock = asyncio.Lock()

    @staticmethod
    def require(condition):
        if not condition:
            raise ValueError

    async def open_fixture(self, mode, path):
        if self.task:
            self.task.reset()
        self.token = None
        task = PetActions(self.state)
        await task.start(mode)
        self.require(re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", task.host))
        self.require(task.host not in ("127.0.0.1:8000", f"127.0.0.1:{PORT}"))
        self.require(task.url == f"http://{task.host}/{path}.html")
        if mode == "save":
            scope = task.page_preview()
            self.require(scope["model"] == "d6" and scope["text"])
            self.require(not any(value in scope["text"] for value in PRIVATE))
            self.token = scope["token"]
        if mode != "save":
            self.require(
                len(task.saved) == 1
                and task.saved[0]["company"] == "星舟"
                and task.saved[0]["title"] == TITLE
                and task.saved[0]["stage"] == "saved"
            )
            self.require(len(task.resumes) == 1 and task.resumes[0]["name"] == "合成演练.txt")
            task.target(task.saved[0])
        return task

    async def recognize(self):
        task = self.task
        token, self.token = self.token, None
        self.require(token)
        await task.recognize(token)
        self.require(len(task.jobs) == 1)
        task.select(0)
        job = task.jobs[0]
        if self.source == "card":
            self.require(
                job
                == dict(company="星舟", title=TITLE, city="上海", number="DEMO-42", url=task.url)
            )
        elif self.source == "other":
            self.require(job["company"] == "Northwind" and job["title"] == OTHER_TITLE)
            self.require(job["url"] == f"http://{task.host}/detail.html?source=careers#opening")
            self.require(await task.description() == OTHER_JD)

    async def preview_sheet(self):
        # 两个申请页都缺少岗位名。选择工作台的记录和实际简历后才准备本次请求。
        task = self.task
        style = "faithful" if self.source == "nested" else "tailored"
        scope = await task.sheet_preview(task.resumes[0]["id"], style=style)
        self.require(scope["model"] == "d6" and scope["host"] == f"127.0.0.1:{PORT}")
        self.require(scope["style"] == style and task.pending_offer)
        self.require(scope["job"] == {"company": "星舟", "title": TITLE})
        self.require(scope["resume"] == EXCERPT and scope["jd"] == DESCRIPTION)
        self.require(not scope["truncated"] and TITLE not in scope["text"])
        self.require(not any(value in scope["text"] for value in PRIVATE))
        self.require(all(label in scope["text"] for label in SHEET_LABELS[self.source]))
        self.token = scope["token"]

    def verify_sheet(self, text):
        self.require(isinstance(text, str) and EXCERPT in text)
        self.require("家庭现居住地" not in text and "不可读取" not in text)
        items = self.task.sheet_items
        self.require(len(items) == len(SHEET_LABELS[self.source]))
        self.require(
            all(
                label in item["label"] and (item["answer"] or item["reason"])
                for item, label in zip(items, SHEET_LABELS[self.source], strict=True)
            )
        )
        self.require(not self.task.pending_offer)
        # 模拟模型故意逆序返回，最终只能按网页顺序交给本人核对。
        offsets = [text.index(label) for label in SHEET_LABELS[self.source]]
        self.require(offsets == sorted(offsets))
        self.require("智能客服项目" in text[text.index("项目名称") : offsets[-1]])

    async def run(self, step):
        pairing = self.state.pairing
        if step == "approve":
            self.require(not self.state.desktop.connected())
            self.require(pairing.decide(pairing.pending(), True))
            return
        self.require(pairing.desktop_only and self.state.desktop.connected())
        previous, self.step = self.step, ""
        task = self.task
        if step in PAGES:
            self.source = step
            self.task = await self.open_fixture(*PAGES[step])
        elif step == "recognize" and previous in ("card", "other"):
            await self.recognize()
        elif step == "description" and previous == "recognize" and self.source == "card":
            self.require(await task.description() == DESCRIPTION)
        elif step == "confirm" and previous == "description":
            result = await task.save("星舟", TITLE, task.jobs[0]["url"], DESCRIPTION)
            if "choices" in result:
                self.require(len(result["choices"]) == 1)
                result = await task.resolve(result["choices"][0]["id"])
            self.require(result["item"]["stage"] == "saved")
        elif step == "preview" and previous in SHEET_LABELS:
            await self.preview_sheet()
        elif step == "generate" and previous == "preview":
            self.verify_sheet(await task.generate_sheet(self.token))
        elif step == "resume" and previous == "away":
            self.verify_sheet(await task.resume_sheet())
        elif step == "review" and previous in ("generate", "resume", "review"):
            # 验证逐项确认前的原页核对，不触及系统剪贴板。
            await task.check_sheet()
        elif step == "repeat" and previous == "review":
            try:
                await task.generate_sheet(self.token)
            except WorkspaceConflict:
                pass
            else:
                raise ValueError
        elif step == "receipt":
            self.task = await self.open_fixture("progress", "receipt")
        elif step == "submit" and previous == "receipt":
            result = await task.change(
                "submit", applied_on="2026-12-27", resume_id=task.resumes[0]["id"]
            )
            self.require(result["item"]["stage"] == "submitted")
        else:
            raise ValueError
        self.step = step

    async def handle(self, request, run):
        if (
            request.headers.get("X-D6-Run") != run
            or "origin" in request.headers
            or request.headers.get("content-length", "0") != "0"
            or "transfer-encoding" in request.headers
            or request.url.query
        ):
            return JSONResponse({}, status_code=403)
        if self.lock.locked():
            return JSONResponse({}, status_code=409)
        async with self.lock:
            try:
                await self.run(request.url.path.removeprefix("/__d6/"))
            except DesktopAway:
                if self.task and self.task.sheet_items and not self.task.pending_offer:
                    self.step = "away"
                    return JSONResponse({"error": "away"}, status_code=409)
                return JSONResponse({"error": "fixture"}, status_code=409)
            except DesktopError as exc:
                error = {
                    "当前是本机工作台，请先切到招聘网页。": "workbench",
                    "页面或岗位已变化，请重新读取当前页。": "changed",
                }.get(str(exc), "unavailable")
                return JSONResponse({"error": error}, status_code=409)
            except (ValueError, RuntimeError, KeyError, IndexError):
                return JSONResponse({"error": "fixture"}, status_code=409)
        return JSONResponse({"ok": True})


def _page_reply(data: dict) -> dict:
    """只给固定的合成网页提供已知答案，所有引用从本次收到的节点中取得。"""
    nodes = data["nodes"]
    if not isinstance(nodes, list) or not all(isinstance(node, dict) for node in nodes):
        return {}
    # 申请表里已有的“智能客服”不能出现在网页节点里。本人选的简历可以包含同一词。
    text = json.dumps(nodes, ensure_ascii=False)
    if any(value in text for value in (*PRIVATE, "://", "127.0.0.1", "source=careers")):
        return {}
    if any("url" in node or "value" in node for node in nodes):
        return {}
    ids = {node["text"]: node["id"] for node in nodes if node.get("text")}
    jobs, fields = [], []
    if OTHER_TITLE in ids:
        jobs.append(
            {
                "company": "Northwind",
                "title": OTHER_TITLE,
                "city": "Dublin",
                "number": "",
                "link": ids["View this opening"],
                "jd": [ids[OTHER_JD]],
            }
        )
    elif TITLE in ids and "星舟" in ids:
        jobs.append(
            {
                "company": "星舟",
                "title": TITLE,
                "city": "上海" if "上海" in text else "",
                "number": "DEMO-42" if "DEMO-42" in text else "",
                "link": None,
                "jd": [
                    ids[line]
                    for line in DESCRIPTION.splitlines()
                    if data["mode"] == "listing" and line in ids
                ],
            }
        )
    if data["mode"] in ("application", "form_sheet"):
        # 固定测试题与答题框均按样例顺序出现。没有这些节点就不生成相应的引用。
        if "What are your strengths?" in ids:
            labels = SHEET_LABELS["nested"]
        elif "工作描述" in ids:
            labels = SHEET_LABELS["form"]
        else:
            labels = ("实习经历", "个人优势")
        if data["mode"] == "form_sheet":
            if set(data) != {"mode", "nodes", "job", "jd", "resume", "style"}:
                return {}
            if data["style"] not in {"faithful", "tailored"}:
                return {}
            if labels in SHEET_LABELS.values() and (
                data["job"] != {"company": "星舟", "title": TITLE}
                or data["jd"] != DESCRIPTION
                or data["resume"] != EXCERPT
                or data["style"] != ("faithful" if labels == SHEET_LABELS["nested"] else "tailored")
            ):
                return {}
            # 模拟模型误把个人地址当成可起草的条目，核对时应舍弃。
            labels = (*labels, "家庭现居住地")
        for label in labels:
            if label not in ids:
                continue
            control = next(
                (
                    n["id"]
                    for n in nodes
                    if n["id"] >= ids[label] and n["kind"] in {"input", "textarea", "editor"}
                ),
                None,
            )
            if control is None:
                continue
            references = [ids[label]]
            if label in ("工作描述", "个人职责") and "实习经历" in ids:
                references.insert(0, ids["实习经历"])
            if label in ("项目名称", "成果") and "项目经历" in ids:
                references.insert(0, ids["项目经历"])
            if data["mode"] == "form_sheet":
                quote = re.sub(r"^\[1\] ", "", data["resume"].strip().splitlines()[0])[:100]
                if label == "项目名称":
                    quote = "智能客服项目"
                elif label in {"实习职责", "实习公司", "工作描述", "个人职责", "成果"}:
                    quote = ""
                fields.append(
                    {
                        "control": control,
                        "labels": references,
                        "answer": quote,
                        "lines": [1] if quote else [],
                    }
                )
            else:
                prompts = (*SHEET_LABELS["nested"][2:5], *SHEET_LABELS["form"][4:])
                fields.append({"control": control, "labels": references, "open": label in prompts})
        if data["mode"] == "form_sheet":
            return {"fields": fields[::-1]}
    return {"jobs": jobs, "fields": fields}


def mock_result(instruction: str, raw: str) -> tuple[str, dict]:
    if not raw.startswith("{"):
        return reply(instruction, raw)
    try:
        data = json.loads(raw)
    except ValueError:
        return "unsupported", {}
    if not isinstance(data, dict):
        return "unsupported", {}
    mode = data.get("mode")
    if mode in ("listing", "application", "form_sheet"):
        try:
            return mode, _page_reply(data)
        except (KeyError, TypeError, ValueError, IndexError):
            return mode, {}
    if mode == "outline":
        return mode, {"sections": [{"start": 1, "heading": "练习要点"}]}
    if mode == "extract":
        return mode, {"quotes": [data["text"].splitlines()[0][:100]]}
    if mode == "organize":
        return mode, {
            "folder": (data["folders"] or [None])[0],
            "tags": ["面经", "项目"],
            "related": data["related"][:1],
            "reason": "模拟建议，请核对标题和所选材料。",
        }
    if mode in {"compare", "form"}:
        resume = data["resume"].strip().splitlines()[0][:100]
        if mode == "form":
            return mode, {
                "drafts": [{"field": "个人优势", "text": resume, "evidence": resume}],
                "review": ["模拟输出，请核对经历归属。"],
            }
        jd = data["jd"].strip().splitlines()
        items = [
            {
                "kind": "match",
                "jd": jd[0][:100],
                "resume": resume,
                "reason": "模拟匹配，用于核对引用。",
            }
        ]
        if len(jd) > 1 and len(jd[1]) > 1:
            items.append({"kind": "missing", "jd": jd[1][:100], "resume": None, "reason": "未体现"})
        return mode, {"items": items}
    return reply(instruction, raw)


def create_d6_app(folder: Path):
    events = folder / EVENTS

    def receive(request: httpx.Request) -> httpx.Response:
        data = json.loads(request.content)
        if (
            str(request.url) != ADDRESS + "/chat/completions"
            or "authorization" in request.headers
            or data["model"] not in {"d6", "d6-drop"}
        ):
            return httpx.Response(400)
        system, user = data["messages"]
        kind, result = mock_result(system["content"], user["content"])
        with events.open("a", encoding="ascii") as log:
            log.write(kind + "\n")
        if data["model"] == "d6-drop":
            raise httpx.ReadError("Simulated loss", request=request)
        if not result:
            return httpx.Response(400)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})

    app = create_app(
        folder,
        chat=Chat(httpx.MockTransport(receive)),
        vault_factory=lambda: None,
        web_root=WEB_ROOT,
    )
    pet = _PetDemo(app.state)

    @app.middleware("http")
    async def audit(request: Request, call_next):
        # 仅独立合成服务能替代桌宠按钮。没有通用转发能力，不访问个人工作台。
        if request.method == "POST" and request.url.path.startswith("/__d6/"):
            return await pet.handle(request, folder.name)
        if request.url.path == "/__d6" and request.method == "GET":
            return JSONResponse(
                {"run": folder.name, "events": events.read_text(encoding="ascii").splitlines()},
                headers={"Cache-Control": "no-store"},
            )
        return await call_next(request)

    return app


async def serve(folder: Path):
    server = uvicorn.Server(
        uvicorn.Config(create_d6_app(folder), host="127.0.0.1", port=PORT, access_log=False)
    )
    marker = folder / "stop"
    previous = marker.read_bytes() if marker.exists() else None
    print(f"D6 run {folder.name}  http://127.0.0.1:{PORT}/  (mock only)", flush=True)
    task = asyncio.create_task(server.serve())
    while not task.done():
        await asyncio.wait([task], timeout=0.5)
        if marker.exists() and marker.read_bytes() != previous:
            server.should_exit = True
    await task


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resume")
    mode.add_argument("--stop")
    parser.add_argument("--api-only", action="store_true")
    args = parser.parse_args()
    try:
        if args.stop is not None:
            folder = run_directory(ROOT, args.stop)
            (folder / "stop").write_text(uuid4().hex, encoding="ascii")
            print("Stopping", folder.name)
            return
        if not args.api_only and not (WEB_ROOT / "d6.txt").is_file():
            parser.error("请先执行 d6.cmd build 准备隔离页面。")
        folder = run_directory(ROOT, args.resume)
        asyncio.run(serve(folder))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
