"""本人确认后，才把简历的连续原文或自定话题变成可持续准备的条目。"""

import re
from typing import Annotated
from uuid import UUID

import sqlalchemy as sa
from pydantic import Field

from app.api import Input, Name
from app.workspace import WorkspaceConflict
from app.workspace.store import JobInputError, name_key, now

from .records import Records, source
from .scope import Key, Revision, digest

Group = Annotated[Name, Field(max_length=40)]
Title = Annotated[Name, Field(max_length=100)]


class Category(Input):
    operation_id: UUID
    name: Group
    previous: Group | None = None


class Entry(Input):
    category: Group
    name: Title
    project: str = Field(default="", max_length=8000)
    reuse_id: Key | None = None
    reuse_revision: Revision | None = None


class Batch(Input):
    operation_id: UUID
    resume_id: Key | None = None
    items: list[Entry] = Field(min_length=1, max_length=60)


class Organize(Input):
    operation_id: UUID
    revision: Revision
    category: Group
    name: Title


# 只按原件的层次、列表、标题和段落切分，候选保留原文范围，不推断用户的行业或能力。
_MD = re.compile(r"^(#{1,6})\s+(.+)$")
_BULLET = re.compile(r"^(?:[•●▪·◆►]|[-*+]\s+|\d{1,2}[.、)]\s*)")
_MONTH = r"(?:19|20)\d{2}\s*[./年-]\s*\d{1,2}月?(?!\d)"
_DATE = re.compile(
    rf"(?<!\d){_MONTH}(?:\s*(?:[-–—~～至]|到)\s*(?:{_MONTH}|至今|今|现在|present|now))?", re.I
)
_SECTION = re.compile(
    r"(?:经历|经验|能力|技能|项目|作品|教育|背景|实习|实践|荣誉|证书|成果|资质|活动|培训|工作|研究|专长|skills|experience|projects|education)$",
    re.I,
)
_CONTACT = re.compile(
    r"[\w.+-]@[\w.-]|(?:^|\D)1\d{2}[ -]?\d{4}[ -]?\d{4}(?:\D|$)"
    r"|^(?:姓名|手机|电话|邮箱|微信|联系方式|求职意向|个人主页|email|tel)\s*[:：]",
    re.I,
)
# 识别网址只为切分可读标题，不解析、不请求地址。无协议域名要求有路径，避免把 Node.js 等当网址。
_LINK = re.compile(
    r"(?:https?://|www\.|(?<![a-z0-9@.-])(?:[a-z0-9-]+\.)+[a-z]{2,}/)"
    r"""[^\s|｜<>，。；、（）()\[\]【】"']+""",
    re.I,
)
_FIELD = re.compile(r"^[^。；，！？:：|｜]{1,18}[:：](?!//)")
_LINK_LABEL = re.compile(
    r"(?:^|[\s|｜（(])(?:项目地址|项目链接|代码地址|仓库地址|作品链接|链接|网址|源码|github|gitlab|url)\s*[:：]?\s*$",
    re.I,
)
_TRIM = " \t|｜·—–-~～:：()（）[]【】<>"


def _caption(raw):
    """只清理展示名。网址、日期及其前后空白仍留在原文切片里。"""
    clean, links = _LINK.subn(" ", raw)
    if links:
        clean = _LINK_LABEL.sub("", clean.strip(_TRIM))
    dates = list(_DATE.finditer(clean))
    dated = bool(dates) and (
        not clean[: dates[0].start()].strip(_TRIM) or not clean[dates[-1].end() :].strip(_TRIM)
    )
    if dated:
        clean = _DATE.sub(" ", clean)
    clean = clean.strip(_TRIM)
    if links:
        clean = _LINK_LABEL.sub("", clean).strip(_TRIM)
    return clean, bool(links or dated)


def _preamble(rows):
    # 只跳过开头有联系线索的短页眉，或正式分组之前单独一行的短姓名。
    # 没有分组的自由文本仍按原来方式逐段提供选择。
    for index, (_, _, line) in enumerate(rows[:6]):
        title = line.strip("#*【】 \t:：")
        if _SECTION.search(title) and len(title) <= 20 and not _CONTACT.search(line):
            return 1 if index == 1 and re.fullmatch(r"[\u3400-\u9fff·]{2,5}", rows[0][2]) else 0
        if _CONTACT.search(line):
            return index + 1
        if _LINK.search(line):
            if (
                not _caption(line)[0]
                and index + 1 < len(rows)
                and _SECTION.search(rows[index + 1][2].strip("【】:# ："))
            ):
                return index + 1
            break
        if _DATE.search(line) or _BULLET.match(line) or re.search(r"[。；，！？]", line):
            break
    return 0


def _short(value, size):
    return " ".join(value.strip("*# \t:：").split())[:size].strip()


def sections(text: str):
    """供本人逐项选择。保留连续原文；不生成不存在的简历摘要。"""
    rows = []
    pos = 0
    for raw in text.splitlines(keepends=True):
        if line := raw.strip():
            rows.append((pos, pos + len(raw), line))
        pos += len(raw)
    levels = [len(m[1]) for _, _, line in rows if (m := _MD.match(line))]
    header_level = min(levels) if levels else None
    if len(set(levels)) >= 3 and levels.count(header_level) == 1:
        header_level = sorted(set(levels))[1]
    category = "未分组"
    start = stop = None
    title = ""
    explicit = False
    seen = set()
    body = _preamble(rows)

    def flush():
        if start is not None:
            original = text[start:stop].strip()
            if title and original not in seen and 0 < len(original) <= 8000:
                seen.add(original)
                return dict(name=title, category=category, project=original)
        return None

    for i, (offset, end, line) in enumerate(rows):
        if i < body:
            continue
        md = _MD.match(line)
        bullet = _BULLET.match(line)
        raw = md[2] if md else line[bullet.end() :] if bullet else line
        label = _short(raw, 100)
        caption, metadata = _caption(raw)
        after = rows[i + 1][2] if i + 1 < len(rows) else ""
        has_gap = i > 0 and bool(text[rows[i - 1][1] : offset])
        standalone = (
            not md
            and not bullet
            and 1 < len(label) <= 20
            and not re.search(r"[。；，！？：:|]", label)
        )
        heading = (
            (md and len(md[1]) == header_level and (len(set(levels)) > 1 or _SECTION.search(label)))
            or (line.startswith("【") and line.endswith("】"))
            or (
                standalone
                and (
                    _SECTION.search(label)
                    or (not explicit and line.endswith((":", "：")) and after)
                )
            )
        )
        if md and len(md[1]) < header_level:
            continue
        if heading or _CONTACT.search(line):
            if candidate := flush():
                yield candidate
            start = stop = None
            explicit = False
            if heading:
                category = _short(label.strip("【】"), 40) or "未分组"
            continue
        if not label:
            continue
        # 转出的 PDF 有时把网址或起止日期单独放一行，不让它取代上一行的名称。
        if metadata and not caption:
            if start is not None:
                explicit = True
                stop = end
            continue
        next_caption, next_metadata = _caption(after)
        title_with_meta = (
            metadata and not re.search(r"[。；，！？]", caption) and not _FIELD.match(caption)
        )
        subheading = bool(
            md
            or title_with_meta
            or (
                standalone
                and (
                    _BULLET.match(after)
                    or _FIELD.match(after)
                    or (next_metadata and not next_caption)
                )
            )
        )
        boundary = (
            start is None
            or subheading
            or (has_gap and (not explicit or standalone))
            or (
                not explicit
                and (
                    bullet
                    or re.match(r"^[^:：\n]{1,24}[:：]", raw)
                    or (len(line) <= 24 and not re.search(r"[，。！？；]", line))
                )
            )
        )
        if boundary:
            if candidate := flush():
                yield candidate
            start, explicit = offset, subheading
            base = re.split(
                r"[:：|｜\t]", caption.replace("\t", " ") if metadata else raw, maxsplit=1
            )[0]
            title = _short(base, 100) or label
        stop = end
    if candidate := flush():
        yield candidate


class Catalog:
    def __init__(self, store, conn, sessions):
        self.repo = Records(store, conn)
        self.p = self.repo.p
        self.conn = conn
        self.groups = store.tables["prep_category"]
        self.operations = store.tables["prep_catalog_operation"]
        self.sessions = sessions

    async def categories(self):
        values = await self.conn.scalars(
            sa.select(self.groups.c.name).union(sa.select(self.p.c.category))
        )
        return sorted(values, key=name_key)

    async def group(self, label):
        current = await self.conn.scalar(
            sa.select(self.groups.c.name).where(self.groups.c.name_key == name_key(label))
        )
        if current:
            return current
        await self.conn.execute(self.groups.insert().values(name=label, name_key=name_key(label)))
        return label

    async def _replay(self, command, key=""):
        prior = (
            await self.conn.execute(
                self.operations.select().where(self.operations.c.id == str(command.operation_id))
            )
        ).first()
        payload = command.model_dump(mode="json")
        if isinstance(command, Batch):
            # 旧请求没有追加选项，保持原操作号的摘要不变（含原有的 resume_id=None）。
            for item in payload["items"]:
                if item["reuse_id"] is None and item["reuse_revision"] is None:
                    del item["reuse_id"], item["reuse_revision"]
        self.signature = digest(type(command).__name__, key, payload)
        if prior and prior.digest != self.signature:
            raise WorkspaceConflict("操作内容已变化，请重新核对。")
        return prior.targets if prior else None

    async def _record(self, command, targets):
        await self.conn.execute(
            self.operations.insert().values(
                id=str(command.operation_id), digest=self.signature, targets=targets
            )
        )

    async def category(self, command: Category):
        if await self._replay(command) is None:
            name = command.name
            target = name_key(name)
            if command.previous:
                old = command.previous
                if old not in await self.categories():
                    raise WorkspaceConflict("分组已改名，请刷新。")
                if target != name_key(old) and any(
                    name_key(c) == target for c in await self.categories()
                ):
                    raise WorkspaceConflict("已有同名分组，请换一个名字。")
                for key in await self.conn.scalars(
                    sa.select(self.p.c.id).where(self.p.c.category == old)
                ):
                    self.sessions.available(key)
                await self.conn.execute(self.groups.delete().where(self.groups.c.name == old))
                await self.conn.execute(
                    self.p.update()
                    .where(self.p.c.category == old)
                    .values(category=name, revision=self.p.c.revision + 1)
                )
            await self.group(name)
            await self._record(command, [])
        return {"categories": await self.categories()}

    async def _names(self):
        names = {}
        for key, category, name in await self.conn.execute(
            sa.select(self.p.c.id, self.p.c.category, self.p.c.name)
        ):
            names.setdefault((name_key(category), name_key(name)), []).append(key)
        return names

    async def _originals(self, resume_id):
        p = self.p.c
        scope = p.resume_id.is_(None)
        versions = {}
        if resume_id:
            f = self.repo.store.tables["material_version"].c
            series = sa.select(f.name_key).where(f.id == resume_id, f.kind == "resume")
            members = sa.select(f.id, f.version).where(
                f.kind == "resume", f.name_key == series.scalar_subquery()
            )
            versions = dict((await self.conn.execute(members)).all())
            scope = p.resume_id.in_(list(versions))

        # 只取本次选择版本的摘录，含后来追加到同一条目的版本。改名、移组不影响查重。
        s = sa.func.json_each(p.sources).table_valued("value")
        kind = sa.func.json_extract(s.c.value, "$.kind")
        original = (kind == "project") & (p.resume_id == resume_id)
        appended = kind == "resume_excerpt"
        match = original | (sa.func.json_extract(s.c.value, "$.resume_id") == resume_id)
        query = (
            sa.select(
                p.id,
                sa.case((match, sa.func.json_extract(s.c.value, "$.text"))),
                sa.func.json_extract(s.c.value, "$.resume_version"),
            )
            .select_from(self.p.join(s, sa.true()))
            .where(scope, original | appended if resume_id else original)
        )
        found = {}
        latest = {}
        for key, text, version in await self.conn.execute(query):
            if text:
                found.setdefault(text, []).append(key)
            if version:
                latest[key] = max(latest.get(key, 0), version)
        return found, versions, latest

    async def _append(self, entry, resume_id, label, versions):
        p = self.p.c
        key = entry.reuse_id
        self.sessions.available(key)
        query = sa.select(p.resume_id, p.sources).where(
            p.id == key, p.revision == entry.reuse_revision
        )
        row = (await self.conn.execute(query)).first()
        if not row:
            raise WorkspaceConflict("原条目已更新，请刷新备面目录后重新选择。")
        if row.resume_id not in versions:
            raise WorkspaceConflict("只能追加同一份简历的新版，请核对简历或另起名称。")
        version = versions[resume_id]
        if versions[row.resume_id] >= version or any(
            s["kind"] == "resume_excerpt" and s["resume_version"] >= version for s in row.sources
        ):
            raise WorkspaceConflict("条目已有这一版或更新版的摘录，请核对原条目。")
        excerpt = source("resume_excerpt", entry.project) | dict(
            resume_id=resume_id, resume_label=label, resume_version=version
        )
        # add 持有同一个写事务，原始条目和已有理解、讨论、个人稿都不改写。
        await self.conn.execute(
            self.p.update()
            .where(p.id == key)
            .values(sources=[*row.sources, excerpt], revision=p.revision + 1, updated_at=now())
        )

    async def candidates(self, key, text):
        found, _, latest = await self._originals(key)
        items = []
        # 旧版曾漏掉含网址的标题。仅就同一原件中能唯一定位的连续选段提示入口，
        # 不把短选段视作完整条目，也不改旧名、分组、内容或历史。
        previous = [(s, keys) for s, keys in found.items() if text.count(s) == 1]
        overlaps = {}
        for part in sections(text):
            matches = found.get(part["project"], [])
            if not matches:
                related = [k for s, keys in previous if s in part["project"] for k in keys]
                if related:
                    overlaps[len(items)] = list(dict.fromkeys(related))
            items.append(part | {"existing_id": matches[0] if len(matches) == 1 else None})
        return dict(text=text, items=items, latest_versions=latest, overlaps=overlaps)

    async def organize(self, key, command: Organize):
        if await self._replay(command, key) is None:
            self.sessions.available(key)
            old = await self.repo.read(key, command.revision)
            existing = (await self._names()).get(
                (name_key(command.category), name_key(command.name)), []
            )
            if any(target != key for target in existing):
                raise WorkspaceConflict("此分组已有同名条目，请换个名称。")
            category = await self.group(command.category)
            if (command.name, category) != (old["name"], old["category"]):
                values = dict(
                    name=command.name,
                    category=category,
                    revision=command.revision + 1,
                    updated_at=now(),
                )
                if old["name"] != command.name and any(
                    s["kind"] == "topic" for s in old["sources"]
                ):
                    values["sources"] = [
                        source("topic", command.name) if s["kind"] == "topic" else s
                        for s in old["sources"]
                    ]
                await self.conn.execute(self.p.update().where(self.p.c.id == key).values(**values))
            await self._record(command, [key])
        return await self.repo.read(key)

    async def add(self, command: Batch, original=None, label=None):
        prior = await self._replay(command)
        if prior is not None:
            return await self._result(prior, set())
        names = await self._names()
        sources, versions, _ = await self._originals(command.resume_id)
        created = set()
        targets = []
        for entry in command.items:
            if (entry.reuse_id is None) != (entry.reuse_revision is None) or (
                entry.reuse_id and not command.resume_id
            ):
                raise JobInputError("请选择要追加的简历版本和原条目。")
            if command.resume_id and (
                not entry.project or not original or entry.project not in original
            ):
                raise JobInputError("请选择该版简历中的连续原文。")
            pair = (name_key(entry.category), name_key(entry.name))
            same = names.get(pair, [])
            exact = sources.get(entry.project, []) if entry.project else []
            if command.resume_id and exact:
                if len(exact) != 1:
                    raise WorkspaceConflict("这段原文已有多个旧条目，请从已有记录选择。")
                target = exact[0]
                if entry.reuse_id and entry.reuse_id != target:
                    raise WorkspaceConflict("这段原文已关联其他条目，请重新核对。")
            elif entry.reuse_id:
                if same != [entry.reuse_id]:
                    raise WorkspaceConflict("原条目的分组或名称不匹配，请刷新后重新选择。")
                target = entry.reuse_id
                await self._append(entry, command.resume_id, label, versions)
                sources[entry.project] = [target]
            elif same:
                if len(same) != 1 or command.resume_id or (entry.project and same[0] not in exact):
                    raise WorkspaceConflict(
                        f"「{entry.category}」已有「{entry.name}」，请改名或打开原条目。"
                    )
                target = same[0]
            else:
                category = await self.group(entry.category)
                target = await self.repo.create(
                    EntryMaterials(entry, command.resume_id), label, category
                )
                names[pair] = [target]
                if entry.project:
                    sources.setdefault(entry.project, []).append(target)
                created.add(target)
            if target not in targets:
                targets.append(target)
        await self._record(command, targets)
        return await self._result(targets, created)

    async def _result(self, targets, created):
        rows = await self.conn.execute(
            sa.select(self.p.c.id, self.p.c.name, self.p.c.category).where(self.p.c.id.in_(targets))
        )
        by_key = {
            r.id: dict(id=r.id, name=r.name, category=r.category, created=r.id in created)
            for r in rows
        }
        return {"items": [by_key[key] for key in targets]}


class EntryMaterials:
    def __init__(self, entry, resume_id):
        self.resume_id = resume_id
        self.name = entry.name
        self.project = entry.project
        self.supplement = self.jd = self.experience = ""
