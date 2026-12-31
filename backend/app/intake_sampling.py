"""首次了解时本地选段。只返回原文的字符区间，交给本人核对后再决定是否使用。"""

import re
from collections import Counter
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
from typing import NamedTuple

from app.workspace.store import JobInputError

# 含链接、图片或本机路径的行既不作锚点，也不允许扩展上下文时越过。
_PRIVATE = re.compile(
    r"!\[|<img\b|(?:file|https?|ftp)://|www\.|data:image/|\]\s*\(|^\[[^\]]{1,120}\]:"
    r"|[a-z]:[\\/]|\\\\|(?:^|[\s（(「\"':：=])(?:\.{0,2}|~)[\\/][^\s/]"
    r"|(?<![\w.-])(?:[\w.-]{1,80}[\\/])+[\w.-]{1,80}\.(?:png|jpe?g|gif|webp|svg|pdf|docx?|txt|md)\b",
    re.I,
)
_HEADING = re.compile(r"^(#{1,6})\s+(.+)")
_NUMBER = re.compile(r"^(?:[Qq]?\d{1,5}[.、:：)）\s]|第[\d一二三四五六七八九十百]+[章节题])")
_HARD = re.compile(
    r"没想|没能|没做|没写|没考虑|没讲|想不到|卡住|卡在|不会(?!被|再|发生|存在|改变|导致)"
    r"|不懂|不知道|不确定|不熟|搞不清|写不出|忘了|错因|误以为|原来以为|最初|第一遍|难点|踩坑"
    r"|struggled|mistake|couldn['’]t|didn['’]t know",
    re.I,
)
_CHANGE = re.compile(
    r"后来|改为|改成|更正|改正|纠正|重新看|其实是|正确写法|现在能|已经能|已解决|第二遍"
    r"|later|corrected|turns out|now I can",
    re.I,
)
_DETAIL = re.compile(r"我|当时|复盘|反思|面试官|追问|反馈|经验|负责|结果|改进|\bI\b|feedback", re.I)


def read_text(path: Path | bytes) -> str:
    """仅用于已核对的 MD/TXT 原件，保持与现有短文读取相同的字符坐标。"""
    try:
        raw = path if isinstance(path, bytes) else Path(path).read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("gb18030")
        text = text.strip().replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n")
        if not text or "\x00" in text or "\ufffd" in text:
            raise ValueError
        return text
    except (ValueError, OSError):
        raise JobInputError("无法读取这份文字材料，请核对原件或另存为 UTF-8。") from None


@dataclass
class _Part:
    start: int
    end: int
    lo: int
    hi: int
    reason: str

    def expand(self, size: int):
        """围绕已选片段补足前后文，不能跨过另一段原文或被排除的行。"""
        width = min(size, self.hi - self.lo)
        self.start = max(
            self.lo, min(self.hi - width, self.start - (width - (self.end - self.start)) // 2)
        )
        self.end = self.start + width


class _Anchor(NamedTuple):
    score: int
    offset: int
    line: int
    difficulty: bool
    correction: bool


def _anchors(text, terms):
    """按原文顺序分题，在代码块中只让注释参与选点。"""
    chapter = section = 0
    fence = ""
    grouped = {}
    blocked = []
    numbered = False
    for no, row in enumerate(re.finditer(r"(?m)^.*$", text), 1):
        line = row[0].strip()
        if not line:
            continue
        unsafe = _PRIVATE.search(line)
        if unsafe:
            blocked.append(row.span())
        marker = line[:3]
        if marker in ("~~~", "```") and (not fence or fence == marker):
            fence = "" if fence else marker
            continue
        if unsafe:
            continue
        if fence:
            comment = re.search(r"#|//|--\s|/\*|^\*", line)
            if not comment:
                continue
            line = line[comment.end() :].strip()
        else:
            heading = _HEADING.match(line)
            title = heading[2] if heading else line
            is_number = bool(_NUMBER.match(title)) and len(title) <= 90
            if heading and len(heading[1]) == 1 and not is_number:
                chapter = row.start()
            # 编号题内的「思路」「重做」等小标题仍属于同一道题。
            if is_number or (heading and (len(heading[1]) <= 2 or not numbered)):
                section = row.start()
                numbered = is_number
        if not line:
            continue
        start = row.start() + row[0].rfind(line)
        for pos in range(0, len(line), 200):
            if not numbered and start + pos - section > 700:
                section = start + pos
            value = line[pos : pos + 200]
            if not value.strip():
                continue
            hard, change = _HARD.search(value), _CHANGE.search(value)
            detail = _DETAIL.search(value)
            hit = terms and terms.search(value)
            found = hard or change or detail or hit
            focus = start + pos + (found.start() if found else len(value) - len(value.lstrip()))
            score = 8 * bool(hard) + 7 * bool(change) + 4 * bool(detail) + 3 * bool(hit)
            score += min(2, len(value) // 20)
            anchors = grouped.setdefault((chapter, section), [])
            anchors.append(
                _Anchor(score, focus, no, hard is not None, change is not None and not hard)
            )
            if hard and change and change.start() > hard.start():
                anchors.append(_Anchor(score, start + pos + change.start(), no, False, True))
    return grouped, blocked


def _choices(text, terms, reason):
    """同题卡点和后续修正一起推荐。无明显信号时跨章节选取普通段落。"""
    groups, blocked = _anchors(text, terms)
    if len(text) <= 3000:
        parts = []
        start = 0
        for end, skip in [*blocked, (len(text), len(text))]:
            if text[start:end].strip():
                parts.append(_Part(start, end, start, end, reason))
            start = skip
        return [parts] if parts else []
    ranked = []
    keys = list(groups)
    single_chapter = len({chapter for chapter, _ in keys}) == 1
    cursor = 0
    for index, (chapter, start) in enumerate(keys):
        end = keys[index + 1][1] if index + 1 < len(keys) else len(text)
        rows = groups[chapter, start]
        first = next((r for r in rows if r.difficulty), None)
        last = next((r for r in reversed(rows) if r.correction), None)
        pair = first and last and first.offset < last.offset
        best = max(rows, key=lambda r: r.score)
        picked = [first, last] if pair else [best]
        label = "卡点与后续修正" if pair else "经历与复盘" if best.score >= 4 else "主题选段"
        parts = []
        for _, pos, no, _, _ in picked:
            while cursor < len(blocked) and blocked[cursor][1] <= pos:
                cursor += 1
            lo = max(start, blocked[cursor - 1][1] if cursor else 0)
            hi = min(end, blocked[cursor][0] if cursor < len(blocked) else len(text))
            parts.append(_Part(pos, pos + 1, lo, hi, f"第 {no} 行 · {label}"))
        if len(parts) == 2 and parts[0].hi == parts[1].hi:
            left, right = parts
            if right.end - left.start <= 140:
                left.end = right.end
                parts = [left]
            else:
                left.hi = right.lo = (left.end + right.start) // 2
        for part in parts:
            part.expand(180)
        # 没有章节的长文也取到中后部，避免同分时只读开头。
        bucket = start * 10 // len(text) if single_chapter else chapter
        ranked.append(((30 if pair else 0) + best.score, bucket, parts))
    ranked.sort(key=lambda x: -x[0])
    seen = Counter()

    def priority(item):
        score, chapter, _ = item
        seen[chapter] += 1
        return (score < 30, seen[chapter], -score)

    return [parts for _, _, parts in sorted(ranked, key=priority)]


def recommend(items: list[dict], *, mode: str, max_chars: int, max_parts: int) -> list[dict]:
    """先形成同一份快速建议；深入时扩展已有原文并补选其他题目。"""
    if max_chars <= 0 or max_parts <= 0:
        return []
    jobs = []
    documents = []
    titles = []
    for item in items:
        text = item["text"]
        if not text.strip():
            continue
        if item["kind"] == "jobs":
            if not _PRIVATE.search(text):
                jobs.append((item["id"], [_Part(0, len(text), 0, len(text), "投递进展")]))
                titles.extend(re.findall(r"^岗位\s+(.+)$", text, re.M))
        else:
            documents.append(item)
    # 岗位词只提供弱信号，不能替代本人经历和复盘。
    words = dict.fromkeys(re.findall(r"[a-zA-Z]{2,}|[\u4e00-\u9fff]{2,12}", " ".join(titles)))
    terms = re.compile("|".join(list(words)[:48]), re.I) if words else None
    streams = []
    for doc in sorted(documents, key=lambda i: i["kind"] != "resume"):
        reason = "简历原文" if doc["kind"] == "resume" else "材料原文"
        choices = _choices(doc["text"], terms, reason)
        streams.append([(doc["id"], group) for group in choices])
    # 多份资料轮流取材，给正文留出空间。只有投递表时可继续选满。
    split = min(len(jobs), max(1, min(90, max_parts) // 2)) if streams else len(jobs)
    ordered = [*jobs[:split]]
    for bundle in zip_longest(*streams):
        ordered.extend(b for b in bundle if b)
    ordered.extend(jobs[split:])
    selected = []
    used = Counter()
    taken = set()

    def fill(chars, parts, limit):
        left = chars - sum(used.values())
        for index, (key, group) in enumerate(ordered):
            if index in taken or len(selected) + len(group) > parts:
                continue
            size = sum(p.end - p.start for p in group)
            if size > left or used[key] + size > limit:
                continue
            selected.extend((key, p) for p in group)
            used[key] += size
            left -= size
            taken.add(index)
            if left <= 0 or len(selected) == parts:
                break

    fill(min(12000, max_chars), min(90, max_parts), 3000)
    if mode == "deep":
        left = max_chars - sum(used.values())
        for key, part in selected:
            size = part.end - part.start
            part.expand(size + min(400, left, 9000 - used[key]))
            added = part.end - part.start - size
            left -= added
            used[key] += added
        fill(max_chars, max_parts, 9000)
    return [dict(id=k, start=p.start, end=p.end, reason=p.reason) for k, p in selected]
