"""仅向浏览器测试的标准输出流提供虚构工作簿。"""

import sys
from datetime import date
from io import BytesIO

from openpyxl import Workbook


def sample() -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "冬季实习"
    sheet.append(["公司", "岗位", "投递状态", "投递日期", "岗位链接"])
    sheet.append(
        ["岩屿智能", "Agent 开发实习生（https://jobs.example/agent）", "已投", date(2026, 12, 18)]
    )
    sheet.append(
        [
            "星帆云",
            '[平台研发实习生](https://jobs.example/cloud "查看招聘页")',
            "已投",
            date(2026, 12, 17),
        ]
    )
    sheet.append(["月栈科技", "推荐算法实习生", "已投", date(2026, 12, 16)])
    sheet["B4"].hyperlink = "https://jobs.example/ranking"
    sheet.append(
        ["宁桥数据", "AI 应用工程师 (https://jobs.example/ai)", "已投", date(2026, 12, 15)]
    )
    sheet.append(["青梧实验室", "智能体开发实习生（模型评测）", "已投", date(2026, 12, 11)])
    sheet.append(["岩屿智能", "后端研发实习生", "已投", None, "https://jobs.example/server"])
    sheet.append(["禾野云", "大模型推理优化实习生", "待投"])
    sheet.append(["叠帆网络", "AI Agent 工程师", "已投", None, "https://jobs.example/tools"])
    sheet.append(["笔川科技", "数据平台开发实习生"])
    sheet.append(["望衡智造", "多模态算法实习生", "待投", None, "https://jobs.example/vision"])
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


if __name__ == "__main__":
    sys.stdout.buffer.write(sample())
