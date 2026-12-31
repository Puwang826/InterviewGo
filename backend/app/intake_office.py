"""本机只读学习资料，不读取附件内容、链接目标或 Excel 公式。"""

import json
from io import BytesIO
from itertools import groupby
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from defusedxml.ElementTree import fromstring

from app.imports.parser import MAX_BYTES, MAX_COLS, _open

_XMIND_BYTES = 20 * 1024 * 1024
_MAX_CONTENT = 8 * 1024 * 1024


def _worksheet_lines(content):
    # 沿用投递表的压缩包、XML、工作表与单元格限制，不走岗位列识别。
    with _open(content) as sheets:
        for name, sheet in sheets.items():
            hidden = {
                col
                for d in sheet.column_dimensions.values()
                if d.hidden
                for col in range(d.min, min(d.max, MAX_COLS) + 1)
            }
            first = True
            # 按已存在的单元格走，避免 iter_rows 将稀疏表补成整个矩形。
            for row, cells in groupby(sorted(sheet._cells.items()), key=lambda item: item[0][0]):
                dim = sheet.row_dimensions.get(row)
                if dim and dim.hidden:
                    continue
                fields = []
                for (_, col), cell in cells:
                    if col in hidden or cell.data_type not in {"s", "n", "d", "inlineStr"}:
                        continue
                    value = cell.value
                    if value is None:
                        continue
                    # 空白单元格绑定超链接时，openpyxl 会把目标补成显示值。
                    if cell.hyperlink and value in (cell.hyperlink.target, cell.hyperlink.location):
                        continue
                    if text := str(value).strip():
                        fields.append(text)
                if fields:
                    if first:
                        yield "# " + name
                        first = False
                    yield f"第 {row} 行　" + " ｜ ".join(fields)


def _topics(topic, parents=()):
    if isinstance(topic, dict):
        title = topic.get("title") or ""
        plain = (topic.get("notes") or {}).get("plain") or {}
        note = plain if isinstance(plain, str) else plain.get("content", "")
        groups = topic.get("children") or {}
        children = [child for items in groups.values() for child in items]
    else:
        title = topic.findtext("{*}title", "")
        note = topic.findtext("{*}notes/{*}plain", "")
        children = topic.findall("{*}children/{*}topics/{*}topic")
    path = (*parents, title.strip()) if title.strip() else parents
    if path and (not children or note.strip()):
        yield " › ".join(path)
    if note.strip():
        yield note.strip()
    for child in children:
        yield from _topics(child, path)


def _xmind_lines(content):
    with ZipFile(BytesIO(content)) as archive:
        names = archive.namelist()
        name = "content.json" if "content.json" in names else "content.xml"
        if names.count(name) != 1:
            raise ValueError
        part = archive.getinfo(name)
        if (
            part.file_size > _MAX_CONTENT
            or part.flag_bits & 1
            or part.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
        ):
            raise ValueError
        with archive.open(part) as stream:
            data = stream.read(_MAX_CONTENT + 1)
        if len(data) > _MAX_CONTENT:
            raise ValueError
    if name == "content.json":
        sheets = ((s.get("title", ""), s["rootTopic"]) for s in json.loads(data))
    else:
        root = fromstring(data, forbid_dtd=True)
        sheets = (
            (s.findtext("{*}title", ""), s.find("{*}topic")) for s in root.findall("{*}sheet")
        )
    for title, topic in sheets:
        for index, line in enumerate(_topics(topic)):
            if index == 0 and title.strip():
                yield "# " + title.strip()
            yield line


def read_material(path: Path | bytes, name: str) -> str:
    """文件名用于判断格式，原件路径可能只有内部编号。"""
    from app.workspace.store import JobInputError

    suffix = Path(name).suffix.lower()
    try:
        if suffix not in {".xlsx", ".xmind"}:
            raise ValueError
        limit = MAX_BYTES if suffix == ".xlsx" else _XMIND_BYTES
        if (len(path) if isinstance(path, bytes) else path.stat().st_size) > limit:
            raise ValueError
        content = path if isinstance(path, bytes) else path.read_bytes()
        lines = _worksheet_lines(content) if suffix == ".xlsx" else _xmind_lines(content)
        result = []
        size = 0
        for line in lines:
            size += len(line) + 1
            if size > _MAX_CONTENT:
                raise ValueError
            result.append(line)
        text = "\n".join(result).replace("\r\n", "\n").replace("\r", "\n").strip()
        if not text or "\x00" in text or "\ufffd" in text:
            raise ValueError
        text.encode("utf-8")
        return text
    except Exception:
        # 归档或解析异常可能带有用户本机路径和原文。
        raise JobInputError("无法完整读取资料，请核对是否有可见正文，或另存为文字笔记。") from None
