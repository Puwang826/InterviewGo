"""桌宠授权只在进程内的测试工作区发生，无实际浏览器、端口或系统凭据。"""

import re

import pytest
from starlette.websockets import WebSocketDisconnect

from app import bridge
from tests.test_models import SETTINGS, open_client

PATH = "/api/v1/bridge"
EXT = {"Origin": "chrome-extension://" + "a" * 32}


def no_model(_):
    pytest.fail("No model call is permitted while connecting the extension")


@pytest.fixture
def client(tmp_path):
    with open_client(tmp_path, no_model) as c:
        result = c.put(
            SETTINGS,
            json={
                "provider": "custom",
                "model": "pet-test",
                "base_url": "http://127.0.0.1:18316/v1",
                "revision": 0,
            },
        )
        assert result.is_success
        yield c


def connect(client, headers=EXT):
    return client.websocket_connect(PATH + "/connect", headers=headers)


def closed(ws):
    with pytest.raises(WebSocketDisconnect):
        ws.receive_json()


def test_cannot_request_connection_before_configuration(tmp_path):
    with open_client(tmp_path, no_model) as c:
        with pytest.raises(WebSocketDisconnect), connect(c):
            pytest.fail("not configured")


def test_reject_untrusted_origins_and_browser_cannot_approve(client):
    pairing = client.app.state.pairing
    for headers in (
        {},
        {"Origin": "null"},
        {"Origin": "https://jobs.example"},
        {"Origin": "chrome-extension://" + "q" * 32},
    ):
        with pytest.raises(WebSocketDisconnect), connect(client, headers):
            pytest.fail("untrusted")
    assert pairing.pending() is None
    with connect(client) as ws:
        code = ws.receive_json()["code"]
        assert pairing.pending() == code
        ws.send_json({"approve": code})
        closed(ws)
    assert not pairing.status()["connected"]
    assert not pairing.decide(code, True)


def test_approve_once_live_socket_only_no_access_to_business_data(client):
    pairing = client.app.state.pairing
    legacy_code = client.post(PATH + "/code").json()["code"]
    with connect(client) as ws:
        initial = ws.receive_json()
        code = pairing.pending()
        assert re.fullmatch(r"[0-9]{4}", code)
        assert initial == {"code": code}
        assert not pairing.token
        assert client.get(PATH).json() == {"connected": False}
        assert not pairing.decide("wrong", True)
        assert pairing.decide(code, True)
        assert not pairing.decide(code, True)
        token = ws.receive_json()["token"]
        assert token == pairing.token and len(token) >= 40
        closed(ws)
    assert pairing.pending() is None
    assert pairing.desktop_only and pairing.status()["connected"]
    assert client.post(PATH + "/code").status_code == 409
    assert client.post(PATH + "/pair", json={"code": legacy_code}, headers=EXT).status_code == 403
    for headers in (EXT, {}):
        auth = headers | {"Authorization": "Bearer " + token}
        for resource in ("pipeline", "workspace", "library", "bridge/context", "settings", "prep"):
            assert client.get("/api/v1/" + resource, headers=auth).status_code == 403
        for resource in ("pipeline/save", "advice/preview", "advice/run", "bridge/code"):
            assert client.post("/api/v1/" + resource, json={}, headers=auth).status_code == 403
    with client.websocket_connect(PATH + "/desktop", headers=EXT) as reader:
        reader.send_text(token)
        assert reader.receive_text() == "ready"
        assert client.delete(PATH).is_success
        reader.send_text("ping")
        closed(reader)
    assert not pairing.token and pairing.pending() is None


def test_new_request_replaces_prior_request_without_accepting_stale_click(client):
    pairing = client.app.state.pairing
    with connect(client) as first:
        stale = first.receive_json()["code"]
        with connect(client, {"Origin": "chrome-extension://" + "b" * 32}) as second:
            wanted = second.receive_json()["code"]
            assert stale != wanted
            assert not pairing.decide(stale, True)
            closed(first)
            assert pairing.decide(wanted, False)
            closed(second)
    assert not pairing.status()["connected"]
    assert not pairing.decide(wanted, True)


def test_local_revoke_and_aborted_request_cannot_leave_an_approval(client):
    pairing = client.app.state.pairing
    with connect(client) as ws:
        code = ws.receive_json()["code"]
        pairing.revoke()
        closed(ws)
    assert not pairing.decide(code, True)
    with connect(client) as ws:
        code = ws.receive_json()["code"]
    assert not pairing.decide(code, True)
    assert not pairing.token


def test_request_expires_without_issuing_a_token(client, monkeypatch):
    monkeypatch.setattr(bridge, "APPROVAL_SECONDS", 0.04)
    with connect(client) as ws:
        code = ws.receive_json()["code"]
        closed(ws)
    pairing = client.app.state.pairing
    assert not pairing.decide(code, True)
    assert pairing.pending() is None and not pairing.token
