"""本轮书桌工具的交付边界。不发请求，不从摘要反推正文或从空日历反推邀约。"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from json import JSONDecodeError, loads
from typing import Literal

from .local import compact

type Results = Mapping[str, str]
type Queries = Mapping[str, tuple[str, str]]
type PrepUse = Literal["context", "original"]

_PERIOD = {"today": "今天", "tomorrow": "明天", "this_week": "本周", "next_week": "下周"}


def _unpack(raw: str):
    try:
        return loads(raw)
    except JSONDecodeError:
        return None


def empty_calendar(results: Results, queries: Queries) -> tuple[str, list[str]]:
    """只接受完整查空的回执。旧版 [] 只能说明所查的相对日期范围。"""
    periods = {}
    for key, (tool, query) in queries.items():
        if tool != "calendar":
            continue
        value = _unpack(results[key])
        if query not in _PERIOD:
            return "", []
        if value == []:
            periods[key] = _PERIOD[query]
            continue
        if not (
            isinstance(value, dict)
            and value.get("items") == []
            and value.get("partial") is False
            and value.get("period") == query
            and value.get("upcoming_only", True) is True
        ):
            return "", []
        try:
            start = date.fromisoformat(value["start_date"])
            end = date.fromisoformat(value["end_date"])
        except (ValueError, TypeError, KeyError):
            return "", []
        if start > end:
            return "", []
        periods[key] = str(start) if start == end else f"{start} 至 {end}"
    if not periods:
        return "", []
    ranges = "、".join(dict.fromkeys(periods.values()))
    return f"在已查范围（{ranges}）内，没看到即将进行的已约面试。", list(periods)


@dataclass(frozen=True, slots=True)
class Topic:
    project: str
    question: str
    state: str

    def summary(self) -> str:
        return f"「{self.project}」的题目《{self.question}》标记为“{self.state}”。"


def _topics(results: Results) -> dict[Topic, str]:
    topics = {}
    for key, raw in results.items():
        if key.partition("_")[0] != "prep":
            continue
        data = _unpack(raw)
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            continue
        for row in data["items"]:
            if isinstance(row, dict) and all(
                isinstance(row.get(k), str) and row[k].strip()
                for k in ("project", "question", "state")
            ):
                topics.setdefault(Topic(row["project"], row["question"], row["state"]), key)
    return topics


_LIMIT = "本次只能看到题名和进度，看不到回答正文。可以回原题查看，或把原文贴过来。"


def repeated_topic(key: str, text: str) -> str | None:
    """重复同一查询时，只能就该次确切、完整、唯一的题目回到已知进度。"""
    data = _unpack(text)
    if not isinstance(data, dict) or data.get("partial") is not False:
        return None
    topics = _topics({key: text})
    if len(topics) == 1 and len(data["items"]) == 1:
        return next(iter(topics)).summary() + _LIMIT
    return None


_PAIRS = ("“”", "「」", "『』", "《》", "‘’", '""')


def _quotes(text: str):
    # 这里只核对成对的直接引文，不据标点解析用户意图。
    for left, right in _PAIRS:
        pos = 0
        while (a := text.find(left, pos)) != -1:
            b = text.find(right, a + 1)
            if b == -1:
                break
            if b > a + 1:
                yield text[a + 1 : b]
            pos = b + 1


def _body_attribution(reply: str, titles: set[str], supplied: list[str]) -> bool:
    """仅核对输出中的来源声明。工具没有稿件字段，不能认证带或不带引号的稿件内容。"""
    # 题名本身可能讨论文稿。本人这轮提供的引语也不是模型对来源的声明。
    for title in sorted(titles, key=len, reverse=True):
        reply = reply.replace(title, " ")
    for phrase in supplied:
        for left, right in _PAIRS:
            reply = reply.replace(left + phrase + right, " ")
    text = compact(reply).translate(str.maketrans("", "", "*_`"))
    # 不据这些标签路由用户请求，也不辨别肯否。涉及不可见字段时由本机统一交代范围。
    if any(field in text for field in ("存稿", "原稿", "答稿", "正文", "原文", "原句", "末句")):
        return True
    if any(claim in text for claim in ("写的是", "写道", "写着", "读到的是", "写下的是")):
        return True
    # 归属说明和内容之间即使只有冒号或换行，也不能拿后文当已存原话。
    # 单独的练习指令（例如“请回答：…”）不构成来源声明。
    sources = ("回答", "答案", "草稿", "作答")
    head, colon, content = text.partition(":")
    if colon and any(c.isalnum() for c in content):
        if any(label in head for label in ("写的", "保存的")):
            return True
        if any(label in head for label in sources) and any(
            marker in head for marker in ("你的", "当时", "之前", "原来")
        ):
            return True
    return any(source in text for source in sources) and any(
        marker in text for marker in ("第一句", "最后一句", "开头是", "结尾是", "内容是", "保存的")
    )


def protect_summary(
    message: str, results: Results, reply: str, refs: list[str], use: PrepUse | None
) -> tuple[str, list[str]]:
    """仅处理摘要来源的引述。最终文字按核对过的字段重新生成，不截取模型的稿件内容。"""
    cited = {k: results[k] for k in refs if k.partition("_")[0] == "prep"}
    topics = _topics(cited or results)
    if use and not cited:
        raise ValueError("使用备面摘要需要引用本次备面结果。")
    if not topics:
        if use == "original":
            return "本次没有定位到可核对的原题。" + _LIMIT, list(cited)
        return reply, refs
    direct = [t for t in topics if t.question in reply or t.project in reply]
    if not cited and refs and not direct:
        return reply, refs
    # 其他已引摘要和本人本轮原话也可逐字引用，不能拿它们冒充存稿。
    titles = {v for t in topics for v in (t.question, t.project, t.state)}
    quoted = []
    outside = False
    for phrase in _quotes(reply):
        if phrase in message and not any(phrase in v for v in titles):
            quoted.append(phrase)
        elif not any(phrase in results[k] for k in refs) and not any(phrase in v for v in titles):
            outside = True
    # 旧协议不区分拿题名当背景和索取存稿。遇到有稿件的题，缺省只交付可核对字段，
    # 不从正文猜测它是否声称看过存稿。声明用作背景也不接受来源不明的直接引文。
    saved = any(t.state in {"已有确认回答", "草稿待核对"} for t in direct or topics)
    if (
        not outside
        and (use == "context" or (use is None and not saved))
        and not _body_attribution(reply, titles, quoted)
    ):
        return reply, refs
    supplied = f"你这次提供的是“{quoted[0]}”。" if len(quoted) == 1 else ""
    candidates = [t for t in topics if t.question in reply or t.question in message]
    if not candidates:
        candidates = [t for t in topics if t.project in reply or t.project in message]
    if not candidates:
        candidates = list(topics)
    if len(candidates) == 1:
        topic = candidates[0]
        return topic.summary() + supplied + _LIMIT, [topics[topic]]
    if direct and len(direct) <= 3:
        lines = [t.summary() for t in direct]
        return "\n".join([*lines, supplied + _LIMIT]), list(
            dict.fromkeys(topics[t] for t in direct)
        )
    return "查到多道题，还不能确定是哪一道。" + supplied + _LIMIT, list(
        dict.fromkeys(topics.values())
    )
