"""在本机确定本轮选用的材料。项目关联关系始终只读。"""

import re
import unicodedata

from app.workspace import WorkspaceConflict
from app.workspace.store import JobInputError

from .references import visible_sources


class NeedsSelection(JobInputError):
    """本人限制了来源但无法唯一定位，预览不得签发可执行授权。"""


# 只对明确限制取材范围的措辞收紧授权，不用主题推断经历或处理业务意图。
_ONLY = re.compile(
    r"(?:(?:只|仅|单独)(?:想|需要|能|允许)?(?:参考|根据|依据|结合|使用|采用|阅读|基于|看|用|读|按|查)"
    r"|(?:只|仅)(?:限于?|以)|\bonly\s+(?:use|read|refer to)\b)"
    # 叙述自己的做法或指定答复长度，单凭“只用”不足以认定限制了取材。
    r"(?!\s*(?:了|过|[一二两三四五六七八九十百千万几半\d]+(?:个?字|句话?|段话|分钟|秒|行)))",
    re.I,
)
_PARTS = re.compile(r"[^\w\u4e00-\u9fff]+")
_POINTER = re.compile(r"(?:那|这|的那|的这)(?:一)?(?:份|篇|个|条|段|本)")
_VERSIONS = re.compile(r"(?:\.\w+)?\s*·\s*v\d+$", re.I)


def _norm(value):
    return unicodedata.normalize("NFKC", value).casefold().strip()


def _match(project, message, limited):
    """只认本机可见标题或唯一的明确标题片段，不用正文中的偶然同词定向。"""
    found = set()
    prompt = _norm(message)
    if limited:
        prompt = re.split(r"[,，。;；!?！？\n]", prompt[limited.end() :], maxsplit=1)[0]
    pieces = [
        part
        for word in _PARTS.split(prompt)
        for part in _POINTER.split(word)
        if len(part) >= 3 and part not in {"这份资料", "这份记录", "这份文档", "参考资料"}
    ]
    for item in project["sources"]:
        title = item.get("library_title")
        if item["kind"] == "project":
            title = project.get("resume_label")
        elif item["kind"] == "resume_excerpt":
            title = item["resume_label"]
        if not title:
            continue
        title = _VERSIONS.sub("", _norm(title))
        if (len(title) >= 2 and title in prompt) or (
            limited and any(word in title for word in pieces)
        ):
            found.add(item["id"])
    return found


def current_materials(project, sources, preferred=None):
    """同一条目的一次任务只采用一个简历选段。旧版仅保留在本机供核对。"""
    versions = {
        s["id"]: s.get("resume_version", 0)
        for s in project["sources"]
        if s["kind"] in ("project", "resume_excerpt")
    }
    if len(versions) <= 1:
        return sources
    selected = versions.keys() & (preferred or set())
    if len(selected) > 1:
        raise NeedsSelection("请选定本次使用的简历版本。")
    key = next(iter(selected)) if selected else max(versions, key=versions.get)
    return [
        {**s, "kind": "project"} if s["id"] == key else s
        for s in sources
        if s["id"] not in versions or s["id"] == key
    ]


def _core(sources, selected):
    # 更正、条目原件和本次明确点名的材料不裁剪。其他补充优先保留最近的整条。
    keys = selected | {s["id"] for s in sources if s["kind"] in ("correction", "project", "topic")}
    remaining = 12000 - sum(len(s["text"]) for s in sources if s["id"] in keys)
    for row in reversed(sources):
        if row["id"] in keys or row["kind"] == "reference":
            continue
        if len(row["text"]) <= remaining:
            keys.add(row["id"])
            remaining -= len(row["text"])
    return [s for s in sources if s["id"] in keys]


def selected_materials(project, action):
    sources = visible_sources(project)
    by_id = {s["id"]: s for s in sources}
    ids = action.source_ids
    if action.source_excerpt is not None and (
        not ids or len(ids) != 1 or action.include_context or not action.source_excerpt.strip()
    ):
        raise JobInputError("请从一份材料中选择连续原文。")
    if ids is not None:
        if len(ids) != len(set(ids)):
            raise JobInputError("本次参考有重复项，请重新选择。")
        if not by_id.keys() >= set(ids):
            if {s["id"] for s in project["sources"] if s.get("unavailable")} & set(ids):
                raise WorkspaceConflict("所选材料已变化，请重新核对。")
            raise JobInputError("只能使用本条目中有效且有文字的材料。")
        selected = [by_id[key] for key in ids]
        if action.source_excerpt is not None:
            if action.source_excerpt not in selected[0]["text"]:
                raise JobInputError("这段文字不在所选原文里，请重新摘录。")
            selected = [{**selected[0], "text": action.source_excerpt}]
        return current_materials(project, selected, ids), bool(action.include_context)

    limited = _ONLY.search(_norm(action.message))
    matches = _match(project, action.message, limited)
    added = action.added_reference_id
    if added is not None:
        if by_id.get(added, {}).get("kind") != "reference":
            raise NeedsSelection("请重新选择当前条目的有效资料。")
        if limited and matches != {added}:
            raise NeedsSelection("指定范围和刚才带上的资料不一致，请选择本次参考。")
    if limited or matches:
        if len(matches) != 1 or not by_id.keys() >= matches:
            raise NeedsSelection("请选择本次要参考的材料。")
        if limited:
            return current_materials(project, [by_id[next(iter(matches))]], matches), False
    picked = _core(current_materials(project, sources, matches), matches)
    # 追加不挤掉原本的条目材料，仅读关联记录本身，不能回到库里扩大到完整正文。
    if added is not None and all(row["id"] != added for row in picked):
        picked.append(by_id[added])
    return picked, action.include_context is not False
