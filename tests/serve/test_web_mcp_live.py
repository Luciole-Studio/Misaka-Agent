"""End-to-end acceptance against real loopback HTTP services and synthetic accounts."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from misaka.core.web import config
from misaka.serve import local_connectors
from tests.serve.web_mcp_live import LiveStack

WEB_IDS = {
    "web.configure", "web.status", "web.set", "web.unset", "web.providers", "web.setup",
    "web.enable", "web.disable", "web.accounts", "web.login", "web.logout",
    "web.browser-status", "web.browser-providers", "web.browser-setup", "web.browser-install",
    "web.browser-connect", "web.browser-disconnect", "web.gateway-login", "web.gateway-logout",
    "web.gateway-status",
}
RESTRICTED = {
    "web.browser-status", "web.browser-providers", "web.browser-setup", "web.browser-install",
    "web.browser-connect", "web.browser-disconnect", "web.gateway-login", "web.gateway-logout",
    "web.gateway-status",
}


@pytest.fixture
async def stack(request):
    evidence_root = os.environ.get("MISAKA_WEB_MCP_EVIDENCE")
    evidence = Path(evidence_root) / request.node.name.replace("/", "_") if evidence_root else None
    live = LiveStack(evidence_dir=evidence)
    await live.start()
    try:
        yield live
    finally:
        await live.stop()


async def post(stack: LiveStack, body: dict, expected: int = 200):
    response = await stack.client.post(stack.mcp_path, json=body)
    assert response.status_code == expected, response.text
    return response


async def web(stack: LiveStack, path: str, body: dict | None = None, expected: int = 200):
    response = await stack.client.post(path, json=body) if body is not None else await stack.client.get(path)
    assert response.status_code == expected, response.text
    return response


async def web_write(stack: LiveStack, command: dict):
    preview = await web(stack, "/api/v1/web/preview", command)
    assert preview.json()["state"] == "preview"
    denied = await web(stack, "/api/v1/web/execute", {**command, "digest": "0" * 64}, expected=409)
    assert "digest" not in denied.text
    executed = await web(stack, "/api/v1/web/execute", {**command, "digest": preview.json()["digest"]})
    assert executed.json()["state"] == "done"
    repeated = await web(stack, "/api/v1/web/execute", {**command, "digest": preview.json()["digest"]})
    assert repeated.json() == executed.json()
    conflict = await web(stack, "/api/v1/web/preview", {**command, "value": command.get("value", "") + "-changed"}, expected=409)
    assert conflict.status_code == 409
    stack.record(command["action"], {"preview": preview.json(), "execute": executed.json()})
    return executed.json()


async def connect_generic(stack: LiveStack, account: str, request_id: str):
    return await post(
        stack,
        {
            "action": "connectMcp",
            "account": account,
            "url": stack.fixtures["generic"],
            "token": "generic-fixture-" + account.removeprefix("generic-"),
            "requestId": request_id,
        },
    )


async def connect_notion(stack: LiveStack, account: str, request_id: str):
    started = await post(stack, {"action": "notionLogin", "account": account, "requestId": request_id})
    assert started.json()["url"].startswith(stack.mock.origin + "/authorize")
    callback = await stack.client.get(started.json()["url"], follow_redirects=True)
    assert callback.status_code == 200, callback.text
    poll = {"action": "notionStatus", "ticket": started.json()["ticket"]}
    for _ in range(30):
        reply = await post(stack, poll)
        if not reply.json().get("waiting"):
            return reply
        await asyncio.sleep(0.05)
    pytest.fail("Notion fixture authorization did not complete")


async def grant_role(stack: LiveStack, grant: str, request_id: str, access=("write",)):
    return await post(
        stack,
        {"action": "grantRole", "id": grant, "role": "author", "access": list(access), "requestId": request_id},
    )


async def confirm(stack: LiveStack, pending: dict, expected: int = 200):
    return await post(
        stack,
        {"action": "confirm", "id": pending["id"], "digest": pending["digest"]},
        expected=expected,
    )


async def test_web_twenty_reads_mutations_and_restrictions(stack: LiveStack):
    catalog = (await web(stack, "/api/v1/service-catalog")).json()
    assert {row["id"] for row in catalog["web"]} == WEB_IDS
    assert catalog["coverage"]["web"]["total"] == 20
    assert catalog["coverage"]["web"]["supported"] == 11
    assert catalog["coverage"]["web"]["restricted"] == 9
    assert {row["id"] for row in catalog["providers"]} == {
        "github", "notion", "obsidian", "zotero", "folder", "generic"
    }

    before = len(stack.mock.requests)
    for action in ("configure", "status", "providers", "accounts"):
        response = await web(stack, "/api/v1/web/preview", {"requestId": "read-" + action, "action": action})
        assert response.json()["calls"] == 0
    assert (await web(stack, "/api/v1/web")).json()["calls"] == 0
    assert len(stack.mock.requests) == before

    for action in sorted(RESTRICTED):
        response = await web(
            stack,
            "/api/v1/web/preview",
            {"requestId": "restricted-" + action, "action": action.removeprefix("web.")},
            expected=403,
        )
        assert "不接管" in response.json()["error"]

    no_preview = {"requestId": "set-backend", "action": "set", "key": "backend", "value": "tavily"}
    await web(stack, "/api/v1/web/execute", {**no_preview, "digest": "a" * 64}, expected=409)
    await web_write(stack, no_preview)
    assert config.own_section()["backend"] == "tavily"
    await web_write(stack, {"requestId": "unset-backend", "action": "unset", "key": "backend"})
    assert "backend" not in config.own_section()
    await web_write(
        stack,
        {"requestId": "setup-tavily", "action": "setup", "provider": "tavily", "capability": "search"},
    )
    assert config.own_section()["search_backend"] == "tavily"
    await web_write(stack, {"requestId": "disable-tavily", "action": "disable", "provider": "tavily"})
    providers = (await web(stack, "/api/v1/web/preview", {"requestId": "providers", "action": "providers"})).json()
    assert next(row for row in providers["providers"] if row["name"] == "tavily")["enabled"] is False
    await web_write(stack, {"requestId": "enable-tavily", "action": "enable", "provider": "tavily"})
    providers = (await web(stack, "/api/v1/web/preview", {"requestId": "providers", "action": "providers"})).json()
    assert next(row for row in providers["providers"] if row["name"] == "tavily")["enabled"] is True
    assert stack.network_violations == []


async def test_web_official_device_login_ticket_and_logout(stack: LiveStack):
    command = {"requestId": "official-login", "action": "login", "provider": "xai", "account": "fixture"}
    preview = await web(stack, "/api/v1/web/preview", command)
    started = await web(stack, "/api/v1/web/execute", {**command, "digest": preview.json()["digest"]})
    payload = started.json()
    assert payload["url"] == "https://auth.x.ai/device"
    assert payload["userCode"] == "ABCD-EFGH"
    assert payload["ticket"]
    assert payload["state"] == "waiting"
    assert "xai-fixture-access" not in started.text and "xai-fixture-refresh" not in started.text
    stack.record("login-start", payload)

    waiting = await web(
        stack,
        "/api/v1/web/execute",
        {"requestId": "login-poll", "action": "login", "ticket": payload["ticket"]},
    )
    assert waiting.json()["state"] == "waiting"
    stack.xai_complete.set()
    for _ in range(30):
        done = await web(
            stack,
            "/api/v1/web/execute",
            {"requestId": "login-poll", "action": "login", "ticket": payload["ticket"]},
        )
        if done.json()["state"] != "waiting":
            break
        await asyncio.sleep(0.05)
    if done.json()["state"] == "failed":
        entry = next(iter(stack.app.state.web_logins.values()))
        pytest.fail("fixture login failed: " + repr(entry["task"].exception()))
    assert done.json()["state"] == "done" and done.json()["saved"] is True
    accounts = await web(stack, "/api/v1/web/preview", {"requestId": "accounts", "action": "accounts"})
    assert [row["account"] for row in accounts.json()["accounts"]] == ["fixture"]
    assert "xai-fixture-access" not in accounts.text
    stack.record("login-done", done.json())

    await web_write(stack, {"requestId": "logout", "action": "logout", "account": "fixture"})
    accounts = await web(stack, "/api/v1/web/preview", {"requestId": "accounts", "action": "accounts"})
    assert accounts.json()["accounts"] == []


async def test_six_providers_multi_account_lifecycle_and_isolation(stack: LiveStack):
    for account in ("github-alpha", "github-beta"):
        await post(stack, {"action": "connectGitHub", "account": account, "requestId": "add-" + account})
    await connect_notion(stack, "notion-alpha", "add-notion-alpha")
    await connect_notion(stack, "notion-beta", "add-notion-beta")
    await post(stack, {"action": "connectZotero", "requestId": "add-zotero"})
    for account, key in (("obsidian-a", "obsidianA"), ("obsidian-b", "obsidianB")):
        await post(
            stack,
            {"action": "connectObsidian", "account": account, "path": stack.fixtures[key], "requestId": "add-" + account},
        )
    await post(
        stack,
        {"action": "connectFolder", "account": "folder-a", "path": stack.fixtures["folder"], "requestId": "add-folder"},
    )
    first = await connect_generic(stack, "generic-alpha", "add-generic-alpha")
    await connect_generic(stack, "generic-beta", "add-generic-beta")
    assert (await connect_generic(stack, "generic-alpha", "add-generic-alpha")).json() == first.json()
    conflict = await stack.client.post(
        stack.mcp_path,
        json={
            "action": "connectMcp", "account": "generic-changed", "url": stack.fixtures["generic"],
            "token": "generic-fixture-beta", "requestId": "add-generic-alpha",
        },
    )
    assert conflict.status_code == 409

    listing = (await stack.client.get(stack.mcp_path)).json()
    accounts = listing["accounts"]
    assert len(accounts) == 10
    assert {row["provider"] for row in accounts} == {"github", "notion", "obsidian", "zotero", "folder", "generic"}
    assert len(stack.vault) == 6
    for token in ("gh-fixture-alpha", "gh-fixture-beta", "generic-fixture-alpha", "generic-fixture-beta", "notion-fixture-1", "notion-fixture-2"):
        assert token not in json.dumps(listing, ensure_ascii=False)
    stack.record("accounts", accounts)

    before = len(stack.mock.requests)
    search = await post(stack, {"action": "search", "query": "search_notes", "requestId": "search"})
    assert search.json()["network"] is False and search.json()["calls"] == 0
    assert len(search.json()["matches"]) == 4
    assert len(stack.mock.requests) == before

    grant_a = next(row["connection"] for row in accounts if row["account"] == "generic-alpha")
    grant_b = next(row["connection"] for row in accounts if row["account"] == "generic-beta")
    await post(stack, {"action": "select", "tool": "mcp.search_notes", "connection": grant_b, "requestId": "select-b"})
    pending = (await post(stack, {"action": "preview", "tool": "mcp.search_notes", "args": {"query": "same"}})).json()
    assert pending["account"] == "generic-beta"
    assert len(stack.mock.calls) == 0
    done = (await confirm(stack, pending)).json()
    assert json.loads(done["result"]["result"])["account"] == "generic-beta"
    assert (await confirm(stack, pending)).json() == done
    assert len(stack.mock.calls) == 1
    other = (await post(stack, {"action": "preview", "tool": "mcp.search_notes", "args": {"query": "same"}, "connection": grant_a})).json()
    assert other["account"] == "generic-alpha"
    stack.record("isolation", {"selected": pending, "done": done, "other": other})

    tools = {
        "github": "mcp.search_repositories",
        "notion": "mcp.notion-search",
        "obsidian": "mcp.search_notes",
        "zotero": "zotero.read",
        "folder": "mcp.search_files",
        "generic": "mcp.search_notes",
    }
    current = {row["connection"]: row for row in accounts}
    for old_grant, row in list(current.items()):
        reconnected = await post(stack, {"action": "reconnect", "id": old_grant, "requestId": "reconnect-" + old_grant})
        new_grant = reconnected.json()["connection"]
        assert new_grant != old_grant
        current[new_grant] = {**row, "connection": new_grant}
        current.pop(old_grant, None)
    assert len(stack.vault) == 6
    for grant, row in current.items():
        revoked = await post(stack, {"action": "revoke", "id": grant, "requestId": "revoke-" + grant})
        assert revoked.status_code == 200
        await post(
            stack,
            {"action": "preview", "tool": tools[row["provider"]], "args": {"query": "fixture"}, "connection": grant},
            expected=403,
        )
    assert len(stack.vault) == 0
    revoked_listing = (await stack.client.get(stack.mcp_path)).json()
    assert all(row["revoked"] for row in revoked_listing["accounts"])
    stack.record("revoked", revoked_listing["accounts"])
    assert stack.network_violations == []


async def test_roles_unknown_import_and_privacy(stack: LiveStack, monkeypatch):
    alpha = (await connect_generic(stack, "generic-alpha", "add-alpha")).json()["connection"]
    beta = (await connect_generic(stack, "generic-beta", "add-beta")).json()["connection"]
    obsidian = (
        await post(
            stack,
            {"action": "connectObsidian", "account": "obsidian-a", "path": stack.fixtures["obsidianA"], "requestId": "add-obsidian"},
        )
    ).json()["connection"]
    folder = (
        await post(
            stack,
            {"action": "connectFolder", "account": "folder-a", "path": stack.fixtures["folder"], "requestId": "add-folder"},
        )
    ).json()["connection"]
    await post(stack, {"action": "connectZotero", "requestId": "add-zotero"})

    draft = {"action": "preview", "tool": "mcp.create_note", "args": {"path": "a.md", "content": "created"}, "connection": alpha}
    await post(stack, draft, expected=403)
    await grant_role(stack, alpha, "grant-alpha")
    pending = (await post(stack, draft)).json()
    assert not stack.mock.calls
    done = (await confirm(stack, pending)).json()
    assert done["state"] == "done"
    assert (await confirm(stack, pending)).json() == done
    assert len([row for row in stack.mock.calls if row["tool"] == "create_note"]) == 1
    await post(stack, {"action": "revokeRole", "id": alpha, "role": "author", "requestId": "revoke-alpha-role"})
    await post(stack, draft, expected=403)
    stack.record("role-write", done)

    await grant_role(stack, beta, "grant-beta")
    unknown_draft = {
        "action": "preview", "tool": "mcp.create_note",
        "args": {"path": "unknown.md", "content": "unknown result"}, "connection": beta,
    }
    unknown = (await post(stack, unknown_draft)).json()
    await confirm(stack, unknown, expected=502)
    assert (await stack.client.get(stack.mcp_path)).json()["history"][0]["state"] == "unknown"
    await confirm(stack, unknown, expected=409)
    await post(stack, {"action": "reconcile", "id": unknown["id"], "digest": unknown["digest"]}, expected=409)
    abandoned = await post(stack, {"action": "abandon", "id": unknown["id"], "digest": unknown["digest"]})
    assert abandoned.json()["state"] == "abandoned"
    assert len([row for row in stack.mock.calls if row["tool"] == "create_note" and row["account"] == "generic-beta"]) == 1
    stack.record("generic-unknown", unknown)

    await grant_role(stack, obsidian, "grant-obsidian")
    original = local_connectors.create_note
    writes = []

    def write_then_timeout(root, args):
        writes.append(1)
        original(root, args)
        raise TimeoutError("fixture timeout")

    monkeypatch.setattr(local_connectors, "create_note", write_then_timeout)
    local_draft = {
        "action": "preview", "tool": "mcp.create_note",
        "args": {"path": "new.md", "content": "new note"}, "connection": obsidian,
    }
    local_unknown = (await post(stack, local_draft)).json()
    await confirm(stack, local_unknown, expected=502)
    await confirm(stack, local_unknown, expected=409)
    reconciled = await post(stack, {"action": "reconcile", "id": local_unknown["id"], "digest": local_unknown["digest"]})
    assert reconciled.json()["state"] == "done"
    assert writes == [1]
    assert (Path(stack.fixtures["obsidianA"]) / "new.md").read_text(encoding="utf-8") == "new note"
    stack.record("obsidian-unknown", {"preview": local_unknown, "reconciled": reconciled.json()})

    await grant_role(stack, folder, "grant-folder")
    imported = (await post(stack, {"action": "preview", "tool": "mcp.import_file", "args": {"path": "note.md"}, "connection": folder})).json()
    first_import = await confirm(stack, imported)
    assert first_import.json()["result"]["name"] == "note.md"
    assert (await confirm(stack, imported)).json() == first_import.json()
    materials = (await stack.client.get(f"/api/v1/workspaces/{stack.workspace_id}/materials")).json()["materials"]
    assert len(materials) == 1 and materials[0]["name"] == "note.md"
    stack.record("folder-import", first_import.json())

    stack.mock.fail_next_zotero_write = True
    zotero_draft = {"action": "preview", "tool": "zotero.create", "args": {"type": "book", "title": "回查验收"}}
    zotero_unknown = (await post(stack, zotero_draft)).json()
    await confirm(stack, zotero_unknown, expected=502)
    zotero_done = await post(stack, {"action": "reconcile", "id": zotero_unknown["id"], "digest": zotero_unknown["digest"]})
    assert zotero_done.json()["state"] == "done"
    assert len([row for row in stack.mock.requests if row["path"] == "/api/users/0/items" and row["method"] == "POST"]) == 1
    stack.record("zotero-unknown", {"preview": zotero_unknown, "reconciled": zotero_done.json()})

    search_draft = {"action": "preview", "tool": "mcp.search_notes", "args": {"query": "外送关键词"}, "connection": alpha}
    await post(stack, search_draft, expected=403)
    await grant_role(stack, alpha, "grant-alpha-read", access=("read",))
    pending_search = (await post(stack, search_draft)).json()
    before = len(stack.mock.calls)
    assert len(stack.mock.calls) == before
    await confirm(stack, pending_search)
    assert len(stack.mock.calls) == before + 1
    assert stack.mock.calls[-1]["args"]["query"] == "外送关键词"

    monkeypatch.setenv("MISAKA_OFFLINE", "1")
    local_search = {"action": "preview", "tool": "mcp.search_files", "args": {"query": "local"}, "connection": folder}
    local_pending = (await post(stack, local_search)).json()
    local_done = await confirm(stack, local_pending)
    assert local_done.json()["result"]["network"] is False
    await post(stack, search_draft, expected=403)
    monkeypatch.setenv("MISAKA_OFFLINE", "0")

    setup = await stack.client.get(f"/api/v1/setup?workspaceId={stack.workspace_id}")
    assert setup.status_code == 200, setup.text
    revision = setup.json()["preferenceScopes"]["project"]["revision"]
    private = await stack.client.post(
        "/api/v1/setup/preferences",
        json={"scope": "project", "workspaceId": stack.workspace_id, "revision": revision, "values": {"localOnly": True}},
    )
    assert private.status_code == 200, private.text
    assert (await stack.client.get(stack.mcp_path)).json()["private"] is True
    await post(stack, search_draft, expected=403)
    local_pending = (await post(stack, local_search)).json()
    assert (await confirm(stack, local_pending)).json()["result"]["network"] is False
    assert stack.network_violations == []


async def test_legacy_routes_and_persistent_state_survive_restart(stack: LiveStack):
    generic = (await connect_generic(stack, "generic-alpha", "add-generic")).json()["connection"]
    await post(stack, {"action": "select", "tool": "mcp.search_notes", "connection": generic, "requestId": "select"})
    pending = (await post(stack, {"action": "preview", "tool": "mcp.search_notes", "args": {"query": "persist"}})).json()
    done = await confirm(stack, pending)
    await web_write(stack, {"requestId": "persist-web", "action": "set", "key": "backend", "value": "tavily"})
    before = (await stack.client.get(stack.mcp_path)).json()

    await stack.restart()
    after = (await stack.client.get(stack.mcp_path)).json()
    assert [row["connection"] for row in after["accounts"]] == [row["connection"] for row in before["accounts"]]
    assert after["selections"] == before["selections"]
    assert after["history"][0]["id"] == done.json()["id"]
    assert after["history"][0]["state"] == "done"
    status = (await web(stack, "/api/v1/web")).json()
    assert status["calls"] == 0
    assert status["status"]["settings"]["backend"] == "tavily"
    for path in (
        f"/api/v1/workspaces/{stack.workspace_id}/market",
        f"/api/v1/workspaces/{stack.workspace_id}/market/tools",
        f"/api/v1/workspaces/{stack.workspace_id}/materials",
        "/api/v1/setup",
    ):
        response = await stack.client.get(path)
        assert response.status_code == 200, path + " " + response.text
    assert stack.network_violations == []
