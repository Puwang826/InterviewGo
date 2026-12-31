"""在限时子进程中从标准输入读取单个 PDF，标准输出只写 UTF-8 文字。"""

import re
import sys
import unicodedata
from collections import Counter
from functools import cache
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader, apply_configuration
from pypdf.generic import DecodedStreamObject, NameObject


@cache
def _gb1_bytes() -> bytes:
    # 只读随应用分发的 Adobe 映射表。文档中的字体名或路径不能决定加载哪个文件。
    return (Path(__file__).parent / "cmaps" / "Adobe-GB1-UCS2").read_bytes()


def _supply_unicode(resources, seen: set[int]) -> None:
    """Identity 编码的字符码是 CID。只在字体明确指定 Adobe-GB1 且缺表时补映射。"""
    if not resources or id(resources) in seen:
        return
    seen.add(id(resources))
    fonts = resources["/Font"] if "/Font" in resources else {}
    for ref in fonts.values():
        font = ref.get_object()
        if (
            font.get("/Subtype") != "/Type0"
            or font.get("/Encoding") not in ("/Identity-H", "/Identity-V")
            or "/ToUnicode" in font
            or "/DescendantFonts" not in font
        ):
            continue
        descendants = font["/DescendantFonts"]
        if len(descendants) != 1:
            continue
        descendant = descendants[0].get_object()
        if "/CIDSystemInfo" not in descendant:
            continue
        info = descendant["/CIDSystemInfo"]
        if info.get("/Registry") == "Adobe" and info.get("/Ordering") == "GB1":
            # 在提取前处理，避免把字形编号当作不同语种的字符并按书写方向重排。
            # 只改子进程内的解析对象，永不写回 PDF。
            cmap = DecodedStreamObject()
            cmap.set_data(_gb1_bytes())
            font[NameObject("/ToUnicode")] = cmap
    # 有的简历把整页放在 Form XObject 里，字体不在页面的直接资源下。
    objects = resources["/XObject"] if "/XObject" in resources else {}
    for ref in objects.values():
        form = ref.get_object()
        if form.get("/Subtype") == "/Form" and "/Resources" in form:
            _supply_unicode(form["/Resources"], seen)


def _check_page(text: str) -> None:
    """逐页拒绝明显坏码，不能用其他页的正常正文稀释。英文简历无需包含汉字。"""
    if not text.strip() or len(text) > 16000 or "\ufffd" in text:
        raise ValueError
    if re.search(r"(?:\(cid:\d+\)\s*){3}", text, re.IGNORECASE):
        raise ValueError
    scripts = Counter()
    unusual = 0
    for char in text:
        category = unicodedata.category(char)
        if category == "Cc" and char not in "\r\n\t\f":
            raise ValueError
        if category in {"Co", "Cn", "Cs"} or char == "□":
            unusual += 1
        if category.startswith("L"):
            scripts[unicodedata.name(char, "UNKNOWN").split(" ", 1)[0]] += 1
    # 零星图标与外语术语很常见。大量私用字或许多文字系统交错是缺字形映射的信号。
    if unusual >= 5 and unusual * 10 >= len(text):
        raise ValueError
    if sum(count >= 3 for count in scripts.values()) >= 8:
        raise ValueError


def extract():
    limit = 8 * 1024 * 1024
    with apply_configuration(
        jbig2dec_binary=None,
        zlib_maximum_output_length=limit,
        lzw_maximum_output_length=limit,
        run_length_maximum_output_length=limit,
        array_based_stream_maximum_output_length=limit,
        brotli_maximum_output_length=limit,
        jbig2_maximum_output_length=limit,
        stream_decoding_work_maximum_length=4 * limit,
        page_tree_maximum_page_entries=500,
    ):
        document = PdfReader(BytesIO(sys.stdin.buffer.read(5 * 1024 * 1024)))
        if document.is_encrypted or not 1 <= len(document.pages) <= 20:
            raise ValueError
        pages = []
        seen: set[int] = set()
        total = 0
        for page in document.pages:
            if "/Resources" in page:
                _supply_unicode(page["/Resources"], seen)
            text = page.extract_text()
            _check_page(text)
            text = text.strip()
            total += len(text) + bool(pages)
            if total > 16000:
                raise ValueError
            pages.append(text)
        sys.stdout.buffer.write("\n".join(pages).encode("utf-8"))


if __name__ == "__main__":
    extract()
