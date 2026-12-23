"""Desktop onboarding uses the native Misaka home, with all model calls intercepted."""

import json
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from misaka.config import home, profiles
from misaka.core import setup_actions
from misaka.core.auth_storage import AuthStorage
from misaka.core.model_runtime import ModelRuntime
from misaka.core.network import roster
from misaka.utils import atomic

SETUP = "/api/v1/setup"
CHANGE = {"provider": "deepseek", "model": "deepseek-flash"}
KEY = "sk-test-no-real-credential"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_OAUTH_TOKEN",
                 "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    refresh = ModelRuntime.refresh

    async def only_offline(self, options=None):
        assert options is not None and options.allowNetwork is False
        return await refresh(self, options)

    async def no_call(*args, **kwargs):
        pytest.fail("Only explicit verification may contact the model")

    monkeypatch.setattr(ModelRuntime, "refresh", only_offline)
    monkeypatch.setattr(ModelRuntime, "completeSimple", no_call)


@pytest.fixture
def client(tmp_path):
    from misaka.serve.app import ServeConfig, create_app

    app = create_app(ServeConfig(port=8765, root=tmp_path))
    with TestClient(app, base_url=app.state.origin, headers={"Origin": app.state.origin}) as c:
        token = c.post("/api/pair", json={"code": app.state.auth.issue_code()}).json()["token"]
        c.headers.update({"Authorization": f"Bearer {token}"})
        yield c


def seed(name, data):
    path = home.path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


async def test_inspect_is_read_only_and_offline():
    before = list(home.home().rglob("*"))
    status = await setup_actions.inspect_setup()
    assert not status.configured and not status.sisters
    assert set(home.home().rglob("*")) == set(before)
    providers = {item.id: item for item in status.providers}
    assert "deepseek-flash" in providers["deepseek"].models
    assert "gpt-4o-mini" in providers["openai"].models
    assert not providers["deepseek"].hasCredential


def test_partial_update_preserves_existing_profile(client):
    original = {
        "defaultProvider": "openai", "defaultModel": "gpt-4o-mini",
        "research": {"plan_approval": True, "token_cap": 700},
        "summary": {"model": "openai/gpt-4o-mini"},
        "myCustomSection": {"untouched": ["中文", 1]},
    }
    settings = seed("settings", original)
    other = {"type": "api_key", "key": "secret-other"}
    auth = seed("auth", {"openai": other, "deepseek": {"type": "api_key", "key": "old-key",
                                                       "env": {"region": "test"}}})
    role = home.path("roles_root") / "last_order"
    profiles.persist_role_default_model(role, "openai/gpt-4o", strict=True)
    pinned = home.path("settings", role).read_bytes()
    before = client.get(SETUP)
    assert before.json()["configured"]
    assert "secret-other" not in before.text and "old-key" not in before.text
    saved = client.post(SETUP + "/apply", json={**CHANGE, "apiKey": KEY})
    assert saved.status_code == 200
    assert KEY not in saved.text and "secret-other" not in saved.text
    assert saved.json()["configured"] and saved.json()["model"] == CHANGE["model"]
    assert saved.json()["coordinatorModel"] == "openai/gpt-4o"
    assert not saved.json()["sisters"]
    assert home.path("settings", role).read_bytes() == pinned
    assert json.loads(settings.read_text(encoding="utf-8")) == {
        **original, "defaultProvider": "deepseek", "defaultModel": CHANGE["model"]
    }
    assert json.loads(auth.read_text(encoding="utf-8")) == {
        "openai": other, "deepseek": {"type": "api_key", "key": KEY, "env": {"region": "test"}}
    }
    previous = auth.read_bytes()
    changed = client.post(SETUP + "/apply", json={**CHANGE, "model": "deepseek-v4-pro", "apiKey": ""})
    assert changed.json()["model"] == "deepseek-v4-pro"
    assert auth.read_bytes() == previous


@pytest.mark.parametrize("error", ["reply", "exception"])
def test_invalid_key_is_redacted(client, monkeypatch, caplog, capsys, error):
    async def rejected(*args):
        if error == "exception":
            raise RuntimeError(f"request failed with Authorization: {KEY}")
        return SimpleNamespace(stopReason="error", errorMessage=KEY)

    monkeypatch.setattr(ModelRuntime, "completeSimple", rejected)
    result = client.post(SETUP + "/model/verify", json={**CHANGE, "apiKey": KEY})
    assert result.status_code == 502 and result.json()["error"]
    captured = capsys.readouterr()
    assert KEY not in result.text + caplog.text + captured.out + captured.err
    assert not home.path("auth").exists() and not home.path("settings").exists()


def test_verification_is_one_tiny_request_and_does_not_save(client, monkeypatch):
    calls = []

    async def answer(self, model, context, options):
        calls.append((model.provider, model.id, options.apiKey, options.maxTokens, options.maxRetries))
        assert len(context.messages) == 1 and context.messages[0].content == "Reply with the single word OK."
        return SimpleNamespace(stopReason="stop", content=[SimpleNamespace(text=KEY)])

    monkeypatch.setattr(ModelRuntime, "completeSimple", answer)
    result = client.post(SETUP + "/model/verify", json={**CHANGE, "apiKey": KEY})
    assert result.json() == {"verified": True}
    assert calls == [("deepseek", "deepseek-flash", KEY, 16, 0)]
    assert not home.path("auth").exists() and not home.path("settings").exists()
    assert not client.get(SETUP).json()["configured"]


@pytest.mark.parametrize("change", [
    CHANGE, {**CHANGE, "model": "not-a-real-model", "apiKey": KEY},
    {**CHANGE, "apiKey": KEY, "baseUrl": "https://example.test"},
    {**CHANGE, "apiKey": "!echo " + KEY}, {**CHANGE, "apiKey": "$DEEPSEEK_API_KEY"},
    {**CHANGE, "apiKey": KEY + "\nAuthorization"}, {**CHANGE, "apiKey": [KEY]},
])
def test_invalid_setup_is_rejected_before_effects(client, change):
    for endpoint in ("/apply", "/model/verify"):
        result = client.post(SETUP + endpoint, json=change)
        assert result.status_code == 400 and KEY not in result.text
    assert not home.path("auth").exists() and not home.path("settings").exists()


@pytest.mark.parametrize("name", ["settings", "auth"])
def test_write_refusal_preserves_both_old_values(client, monkeypatch, name):
    model = {"defaultProvider": "openai", "defaultModel": "gpt-4o", "unrelated": 2}
    auth = {"deepseek": {"type": "api_key", "key": "secret-old"}}
    seed("settings", model)
    seed("auth", auth)
    write = atomic.write_text

    def denied(path, *args, **kwargs):
        if str(path) == str(home.path(name)):
            raise PermissionError(KEY)
        return write(path, *args, **kwargs)

    monkeypatch.setattr(atomic, "write_text", denied)
    result = client.post(SETUP + "/apply", json={**CHANGE, "apiKey": KEY})
    assert result.status_code == 403 and KEY not in result.text
    assert json.loads(home.path("settings").read_text(encoding="utf-8")) == model
    assert json.loads(home.path("auth").read_text(encoding="utf-8")) == auth


async def test_changed_key_survives_a_new_native_runtime():
    change = setup_actions.SetupChange(**CHANGE, apiKey=KEY)
    assert KEY not in repr(change) and KEY not in change.model_dump_json()
    status = await setup_actions.apply_setup(change)
    assert status.configured
    assert (await AuthStorage.create().read("deepseek")).key == KEY
    assert (await setup_actions.inspect_setup()).configured


def test_sisters_created_only_on_request_and_never_overwritten(client, monkeypatch):
    monkeypatch.setattr(roster, "_windows_elevated", lambda: False)
    assert client.get(SETUP).json()["sisters"] == []
    for sid, specialty in (("10032", "资料查证"), ("10033", "独立复核")):
        change = {"id": sid, "specialty": specialty}
        response = client.post(SETUP + "/sister", json=change)
        assert response.status_code == 200 and sid in response.json()["sisters"]
        assert client.post(SETUP + "/sister", json={"id": sid}).status_code == 409
        assert roster.describe(sid)[0] == specialty
        assert not profiles.pinned_model(home.path("profiles_root") / sid)
    assert client.post(SETUP + "/sister", json={"id": "../bad"}).status_code == 400
    assert client.get(SETUP).json()["sisters"] == ["10032", "10033"]


@pytest.mark.parametrize("name", ["settings", "auth"])
def test_broken_profile_is_never_overwritten(client, name):
    path = seed(name, {})
    broken = ('{"partial":"' + KEY).encode()
    path.write_bytes(broken)
    response = client.post(SETUP + "/apply", json={**CHANGE, "apiKey": KEY})
    assert response.status_code == 409 and KEY not in response.text
    assert path.read_bytes() == broken
    other = "settings" if name == "auth" else "auth"
    assert not home.path(other).exists()


def test_credential_is_reused_without_copying_from_environment(client, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", KEY)
    saved = client.post(SETUP + "/apply", json=CHANGE)
    assert saved.status_code == 200 and saved.json()["configured"]
    assert not home.path("auth").exists() and KEY not in saved.text
    assert KEY not in home.path("settings").read_text(encoding="utf-8")
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    assert not client.get(SETUP).json()["configured"]


def test_verify_does_not_send_or_execute_saved_command(client, monkeypatch):
    from misaka.core import resolve_config_value

    monkeypatch.setattr(resolve_config_value, "executeCommand", lambda cmd: pytest.fail("executed secret command"))
    seed("auth", {"deepseek": {"type": "api_key", "key": "!echo " + KEY}})
    result = client.post(SETUP + "/model/verify", json=CHANGE)
    assert result.status_code == 400 and KEY not in result.text


def test_elevated_session_cannot_silently_grant_write_access(client, monkeypatch):
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True)
    result = client.post(SETUP + "/sister", json={})
    assert result.status_code == 400
    assert not home.path("profiles_root").exists()


def test_validation_error_is_safe_to_format():
    with pytest.raises(ValueError) as invalid:
        setup_actions.SetupChange(**CHANGE, apiKey="$" + KEY)
    assert KEY not in str(invalid.value)


def test_cli_detects_credentials_even_when_optional_sdk_is_missing(monkeypatch):
    from misaka.cli import auth_overview, setup_wizard

    seed("settings", {"defaultProvider": "deepseek", "defaultModel": "deepseek-flash"})
    seed("auth", {"deepseek": {"type": "api_key", "key": KEY}})
    monkeypatch.setattr(auth_overview, "sdk_installed", lambda module: False)
    assert setup_wizard.configured_anywhere()


def test_default_sister_ids_follow_the_first_free_slot(client, monkeypatch):
    monkeypatch.setattr(roster, "_windows_elevated", lambda: False)
    for count, expected in enumerate((["10032"], ["10032", "10033"]), 1):
        result = client.post(SETUP + "/sister", json={"specialty": f"研究助理{count}"})
        status = result.json()
        assert status["sisters"] == expected
        assert status["sisterModels"] == {sid: f"{status['provider']}/{status['model']}" for sid in expected}


def test_cli_key_replacement_preserves_provider_environment(monkeypatch):
    from misaka.cli import setup_wizard

    auth = seed("auth", {"deepseek": {"type": "api_key", "env": {"REGION": "test"}, "key": "old"}})
    monkeypatch.setattr(setup_wizard, "prompt", lambda *args, **kwargs: KEY)
    monkeypatch.setattr(setup_wizard, "prompt_choice", lambda *args, **kwargs: 0)
    setup_wizard.Wizard()._enter_credential(SimpleNamespace(getProviders=list), AuthStorage.create(), "deepseek")
    assert json.loads(auth.read_text(encoding="utf-8"))["deepseek"] == {
        "type": "api_key", "key": KEY, "env": {"REGION": "test"}
    }


async def test_cancelled_default_flush_restores_model_and_preserves_old_key(monkeypatch):
    import asyncio

    original = {"defaultProvider": "openai", "defaultModel": "gpt-4o", "unrelated": 2}
    auth = {"deepseek": {"type": "api_key", "key": "secret-old"}}
    seed("settings", original)
    seed("auth", auth)
    entered, resume = asyncio.Event(), asyncio.Event()
    flush = setup_actions.SettingsManager.flush

    async def suspend(manager):
        if manager.writeQueue is not None:
            entered.set()
            await resume.wait()
        await flush(manager)

    monkeypatch.setattr(setup_actions.SettingsManager, "flush", suspend)
    saving = asyncio.create_task(setup_actions.apply_setup(setup_actions.SetupChange(**CHANGE, apiKey=KEY)))
    await asyncio.wait_for(entered.wait(), timeout=10)
    saving.cancel()
    resume.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(saving, timeout=10)
    assert json.loads(home.path("settings").read_text(encoding="utf8")) == original
    assert json.loads(home.path("auth").read_text(encoding="utf8")) == auth
