"""Multi-account MCP isolation, local adapters, receipts and role revocation."""

import asyncio

import pytest

from misaka.serve import (
    desk_connectors,
    local_connectors,
    preferences,
)
from tests.serve.test_desk import Desk, browser


@pytest.fixture
def api(tmp_path):
    with browser(tmp_path / "研究工具") as client:
        desk = Desk(client)
        yield client, f"/api/v1/workspaces/{desk.id}/mcp", desk


@pytest.fixture
def vault(monkeypatch):
    values = {}
    monkeypatch.setattr(
        "misaka.core.system_vault.protect",
        lambda provider, secret: values.update({provider: secret}) or "ref-" + provider,
    )
    monkeypatch.setattr(
        "misaka.core.system_vault.reveal", lambda provider, ref: values[provider]
    )
    monkeypatch.setattr(
        "misaka.core.system_vault.forget", lambda provider, ref: values.pop(provider, None)
    )
    return values


def _tools():
    return {
        "search_notes": {
            "access": "read", "digest": "a" * 64,
            "schema": {"type": "object", "required": ["query"]},
        },
        "create_note": {
            "access": "create", "digest": "b" * 64,
            "schema": {"type": "object", "required": ["path", "content"]},
        },
    }


def _connect(client, path, account, url, request_id, token="fixture-token"):
    return client.post(
        path,
        json={
            "action": "connectMcp", "account": account, "url": url,
            "token": token, "requestId": request_id,
        },
    )


def test_same_name_accounts_are_selected_and_receipts_are_idempotent(api, monkeypatch, vault):
    client, path, _ = api
    monkeypatch.delenv("MISAKA_OFFLINE", raising=False)
    monkeypatch.setattr(desk_connectors, "mcp", lambda *a, **k: asyncio.sleep(0, result=_tools()))
    delivered = []

    async def invoke(target, tool, args, operation, **kwargs):
        delivered.append((target["account"], target["url"], args))
        return {"result": target["account"]}

    monkeypatch.setattr(desk_connectors, "invoke", invoke)
    first = _connect(client, path, "甲", "https://one.example/mcp", "add-a")
    second = _connect(client, path, "乙", "https://two.example/mcp", "add-b")
    assert first.status_code == second.status_code == 200, first.text + second.text
    assert first.json()["receiptId"] == "add-a"
    assert _connect(client, path, "甲", "https://one.example/mcp", "add-a").json() == first.json()
    assert _connect(client, path, "丙", "https://three.example/mcp", "add-a").status_code == 409

    listing = client.get(path).json()
    assert {row["account"] for row in listing["accounts"]} == {"甲", "乙"}
    assert "fixture-token" not in client.get(path).text
    grant_a = next(row["connection"] for row in listing["accounts"] if row["account"] == "甲")
    grant_b = next(row["connection"] for row in listing["accounts"] if row["account"] == "乙")
    search = client.post(path, json={"action": "search", "query": "search_notes", "requestId": "search"})
    assert search.status_code == 200 and search.json()["network"] is False
    assert len(search.json()["matches"]) == 2

    selected = client.post(
        path,
        json={"action": "select", "tool": "mcp.search_notes", "connection": grant_b, "requestId": "select-b"},
    )
    assert selected.status_code == 200, selected.text
    response = client.post(
        path,
        json={"action": "preview", "tool": "mcp.search_notes", "args": {"query": "same"}},
    )
    assert response.status_code == 200, response.text
    pending = response.json()
    assert pending["account"] == "乙" and pending["destination"] == "https://two.example/mcp"
    confirm = {"action": "confirm", "id": pending["id"], "digest": pending["digest"]}
    assert client.post(path, json=confirm).json()["state"] == "done"
    assert client.post(path, json=confirm).json()["state"] == "done"
    assert delivered == [("乙", "https://two.example/mcp", {"query": "same"})]

    other = client.post(
        path,
        json={"action": "preview", "tool": "mcp.search_notes", "args": {"query": "same"}, "connection": grant_a},
    ).json()
    assert other["account"] == "甲"


def test_reconnect_rotates_grant_keeps_account_and_invalidates_pending(api, monkeypatch, vault):
    client, path, _ = api
    monkeypatch.delenv("MISAKA_OFFLINE", raising=False)
    discoveries = []

    async def mcp(url, auth, **kwargs):
        discoveries.append((url, auth))
        return _tools()

    monkeypatch.setattr(desk_connectors, "mcp", mcp)
    monkeypatch.setattr(
        desk_connectors, "invoke",
        lambda *a, **k: asyncio.sleep(0, result={"result": "ok"}),
    )
    added = _connect(client, path, "甲", "https://one.example/mcp", "add")
    old_grant = added.json()["connection"]
    pending = client.post(
        path, json={"action": "preview", "tool": "mcp.search_notes", "args": {"query": "q"}}
    ).json()
    reconnected = client.post(
        path, json={"action": "reconnect", "id": old_grant, "requestId": "reconnect"}
    )
    assert reconnected.status_code == 200, reconnected.text
    new_grant = reconnected.json()["connection"]
    assert new_grant != old_grant
    assert discoveries == [("https://one.example/mcp", "fixture-token")] * 2
    assert client.post(
        path, json={"action": "confirm", "id": pending["id"], "digest": pending["digest"]}
    ).status_code == 409
    fresh = client.post(
        path, json={"action": "preview", "tool": "mcp.search_notes", "args": {"query": "q"}}
    ).json()
    assert fresh["account"] == "甲"
    confirmed = client.post(
        path, json={"action": "confirm", "id": fresh["id"], "digest": fresh["digest"]}
    )
    assert confirmed.status_code == 200, confirmed.text
    assert len(vault) == 1


def test_role_grant_write_preview_and_revoke_blocks_next_call(api, monkeypatch, vault):
    client, path, _ = api
    monkeypatch.delenv("MISAKA_OFFLINE", raising=False)
    monkeypatch.setattr(desk_connectors, "mcp", lambda *a, **k: asyncio.sleep(0, result=_tools()))
    calls = []

    async def invoke(target, tool, args, operation, **kwargs):
        calls.append((target["account"], args))
        return {"result": "created"}

    monkeypatch.setattr(desk_connectors, "invoke", invoke)
    added = _connect(client, path, "研究组", "https://notes.example/mcp", "add")
    grant = added.json()["connection"]
    draft = {"action": "preview", "tool": "mcp.create_note", "args": {"path": "a.md", "content": "x"}}
    assert client.post(path, json=draft).status_code == 403
    granted = client.post(
        path,
        json={"action": "grantRole", "id": grant, "role": "author", "access": ["write"], "requestId": "grant"},
    )
    assert granted.status_code == 200, granted.text
    response = client.post(path, json=draft)
    assert response.status_code == 200, response.text
    pending = response.json()
    assert pending["state"] == "pending" and calls == []
    decision = {"action": "confirm", "id": pending["id"], "digest": pending["digest"]}
    confirmed = client.post(path, json=decision)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["state"] == "done"
    assert calls == [("研究组", {"path": "a.md", "content": "x"})]
    revoked = client.post(
        path,
        json={"action": "revokeRole", "id": grant, "role": "author", "requestId": "revoke-role"},
    )
    assert revoked.status_code == 200, revoked.text
    assert client.post(path, json=draft).status_code == 403


def test_account_revoke_removes_protected_token_and_rejects_call(api, monkeypatch, vault):
    client, path, _ = api
    monkeypatch.delenv("MISAKA_OFFLINE", raising=False)
    monkeypatch.setattr(desk_connectors, "mcp", lambda *a, **k: asyncio.sleep(0, result=_tools()))
    added = _connect(client, path, "甲", "https://one.example/mcp", "add", token="account-secret")
    grant = added.json()["connection"]
    assert vault and "account-secret" not in client.get(path).text
    pending = client.post(
        path, json={"action": "preview", "tool": "mcp.search_notes", "args": {"query": "q"}}
    ).json()
    revoked = client.post(path, json={"action": "revoke", "id": grant, "requestId": "revoke"})
    assert revoked.status_code == 200, revoked.text
    assert not vault
    assert client.post(
        path, json={"action": "confirm", "id": pending["id"], "digest": pending["digest"]}
    ).status_code == 403


def test_obsidian_accounts_isolate_search_and_local_write_reconcile(api, tmp_path, monkeypatch):
    client, path, _ = api
    vault_a = tmp_path / "vault-a"
    vault_b = tmp_path / "vault-b"
    vault_a.mkdir()
    vault_b.mkdir()
    (vault_a / "a.md").write_text("alpha only", encoding="utf-8")
    (vault_b / "b.md").write_text("beta only", encoding="utf-8")
    for account, root in (("A", vault_a), ("B", vault_b)):
        response = client.post(
            path,
            json={"action": "connectObsidian", "account": account, "path": str(root), "requestId": "add-" + account},
        )
        assert response.status_code == 200, response.text
    listing = client.get(path).json()
    grant_a = next(row["connection"] for row in listing["accounts"] if row["account"] == "A")
    grant_b = next(row["connection"] for row in listing["accounts"] if row["account"] == "B")
    assert client.post(
        path, json={"action": "select", "tool": "mcp.search_notes", "connection": grant_a, "requestId": "select"}
    ).status_code == 200
    response = client.post(
        path, json={"action": "preview", "tool": "mcp.search_notes", "args": {"query": "alpha"}}
    )
    assert response.status_code == 200, response.text
    pending = response.json()
    result = client.post(
        path, json={"action": "confirm", "id": pending["id"], "digest": pending["digest"]}
    ).json()
    assert [row["name"] for row in result["result"]["entries"]] == ["a.md"]
    other = client.post(
        path,
        json={"action": "preview", "tool": "mcp.search_notes", "args": {"query": "beta"}, "connection": grant_b},
    ).json()
    assert other["account"] == "B"

    assert client.post(
        path, json={"action": "grantRole", "id": grant_a, "role": "author", "access": ["write"], "requestId": "write"}
    ).status_code == 200
    original = local_connectors.create_note
    calls = []

    def write_then_timeout(root, args):
        calls.append(1)
        original(root, args)
        raise TimeoutError

    monkeypatch.setattr(local_connectors, "create_note", write_then_timeout)
    draft = {"action": "preview", "tool": "mcp.create_note", "args": {"path": "new.md", "content": "new note"}, "connection": grant_a}
    response = client.post(path, json=draft)
    assert response.status_code == 200, response.text
    unknown = response.json()
    decision = {"action": "confirm", "id": unknown["id"], "digest": unknown["digest"]}
    assert client.post(path, json=decision).status_code == 502
    assert client.post(path, json=decision).status_code == 409
    reconciled = client.post(path, json={**decision, "action": "reconcile"})
    assert reconciled.status_code == 200 and reconciled.json()["state"] == "done", reconciled.text
    assert calls == [1] and (vault_a / "new.md").read_text(encoding="utf-8") == "new note"


def test_folder_import_has_receipt_and_reuses_material(api, tmp_path):
    client, path, desk = api
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "note.md").write_text("local import", encoding="utf-8")
    added = client.post(
        path,
        json={"action": "connectFolder", "account": "收件箱", "path": str(folder), "requestId": "add-folder"},
    )
    assert added.status_code == 200, added.text
    grant = added.json()["connection"]
    assert client.post(
        path, json={"action": "grantRole", "id": grant, "role": "author", "access": ["write"], "requestId": "write"}
    ).status_code == 200
    pending = client.post(
        path, json={"action": "preview", "tool": "mcp.import_file", "args": {"path": "note.md"}}
    ).json()
    decision = {"action": "confirm", "id": pending["id"], "digest": pending["digest"]}
    first = client.post(path, json=decision)
    assert first.status_code == 200, first.text
    assert first.json()["result"]["name"] == "note.md"
    assert client.post(path, json=decision).json() == first.json()
    materials = client.get(f"/api/v1/workspaces/{desk.id}/materials").json()["materials"]
    assert len(materials) == 1 and materials[0]["name"] == "note.md"


def test_generic_unknown_reconcile_never_replays(api, monkeypatch, vault):
    client, path, _ = api
    monkeypatch.delenv("MISAKA_OFFLINE", raising=False)
    monkeypatch.setattr(desk_connectors, "mcp", lambda *a, **k: asyncio.sleep(0, result=_tools()))
    calls = []

    async def timeout(*args, **kwargs):
        calls.append(1)
        raise TimeoutError

    monkeypatch.setattr(desk_connectors, "invoke", timeout)
    added = _connect(client, path, "甲", "https://one.example/mcp", "add")
    grant = added.json()["connection"]
    assert client.post(
        path, json={"action": "grantRole", "id": grant, "role": "author", "access": ["write"], "requestId": "write"}
    ).status_code == 200
    response = client.post(
        path, json={"action": "preview", "tool": "mcp.create_note", "args": {"path": "a.md", "content": "x"}}
    )
    assert response.status_code == 200, response.text
    pending = response.json()
    decision = {"action": "confirm", "id": pending["id"], "digest": pending["digest"]}
    assert client.post(path, json=decision).status_code == 502
    assert client.get(path).json()["history"][0]["state"] == "unknown"
    assert client.post(path, json={**decision, "action": "reconcile"}).status_code == 409
    assert calls == [1]
    assert client.post(path, json={**decision, "action": "abandon"}).json()["state"] == "abandoned"
    assert calls == [1]


def test_offline_and_private_mode_allow_only_local_accounts(api, tmp_path, monkeypatch):
    client, path, _ = api
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "a.md").write_text("alpha", encoding="utf-8")
    monkeypatch.setenv("MISAKA_OFFLINE", "1")
    assert _connect(client, path, "remote", "https://one.example/mcp", "remote").status_code == 403
    assert client.post(
        path, json={"action": "connectFolder", "account": "local", "path": str(folder), "requestId": "local"}
    ).status_code == 200
    pending = client.post(
        path, json={"action": "preview", "tool": "mcp.search_files", "args": {"query": "alpha"}}
    ).json()
    result = client.post(
        path, json={"action": "confirm", "id": pending["id"], "digest": pending["digest"]}
    )
    assert result.status_code == 200 and result.json()["result"]["network"] is False
    monkeypatch.setattr(preferences, "no_external", lambda wid: True)
    assert _connect(client, path, "remote2", "https://two.example/mcp", "remote2").status_code == 403
    assert client.post(
        path, json={"action": "preview", "tool": "mcp.search_files", "args": {"query": "alpha"}}
    ).status_code == 200
