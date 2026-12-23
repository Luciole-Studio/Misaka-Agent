from uuid import uuid4

import pytest
from starlette.exceptions import HTTPException

from misaka.serve import github_access as gh
from tests.serve.test_desk import Desk, browser


def test_only_previewed_feedback_and_no_resend(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(gh, "permitted", lambda *args: None)
    monkeypatch.setattr(gh, "github_token", lambda *args: "fixture-only")

    async def exchange(verb, path, **kwargs):
        sent.append((verb, path, kwargs))
        if path == "/search/issues":
            return {"items": [{"title": "相近问题", "number": 34}]}
        if verb == "POST":
            return {"number": 41}
        if path.endswith("/comments"):
            return [{"body": "来处有误", "user": {"login": "maintainer"}, "id": 88}]
        return {"state": "closed", "comments": 1}

    monkeypatch.setattr(gh, "exchange", exchange)
    with browser(tmp_path / "issues") as c:
        d = Desk(c)
        endpoint = f"/api/v1/workspaces/{d.id}/feedback"
        req = {
            "action": "draft",
            "kind": "bug",
            "category": "reading",
            "title": "批注丢失",
            "actual": r"路径 C:\Users\Person\report.pdf",
            "steps": "找 A@sample.test",
            "expected": "应恢复",
            "requestId": uuid4().hex,
            "account": "author",
        }
        post = req | {"action": "publish"}
        assert c.post(endpoint, json=post).status_code == 409 and not sent
        draft = c.post(endpoint, json=req)
        assert draft.status_code == 200, draft.text
        assert "Person" not in draft.text and "sample.test" not in draft.text
        assert "批注丢失" not in repr(sent)
        post["confirmation"] = draft.json()["confirmation"]
        assert c.post(endpoint, json=post | {"title": "changed"}).status_code == 409
        for _ in range(2):
            assert c.post(endpoint, json=post).json()["number"] == 41
        assert sum(x[0] == "POST" for x in sent) == 1
        item = c.post(endpoint, json={"action": "refresh", "number": 41}).json()[
            "items"
        ][0]
        assert (
            item["unread"]
            and item["state"] == "closed"
            and item["comments"][0]["text"] == "来处有误"
        )
        assert not c.post(endpoint, json={"action": "seen", "number": 41}).json()[
            "items"
        ][0]["unread"]

        async def uncertain(method, *a, **kwargs):
            if method == "GET":
                return {"items": []}
            sent.append((method, None, None))
            raise HTTPException(502)

        monkeypatch.setattr(gh, "exchange", uncertain)
        req["requestId"] = uuid4().hex
        draft = c.post(endpoint, json=req)
        post = req | {"action": "publish", "confirmation": draft.json()["confirmation"]}
        assert c.post(endpoint, json=post).status_code == 409
        assert c.post(endpoint, json=post).json()["state"] == "unknown"
        assert sum(x[0] == "POST" for x in sent) == 2


def test_no_external_search_in_private_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_OFFLINE", "1")
    with browser(tmp_path / "local") as c:
        d = Desk(c)
        base = f"/api/v1/workspaces/{d.id}"
        assert c.post(base + "/github", json={"action": "start"}).status_code == 403
        draft = c.post(
            base + "/feedback",
            json={"action": "draft", "requestId": uuid4().hex, "title": "离线问题"},
        ).json()
        assert draft["warning"] and not draft["matches"]


def test_rejection_and_unknown_can_be_checked_offline_without_resending(
    tmp_path, monkeypatch
):
    import httpx

    sent = []
    monkeypatch.setattr(gh, "permitted", lambda *a: None)
    monkeypatch.setattr(gh, "github_token", lambda *a: "synthetic")

    async def fake(_client, method, url, **kwargs):
        if method == "GET":
            return httpx.Response(
                200, json={"items": []}, request=httpx.Request(method, url)
            )
        sent.append(kwargs.get("json"))
        status = [401, 403, 404, 422, 429, 500][len(sent) - 1]
        return httpx.Response(
            status, json={"error": "not echoed"}, request=httpx.Request(method, url)
        )

    monkeypatch.setattr(httpx.AsyncClient, "request", fake)
    with browser(tmp_path / "report") as c:
        d = Desk(c)
        url = f"/api/v1/workspaces/{d.id}/feedback"
        for i in range(6):
            packet = {"requestId": uuid4().hex, "account": "demo", "title": f"标题{i}"}
            assert c.post(url, json=dict(packet, action="receipt")).json() == {
                "state": "unrecorded"
            }
            preview = c.post(url, json=dict(packet, action="draft")).json()
            post = dict(packet, action="publish", confirmation=preview["confirmation"])
            reply = c.post(url, json=post)
            assert reply.status_code == (200 if i < 5 else 409)
            state = "rejected" if i < 5 else "unknown"
            assert (
                c.post(url, json=dict(packet, action="receipt")).json()["state"]
                == state
            )
            assert c.post(url, json=post).json()["state"] == state
            assert len(sent) == i + 1
        monkeypatch.setattr(
            gh, "permitted", lambda *a: pytest.fail("No network allowed")
        )
        assert (
            c.post(url, json=dict(packet, action="receipt")).json()["state"]
            == "unknown"
        )


def test_cross_project_search_uses_local_display_title(tmp_path):
    import json

    with browser(tmp_path / "search") as c:
        d = Desk(c)
        name = "对话的新名称"
        session = c.post(
            "/api/v1/sessions", json={"workspaceId": d.id, "title": "旧名称"}
        ).json()
        key = "chat:" + session["id"]
        item = c.post(
            f"/api/v1/workspaces/{d.id}/drafts",
            json={
                "slot": key,
                "base": 0,
                "value": json.dumps({"title": name, "pinned": True}),
            },
        )
        assert item.status_code == 200, item.text
        records = c.post("/api/v1/search", json={"term": "新名称"}).json()["items"]
        assert records == [
            {
                "workspace": d.id,
                "kind": "session",
                "excerpt": name,
                "session": session["id"],
            }
        ]
        assert not c.post("/api/v1/search", json={"term": "旧名称"}).json()["items"]
