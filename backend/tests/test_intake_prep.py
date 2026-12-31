"""首次导入确认后的本机备面目录。只使用合成原件、临时库。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.intake_prep import _note_topic, prepare_entries
from app.intake_sources import read_source
from app.library import Entry, put
from app.prep.records import Records
from tests.test_workspace import open_workspace

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize(
    "boundary", ["[参考](https://example.invalid)", "联系 demo@example.invalid"]
)
def test_note_topic_preserves_paragraphs_and_uses_top_level_headings(boundary):
    excerpt = "# 主题一\n\n说明内容。\n\n## 1 例题\n\n```python\n# 代码注释\n```"
    source = {"filename": "题.md", "text": f"{excerpt}\n\n{boundary}\n\n# 主题二\n下一段。"}
    assert _note_topic(source) == ("主题一、主题二", excerpt)


async def test_selected_resume_and_long_markdown_reopen_as_grounded_entries(tmp_path):
    internship = "### 社区读书会运营\n- 核对报名名单并回访读者。"
    project = "### 校园图书交换市集\n- 安排现场志愿者的轮班。"
    resume = f"# 求职简历\n## 实习经历\n{internship}\n## 项目经历\n{project}"
    notes = "![插图](https://assets.invalid/no-fetch)\n" + "\n".join(
        f"# {i}. 如何核对第{i}组回访率？\n先检查重复报名。\n" for i in range(1, 132)
    )
    async with open_workspace(tmp_path) as store:
        old = await store.save_file("resume", "运营.md", "项目经历\n旧活动\n- 已结束".encode())
        latest = await store.save_file("resume", "本轮.md", resume.encode(), previous_id=old["id"])
        book = await store.save_file("material", "题.md", notes.encode())
        await store.save_file("material", "未同意使用.md", "不要带进任何条目".encode())
        async with store.transaction(write=True) as conn:
            selected = [
                await read_source(store, conn, "file:" + f["id"]) for f in (latest, book, old)
            ]
            saved = await prepare_entries(store, conn, selected)
            assert [x["category"] for x in saved] == ["实习经历", "项目经历", "专题笔记"]
            assert all(x["created"] for x in saved)
            assert "回访率" in saved[2]["name"]
            repo = Records(store, conn)
            a, b, c = [await repo.read(x["id"]) for x in saved]
            for item, chunk in [(a, internship), (b, project)]:
                assert item["resume_id"] == latest["id"]
                assert item["resume_label"] == "本轮.md · V2"
                assert item["sources"][0]["text"] == chunk
            assert [s["kind"] for s in c["sources"]] == ["topic", "reference"]
            ref = c["sources"][1]
            assert ref["library_file"] and ref["library_id"] == book["id"]
            assert ref["text"] in notes and len(ref["text"]) <= 480
            assert "assets.invalid" not in ref["text"] and "重复报名" in ref["text"]
            assert not c["questions"] and not c["interview"]
        async with store.transaction(write=True) as conn:
            again = await prepare_entries(store, conn, selected)
            assert again == [dict(row, created=False) for row in saved]


async def test_ambiguous_material_and_later_version_do_not_rewrite_existing_work(tmp_path):
    async with open_workspace(tmp_path) as store:
        first = await store.save_file("resume", "初稿.txt", "项目经历\n市集\n- 调研摊位".encode())
        newer = await store.save_file(
            "resume", "新版.txt", "项目经历\n市集\n- 负责登记".encode(), previous_id=first["id"]
        )
        image = await store.save_file("material", "截图.md", b"![demo](https://example.invalid)")
        key = uuid4().hex
        await put(
            SimpleNamespace(store=store),
            key,
            Entry(kind="note", title="回访统计", body="分母按有效人数统计。", revision=0),
        )
        async with store.transaction(write=True) as conn:
            v1, v2, picture = [
                await read_source(store, conn, "file:" + f["id"]) for f in (first, newer, image)
            ]
            note = await read_source(store, conn, "entry:" + key)
            saved = await prepare_entries(store, conn, [picture, v1, note])
            assert len(saved) == 2
            repo = Records(store, conn)
            reference = (await repo.read(saved[1]["id"]))["sources"][1]
            assert reference["library_id"] == key and not reference["library_file"]
            assert reference["library_revision"] == 1
            assert await prepare_entries(store, conn, [v2]) == []
            old = await repo.read(saved[0]["id"])
            assert old["resume_id"] == first["id"] and len(old["sources"]) == 1
