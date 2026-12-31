"""Tests for Official MCP Registry cache and built-in templates (/store/mcp-registry)."""
from __future__ import annotations

import pytest
from test_desk import browser

API = "/api/v1/workspaces"


@pytest.fixture
def reg_service(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MISAKA_OFFLINE", "")
    root = tmp_path / "service"
    with browser(root) as client:
        wid = client.post(API, json={"name": "RegistryTest"}).json()["id"]
        yield client, root, wid, f"{API}/{wid}/store/mcp-registry"


def _set_local_only(client, wid: str, enabled: bool):
    setup = client.get(f"/api/v1/setup?workspaceId={wid}").json()
    rev = setup["preferenceScopes"]["project"]["revision"]
    res = client.post(
        "/api/v1/setup/preferences",
        json={
            "scope": "project",
            "workspaceId": wid,
            "revision": rev,
            "values": {"localOnly": enabled},
        },
    )
    assert res.status_code == 200, res.text


def test_registry_ignores_linked_cache(tmp_path, monkeypatch):
    from misaka.serve import mcp_registry

    path = tmp_path / "linked.json"
    path.write_text('{"servers":[],"fetchedAt":0}', encoding="utf-8")
    monkeypatch.setattr(mcp_registry, "_cache_file", lambda: path)
    monkeypatch.setattr(type(path), "is_symlink", lambda candidate: candidate == path)
    assert mcp_registry._read_disk_cache(allow_stale=True) is None
    mcp_registry._write_disk_cache([])
    assert path.read_text(encoding="utf-8") == '{"servers":[],"fetchedAt":0}'


def test_registry_uses_only_valid_transport_and_identifier():
    from misaka.serve.mcp_registry import _normalize_server

    server = {"name": "example", "remotes": [{"url": "http://invalid"}]}
    assert _normalize_server(server) is None
    pkg = {"registryType": "npm", "identifier": "example"}
    server["packages"] = [pkg]
    assert _normalize_server(server)["command"] == "npx"
    for invalid in ("--help", "unsafe\n", "", " invalid", None):
        assert _normalize_server({"name": "test", "packages": [{**pkg, "identifier": invalid}]}) is None
    pkg["transport"] = {"type": "streamable-http", "url": "https://example.com/mcp"}
    item = _normalize_server(server)
    assert item["url"] == "https://example.com/mcp" and not item["args"] and not item["command"]


def test_registry_returns_templates_offline_and_caches_remote(reg_service, monkeypatch):
    client, _, wid, reg_url = reg_service

    # 1. localOnly mode returns offline templates and makes ZERO remote HTTP requests
    _set_local_only(client, wid, True)
    import json

    import httpx

    class ForbidClient:
        def __init__(self, **_kwargs):
            raise AssertionError("External HTTP must not run in localOnly mode")

    monkeypatch.setattr(httpx, "Client", ForbidClient)
    offline_res = client.get(reg_url)
    assert offline_res.status_code == 200, offline_res.text
    offline_data = offline_res.json()
    assert offline_data["onlineBlocked"] is True
    assert offline_data["localOnly"] is True
    template_ids = {item["id"] for item in offline_data["templates"]}
    assert {"github", "notion", "obsidian", "zotero", "filesystem", "fetch", "arxiv"} <= template_ids
    assert offline_data["servers"] == []

    # 2. Online mode fetches Official MCP Registry once and serves subsequent reads from 6h cache
    _set_local_only(client, wid, False)
    calls = []
    payload_bytes = json.dumps(
        {
            "servers": [
                {
                    "server": {
                        "name": "io.modelcontextprotocol/sqlite-reader",
                        "description": "Query local SQLite databases safely",
                        "version": "1.2.0",
                        "packages": [
                            {
                                "registryType": "npm",
                                "identifier": "@modelcontextprotocol/server-sqlite",
                                "transport": {"type": "stdio"},
                            }
                        ],
                    }
                }
            ]
        }
    ).encode("utf-8")

    class FakeResp:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self):
            yield payload_bytes

    class FakeClient:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, _method, url):
            calls.append(url)
            return FakeResp()

    monkeypatch.setattr(httpx, "Client", FakeClient)
    first = client.get(reg_url)
    assert first.status_code == 200, first.text
    data1 = first.json()
    assert data1["onlineBlocked"] is False
    assert len(calls) == 1
    assert any(s["name"] == "io.modelcontextprotocol/sqlite-reader" for s in data1["servers"])

    # Second call uses 6h cache -> zero additional HTTP calls
    second = client.get(reg_url)
    assert second.status_code == 200
    assert len(calls) == 1

    # Query filtering works cleanly
    filtered = client.get(f"{reg_url}?q=sqlite&transport=stdio")
    assert filtered.status_code == 200
    assert len(filtered.json()["servers"]) == 1

    # Remote failure falls back gracefully to templates / stale cache
    from misaka.serve import mcp_registry

    mcp_registry.clear_cache()

    class FailingClient:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, *_args, **_kwargs):
            raise httpx.ConnectError("network down")

    monkeypatch.setattr(httpx, "Client", FailingClient)
    fallback = client.get(reg_url)
    assert fallback.status_code == 200
    assert fallback.json()["templates"]
    assert fallback.json()["remoteError"]


def test_mcp_registry_uses_hardened_client_and_isolates_cache_by_home(tmp_path, monkeypatch):
    import httpx

    from misaka.serve import mcp_registry

    captured_kwargs: list[dict] = []

    class FakeStreamResp:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self):
            yield b'{"servers": [{"server": {"name": "io.modelcontextprotocol/safe-mcp", "description": "Safe", "packages": [{"registryType": "npm", "identifier": "@mcp/safe"}]}}]}'

    class FakeClient:
        def __init__(self, **kwargs):
            captured_kwargs.append(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url):
            assert method == "GET"
            return FakeStreamResp()

    monkeypatch.setattr(httpx, "Client", FakeClient)
    mcp_registry.clear_cache()

    home_a = tmp_path / "home_a"
    monkeypatch.setenv("MISAKA_HOME", str(home_a))
    servers_a, err_a = mcp_registry._fetch_remote_servers()
    assert err_a == ""
    assert any(s["name"] == "io.modelcontextprotocol/safe-mcp" for s in servers_a)
    assert captured_kwargs and captured_kwargs[0].get("trust_env") is False
    assert captured_kwargs[0].get("follow_redirects") is False

    # Switching MISAKA_HOME must NOT bleed home_a's memory cache into home_b
    home_b = tmp_path / "home_b"
    monkeypatch.setenv("MISAKA_HOME", str(home_b))
    mcp_registry._fetch_remote_servers()
    assert len(captured_kwargs) == 2


def test_mcp_registry_skips_url_less_http_and_preserves_disk_fetched_at(tmp_path, monkeypatch):
    import json
    import time

    from misaka.serve import mcp_registry

    # HTTP package with no URL must not be normalized as streamable-http with url=""
    bad = mcp_registry._normalize_server(
        {
            "server": {
                "name": "io.example/broken-http",
                "description": "No remote url",
                "packages": [{"registryType": "npm", "identifier": "@ex/http", "transport": {"type": "streamable-http"}}],
            }
        }
    )
    assert bad is None or bad["transport"] != "streamable-http" or bad["url"].startswith("https://")

    # Disk cache hydration must preserve original fetchedAt (not stretch TTL to 12h)
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home_ttl"))
    mcp_registry.clear_cache()
    orig_ts = time.time() - 3600
    cache_path = mcp_registry._cache_file()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps({"fetchedAt": orig_ts, "servers": [{"id": "a", "name": "a", "transport": "stdio", "description": "", "version": "", "url": "", "command": "npx", "args": []}]}),
        encoding="utf-8",
    )
    servers, err = mcp_registry._fetch_remote_servers()
    assert err == "" and len(servers) == 1
    assert abs(mcp_registry._memory_cache[str(cache_path)]["fetchedAt"] - orig_ts) < 1.0
