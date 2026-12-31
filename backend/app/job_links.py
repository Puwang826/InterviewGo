"""只拆分岗位名称中的明确网址。不访问目标，也不对路径、查询参数或片段解码。"""

import re
from urllib.parse import urlsplit

_SCHEME = re.compile(
    r"https?:|(?:ftp|file)://|javascript:|vbscript:|data:(?:text|image|application)/", re.I
)
_MARKDOWN = re.compile(r"\[([^\[\]]*)\]\(\s*")
_MARKDOWN_END = re.compile(r"""(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?\s*\)""")
_PAIRS = {"(": ")", "（": "）", "<": ">", "[": "]", "【": "】"}
_HINT = re.compile(r"链接|网址|点击(?:这里|查看)?|查看(?:详情|岗位)?|岗位链接|招聘页|详情|JD", re.I)
_INVALID = "链接不是有效的 HTTP/HTTPS 地址，请核对原表。"
_CONFLICT = "岗位名称中有多个网址或与已有链接不一致，请核对。"
_UNCLEAR = "网址与后续说明的分界不清，请核对岗位名称和链接。"


def safe_url(value: str) -> bool:
    if len(value) > 4096 or not value.isprintable() or re.search(r'[\s\\<>"]', value):
        return False
    try:
        link = urlsplit(value)
        return bool(
            link.scheme in ("http", "https")
            and link.hostname
            and link.username is None
            and link.port != 0
        )
    except ValueError:
        return False


def _boundary(text: str, opening: str, *, markdown: bool = False) -> int | None:
    """从网址起点找外层结束符。网址内配对的括号不会结束链接，后续说明不参与匹配。"""
    left, right = opening, _PAIRS[opening]
    if opening in "(（" and not markdown:
        # 普通中文输入常混用全半角。Markdown 的目标则严格以半角括号包围。
        left, right = "(（", ")）"
    depth = 0
    for index, char in enumerate(text):
        if markdown and char.isspace():
            # Markdown 链接说明可以有空格、括号，由后续语法单独识别。
            return None if depth else index
        if char in left:
            depth += 1
        elif char in right:
            if not depth:
                return index
            depth -= 1
    return None


def _unwrap_markdown(name: str, address: str) -> tuple[str, str, str]:
    """Markdown 的可见文字或目标有时误包含了名称的外层右括号。"""
    name, address = name.rstrip(), address.strip()
    if address.startswith("<") and address.endswith(">"):
        address = address[1:-1]
    if name and name[-1] in _PAIRS and _boundary(address, name[-1]) == len(address) - 1:
        return name[:-1].rstrip(), address[:-1].rstrip(), address[-1]
    return name, address, ""


def split_job_link(title: str, url: str | None = None) -> tuple[str, str | None, str | None]:
    """返回名称、网址、疑点。出现歧义保留原文与已有的安全网址，供人工核对。"""
    if url is not None and not safe_url(url):
        return title, None, _INVALID
    text = title.strip()
    suffix = ""
    scheme = _SCHEME.search(text)
    # 查询串本身也可能含有 [x](y) 等字面量，不将网址内部当成另一段 Markdown。
    match = _MARKDOWN.search(text)
    if match and scheme and match.start() > scheme.start():
        match = None
    if match:
        rest = text[match.end() :]
        boundary = _boundary(rest, "(", markdown=True)
        if boundary is None or not (end := _MARKDOWN_END.match(rest, boundary)):
            return title, url, _INVALID
        suffix = rest[end.end() :]
        prefix = text[: match.start()]
        name, address, close = _unwrap_markdown(prefix, rest[:boundary])
        label = match[1].strip()
        if _SCHEME.match(label):
            # 有些表格复制成 Markdown 时把中文右括号也包含在了链接文字和地址里。
            visible_name, visible, visible_close = _unwrap_markdown(prefix, label)
            if visible != address:
                return title, url, _CONFLICT
            if not close:
                name, close = visible_name, visible_close
        elif not _HINT.fullmatch(label):
            name = (prefix + label + close).strip()
        if not close and name.endswith(("(", "（")) and suffix.startswith((")", "）")):
            name, close, suffix = name[:-1].rstrip(), suffix[0], suffix[1:]
    elif scheme:
        name, address, close = text[: scheme.start()].rstrip(), text[scheme.start() :], ""
        if name and name[-1] in _PAIRS:
            boundary = _boundary(address, name[-1])
            if boundary is None:
                return title, url, _UNCLEAR
            name = name[:-1].rstrip()
            close, suffix = address[boundary], address[boundary + 1 :]
            address = address[:boundary].rstrip()
    else:
        return title, url, None
    if suffix.startswith(("/", "?", "#", "&", "=")):
        return title, url, _UNCLEAR
    name = (name + suffix).strip()
    # Excel 的自动超链接有时把名称外层的右括号也当作了网址的一部分。
    # 必须与显示文字中的同一个外层符号逐字相符，不能笼统删除目标末尾的括号。
    if close in (")", "）") and url == address + close and safe_url(address):
        url = address
    # 查询参数和片段可以合法地含有另一个完整网址。
    main = re.split(r"[?#]", address, maxsplit=1)[0]
    if _SCHEME.search(name) or _SCHEME.search(main, 1) or (url and url != address):
        return title, url, _CONFLICT
    if not safe_url(address):
        return title, url, _INVALID
    return name, address, None
