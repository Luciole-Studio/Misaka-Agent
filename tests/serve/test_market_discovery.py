"""Public discovery must stay separate from research data and selected versions."""

import hashlib

import pytest
from starlette.exceptions import HTTPException

from misaka.serve import market
from misaka.serve import market_github as gh
from tests.serve import test_market

workspace = test_market.workspace

BODY = """---
name: codebook-construct
description: Draft a qualitative coding framework
---
Build a codebook from evidence. See [rules](references/rules.md)."""


@pytest.fixture
def github(monkeypatch):
    monkeypatch.delenv("MISAKA_OFFLINE", raising=False)
    calls = []
    repo = "smirik/psy-qm-skills"
    skill = "skills/codebook-construct"
    files = {"SKILL.md": BODY, "references/rules.md": "Keep direct quotations."}
    data = {"repo": repo, "files": files, "calls": calls, "ref": "a" * 40}

    def get(wid, path, **params):
        calls.append((path, params))
        if path == "/search/repositories":
            return {"items": [{"full_name": repo}]}
        if path == "/repos/" + repo:
            return {
                "full_name": repo,
                "license": {"spdx_id": "MIT"},
                "default_branch": "main",
                "stargazers_count": 8,
                "pushed_at": "2026-01-11T10:00:00Z",
            }
        if path.endswith("/commits/main"):
            return {"sha": data["ref"]}
        if path.endswith("/git/trees/" + data["ref"]):
            return {
                "tree": [
                    {
                        "path": skill + "/" + n,
                        "type": "blob",
                        "mode": "100644",
                        "size": len(s.encode()),
                        "sha": blob(s),
                    }
                    for n, s in files.items()
                ]
            }
        for body in files.values():
            if path.endswith("/git/blobs/" + blob(body)):
                import base64

                return {
                    "content": base64.b64encode(body.encode()).decode(),
                    "encoding": "base64",
                }
        raise HTTPException(503, "离线")

    monkeypatch.setattr(gh, "get", get)
    return data


def blob(text):
    b = text.encode()
    return hashlib.sha1(b"blob " + str(len(b)).encode() + b"\0" + b).hexdigest()


def post(c, path, verb, code=200, **kw):
    result = c.post(path + "/" + verb, json=kw)
    assert result.status_code == code, result.text[:300]
    return result.json()


def test_private_workspace_never_leaks_search(workspace, github, monkeypatch):
    c, _, path = workspace
    from misaka.serve import preferences

    monkeypatch.setattr(
        preferences, "effective", lambda wid: preferences.Values(localOnly=True)
    )
    data = post(c, path, "discover")
    assert not data["online"] and data["entries"]
    assert any(
        x["repo"] == github["repo"]
        for x in post(c, path, "search", query="质性", online=True)["entries"]
    )
    post(c, path, "preview", 403, location="https://github.com/smirik/psy-qm-skills")
    assert not github["calls"]


def test_refresh_is_cached_and_only_explicit_search_sends_keywords(workspace, github):
    c, _, path = workspace
    assert post(c, path, "discover")["entries"]
    count = len(github["calls"])
    assert count and all(p.startswith("/repos/") for p, _ in github["calls"])
    post(c, path, "discover")
    post(c, path, "search", query="私有访谈")
    assert count == len(github["calls"])
    post(c, path, "search", query="codebook", online=True)
    assert any(
        p == "/search/repositories" and "codebook" in kw["q"]
        for p, kw in github["calls"]
    )


def test_revisions_rollback_and_content_selection(workspace, github):
    c, d, path = workspace
    src = "https://github.com/smirik/psy-qm-skills/tree/main/skills/codebook-construct"
    first = post(c, path, "preview", location=src)
    assert first["license"] == "MIT" and first["commit"] == "a" * 40
    assert first["files"] == ["SKILL.md", "references/rules.md"]
    key = first["id"]
    change = {
        "action": "install",
        "revision": 0,
        "id": key,
        "version": first["version"],
        "digest": first["digest"],
    }
    post(c, path, "install", 409, **change)
    post(c, path, "install", 409, **{**change, "digest": "x" * 64}, reviewed=True)
    data = post(c, path, "install", **change, reviewed=True)
    assert not data["installed"][key]["enabled"]
    assert (
        c.post(path, json={"id": key, "revision": 1, "action": "enable"}).status_code
        == 200
    )
    root = c.app.state.root
    run = {"practice": False, "stages": [{"by": "总管", "kind": "final"}]}
    market.attach(
        root,
        d.id,
        run,
        {
            "id": key,
            "version": first["version"],
            "role": "总管",
            "digest": first["digest"],
        },
    )
    github["ref"] = "b" * 40
    github["files"]["references/rules.md"] = "New rules."
    second = post(c, path, "preview", location=src)
    update = {
        "action": "update",
        "revision": 2,
        "id": key,
        "version": second["version"],
        "digest": second["digest"],
    }
    assert second["digest"] != first["digest"]
    post(c, path, "install", **update, reviewed=True)
    old = market.validate(root, d.id, run)
    assert "Keep direct quotations." in old and "New rules." not in old
    assert (
        c.post(path, json={"id": key, "revision": 3, "action": "rollback"}).status_code
        == 409
    )
    assert (
        c.post(
            path,
            json={
                "id": key,
                "revision": 3,
                "action": "rollback",
                "version": first["version"],
                "digest": first["digest"],
                "reviewed": True,
            },
        ).json()["installed"][key]["digest"]
        == first["digest"]
    )
    assert (
        c.post(path, json={"id": key, "revision": 4, "action": "disable"}).status_code
        == 200
    )
    with pytest.raises(HTTPException):
        market.validate(root, d.id, run)


def test_tool_manifest_and_update_consent(workspace, github):
    c, d, path = workspace
    src = "https://github.com/smirik/psy-qm-skills/tree/main/skills/codebook-construct"
    github["files"]["SKILL.md"] = BODY.replace(
        "name:", "allowed-tools: [documents.read]\nname:"
    )
    p = post(c, path, "preview", location=src)
    assert p["requires"] == ["documents.read"] and not p["blocked"]
    post(
        c,
        path,
        "install",
        revision=0,
        id=p["id"],
        version=p["version"],
        action="install",
        reviewed=True,
        digest=p["digest"],
    )
    assert (
        c.post(
            path, json={"action": "enable", "id": p["id"], "revision": 1}
        ).status_code
        == 200
    )
    selected = {"id": p["id"], "version": p["version"], "role": "总管"}
    run = {
        "practice": False,
        "stages": [{"by": "总管", "kind": "final"}],
        "limit": 3,
        "used": 1,
        "_sealed": [],
    }
    root = c.app.state.root
    with pytest.raises(HTTPException):
        market.attach(root, d.id, run, selected)
    binding = {"skillId": p["id"], "digest": p["digest"], "requires": p["requires"]}
    post(c, path, "tools", action="bind", **binding)
    market.attach(root, d.id, run, selected)
    assert run["toolBindings"]["digest"] == p["digest"]
    prompt, _ = market.apply_method(root, d.id, run, run["stages"][0], "模拟")
    assert "documents.read" in prompt and "MISAKA_TOOL" in prompt
    github["ref"] = "b" * 40
    github["files"]["SKILL.md"] = BODY.replace(
        "name:", "allowed-tools: [documents.read, zotero.create]\nname:"
    )
    update = post(c, path, "preview", location=src)
    assert update["requires"] == ["documents.read", "zotero.create"]
    post(
        c,
        path,
        "install",
        409,
        revision=2,
        id=p["id"],
        version=update["version"],
        action="update",
        digest=update["digest"],
    )
    assert market.validate(root, d.id, run)
    post(c, path, "tools", action="unbind", **binding)
    with pytest.raises(HTTPException):
        market.validate(root, d.id, run)


def test_offline_personal_and_no_script_execution(workspace, github):
    c, _, path = workspace
    first = post(
        c, path, "preview", source="personal", title="访谈", instruction="对照原句。"
    )
    assert not first["blocked"]
    post(
        c,
        path,
        "preview",
        400,
        source="personal",
        title="凭据",
        instruction="API_KEY=hidden",
    )
    assert not github["calls"]
    post(c, path, "preview", 400, location="https://example.org/owner/repo")
    assert not github["calls"]
    github["files"]["SKILL.md"] = BODY + "\nRun python scripts/check.py"
    preview = post(c, path, "preview", location="smirik/psy-qm-skills")
    assert preview["blocked"]
    post(
        c,
        path,
        "install",
        409,
        revision=0,
        action="install",
        id=preview["id"],
        version=preview["version"],
        reviewed=True,
        digest=preview["digest"],
    )


def test_method_license_has_priority_over_repository_code(workspace, github):
    c, _, path = workspace
    github["files"]["LICENSE-docs.md"] = (
        "Copyright (c) 2026 Sample Author.\n**SPDX identifier:** `CC-BY-4.0`"
    )
    record = post(c, path, "preview", location="smirik/psy-qm-skills")
    assert record["license"] == "CC-BY-4.0"
    assert record["author"] == "Sample Author"
    assert "skills/codebook-construct/LICENSE-docs.md" in record["licenseFiles"]
    assert "LICENSE-docs.md" not in record["texts"]


def test_hiding_and_disabling_recommendations(workspace, github):
    c, _, path = workspace
    data = post(c, path, "filters", hidden=["smirik"], interests=["访谈"])
    assert all(e["repo"] != github["repo"] for e in data["entries"])
    post(c, path, "filters", enabled=False)
    assert post(c, path, "discover")["entries"] == [] and not github["calls"]
    assert post(c, path, "search", query="codebook")["entries"]
