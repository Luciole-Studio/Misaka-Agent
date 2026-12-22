"""Public actions, private approvals and receipts, using disposable services."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest
from starlette.exceptions import HTTPException

from misaka.serve import desk_bindings as tools
from misaka.serve import desk_connectors as connectors
from tests.serve.test_desk import Desk, browser, fake_model  # noqa: F401


@pytest.fixture
def api(tmp_path):
    with browser(tmp_path / "研究工具") as client:
        desk = Desk(client)
        yield client, f"/api/v1/workspaces/{desk.id}/market/tools", desk


def test_preview_confirmation_no_mutable_payload_and_one_write(api, monkeypatch):
    client, path, _ = api
    writes = []

    async def fake(connection, tool, args, operation, **kwargs):
        writes.append((tool, args["title"]))
        await asyncio.sleep(0.05)
        return {"key": operation["key"]}

    monkeypatch.setattr(connectors, "invoke", fake)
    monkeypatch.setattr(
        connectors,
        "library",
        lambda: asyncio.sleep(0, result={"server": "AA", "collections": []}),
    )
    monkeypatch.setattr(
        connectors, "duplicates", lambda *a: asyncio.sleep(0, result=[])
    )
    assert client.post(path, json={"action": "connectZotero"}).status_code == 200
    payload = {
        "action": "preview",
        "tool": "zotero.create",
        "args": {"title": "初记", "type": "book"},
    }
    op = client.post(path, json=payload).json()
    assert op["state"] == "pending" and writes == []
    decision = {"action": "confirm", "id": op["id"], "digest": op["digest"]}
    assert (
        client.post(path, json={**decision, "args": {"title": "替换"}}).status_code
        == 400
    )
    assert client.post(path, json={**decision, "digest": "0" * 64}).status_code == 409
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: client.post(path, json=decision), range(2)))
    assert client.post(path, json=decision).json()["state"] == "done"
    assert writes == [("zotero.create", "初记")]


def test_revoke_binding_and_reject_other_workspace(api):
    client, path, desk = api
    req = {
        "action": "bind",
        "skillId": "test",
        "digest": "a" * 64,
        "requires": ["documents.read"],
    }
    assert client.post(path, json=req).status_code == 200
    root = client.app.state.root
    args = root, desk.id, "test", "a" * 64, ["documents.read"]
    frozen = tools.available(*args)
    assert frozen
    run = {"method": {"id": "test", "digest": "a" * 64}, "toolBindings": frozen}
    tools.assert_current(root, desk.id, run)
    with pytest.raises(HTTPException):
        tools.available(root, "unrelated", *args[2:])
    assert client.post(path, json={**req, "action": "unbind"}).status_code == 200
    with pytest.raises(HTTPException):
        tools.assert_current(root, desk.id, run)


def test_scope_and_no_implicit_tools(api):
    client, path, _ = api
    assert (
        client.post(
            path,
            json={
                "action": "preview",
                "tool": "documents.read",
                "args": {"page": 1, "number": 1},
            },
        ).status_code
        == 403
    )
    assert (
        client.post(
            path,
            json={"action": "preview", "tool": "zotero.note", "args": {"text": "隔离"}},
        ).status_code
        == 409
    )
    assert (
        client.post(
            path, json={"action": "preview", "tool": "unknown", "args": {}}
        ).status_code
        == 400
    )
    assert (
        tools.requested(
            {"toolBindings": {}}, {"kind": "final", "by": "总管"}, "普通正文"
        )
        is None
    )
    assert (
        tools.instructions(
            {"toolBindings": {"requires": ["documents.read"]}},
            {"kind": "cold", "by": "成员"},
        )
        == ""
    )


def test_tool_request_requires_author_and_receipt_before_resume(
    api, monkeypatch, request
):
    from misaka.serve import desk_model

    request.getfixturevalue("fake_model")
    client, desk_path, desk = api
    market = desk_path.removesuffix("/tools")
    desk.do("sample")
    preview = client.post(
        market + "/preview",
        json={
            "source": "personal",
            "title": "统计比例",
            "instruction": "按分母核对，并引用具体出处。",
            "tools": ["table.calculate"],
        },
    )
    assert preview.status_code == 200, preview.text
    item = preview.json()
    method = {k: item[k] for k in ["id", "version", "digest"]}
    assert (
        client.post(
            market + "/install",
            json={**method, "action": "install", "revision": 0, "reviewed": True},
        ).status_code
        == 200
    )
    assert (
        client.post(
            market, json={"action": "enable", "id": item["id"], "revision": 1}
        ).status_code
        == 200
    )
    opts = {
        "method": {**method, "role": "总管"},
        "model": "local/test",
        "practice": False,
        "limit": 2,
    }
    desk.plan(**opts, code=409)
    req = {
        "action": "bind",
        "skillId": item["id"],
        "digest": item["digest"],
        "requires": ["table.calculate"],
    }
    assert client.post(desk_path, json=req).status_code == 200
    assert client.post(desk_path, json={**req, "digest": "f" * 64}).status_code == 200
    prompts = []

    async def answer(model, prompt, check):
        check()
        prompts.append(prompt)
        if len(prompts) == 1:
            return 'MISAKA_TOOL {"tool":"table.calculate","args":{"formula":"percent","values":[90,100]}}'
        return "在册户领粮比例为90% [1:2] [1:3]。"

    monkeypatch.setattr(desk_model, "ask", answer)
    rid = desk.plan(**opts)
    desk.do("approve", runId=rid)
    waiting = desk.finish(rid)
    assert (
        waiting["status"] == "stopped"
        and waiting["used"] == 1
        and "MISAKA_TOOL" in prompts[0]
    ), waiting
    desk.do("resume", runId=rid, code=409)
    tool = waiting["toolRequest"]
    data = {
        "action": "preview",
        "tool": tool["tool"],
        "args": tool["args"],
        "runId": rid,
        "requestId": tool["id"],
    }
    op = client.post(desk_path, json=data).json()
    assert op["state"] == "pending"
    result = client.post(
        desk_path, json={"action": "confirm", "id": op["id"], "digest": op["digest"]}
    )
    assert result.json()["result"]["value"] == "90", result.text
    desk.read()
    assert len(prompts) == 1 and not desk.run.get("toolRequest")
    desk.do("resume", runId=rid)
    final = desk.finish(rid)
    assert len(prompts) == 2 and '"value": "90"' in prompts[1], final
    assert final["used"] == 2 and final["versions"] and len(final["receipts"]) == 2


def test_unknown_write_reconciles_without_replay(api, monkeypatch):
    c, path, _ = api
    writes = []

    async def timeout(*args, **kwargs):
        writes.append(1)
        raise TimeoutError()

    async def check(target, op):
        return {"key": op["key"]}

    monkeypatch.setattr(connectors, "invoke", timeout)
    monkeypatch.setattr(
        connectors,
        "library",
        lambda: asyncio.sleep(0, result={"server": "AA", "collections": []}),
    )
    monkeypatch.setattr(connectors, "reconcile", check)
    c.post(path, json={"action": "connectZotero"})
    payload = {"action": "preview", "tool": "zotero.note", "args": {"text": "独立笔记"}}
    op = c.post(path, json=payload).json()
    decision = {"action": "confirm", "id": op["id"], "digest": op["digest"]}
    assert c.post(path, json=decision).status_code == 502
    assert c.post(path, json=decision).status_code == 409
    assert c.get(path).json()["history"][0]["state"] == "unknown"
    assert (
        c.post(path, json={**decision, "action": "reconcile"}).json()["state"] == "done"
    )
    assert writes == [1]
    op = c.post(path, json=payload).json()
    c.post(path, json={"action": "disconnect", "id": "zotero"})
    assert (
        c.post(
            path, json={"action": "confirm", "id": op["id"], "digest": op["digest"]}
        ).status_code
        == 409
    )
    assert writes == [1]


def test_branch_review_preserves_budget_and_version(api, request, monkeypatch):
    from misaka.serve import desk_model

    request.getfixturevalue("fake_model")
    _client, _, desk = api
    desk.do("sample")
    prompts = []

    async def gated(model, prompt, check):
        check()
        prompts.append(prompt)
        if len(prompts) == 1:
            await asyncio.sleep(2.5)
        return "这一页与名册范围有关 [1:5]。"

    monkeypatch.setattr(desk_model, "ask", gated)
    rid = desk.plan(
        model="local/test",
        practice=False,
        limit=2,
        members=["甲"],
        memberModels={"甲": "local/test"},
    )
    desk.do("approve", runId=rid)
    import time

    start = time.monotonic()
    while not prompts and time.monotonic() - start < 10:
        time.sleep(0.04)
    desk.read()
    params = {
        "runId": rid,
        "by": "甲",
        "question": "单查名册边界",
        "sourceId": desk.state["sampleId"],
        "planVersion": 1,
    }
    desk.do("proposeExtension", page=7, code=403, **params)
    desk.do("proposeExtension", page=5, **params)
    stopped = desk.finish(rid)
    assert stopped["status"] == "stopped" and stopped["used"] == 1
    ext = stopped["extension"]
    assert ext["limit"] == 3 and stopped["limit"] == 2
    desk.do("resume", runId=rid, code=409)
    desk.do(
        "decideExtension", runId=rid, planVersion=1, proposalId=ext["id"], accept=True
    )
    assert desk.run["limit"] == 3 and desk.run["planVersion"] == 2
    desk.do("resume", runId=rid)
    run = desk.finish(rid)
    assert run["used"] == 3 and "单查名册边界" in prompts[1]
    assert run["receipts"][1]["pages"] == [5] and run["versions"]
    assert "directoryPages" not in run["receipts"][1]


def test_real_mcp_http_protocol_bind_and_call_one_allowed_tool(api, monkeypatch):
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    monkeypatch.delenv("MISAKA_OFFLINE", raising=False)
    seen = []

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if data["method"] == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            if data["method"] == "initialize":
                value = {
                    "protocolVersion": data["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "LocalFixture", "version": "1"},
                }
            elif data["method"] == "tools/list":
                value = {
                    "tools": [
                        {
                            "name": "search_public",
                            "inputSchema": {
                                "type": "object",
                                "properties": {"q": {"type": "string"}},
                            },
                            "annotations": {"readOnlyHint": True},
                        },
                        {"name": "change_all", "inputSchema": {"type": "object"}},
                    ]
                }
            elif data["method"] == "tools/call":
                seen.append(data["params"])
                value = {"content": [{"type": "text", "text": "两份题录"}]}
            else:
                self.send_error(400)
                return
            body = json.dumps(
                {"jsonrpc": "2.0", "id": data["id"], "result": value}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    c, path, _ = api
    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as service:
        thread = Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{service.server_port}/mcp"
            reply = c.post(path, json={"action": "connectMcp", "url": url})
            assert reply.status_code == 200, reply.text
            data = c.get(path).json()
            key = next(iter(data["connections"]))
            assert list(data["connections"][key]["tools"]) == ["search_public"]
            payload = {
                "action": "preview",
                "tool": "mcp.search_public",
                "args": {"q": "县志"},
            }
            pending = c.post(path, json=payload).json()
            assert not seen
            answer = c.post(
                path,
                json={
                    "action": "confirm",
                    "id": pending["id"],
                    "digest": pending["digest"],
                },
            )
            assert answer.status_code == 200 and "两份题录" in answer.text, answer.text
            assert seen == [{"name": "search_public", "arguments": {"q": "县志"}}]
            assert (
                c.post(path, json={"action": "disconnect", "id": key}).status_code
                == 200
            )
            assert c.post(path, json=payload).status_code == 409
        finally:
            service.shutdown()
            thread.join(timeout=2)


def test_zotero_authorization_and_wire_shapes(api, monkeypatch):
    import json

    import httpx

    c, path, _ = api
    seen = []
    original = httpx.AsyncClient

    def local(req):
        assert req.url.host == "127.0.0.1" and req.url.port == 23119
        headers = {"Zotero-Server-ID": "libraryA"}
        if req.method == "GET":
            return httpx.Response(200, json=[], headers=headers)
        seen.append(req.url.path)
        if req.url.path == "/api/local/authorize":
            return httpx.Response(
                200, json={"key": "A" * 32, "remember": False}, headers=headers
            )
        assert (
            req.url.path == "/api/users/0/items"
            and req.headers["Zotero-API-Key"] == "A" * 32
        )
        item = json.loads(req.content)[0]
        assert item["version"] == 0
        assert item["note"] == "<p>一行&lt;文献&gt;<br>下一行</p>"
        return httpx.Response(
            200,
            json={"successful": {"0": {"key": item["key"], "version": 4}}},
            headers=headers,
        )

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: original(**kw, transport=httpx.MockTransport(local)),
    )
    assert c.post(path, json={"action": "connectZotero"}).status_code == 200
    draft = {
        "action": "preview",
        "tool": "zotero.note",
        "args": {"text": "一行<文献>\n下一行"},
    }
    op = c.post(path, json=draft).json()
    assert not seen
    c.post(path, json={"action": "cancel", "id": op["id"], "digest": op["digest"]})
    assert not seen
    for i in range(2):
        op = c.post(path, json=draft).json()
        submit = c.post(
            path, json={"action": "confirm", "id": op["id"], "digest": op["digest"]}
        )
        assert submit.json()["state"] == "done", submit.text
    assert seen == ["/api/local/authorize", "/api/users/0/items"] * 2


def test_author_source_pack_matches_display_and_revocation(api):
    import base64
    import hashlib
    import io
    import json
    import zipfile

    c, _, d = api
    d.do("sample")
    d.do(
        "note",
        sourceId=d.state["sampleId"],
        page=5,
        quote="外来流民",
        text="私人批注X33",
        question="这个分母可靠吗？",
    )
    rid = d.plan()
    d.do("approve", runId=rid)
    d.finish(rid)
    payload = {"runId": rid, "version": 1, "revision": d.state["revision"]}
    doc = c.post(d.path + "/export", json=payload).json()
    archive = c.post(d.path + "/export", json={**payload, "sourcePack": True})
    assert archive.status_code == 200, archive.text[:200]
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(archive.json()["content"]))) as z:
        data = json.loads(z.read("sources.json"))
        assert data["edition"]["version"] == 1 and data["edition"]["sources"]
        assert z.read("manuscript.docx") == base64.b64decode(doc["content"])
        assert z.read("manuscript.md").decode() == d.run["versions"][0]["body"]
        assert "私人批注X33" not in z.read("sources.json").decode()
        for name, digest in json.loads(z.read("hashes.json")).items():
            assert digest == hashlib.sha256(z.read(name)).hexdigest()
    d.do("revoke", runId=rid)
    assert (
        c.post(
            d.path + "/export",
            json={**payload, "revision": d.state["revision"], "sourcePack": True},
        ).status_code
        == 409
    )


def test_edition_preview_cannot_outlive_its_grant(api, monkeypatch, request):
    request.getfixturevalue("fake_model")
    c, path, desk = api
    desk.do("sample")
    rid = desk.plan(model="local/test", practice=False, limit=1)
    desk.do("approve", runId=rid)
    report = desk.finish(rid)
    monkeypatch.setattr(
        connectors,
        "library",
        lambda: asyncio.sleep(0, result={"server": "AA", "collections": []}),
    )
    c.post(path, json={"action": "connectZotero"})
    payload = {
        "action": "preview",
        "tool": "zotero.note",
        "args": {"text": report["versions"][0]["body"]},
        "runId": rid,
        "edition": 1,
    }
    op = c.post(path, json=payload).json()
    assert op["state"] == "pending"
    desk.do("revoke", runId=rid)
    assert (
        c.post(
            path, json={"action": "confirm", "id": op["id"], "digest": op["digest"]}
        ).status_code
        == 409
    )


def test_inflight_disconnect_never_implies_write_declined(api, monkeypatch):
    c, path, _ = api
    monkeypatch.setattr(
        connectors,
        "library",
        lambda: asyncio.sleep(0, result={"server": "AA", "collections": []}),
    )
    c.post(path, json={"action": "connectZotero"})
    op = c.post(
        path,
        json={"action": "preview", "tool": "zotero.note", "args": {"text": "笔记"}},
    ).json()

    async def wrote_then_disconnected(target, tool, args, op, **kw):
        tools._configure(
            c.app.state.root, api[2].id, {"action": "disconnect", "id": "zotero"}, None
        )
        return {"key": op["key"]}

    monkeypatch.setattr(connectors, "invoke", wrote_then_disconnected)
    assert (
        c.post(
            path, json={"action": "confirm", "id": op["id"], "digest": op["digest"]}
        ).status_code
        == 502
    )
    assert c.get(path).json()["history"][0]["state"] == "unknown"


def test_expired_preview_confirmation_is_refused_and_executes_once(api, monkeypatch):
    from types import SimpleNamespace

    c, path, _ = api
    clock = [1_700_000_000.0]
    monkeypatch.setattr(tools, "time", SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    payload = {"action": "preview", "tool": "files.export", "args": {"title": "旧确认", "text": "正文"}}
    op = c.post(path, json=payload).json()
    clock[0] += 901
    assert (
        c.post(path, json={"action": "confirm", "id": op["id"], "digest": op["digest"]}).status_code
        == 409
    )
    assert c.get(path).json()["history"] == [] or all(
        item["state"] != "done" for item in c.get(path).json()["history"]
    )
    fresh = c.post(path, json=payload).json()
    done = c.post(path, json={"action": "confirm", "id": fresh["id"], "digest": fresh["digest"]})
    assert done.status_code == 200 and done.json()["state"] == "done"
    assert done.json()["result"]["title"] == "旧确认"
