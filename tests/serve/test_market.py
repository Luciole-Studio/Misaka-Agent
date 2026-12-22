"""Exercise a paired local workspace and its own immutable method releases."""

import pytest
from starlette.exceptions import HTTPException

from misaka.serve import market
from tests.serve.test_desk import Desk, browser, fake_model  # noqa: F401


@pytest.fixture
def workspace(tmp_path):
    with browser(tmp_path / "market") as c:
        desk = Desk(c)
        desk.do("sample")
        yield c, desk, f"/api/v1/workspaces/{desk.id}/market"


def change(c, path, action="install", **options):
    data = c.get(path).json()
    result = c.post(
        path,
        json={
            "revision": data["revision"],
            "action": action,
            "id": "sources",
            **options,
        },
    )
    assert result.status_code == 200, result.text
    return result.json()


def test_offline_hub_version_grants_and_rollback(workspace):
    c, d, path = workspace
    root = c.app.state.root
    data = c.get(path).json()
    assert len(data["catalog"]) == 8
    selection = {"id": "sources", "version": "1.0", "role": "总管"}
    run = {"practice": False, "stages": [{"by": "总管", "kind": "final"}]}
    with pytest.raises(HTTPException):
        market.attach(root, d.id, run, selection)
    first = change(c, path, version="1.0")
    assert first["installed"]["sources"]["version"] == "1.0"
    assert (
        c.post(
            path, json={"revision": 0, "action": "disable", "id": "sources"}
        ).status_code
        == 409
    )
    market.attach(root, d.id, run, selection)
    latest = change(c, path, "update")
    assert latest["installed"]["sources"]["version"] == "1.1"
    prompt, item = market.apply_method(root, d.id, run, run["stages"][0], "原题")
    assert item["version"] == "1.0" and "史料互证" in prompt and "转引链" not in prompt
    assert (
        market.apply_method(root, d.id, run, {"by": "总管", "kind": "cold"}, "中性")[0]
        == "中性"
    )
    with pytest.raises(HTTPException):
        market.attach(root, d.id, run.copy(), selection)
    assert change(c, path, "rollback")["installed"]["sources"]["version"] == "1.0"
    other = Desk(
        c, c.post("/api/v1/workspaces", json={"name": "另一个项目"}).json()["id"]
    )
    with pytest.raises(HTTPException):
        market.validate(root, other.id, run)
    change(c, path, "disable")
    change(c, path, "enable")
    with pytest.raises(HTTPException):
        market.validate(root, d.id, run)
    assert not change(c, path, "remove")["installed"]


def test_market_selection_reaches_only_the_assigned_ordinary_turn(workspace, request):
    c, d, path = workspace
    calls, _ = request.getfixturevalue("fake_model")
    change(c, path)
    method = {"id": "sources", "version": "1.1", "role": "总管"}
    options = {
        "practice": False,
        "model": "local/test",
        "limit": 5,
        "members": ["甲"],
        "independent": True,
        "memberModels": {"甲": "local/test"},
    }
    d.plan(**options, method={**method, "role": "甲"}, code=409)
    d.plan(**options, method={**method, "script": "custom"}, code=400)
    rid = d.plan(**options, method=method)
    assert not calls and d.run["method"]["title"] == "史料互证"
    d.do("approve", runId=rid)
    run = d.finish(rid)
    assert "转引链" not in calls[0][1] and "转引链" in calls[-1][1]
    assert "method" not in run["receipts"][0]
    assert run["receipts"][-1]["method"] == run["method"]


def test_method_reviews_and_role_restriction(workspace):
    c, d, path = workspace
    change(c, path)
    result = change(c, path, "restrict", role="乙")
    assert result["installed"]["sources"]["role"] == "乙"
    assert (
        c.post(
            path, json={"revision": 2, "action": "install", "id": "unknown"}
        ).status_code
        == 400
    )
    assert (
        c.post(
            path,
            json={
                "revision": 2,
                "action": "update",
                "id": "sources",
                "permissions": ["network"],
            },
        ).status_code
        == 400
    )
    assert c.get(path).json()["history"][0]["action"] == "restrict"
    with pytest.raises(HTTPException):
        market.attach(
            c.app.state.root,
            d.id,
            {"practice": False, "stages": [{"by": "总管", "kind": "final"}]},
            {"id": "sources", "version": "1.1", "role": "总管"},
        )
