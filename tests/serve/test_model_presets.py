import json
from types import SimpleNamespace

import pytest

from misaka.config import home
from misaka.core import setup_actions
from misaka.core.moa import provider
from misaka.serve import preferences
from tests.serve.test_desk import Desk, browser

URL = "/api/v1/setup/model-presets"


def test_malformed_legacy_fields_require_a_new_preset(user):
    c, _ = user
    original = json.dumps(
        {"moa": {"presets": {"legacy": {"reference_models": "[invalid"}}}}
    )
    settings = home.path("settings")
    settings.write_text(original, encoding="utf8")
    snapshot = c.get(URL).json()
    result = c.post(
        URL,
        json={
            "action": "edit",
            "revision": snapshot["revision"],
            "name": "legacy",
            "aggregator": "local/a",
            "advisors": [{"model": "local/b"}],
        },
    )
    assert result.status_code == 409
    assert settings.read_text(encoding="utf8") == original


@pytest.fixture
def user(tmp_path, monkeypatch):
    folder = tmp_path / "desktop"
    folder.mkdir()
    monkeypatch.setenv(home.ENV_HOME, str(folder))

    async def inspect():
        return SimpleNamespace(
            providers=[
                SimpleNamespace(id="local", models=["a", "b", "c"], hasCredential=True),
                SimpleNamespace(id="off", models=["d"], hasCredential=False),
            ],
            sisters=["reader", "verifier"],
        )

    monkeypatch.setattr(setup_actions, "inspect_setup", inspect)
    with browser(tmp_path / "state") as c:
        d = Desk(c)
        yield c, d.id


def test_edit_preserves_native_options_and_stale_rejected(user):
    c, wid = user
    home.path("settings").write_text(
        json.dumps(
            {
                "unrelated": "kept",
                "moa": {
                    "default_preset": "one",
                    "privacy_filter": "full",
                    "trace_dir": "private-dir",
                    "presets": {
                        "one": {
                            "aggregator": {
                                "provider": "local",
                                "model": "a",
                                "reasoning_effort": "low",
                            },
                            "reference_models": [
                                {
                                    "provider": "local",
                                    "model": "b",
                                    "max_tokens": 128,
                                    "enabled": False,
                                }
                            ],
                            "fanout": "every_n:3",
                            "reference_timeout": 42.5,
                            "future": "untouched",
                        }
                    },
                },
            }
        ),
        encoding="utf8",
    )
    snapshot = c.get(URL)
    assert snapshot.status_code == 200, snapshot.text
    assert "private-dir" not in snapshot.text
    payload = {
        "action": "edit",
        "revision": snapshot.json()["revision"],
        "name": "one",
        "aggregator": "local/c",
        "advisors": [{"model": "local/b", "enabled": True, "original": 0}],
    }
    changed = c.post(URL, json=payload)
    assert changed.status_code == 200, changed.text
    assert c.post(URL, json=payload).status_code == 409
    persisted = json.loads(home.path("settings").read_text(encoding="utf8"))
    before = provider.raw_moa_config()["presets"]["one"]
    assert (
        persisted["unrelated"] == "kept"
        and persisted["moa"]["trace_dir"] == "private-dir"
    )
    assert before["reference_models"][0]["max_tokens"] == 128
    assert (
        before["aggregator"]["reasoning_effort"] == "low"
        and before["aggregator"]["model"] == "c"
    )
    assert before["fanout"] == "every_n:3" and before["reference_timeout"] == 42.5
    assert before["future"] == "untouched"
    assert provider.load_moa_config()["presets"]["one"]["reference_models"][0][
        "enabled"
    ]
    assert not preferences.read(wid)["project"]["values"]


def test_new_default_and_apply_only_as_draft(user, monkeypatch):
    c, wid = user
    initial = c.get(URL).json()
    req = {
        "action": "create",
        "name": "proof",
        "revision": initial["revision"],
        "aggregator": "local/a",
        "advisors": [
            {"model": "local/b"},
            {"model": "local/c"},
            {"model": "off/d", "enabled": False},
        ],
    }
    assert c.post(URL, json={**req, "aggregator": "moa/one"}).status_code == 409
    saved = c.post(URL, json=req)
    assert saved.status_code == 200, saved.text
    assert saved.json()["default"] == initial["default"]
    result = c.post(
        URL,
        json={
            "action": "default",
            "revision": saved.json()["revision"],
            "name": "proof",
        },
    )
    assert result.status_code == 200, result.text
    assert provider.resolve_moa_preset()[0] == "proof"
    confirm = {
        "action": "prepare",
        "revision": result.json()["revision"],
        "name": "proof",
        "workspaceId": wid,
        "members": ["reader", "verifier"],
    }
    assert c.post(URL, json=confirm).json() == {
        "roles": {"last_order": "local/a", "reader": "local/b", "verifier": "local/c"},
        "calls": 0,
    }
    assert not preferences.read(wid)["project"]["values"]
    assert (
        c.post(URL, json={**confirm, "members": ["reader", "reader"]}).status_code
        == 409
    )
    monkeypatch.setattr(
        preferences, "effective", lambda _: preferences.Values(localOnly=True)
    )
    assert c.post(URL, json=confirm).status_code == 409
    auth = c.app.state.auth
    token = auth.exchange(auth.issue_code())
    assert c.get(URL, headers={"Authorization": "Bearer " + token}).status_code == 403
