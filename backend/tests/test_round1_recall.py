"""P2 只验证同轮换词能否补到有效摘录。离线合成库，不预设助手回答。"""

import json
from pathlib import Path

import pytest

from app.daily_memory.context import lookup
from app.daily_memory.storage import Records
from tests.test_workspace import open_workspace


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _book_fair():
    path = Path(__file__).resolve().parents[2] / "docs/testing/agent-eval/ops-fixed/snapshot.json"
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    assert snapshot["synthetic"] is True
    return snapshot["daily"]


def _experiments():
    # R04 同类对照，独立虚构数字，避免依赖本机研发材料。
    rows = {
        "overall": "我把第三次全量的分母更正为 160 题。",
        "focused": "我对历史单号定位做了专项复查，冻结上游输出，12 题做三遍。",
        "other": "我把历史单号意图分类的 12 个错例另存了。",
    }
    return {
        "sources": [
            dict(id=k, revision=1, at=f"2026-01-0{i}T11:00:00+08:00", text=v, pending=False)
            for i, (k, v) in enumerate(rows.items(), 1)
        ],
        "notes": [
            dict(id=k, source=k, revision=1, kind="personal", start=0, end=len(v), status="active")
            for k, v in rows.items()
        ],
    }


async def _seed(repo, data):
    at = data["sources"][-1]["at"]
    await repo.conn.execute(
        repo.call.insert().values(
            id="batch",
            scope="desk",
            model_revision=1,
            day=at[:10],
            mode="organize",
            status="saved",
            created_at=at,
            refs=[],
        )
    )
    await repo.conn.execute(
        repo.source.insert(), [dict(s, scope="desk", urgent=False) for s in data["sources"]]
    )
    await repo.conn.execute(
        repo.note.insert(),
        [
            dict(
                id=n["id"],
                source_id=n["source"],
                revision=n["revision"],
                start=n["start"],
                end=n["end"],
                kind=n["kind"],
                status=n["status"],
                operation_id="batch",
                reflected=True,
                supported=False,
            )
            for n in data["notes"]
        ],
    )
    for prior in data.get("prior", []):
        await repo.conn.execute(
            repo.insight.insert().values(
                id=prior["id"],
                revision=prior["revision"],
                operation_id="batch",
                at=at,
                level=prior["level"],
                text=prior["text"],
                note_ids=prior["refs"],
                status="active",
            )
        )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("sample", "first", "second", "known", "target", "other"),
    [
        pytest.param(_book_fair, "纸舟", "学长", "E07.1", "E08.1", "D81.1", id="L13"),
        pytest.param(_experiments, "全量", "历史单号", "overall", "focused", "other", id="R04"),
    ],
)
async def test_recall_followup_and_missing_source(
    tmp_path, sample, first, second, known, target, other
):
    async with open_workspace(tmp_path) as store, store.transaction(write=True) as conn:
        repo = Records(store, conn)
        await _seed(repo, sample())
        full = await repo.read()
        # 只撤下目标摘录，保留原始发言和同主题的干扰项。
        await repo.retire({target}, "delete")
        missing = await repo.read()
        assert full.sources == missing.sources
        quotes = {full.ids[r]: n.quote for r, n in full.notes.items()}
        for state in (full, missing):
            window = []
            a = json.loads(lookup(state, first, window=window))["sources"]
            b = json.loads(lookup(state, second, window=window))["sources"]
            assert quotes[known] in {s["text"] for s in a if s["use"] == "personal"}
            assert quotes[target] not in {s["text"] for s in a}
            assert quotes[other] in {s["text"] for s in b}
            assert (quotes[target] in {s["text"] for s in b}) == (state is full)
            assert len({s["ref"] for s in a + b}) == len(a + b) <= 6
            assert sum(len(s["text"]) for s in a + b) <= 3000

        if sample is _book_fair:
            # 宽查已耗尽窗口。不能把独立请求能找回的证据当作本次已获取。
            window = []
            assert len(json.loads(lookup(full, "换书", window=window))["sources"]) == 6
            blocked = json.loads(lookup(full, "纸舟换书 学长", window=window))
            assert blocked["partial"] and not blocked["sources"] and not blocked["prior"]
            direct = json.loads(lookup(full, "纸舟换书 学长"))
            assert quotes[target] in {s["text"] for s in direct["sources"]}
