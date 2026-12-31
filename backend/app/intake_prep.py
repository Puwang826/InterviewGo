"""首次导入最终确认时，在同一写事务中建立可直接打开的备面入口。"""

import re
from collections import Counter
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa

from .prep.catalog import Batch, Catalog, Entry
from .prep.scope import Command
from .workspace.store import name_key

_EXPERIENCE = re.compile(
    r"项目|实习|工作|实践|活动|经历|经验|作品|研究|科研|竞赛|技能|能力|专长|"
    r"experience|internship|project|portfolio|skill|research",
    re.I,
)
_CONTACT = re.compile(r"[\w.+-]@[\w.-]|(?<!\d)1\d{10}(?!\d)|手机|电话[:：]|微信[:：]")
_TITLE = re.compile(r"^(?:(#{1,6})\s+|(?:[Qq]\s*)?\d{1,4}[.、)）:：]\s*)(.+)")
_GENERIC = re.compile(
    r"(?:新建|未命名|我的)?(?:题|题库|问题|文档|笔记|资料|记录|面试题|面经|学习笔记|"
    r"面试笔记|备面笔记|知识文档|文本文件|目录|readme|notes?|\d+)",
    re.I,
)
_MEDIA = re.compile(r"!\[|<img\b|(?:https?|data):|]\(", re.I)
_NOTES = "专题笔记"


def _reliable(item):
    category, name, text = item["category"], item["name"], item["project"]
    if not _EXPERIENCE.search(category) or re.search("教育|个人信息|学历", category):
        return False
    if _CONTACT.search(text) or len(name) > 70 or re.search(r"[。！？；!?]|!\[|<img\b", name):
        return False
    # 无正文的孤立标题、普通叙述句和零散项目符号留待手动选择。
    lines = text.splitlines()
    return any(
        not _MEDIA.search(line) and re.search(r"[a-zA-Z\u3400-\u9fff]{2,}", line)
        for line in lines[1:]
    ) or bool(re.search(r"[:：|｜](?!//)\s*\S{2,}", lines[0]))


def _note_topic(source):
    """一个原件最多一个专题。标题只供辨认，引用仍是可回查的一段连续原文。"""
    title = Path(source["filename"]).stem if "filename" in source else source["label"]
    title = " ".join(title.split())
    heads = []
    level = 7  # 有 Markdown 标题时，优先最外层；普通题号只作后备。
    fence = ""
    start = None
    position = end = 0
    for raw in source["text"].splitlines(keepends=True):
        left = position
        position += len(raw)
        line = raw.strip()
        if _MEDIA.search(line) or _CONTACT.search(line):
            continue
        # 段落间的空行也属于原文。跳过敏感行后 left 与 end 不再连续，摘录就此结束。
        if start is None and re.search(r"\w", line):
            start = left
        if start is not None and (left == end or start == left):
            end = min(position, start + 480)
        if fence:
            if line.startswith(fence):
                fence = ""
            continue
        if line.startswith(("```", "~~~")):
            fence = line[:3]
            continue
        if heading := _TITLE.match(line):
            depth = len(heading[1]) if heading[1] else 7
            value = re.sub(r"^(?:[Qq]\s*)?\d{1,4}[.、)）:：]\s*", "", heading[2])
            value = " ".join(value.strip("*# ").split())
            if value and not _GENERIC.fullmatch(value) and depth <= level:
                if depth < level:
                    level = depth
                    heads.clear()
                if len(heads) < 3 and value not in heads:
                    heads.append(value)
        if level == 1 and len(heads) >= 3:
            break
    if start is None:
        return None
    excerpt = source["text"][start:end].strip()
    if not excerpt:
        return None
    if not title or _GENERIC.fullmatch(title) or _MEDIA.search(title) or _CONTACT.search(title):
        if not heads:
            return None
        title = "、".join(h[:24] for h in heads[:2]) + ("等" if len(heads) > 2 else "")
    return title[:100], excerpt


async def prepare_entries(store, conn, sources):
    """仅接收本轮本人同意整理且已复核版本的 read_source 结果，不读取未选资料。"""
    # 只创建新条目，不走追加简历版本、覆盖旧条目或改名的路径。
    catalog = Catalog(store, conn, None)
    p = catalog.p.c
    known = {
        row.id: dict(id=row.id, name=row.name, category=row.category, created=False)
        for row in await conn.execute(sa.select(p.id, p.name, p.category))
    }
    names = {(name_key(v["category"]), name_key(v["name"])) for v in known.values()}
    chosen = {}
    for s in sources:
        if s["kind"] not in ("resume", "note") or not s.get("available") or not s.get("text"):
            continue
        # 同一简历系列只用本次所选的最新版本，不从库里另找更新版。
        key = s.get("series_id") or s["id"]
        if key not in chosen or s.get("version", 0) > chosen[key].get("version", 0):
            chosen[key] = s
    results = {}
    for s in chosen.values():
        if s["kind"] != "resume":
            continue
        key = s["id"].removeprefix("file:")
        local = await catalog.candidates(key, s["text"])
        rows = local["items"]
        if len(rows) > 60:
            continue
        pairs = [(name_key(r["category"]), name_key(r["name"])) for r in rows]
        counts = Counter(pairs)
        entries = []
        for i, row in enumerate(rows):
            if not _reliable(row):
                continue
            if existing := row["existing_id"]:
                results.setdefault(existing, known[existing])
            elif i not in local["overlaps"] and pairs[i] not in names and counts[pairs[i]] == 1:
                entries.append(Entry(**{k: row[k] for k in ("name", "category", "project")}))
                names.add(pairs[i])
        if entries:
            batch = Batch(operation_id=uuid4(), resume_id=key, items=entries)
            for item in (await catalog.add(batch, s["text"], s["label"]))["items"]:
                results[item["id"]] = item

    notes = [s for s in chosen.values() if s["kind"] == "note"]
    if notes:
        # 只按已确认的来源和版本重新打开，仅同名不合并，不往旧经历里补材料。
        refs = sa.func.json_each(p.sources).table_valued("value")
        origin = sa.func.json_extract(refs.c.value, "$.library_id")
        linked = await conn.execute(
            sa.select(
                p.id,
                origin,
                sa.func.json_extract(refs.c.value, "$.library_file"),
                sa.func.json_extract(refs.c.value, "$.library_revision"),
            )
            .select_from(catalog.p.join(refs, sa.true()))
            .where(p.category == _NOTES, origin.in_([s["id"].partition(":")[2] for s in notes]))
        )
        previous = {(key, bool(file), rev): pid for pid, key, file, rev in linked}
    for s in notes:
        prefix, _, key = s["id"].partition(":")
        is_file = prefix == "file"
        revision = 0 if is_file else int(s["revision"])
        if existing := previous.get((key, is_file, revision)):
            results[existing] = known[existing]
            continue
        if not (topic := _note_topic(s)):
            continue
        title, excerpt = topic
        pair = name_key(_NOTES), name_key(title)
        if pair in names:
            continue
        batch = Batch(operation_id=uuid4(), items=[Entry(category=_NOTES, name=title)])
        item = (await catalog.add(batch))["items"][0]
        project = await catalog.repo.read(item["id"])
        cmd = Command(
            operation_id=uuid4(),
            op="link",
            revision=project["revision"],
            library_id=key,
            library_file=is_file,
            library_revision=revision,
            text=excerpt,
        )
        await catalog.repo.edit(project, cmd, verified_file=key if is_file else None)
        names.add(pair)
        results[item["id"]] = item
    return list(results.values())
