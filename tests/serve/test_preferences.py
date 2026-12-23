"""Local setup and privacy regressions. No external provider or personal profile."""

import sys

import pytest
from starlette.exceptions import HTTPException
from starlette.testclient import TestClient

from misaka.config import home
from misaka.core.auth_storage import AuthStorage
from misaka.serve import preferences
from misaka.serve.app import ServeConfig, create_app

SETUP = "/api/v1/setup"
KEY = "sk-misaka-no-network-test"
STEP = {"provider": "step5-air", "model": "step-5", "storage": "system", "apiKey": KEY}


@pytest.fixture
def client(monkeypatch):
    for key in ("STEP_5_API", "DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    app = create_app(ServeConfig(port=8764))
    with TestClient(app, base_url=app.state.origin, headers={"Origin": app.state.origin}) as c:
        token = c.post("/api/pair", json={"code": app.state.auth.issue_code()}).json()["token"]
        c.headers.update({"Authorization": f"Bearer {token}"})
        yield c


def project(client, name):
    response = client.post("/api/v1/workspaces", json={"name": name})
    return response.json()["id"]


@pytest.mark.skipif(sys.platform != "win32", reason="Native user DPAPI")
async def test_step_uses_system_protection_and_never_echoes_credentials(client, monkeypatch):
    from types import SimpleNamespace

    from misaka.core.model_runtime import ModelRuntime
    from misaka.core.setup_actions import inspect_setup

    async def probe(self, model, context, options):
        assert options.apiKey == KEY and options.maxRetries == 0
        return SimpleNamespace(stopReason="stop", content=[SimpleNamespace(text="OK", type="text")])
    monkeypatch.setattr(ModelRuntime, "completeSimple", probe)
    verified = client.post(SETUP + "/model/verify", json=STEP)
    assert verified.json() == {"verified": True}
    assert not home.path("auth").exists()
    res = client.post(SETUP + "/apply", json=STEP)
    assert res.status_code == 200 and res.json()["configured"]
    assert KEY not in res.text + home.path("auth").read_text(encoding="utf8")
    assert (await AuthStorage.create().read("step5-air")).key == KEY
    old = next(p for p in res.json()["providers"] if p["id"] == "step5-air")
    change = {"provider": "step5-air", "credentialRevision": old["credentialRevision"]}
    rotated = client.post(SETUP + "/apply", json={**STEP, "apiKey": KEY + "2"})
    assert rotated.status_code == 200
    assert (await AuthStorage.create().read("step5-air")).key == KEY + "2"
    assert client.post(SETUP + "/remove", json=change).status_code == 409
    new = next(p for p in rotated.json()["providers"] if p["id"] == "step5-air")
    assert new["credentialStorage"] == "system"
    result = client.post(SETUP + "/remove", json={**change, "credentialRevision": new["credentialRevision"]})
    assert result.status_code == 200 and KEY not in result.text
    assert not (await inspect_setup()).configured


def test_project_preferences_are_scoped_and_fail_closed(client, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", KEY)
    a, b = project(client, "甲"), project(client, "乙")
    before = client.get(SETUP + "?workspaceId=" + a).json()
    path = SETUP + "/preferences"
    global_settings = {"scope": "app", "revision": 0, "workspaceId": a,
                       "values": {"limit": 4, "mode": "deep"}}
    assert client.post(path, json=global_settings).status_code == 200
    data = {"scope": "project", "workspaceId": a, "revision": 0,
            "values": {"limit": 10, "localOnly": True, "model": "deepseek/deepseek-flash"}}
    changed = client.post(path, json=data)
    assert changed.status_code == 200
    current = changed.json()
    assert current["preferences"]["limit"] == 4
    assert current["preferences"]["mode"] == "deep" and current["preferences"]["localOnly"]
    assert current["provider"] == "deepseek" and current["model"] == "deepseek-flash"
    assert current["coordinatorModel"] == "deepseek/deepseek-flash"
    assert KEY not in changed.text
    assert client.post(path, json=data).status_code == 409
    other = client.get(SETUP + "?workspaceId=" + b).json()
    assert other["model"] == before["model"] and not other["preferences"]["localOnly"]
    assert other["preferences"]["limit"] == 4
    with pytest.raises(HTTPException):
        preferences.enforce_research(a, {"limit": 1})
    with pytest.raises(HTTPException):
        preferences.enforce_research(b, {"limit": 5})
    preferences.enforce_research(b, {"limit": 4})
    preferences.enforce_research(a, {"practice": True})
    assert client.post(path, json={**data, "revision": 1, "values": {}}).status_code == 200
    assert not preferences.effective(a).localOnly


def test_unavailable_vault_never_falls_back_to_plaintext(client, monkeypatch):
    from misaka.core import system_vault
    def fail(*args):
        raise system_vault.StoreUnavailable
    monkeypatch.setattr(system_vault, "protect", fail)
    result = client.post(SETUP + "/apply", json=STEP)
    assert result.status_code == 400 and KEY not in result.text
    assert not home.path("settings").exists()
    assert not home.path("auth").exists() or KEY not in home.path("auth").read_text(encoding="utf8")


def test_no_arbitrary_project_or_credential_input(client):
    a = project(client, "real")
    for values in ({"limit": -1}, {"model": "other/stolen"}, {"apiKey": KEY},
                   {"roles": {"unknown": "deepseek/deepseek-flash"}}):
        response = client.post(SETUP + "/preferences", json={
            "workspaceId": a, "scope": "project", "revision": 0, "values": values})
        assert response.status_code == 400 and KEY not in response.text
    assert client.get(SETUP + "?workspaceId=bad").status_code >= 400
    assert not home.path("auth").exists()


def test_compatible_destination_is_isolated_by_gateway_and_validated(client):
    path = SETUP + "/compatible"
    first = {"name":"我的兼容模型", "baseUrl":"https://example.test/v1", "model":"qwen",
             "contextWindow":16384, "maxOutput":4096, "supportsEffort":True}
    def register(**override):
        return client.post(path, json={"action":"register", "destination":{**first, **override}})
    assert register(baseUrl="http://example.test/v1").status_code == 400
    assert register(baseUrl="https://x:y@example.test/v1").status_code == 400
    assert register(baseUrl="https://example.test/v1?token=abc").status_code == 400
    assert register(localWithoutKey=True).status_code == 400
    reg = register()
    assert reg.status_code == 200, reg.text
    pid = reg.json()["provider"]
    second = register(baseUrl="https://another.test/v1").json()["provider"]
    assert second != pid
    setup = client.get(SETUP + "?scope=desktop").json()
    assert setup["modelCapabilities"][pid + "/qwen"]["contextWindow"] == 16384
    assert setup["modelCapabilities"][pid + "/qwen"]["levels"] == ["low", "medium", "high"]
    assert client.post(path, json={"action":"remove", "provider":pid}).status_code == 200
    assert pid not in client.get(SETUP).text
    assert second in client.get(SETUP).text
