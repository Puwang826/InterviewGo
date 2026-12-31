"""项目内资料和原始讨论的本地读写。调用者持有同一个工作区事务。"""

import re
from uuid import uuid4

import sqlalchemy as sa

from app.workspace.store import JobInputError, WorkspaceConflict, WorkspaceMissing, now

from .memory_store import MemoryStore
from .references import attach, mark_unavailable, visible_sources
from .understanding import refresh, replace_snapshot, revise


def uid() -> str:
    return uuid4().hex[:16]


def source(kind: str, text: str) -> dict:
    return {"id": uid(), "kind": kind, "text": text}


def find_question(project: dict, key: str | None) -> dict:
    for item in project["questions"]:
        if item["id"] == key:
            return item
    raise JobInputError("请从当前项目选择一道题。")


def required(text: str, maximum: int) -> str:
    if not text or len(text) > maximum:
        raise JobInputError(f"请填写内容，最多 {maximum} 字。")
    return text


def draft_fragments(question: dict) -> dict[str, dict]:
    return {
        f"part_{i}": f
        for i, f in enumerate(question.get("fragments", ()))
        if f["active"] and (f["kind"] == "personal" or (f["kind"] == "team" and f.get("corrected")))
    } | {
        f"raw_{i}": r | {"kind": "unreviewed"}
        for i, r in enumerate(question.get("unprocessed", ()))
    }


def _turn(t: dict) -> dict:
    return {"id": t["id"], "kind": t["role"], "text": t["text"]}


def _mark_unavailable_inputs(project: dict) -> None:
    # 查当时实际输入的直接来源。原话和旧简历仍在本机，即使本轮不能再发也不算失效。
    turns = list(project["interview"])
    present = {s["id"] for s in project["sources"] if not s.get("unavailable")}
    for q in project["questions"]:
        turns.extend(q["turns"])
        for records in (q["memories"], q["fragments"]):
            present.update(row["id"] for row in records if row["active"])
    present.update(t["id"] for t in turns)
    for turn in turns:
        if turn["role"] != "assistant":
            continue
        # 仅核对本机 uid。按次授权的 answer:、动态摘录 excerpt_ 等不凭缺席推断失效。
        if any(
            key not in present and re.fullmatch(r"[0-9a-f]{16}", key)
            for key in turn.get("source_ids") or ()
        ):
            turn["source_unavailable"] = True


def history_sources(
    project: dict, q: dict | None = None, *, entry: list[dict] | None = None
) -> list[dict]:
    # 按时间顺序恢复可用来源。若一条助手回复曾读到已失效的内容，
    # 它及其下游复述都只保留在本机。未记录来源的旧回复同样不自动复用。
    memories = q["memories"] if q else []
    changed = {m["turn_id"] for m in memories if not m["active"]}
    if q:
        changed.update(q.get("blocked_turns", ()))
    allowed = {s["id"] for s in visible_sources(project)}
    if q and entry is not None:
        allowed.update(s["id"] for s in entry)
        allowed.update(f["id"] for f in draft_fragments(q).values())
    allowed.update(m["id"] for m in memories if m["active"])
    history = []
    for t in q["turns"] if q else project["interview"]:
        if t["id"] in changed:
            continue
        if t["role"] != "user" and (
            not t.get("source_ids") or not allowed.issuperset(t["source_ids"])
        ):
            continue
        allowed.add(t["id"])
        history.append(_turn(t))
    return history


def needs_review(project: dict, question: dict, draft: dict) -> bool:
    # 旧稿的引文只覆盖部分输入，不能据此断言未引用的讨论仍然有效。
    if not draft.get("source_ids"):
        return True
    # 原始材料每次更正生成新编号。沿用起草时的历史过滤，追踪上游失效的助手回复。
    entry = history_sources(project)
    discussion = history_sources(project, question, entry=entry)
    current = {s["id"]: s["text"] for s in visible_sources(project) + entry + discussion}
    parts = list(draft_fragments(question).values())
    current.update({f["id"]: f["text"] for f in parts})
    if not current.keys() >= set(draft["source_ids"]):
        return True
    evidence = draft["evidence"]
    if not evidence:
        return True
    # 涉及分工更正却未引用时，不能只凭早期资料静默确认。仅材料模式没有带入这些编号。
    cited = {e.get("source") for e in evidence}
    if any(
        f.get("corrected") and f["id"] in draft["source_ids"] and f["id"] not in cited
        for f in parts
    ):
        return True
    return any(
        not e.get("quote") or e["quote"] not in current.get(e.get("source"), "")
        for e in [*evidence, *question["evidence"]]
    )


class Records:
    def __init__(self, store, conn):
        self.store = store
        self.conn = conn
        self.p = store.tables["prep_project"]
        self.q = store.tables["prep_question"]
        self.turn = store.tables["prep_turn"]
        self.memory = store.tables["prep_memory"]
        self.answer = store.tables["prep_answer"]
        self.receipt = store.tables["prep_receipt"]
        self.fragments = MemoryStore(store, conn)

    async def _rows(self, query) -> list[dict]:
        return [dict(row) for row in (await self.conn.execute(query)).mappings()]

    async def recent(self) -> list[dict]:
        # 首页只读题目与进度、当前题的首段对照，不载入项目材料或整段讨论。
        p, q, a, t = self.p.c, self.q.c, self.answer.c, self.turn.c
        # 只向上追加，现存最后一个简历摘录就是条目的默认版本。临时选择不写回。
        part = sa.func.json_each(p.sources).table_valued("key", "value")
        latest = (
            sa.select(sa.func.json_extract(part.c.value, "$.resume_id"))
            .select_from(part)
            .where(sa.func.json_extract(part.c.value, "$.kind") == "resume_excerpt")
            .order_by(part.c.key.desc())
            .limit(1)
            .correlate(self.p)
            .scalar_subquery()
        )
        stats = (
            sa.select(
                q.project_id,
                sa.func.count().label("count"),
                sa.func.sum(sa.case((sa.exists().where(t.question_id == q.id), 1), else_=0)).label(
                    "discussed"
                ),
                sa.func.sum(
                    sa.case((sa.exists().where(a.question_id == q.id, a.confirmed), 1), else_=0)
                ).label("organized"),
            )
            .group_by(q.project_id)
            .subquery()
        )
        last = (
            sa.select(sa.func.substr(t.text, 1, 150))
            .where(t.project_id == p.id, t.question_id.is_(p.current_id), t.role == "user")
            .order_by(t.ordinal.desc())
            .limit(1)
            .correlate(self.p)
            .scalar_subquery()
        )
        saved = (
            sa.select(sa.func.substr(a.text, 1, 150))
            .where(a.question_id == p.current_id, a.confirmed)
            .order_by(a.created_at.desc())
            .limit(1)
            .correlate(self.p)
            .scalar_subquery()
        )
        return await self._rows(
            sa.select(
                p.id,
                p.name,
                p.category,
                p.resume_id,
                sa.case((p.resume_id.is_not(None), latest)).label("latest_resume_id"),
                p.updated_at,
                p.revision,
                p.resume_label,
                p.current_id,
                q.text.label("title"),
                q.topic,
                *(
                    sa.func.coalesce(stats.c[k], 0).label(k)
                    for k in ("count", "discussed", "organized")
                ),
                last.label("last_turn"),
                saved.label("saved_answer"),
                sa.exists().where(a.question_id == p.current_id, ~a.confirmed).label("has_draft"),
            )
            .select_from(self.p)
            .outerjoin(self.q, q.id == p.current_id)
            .outerjoin(stats, stats.c.project_id == p.id)
            .order_by(p.updated_at.desc(), p.id)
        )

    async def directory(self, ids: list[str]) -> list[dict]:
        """本机查找只补齐指定条目的题名与关联时的资料名，详情另行核对版本。"""
        p, q = self.p.c, self.q.c
        index = {}
        questions = (
            sa.select(p.id, p.revision, q.id, q.text)
            .select_from(self.p.outerjoin(self.q, q.project_id == p.id))
            .where(p.id.in_(ids))
            .order_by(p.id, q.ordinal)
        )
        for key, revision, question, text in await self.conn.execute(questions):
            if key not in index:
                index[key] = dict(id=key, revision=revision, questions=[], materials=[])
            if question is not None:
                index[key]["questions"].append(dict(id=question, text=text))

        # 不把 sources 里的摘录、网址等载入应用，也不打开原文件或整段讨论。
        source = sa.func.json_each(p.sources).table_valued("key", "value")
        value = source.c.value
        materials = (
            sa.select(
                p.id,
                sa.func.json_extract(value, "$.id"),
                sa.func.coalesce(
                    sa.func.json_extract(value, "$.library_title"),
                    sa.func.json_extract(value, "$.resume_label"),
                ),
                sa.func.json_extract(value, "$.library_revision"),
            )
            .select_from(self.p.join(source, sa.true()))
            .where(
                p.id.in_(ids),
                sa.func.json_extract(value, "$.kind").in_(("reference", "resume_excerpt")),
            )
            .order_by(p.id, source.c.key.desc())
        )
        for key, ref, title, version in await self.conn.execute(materials):
            if version:
                title = f"{title} · 修订 {version}"
            index[key]["materials"].append(dict(id=ref, title=title))
        return [index[key] for key in dict.fromkeys(ids) if key in index]

    async def read(self, key: str, revision: int | None = None) -> dict:
        rows = await self._rows(sa.select(self.p).where(self.p.c.id == key))
        if not rows:
            raise WorkspaceMissing("找不到这个备面条目。")
        item = rows[0]
        if revision is not None and revision != item["revision"]:
            raise WorkspaceConflict("条目已更新，请重开核对。")
        item["interview"] = []
        questions = await self._rows(
            sa.select(self.q).where(self.q.c.project_id == key).order_by(self.q.c.ordinal)
        )
        index = {}
        for q in questions:
            index[q["id"]] = q
            q.update(turns=[], memories=[], answers=[], draft=None)
        for t in await self._rows(
            sa.select(self.turn).where(self.turn.c.project_id == key).order_by(self.turn.c.ordinal)
        ):
            if t["question_id"] is None:
                item["interview"].append(t)
            else:
                index[t["question_id"]]["turns"].append(t)
        if questions:
            ids = sa.select(self.q.c.id).where(self.q.c.project_id == key)
            for m in await self._rows(
                sa.select(self.memory)
                .where(self.memory.c.question_id.in_(ids))
                .order_by(self.memory.c.updated_at.desc())
            ):
                index[m["question_id"]]["memories"].append(m)
            # 手改版只指向被替换的本题回答。按时间由早到晚回溯起草出处，
            # 不复制旧引文到新正文的 evidence，也不推断旧库中未记录的关系。
            origins = {}
            for answer in await self._rows(
                sa.select(self.answer)
                .where(self.answer.c.question_id.in_(ids))
                .order_by(self.answer.c.created_at)
            ):
                question = index[answer["question_id"]]
                if answer["confirmed"]:
                    refs = answer.pop("source_ids", None) or []
                    quotes = answer["evidence"]
                    if len(refs) == 1 and refs[0].startswith("answer:"):
                        quotes = origins.get((question["id"], refs[0]), [])
                        answer.update(edited=True, draft_evidence=quotes)
                    origins[question["id"], "answer:" + answer["id"]] = quotes
                    question["answers"].append(answer)
                else:
                    question["draft"] = answer
        item["questions"] = questions
        await mark_unavailable(self.store, self.conn, item["sources"])
        await self.fragments.decorate(item)
        _mark_unavailable_inputs(item)
        refresh(item, history_sources, draft_fragments)
        for question in questions:
            question["answers"].reverse()
            if draft := question["draft"]:
                draft["needs_review"] = needs_review(item, question, draft)
                draft.pop("source_ids", None)
        return item

    async def replay(self, operation: str, digest: str) -> dict | None:
        rows = await self._rows(sa.select(self.receipt).where(self.receipt.c.id == operation))
        if not rows:
            return None
        row = rows[0]
        if row["digest"] != digest or not row["finished"]:
            raise WorkspaceConflict(
                "这次请求已发起，结果可能尚未收到。请核对记录和用量，不会重发。"
            )
        return await self.read(row["project_id"])

    async def sequence(self, key: str) -> int:
        # 请求登记后即递增，回执丢失、结果没写入项目时也会使此前的发送预览过期。
        stmt = sa.select(sa.func.count()).where(self.receipt.c.project_id == key)
        return await self.conn.scalar(stmt)

    async def record(
        self, operation: str, key: str, digest: str, kind: str, *, finished=True, question_id=None
    ):
        await self.conn.execute(
            self.receipt.insert().values(
                id=operation,
                project_id=key,
                question_id=question_id,
                digest=digest,
                kind=kind,
                finished=finished,
                created_at=now(),
            )
        )

    async def create(self, materials, label: str | None, category: str = "项目") -> str:
        key = uid()
        stamp = now()
        sources = [
            source(k, text)
            for k in ("project", "supplement", "jd", "experience")
            if (text := getattr(materials, k))
        ]
        if not materials.project:
            sources.insert(0, source("topic", materials.name))
        await self.conn.execute(
            self.p.insert().values(
                id=key,
                name=materials.name,
                category=category,
                resume_id=materials.resume_id,
                resume_label=label,
                sources=sources,
                revision=1,
                created_at=stamp,
                updated_at=stamp,
            )
        )
        return key

    async def bump(self, project: dict, current: str | None) -> dict:
        await self.conn.execute(
            self.p.update()
            .where(self.p.c.id == project["id"])
            .values(
                revision=project["revision"] + 1,
                updated_at=now(),
                current_id=current,
                understanding=project.get("understanding"),
                sources=[
                    {k: v for k, v in s.items() if k != "unavailable"} for s in project["sources"]
                ],
            )
        )
        return await self.read(project["id"])

    async def add_question(self, project: dict, ordinal: int, fields: dict) -> str:
        key = uid()
        await self.conn.execute(
            self.q.insert().values(id=key, project_id=project["id"], ordinal=ordinal, **fields)
        )
        return key

    async def _custom(self, project: dict, text: str) -> str:
        return await self.add_question(
            project,
            len(project["questions"]),
            dict(
                topic="自选问题",
                text=text,
                kind="custom",
                depth=None,
                evidence=[],
                criteria="",
                reason="",
            ),
        )

    async def _memory(self, q: dict, command):
        text = command.text
        if command.op == "memory":
            if command.turn_id in q["blocked_turns"]:
                raise JobInputError("这条发言已按片段管理，请在本题记忆中核对。")
            turn = next(
                (t for t in q["turns"] if t["id"] == command.turn_id and t["role"] == "user"), None
            )
            if turn is None:
                raise JobInputError("只能从这道题里你自己说过的话保留经验。")
            if any(m["active"] and m["turn_id"] == turn["id"] for m in q["memories"]):
                raise JobInputError("这段话已有记录，可以直接更正。")
            stamp = now()
            await self.conn.execute(
                self.memory.insert().values(
                    id=uid(),
                    question_id=q["id"],
                    turn_id=turn["id"],
                    active=True,
                    text=required(text or turn["text"], 3000),
                    created_at=stamp,
                    updated_at=stamp,
                )
            )
            return
        selected = next((m for m in q["memories"] if m["id"] == command.memory_id), None)
        if not selected or not selected["active"]:
            raise JobInputError("这条经验不存在或已停用，请重新选择。")
        # 纠正时旧条目停用，保留当时采纳的实际版本和出处，不能用新文字改写原追问。
        await self.conn.execute(
            self.memory.update().where(self.memory.c.id == selected["id"]).values(active=False)
        )
        if command.op == "correct":
            stamp = now()
            await self.conn.execute(
                self.memory.insert().values(
                    id=uid(),
                    question_id=q["id"],
                    turn_id=selected["turn_id"],
                    active=True,
                    text=required(text, 3000),
                    created_at=stamp,
                    updated_at=stamp,
                )
            )

    async def edit(self, project: dict, cmd, verified_file=None) -> dict:
        op = cmd.op
        if cmd.new_kind is not None and (op != "fragment" or cmd.action != "correct"):
            raise JobInputError("只有本人更正一条记忆时可以变更分类。")
        if cmd.kind is not None and op != "supplement":
            raise JobInputError("编辑时不能更换材料类型。")
        if cmd.answer_id is not None and op != "revise_answer":
            raise JobInputError("回答版本只用于手动修改已确认的回答。")
        cursor = project["current_id"]
        if op in ("revise_fact", "dismiss", "restore_tip"):
            revise(project, cmd, history_sources, draft_fragments)
        elif op == "link":
            await attach(self.store, self.conn, project, cmd, verified_file)
        elif op in ("supplement", "amend", "remove"):
            sources = project["sources"]
            if op == "supplement":
                sources.append(source(cmd.kind or "supplement", required(cmd.text, 8000)))
            else:
                old = next(
                    (
                        s
                        for s in sources
                        if s["id"] == cmd.source_id
                        and (
                            s["kind"] in {"supplement", "jd", "experience"}
                            or (op == "remove" and s["kind"] in {"reference", "resume_excerpt"})
                        )
                    ),
                    None,
                )
                if old is None:
                    raise JobInputError("只能修改本条目追加的材料。")
                if op == "remove":
                    sources.remove(old)
                else:
                    sources[sources.index(old)] = source(old["kind"], required(cmd.text, 8000))
        elif op == "question":
            cursor = await self._custom(project, required(cmd.text, 500))
        elif op == "revise_answer":
            q = find_question(project, cmd.question_id)
            if not q["answers"] or q["answers"][0]["id"] != cmd.answer_id:
                raise WorkspaceConflict("这道题的当前回答已变化，请重新核对后再修改。")
            text = required(cmd.text, 8000)
            if text == q["answers"][0]["text"]:
                raise JobInputError("回答没有变化，无需保存。")
            await self.conn.execute(
                self.answer.insert().values(
                    id=uid(),
                    question_id=q["id"],
                    text=text,
                    evidence=[],
                    source_ids=["answer:" + cmd.answer_id],
                    created_at=now(),
                    confirmed=True,
                )
            )
        else:
            q = find_question(project, cmd.question_id)
            cursor = q["id"]
            if op == "withdraw":
                await self.fragments.withdraw(project, q["id"])
                cursor = project["current_id"]
            elif op == "fragment":
                if not cmd.memory_id or not cmd.action:
                    raise JobInputError("请选择本题的记忆和操作。")
                await self.fragments.manual(
                    project, q["id"], cmd.memory_id, cmd.action, cmd.text, new_kind=cmd.new_kind
                )
                cursor = project["current_id"]
            elif op in ("memory", "correct", "resolve"):
                await self._memory(q, cmd)
            elif op in ("confirm", "discard"):
                draft = q["draft"]
                if not draft:
                    raise JobInputError("这道题没有待核对的草稿。")
                where = self.answer.c.id == draft["id"]
                if op == "discard":
                    await self.conn.execute(self.answer.delete().where(where))
                else:
                    if draft["needs_review"] and cmd.reviewed_draft_id != draft["id"]:
                        raise WorkspaceConflict("起草依据已变化，请重新核对当前草稿后明确确认。")
                    await self.conn.execute(
                        self.answer.update()
                        .where(where)
                        .values(text=required(cmd.text, 8000), confirmed=True, created_at=now())
                    )
        return await self.bump(project, cursor)

    async def apply(self, project: dict, action, fields: dict, payload: dict) -> dict:
        mode = action.mode
        cursor = action.question_id
        if mode == "prep_chat" and "question" in fields:
            text = fields["question"]
            matches = [q["id"] for q in project["questions"] if q["text"] == text]
            if cursor not in matches:
                if len(matches) > 1:
                    raise WorkspaceConflict(
                        "有多道同名题，请在问题与回答中选定一道。本次未写入，可能已计费。"
                    )
                cursor = matches[0] if matches else await self._custom(project, text)
        if mode == "prep_checklist" or (mode == "prep_chat" and "questions" in fields):
            for ordinal, q in enumerate(fields["questions"], start=len(project["questions"])):
                await self.add_question(project, ordinal, q)
        elif mode == "prep_answer" or (mode == "prep_chat" and "draft" in fields):
            question = find_question(project, cursor)
            if question["draft"] or not question["turns"]:
                raise WorkspaceConflict("这道题还未讨论或已有草稿。请先核对本题记录和本次用量。")
            local = draft_fragments(question) if mode == "prep_answer" else {}
            evidence = [
                e | {"source": local[e["source"]]["id"]} if e["source"] in local else e
                for e in fields["evidence"]
            ]
            await self.conn.execute(
                self.answer.insert().values(
                    id=uid(),
                    question_id=cursor,
                    text=fields["draft"],
                    evidence=evidence,
                    source_ids=[
                        local[s["id"]]["id"] if s["id"] in local else s["id"]
                        for s in payload["sources"]
                    ],
                    created_at=now(),
                    confirmed=False,
                )
            )
        message_id = None
        if action.summarize:
            cursor = project["current_id"]
        elif mode in {"prep_chat", "prep_discuss", "prep_interview"}:
            ordinal = len(project["interview"]) + sum(len(q["turns"]) for q in project["questions"])
            inputs = [s["id"] for s in payload["sources"]]
            if payload.get("previous_answer"):
                # 回答只限本人选中的这一次；未再选择时不能经助手复述自动带回。
                inputs.append("answer:" + action.previous_answer_id)
            for role, text in (("user", action.message), ("assistant", fields["reply"])):
                if not text:
                    continue
                key = uid()
                await self.conn.execute(
                    self.turn.insert().values(
                        id=key,
                        project_id=project["id"],
                        question_id=cursor,
                        role=role,
                        text=text,
                        style=action.style or "",
                        created_at=now(),
                        ordinal=ordinal,
                        source_ids=inputs if role == "assistant" else [],
                        used_memory=fields.get("used_memory") if role == "assistant" else None,
                    )
                )
                if role == "user":
                    message_id = key
                    inputs.append(key)
                ordinal += 1
        changed = False
        if mode == "prep_chat" and "understanding" in fields:
            changed = replace_snapshot(project, fields["understanding"], payload, message_id)
        if action.summarize:
            result = await self.bump(project, cursor) if changed else project
            return result | {"summary_updated": changed}
        return await self.bump(project, cursor)
