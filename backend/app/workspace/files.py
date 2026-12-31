"""保存原件时只使用内部编号，上传名称只用于显示和版本分组。"""

import ntpath
import os
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

SIGNATURES = {
    ".pdf": b"%PDF-",
    ".doc": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
    ".png": b"\x89PNG\r\n\x1a\n",
    ".jpg": b"\xff\xd8\xff",
    ".jpeg": b"\xff\xd8\xff",
}


def _is_office_document(content: bytes, suffix: str) -> bool:
    # 只查看目录，永不展开用户上传的压缩包。
    try:
        with ZipFile(BytesIO(content)) as archive:
            names = set(archive.namelist())
            if suffix == ".xmind":
                return bool(names.intersection({"content.json", "content.xml"}))
            document = "xl/workbook.xml" if suffix == ".xlsx" else "word/document.xml"
            return {"[Content_Types].xml", document}.issubset(names)
    except (BadZipFile, UnicodeError):
        return False


def validate_filename(name: str) -> None:
    if (
        not name
        or name != name.strip()
        or len(name) > 255
        or ntpath.basename(name) != name
        or ntpath.isreserved(name)
    ):
        raise ValueError("文件名无效，请检查后重新选择。")


def validate_original(kind: str, name: str, content: bytes) -> None:
    if kind not in {"resume", "material"}:
        raise ValueError("请选择简历或面试资料。")
    validate_filename(name)
    if not content:
        raise ValueError("不能保存空文件。")

    suffix = Path(name).suffix.lower()
    if suffix in SIGNATURES:
        valid = content.startswith(SIGNATURES[suffix])
    elif suffix == ".docx" or kind == "material" and suffix in {".xlsx", ".xmind"}:
        if suffix == ".xlsx" and len(content) > 10 * 1024 * 1024:
            raise ValueError("表格不能超过 10 MiB。")
        valid = _is_office_document(content, suffix)
    elif suffix in {".txt", ".md"}:
        # 不强制将本地文本转成 UTF-8。仅排除包含二进制控制字符的文件。
        valid = not any(c < 32 and c not in b"\t\r\n\f" for c in content)
    else:
        extra = "知识文档也支持 XLSX 和 XMind。" if kind == "material" else ""
        raise ValueError("支持 PDF、DOC、DOCX、Markdown、TXT、PNG 和 JPG 文件。" + extra)
    if not valid:
        raise ValueError("文件内容与扩展名不符，请检查原件。")


def store_original(path: Path, kind: str, name: str, content: bytes) -> None:
    validate_original(kind, name, content)
    write_original(path, content)


def write_original(path: Path, content: bytes) -> None:
    """调用方校验格式后，以内部编号独占创建原件。"""
    if path.parent.resolve() != path.parent:
        raise ValueError("资料目录无效。")
    with path.open("xb") as stream:
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        except OSError:
            stream.close()
            path.unlink(missing_ok=True)
            raise
