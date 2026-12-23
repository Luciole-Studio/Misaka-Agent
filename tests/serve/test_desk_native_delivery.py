"""Desk -> native subprocess -> authenticated manuscript, using the loopback provider."""
import pytest

from tests.serve.test_desk import Desk
from tests.serve.test_reading import pdf
from tests.serve.test_research_api import API, RUNS, command, wait

pytest_plugins = ["tests.serve.test_research_api"]


@pytest.mark.parametrize("mode,manual", [("standard", False), ("deep", True)])
def test_desk_native_delivery(client, model, mode, manual):
    desk = Desk(client)
    actors = ["10032", "10033"]
    for actor in actors:
        assert client.post(API + "/setup/sister", json={"id": actor}).status_code == 200
    response = client.post(f"{API}/workspaces/{desk.id}/materials", params={"name": "甲县志.pdf"},
                           content=pdf("甲县志记载水灾在八月。", pages=2))
    assert response.json()["pages"] == 2
    sid = response.json()["id"]
    desk.do("note", sourceId=sid, page=1, quote="水灾", text="未交接的私注", question="确认月份")
    model_id = "local-fixture/local-model"
    rid = desk.plan(engine="native", planApproval=manual, planVersion=1, practice=False, mode=mode,
                    sourceId=sid, first=1, last=1, question="水灾发生在几月？", members=actors,
                    model=model_id, memberModels=dict.fromkeys(actors, model_id), limit=100,
                    chosen=[{"noteId": desk.state["notes"][0]["id"], "noteVersion": 1,
                             "part": "question", "value": "确认月份"}])
    assert not model.requests
    approval = desk.message("approve", runId=rid, planVersion=1)
    for _ in range(2):
        response = client.post(desk.path, json=approval)
        assert response.status_code == 200, response.text
        assert response.json()["runs"][0]["nativeRunId"] == rid
    url = f"{RUNS}/{rid}"
    assert [r["id"] for r in client.get(RUNS, params={"workspaceId": desk.id}).json()["runs"]] == [rid]
    if manual:
        current = wait(client, url, lambda v: v["reviews"])
        stop = command(current, "stop", "stop")
        assert client.post(url + "/commands", json=stop).status_code == 200
        stopped = wait(client, url, lambda v: "resume" in v["allowedActions"])
        assert desk.read()["runs"][0]["status"] == "stopped"
        assert client.post(url + "/commands", json=command(stopped, "resume", "resume")).status_code == 200
        after = wait(client, url, lambda v: v["reviews"])
        assert client.post(url + "/commands", json=command(
            after, "approve", "approve", review=after["reviews"][0])).status_code == 200
    final = wait(client, url, lambda v: v["status"] == "done", timeout=165)
    assert final["limits"]["mode"] == mode and final["limits"]["planApproval"] is manual
    assert "八月 [1:1]" in final["report"]
    assert any("确认月份" in str(req.body) for req in model.requests)
    assert any("水灾记载第1条" in str(req.body) for req in model.requests)
    assert all("未交接的私注" not in str(req.body) and "水灾记载第2条" not in str(req.body) for req in model.requests)
    record = desk.read()["runs"][0]
    assert record["used"] == len(record["receipts"]) == len(model.requests)
    assert record["versions"][0]["body"] == final["report"]
    assert record["adopted"] is None and record["issues"][0]["decision"] == "待核"
    desk.do("revise", runId=rid, version=1, body="作者核定发生于八月 [1:1]。")
    assert desk.read()["runs"][0]["versions"][1]["by"] == "作者"
    desk.do("revoke", runId=rid)
    assert not desk.read()["runs"][0]["versions"]
    assert client.post(API + "/exports", json={"runId": rid}).status_code in (403, 404, 409)
