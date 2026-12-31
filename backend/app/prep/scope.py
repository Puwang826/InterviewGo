"""把单次用户动作转为可预览、可核验的材料范围，不跨项目检索。"""

import hashlib
import json
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool

from app.agent.assistant.memory.types import Kind
from app.api import Input, Name
from app.workspace.store import JobInputError

from .records import draft_fragments, find_question, history_sources
from .references import visible_sources
from .selection import current_materials, selected_materials
from .understanding import cited_ids, prior_for

Key = Annotated[str, Field(min_length=1, max_length=64)]
Revision = Annotated[int, Field(strict=True, ge=1)]
Paragraph = Annotated[str, Field(max_length=8000)]
STYLES = {
    "try": "请听我试答，针对我的回答给反馈",
    "explain": "先讲解这道题",
    "followup": "换一个条件继续追问",
    "together": "一起推敲这道题",
}


class Materials(Input):
    operation_id: UUID
    name: Name = Field(max_length=100)
    resume_id: Key | None = None
    project: Paragraph = Field(min_length=1)
    supplement: Paragraph = ""
    jd: Paragraph = ""
    experience: Paragraph = ""


class Command(Input):
    operation_id: UUID
    revision: Revision
    kind: Literal["supplement", "jd", "experience"] | None = None
    op: Literal[
        "supplement",
        "link",
        "revise_fact",
        "dismiss",
        "restore_tip",
        "amend",
        "remove",
        "question",
        "select",
        "memory",
        "correct",
        "resolve",
        "fragment",
        "withdraw",
        "confirm",
        "revise_answer",
        "discard",
    ]
    question_id: Key | None = None
    source_id: Key | None = None
    turn_id: Key | None = None
    memory_id: Key | None = None
    action: Literal["correct", "resolve", "disable", "delete"] | None = None
    new_kind: Kind | None = None
    reviewed_draft_id: Key | None = None
    answer_id: Key | None = None
    library_id: Key | None = None
    library_revision: int | None = Field(default=None, strict=True, ge=0)
    library_file: StrictBool = False
    insight_id: Key | None = None
    insight_kind: (
        Literal["context", "contribution", "detail", "team", "idea", "inference", "open"] | None
    ) = None
    text: Paragraph = ""


class Action(Input):
    revision: Revision
    mode: Literal["prep_chat", "prep_interview", "prep_checklist", "prep_discuss", "prep_answer"]
    question_id: Key | None = None
    goal: str = Field(default="", max_length=500)
    style: Literal["try", "explain", "followup", "together"] | None = None
    message: str = Field(default="", max_length=8000)
    use_memory: StrictBool = False
    use_history: StrictBool = False
    with_experience: StrictBool = False
    review_ids: list[Key] = Field(default_factory=list, max_length=12)
    lookup_request_id: Key | None = None
    personalize: StrictBool = False
    allow_hypothesis: StrictBool = False
    memory_only: StrictBool = False
    materials_only: StrictBool = False
    summarize: StrictBool = False
    source_ids: list[Key] | None = None
    source_excerpt: Paragraph | None = None
    include_context: StrictBool | None = None
    # 刚关联的资料只可显式追加到本次普通聊天的自动范围，编号在本机签名。
    added_reference_id: Key | None = Field(default=None, exclude=True)
    # 仅主动梳理。原话选择按有效来源编号，助手编号只用于调整材料时收窄旧范围。
    history_ids: list[Key] | None = Field(default=None, exclude=True)
    summary_assistant_ids: list[Key] | None = Field(default=None, max_length=8, exclude=True)
    # 仅普通聊天的签名显式包含回答编号，不改变已有经验操作的序列化和回执。
    previous_answer_id: Key | None = Field(default=None, exclude=True)


class Run(Action):
    confirm: StrictBool
    token: Key
    request_id: UUID


def digest(*parts) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _history(project, question, summarize):
    entry = history_sources(project)
    context = {s["id"]: {**s, "kind": "entry_" + s["kind"]} for s in entry}
    turns = list(project["interview"])
    if question:
        turns.extend(question["turns"])
        context.update((s["id"], s) for s in history_sources(project, question, entry=entry))
    # 两级消息共享 ordinal。各自只取最近的有效前文，避免长条目挤掉原题讨论。
    ids = {s["id"] for s in entry[-8:]} | cited_ids(project)
    if question:
        ids.update([t["id"] for t in question["turns"] if t["id"] in context][-12:])
    if summarize:
        # 主动归纳时回看本人旧发言，不把各题的助手回复当作用户自己的事实。
        ids.update(s["id"] for s in entry if s["kind"] == "user")
        for related in project["questions"]:
            turns.extend(related["turns"])
            for s in history_sources(project, related):
                if s["kind"] == "user":
                    ids.add(s["id"])
                    context[s["id"]] = {**s, "kind": "related_user"}
    history = [
        context[t["id"]]
        for t in sorted(turns, key=lambda t: t["ordinal"])
        if t["id"] in ids and t["id"] in context
    ]
    for target in project["questions"] if summarize else ([question] if question else []):
        for item in draft_fragments(target).values():
            kind = (
                "unreviewed"
                if item["kind"] == "unreviewed"
                else ("related_user" if summarize else "user")
            )
            if item.get("corrected"):
                kind = "corrected_" + item["kind"]
            history.append({"id": item["id"], "kind": kind, "text": item["text"]})
    if summarize:
        return history
    # 只在普通对话限制前文，取完整发言。保留已核对分工，优先最近的真实对话。
    keep = {s["id"] for s in history if s["kind"].startswith("corrected_")}
    room = 10000
    for s in reversed(history):
        if s["id"] not in keep and len(s["text"]) <= room:
            keep.add(s["id"])
            room -= len(s["text"])
    return [s for s in history if s["id"] in keep]


def _summary_rows(project, history):
    """本机定位用。被更正或停用的整条不再开放，只能选仍可用的具体片段。"""
    origins = {t["id"]: (t["id"], None) for t in project["interview"]}
    for q in project["questions"]:
        origins.update((t["id"], (t["id"], q["id"])) for t in q["turns"])
        origins.update((f["id"], (f["turn_id"], q["id"])) for f in draft_fragments(q).values())
    for s in history:
        if s["kind"] == "entry_assistant":
            continue
        turn, question = origins[s["id"]]
        yield dict(id=s["id"], turn_id=turn, question_id=question, kind=s["kind"])


def summary_scope(project, action):
    # 不返回未选正文，也不把本机候选清单放进发给模型的 payload。
    if action.source_excerpt is not None:
        return {"rows": [], "context": False}
    context = (
        action.include_context if action.include_context is not None else action.source_ids is None
    )
    return {"rows": list(_summary_rows(project, _history(project, None, True))), "context": context}


def _summary_selection(project, action, history):
    if action.history_ids is None:
        if action.summary_assistant_ids is not None:
            # 材料变化会让依赖它的助手复述失效，不能再拿更早的回复自动补位。
            allowed = set(action.summary_assistant_ids)
            history = [s for s in history if s["kind"] != "entry_assistant" or s["id"] in allowed]
        return history, project["questions"]
    rows = {r["id"]: r for r in _summary_rows(project, history)}
    selected = set(action.history_ids)
    if len(selected) != len(action.history_ids) or not selected <= rows.keys():
        raise JobInputError("所选原话有重复或已不可用，请重新核对。")
    # 保留原讨论顺序。手选原话不夹带助手对未选内容的转述、其他题名或历史稿。
    topics = {rows[key]["question_id"] for key in selected}
    return (
        [s for s in history if s["id"] in selected],
        [q for q in project["questions"] if q["id"] in topics],
    )


def _conversation(project: dict, action: Action) -> dict:
    if action.summarize and (action.question_id or action.message):
        raise JobInputError("归纳只使用当前条目原有的记录。")
    if not action.summarize and not action.message.strip():
        raise JobInputError("请写下想聊的内容。")
    if action.goal or action.materials_only:
        raise JobInputError("请把本次想做的事直接写在消息里。")
    question = find_question(project, action.question_id) if action.question_id else None
    sources, context = selected_materials(project, action)
    previous = None
    if action.previous_answer_id:
        if not context or not question or not question["answers"]:
            raise JobInputError("仅在继续这道题并允许参考前文时才可带上回答。")
        answer = question["answers"][0]
        if action.previous_answer_id != answer["id"]:
            raise JobInputError("请重新核对这道题最新确认的回答。")
        previous = answer["text"]
    questions = []
    if context:
        # 只允许带回依赖本次可见材料的旧回复，递归排除对其他来源的复述。
        local = {**project, "sources": sources}
        history = _history(local, question, action.summarize)
        if action.summarize:
            history, candidates = _summary_selection(local, action, history)
        else:
            candidates = project["questions"][-12:]
        sources = sources + history
        questions = [q["text"] for q in candidates]
        if question and question["text"] not in questions:
            questions.append(question["text"])
    else:
        question = None
    return {
        "mode": action.mode,
        "name": project["name"],
        "category": project["category"],
        "message": action.message,
        "sources": sources,
        "questions": questions,
        "has_draft": bool(question and question["draft"]),
        **({"question": question["text"]} if question else {}),
        **({"previous_answer": previous} if previous else {}),
        **({"summarize": True} if action.summarize else {}),
        **(prior_for(project, sources) if context else {}),
    }


def materials(project: dict, action: Action) -> dict:
    if action.added_reference_id is not None and (
        action.mode != "prep_chat"
        or action.summarize
        or action.source_ids is not None
        or action.include_context is not None
        or action.source_excerpt is not None
    ):
        raise JobInputError("只能在普通对话的自动范围内追加关联资料。")
    if action.history_ids is not None or action.summary_assistant_ids is not None:
        if not action.summarize or not action.include_context or action.source_excerpt is not None:
            raise JobInputError("仅在主动梳理且允许参考讨论时可以选原话。")
        if action.history_ids is not None and action.summary_assistant_ids is not None:
            raise JobInputError("仅梳理选中原话时不带助手回复。")
    if action.mode != "prep_chat" and any(
        arg is not None
        for arg in (
            action.source_ids,
            action.include_context,
            action.source_excerpt,
            action.previous_answer_id,
        )
    ):
        raise JobInputError("本次材料选择仅用于条目对话和归纳。")
    if action.summarize and action.mode != "prep_chat":
        raise JobInputError("只能在本条目对话中归纳。")
    if action.mode != "prep_chat" and len(action.message) > 3000:
        raise JobInputError("本次发言最多 3000 字。")
    if action.review_ids and (
        action.mode != "prep_discuss"
        or action.use_history
        or action.use_memory
        or action.memory_only
        or len(action.review_ids) != len(set(action.review_ids))
    ):
        raise JobInputError("已选的复盘经验仅可供本次项目讨论使用。")
    if action.lookup_request_id and not (action.with_experience or action.review_ids):
        raise JobInputError("请从这次查找的原题继续。")
    mode = action.mode
    if (
        action.memory_only or action.personalize or action.allow_hypothesis
    ) and not action.with_experience:
        raise JobInputError("请使用本题记忆入口更新。")
    if action.memory_only and (action.personalize or action.allow_hypothesis):
        raise JobInputError("单独更新记忆时不同时分析习惯。")
    if action.personalize and action.style == "followup":
        raise JobInputError("请先确定是按个人习惯协作，还是按本题经验继续追问。")
    if action.with_experience and (
        mode != "prep_discuss" or action.use_history or action.use_memory
    ):
        raise JobInputError("本题记忆不能与整段讨论或旧手动经验同时发送。")
    if mode != "prep_discuss" and (action.style or action.use_memory or action.use_history):
        raise JobInputError("讨论方式和经验只用于本次单题讨论。")
    if mode == "prep_chat":
        return _conversation(project, action)
    # 其他任务的授权不覆盖关联资料库。其余材料仍按各自原有规则核验。
    sources = current_materials(
        project, [s for s in visible_sources(project) if s["kind"] != "reference"]
    )
    if action.review_ids:
        # 引用复盘不能把普通对话原本不附带的长材料全部加入。单份限定仍单独处理。
        chosen, context = selected_materials(project, action)
        if not context:
            raise JobInputError("只参考指定材料时不能同时使用面试复盘，请取消其中一项。")
        sources = [s for s in chosen if s["kind"] != "reference"]
    project = {**project, "sources": sources}
    payload = {"mode": mode, "sources": sources, "goal": action.goal}
    if action.materials_only and mode != "prep_answer":
        raise JobInputError("仅按项目材料起草只适用于整理本题。")
    if mode in ("prep_interview", "prep_checklist") and action.question_id:
        raise JobInputError("访谈和清单只针对当前项目。")
    if mode in ("prep_answer", "prep_checklist") and action.message:
        raise JobInputError("请先把新信息存为补充或单题讨论，再整理。")
    if action.message:
        payload["message"] = action.message
    if mode == "prep_interview":
        sources.extend(history_sources(project)[-4:])
    elif mode == "prep_checklist":
        if any(q["kind"] != "custom" for q in project["questions"]):
            raise JobInputError("已有考察清单，可以直接选题或补充自选题。")
    else:
        q = find_question(project, action.question_id)
        payload["question"] = q["text"]
        if mode == "prep_answer":
            if not q["turns"]:
                raise JobInputError("这道题还没有讨论，先说说你的思路。")
            if q["draft"]:
                raise JobInputError("请先核对现有草稿，再发起下一次整理。")
            if not action.materials_only:
                sources.extend(history_sources(project, q))
                # 已定位的发言不能再整轮带回。未整理的完整独立原句和有效本人分工分开标明。
                sources.extend(
                    {
                        "id": ref,
                        "kind": f"corrected_{f['kind']}"
                        if f.get("corrected")
                        else ("unreviewed" if f["kind"] == "unreviewed" else "user"),
                        "text": f["text"],
                    }
                    for ref, f in draft_fragments(q).items()
                )
        else:
            if not action.style:
                raise JobInputError("请选一种讨论方式。")
            payload["style"] = STYLES[action.style]
            if action.use_history:
                sources.extend(history_sources(project, q))
            if action.use_memory:
                if action.style != "followup":
                    raise JobInputError("请在换条件追问时选用经验。")
                m = next((m for m in q["memories"] if m["active"]), None)
                if not m:
                    raise JobInputError("该题没有可用的卡点，请关闭复用后继续。")
                sources.append({"id": m["id"], "kind": "memory", "text": m["text"]})
                payload["memory_id"] = m["id"]
    return payload
