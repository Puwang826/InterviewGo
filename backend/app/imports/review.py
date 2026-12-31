"""草稿行的核对规则。表格与对话提议通过相同的校验和匹配逻辑。"""

import json
from collections import defaultdict
from datetime import date
from hashlib import sha256

from app.job_links import split_job_link
from app.workspace import WorkspaceConflict
from app.workspace.store import job_view
from app.workspace.store import match_keys as keys

from .parser import ExcelError, _safe_url

FIELDS = ("company", "title", "status", "applied_on", "url")


def digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def facts(row: dict) -> dict:
    return {key: row[key] for key in FIELDS}


def edited(row: dict, changes: dict) -> dict:
    if not changes or changes.keys() - set(FIELDS):
        raise ExcelError("请选择要更正的公司、岗位、状态、日期或链接。")
    fields = facts(row) | changes
    url = fields["url"]
    if url is not None and (not isinstance(url, str) or not _safe_url(url)):
        raise ExcelError("请填写有效的 HTTP 或 HTTPS 链接，或留空。")
    if isinstance(fields["title"], str) and fields["title"]:
        fields["title"], fields["url"], error = split_job_link(fields["title"], url)
        if error:
            raise ExcelError(error)
    for key in ("company", "title"):
        text = fields[key]
        if not isinstance(text, str) or not text.isprintable() or len(text.strip()) > 120:
            raise ExcelError("公司和岗位名称不能含控制字符，最长 120 字。")
        fields[key] = text.strip()
    if not fields["company"]:
        raise ExcelError("请填写公司名称。")
    status = fields["status"]
    if status not in ("submitted", "planned", "unknown", "lead"):
        raise ExcelError("请明确选择已投、待投、未知或线索。")
    if bool(fields["title"]) == (status == "lead"):
        raise ExcelError("线索请留空岗位名称，其他记录请填写岗位名称。")
    day = fields["applied_on"]
    if day is not None:
        if status != "submitted":
            raise ExcelError("仅已投记录可以填写投递日期，请核对状态或清空日期。")
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
        except (ValueError, TypeError):
            raise ExcelError("请填写有效的 YYYY-MM-DD 日期或留空。") from None
    return {"fields": fields}


def _targets(row: dict) -> str:
    return digest([(c["id"], c["revision"]) for c in row.get("candidates", [])])


def decide(row: dict, action: str, target_id: str | None, target_revision: int | None) -> dict:
    if action == "link":
        candidate = next((c for c in row.get("candidates", []) if c["id"] == target_id), None)
        if (
            not candidate
            or type(target_revision) is not int
            or target_revision != candidate["revision"]
        ):
            raise WorkspaceConflict("所选候选已变化，请重新核对。")
        return {"decision": action, "target_id": target_id, "target_revision": target_revision}
    if target_id is not None or target_revision is not None:
        raise ExcelError("仅关联已有记录时可以指定候选。")
    if action == "new":
        if row["state"] != "duplicate" and row.get("decision") not in ("link", "new"):
            raise WorkspaceConflict("请对疑似重复的行确认是否另建。")
        return {"decision": action, "targets": _targets(row)}
    if action == "skip":
        return {"decision": action}
    if action == "reset":
        return {}
    raise ExcelError("请选择关联已有、另建、跳过或重新核对。")


def classify(
    rows: list[dict], reviews: dict, saved: dict, known: dict[str, dict], index: dict
) -> None:
    """按同一事务读出的记录分类。候选仅供核对，不能自行写入申请。"""
    pending = []
    peers = defaultdict(list)
    for row in rows:
        job_view(row)
        number = row["number"]
        review = reviews.get(number, {})
        decision = review.get("decision")
        if "fields" in review:
            row.update(original=facts(row), edited=True, reason=None, **job_view(review["fields"]))
        if decision:
            row.update(decision=decision, target_id=review.get("target_id"))
        if number in saved:
            row["state"] = "saved"
            current = known[saved[number]]
            if decision == "link":
                row.setdefault("original", facts(row))
                row.update(**facts(current), reason="已关联已有记录，保留本机现值，未新增投递。")
            elif facts(current) != facts(row):
                row.setdefault("original", facts(row))
                reason = (
                    f"当前岗位名称为「{current['title']}」，保留本机更正。"
                    if current["title"] != row["title"]
                    else "已在工作台修改，显示最新记录。"
                )
                row.update(**facts(current), reason=reason)
        elif decision == "skip":
            row.update(state="skipped", reason="已跳过，可以重新核对。")
        elif row["status"] == "issue":
            row["state"] = "issue"
        else:
            matches = keys(row)
            for key in matches:
                peers[key].append(number)
            pending.append((row, matches, review))

    for row, matches, review in pending:
        ids = {id_ for key in matches for id_ in index.get(key, ())}
        if ids:
            row["candidates"] = [known[id_] for id_ in sorted(ids)]
        peer = next(
            (n for key in sorted(matches) for n in peers[key][:2] if n != row["number"]), None
        )
        if review.get("decision") == "link":
            target = review["target_id"]
            if target in ids and known[target]["revision"] == review["target_revision"]:
                row.update(state="ready", reason="将关联已有记录，保留本机现值，不新增投递。")
            else:
                row.update(state="duplicate", reason="候选记录已变化，请重新核对。")
        elif review.get("decision") == "new":
            if review["targets"] == _targets(row):
                row.update(state="ready", reason="已确认为另一条记录，保存时另建。")
            else:
                row.update(state="duplicate", reason="候选记录已变化，请重新确认是否另建。")
        elif ids:
            row.update(state="duplicate", reason="与本机已有名称、曾用名或链接相同，请核对。")
        elif peer is not None:
            row.update(
                state="duplicate",
                peer_number=peer,
                reason=f"与本表第 {peer} 行同名或链接相同，可先保存一条。",
            )
        else:
            row["state"] = "ready"
