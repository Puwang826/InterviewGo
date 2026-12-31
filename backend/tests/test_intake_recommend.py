"""R54 只读推荐、原件版本及按选择整理。仅临时库和程序内回包。"""

import json

from openpyxl import Workbook

from tests.test_experience import Model
from tests.test_intake_office import xlsx, xmind
from tests.test_intake_review import RECORD, TASKS, assessment, grant, save_body, seed
from tests.test_models import INTAKE, SETTINGS, open_client
from tests.test_prep import CONFIG, post


def upload(client, kind, name, content, **options):
    result = client.post(
        "/api/v1/files",
        files={"file": (name, content)},
        data={"kind": kind, **options},
    ).raise_for_status()
    return next(f["id"] for f in result.json()["files"] if f["name"] == name)


def test_local_ranges_latest_resume_and_study_files(tmp_path):
    model = Model()
    with open_client(tmp_path, model) as c:
        c.put(SETTINGS, json=CONFIG).raise_for_status()
        old = upload(c, "resume", "策展.md", b"previous version")
        new = upload(c, "resume", "求职.md", "我负责活动报名。".encode(), previous_id=old)
        text = "\n".join(
            f"# 第{i}章 活动复盘\n📝 我没想过现场和网上会有重复报名。后来使用报名号排重。"
            for i in range(620)
        )
        note = upload(c, "material", "场地.md", text.encode())
        book = Workbook()
        book.active.append(["问题", "解释"])
        book.active.append(["线上是否有效？", "以预约编号为准"])
        cards = upload(c, "material", "学习卡.xlsx", xlsx(book))
        topics = [dict(title="实习", rootTopic=dict(title="如何安排志愿者"))]
        mind = upload(c, "material", "回顾.xmind", xmind("content.json", json.dumps(topics)))
        selected = {}
        for mode, chars, count in [("quick", 12000, 90), ("deep", 24000, 135)]:
            result = post(c, INTAKE + "/recommend", {"mode": mode})
            assert len(result["items"]) == 5
            assert all("text" not in item for item in result["items"])
            parts = result["parts"]
            assert len(parts) <= count and sum(len(p["text"]) for p in parts) <= chars
            assert {p["id"] for p in parts} == {"file:" + f for f in [new, note, cards, mind]}
            assert all(p["revision"] == "2" for p in parts if p["id"] == "file:" + new)
            ranges = [p for p in parts if p["id"] == "file:" + note]
            assert len(ranges) > 1
            for p in ranges:
                assert p["reason"] and text[p["start"] : p["end"]] == p["text"]
            selected[mode] = ranges
            task = dict(mode="assessment", payload=dict(revision=0, mode=mode, materials=parts))
            payload = post(c, TASKS + "/preview", task)["payload"]
            notes = [s["text"] for s in payload["sources"] if s["kind"] == "note"]
            assert any("以预约编号为准" in n for n in notes)
            assert any("如何安排志愿者" in n for n in notes)
            assert "previous version" not in str(payload)
        assert all(
            any(b["start"] <= a["start"] and b["end"] >= a["end"] for b in selected["deep"])
            for a in selected["quick"]
        )
        assert not model.sent


def test_confirm_checks_local_arrangement_version_before_saving(tmp_path):
    model = Model(assessment)
    with open_client(tmp_path, model) as c:
        task = seed(c)
        note = upload(c, "material", "读者回访.md", "# 回访\n如何统计有效报名？".encode())
        reply = post(c, TASKS + "/run", grant(c, task))
        assert "有效报名" not in str(model.sent)
        body = save_body(reply)
        assert (
            c.put(
                RECORD, json=dict(body, arrange=[dict(id="file:" + note, revision="2")])
            ).status_code
            == 409
        )
        assert c.get(RECORD).json()["revision"] == 0
        body["arrange"] = [dict(id="file:" + note, revision="1")]
        result = c.put(RECORD, json=body).raise_for_status().json()
        (entry,) = result["prepared"]
        assert entry["created"] and entry["category"] == "专题笔记"
        assert c.put(RECORD, json=body).status_code == 409
        assert len(model.sent) == 1
