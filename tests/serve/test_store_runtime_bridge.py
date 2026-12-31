"""Runtime bridge tests for global skills in desktop chat, worker sandbox, and desk_runner."""
from __future__ import annotations

import inspect
import shutil
import sqlite3
from contextlib import closing

import pytest
from starlette.exceptions import HTTPException
from test_desk import browser

from misaka.config import home
from misaka.serve import market, store, worker

API = "/api/v1/workspaces"


def test_legacy_override_is_readable_before_migration_and_rotates_on_write():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "CREATE TABLE desk_skill_overrides (workspace TEXT, skill_id TEXT, "
            "enabled INTEGER, role TEXT, updated_at REAL, PRIMARY KEY(workspace, skill_id))"
        )
        db.execute("INSERT INTO desk_skill_overrides VALUES('w', 's', 1, 'reader', 100)")
        db.execute("PRAGMA query_only=ON")
        assert store._read_overrides(db, "w")["s"]["role"] == "reader"
        db.execute("PRAGMA query_only=OFF")
        store._save_override(db, "w", "new", False)
        assert store._read_overrides(db, "w")["s"]["role"] == "reader"
        store._save_override(db, "w", "s", True, "editor")
        grant = store._read_overrides(db, "w")["s"]["grant"]
        store._save_override(db, "w", "s", True, "reader")
        assert grant and grant != store._read_overrides(db, "w")["s"]["grant"]


@pytest.fixture
def bridge_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MISAKA_OFFLINE", "")
    root = tmp_path / "service"
    with browser(root) as client:
        wid_a = client.post(API, json={"name": "WorkspaceA"}).json()["id"]
        wid_b = client.post(API, json={"name": "WorkspaceB"}).json()["id"]
        yield client, root, wid_a, wid_b


def test_installed_global_skill_injects_text_instructions_without_enabling_shell(bridge_env):
    client, root, wid_a, _ = bridge_env
    catalog = client.get(f"{API}/{wid_a}/store/catalog").json()
    script_item = next(i for i in catalog["items"] if i["source"] == "bundled" and i["hasScripts"])
    inspected = client.post(f"{API}/{wid_a}/store/inspect", json={"id": script_item["id"]}).json()

    installed = client.post(
        f"{API}/{wid_a}/store/install",
        json={"id": script_item["id"], "trustConfirmed": True, "digest": inspected["digest"]},
    )
    assert installed.status_code == 200, installed.text

    # Chat instruction path (used by sessions.py and worker.py) must accept global skill choices
    choice = {
        "id": script_item["id"],
        "version": installed.json()["digest"][:12],
        "role": "总管",
        "title": script_item["title"],
        "digest": inspected["digest"],
    }
    guide = market.chat_instructions(root, wid_a, [choice], "请根据材料整理")
    assert script_item["name"] in guide
    assert "不得绕过桌面端无 Shell 沙箱" in guide

    # Worker must strictly preserve its no-shell sandbox flags
    worker_src = inspect.getsource(worker._run)
    assert '"--no-extensions"' in worker_src
    assert '"--no-mcp"' in worker_src
    assert "ask_user.ASK_USER_QUESTION_TOOL_NAME" in worker_src


def test_removed_global_skill_stale_override_gracefully_skips_without_500(bridge_env):
    client, root, wid_a, _ = bridge_env
    catalog = client.get(f"{API}/{wid_a}/store/catalog").json()
    pure_item = next(i for i in catalog["items"] if i["trustTier"] == "bundled_offline")
    res = client.post(f"{API}/{wid_a}/store/install", json={"id": pure_item["id"]})
    assert res.status_code == 200, res.text

    # Simulate external CLI uninstall by removing the skill directory from disk
    skills_dir = home.path("roles_root") / "last_order" / "skills"
    skill_mds = list(skills_dir.rglob("SKILL.md"))
    assert skill_mds
    for md in skill_mds:
        shutil.rmtree(md.parent)

    # 1. /store/catalog must degrade cleanly without 500
    after = client.get(f"{API}/{wid_a}/store/catalog")
    assert after.status_code == 200, after.text
    refreshed = next(i for i in after.json()["items"] if i["id"] == pure_item["id"])
    assert refreshed["installed"] is False
    assert refreshed["enabled"] is False

    # 2. Stale choice in chat_instructions / resolve_workspace_skill_instructions must skip gracefully
    stale_choice = {
        "id": pure_item["id"],
        "version": "bundled",
        "role": "总管",
        "title": pure_item["title"],
        "digest": res.json()["digest"],
    }
    text, warnings = store.resolve_workspace_skill_instructions(root, wid_a, [stale_choice], "测试问题")
    assert text == ""
    assert warnings and pure_item["id"] in warnings[0]

    # market.chat_instructions must also not raise 500/409 for stale global skills
    guide = market.chat_instructions(root, wid_a, [stale_choice], "测试问题")
    assert guide == ""


def test_workspace_disable_override_blocks_injection_in_that_workspace_only(bridge_env):
    client, root, wid_a, wid_b = bridge_env
    catalog = client.get(f"{API}/{wid_a}/store/catalog").json()
    pure_item = next(i for i in catalog["items"] if i["trustTier"] == "bundled_offline")

    res = client.post(f"{API}/{wid_a}/store/install", json={"id": pure_item["id"]})
    assert res.status_code == 200, res.text
    digest = res.json()["digest"]

    # Disable only in Workspace A; enable in Workspace B
    assert client.post(
        f"{API}/{wid_a}/store/toggle", json={"id": pure_item["id"], "enabled": False}
    ).status_code == 200
    assert client.post(
        f"{API}/{wid_b}/store/toggle", json={"id": pure_item["id"], "enabled": True}
    ).status_code == 200

    choice = {
        "id": pure_item["id"],
        "version": digest[:12],
        "role": "总管",
        "title": pure_item["title"],
        "digest": digest,
    }
    text_a, warnings_a = store.resolve_workspace_skill_instructions(root, wid_a, [choice], "问题")
    text_b, warnings_b = store.resolve_workspace_skill_instructions(root, wid_b, [choice], "问题")
    assert text_a == ""
    assert warnings_a
    assert pure_item["name"] in text_b
    assert not warnings_b


def test_desk_attach_and_validate_support_enabled_global_skill(bridge_env):
    client, root, wid_a, _ = bridge_env
    catalog = client.get(f"{API}/{wid_a}/store/catalog").json()
    pure_item = next(i for i in catalog["items"] if i["trustTier"] == "bundled_offline")
    res = client.post(f"{API}/{wid_a}/store/install", json={"id": pure_item["id"]})
    assert res.status_code == 200, res.text
    digest = res.json()["digest"]

    run = {
        "practice": False,
        "question": "梳理档案脉络",
        "stages": [{"by": "总管", "kind": "draft"}],
    }
    market.attach(
        root,
        wid_a,
        run,
        {
            "id": pure_item["id"],
            "version": digest[:12],
            "role": "总管",
            "title": pure_item["title"],
            "digest": digest,
        },
    )
    assert run["method"]["id"] == pure_item["id"]
    prompt, applied = market.apply_method(root, wid_a, run, {"by": "总管", "kind": "draft"}, "原始提示")
    assert applied is not None
    assert pure_item["name"] in prompt
    assert "原始提示" in prompt

    for enabled in (False, True):
        response = client.post(
            f"{API}/{wid_a}/store/toggle", json={"id": pure_item["id"], "enabled": enabled}
        )
        assert response.status_code == 200
    with pytest.raises(HTTPException) as revoked:
        market.validate(root, wid_a, run)
    assert revoked.value.status_code == 409


def test_global_choices_require_digest(bridge_env):
    _, root, wid, _ = bridge_env
    skill = store._scope(root, wid).profile / "skills" / "example"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("example", encoding="utf8")
    choice = {"id": "local/example", "role": "总管", "version": "1", "title": "Example"}
    run = {"practice": False, "stages": [{"by": "总管", "kind": "draft"}]}
    with pytest.raises(HTTPException) as chat:
        market.chat_instructions(root, wid, [choice], "test")
    assert chat.value.status_code == 409
    with pytest.raises(HTTPException) as desk:
        market.attach(root, wid, run, choice)
    assert desk.value.status_code == 409
    text, warnings = store.resolve_workspace_skill_instructions(root, wid, [choice])
    assert not text and warnings


def test_chat_instructions_enforces_workspace_role_restriction(bridge_env):
    client, root, wid_a, _wid_b = bridge_env
    catalog = client.get(f"{API}/{wid_a}/store/catalog").json()
    pure_item = next(
        i for i in catalog["items"]
        if i["trustTier"] == "bundled_offline" and not i["hasScripts"] and not i["isUpstreamStub"]
    )
    inst = client.post(f"{API}/{wid_a}/store/install", json={"id": pure_item["id"]})
    assert inst.status_code == 200
    digest = inst.json()["digest"]

    # Restrict skill to a specific Sister role in workspace A
    toggled = client.post(
        f"{API}/{wid_a}/store/toggle",
        json={"id": pure_item["id"], "enabled": True, "role": "史料校勘"},
    )
    assert toggled.status_code == 200

    # Chat for "总管" must NOT receive the Sister-restricted skill
    text, warnings = store.resolve_workspace_skill_instructions(
        root,
        wid_a,
        [{"id": pure_item["id"], "version": digest[:12], "role": "总管", "title": pure_item["title"], "digest": digest}],
    )
    assert text == ""
    assert warnings and any("史料校勘" in w or "成员" in w for w in warnings)

    # Matching role receives the skill cleanly
    text_ok, warnings_ok = store.resolve_workspace_skill_instructions(
        root,
        wid_a,
        [{"id": pure_item["id"], "version": digest[:12], "role": "史料校勘", "title": pure_item["title"], "digest": digest}],
    )
    assert pure_item["name"] in text_ok
    assert warnings_ok == []
