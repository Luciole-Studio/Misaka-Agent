"""Read-only snapshots are never workspace materials or executable research."""
from tests.serve.test_desk import Desk, browser


def test_history_is_previewed_redacted_idempotent_and_scoped(tmp_path):
    with browser(tmp_path / "book") as client:
        first, second = Desk(client), Desk(client, client.post("/api/v1/workspaces", json={"name": "第二项目"}).json()["id"])
        url = first.path.removesuffix("desk") + "migration"
        other = second.path.removesuffix("desk") + "migration"
        source = {"kind":"session", "name":"旧会话.jsonl", "title":"县志",
                  "messages":[{"role":"user", "text":"谁是登记者？"},
                              {"role":"assistant","text":"登记册。api_key=sk-dummyonlyabcdefghijk"}]}
        original = client.post(url, json={"action":"preview","record":source})
        assert original.status_code == 200 and "dummyonly" not in original.text
        row = original.json()
        assert client.post(url, json={"action":"search"}).json()["items"] == []
        commit = {"action":"import","record":source,"digest":row["id"]}
        assert client.post(url, json={**commit,"record":{**source,"title":"有变动"}}).status_code == 409
        for _ in range(2):
            assert client.post(url,json=commit).status_code == 200
        assert len(client.post(url,json={"action":"search","query":"登记者"}).json()["items"]) == 1
        assert client.post(other,json={"action":"search"}).json()["items"] == []
        assert client.post(other,json={"action":"open","digest":row["id"]}).status_code == 404
        saved = client.post(url,json={"action":"open","digest":row["id"]})
        assert saved.json()["messages"] == row["messages"] and "dummyonly" not in saved.text
        assert not first.read()["runs"]
        for invalid in ({**source,"grant":"admin"},{**source,"messages":[{"role":"tool","text":"secret"}]}):
            assert client.post(url,json={"action":"preview","record":invalid}).status_code == 400
