"""回读 D5 合成数据的导出文件。传入文件路径，或由 Playwright 从标准输入传入。"""

import json
import sys
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook


def inspect(content: bytes) -> dict:
    book = load_workbook(BytesIO(content))
    try:
        rows = book.active.iter_rows()
        headers = [cell.value for cell in next(rows)]
        records = [
            {
                "values": [cell.value for cell in row],
                "titleLink": row[1].hyperlink.target if row[1].hyperlink else None,
                "urlLink": row[4].hyperlink.target if row[4].hyperlink else None,
            }
            for row in rows
        ]
        return {"sheets": book.sheetnames, "headers": headers, "records": records}
    finally:
        book.close()


if __name__ == "__main__":
    content = Path(sys.argv[1]).read_bytes() if len(sys.argv) == 2 else sys.stdin.buffer.read()
    json.dump(inspect(content), sys.stdout, default=str)
