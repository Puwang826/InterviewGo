"""示例仅含合成链接，拆分不需网络和模型。"""

import pytest

from app.job_links import split_job_link

URL = "https://jobs.example/intern/inn_test"


@pytest.mark.parametrize(
    "label, expected",
    [
        (f"agent开发（[{URL}）]({URL}）)", "agent开发"),
        (f"研发（[{URL}]({URL})）", "研发"),
        (f"研发（[{URL}）]({URL})", "研发"),
        (f"研发([{URL}]({URL}))", "研发"),
        (f'[研发实习生]({URL} "查看招聘页")', "研发实习生"),
        (f"[研发实习生](<{URL}> '查看 招聘页')", "研发实习生"),
        (f"研发实习生（{URL}）", "研发实习生"),
        (f"研发实习生 ({URL})", "研发实习生"),
        (f"研发实习生（ {URL} )", "研发实习生"),
        (f"研发实习生({URL}）", "研发实习生"),
        (f"研发实习生 [{URL}]({URL})", "研发实习生"),
        (f"研发实习生（[岗位链接]({URL})）", "研发实习生"),
        (f"研发实习生([查看详情]({URL}))", "研发实习生"),
        (f"研发实习生 [点击查看]({URL})", "研发实习生"),
        (f"AI Agent 实习生（视频创作）\n{URL}", "AI Agent 实习生（视频创作）"),
        (f"算法（搜索） <{URL}>", "算法（搜索）"),
        (f"研发实习生 {URL}", "研发实习生"),
        (f"研发实习生{URL}", "研发实习生"),
        (URL, ""),
        (f"[链接]({URL})", ""),
    ],
)
def test_extracts_one_unambiguous_link(label, expected):
    assert split_job_link(label) == (expected, URL, None)
    assert split_job_link(label, URL) == (expected, URL, None)
    assert split_job_link(expected, URL) == (expected, URL, None)


@pytest.mark.parametrize(
    "url",
    [
        URL + "/(AI)/development(v2)",
        URL + "/招聘（后端）",
        URL + "?role=agent&next=https://jobs.example/z#top",
        URL + "/foo(beta)?job=105%29&lang=zh-CN#fragment",
        "HTTP://jobs.example:8080/1#top",
    ],
)
def test_preserves_url_structure(url):
    for text in (f"实习（{url}）", f"实习({url})", f'[实习]({url} "详情")'):
        assert split_job_link(text) == ("实习", url, None)


def test_names_without_embedded_links_are_unchanged():
    title = "AI Agent 实习生（视频创作）"
    assert split_job_link(title) == (title, None, None)
    assert split_job_link(title, URL) == (title, URL, None)


def test_native_target_with_a_copied_outer_parenthesis_needs_matching_visible_text():
    name = "agent开发"
    url = URL + "/(AI)"
    displayed = f"{name}（{url}）"
    assert split_job_link(displayed, url + "）") == (name, url, None)
    assert split_job_link(name, url + "）") == (name, url + "）", None)
    for different in (url + ")", url + "））", url + "/another）"):
        title, existing, reason = split_job_link(displayed, different)
        assert (title, existing) == (displayed, different) and reason


@pytest.mark.parametrize(
    "text",
    [
        f"岗位（{URL}）(https://jobs.example/2)",
        f"岗位 {URL}\nhttps://jobs.example/2",
        f"[{URL}](https://jobs.example/other)",
        f"[前端]({URL}) [后端](https://jobs.example/2)",
        "[研发](javascript:alert(1))",
        "研发（file:///local.xlsx）",
        "岗位（https://name:secret@jobs.example）",
        "岗位（https://jobs.example:0）",
        "岗位（https://jobs.example:99999）",
        r"岗位（https://jobs.example\bad）",
        "岗位（https://jobs.example/a b）",
        "岗位（https://）",
    ],
)
def test_uncertain_or_unsafe_text_stays_for_review(text):
    title, url, reason = split_job_link(text)
    assert title == text and url is None and reason


def test_different_existing_url_is_never_overwritten():
    text = f"前端（{URL}）"
    target = URL + "/2"
    title, url, reason = split_job_link(text, target)
    assert title == text and url == target and reason
