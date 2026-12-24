"""A native /goal must reach its own delivery decision without Desk refreshes."""
from misaka.serve import desk_store
from tests.serve.test_desk import Desk
from tests.serve.test_goal_execution import URL, post
from tests.serve.test_reading import pdf
from tests.serve.test_research_api import API, RUNS, wait

pytest_plugins = ["tests.serve.test_research_api"]


def test_goal_tracks_one_native_study_through_author_review(client, model):
    desk = Desk(client)
    members = ["10032", "10033"]
    for member in members:
        assert client.post(API + "/setup/sister", json={"id": member}).status_code == 200
    source = client.post(f"{API}/workspaces/{desk.id}/materials", params={"name": "甲县志.pdf"},
                         content=pdf("甲县志记载水灾在八月。", pages=2)).json()
    sid = source["id"]
    _, material = desk_store.material(client.app.state.root, desk.id, sid)
    model_id = "local-fixture/local-model"
    scope = {"engine": "native", "members": members, "models": [model_id], "tools": ["read"],
                 "mode": "standard", "allowSupplement": True, "memberModels": dict.fromkeys(members, model_id),
                 "materials": [{"sourceId": sid, "sourceVersion": material.digest, "ranges": [{"first": 1, "last": 1}]}]}
    goal = post(client, workspaceId=desk.id, objective="水灾发生在几月？", requiredAnswers=["月份"])
    detail = URL + "/" + goal["id"]
    confirm = {"action": "confirm", "requestId": "confirm-native", "expectedVersion": goal["version"],
                   "expectedAuthVersion": goal["authVersion"], "authScope": scope, "budgetCap": 103, "closeoutReserve": 3}
    assert not model.requests
    assert post(client, detail + "/commands", **confirm)["status"] == "running"
    assert post(client, detail + "/commands", **confirm)["idempotentReplay"]
    # Only poll /goal. The native owner has to synchronise Desk and the call ledger.
    result = wait(client, detail, lambda current: current["status"] != "running", timeout=165)
    assert result["status"] == "waiting_decision" and result["blocker"] == "awaiting_verification", result
    assert result["pendingItems"] == ["月份"]
    rid, = result["runIds"]
    record, = desk.read()["runs"]
    assert record["id"] == record["nativeRunId"] == rid
    assert record["limit"] == 100
    native = client.get(f"{RUNS}/{rid}").json()
    assert native["status"] == "done"
    assert result["budgetSpent"] == native["budget"]["calls"]["confirmed"] == len(model.requests) > 0
    assert result["budgetRemaining"] >= 3 and result["unknownReceipts"] == 0
    assert record["used"] == len(record["receipts"]) == result["budgetSpent"]
    assert result["manuscriptVersions"] == [rid + ":v1"]
    assert record["versions"][0]["body"] == native["report"] and "八月 [1:1]" in native["report"]
    assert record["adopted"] is None
    tools = [{tool["name"] for tool in req.body.get("tools", [])} for req in model.requests]
    assert any("misaka_research_recall" in names for names in tools)
    assert all(not ({"lcm_expand", "lcm_grep", "lcm_recall"} & names) for names in tools)
    assert all("水灾记载第2条" not in str(req.body) for req in model.requests)
