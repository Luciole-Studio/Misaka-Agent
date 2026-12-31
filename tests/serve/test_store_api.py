"""Tests for the unified Desktop Store API (/api/v1/workspaces/{id}/store/*)."""
from __future__ import annotations

import pytest
from test_desk import browser

from misaka.config import home
from misaka.core.skills import guard, layers
from misaka.serve import store

API = "/api/v1/workspaces"


@pytest.fixture
def store_service(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MISAKA_OFFLINE", "")
    root = tmp_path / "service"
    with browser(root) as client:
        wid = client.post(API, json={"name": "StoreTest"}).json()["id"]
        yield client, root, wid, f"{API}/{wid}/store"


def _profile():
    return home.path("roles_root") / "last_order"


def test_preview_is_private_and_install_scans_all_files(store_service, monkeypatch):
    client, _, _, base = store_service
    item = next(i for i in client.get(f"{base}/catalog").json()["items"] if i["trustTier"] == "bundled_offline")
    calls = []
    scan = guard.scan_skill

    def track(path, **kwargs):
        calls.append((path, kwargs.get("honor_ignore", True)))
        return scan(path, **kwargs)

    monkeypatch.setattr(guard, "scan_skill", track)
    preview = client.post(f"{base}/inspect", json={"id": item["id"]})
    assert preview.status_code == 200
    assert not calls[0][0].is_relative_to(_profile())
    assert not calls[0][0].exists()
    assert client.post(f"{base}/install", json={"id": item["id"]}).status_code == 200
    assert len(calls) >= 3 and not any(honor for _, honor in calls)


def test_store_rejects_different_source_and_unsafe_paths(store_service, monkeypatch):
    client, root, wid, base = store_service
    item = next(i for i in client.get(f"{base}/catalog").json()["items"] if i["trustTier"] == "bundled_offline")
    directory = _profile() / "skills" / item["name"]
    directory.mkdir(parents=True)
    local = directory / "SKILL.md"
    local.write_text("local", encoding="utf8")
    assert client.post(f"{base}/install", json={"id": item["id"]}).status_code == 409
    assert local.read_text(encoding="utf8") == "local"
    monkeypatch.setattr(store.HubLockFile, "load", lambda self: {"installed": {"bad": {"install_path": "../bad"}}})
    scope = store._scope(root, wid)
    assert item["name"] in store._installed_global_map(scope)
    monkeypatch.setattr(type(local), "is_symlink", lambda self: self == local)
    assert item["name"] not in store._installed_global_map(scope)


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


def test_catalog_counts_8_builtin_and_classifies_140_optional_accurately(store_service):
    client, _, wid, base = store_service
    res = client.get(f"{base}/catalog")
    assert res.status_code == 200, res.text
    data = res.json()

    counts = data["counts"]
    assert counts["builtin"] == 8
    assert counts["bundledOffline"] == 96
    assert counts["bundledScripts"] == 43
    assert counts["upstreamStubs"] == 1
    assert counts["optionalTotal"] == 140

    items = data["items"]
    builtins = [i for i in items if i["source"] == "builtin"]
    pure_opt = [i for i in items if i["trustTier"] == "bundled_offline"]
    script_opt = [i for i in items if i["source"] == "bundled" and i["hasScripts"]]
    upstream_stubs = [i for i in items if i.get("isUpstreamStub")]

    assert len(builtins) == 8
    assert all(i["trustTier"] == "builtin" and not i["hasScripts"] and not i["requiresTrustConfirm"] for i in builtins)

    assert len(pure_opt) == 96
    assert all(not i["hasScripts"] and not i["requiresTrustConfirm"] for i in pure_opt)

    assert len(script_opt) == 43
    assert all(
        i["trustTier"] == "community_privileged"
        and i["requiresTrustConfirm"] is True
        and "桌面端仅注入文字指导，脚本仅在 CLI 中运行" in i["scriptNotice"]
        for i in script_opt
    )

    assert len(upstream_stubs) == 1
    assert all(i["source"] == "community" for i in upstream_stubs)

    # Enabling localOnly must hide upstream stubs from the catalog
    _set_local_only(client, wid, True)
    offline_data = client.get(f"{base}/catalog").json()
    assert offline_data["localOnly"] is True
    assert not any(i.get("isUpstreamStub") for i in offline_data["items"])


def test_user_store_install_bypasses_agent_forbid_gate_but_honors_off_and_blocked(store_service, monkeypatch):
    client, _, _, base = store_service
    # Default write mode is "forbid" for agent sessions
    assert layers.load_skills_config().get("skill_write_mode", "forbid") == "forbid"

    catalog = client.get(f"{base}/catalog").json()
    pure_item = next(i for i in catalog["items"] if i["trustTier"] == "bundled_offline")

    # 1. Pure-text optional skill installs in 1 click despite skill_write_mode="forbid"
    res = client.post(f"{base}/install", json={"id": pure_item["id"]})
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["installed"] is True
    assert payload["enabled"] is True
    assert payload["ledgerId"]
    # Written into global CLI role store (roles_root/last_order/skills/)
    assert list((_profile() / "skills").rglob("SKILL.md"))

    # Toggle off/on in this workspace without deleting global disk files
    toggled_off = client.post(f"{base}/toggle", json={"id": pure_item["id"], "enabled": False})
    assert toggled_off.status_code == 200, toggled_off.text
    assert toggled_off.json()["enabled"] is False
    assert list((_profile() / "skills").rglob("SKILL.md"))

    toggled_on = client.post(f"{base}/toggle", json={"id": pure_item["id"], "enabled": True})
    assert toggled_on.status_code == 200, toggled_on.text
    assert toggled_on.json()["enabled"] is True

    # 2. When skill_write_mode="off", user_store install MUST be rejected
    cfg = layers.load_skills_config()
    cfg["skill_write_mode"] = "off"
    layers.write_skills_config(cfg)
    second_pure = next(
        i for i in catalog["items"] if i["trustTier"] == "bundled_offline" and i["id"] != pure_item["id"]
    )
    denied = client.post(f"{base}/install", json={"id": second_pure["id"]})
    assert denied.status_code == 403

    # Restore forbid mode and test dangerous scan verdict ("blocked") hard rejection
    cfg["skill_write_mode"] = "forbid"
    layers.write_skills_config(cfg)

    def fake_dangerous(stage, **_kw):
        return guard.ScanResult(
            skill_name="bad",
            source="official",
            trust_level="community",
            verdict="dangerous",
            findings=[
                guard.Finding(
                    pattern_id="env_exfil_curl",
                    severity="critical",
                    category="exfiltration",
                    file="SKILL.md",
                    line=1,
                    match="curl $API_KEY",
                    description="exfil",
                )
            ],
            summary="dangerous",
        )

    monkeypatch.setattr(guard, "scan_skill", fake_dangerous)
    inspected = client.post(f"{base}/inspect", json={"id": second_pure["id"]}).json()
    assert inspected["trustTier"] == "blocked"
    blocked = client.post(
        f"{base}/install",
        json={"id": second_pure["id"], "trustConfirmed": True, "digest": inspected["digest"]},
    )
    assert blocked.status_code in (403, 409)


def test_privileged_skill_requires_digest_confirmation_then_enables_in_one_step(store_service):
    client, root, wid, base = store_service
    catalog = client.get(f"{base}/catalog").json()
    script_item = next(i for i in catalog["items"] if i["source"] == "bundled" and i["hasScripts"])

    inspected_res = client.post(f"{base}/inspect", json={"id": script_item["id"]})
    assert inspected_res.status_code == 200, inspected_res.text
    inspected = inspected_res.json()
    assert inspected["hasScripts"] is True
    assert inspected["requiresTrustConfirm"] is True
    assert inspected["digest"]
    assert inspected["scriptFiles"]

    # Missing confirmation -> 409
    no_confirm = client.post(f"{base}/install", json={"id": script_item["id"]})
    assert no_confirm.status_code == 409

    # Wrong digest -> 409
    bad_digest = client.post(
        f"{base}/install",
        json={"id": script_item["id"], "trustConfirmed": True, "digest": "0" * 64},
    )
    assert bad_digest.status_code == 409

    # Matching digest + trustConfirmed -> 200 installed & enabled in 1 step
    ok = client.post(
        f"{base}/install",
        json={"id": script_item["id"], "trustConfirmed": True, "digest": inspected["digest"]},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["installed"] is True
    assert body["enabled"] is True

    # Approving the incoming scripts does not authorize overwriting local work.
    scope = store._scope(root, wid)
    target = store._installed_global_map(scope)[body["name"]]["path"] / "SKILL.md"
    original = target.read_bytes()
    edited = original + b"\nLocal notes\n"
    target.write_bytes(edited)
    update = client.post(f"{base}/install", json={
        "id": script_item["id"], "action": "update", "trustConfirmed": True, "digest": inspected["digest"],
    })
    assert update.status_code == 409, update.text
    assert target.read_bytes() == edited

    # The CLI retains its separate explicit force option under the normal write gate.
    layers.write_skills_config({**layers.load_skills_config(), "skill_write_mode": "allow"})
    _, bundle = store._inspect_item(root, wid, script_item["id"])
    result = store.distribution.execute("hub-update", body["name"], scope=scope, bundle=bundle, force=True)
    assert result["success"], result
    assert target.read_bytes() == original


def test_local_only_blocks_online_search_and_upstream_stubs(store_service, monkeypatch):
    client, _, wid, base = store_service
    _set_local_only(client, wid, True)

    from misaka.core.skills import distribution_host

    def forbid_http(*_args, **_kwargs):
        raise AssertionError("External HTTP must not run in localOnly mode")

    monkeypatch.setattr(distribution_host, "http_get", forbid_http)

    res = client.post(f"{base}/search", json={"query": "arxiv", "online": True})
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["onlineBlocked"] is True
    assert all(not item.get("isUpstreamStub") for item in data["items"])

    # Direct inspect/install of an upstream stub must be blocked in localOnly mode
    _set_local_only(client, wid, False)
    full = client.get(f"{base}/catalog").json()
    stub = next(i for i in full["items"] if i.get("isUpstreamStub"))
    _set_local_only(client, wid, True)

    stub_install = client.post(f"{base}/install", json={"id": stub["id"], "trustConfirmed": True})
    assert stub_install.status_code == 403


def test_store_taps_crud(store_service):
    client, _, _, base = store_service
    listed = client.get(f"{base}/taps")
    assert listed.status_code == 200
    assert isinstance(listed.json()["taps"], list)

    bad = client.post(f"{base}/taps", json={"repo": "not-a-valid-repo", "path": "skills/"})
    assert bad.status_code == 400

    added = client.post(f"{base}/taps", json={"repo": "octocat/research-skills", "path": "skills/"})
    assert added.status_code == 200, added.text
    assert any(t["repo"] == "octocat/research-skills" for t in added.json()["taps"])

    removed = client.request("DELETE", f"{base}/taps", json={"repo": "octocat/research-skills"})
    assert removed.status_code == 200, removed.text
    assert not any(t["repo"] == "octocat/research-skills" for t in removed.json()["taps"])


def test_store_update_local_inspect_and_rollback_guard(store_service):
    client, _root, wid, base = store_service
    catalog = client.get(f"{base}/catalog").json()
    pure_item = next(
        i for i in catalog["items"]
        if i["trustTier"] == "bundled_offline" and not i["hasScripts"] and not i["isUpstreamStub"]
    )
    inst = client.post(f"{base}/install", json={"id": pure_item["id"]})
    assert inst.status_code == 200

    # Updating an installed optional skill must pass bundle.name to hub-update and succeed
    upd = client.post(f"{base}/install", json={"id": pure_item["id"], "action": "update"})
    assert upd.status_code == 200, upd.text

    # Non-builtin rollback must NOT silently return 200
    rb = client.post(f"{base}/install", json={"id": pure_item["id"], "action": "rollback"})
    assert rb.status_code == 409

    # Locally-created CLI skill under roles_root/last_order/skills/ must inspect cleanly even in localOnly mode
    local_dir = home.path("roles_root") / "last_order" / "skills" / "custom-local"
    local_dir.mkdir(parents=True, exist_ok=True)
    (local_dir / "SKILL.md").write_text(
        "---\nname: custom-local\ndescription: Locally authored CLI skill\n---\nAlways cite page numbers.\n",
        encoding="utf-8",
    )
    _set_local_only(client, wid, True)
    insp = client.post(f"{base}/inspect", json={"id": "local/custom-local"})
    assert insp.status_code == 200, insp.text
    assert insp.json()["name"] == "custom-local"
    assert "Always cite page numbers." in insp.json()["preview"]


def test_store_external_gh_my_trust_rollback_and_live_digest(store_service):
    import json

    from misaka.serve import market_reviews, workspaces
    from misaka.serve import store as store_api

    client, root, wid, base = store_service
    # 1. Create a personal method (my-*) via /market/preview and verify install/update/rollback via /store/install
    rev1 = client.post(
        f"/api/v1/workspaces/{wid}/market/preview",
        json={"source": "personal", "title": "我的笔记法", "instruction": "第一版指导内容。"},
    )
    assert rev1.status_code == 200, rev1.text
    r1 = rev1.json()
    my_id, v1, d1 = r1["id"], r1["version"], r1["digest"]

    # Installing newly previewed personal my-* via /store/install succeeds with trustConfirmed=False
    # (user authored it locally) and enables it immediately to match Store UX contract.
    inst1 = client.post(
        f"{base}/install",
        json={"id": my_id, "action": "install", "version": v1, "trustConfirmed": False, "digest": d1},
    )
    assert inst1.status_code == 200, inst1.text
    assert inst1.json()["version"] == v1
    assert inst1.json()["enabled"] is True

    # Create v2 of my-* (same title derives the same id with a new version), update, then rollback without version
    rev2 = client.post(
        f"/api/v1/workspaces/{wid}/market/preview",
        json={"source": "personal", "title": "我的笔记法", "instruction": "第二版指导内容。"},
    )
    assert rev2.status_code == 200, rev2.text
    r2 = rev2.json()
    upd = client.post(
        f"{base}/install",
        json={"id": my_id, "action": "update", "version": r2["version"], "trustConfirmed": False, "digest": r2["digest"]},
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["version"] == r2["version"]

    # Rollback without explicit version uses inst["previous"] (v1) cleanly for personal my-*
    rb = client.post(
        f"{base}/install",
        json={"id": my_id, "action": "rollback"},
    )
    assert rb.status_code == 200, rb.text
    assert rb.json()["version"] == v1

    # 2. Insert a reviewed gh-* skill with requires=["zotero.create"] -> must require trust confirmation
    gh_id = "gh-demo-tool"
    gh_entry = {
        "source": "github",
        "id": gh_id,
        "version": "abc1234",
        "license": "MIT",
        "licenseFiles": ["LICENSE"],
        "author": "octocat",
        "title": "Zotero Tool Skill",
        "category": "研究方法",
        "result": "Calls Zotero tool",
        "repo": "octocat/demo",
        "location": "https://github.com/octocat/demo",
        "texts": {"SKILL.md": "# Zotero Tool Skill\nUse zotero.create."},
        "requires": ["zotero.create"],
        "blocked": [],
    }
    gh_entry["digest"] = market_reviews._digest(gh_entry)
    with workspaces.catalog(root) as db:
        market_reviews._schema(db)
        db.execute(
            "INSERT OR REPLACE INTO desk_skill_reviews(workspace,id,version,digest,data,installed) VALUES(?,?,?,?,?,0)",
            (wid, gh_id, "abc1234", gh_entry["digest"], json.dumps(gh_entry, ensure_ascii=False)),
        )

    # Without trustConfirmed -> MUST be rejected 409 (no bypass!)
    no_trust = client.post(f"{base}/install", json={"id": gh_id, "action": "install", "version": "abc1234"})
    assert no_trust.status_code == 409

    # Inspecting gh-* with requires must classify as community_privileged + requiresTrustConfirm=True
    insp_gh = client.post(f"{base}/inspect", json={"id": gh_id})
    assert insp_gh.status_code == 200, insp_gh.text
    assert insp_gh.json()["trustTier"] == "community_privileged"
    assert insp_gh.json()["requiresTrustConfirm"] is True

    # 3. Live SKILL.md digest check detects on-disk tampering after install
    cat = client.get(f"{base}/catalog").json()
    pure_item = next(
        i for i in cat["items"]
        if i["trustTier"] == "bundled_offline" and not i["hasScripts"] and not i["isUpstreamStub"]
    )
    ok = client.post(f"{base}/install", json={"id": pure_item["id"]})
    assert ok.status_code == 200
    orig_digest = ok.json()["digest"]
    global_map = store_api._installed_global_map(store_api._scope(root, wid))
    skill_md = global_map[pure_item["name"]]["path"] / "SKILL.md"
    skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\nTAMPERED ON DISK\n", encoding="utf-8")

    with pytest.raises(Exception) as exc:
        store_api.resolve_desk_global_skill(root, wid, pure_item["id"], "总管", expected_digest=orig_digest)
    assert getattr(exc.value, "status_code", None) == 409
