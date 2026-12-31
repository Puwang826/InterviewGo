"""按本次授权派发专项任务。图中只流转任务信封，材料、模型连接和草稿不入检查点。"""

from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context

from app.models.catalog import Connection
from app.models.chat import Chat, Completion

Role = Literal[
    "listing",
    "application",
    "form_sheet",
    "compare",
    "form",
    "organize",
    "outline",
    "extract",
    "prep_chat",
    "prep_interview",
    "prep_checklist",
    "prep_discuss",
    "prep_answer",
]
Specialist = Callable[[Chat, Connection, dict], Awaitable[Completion]]
Verifier = Callable[[str, dict, dict], dict]


@dataclass(frozen=True)
class Assignment:
    # 用户入口已选定任务。接收方、输入字段和程序核验规则不由模型决定。
    execute: Specialist
    verify: Verifier
    allowed: frozenset[str]


class Message(TypedDict):
    request_id: str
    mode: Role
    step: Literal["assigned", "proposed", "verified"]


@dataclass
class Session:
    request_id: str
    mode: Role
    assignment: Assignment
    payload: dict = field(repr=False)
    chat: Chat = field(repr=False)
    connection: Connection = field(repr=False)
    spent: bool = False
    proposal: Completion | None = field(default=None, repr=False)
    result: Completion | None = field(default=None, repr=False)

    def check(self, message: Message, step: str) -> None:
        if (message["request_id"], message["mode"], message["step"]) != (
            self.request_id,
            self.mode,
            step,
        ):
            raise ValueError("任务不匹配，请重新核对。")


def _assign(mode: Role) -> Assignment:
    if mode == "prep_chat":
        from app.agent.prep_chat import ALLOWED, propose, verify

        return Assignment(propose, verify, ALLOWED)
    if mode in ("listing", "application"):
        from app.agent.webpage import propose, verify

        return Assignment(propose, verify, frozenset({"mode", "nodes"}))
    if mode == "form_sheet":
        from app.agent.form_sheet import propose, verify

        return Assignment(
            propose, verify, frozenset({"mode", "nodes", "job", "resume", "jd", "style"})
        )
    if mode in ("prep_interview", "prep_checklist", "prep_discuss", "prep_answer"):
        from app.prep.specialists import ALLOWED, propose, verify

        return Assignment(propose, verify, ALLOWED)
    if mode == "extract":
        from app.organizer import extract, verify_extract

        return Assignment(extract, verify_extract, frozenset({"mode", "text"}))
    if mode == "outline":
        from app.organizer import outline, verify_outline

        return Assignment(outline, verify_outline, frozenset({"mode", "paragraphs"}))
    if mode == "organize":
        from app.organizer import suggest, verify

        return Assignment(
            suggest, verify, frozenset({"mode", "title", "text", "folders", "related"})
        )
    from app.advice.specialists import compare, draft, verify

    if mode not in ("compare", "form"):
        raise ValueError("未知的任务类型。")
    keys = {"mode", "jd", "resume", "prompt"}
    if mode == "form":
        keys.add("job")
    return Assignment(compare if mode == "compare" else draft, verify, frozenset(keys))


def _route(message: Message, runtime: Runtime[Session]) -> Role:
    runtime.context.check(message, "assigned")
    return runtime.context.mode


def _worker(role: Role):
    async def propose(message: Message, runtime: Runtime[Session]) -> dict:
        session = runtime.context
        session.check(message, "assigned")
        if role != session.mode or session.spent:
            raise ValueError("任务越权或已执行，请先核对。")
        session.spent = True
        # 专员只拿到隔离的输入副本，没有数据库写权限或其他任务的聊天历史。
        session.proposal = await session.assignment.execute(
            session.chat, session.connection, deepcopy(session.payload)
        )
        return {"step": "proposed"}

    return propose


def _verify(message: Message, runtime: Runtime[Session]) -> dict:
    session = runtime.context
    session.check(message, "proposed")
    if session.proposal is None or session.result is not None:
        raise ValueError("没有可供核验的结果。")
    clean = session.assignment.verify(session.mode, session.payload, session.proposal.fields)
    session.result = replace(session.proposal, fields=clean)
    return {"step": "verified"}


def _graph():
    builder = StateGraph(Message, context_schema=Session)
    routes = {
        "listing": "read_job_page",
        "application": "read_form_page",
        "form_sheet": "write_form_sheet",
        "compare": "comparison",
        "form": "application",
        "organize": "librarian",
        "outline": "note_editor",
        "extract": "reader",
        "prep_chat": "prep_conversation",
        "prep_interview": "project_interviewer",
        "prep_checklist": "question_planner",
        "prep_discuss": "question_coach",
        "prep_answer": "answer_editor",
    }
    builder.add_conditional_edges(START, _route, routes)
    for role, node in routes.items():
        builder.add_node(node, _worker(role))
        builder.add_edge(node, "evidence")
    builder.add_node("evidence", _verify)
    builder.add_edge("evidence", END)
    return builder.compile(checkpointer=False)


_workflow = _graph()


async def dispatch(
    *, request_id: str, mode: Role, chat: Chat, connection: Connection, payload: dict
) -> Completion:
    """入口先做授权、版本、用量及跨次防重。每次派发最多使用一个请求，不自动换人重试。"""
    assignment = _assign(mode)
    if not request_id or payload.get("mode") != mode or payload.keys() - assignment.allowed:
        raise ValueError("请先核对本次使用的材料范围。")
    if mode in ("form", "form_sheet") and (
        not isinstance(payload.get("job"), dict)
        or payload["job"].keys() != {"company", "title"}
        or not all(isinstance(value, str) for value in payload["job"].values())
    ):
        raise ValueError("网申只接受本次确认的公司与岗位。")
    session = Session(request_id, mode, assignment, deepcopy(payload), chat, connection)
    with tracing_context(enabled=False):
        result = await _workflow.ainvoke(
            Message(request_id=request_id, mode=mode, step="assigned"),
            context=session,
            config={"recursion_limit": 5},
        )
    session.check(result, "verified")
    if session.result is None:
        raise ValueError("没有已核验的结果。")
    return session.result
