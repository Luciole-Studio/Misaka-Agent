"""Project-scoped MCP connections: distinct identities, explicit approvals, no personal accounts."""

import httpx
import pytest

from misaka.serve import desk_bindings, desk_connectors, github_access
from tests.serve.test_desk import Desk, browser


@pytest.fixture
def api(tmp_path):
    with browser(tmp_path / "研究工具") as client:
        desk = Desk(client)
        yield client, f"/api/v1/workspaces/{desk.id}/market/tools", desk


def _tool():
    return {
        "search_notes": {
            "access": "read",
            "digest": "a" * 64,
            "schema": {"required": ["query"]},
        }
    }


def test_same_name_selects_pinned_connection_and_rebind_cancels_pending(
    api, monkeypatch
):
    monkeypatch.delenv("MISAKA_OFFLINE", raising=False)
    c, path, d = api
    delivered = []

    async def mcp(url, auth, **kwargs):
        if kwargs.get("name"):
            kwargs["before"]()
            delivered.append((url, kwargs["args"]))
            return {"result": "公开题录"}
        return _tool()

    monkeypatch.setattr(desk_connectors, "mcp", mcp)
    endpoints = ["https://library.example.org/mcp", "https://library.example.net/mcp"]
    for address in endpoints:
        assert (
            c.post(path, json={"action": "connectMcp", "url": address}).status_code
            == 200
        )
    links = c.get(path).json()["connections"]
    assert len(links) == 2
    second = next(conn["grant"] for conn in links.values() if conn["url"] == endpoints[1])
    call = {
        "action": "preview",
        "tool": "mcp.search_notes",
        "args": {"query": "history"},
    }
    assert c.post(path, json=call).status_code == 409
    bind = {
        "action": "bind",
        "skillId": "review",
        "digest": "b" * 64,
        "requires": ["mcp.search_notes"],
    }
    assert c.post(path, json=bind).status_code == 409
    assert (
        c.post(path, json={**bind, "grants": {"mcp.search_notes": second}}).status_code
        == 200
    )
    item = desk_bindings.available(
        c.app.state.root, d.id, "review", bind["digest"], bind["requires"]
    )
    assert item["grants"]["mcp.search_notes"] == second
    approved = {**call, "connection": second}
    pending = c.post(path, json=approved).json()
    assert pending["destination"] == endpoints[1] and not delivered
    commit = {"action": "confirm", "id": pending["id"], "digest": pending["digest"]}
    assert c.post(path, json=commit).json()["state"] == "done"
    assert c.post(path, json=commit).json()["state"] == "done"
    blocked = c.post(path, json=approved).json()
    assert (
        c.post(path, json={"action": "connectMcp", "url": endpoints[1]}).status_code
        == 200
    )
    assert (
        c.post(
            path,
            json={
                "action": "confirm",
                "id": blocked["id"],
                "digest": blocked["digest"],
            },
        ).status_code
        == 409
    )
    assert delivered == [(endpoints[1], call["args"])]


def test_github_mcp_is_pinned_to_account_endpoint_and_read_tools(api, monkeypatch):
    monkeypatch.delenv("MISAKA_OFFLINE", raising=False)
    c, path, _ = api
    sent = []
    monkeypatch.setattr(
        github_access, "github_accounts", lambda *a: ["first", "second"]
    )
    monkeypatch.setattr(
        github_access, "github_token", lambda app, wid, account: "fixture-" + account
    )

    async def mcp(url, auth, **kwargs):
        assert url == "https://api.githubcopilot.com/mcp/"
        sent.append(auth)
        return {"search_code": _tool()["search_notes"]}

    monkeypatch.setattr(desk_connectors, "mcp", mcp)
    for account in ("first", "second"):
        assert (
            c.post(
                path, json={"action": "connectGitHub", "account": account}
            ).status_code
            == 200
        )
    res = c.get(path)
    assert "fixture-" not in res.text
    assert {conn["account"] for conn in res.json()["connections"].values()} == {
        "first",
        "second",
    }
    assert sent == ["fixture-first", "fixture-second"]
    assert (
        c.post(
            path,
            json={
                "action": "connectGitHub",
                "account": "first",
                "url": "https://elsewhere.example/",
            },
        ).status_code
        == 400
    )
    monkeypatch.setenv("MISAKA_OFFLINE", "1")
    assert (
        c.post(path, json={"action": "connectGitHub", "account": "first"}).status_code
        == 403
    )
    assert len(sent) == 2


def test_trusted_tool_catalogue_is_provider_specific():
    classify = desk_connectors.access_kind
    assert classify("https://mcp.notion.com/mcp", "notion-fetch", {}) == "read"
    assert classify("https://mcp.notion.com/mcp", "notion-create-pages", {}) == "create"
    assert classify("https://random.example/mcp", "notion-create-pages", {}) is None
    assert (
        classify(
            "https://api.githubcopilot.com/mcp/", "issue_write", {"readOnlyHint": True}
        )
        is None
    )
    assert (
        classify("https://api.githubcopilot.com/mcp/", "list_discussions", {}) == "read"
    )
    assert (
        classify(
            "https://random.example/mcp",
            "search",
            {"destructiveHint": True, "readOnlyHint": True},
        )
        is None
    )


def test_notion_browser_callback_and_credential_isolation(api, monkeypatch):
    from misaka.core import system_vault
    from misaka.serve import mcp_accounts
    from misaka.utils.whatwg_url import URL

    c, path, _ = api
    monkeypatch.delenv("MISAKA_OFFLINE", raising=False)
    data = {}
    saved = {}
    monkeypatch.setattr(
        system_vault, "protect", lambda p, secret: saved.update({p: secret}) or "ref"
    )
    monkeypatch.setattr(system_vault, "reveal", lambda p, ref: saved[p])
    monkeypatch.setattr(system_vault, "forget", lambda p, ref: saved.pop(p, None))

    async def authorize(provider, options):
        assert options["serverUrl"] == "https://mcp.notion.com/mcp"
        if not options.get("authorizationCode"):
            data.update(url=provider.redirectUrl, state=await provider.state())
            await provider.saveClientInformation({"client_id": "test"})
            await provider.redirectToAuthorization(
                URL("https://mcp.notion.com/authorize?state=" + data["state"])
            )
            return "REDIRECT"
        assert options["authorizationCode"] == "test"
        await provider.saveTokens(
            {
                "access_token": "fixture-access",
                "token_type": "Bearer",
                "expires_in": 3600,
            }
        )
        return "AUTHORIZED"

    async def mcp(url, token, **kwargs):
        assert url == "https://mcp.notion.com/mcp" and token == "fixture-access"
        return {"notion-fetch": _tool()["search_notes"]}

    monkeypatch.setattr(mcp_accounts, "authorizeMcp", authorize)
    monkeypatch.setattr(desk_connectors, "mcp", mcp)
    start = c.post(path, json={"action": "notionLogin", "account": "研究组"})
    assert start.status_code == 200, start.text
    assert "mcp.notion.com/authorize" in start.json()["url"]
    poll = {"action": "notionStatus", "ticket": start.json()["ticket"]}
    assert c.post(path, json=poll).json()["waiting"]
    assert httpx.get(
        data["url"], params={"code": "test", "state": data["state"]}, trust_env=False
    ).is_success
    reply = c.post(path, json=poll)
    assert reply.status_code == 200 and not reply.json()["waiting"], reply.text
    listing = c.get(path)
    assert "fixture-access" not in listing.text and "fixture-access" not in reply.text
    key, link = next(iter(listing.json()["connections"].items()))
    assert link["account"] == "研究组" and link["loggedIn"]
    assert saved
    assert c.post(path, json={"action": "disconnect", "id": key}).status_code == 200
    assert not saved
