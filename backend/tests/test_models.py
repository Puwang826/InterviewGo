"""配置与工作区联调。仅使用测试凭据库与进程内 HTTP 替身，不访问外部服务。"""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models.chat import SAMPLE, Chat, UnsafeTarget, pinned_request

SETTINGS = "/api/v1/settings"
WORK = "/api/v1/workspace"
INTAKE = "/api/v1/intake"
FORM = {
    "provider": "deepseek",
    "base_url": "https://api.deepseek.com",
    "model": "deepseek-flash",
    "api_key": "demo-secret-no-real-value",
    "persistent": False,
    "revision": 0,
}
HEADERS = {"X-InterviewGo": "d1"}


def reply():
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "company": "星舟",
                                "title": "后端开发",
                                "submitted": True,
                                "applied_on": None,
                            }
                        )
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 81, "completion_tokens": 16},
        },
    )


class Vault:
    def __init__(self):
        self.entries = {}

    def get_password(self, service, name):
        return self.entries.get((service, name))

    def set_password(self, service, name, value):
        self.entries[service, name] = value

    def delete_password(self, service, name):
        del self.entries[service, name]


def open_client(directory, handler, vault=None):
    app = create_app(
        directory,
        chat=Chat(httpx.MockTransport(handler)),
        vault_factory=lambda: vault,
        web_root=directory / "test-web",
    )
    return TestClient(app, headers=HEADERS)


def test_onboarding_persistence_and_no_secret_copies(tmp_path):
    requests = []
    vault = Vault()

    def handler(request):
        requests.append(request)
        return reply()

    with open_client(tmp_path, handler, vault) as client:
        assert client.get(WORK).status_code == 409
        initial = client.get(SETTINGS).json()
        assert initial["profile"] is None
        assert [(p["id"], p["model"]) for p in initial["presets"]] == [
            ("deepseek", "deepseek-flash"),
            ("zhipu", "glm-4.7-flash"),
            ("qwen", "qwen-flash"),
            ("kimi", "kimi-k3.2-flash"),
        ]
        assert client.put(SETTINGS, json=FORM, headers={"X-InterviewGo": "d0"}).status_code == 403
        saved = client.put(SETTINGS, json=FORM | {"persistent": True})
        assert saved.status_code == 200
        assert FORM["api_key"] not in saved.text
        assert len(vault.entries) == 1
        assert client.get(WORK).json() == {
            "jobs": [],
            "files": [],
            "task": None,
            "imports": [],
            "leads": [],
        }
        assert not requests
    with open_client(tmp_path, handler, vault) as client:
        assert client.get(SETTINGS).json() == saved.json()
        assert client.put(SETTINGS, json=FORM).status_code == 409
        changed = FORM | {
            "revision": 1,
            "api_key": None,
            "provider": "custom",
            "base_url": "https://example.org/v1",
        }
        assert client.post(SETTINGS + "/test", json=changed).status_code == 422
        assert not requests
        task = {"task_id": str(uuid4()), "revision": 1, "text": SAMPLE}
        first = client.post(INTAKE, json=task).json()
        assert first["task"]["status"] == "completed"
        assert first["jobs"][0]["title"] == "后端开发"
        assert client.post(INTAKE, json=task).json() == first
        assert len(requests) == 1
        req = requests[0]
        assert str(req.url) == "https://api.deepseek.com/chat/completions"
        assert req.headers["Authorization"] == "Bearer " + FORM["api_key"]
        assert json.loads(req.content)["thinking"] == {"type": "disabled"}
        assert client.put(SETTINGS, json=FORM | {"revision": 1, "api_key": None}).status_code == 200
        assert not vault.entries
        assert client.post(INTAKE, json=task).status_code == 409
    with open_client(tmp_path, handler, vault) as client:
        assert not client.get(SETTINGS).json()["profile"]["has_key"]
        assert len(client.get(WORK).json()["jobs"]) == 1
    assert len(requests) == 1
    for file in tmp_path.rglob("*.sqlite*"):
        assert FORM["api_key"].encode() not in file.read_bytes()


def test_preset_targets_and_scoped_request_options(tmp_path):
    calls = []
    disabled = {"thinking": {"type": "disabled"}}
    json_mode = {"response_format": {"type": "json_object"}}
    expected = {
        "deepseek": ("https://api.deepseek.com", disabled | json_mode),
        "zhipu": ("https://open.bigmodel.cn/api/paas/v4", disabled),
        "qwen": (
            "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1",
            {"enable_thinking": False} | json_mode,
        ),
        "kimi": ("https://api.moonshot.cn/v1", {"reasoning_effort": "low"}),
    }

    def handler(request):
        calls.append(request)
        return reply()

    with open_client(tmp_path, handler) as client:
        for preset in client.get(SETTINGS).json()["presets"]:
            provider = preset["id"]
            url, options = expected[provider]
            form = FORM | {
                "provider": provider,
                "model": preset["model"],
                "base_url": preset["base_url"],
            }
            assert client.post(SETTINGS + "/test", json=form).status_code == 200
            assert str(calls[-1].url) == url + "/chat/completions"
            body = json.loads(calls[-1].content)
            assert body.pop("model") == preset["model"]
            assert body.pop("messages")[1]["content"] == SAMPLE
            assert body == {"stream": False, "max_tokens": 512} | options
            bad = form | {"base_url": url + "/other"}
            assert client.post(SETTINGS + "/test", json=bad).status_code == 422
            if provider == "kimi":
                for change in ({"provider": "custom"}, {"model": "other"}):
                    assert client.post(SETTINGS + "/test", json=form | change).status_code == 200
                    assert set(json.loads(calls[-1].content)) == {
                        "model",
                        "messages",
                        "stream",
                        "max_tokens",
                    }
        assert len(calls) == 6
        assert client.get(SETTINGS).json()["profile"] is None


def test_forget_only_removes_key_and_rejects_stale_tabs(tmp_path):
    vault = Vault()
    with open_client(tmp_path, lambda req: pytest.fail("不应调用模型"), vault) as client:
        assert client.put(SETTINGS, json=FORM | {"persistent": True}).status_code == 200
        job = {"company": "海盐", "title": "测试", "operation_id": str(uuid4())}
        assert client.post("/api/v1/jobs", json=job).status_code == 200
        assert client.delete(SETTINGS + "/key/0").status_code == 409
        assert len(vault.entries) == 1
        result = client.delete(SETTINGS + "/key/1")
        assert result.status_code == 200
        assert result.json()["profile"]["has_key"] is False
        assert not vault.entries
    with open_client(tmp_path, lambda req: pytest.fail("不应调用模型"), vault) as client:
        assert client.get(SETTINGS).json()["profile"]["revision"] == 2
        assert len(client.get(WORK).json()["jobs"]) == 1
        item = {"task_id": str(uuid4()), "revision": 2, "text": SAMPLE}
        assert client.post(INTAKE, json=item).status_code == 422


def test_probe_does_not_save_or_read_materials(tmp_path):
    requests = []

    def handler(request):
        requests.append(request)
        return reply()

    with open_client(tmp_path, handler) as client:
        local = FORM | {
            "api_key": None,
            "provider": "custom",
            "base_url": "http://127.0.0.1:1234/v1/chat/completions",
        }
        probe = client.post(SETTINGS + "/test", json=local)
        assert probe.status_code == 200 and "81" in probe.text
        assert client.get(SETTINGS).json()["profile"] is None
        assert client.put(SETTINGS, json=local).status_code == 200
        assert client.get(WORK).json()["jobs"] == []
        content = b"private resume bytes"
        for _ in range(2):
            response = client.post(
                "/api/v1/files", data={"kind": "resume"}, files={"file": ("notes.txt", content)}
            )
            assert response.status_code == 200
        items = response.json()["files"]
        assert sorted(x["version"] for x in items) == [1, 2]
        document = client.get("/api/v1/files/" + items[0]["id"])
        assert document.content == content
        assert "attachment" in document.headers["content-disposition"]
        job = {"company": "海盐", "title": "测试", "operation_id": str(uuid4())}
        view = client.post("/api/v1/jobs", json=job).json()
        assert client.post("/api/v1/jobs", json=job).json() == view
        assert len(requests) == 1
        assert client.post(SETTINGS + "/test", json=local | {"revision": 1}).status_code == 200
    assert len(requests) == 2
    assert requests[0].content == requests[1].content
    assert str(requests[0].url) == "http://127.0.0.1:1234/v1/chat/completions"
    assert "authorization" not in requests[0].headers
    assert content not in requests[0].content


def test_reject_address_changes_and_redact_inputs(tmp_path):
    with open_client(tmp_path, lambda req: pytest.fail("不能发送")) as client:
        for patch in [
            {"base_url": "https://example.org/v1"},
            {"provider": "custom", "base_url": "http://example.org/v1"},
            {"provider": "custom", "base_url": "https://a:b@example.org/v1"},
            {"provider": "custom", "base_url": "https://example.org/v1?api_key=" + FORM["api_key"]},
            {"api_key": "\n" + FORM["api_key"] + " not valid"},
            {"persistent": True},
        ]:
            result = client.put(SETTINGS, json=FORM | patch)
            assert result.status_code == 422
            assert FORM["api_key"] not in result.text
            assert client.get(SETTINGS).json()["profile"] is None


@pytest.mark.parametrize("status", [401, 429, 503, 307, 200])
def test_no_auto_retry_or_forwarded_response(tmp_path, status):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            status, headers={"location": "https://other.invalid"}, text="sensitive-error"
        )

    with open_client(tmp_path, handler) as client:
        assert client.put(SETTINGS, json=FORM).status_code == 200
        item = {"task_id": str(uuid4()), "revision": 1, "text": SAMPLE}
        failed = client.post(INTAKE, json=item)
        assert failed.json()["task"]["status"] == "failed"
        assert failed.json()["jobs"] == []
        assert "sensitive-error" not in failed.text
        assert client.post(INTAKE, json=item).json() == failed.json()
        assert len(requests) == 1


def test_private_address_not_reached():
    request = httpx.Request("POST", "https://192.168.10.20/v1/chat/completions")
    with pytest.raises(UnsafeTarget):
        asyncio.run(pinned_request(request))
