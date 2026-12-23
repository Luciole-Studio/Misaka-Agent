from uuid import uuid4

import pytest
from starlette.exceptions import HTTPException

from misaka.serve import market
from tests.serve.test_desk import Desk, browser
from tests.serve.test_market import change


def test_native_clone_and_idempotent_receipt(tmp_path):
    with browser(tmp_path / "actions") as client:
        desk = Desk(client)
        desk.do("sample")
        wid = desk.id
        info = client.get("/api/v1/actions", params={"workspaceId": wid})
        assert info.status_code == 200, info.text
        assert {"session.clone", "read.reread", "research", "doc.verify"} <= {
            a["id"] for a in info.json()["actions"]
        }
        api = "/api/v1"
        s = client.post(
            api + "/sessions", json={"workspaceId": wid, "title": "甲"}
        ).json()
        send = {
            "ownerInstanceId": s["ownerInstanceId"],
            "revision": s["revision"],
            "requestId": uuid4().hex,
            "action": "extract",
            "sourceIds": [desk.state["sampleId"]],
            "text": "名册",
        }
        assert (
            client.post(
                api + "/sessions/" + s["id"] + "/commands", json=send
            ).status_code
            == 200
        )
        import time

        for _ in range(150):
            src = client.get(api + "/sessions/" + s["id"]).json()
            if src["state"] == "idle":
                break
            time.sleep(0.02)
        assert src["messages"][1]["mode"] == "extract"
        body = {
            "action": "session.clone",
            "sessionId": s["id"],
            "workspaceId": wid,
            "revision": src["revision"],
            "ownerInstanceId": src["ownerInstanceId"],
            "requestId": uuid4().hex,
        }
        for bad in (
            {"action": "!pwd"},
            {"workspaceId": "other"},
            {"revision": 0},
            {"ownerInstanceId": "foreign"},
        ):
            assert (
                client.post(api + "/actions/preview", json=body | bad).status_code
                >= 400
            )
        preview = client.post(api + "/actions/preview", json=body)
        assert preview.json()["calls"] == 0
        endpoint = api + "/actions/execute"
        assert client.post(endpoint, json=body).status_code >= 400
        cmd = body | {"confirmation": preview.json()["confirmation"]}
        result = client.post(endpoint, json=cmd)
        assert result.status_code == 200, result.text
        new = result.json()["sessionId"]
        assert new != s["id"]
        assert (
            client.get(api + "/sessions/" + new).json()["messages"] == src["messages"]
        )
        assert client.post(endpoint, json=cmd).json() == result.json()
        assert (
            client.get(api + "/receipts/" + body["requestId"]).json()["sessionId"]
            == new
        )
        assert (
            client.post(endpoint, json=cmd | {"action": "session.fork"}).status_code
            == 409
        )


def test_method_order_and_revocation(tmp_path):
    with browser(tmp_path / "methods") as c:
        d = Desk(c)
        path = f"/api/v1/workspaces/{d.id}/market"
        ids = [x["id"] for x in c.get(path).json()["catalog"][:2]]
        choices = []
        for key in ids:
            item = change(c, path, id=key)["installed"][key]
            choices.append(
                {
                    "id": key,
                    "version": item["version"],
                    "digest": item["digest"],
                    "role": "总管",
                }
            )
        root = c.app.state.root
        prompt = market.chat_instructions(root, d.id, choices, "问题")
        assert prompt.index(
            market.methods.package(ids[0], choices[0]["version"])[1]
        ) < prompt.index(market.methods.package(ids[1], choices[1]["version"])[1])
        with pytest.raises(HTTPException):
            market.chat_instructions(root, d.id, choices + choices, "问题")
        change(c, path, "disable", id=ids[0])
        with pytest.raises(HTTPException):
            market.chat_instructions(root, d.id, choices, "问题")


def test_private_project_search_and_quotation(tmp_path):
    with browser(tmp_path / "search") as c:
        desk = Desk(c)
        desk.do("sample")
        desk.do(
            "note",
            sourceId=desk.state["sampleId"],
            page=5,
            quote="外来流民",
            text="私人标记K61",
            question="",
        )

        def search(**kwargs):
            return c.post(
                "/api/v1/search", json={"term": "私人标记K61", **kwargs}
            ).json()["items"]

        assert not search()
        assert search(privateNotes=True)[0]["page"] == 5
        cmd = {
            "workspaceId": desk.id,
            "requestId": uuid4().hex,
            "action": "doc.verify",
            "quote": "外来流民",
            "sourceIds": [desk.state["sampleId"]],
        }
        assert (
            c.post("/api/v1/actions/preview", json=cmd).json()["hits"][0]["page"] == 5
        )
        assert not c.post(
            "/api/v1/actions/preview", json=cmd | {"quote": "不可核实的原句"}
        ).json()["hits"]


def test_selected_output_language_is_frozen_and_independent_of_ui(tmp_path):
    from misaka.core.research.desk import reading_input

    run = {
        "sourceId": "s",
        "question": "结果如何？",
        "chosen": [],
        "outputLanguage": "ja",
    }
    prompt, _ = reading_input(run, {"kind": "final"}, {1: "original statement"}, [])
    assert (
        "日本語" in prompt
        and "中文正文" not in prompt
        and "original statement" in prompt
    )
    run["outputLanguage"] = "en"
    assert "English" in reading_input(run, {"kind": "final"}, {1: "原句"}, [])[0]
