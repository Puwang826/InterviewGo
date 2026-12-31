"""仅在本机读取选定版本的可见简历正文，供用户核对发送范围。"""

import subprocess
import sys
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from defusedxml.ElementTree import fromstring

from app.workspace.store import JobInputError

MAX_TEXT = 16000
_WORD_XML_LIMIT = 4 * 1024 * 1024


def _docx(path: Path | BytesIO) -> str:
    """只读正文 XML。不展开压缩包、加载外部关系或读批注、页眉等附件。"""
    with ZipFile(path) as archive:
        parts = [p for p in archive.infolist() if p.filename == "word/document.xml"]
        (part,) = parts
        if (
            part.file_size > _WORD_XML_LIMIT
            or part.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
            or part.flag_bits & 1
        ):
            raise ValueError
        with archive.open(part) as stream:
            data = stream.read(_WORD_XML_LIMIT + 1)
        if len(data) > _WORD_XML_LIMIT:
            raise ValueError
    root = fromstring(data, forbid_dtd=True)
    namespace = root.tag.removesuffix("document")
    if namespace not in {
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}",
        "{http://purl.oclc.org/ooxml/wordprocessingml/main}",
    }:
        raise ValueError
    body = root.find(namespace + "body")
    if body is None:
        raise ValueError
    lines = []

    def visit(node, depth):
        if depth > 80:
            raise ValueError
        tag = node.tag.removeprefix(namespace)
        if tag in {"del", "moveFrom"}:
            return
        if tag == "r":
            style = node.find(namespace + "rPr")
            if style is not None and any(
                style.find(namespace + hidden) is not None for hidden in ("vanish", "webHidden")
            ):
                return
        if tag == "t":
            lines.append(node.text or "")
        elif tag in {"br", "cr", "tab"}:
            lines.append("\t" if tag == "tab" else "\n")
        else:
            for child in node:
                visit(child, depth + 1)
            if tag == "p":
                lines.append("\n")

    visit(body, 0)
    return "".join(lines)


def _pdf(path: Path | bytes) -> str:
    if (len(path) if isinstance(path, bytes) else path.stat().st_size) > 5 * 1024 * 1024:
        raise ValueError
    # 解析器异常卡住时应能终止，不能靠取消线程等待放任后台继续解压。
    out = subprocess.run(
        [sys.executable, "-I", str(Path(__file__).with_name("pdf_text.py"))],
        input=path if isinstance(path, bytes) else path.read_bytes(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=8,
        check=True,
    )
    return out.stdout.decode("utf-8")


def read_resume(path: Path | bytes, name: str) -> str:
    extension = Path(name).suffix.lower()
    try:
        if extension in (".txt", ".md"):
            if (len(path) if isinstance(path, bytes) else path.stat().st_size) > 4 * MAX_TEXT + 4:
                raise ValueError
            raw = path if isinstance(path, bytes) else path.read_bytes()
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("gb18030")
        elif extension == ".docx":
            text = _docx(BytesIO(path) if isinstance(path, bytes) else path)
        elif extension == ".pdf":
            text = _pdf(path)
        else:
            raise ValueError
        text = text.strip().replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n")
        if not text or "\x00" in text or "\ufffd" in text:
            raise ValueError
        text.encode("utf-8")
    except Exception:
        # 解析器的异常可能包含本地文件路径和文档片段，禁止原样返回。
        raise JobInputError(
            "无法完整读取这版简历。请粘贴要使用的简历文字再预览，未调用模型。"
        ) from None
    if len(text) > MAX_TEXT:
        raise JobInputError("简历超过 16000 字，请自行摘录相关原文再预览。未调用模型。")
    return text
