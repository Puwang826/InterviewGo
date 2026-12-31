import os
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import OperationalError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import daily_memory, desk_autonomy
from app.advice import router as advice_router
from app.agent.intake import IntakeConflict
from app.agent.selection import Selection, SelectionFlow
from app.agent_access import router as access_router
from app.api import router as workspace_router
from app.bridge import Pairing
from app.bridge import router as bridge_router
from app.day_plan import router as day_plan_router
from app.desk_assistant import Sessions as AssistantSessions
from app.desk_assistant import router as assistant_router
from app.desktop import DesktopRelay
from app.desktop import router as desktop_router
from app.imports.parser import ExcelError
from app.intake_review import router as intake_router
from app.interviews.calendar import router as calendar_router
from app.interviews.journal import router as journal_router
from app.interviews.ocr import router as ocr_router
from app.interviews.recordings import router as recording_router
from app.library import router as library_router
from app.models.catalog import SettingsConflict, SettingsError
from app.models.chat import Chat, ModelError
from app.models.settings import system_vault
from app.modules.jobs.store import ConflictError, JobNotFoundError
from app.organizer import router as organizer_router
from app.pipeline import router as pipeline_router
from app.prep import Sessions, automatic
from app.prep import router as prep_router
from app.runtime import open_runtime, open_workspace
from app.task_bridge import router as task_router
from app.workspace import WorkspaceConflict, WorkspaceMissing
from app.workspace.store import JobInputError

WEB_ROOT = Path(__file__).resolve().parents[2] / "frontend" / "dist"


class Job(BaseModel):
    id: str
    title: str
    revision: int
    submitted: bool


class View(BaseModel):
    jobs: list[Job]
    task: Selection | None
    sqlite_version: str


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(min_length=1, max_length=64)


class Rename(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=80)
    revision: int = Field(ge=1, strict=True)


def create_app(
    data_dir: Path | None = None,
    *,
    chat: Chat | None = None,
    vault_factory=system_vault,
    web_root: Path = WEB_ROOT,
) -> FastAPI:
    directory = data_dir or Path(
        os.environ.get("INTERVIEWGO_DATA_DIR") or Path.home() / ".interviewgo"
    )
    directory = directory.expanduser().resolve()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with (
            open_runtime(directory / "d0") as flow,
            open_workspace(directory / "workspace", chat or Chat(), vault_factory) as services,
        ):
            app.state.flow = flow
            app.state.services = services
            app.state.pairing = Pairing()
            app.state.desktop = DesktopRelay()
            app.state.prep = Sessions()
            app.state.assistant = AssistantSessions()
            app.state.semantic_grants = {}
            async with (
                automatic.worker(services, app.state.prep) as automatic_learning,
                daily_memory.worker(services) as memory,
            ):
                app.state.automatic_learning = automatic_learning
                app.state.daily_memory = memory
                yield

    app = FastAPI(title="InterviewGo", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )
    router = APIRouter(prefix="/api/d0")

    @app.middleware("http")
    async def guard_writes(request: Request, call_next):
        # 本机同源页面，拒绝普通跨站表单提交。不为该接口启用 CORS。
        expected = "d0" if request.url.path.startswith("/api/d0/") else "d1"
        if (
            request.method not in {"GET", "HEAD", "OPTIONS"}
            and request.headers.get("X-InterviewGo") != expected
        ):
            return JSONResponse({"detail": "请从本机工作区发起操作。"}, status_code=403)
        if request.url.path.startswith("/api/v1/"):
            if not request.app.state.pairing.check(request):
                return JSONResponse(
                    {"detail": "请从本机工作台连接插件并重新配对。"}, status_code=403
                )
            limit = 65536
            if request.url.path.endswith("/recordings") and request.url.path.startswith(
                "/api/v1/interviews/"
            ):
                limit = 257 * 1024 * 1024
            elif request.url.path == "/api/v1/interviews/ocr":
                limit = 9 * 1024 * 1024
            elif request.url.path == "/api/v1/files" or (
                request.url.path.startswith("/api/v1/prep/")
                and request.url.path.endswith(("/document/preview", "/document/link"))
            ):
                limit = 21 * 1024 * 1024
            elif request.url.path == "/api/v1/imports":
                limit = 11 * 1024 * 1024
            elif request.url.path.startswith(
                (
                    "/api/v1/imports/",
                    "/api/v1/advice/",
                    "/api/v1/library/",
                    "/api/v1/prep",
                    "/api/v1/tasks/",
                    "/api/v1/intake/",
                    "/api/v1/interviews/",
                    "/api/v1/agent-access/",
                    "/api/v1/day-plan",
                )
            ):
                limit = 256 * 1024
            if "transfer-encoding" in request.headers:
                return JSONResponse({"detail": "请使用已知大小的请求。"}, status_code=411)
            length = request.headers.get("content-length", "0")
            if not length.isdigit() or len(length) > 10 or int(length) > limit:
                return JSONResponse(
                    {
                        "detail": "内容过大，请缩小所选范围。Excel 最大 10 MiB，普通资料最大 20 MiB，录音最大 256 MiB。"
                    },
                    status_code=413,
                )
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        # 默认校验响应会包含出错的 input，可能泄露 Key 或私人资料。
        detail = "请检查必填项、文本长度和日期格式。"
        if request.url.path.startswith("/api/v1/settings"):
            detail = "请核对接口地址、模型名称和 API Key 格式。"
            for error in exc.errors():
                cause = error.get("ctx", {}).get("error")
                if isinstance(cause, SettingsError):
                    detail = str(cause)
        return JSONResponse({"detail": detail}, status_code=422)

    @app.exception_handler(ModelError)
    async def model_error(_: Request, exc: ModelError):
        return JSONResponse(exc.feedback(), status_code=502)

    @app.exception_handler(SettingsError)
    @app.exception_handler(ExcelError)
    @app.exception_handler(JobInputError)
    async def input_error(_: Request, exc: SettingsError | ExcelError | JobInputError):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(ValueError)
    async def invalid_value(_: Request, exc: ValueError):
        return JSONResponse({"detail": "请检查日期或输入内容。"}, status_code=422)

    @app.exception_handler(ConflictError)
    @app.exception_handler(SettingsConflict)
    @app.exception_handler(IntakeConflict)
    @app.exception_handler(WorkspaceConflict)
    async def conflict(_: Request, exc: ConflictError):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(JobNotFoundError)
    @app.exception_handler(WorkspaceMissing)
    async def missing(_: Request, exc: JobNotFoundError):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(OperationalError)
    async def db_unavailable(_: Request, exc: OperationalError):
        return JSONResponse({"detail": "数据库暂时不可用，请刷新核对保存结果。"}, status_code=503)

    @router.get("")
    async def view() -> View:
        flow: SelectionFlow = app.state.flow
        task = await flow.read()
        jobs = await flow.store.list_jobs()
        return View(jobs=[Job(**j) for j in jobs], task=task, sqlite_version=sqlite3.sqlite_version)

    @router.post("/tasks")
    async def start() -> View:
        await app.state.flow.start()
        return await view()

    @router.post("/tasks/{task_id}/resume")
    async def resume(task_id: str, choice: Choice) -> View:
        try:
            await app.state.flow.resume(task_id, choice.job_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return await view()

    @router.patch("/jobs/{job_id}")
    async def rename(job_id: str, update: Rename) -> View:
        await app.state.flow.store.rename(job_id, update.title, update.revision)
        return await view()

    app.include_router(workspace_router)
    app.include_router(day_plan_router)
    app.include_router(task_router)
    app.include_router(intake_router)
    app.include_router(calendar_router)
    app.include_router(journal_router)
    app.include_router(ocr_router)
    app.include_router(recording_router)
    app.include_router(assistant_router)
    app.include_router(desk_autonomy.router)
    app.include_router(daily_memory.router)
    app.include_router(access_router)
    app.include_router(bridge_router)
    app.include_router(desktop_router)
    app.include_router(pipeline_router)
    app.include_router(prep_router)
    app.include_router(advice_router)
    app.include_router(library_router)
    app.include_router(organizer_router)
    app.include_router(router)
    if (web_root / "index.html").is_file():

        @app.get("/d0")
        async def demo():
            return FileResponse(web_root / "index.html")

        app.mount("/", StaticFiles(directory=web_root, html=True), name="frontend")
    return app
