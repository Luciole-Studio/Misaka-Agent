"""Confirmed service access to the complete Skills operation catalogue."""
import json
from uuid import uuid4

import pytest
from test_desk import browser

from misaka.config import home
from misaka.core.skills import catalog as catalog_core
from misaka.core.skills import layers
from misaka.serve import market_reviews

API = "/api/v1/workspaces"
BODY = """---
name: demo
description: Demonstrate a reviewed text-only method
---
Compare the selected evidence and keep quotations exact."""


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    root = tmp_path / "service"
    with browser(root) as client:
        wid = client.post(API, json={"name": "Skills"}).json()["id"]
        yield client, root, wid, f"{API}/{wid}/skills"


def profile():
    return home.path("roles_root") / "last_order"


def allow():
    config = layers.load_skills_config()
    config["skill_write_mode"] = "allow"
    layers.write_skills_config(config)


def make_skill(name="demo", body=BODY):
    path = profile() / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def request(operation, arguments=None, *, confirmation="", request_id=None):
    return {"requestId": request_id or uuid4().hex, "operation": operation,
            "arguments": arguments or {}, "confirmation": confirmation}


def preview(client, path, operation, arguments=None):
    response = client.post(path + "/preview", json=request(operation, arguments))
    assert response.status_code == 200, response.text
    return response.json()


def execute(client, path, operation, arguments=None, *, confirmation="", body=None):
    response = client.post(path + "/execute", json=body or request(
        operation, arguments, confirmation=confirmation))
    assert response.status_code == 200, response.text
    return response.json()


def test_catalog_is_complete_typed_and_read_only(service, monkeypatch):
    client, _, _, path = service
    from misaka.serve import market_github

    def forbidden(*_args, **_kwargs):
        raise AssertionError("catalogue/read dispatched an external call")

    monkeypatch.setattr(market_github, "get", forbidden)
    response = client.get(path)
    assert response.status_code == 200
    rows = response.json()["operations"]
    assert len(rows) == 57
    assert len({row["id"] for row in rows}) == 57
    for row in rows:
        assert row["parameters"] is not None
        assert row["permissions"] and row["recipient"] and row["guiPath"]
        assert row["executionMode"] and row["recovery"]
        assert set(row["cost"]) == {"network", "model", "billing"}
    for operation in ("list", "mode", "pending", "ledger", "usage", "hub-browse",
                      "hub-installed", "tap-list", "optional-list", "bundled-modified",
                      "sync-status", "curator-status", "generation-status", "backups",
                      "hub-snapshot-export"):
        receipt = execute(client, path, operation)
        assert receipt["status"] == "completed", receipt
        assert receipt["result"]["success"] is True
    assert not (profile() / "skills").exists()


def test_preview_confirmation_idempotency_and_single_use(service):
    client, _, _, path = service
    make_skill()
    first = preview(client, path, "pin", {"name": "demo"})
    assert first["status"] == "previewed"
    assert first["confirmation"]
    assert first["preview"]["scope"]["role"] == "last_order"
    missing = client.post(path + "/execute", json=request("pin", {"name": "demo"}))
    assert missing.status_code == 409
    body = request("pin", {"name": "demo"}, confirmation=first["confirmation"])
    done = execute(client, path, "pin", body=body)
    assert done["status"] == "completed" and done["result"]["success"]
    assert execute(client, path, "pin", body=body) == done
    conflict = client.post(path + "/execute", json={**body, "arguments": {"name": "other"}})
    assert conflict.status_code == 409
    cross_action = client.post(path + "/execute", json={**body, "requestId": first["requestId"]})
    assert cross_action.status_code == 409
    changed_confirmation = client.post(path + "/execute", json={**body, "confirmation": "other"})
    assert changed_confirmation.status_code == 409
    reused = client.post(path + "/execute", json=request(
        "pin", {"name": "demo"}, confirmation=first["confirmation"]))
    assert reused.status_code == 409
    assert client.get(path + "/receipts/" + body["requestId"]).json() == done


def test_archive_and_restore_keep_original_bytes(service):
    client, _, _, path = service
    allow()
    original = make_skill()
    content = original.read_bytes()
    archived = preview(client, path, "archive", {"name": "demo"})
    assert archived["status"] == "previewed"
    assert original.exists()
    done = execute(client, path, "archive", {"name": "demo"},
                   confirmation=archived["confirmation"])
    assert done["result"]["success"] and not original.exists(), done
    assert list((profile() / "skills" / ".archive").rglob("SKILL.md"))
    restored = preview(client, path, "restore", {"name": "demo"})
    result = execute(client, path, "restore", {"name": "demo"},
                     confirmation=restored["confirmation"])
    assert result["result"]["success"] and original.read_bytes() == content


def test_backup_and_restore_backup(service):
    client, _, _, path = service
    allow()
    original = make_skill()
    content = original.read_bytes()
    backup = preview(client, path, "backup", {"reason": "test"})
    made = execute(client, path, "backup", {"reason": "test"},
                   confirmation=backup["confirmation"])
    assert made["result"]["success"], made
    backup_id = made["result"]["path"].rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
    original.write_text(content.decode() + "\nChanged.\n", encoding="utf-8")
    restore = preview(client, path, "restore-backup", {"name": backup_id})
    assert restore["status"] == "previewed", restore
    result = execute(client, path, "restore-backup", {"name": backup_id},
                     confirmation=restore["confirmation"])
    assert result["result"]["success"], result
    assert original.read_bytes() == content


def test_snapshot_round_trip_and_tap_scope(service):
    client, _, _, path = service
    allow()
    tap = preview(client, path, "tap-add", {"name": "owner/repo", "category": "skills/"})
    added = execute(client, path, "tap-add", {"name": "owner/repo", "category": "skills/"},
                    confirmation=tap["confirmation"])
    assert added["result"]["success"], added
    exported = execute(client, path, "hub-snapshot-export")["result"]["snapshot"]
    assert exported["taps"] == [{"repo": "owner/repo", "path": "skills/"}]
    imported = preview(client, path, "hub-snapshot-import", {"snapshot": exported})
    result = execute(client, path, "hub-snapshot-import", {"snapshot": exported},
                     confirmation=imported["confirmation"])
    assert result["result"]["success"]
    bad = client.post(path + "/preview", json=request(
        "tap-add", {"name": "owner/repo", "category": "../escape"}))
    assert bad.status_code == 400


def test_revoked_write_gate_cannot_use_an_old_confirmation(service):
    client, _, _, path = service
    allow()
    ticket = preview(client, path, "bundled-opt-out")
    config = layers.load_skills_config()
    config["skill_write_mode"] = "off"
    layers.write_skills_config(config)
    result = execute(client, path, "bundled-opt-out", confirmation=ticket["confirmation"])
    assert result["status"] == "rejected"
    assert not (profile() / "skills" / ".no-bundled-skills").exists()


def test_unknown_receipt_is_never_replayed(service, monkeypatch):
    client, _, _, path = service
    from misaka.serve import skills
    make_skill()
    ticket = preview(client, path, "pin", {"name": "demo"})
    calls = []

    def fail(*_args, **_kwargs):
        calls.append(1)
        raise RuntimeError("dispatch interrupted")

    monkeypatch.setattr(skills, "_perform", fail)
    body = request("pin", {"name": "demo"}, confirmation=ticket["confirmation"])
    unknown = execute(client, path, "pin", body=body)
    assert unknown["status"] == "unknown"
    assert execute(client, path, "pin", body=body) == unknown
    assert len(calls) == 1


def test_offline_and_private_search_never_leaves_the_machine(service, monkeypatch):
    client, _, _, path = service
    from misaka.serve import market_github
    monkeypatch.setenv("MISAKA_OFFLINE", "1")
    calls = []
    monkeypatch.setattr(market_github, "get", lambda *a, **k: calls.append((a, k)))
    assert execute(client, path, "hub-browse")["result"]["success"]
    local = execute(client, path, "hub-search", {"query": "interview"})
    assert local["result"]["success"] and not calls
    denied = preview(client, path, "hub-install", {"name": "owner/repo/demo"})
    assert denied["status"] == "rejected" and "仅本机模式" in denied["error"]
    response = client.post(path + "/execute", json=request(
        "hub-search", {"query": "private interview", "online": True}))
    assert response.status_code == 403 and not calls


def test_cached_market_review_installs_into_core_storage(service, monkeypatch):
    client, root, wid, path = service
    allow()
    entry = {
        "id": "gh-" + "a" * 32, "repo": "owner/repo", "folder": "skills/demo",
        "location": "https://github.com/owner/repo/tree/main/skills/demo",
        "title": "demo", "category": "GitHub", "result": "reviewed",
        "source": "github", "version": "b" * 40, "license": "MIT",
        "licenseFiles": {}, "author": "owner", "texts": {"SKILL.md": BODY},
        "blocked": [], "requires": [],
    }
    monkeypatch.setattr(market_reviews.gh, "preview", lambda _wid, _uri: dict(entry))
    monkeypatch.setattr(market_reviews.gh, "online", lambda _wid: True)
    reviewed = market_reviews.preview(root, wid, market_reviews.Request(location=entry["location"]))
    ticket = preview(client, path, "hub-install", {
        "name": reviewed["id"], "version": reviewed["version"]})
    assert ticket["status"] == "previewed", ticket
    result = execute(client, path, "hub-install", {
        "name": reviewed["id"], "version": reviewed["version"]},
        confirmation=ticket["confirmation"])
    assert result["result"]["success"], result
    lock = json.loads((profile() / "skills" / ".hub" / "lock.json").read_text(encoding="utf-8"))
    assert lock["installed"]["demo"]["content_hash"]
    assert (profile() / "skills" / "demo" / "SKILL.md").read_text(encoding="utf-8") == BODY


def test_publication_and_unscoped_remote_writes_stay_blocked(service, monkeypatch):
    from misaka.serve import market_github
    monkeypatch.setattr(market_github, "online", lambda _wid: True)
    client, _, _, path = service
    calls = []
    monkeypatch.setattr("misaka.core.skills.distribution._run", lambda *a, **k: calls.append(1))
    published = client.post(path + "/execute", json=request(
        "hub-publish", {"name": "demo", "repo": "owner/repo"}))
    assert published.status_code == 403
    remote = preview(client, path, "sync-push")
    assert remote["status"] == "previewed" and remote["preview"]["remoteOrigin"], remote
    denied = client.post(path + "/execute", json=request(
        "sync-push", confirmation=remote["confirmation"]))
    assert denied.status_code == 409
    assert not calls


def test_mode_and_ledger_rollback_are_confirmed_and_role_scoped(service):
    from misaka.core.skills import manage, write
    from misaka.serve import workspaces

    client, root, wid, path = service
    allow()
    workspace = workspaces.workspace_path(root, wid)
    content = BODY.replace("name: demo", "name: rollback-demo")
    created = manage.manage(action="create", name="rollback-demo", content=content,
                            profile_dir=str(profile()), workspace=str(workspace))
    assert created["success"], created
    ledger_id = created["ledger_id"]
    mode = preview(client, path, "mode", {"name": "allow"})
    assert execute(client, path, "mode", {"name": "allow"},
                   confirmation=mode["confirmation"])["result"]["mode"] == "allow"
    rollback = preview(client, path, "rollback", {"name": ledger_id})
    assert rollback["status"] == "previewed", rollback
    assert execute(client, path, "rollback", {"name": ledger_id},
                   confirmation=rollback["confirmation"])["result"]["success"]
    assert not (profile() / "skills" / "rollback-demo").exists()

    other = profile().parent / "other-role"
    payload = {"version": 2, "profile_dir": str(other), "workspace": str(workspace),
               "operations": [], "visible_roots": [], "bases": {}, "bound_names": []}
    pending = write.stage(payload, summary="another role")
    listed = execute(client, path, "pending")["result"]["pending"]
    assert all(row["id"] != pending["id"] for row in listed)
    denied = preview(client, path, "approve", {"name": pending["id"]})
    assert denied["status"] == "rejected" and "不属于当前角色" in denied["error"]


def test_local_bundled_curator_and_device_controls(service):
    client, _, _, path = service
    allow()
    for operation, arguments in (
        ("bundled-sync", {}),
        ("curator-pause", {}),
        ("curator-resume", {}),
        ("sync-device", {"name": "test-device"}),
        ("org-clear", {}),
    ):
        ticket = preview(client, path, operation, arguments)
        assert ticket["status"] == "previewed", (operation, ticket)
        result = execute(client, path, operation, arguments,
                         confirmation=ticket["confirmation"])
        assert result["result"]["success"], (operation, result)


def test_every_read_only_operation_is_side_effect_free_and_model_free(service, monkeypatch):
    client, root, wid, path = service
    from misaka.serve import skills

    allow()
    make_skill()
    monkeypatch.setenv("MISAKA_OFFLINE", "1")
    model_calls = []

    def forbidden_model(*_args, **_kwargs):
        model_calls.append(1)
        raise AssertionError("read-only Skills operation dispatched a model")

    monkeypatch.setattr("misaka.core.skills.operations.run_llm_review", forbidden_model)
    arguments = {
        "list": {}, "scan": {}, "pending": {}, "ledger": {}, "usage": {},
        "audit": {"name": "demo"}, "setup": {"name": "demo"},
        "hub-browse": {}, "hub-search": {"query": "interview"},
        "hub-inspect": {"name": "demo"}, "hub-installed": {},
        "hub-update-check": {}, "hub-snapshot-export": {}, "tap-list": {},
        "bundled-diff": {"name": "demo"}, "bundled-modified": {},
        "optional-list": {}, "sync-status": {}, "curator-status": {},
        "generation-status": {}, "backups": {}, "mode": {},
    }
    declared = {
        row.id for row in catalog_core.OPERATIONS
        if row.execution_mode in {"read", "read-or-preview-execute"}
    }
    assert set(arguments) == declared
    scope, _ = skills._scope(root, wid)
    before = skills._base_digest(scope, "list")
    for operation, values in arguments.items():
        response = client.post(path + "/execute", json=request(operation, values))
        if operation in {"hub-inspect", "hub-update-check"}:
            assert response.status_code == 403, (operation, response.text)
        else:
            assert response.status_code == 200, (operation, response.text)
            assert response.json()["status"] != "unknown", (operation, response.json())
        assert skills._base_digest(scope, "list") == before, operation
    assert model_calls == []


MUTATION_ARGUMENTS = {
    "approve": {}, "reject": {}, "rollback": {}, "mode": {"name": "allow"},
    "adopt": {"name": "demo"}, "pin": {"name": "demo"}, "unpin": {"name": "demo"},
    "archive": {"name": "demo"}, "restore": {"name": "demo"},
    "hub-install": {"name": "owner/repo/demo"}, "hub-uninstall": {"name": "demo"},
    "hub-update": {"name": "demo"},
    "hub-snapshot-import": {"snapshot": {"skills": [], "taps": []}},
    "hub-publish": {"name": "demo", "repo": "owner/repo"},
    "tap-add": {"name": "owner/repo", "category": "skills/"},
    "tap-remove": {"name": "owner/repo"}, "bundled-sync": {},
    "bundled-opt-in": {}, "bundled-opt-out": {}, "bundled-remove": {},
    "bundled-reset": {"name": "demo"}, "optional-restore": {"name": "demo"},
    "sync-on": {"name": "demo"}, "sync-off": {"name": "demo"},
    "sync-device": {"name": "test-device"},
    "sync-pull": {"remote_origin": "http://127.0.0.1:9/mock"},
    "sync-push": {"remote_origin": "http://127.0.0.1:9/mock"},
    "org-clear": {}, "org-propose": {"name": "demo", "remote_origin": "http://127.0.0.1:9/mock"},
    "org-pull": {"remote_origin": "http://127.0.0.1:9/mock"},
    "curator-run": {}, "curator-pause": {}, "curator-resume": {},
    "generation-activate": {"expected_digest": "a" * 64},
    "backup": {"reason": "dispatch"}, "restore-backup": {"name": "2026-12-16T00-00-00Z"},
}


@pytest.mark.parametrize("operation", [row.id for row in catalog_core.OPERATIONS
                                      if row.execution_mode == "preview-execute"])
def test_every_mutation_has_an_explicit_service_dispatch(service, monkeypatch, operation):
    from misaka.core.skills import distribution, manage, operations, write
    from misaka.serve import skills

    client, root, wid, path = service
    allow()
    make_skill()
    calls = []

    def dispatched(owner, name, *_args, **_kwargs):
        calls.append((owner, name))
        return {"success": True, "owner": owner}

    arguments = dict(MUTATION_ARGUMENTS[operation])
    if operation in {"approve", "reject"}:
        scope, _ = skills._scope(root, wid)
        pending = write.stage({
            "version": 2, "profile_dir": str(scope.profile), "workspace": str(scope.workspace),
            "operations": [], "visible_roots": [], "bases": {}, "bound_names": [],
        }, summary="dispatch fixture")
        arguments["name"] = pending["id"]
    elif operation == "rollback":
        from misaka.serve import workspaces
        scope, _ = skills._scope(root, wid)
        created = manage.manage(
            action="create", name="rollback-demo",
            content=BODY.replace("name: demo", "name: rollback-demo"),
            profile_dir=str(scope.profile), workspace=str(workspaces.workspace_path(root, wid)),
        )
        assert created["success"], created
        arguments["name"] = created["ledger_id"]

    monkeypatch.setattr(distribution, "execute", lambda _operation, name=None, *a, **k: dispatched("distribution", name))
    if operation not in distribution.OPERATIONS:
        monkeypatch.setattr(operations, "execute", lambda _operation, name=None, *a, **k: dispatched("operations", name))
    monkeypatch.setattr(skills, "_assert_online", lambda _wid: None)
    monkeypatch.setattr(skills, "_remote_origin", lambda _scope: "http://127.0.0.1:9/mock")
    monkeypatch.setattr(layers, "write_skills_config", lambda cfg: calls.append(("mode", cfg["skill_write_mode"])))
    monkeypatch.setattr(manage, "apply_pending", lambda _record: dispatched("manage", "approve"))
    monkeypatch.setattr(write, "discard_pending", lambda _pending: None)
    monkeypatch.setattr(write, "record", lambda *args, **kwargs: calls.append(("write", args[0])))
    monkeypatch.setattr(write, "rollback", lambda _entry: (calls.append(("write", "rollback")) or (True, "ok")))

    if operation == "hub-publish":
        response = client.post(path + "/execute", json=request(operation, arguments))
        assert response.status_code == 403
        assert calls == []
        return
    ticket = preview(client, path, operation, arguments)
    assert ticket["status"] == "previewed", (operation, ticket)
    calls.clear()
    receipt = execute(client, path, operation, arguments, confirmation=ticket["confirmation"])
    assert receipt["status"] == "completed", (operation, receipt)
    if operation in distribution.OPERATIONS:
        assert calls == [("distribution", arguments.get("name"))], (operation, calls)
    elif operation in {"adopt", "pin", "unpin", "sync-on", "sync-off", "curator-run",
                       "curator-pause", "curator-resume"}:
        assert calls == [("operations", arguments.get("name"))], (operation, calls)
    elif operation == "mode":
        assert calls == [("mode", "allow")], (operation, calls)
    elif operation == "approve":
        assert calls == [("manage", "approve")], (operation, calls)
    elif operation == "reject":
        assert calls == [("write", "reject")], (operation, calls)
    elif operation == "rollback":
        assert calls == [("write", "rollback")], (operation, calls)


def test_gui_skill_state_survives_service_reopen(tmp_path):
    root = tmp_path / "service"
    with browser(root) as client:
        wid = client.post(API, json={"name": "Skills"}).json()["id"]
        path = f"{API}/{wid}/skills"
        allow()
        original = make_skill("demo")
        second = make_skill("second", BODY.replace("name: demo", "name: second"))
        demo_bytes, second_bytes = original.read_bytes(), second.read_bytes()
        pinned = preview(client, path, "pin", {"name": "demo"})
        assert execute(client, path, "pin", {"name": "demo"},
                       confirmation=pinned["confirmation"])["result"]["success"]
        archived = preview(client, path, "archive", {"name": "second"})
        assert execute(client, path, "archive", {"name": "second"},
                       confirmation=archived["confirmation"])["result"]["success"]
        backup = preview(client, path, "backup", {"reason": "reopen"})
        made = execute(client, path, "backup", {"reason": "reopen"},
                       confirmation=backup["confirmation"])
        backup_id = made["result"]["path"].replace("\\", "/").rsplit("/", 1)[-1]

    with browser(root) as client:
        listed = execute(client, path, "list")["result"]["skills"]
        names = {row["name"] for row in listed}
        assert "demo" in names and "second" not in names and "private-role" not in names
        usage = execute(client, path, "usage")["result"]["skills"]
        assert next(row for row in usage if row["name"] == "demo")["pinned"] is True
        backups = execute(client, path, "backups")["result"]["backups"]
        assert backup_id in {row["id"] for row in backups}
        assert execute(client, path, "ledger")["result"]["entries"]

        restored = preview(client, path, "restore", {"name": "second"})
        assert execute(client, path, "restore", {"name": "second"},
                       confirmation=restored["confirmation"])["result"]["success"]
        assert (profile() / "skills" / "second" / "SKILL.md").read_bytes() == second_bytes

        original.write_bytes(demo_bytes + b"\nChanged after restart.\n")
        rollback = preview(client, path, "restore-backup", {"name": backup_id})
        assert execute(client, path, "restore-backup", {"name": backup_id},
                       confirmation=rollback["confirmation"])["result"]["success"]
        assert original.read_bytes() == demo_bytes


def test_remote_reads_that_install_files_declare_local_writes():
    for name in ("hub-install", "hub-update", "hub-snapshot-import", "sync-pull", "org-pull"):
        assert set(catalog_core.get(name).permissions) == {"local.read", "local.write", "network.read"}
    assert "local.write" not in catalog_core.get("hub-update-check").permissions


def test_install_accepts_resolved_short_name_but_checks_reviewed_identity(monkeypatch):
    from types import SimpleNamespace

    from misaka.core.skills import distribution
    from misaka.core.skills.vendor import (
        skills_hub,
        skills_hub_install,
        skills_hub_search,
    )

    full = "owner/repo/skills/demo"
    bundle = SimpleNamespace(identifier=full, name="demo", source="github", metadata={}, files={"SKILL.md": BODY})
    source = SimpleNamespace(inspect=lambda _: None, fetch=lambda identifier: bundle if identifier == full else None)
    monkeypatch.setattr(skills_hub_search, "unified_search", lambda *_args, **_kwargs: [bundle])
    monkeypatch.setattr(skills_hub, "HubLockFile", lambda: SimpleNamespace(get_installed=lambda _: None))
    seen = []

    def stop_at_quarantine(item):
        seen.append(item.identifier)
        raise RuntimeError("reached quarantine")

    monkeypatch.setattr(skills_hub_install, "quarantine_bundle", stop_at_quarantine)
    with pytest.raises(RuntimeError, match="reached quarantine"):
        distribution._install("demo", sources=[source])
    with pytest.raises(ValueError, match="identity"):
        distribution._install("demo", sources=[], bundle=bundle)
    source.fetch = lambda _: SimpleNamespace(identifier="other/repo/demo")
    with pytest.raises(ValueError, match="identity"):
        distribution._install("demo", sources=[source])
    assert seen == [full]
