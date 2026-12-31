"""本地只读解析 xlsx。保留链接目标，不计算公式、不请求网页、不写回原件。"""

import re
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime
from io import BytesIO
from typing import Literal
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from defusedxml.ElementTree import iterparse
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries
from openpyxl.utils.cell import coordinate_to_tuple

from app.job_links import safe_url as _safe_url
from app.job_links import split_job_link

MAX_BYTES = 10 * 1024 * 1024
MAX_EXPANDED = 64 * 1024 * 1024
MAX_ROWS, MAX_COLS, MAX_CELLS, MAX_SHEETS = 20_000, 128, 300_000, 30

_HEADERS = {
    "company": (
        "公司 公司名 公司名称 企业 企业名 企业名称 单位 单位名称 应聘公司 投递公司 目标公司 "
        "招聘公司 所属公司 用人单位 雇主 company companyname employer"
    ),
    "title": (
        "岗位 岗位名 岗位名称 职位 职位名 职位名称 岗位/职位 职务 投递岗位 投递职位 应聘岗位 "
        "应聘职位 目标岗位 申请岗位 申请职位 招聘岗位 jobtitle title position job role"
    ),
    "status": (
        "状态 进展 进度 阶段 当前进度 当前状态 当前进展 当前阶段 是否已投 是否投递 是否已投递 "
        "投递状态 投递进度 投递阶段 投递进展 申请进度 申请状态 网申状态 求职进度 "
        "status stage applicationstatus"
    ),
    "applied_on": (
        "投递日期 投递时间 投递日 网申日期 网申时间 申请日期 申请时间 已投日期 "
        "dateapplied appliedon applieddate applicationdate"
    ),
    "url": (
        "超链接 链接 网址 岗位链接 岗位地址 岗位网址 岗位url 职位链接 职位网址 招聘链接 "
        "网申链接 申请链接 投递链接 投递地址 jd链接 url link joburl joblink"
    ),
}
_LABELS = {label: field for field, labels in _HEADERS.items() for label in labels.split()}
_SUBMITTED = set(
    "已投 已投递 投递成功 已申请 已提交 网申成功 已网申 已提交申请 网申已提交 "
    "已投简历 已投递简历 submitted applied".split()
)
_PLANNED = {"待投", "待投递", "待申请", "待网申", "计划投递", "准备投递", "已收藏", "planned"}
_EMPTY = {"", "-", "--", "—", "/", "n/a", "待填写", "请填写", "待补充", "请选择"}
_QUANTITY = re.compile(
    r"(?:\d+(?:,\d{3})*|[零一二两三四五六七八九十百千万]+)"
    r"(?:个?(?:岗位|职位)|家(?:公司|企业)?|条(?:记录)?|份(?:申请|简历)?|次(?:投递)?|个|项|jobs?)?"
)
# 可带任意分组前缀的合计词。“统计”也可能是岗位名称的一部分，不匹配“数据统计”等。
_GROUP_TOTAL = r"(?:合计|总计|累计|小计|汇总|总数|累计投递|投递统计|subtotal)"
_SUMMARY = re.compile(
    rf"(?:(?P<label>{_GROUP_TOTAL}|统计|total)|.+{_GROUP_TOTAL})"
    rf":?(?:{_QUANTITY.pattern})?|(?:已投递?|待投递?|共计?):?{_QUANTITY.pattern}"
)
_HYPERLINK = re.compile(
    r'^\s*=\s*(?:_xlfn\.)?hyperlink\s*\(\s*"((?:[^"]|"")*)"'
    r'(?:\s*[,;]\s*"((?:[^"]|"")*)")?\s*\)\s*$',
    re.IGNORECASE,
)


class ExcelError(ValueError):
    """适合直接展示的工作簿或列映射错误。"""


def _check_archive(content: bytes) -> None:
    if len(content) > MAX_BYTES:
        raise ExcelError("投递表超过 10 MiB，请拆分后导入。")
    with ZipFile(BytesIO(content)) as archive:
        parts = archive.infolist()
        names = set(archive.namelist())
        if len(parts) > 1024 or sum(p.file_size for p in parts) > MAX_EXPANDED:
            raise ExcelError("工作簿解压后过大或内容过多，请拆分后导入。")
        if len(parts) != len(names) or "[Content_Types].xml" not in names:
            raise ExcelError("文件结构无效，请另存为 .xlsx 后重试。")
        cells = expanded_ranges = sheets = 0
        for part in parts:
            name = part.filename.lower()
            if part.flag_bits & 1 or part.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                raise ExcelError("不支持加密或特殊压缩格式，请另存为普通 .xlsx。")
            if name.endswith("vbaproject.bin"):
                raise ExcelError("请使用不含宏的 .xlsx 投递表。")
            if not name.endswith((".xml", ".rels")):
                continue
            # 预检在 openpyxl 创建单元格之前完成，合并区域和整段超链接也会扩展单元格。
            with archive.open(part) as stream:
                for _, node in iterparse(stream, forbid_dtd=True):
                    tag = node.tag.rsplit("}", 1)[-1]
                    if tag == "sheet":
                        sheets += 1
                        if sheets > MAX_SHEETS:
                            raise ExcelError("工作簿超过 30 张表，请只保留需要的工作表。")
                    elif tag == "row" and int(node.get("r", "0")) > MAX_ROWS:
                        raise ExcelError("工作表超过 20,000 行，请拆分后导入。")
                    elif tag == "c":
                        cells += 1
                        if node.get("r"):
                            row, col = coordinate_to_tuple(node.get("r"))
                            if col > MAX_COLS or row > MAX_ROWS:
                                raise ExcelError("工作表最多支持 20,000 行和 128 列，请先精简。")
                    elif tag in ("mergeCell", "hyperlink") and node.get("ref"):
                        left, top, right, bottom = range_boundaries(node.get("ref"))
                        if (
                            not all((left, top, right, bottom))
                            or right < left
                            or bottom < top
                            or right > MAX_COLS
                            or bottom > MAX_ROWS
                        ):
                            raise ExcelError("合并区域或链接超出 20,000 行或 128 列。")
                        expanded_ranges += (right - left + 1) * (bottom - top + 1)
                    if cells > MAX_CELLS or expanded_ranges > MAX_CELLS:
                        raise ExcelError("工作簿超过 300,000 个单元格，请精简后导入。")
                    node.clear()


@contextmanager
def _open(content: bytes, *, names_only: bool = False):
    try:
        _check_archive(content)
        # 预览需普通单元格以读取原生 hyperlink。只传入内存副本，不调用 save。
        book = load_workbook(
            BytesIO(content), read_only=names_only, data_only=False, keep_links=False
        )
        try:
            visible = {s.title: s for s in book.worksheets if s.sheet_state == "visible"}
            if not visible:
                raise ExcelError("没有可见工作表，请先在 Excel 中显示投递清单。")
            yield visible
        finally:
            book.close()
    except ExcelError:
        raise
    except Exception:
        raise ExcelError("无法读取工作簿，请检查文件是否为未加密、完整的 .xlsx。") from None


def scan(content: bytes) -> list[str]:
    with _open(content, names_only=True) as sheets:
        return list(sheets)


def _clean(value) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def _key(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).lower().split())


def _label_key(label: str) -> str:
    return re.sub(r"\([^()]*\)|[*:?]|^请(?:输入|填写|选择)", "", _key(label))


def _field(label: str) -> str | None:
    return _LABELS.get(_label_key(label))


def _columns(ws, header_row: int | None, mapping: dict | None, warnings: list[str]):
    width = ws.max_column
    if width > MAX_COLS or ws.max_row > MAX_ROWS:
        raise ExcelError("工作表最多支持 20,000 行和 128 列，请先精简。")
    if header_row is not None and (
        type(header_row) is not int or not 1 <= header_row <= ws.max_row
    ):
        raise ExcelError("请填写工作表范围内的表头行号，从 1 开始。")

    def labels(row: int):
        return {
            get_column_letter(col): _clean(ws.cell(row, col).value)[:120]
            for col in range(1, width + 1)
        }

    def score(row: int):
        found = {_field(label) for label in labels(row).values() if label}
        return len(found & {"company", "title"}), len(found - {None}), bool(found)

    if header_row is None:
        header_row = max(range(1, min(ws.max_row, 60) + 1), key=score)
    headers = labels(header_row)
    columns = [{"id": col, "label": label or f"第 {col} 列"} for col, label in headers.items()]
    selected = dict.fromkeys(_HEADERS)
    if mapping is not None:
        if not isinstance(mapping, dict) or mapping.keys() - _HEADERS.keys():
            raise ExcelError("列映射中含有不支持的字段。")
        used = set()
        for field, column in mapping.items():
            if column is None:
                continue
            if not isinstance(column, str) or column not in headers or column in used:
                raise ExcelError("请选择工作表中存在的列，同一列不能重复使用。")
            selected[field] = column
            used.add(column)
    else:
        for field in selected:
            matches = [col for col, label in headers.items() if _field(label) == field]
            if len(matches) == 1:
                selected[field] = matches[0]
            elif len(matches) > 1:
                warnings.append(f"第 {'、'.join(matches)} 列含义相近，请手动指定对应列。")
    if not selected["company"]:
        warnings.append("请核对表头行并指定公司列，再预览投递记录。")
    elif not selected["title"]:
        warnings.append("未指定岗位列。仅有公司名的记录会作为线索保留。")
    if not selected["status"]:
        warnings.append("未指定投递状态列，不能从颜色或日期推断已投。")
    return header_row, columns, selected


def _cell(cell, *, field: str) -> tuple[str, str | None, str | None]:
    """返回显示文字、链接与疑点。仅接受两个字符串常量组成的 HYPERLINK。"""
    value = cell.value
    target = None
    if cell.data_type == "f":
        formula = str(value)
        match = _HYPERLINK.fullmatch(formula)
        if not match:
            reason = "无法解析动态链接，请核对原表。" if "hyperlink" in formula.lower() else None
            return "", None, reason
        target, value = (v.replace('""', '"') if v else "" for v in match.groups())
    elif cell.data_type == "e":
        return "", None, "原表包含错误值，请核对。"
    elif cell.hyperlink:
        target = cell.hyperlink.target or ""
        if target and cell.hyperlink.location and "#" not in target:
            target += "#" + cell.hyperlink.location
    elif (
        field not in ("title", "url")
        and isinstance(value, str)
        and re.match(r"(?i)^\s*https?://", value)
    ):
        target = value.strip()
    text = _clean(value)
    if _key(text) in _EMPTY:
        text = ""
    if field in ("title", "url"):
        text, target, reason = split_job_link(text, target)
        if reason:
            return text, target, reason
        if field == "url" and text and not target:
            return "", None, "链接列没有可用网址，请核对原表。"
        return text, target, None
    if target is not None:
        if not _safe_url(target):
            return text, None, "链接不是有效的 HTTP/HTTPS 地址，请核对原表。"
        if re.match(r"(?i)^https?://", text):
            text = ""
    return text, target, None


def _applied_date(value) -> str | None:
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    match = re.fullmatch(r"(\d{4})[-./年](\d{1,2})[-./月](\d{1,2})日?", _clean(value))
    if match:
        try:
            return date(*map(int, match.groups())).isoformat()
        except ValueError:
            pass
    return None


def summary_action(
    company: str, title: str, url: str | None = None, applied_on: str | None = None
) -> Literal["skip", "review"] | None:
    """只排除能确认的汇总。整列填充的投递状态本身不能证明这一行是岗位。"""
    employer, role = _key(company), _key(title)
    left, right = _SUMMARY.fullmatch(employer), _SUMMARY.fullmatch(role)
    if not left and not right:
        # 未知分组名称搭配数量，也不能作为明确岗位批量保存。
        return "review" if _QUANTITY.fullmatch(role) else None
    count_only = (left and (not role or _QUANTITY.fullmatch(role))) or (
        right and (not employer or _QUANTITY.fullmatch(employer))
    )
    if count_only and not url and not applied_on:
        return "skip"
    # 正常公司与独立的岗位证据同时存在时，岗位列中的单独标签可以是实际职务。
    if (
        right
        and right["label"] == role
        and not left
        and not count_only
        and (url or _applied_date(applied_on))
    ):
        return None
    return "review"


def _read_row(ws, number: int, mapping: dict, binary_status: bool) -> dict | None:
    cells = {field: ws[f"{letter}{number}"] for field, letter in mapping.items() if letter}
    if not any(c.value is not None and c.data_type != "f" for c in cells.values()):
        return None
    values = dict.fromkeys(_HEADERS, "")
    links = {}
    issues = []
    for field, cell in cells.items():
        if field in ("status", "applied_on") and cell.data_type == "f":
            # 即使 HYPERLINK 的显示文字为“已投”，也不能据此认定投递结果。
            continue
        value, link, reason = _cell(cell, field=field)
        values[field] = value
        if link and field in ("url", "title", "company"):
            links[field] = link
        if reason:
            issues.append(reason)
    company, title, raw_status = values["company"], values["title"], values["status"]
    url = links.get("url") or links.get("title") or links.get("company")
    if not company and not title and not url and not issues:
        return None
    applied_on = _applied_date(cells["applied_on"].value) if values["applied_on"] else None
    summary = summary_action(company, title, url, applied_on or values["applied_on"])
    if summary == "skip" and not issues:
        return None
    if summary:
        issues.append("疑似汇总行，请核对公司、岗位和进度，或跳过此行。")
    if _field(company) == "company" and (not title or _field(title) == "title"):
        return None
    if not company:
        issues.append("缺少公司名称。")
    if max(len(company), len(title)) > 120:
        issues.append("公司或岗位名称超过 120 字，请检查列映射。")
    if links.get("url") and links.get("title") and links["url"] != links["title"]:
        issues.append("岗位和链接列的网址不一致，请核对。")

    reasons = []
    status = "unknown"
    key = _key(raw_status)
    if key in _SUBMITTED or (binary_status and key in {"是", "yes", "true"}):
        status = "submitted"
    elif key in _PLANNED:
        status = "planned"
    elif raw_status and key not in {"进度未知", "未知", "unknown"}:
        reasons.append("原状态无法确定是否已投，暂记为未知。")
    elif "status" in cells and cells["status"].data_type == "f":
        reasons.append("状态来自公式，不据此判断已投。")
    if not title:
        if raw_status or values["applied_on"]:
            issues.append("有进度或日期但缺少岗位名称。")
        else:
            status = "lead"
    if values["applied_on"] and not applied_on:
        reasons.append("投递日期无法确定，已留空。")
    if applied_on and status != "submitted":
        if status == "planned":
            issues.append("待投记录含投递日期，请核对。")
        else:
            reasons.append("仅有日期不能确定投递进度。")
        applied_on = None
    return {
        "number": number,
        "company": company[:120],
        "title": title[:120],
        "status": "issue" if issues else status,
        "applied_on": applied_on,
        "url": url,
        "raw_status": raw_status[:120],
        "reason": " ".join(dict.fromkeys(issues + reasons)) or None,
    }


def parse(
    content: bytes, sheet: str, header_row: int | None = None, mapping: dict | None = None
) -> dict:
    with _open(content) as sheets:
        if sheet not in sheets:
            raise ExcelError("请选择工作簿中的可见工作表。")
        ws = sheets[sheet]
        warnings = []
        first, columns, selected = _columns(ws, header_row, mapping, warnings)
        rows = []
        if selected["company"]:
            binary_status = any(
                c["id"] == selected["status"]
                and _label_key(c["label"]) in {"是否已投", "是否投递", "是否已投递"}
                for c in columns
            )
            for row_num in range(first + 1, ws.max_row + 1):
                if row := _read_row(ws, row_num, selected, binary_status):
                    rows.append(row)
            if not rows:
                warnings.append("表头下没有识别到有效记录，请核对工作表、表头行和列映射。")
        return {
            "sheet": sheet,
            "header_row": first,
            "columns": columns,
            "mapping": selected,
            "rows": rows,
            "skipped": max(0, ws.max_row - 1 - len(rows)),
            "warnings": warnings,
        }
