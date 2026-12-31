"""将一份正式岗位快照按传入顺序写成可再次导入的 Excel 工作簿。"""

from datetime import date
from io import BytesIO
from math import ceil
from unicodedata import east_asian_width, normalize
from zipfile import ZipFile

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.worksheet import Worksheet

from app.imports import parser
from app.imports.parser import MAX_ROWS, ExcelError
from app.job_links import safe_url

JOB_SHEET = "投递记录"
JOBS_PER_SHEET = MAX_ROWS - 1  # 每张表都保留第一行表头。
_HEADERS = ("公司名称", "岗位名称", "投递状态", "投递日期", "岗位链接")
_WIDTHS = (26, 40, 16, 18, 54)


def _font(color: str, *, bold: bool = False, link: bool = False) -> Font:
    return Font(
        name="Microsoft YaHei",
        size=10,
        color=color,
        bold=bold,
        underline="single" if link else None,
    )


_HEADER_FILL = PatternFill("solid", fgColor="0B6555")
_HEADER_FONT = _font("FFFFFF", bold=True)
_STRIPES = (PatternFill("solid", fgColor="FFFFFF"), PatternFill("solid", fgColor="F2F8F6"))
_COMPANY = _font("183E35", bold=True)
_TEXT = _font("29473F")
_LINK = _font("006D60", link=True)
_LEFT = Alignment(horizontal="left", vertical="center", indent=1)
_WRAP = Alignment(horizontal="left", vertical="center", indent=1, wrap_text=True)
_CENTER = Alignment(horizontal="center", vertical="center")
_STATUSES = {
    "submitted": ("已投", _font("076851", bold=True), PatternFill("solid", fgColor="D7F3E6")),
    "planned": ("待投", _font("89500F", bold=True), PatternFill("solid", fgColor="FFF0D2")),
    "unknown": ("进度未知", _font("485A69"), PatternFill("solid", fgColor="E9EEF3")),
}


def _header(sheet: Worksheet) -> None:
    sheet.freeze_panes = "A2"
    sheet.sheet_view.showGridLines = False
    sheet.sheet_properties.tabColor = "0B6555"
    sheet.row_dimensions[1].height = 32
    for col, (label, width) in enumerate(zip(_HEADERS, _WIDTHS, strict=True), 1):
        cell = sheet.cell(1, col, label)
        sheet.column_dimensions[cell.column_letter].width = width
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = _CENTER if col in (3, 4) else _LEFT


def _lines(text: str, width: int) -> int:
    # Excel 列宽约按半角字符计，给中文换行和左右缩进留出空间。
    units = sum(2 if east_asian_width(c) in ("W", "F") else 1 for c in text)
    return ceil(units / (width - 5))


def _write_job(sheet: Worksheet, row: int, job: dict) -> None:
    position = f"「{sheet.title}」第 {row} 行"
    company, title, url = job["company"], job["title"], job["url"]
    if any(not s or not s.isprintable() or len(s) > 120 for s in (company, title)):
        raise ExcelError(f"{position}的公司或岗位名称无效，请修改后再导出。")
    if url is not None and not safe_url(url):
        raise ExcelError(f"{position}的岗位链接无效，请修改后再导出。")
    if job["status"] not in _STATUSES:
        raise ExcelError(f"{position}的投递状态无效，请修改后再导出。")
    status, status_font, status_fill = _STATUSES[job["status"]]
    try:
        day = date.fromisoformat(job["applied_on"]) if job["applied_on"] else None
    except (TypeError, ValueError):
        raise ExcelError(f"{position}的投递日期无效，请修改后再导出。") from None

    lines = max(_lines(company, _WIDTHS[0]), _lines(title, _WIDTHS[1]))
    sheet.row_dimensions[row].height = 10 + 17 * lines
    stripe = _STRIPES[row % 2]
    for col, (value, font, alignment) in enumerate(
        (
            (company, _COMPANY, _WRAP),
            (title, _LINK if url else _TEXT, _WRAP),
            (status, status_font, _CENTER),
            (day, _TEXT, _CENTER),
            (url, _LINK, _LEFT),
        ),
        1,
    ):
        cell = sheet.cell(row, col, value)
        if isinstance(value, str):
            # openpyxl 会把 = 开头和 #N/A 等字符串自动解释为公式或错误值。
            cell.data_type = "s"
        cell.font = font
        cell.fill = status_fill if col == 3 else stripe
        cell.alignment = alignment
        if col == 4:
            cell.number_format = "yyyy-mm-dd"
        if url and col in (2, 5):
            cell.hyperlink = url


def build_workbook(jobs: list[dict]) -> bytes:
    if not jobs:
        raise ExcelError("还没有可导出的投递记录。")

    workbook = Workbook(iso_dates=True)
    workbook.properties.creator = "InterviewGo"
    workbook.remove(workbook.active)
    for index, start in enumerate(range(0, len(jobs), JOBS_PER_SHEET), 1):
        sheet = workbook.create_sheet(JOB_SHEET if index == 1 else f"{JOB_SHEET} {index}")
        _header(sheet)
        page = jobs[start : start + JOBS_PER_SHEET]
        for row, job in enumerate(page, 2):
            _write_job(sheet, row, job)
        sheet.auto_filter.ref = f"A1:E{len(page) + 1}"
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _exceeds_import_limit(content: bytes, count: int) -> bool:
    # 工作簿只包含固定的五列和每行最多两个单格链接，无需再次解压解析全部 XML。
    sheets = ceil(count / JOBS_PER_SHEET)
    if sheets > parser.MAX_SHEETS or (count + sheets) * len(_HEADERS) > parser.MAX_CELLS:
        return True
    with ZipFile(BytesIO(content)) as archive:
        return (
            len(content) > parser.MAX_BYTES
            or sum(part.file_size for part in archive.infolist()) > parser.MAX_EXPANDED
        )


def export_snapshot(jobs: list[dict], query: str, status: str) -> tuple[bytes, int, bool]:
    """按 JobList 的搜索与进度条件筛选整个快照，与当前页无关。"""
    words = normalize("NFKC", query).lower().split()
    if words or status != "all":

        def matches(job: dict) -> bool:
            if status != "all" and job["status"] != status:
                return False
            fields = normalize("NFKC", job["company"] + " " + job["title"]).lower()
            return all(word in fields for word in words)

        jobs = [job for job in jobs if matches(job)]
        if not jobs:
            raise ExcelError("当前筛选没有匹配的岗位，请刷新清单或调整筛选。")
    jobs.sort(key=lambda job: job["applied_on"] or "", reverse=True)
    content = build_workbook(jobs)
    return content, len(jobs), _exceeds_import_limit(content, len(jobs))
