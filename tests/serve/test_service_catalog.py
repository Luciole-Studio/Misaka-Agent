"""Typed Web/MCP catalogs and the preview-confirm Web service."""


from misaka.core.web import config
from misaka.serve import service_catalog
from tests.serve.test_desk import browser

WEB_IDS = {
    "web.configure", "web.status", "web.set", "web.unset", "web.providers", "web.setup",
    "web.enable", "web.disable", "web.accounts", "web.login", "web.logout",
    "web.browser-status", "web.browser-providers", "web.browser-setup", "web.browser-install",
    "web.browser-connect", "web.browser-disconnect", "web.gateway-login", "web.gateway-logout",
    "web.gateway-status",
}


def test_web_twenty_and_mcp_are_separate_typed_catalogs():
    catalog = service_catalog.catalog()
    assert {item.id for item in catalog.web} == WEB_IDS
    assert catalog.coverage["web"].total == 20
    assert catalog.coverage["web"].supported == 11
    assert catalog.coverage["web"].restricted == 9
    assert catalog.coverage["mcp"].total == len(catalog.mcp) > 0
    assert catalog.coverage["web"].total != catalog.coverage["mcp"].total
    assert {item.id for item in catalog.providers} == {
        "github", "notion", "obsidian", "zotero", "folder", "generic"
    }
    for item in [*catalog.web, *catalog.mcp]:
        assert item.parameters is not None
        assert item.permission and item.recipients and item.guiPath
        assert item.executionMode and item.recovery and item.cost
    assert catalog.defaultAccess == "read-only"
    assert catalog.writeFlow == ["preview", "confirmation", "execute"]


def test_catalog_route_is_metadata_only(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    with browser(tmp_path / "service") as client:
        response = client.get("/api/v1/service-catalog")
        assert response.status_code == 200, response.text
        assert response.json()["coverage"]["web"]["total"] == 20
        assert "web" in response.json()["coverage"] and "mcp" in response.json()["coverage"]


def test_web_reads_are_local_and_zero_call(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    with browser(tmp_path / "service") as client:
        for path in ("/api/v1/web", "/api/v1/web/preview"):
            if path.endswith("preview"):
                response = client.post(path, json={"requestId": "providers", "action": "providers"})
            else:
                response = client.get(path)
            assert response.status_code == 200, response.text
            assert response.json()["calls"] == 0
        response = client.post(
            "/api/v1/web/preview", json={"requestId": "status", "action": "status"}
        )
        assert response.status_code == 200 and response.json()["calls"] == 0


def test_web_write_requires_preview_and_receipt_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    with browser(tmp_path / "service") as client:
        command = {"requestId": "set-backend", "action": "set", "key": "backend", "value": "tavily"}
        preview = client.post("/api/v1/web/preview", json=command)
        assert preview.status_code == 200, preview.text
        assert config.own_section().get("backend") is None
        digest = preview.json()["digest"]
        denied = client.post("/api/v1/web/execute", json={**command, "digest": "0" * 64})
        assert denied.status_code == 409
        first = client.post("/api/v1/web/execute", json={**command, "digest": digest})
        assert first.status_code == 200 and first.json()["state"] == "done"
        assert config.own_section()["backend"] == "tavily"
        again = client.post("/api/v1/web/execute", json={**command, "digest": digest})
        assert again.status_code == 200 and again.json()["state"] == "done"
        conflict = client.post(
            "/api/v1/web/preview", json={**command, "value": "exa"}
        )
        assert conflict.status_code == 409


def test_web_secret_preview_and_responses_never_echo_value(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    secret = "tvly-fixture-secret-value"
    monkeypatch.setenv("WEB_SECRET_REF", secret)
    with browser(tmp_path / "service") as client:
        command = {
            "requestId": "set-secret", "action": "set",
            "key": "env.TAVILY_API_KEY", "value": "env:WEB_SECRET_REF",
        }
        preview = client.post("/api/v1/web/preview", json=command)
        assert preview.status_code == 200, preview.text
        assert secret not in preview.text and preview.json()["value"] == "<redacted>"
        result = client.post(
            "/api/v1/web/execute", json={**command, "digest": preview.json()["digest"]}
        )
        assert result.status_code == 200, result.text
        assert secret not in result.text
        assert secret not in client.get("/api/v1/web").text
        assert config.provider_env("TAVILY_API_KEY") == secret
        raw = client.post(
            "/api/v1/web/preview",
            json={"requestId": "raw-secret", "action": "set", "key": "env.TAVILY_API_KEY", "value": secret},
        )
        assert raw.status_code == 400, raw.text


def test_web_login_returns_official_device_code_without_token(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from misaka.ai.auth.oauth.xai import xaiOAuth

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("MISAKA_OFFLINE", raising=False)

    async def fake_login(interaction, _options):
        interaction.notify(
            SimpleNamespace(type="device_code", verificationUri="https://auth.x.ai/device", userCode="ABCD-EFGH")
        )
        raise RuntimeError("fixture declined")

    monkeypatch.setattr(xaiOAuth, "login", fake_login)
    with browser(tmp_path / "service") as client:
        command = {"requestId": "login", "action": "login", "provider": "xai"}
        preview = client.post("/api/v1/web/preview", json=command)
        assert preview.status_code == 200, preview.text
        started = client.post(
            "/api/v1/web/execute", json={**command, "digest": preview.json()["digest"]}
        )
        assert started.status_code == 200, started.text
        assert started.json()["url"] == "https://auth.x.ai/device"
        assert started.json()["userCode"] == "ABCD-EFGH"
        assert started.json()["state"] == "waiting"
        status = client.post(
            "/api/v1/web/execute",
            json={"requestId": "login-status", "action": "login", "ticket": started.json()["ticket"]},
        )
        assert status.status_code == 200, status.text
        assert status.json()["state"] == "failed"
        assert "fixture declined" not in status.text


def test_web_restricted_browser_gateway_and_offline_login(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MISAKA_OFFLINE", "1")
    with browser(tmp_path / "service") as client:
        for action in ("browser-connect", "browser-install", "gateway-login", "gateway-status"):
            response = client.post(
                "/api/v1/web/preview", json={"requestId": action, "action": action}
            )
            assert response.status_code == 403, response.text
        login = client.post(
            "/api/v1/web/preview", json={"requestId": "login", "action": "login"}
        )
        assert login.status_code == 403
        assert client.get("/api/v1/web").status_code == 200
