import json
import sqlite3
from uuid import uuid4

import pytest

from app.models.chat import SAMPLE
from tests.test_models import FORM, INTAKE, SETTINGS, WORK, Vault, open_client, reply

PROFILES = SETTINGS + "/profiles"


def test_upgrade_single_profile_preserves_credential_and_revision(tmp_path):
    data = tmp_path / "workspace"
    data.mkdir()
    with sqlite3.connect(data / "app.sqlite") as db:
        db.executescript("""
            CREATE TABLE model_settings(
                slot INTEGER PRIMARY KEY, provider TEXT NOT NULL, base_url TEXT NOT NULL,
                model TEXT NOT NULL, revision INTEGER NOT NULL, persistent BOOLEAN NOT NULL,
                reference TEXT);
            INSERT INTO model_settings VALUES (
                1, 'deepseek', 'https://api.deepseek.com', 'deepseek-flash', 9, 1, 'test-reference'
            );
        """)
    db.close()
    vault = Vault()
    vault.set_password("test-reference", FORM["base_url"], "test-only-token")
    with open_client(tmp_path, lambda _: pytest.fail("不应发送"), vault) as client:
        state = client.get(SETTINGS).json()
        assert len(state["profiles"]) == 1
        assert state["profile"] == state["profiles"][0]
        assert state["profile"]["has_key"] and state["profile"]["revision"] == 9
        second = client.put(
            SETTINGS, json=FORM | {"name": "备用", "profile_id": None, "revision": 9}
        )
        assert second.status_code == 200
        assert second.json()["profile"]["id"] == 1
    with open_client(tmp_path, lambda _: pytest.fail("不应发送"), vault) as client:
        state = client.get(SETTINGS).json()
        assert len(state["profiles"]) == 2
        assert state["profiles"][0]["has_key"] and not state["profiles"][1]["has_key"]
        assert state["profile"]["revision"] == 10


def test_saved_bailian_profile_is_not_retargeted_to_qwen(tmp_path):
    calls = []
    vault = Vault()
    legacy = FORM | {
        "provider": "aliyun",
        "base_url": "https://old-workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-flash",
        "persistent": True,
    }

    def handler(request):
        calls.append(request)
        return reply()

    with open_client(tmp_path, handler, vault) as client:
        saved = client.put(SETTINGS, json=legacy).json()["profile"]
    with open_client(tmp_path, handler, vault) as client:
        state = client.get(SETTINGS).json()
        assert state["profile"] == saved
        qwen = next(p for p in state["presets"] if p["id"] == "qwen")
        change = legacy | {
            "profile_id": saved["id"],
            "revision": saved["revision"],
            "api_key": None,
        }
        for patch in (
            {"base_url": qwen["base_url"]},
            {"provider": "qwen"},
            {"provider": "qwen", "base_url": qwen["base_url"]},
        ):
            assert client.post(SETTINGS + "/test", json=change | patch).status_code == 422
        assert not calls
        assert client.post(SETTINGS + "/test", json=change).status_code == 200
        assert len(calls) == 1
        assert str(calls[0].url) == legacy["base_url"] + "/chat/completions"
        assert json.loads(calls[0].content)["enable_thinking"] is False


def test_manual_switch_only_and_separate_keys(tmp_path):
    calls = []
    vault = Vault()

    def handler(request):
        calls.append((request.url.host, request.headers.get("authorization")))
        return reply()

    with open_client(tmp_path, handler, vault) as client:
        main = FORM | {"name": "日常", "profile_id": None, "persistent": True}
        first = client.put(SETTINGS, json=main).json()["profile"]
        other = main | {"name": "备用", "revision": 1, "api_key": None}
        assert client.put(SETTINGS, json=other).status_code == 422
        assert client.post(SETTINGS + "/test", json=other).status_code == 422
        other.update(base_url="https://example.org/v1", provider="custom", api_key="second-secret")
        state = client.put(SETTINGS, json=other).json()
        backup = state["profiles"][1]
        assert state["profile"]["id"] == first["id"]
        assert len(vault.entries) == 2
        assert not calls
        target = f"{PROFILES}/{backup['id']}"
        assert client.post(target + "/activate", json={"revision": 1}).status_code == 409
        switched = client.post(target + "/activate", json={"revision": 2}).json()
        assert switched["profile"]["name"] == "备用"
        assert not calls
        statement = {"task_id": str(uuid4()), "revision": 2, "text": SAMPLE}
        assert client.post(INTAKE, json=statement).status_code == 409
        assert not calls
        assert (
            client.post(INTAKE, json=statement | {"revision": 3}).json()["task"]["status"]
            == "completed"
        )
        assert calls == [("example.org", "Bearer second-secret")]
        assert client.delete(target + "?revision=3").status_code == 409
    with open_client(tmp_path, handler, vault) as client:
        assert client.get(SETTINGS).json()["profile"]["id"] == backup["id"]
        edit = main | {"name": "主用", "profile_id": first["id"], "api_key": None, "revision": 3}
        assert client.put(SETTINGS, json=edit).json()["profile"]["id"] == backup["id"]
        old = f"{PROFILES}/{first['id']}"
        assert (
            client.post(old + "/activate", json={"revision": 4}).json()["profile"]["name"] == "主用"
        )
        new = client.delete(target + "?revision=5").json()
        assert len(new["profiles"]) == len(vault.entries) == 1
        assert len(client.get(WORK).json()["jobs"]) == 1
        payload = {"task_id": str(uuid4()), "revision": 6, "text": SAMPLE}
        assert client.post(INTAKE, json=payload).json()["task"]["status"] == "completed"
        assert calls[-1] == ("api.deepseek.com", "Bearer " + FORM["api_key"])
        assert len(calls) == 2
