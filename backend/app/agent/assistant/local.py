"""只规范候选标签的显示差异，避免用临时编号区分相同标签。"""

from unicodedata import category, normalize


def compact(text: str) -> str:
    # 复制来的标签可能带零宽空格、方向控制符等。只对显示标签比较，引用必须逐字核对。
    folded = normalize("NFKC", text).casefold()
    return "".join(c for c in folded if not c.isspace() and category(c) not in {"Cc", "Cf"})
