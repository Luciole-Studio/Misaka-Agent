from unittest.mock import AsyncMock

from tests.serve.test_desk import Desk
from tests.serve.test_research_api import (  # noqa: F401
    API,
    RUNS,
    client,
    model,
    workspace,
)


def test_graph_preview_is_local_and_bound_to_authorized_input(
    client, model, monkeypatch  # noqa: F811
):
    from misaka.core.research import runs
    from misaka.serve import research, workspaces

    desk = Desk(client)
    desk.do("sample")
    assert client.post(API + "/setup/sister", json={"id": "10032"}).status_code == 200
    runner = AsyncMock()
    monkeypatch.setattr(research.Research, "launch", runner)
    body = {
        "workspaceId": desk.id,
        "requestId": "graph-integration",
        "question": "查明名册范围",
        "sourceIds": [desk.state["sampleId"]],
        "maxCalls": 8,
        "maxNodes": 3,
        "maxDepth": 2,
        "parallel": 2,
        "sisterParallel": 1,
    }
    res = client.post(RUNS + "/preview", json=body)
    assert res.status_code == 200, res.text
    inspect = res.json()
    assert "外来流民" in inspect["excerpt"]
    assert not model.requests and not runner.called
    args = body | {
        "previewDigest": inspect["digest"],
        "expectedModels": inspect["models"],
    }
    assert client.post(RUNS, json=args | {"maxNodes": 8}).status_code == 409
    old = workspaces.context_for
    monkeypatch.setattr(workspaces, "context_for", lambda *a: "different text")
    assert client.post(RUNS, json=args).status_code == 409
    monkeypatch.setattr(workspaces, "context_for", old)
    launch = client.post(RUNS, json=args)
    assert launch.status_code == 201, launch.text
    rid = launch.json()["id"]
    assert client.post(RUNS, json=args).json()["id"] == rid
    assert runner.await_count == 1
    run = runs.get(client.app.state.research.con, rid)
    limits = runs.limits(run)
    assert [
        limits[k] for k in ("max_depth", "max_nodes", "parallel", "sister_parallel")
    ] == [2, 3, 2, 1]
    assert not model.requests


def test_same_name_editions_keep_distinct_preview_evidence_and_digests(client, model, monkeypatch):  # noqa: F811
    from misaka.serve import workspaces

    desk = Desk(client)
    first = client.post(f"{API}/workspaces/{desk.id}/materials", params={"name": "同名材料.txt"},
                        content="甲版：登记九十户。".encode()).json()
    second = client.post(f"{API}/workspaces/{desk.id}/materials", params={"name": "同名材料.txt"},
                         content="乙版：登记一百户。".encode()).json()
    assert first["id"] != second["id"] and first["name"] == second["name"]
    assert client.post(API + "/setup/sister", json={"id": "10032"}).status_code == 200
    body = {"workspaceId": desk.id, "requestId": "same-name", "question": "核对登记户数",
            "sourceIds": [first["id"], second["id"]], "maxCalls": 4, "mode": "standard"}
    res = client.post(RUNS + "/preview", json=body)
    assert res.status_code == 200, res.text
    plan = res.json()
    assert "[1:" in plan["excerpt"] and "[2:" in plan["excerpt"]
    assert "甲版" in plan["excerpt"] and "乙版" in plan["excerpt"]
    excerpt = plan["excerpt"]
    second_start = excerpt.index("[2:")
    assert "甲版" in excerpt[:second_start] and "乙版" in excerpt[second_start:]
    # Changing only the edition contents invalidates the digest bound to the excerpt.
    old = workspaces.context_for
    monkeypatch.setattr(workspaces, "context_for", lambda *a: excerpt.replace("乙版：登记一百户。", "丙版：登记五十户。"))
    stale = client.post(RUNS, json=body | {"expectedModels": plan["models"], "previewDigest": plan["digest"]})
    assert stale.status_code == 409
    monkeypatch.setattr(workspaces, "context_for", old)
    fresh = client.post(RUNS + "/preview", json=body)
    assert fresh.json()["digest"] == plan["digest"]
    monkeypatch.setattr(workspaces, "context_for", lambda *a: excerpt.replace("乙版：登记一百户。", "丙版：登记五十户。"))
    changed = client.post(RUNS + "/preview", json=body)
    assert changed.json()["digest"] != plan["digest"]
