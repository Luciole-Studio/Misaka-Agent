"""An ordinary card's objection must traverse the actual worker and research graph."""
from tests.serve.test_research_api import API, RUNS, wait, workspace

pytest_plugins = ["tests.serve.test_research_api"]


def test_member_objection_delivery(client, model):
    wid = workspace(client)
    for actor in ("10032", "10033"):
        assert client.post(API + "/setup/sister", json={"id": actor}).status_code == 200
    response = client.post(f"{API}/workspaces/{wid}/materials", params={"name": "甲县志.txt"},
                           content="甲县志记载水灾发生于八月，七月为误抄。".encode())
    data = {"workspaceId": wid, "question": "水灾发生在几月？", "requestId": "objection",
            "sourceIds": [response.json()["id"]], "mode": "standard", "planApproval": False, "maxCalls": 35}
    preview = client.post(RUNS + "/preview", json=data).json()
    response = client.post(RUNS, json={**data, "expectedModels": preview["models"], "previewDigest": preview["digest"]})
    assert response.status_code == 201, response.text
    rid = response.json()["id"]
    final = wait(client, f"{RUNS}/{rid}", lambda view: view["status"] == "done", timeout=120)
    item, = final["memberObjections"]
    assert item["by"] == "10032" and item["taskId"] in {c["id"] for c in final["nodes"][0]["cards"]}
    assert item["nodeId"] == final["nodes"][0]["id"] and item["claim"] == "水灾在七月"
    assert item["demonstratedError"] and not item["late"]
    assert item["answer"] == "核对后确认七月为误抄" and item["disposition"] == "correct"
    assert item["correction"] in final["report"] and "水灾在七月" not in final["report"]
    assert final["budget"]["calls"]["confirmed"] == len(model.requests)
