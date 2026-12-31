"""生成可重复用于界面联调的虚构投递表，不读取用户材料。"""

from datetime import date
from io import BytesIO
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill


def sample() -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "秋招"
    sheet.append(["累计投递", '=COUNTIF(C3:C10,"已投")', "演示数据", None, "链接均为虚构示例"])
    sheet.append(["公司名称", "应聘职位", "投递状态", "投递日期", "岗位链接"])
    sheet.append(["星舟", "后端开发", "已投", date(2026, 8, 12)])
    sheet["B3"].hyperlink = "https://jobs.example/1"
    sheet.append(["星舟", '=HYPERLINK("https://jobs.example/2","算法实习")', "已投"])
    sheet.append(["云松"])
    sheet.append([None, None, '=IF(A6="","","已投")'])
    sheet.append(["云峰", "测试开发", None, None, "https://jobs.example/3"])
    sheet.append(["林野", "数据工程师", "待投"])
    sheet.append([None, "产品实习", "已投"])
    sheet.append(["青原", "平台研发", "已投递", date(2026, 8, 18), "https://jobs.example/4"])
    for col, width in zip("ABCDE", (17, 23, 17, 19, 38), strict=True):
        sheet.column_dimensions[col].width = width
    for row in sheet:
        n = row[0].row
        sheet.row_dimensions[n].height = 31 if n <= 2 else 26
        for cell in row:
            bg = "0B6555" if n == 2 else "E1F2EC" if n == 1 else "F1F6F4" if n % 2 else "FFFFFF"
            link = cell.coordinate in {"B3", "B4", "E7", "E10"}
            cell.fill = PatternFill("solid", fgColor=bg)
            cell.font = Font(
                name="Microsoft YaHei",
                size=10,
                bold=n <= 2,
                color="FFFFFF" if n == 2 else "007568" if link else "22473D",
                underline="single" if link else None,
            )
            cell.alignment = Alignment(vertical="center", horizontal="left", indent=1)
    sheet.freeze_panes = "A3"
    sheet.sheet_view.showGridLines = False
    other = book.create_sheet("说明")
    other["A1"] = "请选择「秋招」表。共有三份已投、一个待投、一个进度未知、一个公司线索。"
    other["A2"] = "第 9 行缺少公司，应留待核对。第 6 行是公式模板，不应生成记录。"
    other.column_dimensions["A"].width = 110
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


if __name__ == "__main__":
    target = Path(__file__).resolve().parents[2] / "docs/development/assets/d2-sample.xlsx"
    target.write_bytes(sample())
