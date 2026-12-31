"""工作台只读候选。查询实际业务关系，模型只见当前轮的标签和临时引用。"""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from itertools import batched
from typing import Literal
from unicodedata import category

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from app.workspace import Workspace
from app.workspace.store import job_view, name_key

type Scope = Literal["all", "lookup_resume", "resume_question", "yesterday"]


def _label(text: str) -> str:
    # 标题可能是粘贴的旧记录。含网址、疑似凭据、脚本或 SQL 的字段只留本机。
    clean = " ".join(text.split())
    if not clean or re.search(
        r"://|www\.|sk-[\w-]+|bearer\s|api[_ -]?key|[\w.-]+@[\w.-]+|[<>\x00-\x1f]"
        r"|\b(?:SELECT .* FROM|INSERT INTO|DELETE FROM|DROP TABLE|UPDATE .* SET)\b",
        clean,
        re.IGNORECASE,
    ):
        return "（仅本机可见）"
    return clean if len(clean) <= 100 else clean[:99] + "…"


def _date_label(day: date, today: date) -> str:
    prefix = "今天 " if day == today else "昨天 " if day == today - timedelta(days=1) else ""
    return prefix + day.isoformat()


def _applied(value: str | None) -> date | None:
    try:
        parsed = date.fromisoformat(value) if value else None
        return parsed if parsed and parsed.isoformat() == value else None
    except ValueError:
        # 旧数据的非日期值不能参与先后排序。
        return None


def _local_time(stamp: str) -> datetime | None:
    # 不假设没有时区的历史日期就是本地日期。
    try:
        at = datetime.fromisoformat(stamp)
        return at.astimezone() if at.tzinfo else None
    except (ValueError, OverflowError, OSError):
        return None


async def lookup_resume(
    store: Workspace, conn: AsyncConnection, today: date, *, dialog: bool = False
) -> list[dict]:
    """每次已投申请都保留。历史名称只参与定位，实际投递版由该申请决定。"""
    apps, progress, files = (
        store.tables[key] for key in ("application", "application_progress", "material_version")
    )
    a, p, f = apps.c, progress.c, files.c
    query = (
        store.job_query()
        .outerjoin(progress, p.application_id == a.id)
        .outerjoin(files, (f.id == p.resume_id) & (f.kind == "resume"))
        .add_columns(a.id.label("application_id"), p.resume_id, f.name, f.version)
        .where(a.submitted.is_(True))
        .order_by(a.applied_on.desc(), a.id)
    )
    # 与清单共用旧名称、旧表和明确关联过的网页别名。不可按岗位号折叠申请。
    known, index = await store.match_index(conn)
    names = defaultdict(set)
    for key, jobs in index.items():
        if key[0] == "name":
            for key_id in jobs:
                names[key_id].add(key[1:])

    rows = []
    for row in (await conn.execute(query)).mappings():
        job = job_view(dict(row))
        company, title = job["company"], job["title"]
        pair = (name_key(company), name_key(title))
        day = _applied(row["applied_on"])
        when = _date_label(day, today) if day else "日期未知"
        label = f"{_label(company)} · {_label(title)} · 已投 {when}"
        aliases = sorted(names[job["id"]] - {pair})
        if aliases:
            label += " · 曾用名 " + "、".join(f"{_label(c)} / {_label(t)}" for c, t in aliases)
        detail = " · ".join(
            part
            for part in (
                company,
                title,
                job["url"],
                known[job["id"]]["source"],
                f"申请 {job['application_id'][:8]}",
            )
            if part
        )
        resume = None
        if job["resume_id"] and job["version"] is not None:
            resume = dict(id=job["resume_id"], name=job["name"], version=job["version"])
        if dialog:
            detail = (
                f"投递版 · {resume['name']} · V{resume['version']}"
                if resume
                else "这次投递没有关联简历版本"
            )
        rows.append(
            dict(
                action="lookup_resume",
                label=label,
                detail=detail,
                identity=job["application_id"],
                binding=job["resume_id"],
                names=[pair, *aliases],
                result=dict(
                    revision=job["revision"],
                    job_id=job["id"],
                    applied_on=day.isoformat() if day else None,
                    resume=resume,
                ),
            )
        )
    return rows


async def resume_question(
    store: Workspace, conn: AsyncConnection, today: date, *, yesterday_only: bool = False
) -> list[dict]:
    """按本机日历日收齐实际发言，跨天、同题多轮只形成一个目标。"""
    projects, questions, turns = (
        store.tables[key] for key in ("prep_project", "prep_question", "prep_turn")
    )
    p, q, t = projects.c, questions.c, turns.c
    days = defaultdict(set)
    unknown = set()
    yesterday = today - timedelta(days=1)
    for project, question, stamp in await conn.execute(
        sa.select(t.project_id, t.question_id, t.created_at).where(t.question_id.is_not(None))
    ):
        # 工作区写入含时区的 UTC 时间。按每次发言当日的本地偏移转换。
        local = _local_time(stamp)
        if local is None:
            if not yesterday_only:
                unknown.add((project, question))
        elif not yesterday_only or local.date() == yesterday:
            days[project, question].add(local.date())
    query = (
        sa.select(p.id, p.name, p.revision, p.created_at, p.resume_label, q.id, q.ordinal, q.text)
        .select_from(projects.join(questions, q.project_id == p.id))
        .order_by(p.id, q.ordinal)
    )
    rows = []
    for project, name, revision, created, resume, question, ordinal, title in await conn.execute(
        query
    ):
        if yesterday_only and (project, question) not in days:
            continue
        dates = sorted(days[project, question], reverse=True)
        when = [_date_label(day, today) for day in dates]
        if (project, question) in unknown:
            when.append("日期未知")
        context = "讨论于 " + "、".join(when) if when else "尚无讨论"
        started = _local_time(created)
        short_title = _label(title)
        detail = " · ".join(
            part
            for part in (
                name,
                resume,
                f"项目创建于 {started:%Y-%m-%d %H:%M}" if started else None,
                f"项目 {project[:8]}",
                f"第 {ordinal + 1} 题 {title}",
            )
            if part
        )
        rows.append(
            dict(
                action="resume_question",
                label=f"{_label(name)} · {context} · {short_title}",
                title="".join(
                    c for c in name_key(short_title) if not c.isspace() and category(c) != "Cf"
                ),
                dates=when,
                detail=detail,
                result=dict(revision=revision, project_id=project, question_id=question),
            )
        )
    await _add_local_context(store, conn, rows, yesterday if yesterday_only else None)
    return rows


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= 64 else text[:39] + "…" + text[-24:]


def _user_turns(store, *, dialog=False):
    """v1 消歧和对话检索共用同一套可见原话规则。"""
    turns, fragments = store.tables["prep_turn"], store.tables["prep_fragment"]
    t, f = turns.c, fragments.c
    legacy, changes, hypotheses = (
        store.tables[key].c for key in ("prep_memory", "prep_fragment_change", "prep_hypothesis")
    )
    # 与 MemoryStore.snapshot 保持一致。带旧概括的整轮、变更证据和推测反馈不能回退为原话。
    # 先连接所有片段，再排除已失效的行。若在连接前过滤，会把已删完的整轮当成未提取。
    raw_allowed = sa.and_(
        t.style != "correction",
        t.id.not_in(
            sa.select(changes.evidence_turn_id).where(changes.evidence_turn_id.is_not(None))
        ),
        t.id.not_in(
            sa.select(hypotheses.feedback_turn_id).where(hypotheses.feedback_turn_id.is_not(None))
        ),
    )
    visible = sa.and_(
        t.id.not_in(sa.select(legacy.turn_id)),
        sa.or_(f.id.is_not(None), raw_allowed),
        ~sa.exists().where(changes.target_id == f.id),
    )
    query = (
        sa.select(
            t.project_id,
            t.question_id,
            t.style,
            # 片段失效后仍有讨论时间，但不得用整轮原文做检索、排序或展示。
            sa.case((visible, t.text)).label("text"),
            t.created_at,
            t.ordinal,
            f.id,
            f.start,
            f.end,
            f.revision,
            f.source_digest,
            f.kind,
        )
        .select_from(turns.outerjoin(fragments, f.turn_id == t.id))
        .where(t.role == "user")
        .order_by(t.ordinal.desc(), f.start)
    )
    if not dialog:
        query = query.where(t.question_id.is_not(None))
    else:
        # 手动更正和单独修改记忆不算讨论。混合轮的回复会把本轮本人发言追加在来源末尾。
        # 只看相邻序号会把稍后无输入的讲解误归给更正。
        reply = turns.alias().c
        answered = sa.exists().where(
            reply.project_id == t.project_id,
            reply.question_id.is_not_distinct_from(t.question_id),
            reply.ordinal == t.ordinal + 1,
            reply.role == "assistant",
            sa.func.json_extract(reply.source_ids, "$[#-1]") == t.id,
        )
        query = query.where(t.style != "correction", sa.or_(raw_allowed, answered))
    return query


def _visible_text(row) -> str:
    text = row.text or ""
    if row.id is None:
        return text
    if (
        row.revision != 1
        or not 0 <= row.start < row.end <= len(text)
        or row.source_digest != sha256(text.encode()).hexdigest()
        or (row.style == "try" and row.kind != "difficulty")
    ):
        return ""
    return text[row.start : row.end]


async def _add_local_context(store, conn, rows, day):
    """只给同日同题的候选补本机线索。与候选同一快照，点选、发送及返回时均重核。"""
    counts = Counter((r["title"], d) for r in rows for d in r["dates"] or [None])
    matches = {
        r["result"]["question_id"]: r
        for r in rows
        if any(counts[r["title"], d] > 1 for d in r["dates"] or [None])
    }
    if not matches:
        return
    query = _user_turns(store)
    t = store.tables["prep_turn"].c
    for ids in batched(matches, 500, strict=False):
        for row in await conn.execute(query.where(t.question_id.in_(ids))):
            item = matches[row.question_id]
            if item["result"]["project_id"] != row.project_id or "local_context" in item:
                continue
            at = _local_time(row.created_at)
            if at is None or (day and at.date() != day):
                continue
            if snippet := _short(_visible_text(row)):
                source = "本人试答" if row.style == "try" else "本人发言"
                item["local_context"] = f"{source} · {snippet}"

    # 无可用发言、或多条发言仍相同时，仅取当前项目原文，不带补充、面经和岗位材料。
    repeats = Counter((r["title"], r.get("local_context")) for r in matches.values())
    fallback = defaultdict(list)
    for r in matches.values():
        clue = r.get("local_context")
        if not clue or repeats[r["title"], clue] > 1:
            fallback[r["result"]["project_id"]].append(r)
    p = store.tables["prep_project"].c
    original = p.sources[0]
    for ids in batched(fallback, 500, strict=False):
        originals = sa.select(p.id, original["text"].as_string()).where(
            p.id.in_(ids), original["kind"].as_string() == "project"
        )
        for project, text in await conn.execute(originals):
            if isinstance(text, str) and (snippet := _short(text)):
                for r in fallback[project]:
                    r["local_context"] = f"项目原文 · {snippet}"


async def candidates(store: Workspace, conn: AsyncConnection, scope: Scope) -> list[dict]:
    today = date.today()
    rows = []
    if scope in ("all", "lookup_resume"):
        rows.extend(await lookup_resume(store, conn, today))
    if scope in ("all", "resume_question", "yesterday"):
        rows.extend(await resume_question(store, conn, today, yesterday_only=scope == "yesterday"))
    return rows


def _literal(value: str) -> str:
    return "".join(c for c in name_key(value) if not c.isspace() and category(c) != "Cf")


@dataclass
class _Discussion:
    """只保留日期、命中词和一段可核对的本机原话，不拼接不同发言。"""

    dates: set[date] = field(default_factory=set)
    unknown: bool = False
    hits: set[str] = field(default_factory=set)
    at: datetime | None = None
    ordinal: int = -1
    excerpt: str | None = None
    style: str | None = None

    def add(self, row, at: datetime | None, terms: set[str]) -> None:
        if at is None:
            self.unknown = True
            return
        self.dates.add(at.date())
        text = _visible_text(row)
        if terms:
            value = _literal(text)
            found = {term for term in terms if term in value}
            if not found:
                return
            self.hits.update(found)
        if self.at is not None and (at, row.ordinal) < (self.at, self.ordinal):
            return
        if (at, row.ordinal) != (self.at, self.ordinal):
            self.at, self.ordinal, self.style = at, row.ordinal, row.style or None
            self.excerpt = None
        if self.excerpt is None:
            self.excerpt = _short(text) or None


async def _dialog_questions(store, conn, today, target, terms, discussed, latest, entry_name):
    p, q, a = (store.tables[k].c for k in ("prep_project", "prep_question", "prep_answer"))
    # 条目对话以 (项目编号, NULL) 保存。即使条目下已有题，也可回到原条目对话。
    # 无本人发言的条目下方会被排除，不把创建、浏览或更新时间认作讨论。
    targets = await conn.execute(
        sa.select(
            p.id.label("project"),
            p.name,
            p.revision,
            q.id.label("question"),
            q.text,
            q.ordinal,
            q.topic,
            sa.exists().where(a.question_id == q.id, ~a.confirmed).label("draft"),
            sa.exists().where(a.question_id == q.id, a.confirmed).label("saved"),
        )
        .join_from(
            store.tables["prep_project"], store.tables["prep_question"], q.project_id == p.id
        )
        .union_all(
            sa.select(
                p.id, p.name, p.revision, sa.null(), sa.null(), sa.null(), sa.null(),
                sa.false(), sa.false(),
            )
        )
        .order_by("project", "ordinal")
    )
    records = {}
    for item in targets:
        name = _literal(item.name)
        if entry_name and entry_name not in name:
            continue
        titles = [name]
        if item.question is not None:
            titles.extend(map(_literal, (item.topic, item.text, f"第{item.ordinal + 1}题")))
        missing = {term for term in terms if not any(term in value for value in titles)}
        records[item.project, item.question] = (item, missing, _Discussion())
    for row in await conn.execute(_user_turns(store, dialog=True)):
        key = row.project_id, row.question_id
        at = _local_time(row.created_at)
        if key not in records or (target and (at is None or at.date() != target)):
            continue
        _, missing, history = records[key]
        history.add(row, at, missing)

    matches = []
    for item, missing, history in records.values():
        seen = bool(history.dates or history.unknown)
        entry = item.question is None
        if missing - history.hits or (not seen and (entry or target or discussed or latest)):
            continue
        when = [_date_label(day, today) for day in sorted(history.dates, reverse=True)]
        if history.unknown:
            when.append("日期未知")
        state = "discussed" if seen else "unstarted"
        if item.draft or item.saved:
            state = "draft" if item.draft else "saved"
        at = history.at
        progress = dict(
            project=item.name,
            question=item.text,
            at=at.isoformat() if at else None,
            excerpt=history.excerpt,
            style=history.style,
            state=state,
        )
        context = (
            f"讨论于 {_date_label(at.date(), today)} {at:%H:%M}"
            if at
            else ("讨论日期未知" if seen else "尚无讨论")
        )
        row = dict(
            action="resume_question",
            label=_label(item.name) if entry else f"{_label(item.name)} · {_label(item.text)}",
            title=_literal(item.name if entry else item.text),
            dates=when,
            detail=context if entry else f"第 {item.ordinal + 1} 题 · {context}",
            result=dict(
                project_id=item.project,
                question_id=item.question,
                revision=item.revision,
                progress=progress,
            ),
        )
        if history.excerpt:
            source = "本人试答" if history.style == "try" else "本人发言"
            row["local_context"] = f"{source} · {history.excerpt}"
        matches.append((at, history.unknown, row))
    matches.sort(key=lambda m: m[0] or datetime.min.replace(tzinfo=UTC), reverse=True)
    if latest and matches and (last := matches[0][0]):
        # 同日同名的另一题仍需本人核对。日期未知也不能据此排除。
        titles = {row["title"] for at, _, row in matches if at == last}
        day = _date_label(last.date(), today)
        return [
            row
            for _, unknown, row in matches
            if unknown or (row["title"] in titles and day in row["dates"])
        ]
    return [row for _, _, row in matches]


async def dialog_rows(
    store: Workspace,
    conn: AsyncConnection,
    *,
    action: str,
    day: str = "any",
    terms: tuple[str, ...] = (),
    latest: bool = False,
    entry_name: str | None = None,
) -> list[dict]:
    """依据已核对的结构化条件在当前工作区检索，不读自然语言指令或推断意图。"""
    today = date.today()
    target = None
    if day in {"yesterday", "today"}:
        target = today - timedelta(days=1) if day == "yesterday" else today
    elif day not in {"any", "discussed"}:
        target = _applied(day)
        if target is None:
            raise ValueError("请核对查询日期。")
    words = {_literal(term) for term in terms}
    if "" in words:
        raise ValueError("请核对查询条件。")
    if action == "resume_question":
        return await _dialog_questions(
            store, conn, today, target, words, day == "discussed", latest, _literal(entry_name or "")
        )
    if action != "lookup_resume" or day == "discussed" or entry_name:
        raise ValueError("请核对查询范围。")

    # 一个历史名称对应当时确有的公司和岗位组合，不混拼不同版本。
    rows = []
    for row in await lookup_resume(store, conn, today, dialog=True):
        if target and row["result"]["applied_on"] != target.isoformat():
            continue
        names = (_literal(company + title) for company, title in row["names"])
        if words and not any(all(term in name for term in words) for name in names):
            continue
        rows.append(row)
    rows.sort(key=lambda row: row["result"]["applied_on"] or "", reverse=True)
    if latest and rows:
        last = rows[0]["result"]["applied_on"]
        return [row for row in rows if row["result"]["applied_on"] in (last, None)]
    return rows


def ambiguous_targets(rows: dict[str, dict], refs: tuple[str, ...]) -> tuple[str, ...]:
    """避免模型漏报同题同日的另一场讨论，或择一猜测先后不明的投递。"""
    if not refs:
        return refs
    selected = [rows[ref] for ref in refs]
    if selected[0]["action"] == "resume_question":
        by_title = defaultdict(set)
        provided = set(refs)
        for row in selected:
            by_title[row["title"]].update(row["dates"])
        return tuple(
            ref
            for ref, row in rows.items()
            if ref in provided
            or (
                row["action"] == "resume_question"
                and not by_title.get(row["title"], set()).isdisjoint(row["dates"])
            )
        )
    names = defaultdict(set)
    for row in selected:
        for pair in row["names"]:
            names[pair].add(row["result"]["applied_on"])
    possible = set(refs)
    for ref, row in rows.items():
        if row["action"] != "lookup_resume":
            continue
        when = row["result"]["applied_on"]
        for pair in row["names"]:
            dates = names.get(pair)
            if dates and (when is None or None in dates or when in dates):
                possible.add(ref)
                break
    return tuple(ref for ref in rows if ref in possible)
