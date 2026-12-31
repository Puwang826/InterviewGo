"""三档权限在真实设置、HTTP 入口与模型传输边界的一致性。全程临时库与模拟接口。"""

from uuid import uuid4

import pytest

from app.models.catalog import SettingsConflict, SettingsError, SettingsInput
from app.pet_actions import PetActions
from app.pet_query import PetQuery
from app.workspace.store import JobInputError
from tests.test_daily_memory import status
from tests.test_desk_autonomy import ACCESS, grant
from tests.test_intake_review import JOBS, TASKS, seed
from tests.test_intake_review import grant as assessment_grant
from tests.test_models import FORM, INTAKE, SETTINGS, WORK, Vault, open_client, reply

MODES = SETTINGS + "/permissions"


def change(c, mode, code=200, **override):
    current = c.get(SETTINGS).raise_for_status().json()
    body = dict(
        mode=mode,
        revision=current["permission_revision"],
        model_revision=current["model_revision"],
        confirm=True,
    )
    result = c.post(MODES, json=body | override)
    assert result.status_code == code, result.text
    return result.json()


def never(_):
    pytest.fail("未经授权的请求进入传输层")


def test_first_local_no_model_persists_and_cannot_be_overwritten_by_stale_tab(tmp_path):
    with open_client(tmp_path, never) as c:
        for bad in (False, 1, "true"):
            change(c, "local", 422, confirm=bad)
        change(c, "auto", 422)
        after = change(c, "local")
        assert after["profile"] is None and after["profiles"] == []
        assert after["model_revision"] == 0 and after["permission_revision"] == 1
        change(c, "local", 409, revision=0)
        c.post(
            JOBS, json=dict(operation_id=str(uuid4()), company="溪田", title="编辑")
        ).raise_for_status()
    with open_client(tmp_path, never) as c:
        assert c.get(SETTINGS).json() == after
        assert c.get(WORK).json()["jobs"][0]["company"] == "溪田"
        assert not c.get(ACCESS).json()["enabled"] and not status(c)["enabled"]
        assert c.post(SETTINGS + "/test", json=FORM).status_code == 422
        assert c.put(SETTINGS, json=FORM).json()["agent_mode"] == "local"
        change(c, "auto", 409, model_revision=0)
        assert c.post(SETTINGS + "/test", json=FORM | dict(revision=1)).status_code == 422
        assert change(c, "ask")["profile"]["revision"] == 2


def test_local_revokes_old_offers_cloud_probe_and_already_bound_connections(tmp_path):
    with open_client(tmp_path, never) as c:
        data = seed(c)
        current = c.put(SETTINGS, json=FORM | dict(revision=1)).raise_for_status().json()
        assert current["profile"]["revision"] == 2
        state = c.app.state
        settings = state.services.settings
        chat = state.services.chat
        ticket = assessment_grant(c, data)
        pet = PetQuery(state)
        offer = c.portal.call(pet.preview, "怎么准备面试？")
        active = settings.active(2)
        assert active is settings.active(2)
        test = settings.preview(SettingsInput(**(FORM | dict(revision=2))))
        change(c, "local")
        for connection in (active, test):
            with pytest.raises(SettingsConflict):
                c.portal.call(chat.extract, connection, "旧预览")
        with pytest.raises(SettingsError):
            c.portal.call(pet.send, offer)
        with pytest.raises(SettingsError):
            c.portal.call(pet.preview, "仅在本机")
        with pytest.raises(JobInputError, match="禁止上传"):
            PetActions(state)._preview_scope({})
        assert c.post(TASKS + "/run", json=ticket).status_code == 409
        assert c.post(TASKS + "/preview", json=data).status_code == 422
        assert (
            c.post(INTAKE, json=dict(task_id=str(uuid4()), text="记录", revision=3)).status_code
            == 422
        )
        change(c, "ask")
        with pytest.raises(SettingsConflict):
            c.portal.call(chat.extract, active, "不能复用")
        assert len(c.get(WORK).json()["jobs"]) == 1


def test_loopback_allowed_while_cloud_is_disabled(tmp_path):
    calls = []

    def mock(request):
        calls.append(request.url.host)
        return reply()

    with open_client(tmp_path, mock) as c:
        change(c, "local")
        for address in ("http://127.0.0.1:9000", "http://localhost", "http://[::1]"):
            form = dict(provider="custom", base_url=address, revision=0, model="offline")
            c.post(SETTINGS + "/test", json=form).raise_for_status()
        assert calls == ["127.0.0.1", "localhost", "::1"]
        c.put(SETTINGS, json=form).raise_for_status()
        assert c.get(SETTINGS).json()["agent_mode"] == "local"
        assert c.post(SETTINGS + "/test", json=FORM | dict(revision=1)).status_code == 422
        assert len(calls) == 3


def test_existing_custom_grant_preserved_auto_bound_to_model(tmp_path):
    vault = Vault()
    with open_client(tmp_path, never, vault) as c:
        c.put(SETTINGS, json=FORM | dict(persistent=True)).raise_for_status()
        access = grant(c, "prep", calls=2)
        assert c.get(SETTINGS).json()["agent_mode"] == "custom"
    with open_client(tmp_path, never, vault) as c:
        assert c.get(ACCESS).json() == access
        after = change(c, "auto")
        assert after["agent_mode"] == "auto" and status(c)["enabled"]
    with open_client(tmp_path, never, vault) as c:
        assert c.get(SETTINGS).json() == after
        assert c.get(ACCESS).json()["enabled"] and status(c)["enabled"]
        new = c.put(SETTINGS, json=FORM | dict(revision=after["model_revision"], model="later"))
        assert new.raise_for_status().json()["agent_mode"] == "custom"
        assert not c.get(ACCESS).json()["enabled"] and not status(c)["enabled"]


def test_failure_to_switch_rolls_back_settings_and_grants(tmp_path, monkeypatch):
    with open_client(tmp_path, never) as c:
        c.put(SETTINGS, json=FORM).raise_for_status()
        access = grant(c, "calendar")
        before = c.get(SETTINGS).json()

        async def fail(*_):
            raise SettingsError("模拟回滚")

        monkeypatch.setattr(c.app.state.daily_memory, "apply_mode", fail)
        change(c, "local", 422)
        assert c.get(SETTINGS).json() == before and c.get(ACCESS).json() == access
        assert not c.app.state.services.settings.changing_permissions
