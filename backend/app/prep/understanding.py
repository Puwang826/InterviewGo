"""条目理解只保存当前版本。来源是材料或原发言的编号，不复制整个对话。
每次显示和预览都重新核对引用，失效的旧理解不能用于生成下一份理解。
"""

from hashlib import sha256
from uuid import uuid4

from app.workspace.store import JobInputError, now

from .references import visible_sources


def _key(text):
    return sha256("".join(text.split()).casefold().encode()).hexdigest()


def _valid(item, texts):
    return bool(item["evidence"]) and all(
        ref["quote"] and ref["quote"] in texts.get(ref["source"], "") for ref in item["evidence"]
    )


def _sources(project, history, fragments):
    # 与聊天、草稿沿用同一套更正和失效判断。绝不拿助手回复证明用户做过什么。
    texts = {s["id"]: s["text"] for s in visible_sources(project)}
    for question in [None, *project["questions"]]:
        for s in history(project, question):
            if s["kind"] == "user":
                texts[s["id"]] = s["text"]
        if question:
            for s in fragments(question).values():
                texts[s["id"]] = s["text"]
    return texts


def refresh(project, history, fragments):
    snapshot = project.get("understanding")
    if not snapshot:
        return
    texts = _sources(project, history, fragments)
    for group in ("facts", "suggestions", "resolved"):
        snapshot[group] = [item for item in snapshot.get(group, []) if _valid(item, texts)]


def prior_for(project, sources):
    snapshot = project.get("understanding")
    if not snapshot:
        return {}
    texts = {s["id"]: s["text"] for s in sources}
    result = {
        group: [
            {
                key: item[key]
                for key in ("kind", "text", "evidence", "corrected", "reason", "next")
                if key in item
            }
            for item in snapshot[group]
            if _valid(item, texts)
        ]
        for group in ("facts", "suggestions")
    }
    # 本人可在有新建议后恢复旧题。超出两项的留在本机，模型只接收前两项。
    result["suggestions"] = result["suggestions"][:2]
    # 不为了已解决项额外取回任何来源。只在本次已有全部证据时，提示别重复追问。
    resolved = [
        {key: tip[key] for key in ("text", "reason", "next", "evidence")}
        for tip in snapshot.get("resolved", ())
        if _valid(tip, texts)
    ][:5]
    if resolved:
        result["resolved"] = resolved
    return {"understanding": result} if any(result.values()) else {}


def cited_ids(project):
    snapshot = project.get("understanding") or {}
    return {
        ref["source"]
        for group in ("facts", "suggestions")
        for item in (
            snapshot.get(group, ())[:2] if group == "suggestions" else snapshot.get(group, ())
        )
        for ref in item["evidence"]
    }


def _replaced(project, fact, texts):
    # 只在本机保存旧引文在原件中的位置。二次更正沿用这段关系，旧库无定位时不猜。
    if fact.get("corrected"):
        key = fact["evidence"][0]["source"]
        return next((s.get("replaces", []) for s in project["sources"] if s["id"] == key), [])
    spans = []
    for ref in fact["evidence"]:
        text = texts.get(ref["source"], "")
        quote = ref["quote"]
        start = text.find(quote)
        if start >= 0 and text.find(quote, start + 1) < 0:
            spans.append(
                dict(source=ref["source"], start=start, end=start + len(quote), kind=fact["kind"])
            )
    return spans


def _reuses_evidence(row, spans, originals):
    for ref in row["evidence"]:
        for span in spans:
            if ref["source"] != span["source"]:
                continue
            if row["kind"] != span["kind"] and not {row["kind"], span["kind"]} <= {
                "contribution",
                "team",
            }:
                continue
            text = originals.get(ref["source"], "")
            start = text.find(ref["quote"])
            if start >= 0 and start < span["end"] and start + len(ref["quote"]) > span["start"]:
                return True
    return False


def replace_snapshot(project, output, payload, message_id):
    """仅更新本次获准范围。未授权的其他题依据不会发出，也不会被静默抹掉。"""
    current = project.get("understanding") or {}
    state = {
        "updated_at": now(),
        "dismissed": current.get("dismissed", []),
        "resolved": current.get("resolved", []),
    }
    texts = {s["id"]: s["text"] for s in payload["sources"]}
    if message_id:
        texts[message_id] = payload["message"]
    corrections = {s["id"] for s in project["sources"] if s["kind"] == "correction"}
    spans = [
        part
        for s in project["sources"]
        if s["kind"] == "correction"
        for part in s.get("replaces", [])
    ]
    # 限定选段时 offsets 也始终针对不可变的整份原件，不向请求追加任何文字。
    originals = texts | {s["id"]: s["text"] for s in project["sources"]}
    answered = {_key(t["next"].rstrip("？? ")) for t in state["resolved"]}
    for group in ("facts", "suggestions"):
        offered = {s["text"] for s in payload.get("understanding", {}).get(group, [])}
        rows = []
        for item in output[group]:
            refs = [
                {**ref, "source": message_id if ref["source"] == "message" else ref["source"]}
                for ref in item["evidence"]
            ]
            row = {**item, "id": uuid4().hex[:16], "evidence": refs}
            if not _valid(row, texts):
                return False
            if _key(row["text"]) in state["dismissed"]:
                continue
            if group == "facts" and _reuses_evidence(row, spans, originals):
                continue
            # 只读一段时不把已解决的追问传出去，本机仍能拦住同一句换标题回来。
            question = row.get("next") or (row["text"] if row.get("kind") == "open" else "")
            if question and _key(question.rstrip("？? ")) in answered:
                continue
            rows.append(row)
        if output[group] and not rows:
            state[group] = current.get(group, [])
            continue
        for old in current.get(group, []):
            if old.get("corrected"):
                # 本人直接改过的文字不由助手改写。仍能在左栏再次更正或移除。
                pinned = {e["source"] for e in old["evidence"]} & corrections
                rows = [
                    r
                    for r in rows
                    if r["text"] != old["text"]
                    and not any(e["source"] in pinned for e in r["evidence"])
                ]
                rows.append(old)
            elif old["text"] not in offered or not _valid(old, texts):
                # 单独选材时即使原文重合，也不授权替换本地未提供的理解或出处。
                rows = [r for r in rows if r["text"] != old["text"]]
                rows.append(old)
        state[group] = rows
    project["understanding"] = state
    return True


def revise(project, cmd, history, fragments):
    state = project.get("understanding")
    if not state:
        raise JobInputError("没有可修改的条目理解。")
    if cmd.op == "restore_tip":
        tip = next((t for t in state.get("resolved", []) if t["id"] == cmd.insight_id), None)
        if not tip:
            raise JobInputError("这项建议的依据已变化，请重新查看。")
        state["resolved"].remove(tip)
        state["suggestions"].insert(0, tip)
        state["dismissed"] = [key for key in state.get("dismissed", []) if key != _key(tip["text"])]
        state["updated_at"] = now()
        return
    for group in ("facts", "suggestions"):
        item = next((row for row in state[group] if row["id"] == cmd.insight_id), None)
        if item:
            break
    if not item:
        raise JobInputError("该项已变化，请重新查看。")
    if cmd.op == "revise_fact" and (group != "facts" or not 2 <= len(cmd.text) <= 240):
        raise JobInputError("请用 2 至 240 字说明正确的情况。")
    old_ids = {e["source"] for e in item["evidence"]}
    previous = item["evidence"]
    if cmd.op == "revise_fact":
        replaced = _replaced(project, item, _sources(project, history, fragments))
    # 更正独立保留，原始简历、材料、讨论和个人稿不动。
    project["sources"] = [
        s
        for s in project["sources"]
        if s["kind"] != "correction" or s["id"] not in old_ids or not item.get("corrected")
    ]
    dismissed = set(state.get("dismissed", []))
    dismissed.add(_key(item["text"]))
    if cmd.op == "revise_fact":
        key = uuid4().hex[:16]
        project["sources"].append(
            {"id": key, "kind": "correction", "text": cmd.text, "replaces": replaced}
        )
        dismissed.discard(_key(cmd.text))
        item.update(
            text=cmd.text,
            kind=cmd.insight_kind or item["kind"],
            corrected=True,
            evidence=[{"source": key, "quote": cmd.text}],
        )
        for name in ("suggestions", "resolved"):
            state[name] = [
                tip
                for tip in state.get(name, [])
                if not any(
                    e["source"] == prior["source"]
                    and (e["quote"] in prior["quote"] or prior["quote"] in e["quote"])
                    for e in tip["evidence"]
                    for prior in previous
                )
            ]
    else:
        state[group].remove(item)
        if group == "suggestions":
            state.setdefault("resolved", []).insert(0, item)
    state["dismissed"] = sorted(dismissed)
    state["updated_at"] = now()
