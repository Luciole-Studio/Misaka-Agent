"""Real HTTP routes and subprocesses. The only model endpoint is a loopback fixture."""
import asyncio
import json
import os
import re
import time
from contextlib import closing
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from misaka.config import CFG, home
from misaka.core.platform import tasks
from misaka.core.research import runs
from misaka.serve.app import ServeConfig, create_app
from tests.http_capture import Reply, captureServer

API = "/api/v1"
RUNS = API + "/research/runs"


@pytest.fixture
def client(tmp_path):
    app = create_app(ServeConfig(port=8675, root=tmp_path))
    with TestClient(app, base_url=app.state.origin, headers={"Origin": app.state.origin}) as c:
        token = c.post("/api/pair", json={"code": app.state.auth.issue_code(desktop=True)}).json()["token"]
        c.headers.update({"Authorization": f"Bearer {token}"})
        yield c


def workspace(client, name="县志"):
    return client.post(API + "/workspaces", json={"name": name}).json()["id"]


def test_unknown_workspace_and_unregistered_run_denied(client, tmp_path):
    assert client.get(RUNS, params={"workspaceId": "unknown"}).status_code == 404
    with closing(tasks.connect(CFG["db"])) as con:
        rid = runs.create(con, workspace=str(tmp_path), question="CLI only")["id"]
    assert client.get(f"{RUNS}/{rid}").status_code == 404
    assert client.post(f"{API}/exports", json={"runId": rid}).status_code == 404
    assert client.post(f"{API}/exports", json={"runId": rid, "path": "/tmp"}).status_code == 400


def test_missing_configuration_cannot_launch(client):
    wid = workspace(client)
    body = {"workspaceId": wid, "question": "日期？", "requestId": "missing", "maxCalls": 2}
    assert client.post(RUNS, json=body).status_code == 409
    assert client.post(RUNS, json={**body, "planApproval": "false"}).status_code == 400
    assert not client.get(RUNS, params={"workspaceId": wid}).json()["runs"]


def test_legacy_creation_requires_authorized_calls_before_any_launch(client, model, monkeypatch):
    from unittest.mock import AsyncMock

    from misaka.serve import research

    wid = workspace(client)
    for sid in ["10032", "10033"]:
        assert client.post(API + "/setup/sister", json={"id": sid}).status_code == 200
    launch = AsyncMock()
    monkeypatch.setattr(research.Research, "launch", launch)
    body = {"workspaceId": wid, "question": "核对水灾日期", "requestId": "legacy"}
    denied = client.post(RUNS, json=body)
    assert denied.status_code == 409 and "请在配套新版设置本次调用上限" in denied.json()["error"]
    for cap in [0, -1, True, 2.5, "2", 2**63]:
        assert client.post(RUNS, json={**body, "maxCalls": cap}).status_code == 400
    assert client.post(RUNS, json={**body, "mode": "light", "maxCalls": 1}).status_code == 400
    assert not client.get(RUNS, params={"workspaceId": wid}).json()["runs"]
    assert not list((client.app.state.root / "studies").glob("*"))
    launch.assert_not_awaited()
    assert not model.requests

    # The unmodified GUI can use a per-study ceiling set in the server profile.
    settings = json.loads(home.path("settings").read_text())
    settings["research"] = {"call_cap": 7}
    home.path("settings").write_text(json.dumps(settings))
    for i, (params, depth, nodes, cap, expected_approval) in enumerate([
        ({}, 1, 6, 7, True),
        ({"maxDepth": 2, "maxNodes": 4, "maxCalls": 12}, 2, 4, 7, True),
        ({"maxCalls": 3}, 1, 6, 3, True),
    ]):
        data = {**body, **params, "requestId": f"legacy-{i}"}
        assert client.post(RUNS, json={**data, "planApproval": False}).status_code == 409
        created = client.post(RUNS, json=data)
        assert created.status_code == 201, created.text
        view = created.json()
        assert view["limits"] == {"maxDepth": depth, "maxNodes": nodes, "maxCalls": cap,
                                  "planApproval": expected_approval, "mode": "deep",
                                  "parallel": 1, "sisterParallel": 2}
        assert view["budget"]["calls"]["remaining"] == cap
        assert client.post(RUNS, json=data).json()["id"] == view["id"]
    assert launch.await_count == 3
    assert not model.requests


def test_graph_mode_output_language_and_legacy_defaults(client, model, monkeypatch):
    from unittest.mock import AsyncMock

    from misaka.serve import research

    wid = workspace(client)
    for sid in ["10032", "10033"]:
        assert client.post(API + "/setup/sister", json={"id": sid}).status_code == 200
    added = client.post(f"{API}/workspaces/{wid}/materials", params={"name": "模式.txt"},
                        content="只使用这份材料。".encode()).json()
    launch = AsyncMock()
    monkeypatch.setattr(research.Research, "launch", launch)
    standard = {
        "workspaceId": wid, "question": "核对材料", "requestId": "standard",
        "sourceIds": [added["id"]], "maxCalls": 3, "mode": "standard",
        "outputLanguage": "ja", "maxDepth": 1, "maxNodes": 6,
        "parallel": 1, "sisterParallel": 2,
    }
    preview = client.post(RUNS + "/preview", json=standard)
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["limits"]["mode"] == "standard"
    assert plan["limits"]["max_depth"] == 0 and plan["limits"]["max_nodes"] == 1
    assert plan["limits"]["output_language"] == "ja"
    created = client.post(RUNS, json={**standard, "expectedModels": plan["models"],
                                      "previewDigest": plan["digest"]})
    assert created.status_code == 201, created.text
    with closing(tasks.connect(CFG["db"])) as con:
        limits = runs.limits(runs.get(con, created.json()["id"]))
    assert limits["mode"] == "standard" and limits["output_language"] == "ja"

    legacy = {
        "workspaceId": wid, "question": "旧客户端", "requestId": "legacy-graph",
        "sourceIds": [added["id"]], "maxCalls": 4, "maxDepth": 2,
        "maxNodes": 4, "parallel": 2, "sisterParallel": 3,
    }
    old_plan = client.post(RUNS + "/preview", json=legacy)
    assert old_plan.status_code == 200, old_plan.text
    old = client.post(RUNS, json={**legacy, "expectedModels": old_plan.json()["models"],
                                  "previewDigest": old_plan.json()["digest"]})
    assert old.status_code == 201, old.text
    with closing(tasks.connect(CFG["db"])) as con:
        limits = runs.limits(runs.get(con, old.json()["id"]))
    assert limits["mode"] == "deep" and limits["max_depth"] == 2
    assert limits["max_nodes"] == 4 and "output_language" not in limits
    assert research._digest_exclusions(research.Launch(**legacy)) == {"mode", "outputLanguage"}

    assert client.post(RUNS + "/preview", json={**standard, "maxNodes": 2}).status_code == 400
    assert client.post(RUNS + "/preview", json={**standard, "outputLanguage": "fr"}).status_code == 400
    assert client.post(RUNS + "/preview", json={**standard, "maxCalls": 0}).status_code == 400
    saved = client.post(API + "/setup/preferences", json={
        "scope": "project", "workspaceId": wid, "revision": 0,
        "values": {"limit": 1},
    })
    assert saved.status_code == 200, saved.text
    assert client.post(RUNS + "/preview", json={**standard, "maxCalls": 2}).status_code == 409

    other = workspace(client, "其他项目")
    foreign = client.post(f"{API}/workspaces/{other}/materials", params={"name": "外项目.txt"},
                          content="不可外发。".encode()).json()
    assert client.post(RUNS + "/preview", json={**standard, "sourceIds": [foreign["id"]],
                                                "maxCalls": 1}).status_code == 404
    assert launch.await_count == 2


def _record_request(req):
    """Optionally preserve wire payloads for the paired GUI acceptance run."""
    path = os.environ.get("MISAKA_TEST_MODEL_LOG")
    if not path:
        return
    line = json.dumps({"pid": os.getpid(), "path": req.path, "body": req.body}, ensure_ascii=False).encode() + b"\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
    try:
        if os.write(fd, line) != len(line):
            raise OSError("short model log write")
    finally:
        os.close(fd)


def _reading_reply(req):
    text = json.dumps({
        "summary": "只核对指定节点的边界。",
        "understanding": "保留材料中的限定。",
        "quotes": [{"material": 1, "page": 1, "quote": "外来流民"}],
        "questions": ["户籍边界如何确定？"],
    }, ensure_ascii=False)
    events = [
        {"type": "message_start", "message": {"id": "local-message", "type": "message", "role": "assistant",
            "model": req.body.get("model", "local-model"), "content": [], "stop_reason": None,
            "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 0}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
         "usage": {"output_tokens": 3}},
        {"type": "message_stop"},
    ]
    return Reply(body="".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode())


def _reply(req):
    """A model that prepares a real plan through the registered workflow tool."""
    _record_request(req)
    if "# Reading action:" in str(req.body["messages"][-1]["content"]):
        return _reading_reply(req)
    plan = {"status": "ready", "plan_markdown": "核对甲县志",
            "tasks": [{"local_id": "source", "title": "甲县志", "question": "何时发生水灾？",
                       "rationale": "核对记载", "assignee": "10032", "assignee_reason": "primary source",
                       "deliverable": "date.md"}], "red_team": {"assignee": "10033", "reason": "independent"}}
    content = req.body["messages"][-1]["content"]
    names = {t["name"] for t in req.body.get("tools", [])}
    tool = ""
    text = "已记录"
    args = {}
    messages = req.body["messages"]
    call_id = "call-" + str(len(messages))
    if not names and "本机研究工作台" in str(content):
        # The browser test sends a real HTTP turn. Condition the response
        # strictly on the text that reached this local provider.
        if "Q7X" in str(messages):
            text = "收到无关私注，测试失败。"
        elif "分母包含哪些人" in str(content) and "外来流民" in str(content):
            text = ('补核分母后只能确认在册领取比例 [1:2] [1:3]。外来流民未入册 [1:5]。\n'
                    'MISAKA_DECISIONS [{"index":1,"decision":"修订","reason":"按第五页限制了总体范围。"}]')
        else:
            text = "仅核对了名册中的登记户数 [1:2]。"
    elif "misaka_card_complete" in names:
        source = messages[0]["content"]
        if isinstance(source, list):
            source = "\n".join(part.get("text", "") for part in source)
        directory = re.search(r"Write every new deliverable under `([^`]+)`", source)[1]
        filename = next((name for name in ("divergence.md", "critique.md") if f"`{name}`" in source), "date.md")
        review = filename in {"critique.md", "divergence.md"}
        called = [block["name"] for msg in messages for block in msg["content"]
                  if isinstance(block, dict) and block.get("type") == "tool_use"]
        if "read" not in called:
            tool, args = "read", {"path": "sources.md"}
        elif "write" not in called:
            tool = "write"
            args = {"path": str(Path(directory) / filename), "content": "核对记录 [1:1]"}
        elif not review and "七月为误抄" in str(messages) and "misaka_card_note" not in called:
            tool, args = "misaka_card_note", {"text": "核对月份", "objections": [{
                "claim": "水灾在七月", "evidence": "甲县志 [1:1] 记为八月", "impact": "月份有误",
                "minimal_check": "回查原文", "change_condition": "若有更早校本则复核",
                "demonstrated_error": True,
            }]}
        elif review and "misaka_card_note" not in called:
            tool = "misaka_card_note"
            field = "alternatives" if filename == "divergence.md" else "issues"
            args = {"text": "核对完毕", field: []}
        elif called.count("misaka_card_complete") < (2 if review else 1):
            tool, args = "misaka_card_complete", {"summary": "已核查。"}
    elif "tool_result" not in str(content):
        if "misaka_research_dispose_objections" in names:
            tool, args = "misaka_research_dispose_objections", {"dispositions": [{
                "issue_id": re.search(r"i_[0-9a-f]{10}", str(content))[0],
                "answer": "核对后确认七月为误抄", "disposition": "correct",
                "reason": "甲县志原文写八月 [1:1]", "correction": "甲县志记载水灾发生于八月 [1:1]。",
            }]}
        elif "misaka_research_dissolve" in names:
            text = "甲县志记载水灾发生于八月 [1:1]。"
        elif "misaka_research_assign" in names:
            tool, args = "misaka_research_assign", plan
            call_id = "planB" if "revise the current" in str(content).lower() else "planA"
            if "询问范围" in str(content) and "以甲县为准" not in str(messages):
                args = {"status": "clarify", "plan_markdown": "需要确认", "clarifying_questions": ["查哪一个县？"]}
                call_id = "clarify"
            if "只回复文字" in str(content):
                tool, args = "", {}
            if call_id == "planB":
                plan["plan_markdown"] = "核对两份县志"
        elif "misaka_research_decide" in names:
            tool, args = "misaka_research_decide", {"decisions": [], "declined": []}
        elif "misaka_research_report" in names:
            tool, args = "misaka_research_report", {"markdown": "# 最终报告\n\n甲县志记载水灾发生于八月 [1:1]。"}
    events = [
        {"type": "message_start", "message": {"id": "local-message", "type": "message", "role": "assistant",
            "model": req.body.get("model", "local-model"), "content": [], "stop_reason": None,
            "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 0}}},
        {"type": "content_block_start", "index": 0, "content_block":
            {"type": "tool_use", "id": call_id, "name": tool, "input": {}}
            if tool else {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta":
            {"type": "input_json_delta", "partial_json": json.dumps(args)}
            if tool else {"type": "text_delta", "text": text}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use" if tool else "end_turn",
         "stop_sequence": None}, "usage": {"output_tokens": 3}},
        {"type": "message_stop"},
    ]
    return Reply(body="".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode())


@pytest.fixture
def model(monkeypatch, tmp_path):
    # These integrations model a standard desktop user in a temporary home.
    # test_setup covers the separate refusal path on an elevated Windows host.
    from misaka.core.network import roster
    monkeypatch.setattr(roster, "_windows_elevated", lambda: False)
    for key in os.environ:
        if key.lower().endswith("_proxy"):
            monkeypatch.delenv(key, raising=False)
    guard = tmp_path / "test-guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        "import sys\ndef audit(event, args):\n"
        "    if event == 'socket.connect' and isinstance(args[1], tuple) and args[1][0] != '127.0.0.1':\n"
        "        raise RuntimeError('offline test')\nsys.addaudithook(audit)\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join((str(guard), str(Path(__file__).resolve().parents[2]))))
    home.path("models").parent.mkdir(parents=True, exist_ok=True)
    with captureServer(_reply) as server:
        catalog = {"providers": {"local-fixture": {
            "baseUrl": server.baseUrl, "api": "anthropic-messages", "apiKey": "local-only-test",
            "models": [{"id": "local-model", "name": "Local", "input": ["text"], "reasoning": False,
                        "maxTokens": 2048, "contextWindow": 200000,
                        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}}]}}}
        if os.environ.get("MISAKA_TEST_MODEL_LOG"):
            catalog["providers"]["local-fixture"]["models"].append({
                "id": "local-alternate", "name": "Alternate", "input": ["text"], "reasoning": True,
                "maxTokens": 4096, "contextWindow": 32768,
                "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
            })
        home.path("models").write_text(json.dumps(catalog))
        home.path("settings").write_text(json.dumps({"defaultProvider": "local-fixture", "defaultModel": "local-model"}))
        yield server


def wait(client, url, ready, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(url)
        assert response.status_code == 200, response.text
        view = response.json()
        if ready(view):
            return view
        if view["status"] == "failed":
            with closing(tasks.connect(CFG["db"])) as con:
                pytest.fail(runs.get(con, view["id"])["last_error"])
        time.sleep(.15)
    pytest.fail(f"Unexpected latest run snapshot: {view}")


def command(view, action, request_id, **extra):
    return {"requestId": request_id, "action": action, "ownerInstanceId": view["ownerInstanceId"],
            "revision": view["revision"], **extra}


def test_one_call_cannot_restart_after_planning_or_refresh(client, model):
    wid = workspace(client)
    for sid in ["10032", "10033"]:
        assert client.post(API + "/setup/sister", json={"id": sid}).status_code == 200
    data = {"workspaceId": wid, "question": "何时发生水灾？", "requestId": "one", "maxCalls": 1}
    start = client.post(RUNS, json=data)
    assert start.status_code == 201
    rid = start.json()["id"]
    url = f"{RUNS}/{rid}"
    stopped = wait(client, url, lambda v: v["status"] in {"stopped", "failed"})
    assert stopped["budget"]["calls"] == {"confirmed": 1, "inFlight": 0, "unknown": 0, "remaining": 0}
    assert "调用上限" in stopped["error"]
    assert stopped["allowedActions"] == ["export"]
    assert client.post(url + "/commands", json=command(stopped, "resume", "retry")).status_code == 409
    assert client.post(RUNS, json=data).json()["id"] == rid
    assert client.get(url).json()["budget"]["calls"]["remaining"] == 0
    assert client.post(API + "/exports", json={"runId": rid}).status_code == 200
    assert len(model.requests) == 1


def test_native_review_stop_resume_and_export(client, model):
    wid = workspace(client)
    data = {"workspaceId": wid, "question": "两份县志如何记载水灾？", "requestId": "launch",
            "sourceIds": [], "maxDepth": 1, "maxNodes": 1, "planApproval": True, "maxCalls": 12}
    for sid in ["10032", "10033"]:
        added = client.post(API + "/setup/sister", json={"id": sid})
        assert added.status_code == 200, added.text
    started = client.post(RUNS, json=data)
    assert started.status_code in {200, 201}, started.text
    rid = started.json()["id"]
    url = f"{RUNS}/{rid}"
    assert client.post(RUNS, json=data).json()["id"] == rid
    assert client.post(RUNS, json={**data, "question": "不同的问题"}).status_code == 409
    first = wait(client, url, lambda v: v["reviews"])
    assert first["reviews"][0]["toolCallId"] == "planA"
    assert client.get(RUNS, params={"workspaceId": wid}).json()["runs"][0]["needsReview"] is True
    # A newly paired client can recover a lost creation response despite the first server's live driver.
    other = create_app(ServeConfig(port=8676, root=client.app.state.root))
    with TestClient(other, base_url=other.state.origin, headers={"Origin": other.state.origin}) as second:
        token = second.post("/api/pair", json={"code": other.state.auth.issue_code()}).json()["token"]
        second.headers.update({"Authorization": f"Bearer {token}"})
        assert second.get(API + "/receipts/launch").json() == {
            "runId": rid, "requestId": "launch", "status": "completed"}
        assert second.get(RUNS, params={"workspaceId": wid}).json()["runs"][0]["needsReview"] is True
    # The accepted dispatch is terminal. No extra model call to repeat the plan.
    assert len(model.requests) == 1
    assert first["budget"]["calls"]["confirmed"] == 1
    assert all(req.body["model"] == "local-model" for req in model.requests)
    assert "misaka_research_start" not in [t["name"] for req in model.requests for t in req.body.get("tools", [])]
    revise = command(first, "revise", "change", review=first["reviews"][0], text="再核对另一份")
    assert client.post(url + "/commands", json=revise).json()["status"] == "accepted"
    second = wait(client, url, lambda v: v["reviews"] and v["reviews"][0]["toolCallId"] == "planB")
    stale = command(first, "approve", "stale", review=first["reviews"][0])
    assert client.post(url + "/commands", json=stale).status_code == 409
    stop = command(second, "stop", "stop")
    assert client.post(url + "/commands", json=stop).json()["status"] == "accepted"
    stopped = wait(client, url, lambda v: "resume" in v["allowedActions"])
    assert stopped["status"] == "stopped"
    assert client.get(RUNS, params={"workspaceId": wid}).json()["runs"][0]["needsReview"] is False
    export = client.post(API + "/exports", json={"runId": rid}).json()
    result = client.get(f"{API}/artifacts/{export['id']}")
    assert result.status_code == 200 and "未完成" in result.text
    assert str(home.home()) not in result.text
    resume = command(stopped, "resume", "resume")
    assert client.post(url + "/commands", json=resume).json()["status"] == "accepted"
    restored = wait(client, url, lambda v: v["reviews"])
    assert restored["reviews"][0]["toolCallId"] == "planB"
    assert restored["budget"]["calls"]["remaining"] == 12 - len(model.requests)
    assert client.get(API + "/receipts/resume").json()["status"] == "completed"
    refuse = command(restored, "reject", "refuse", review=restored["reviews"][0])
    assert client.post(url + "/commands", json=refuse).json()["status"] == "accepted"
    assert client.post(url + "/commands", json=refuse).json()["status"] == "accepted"
    wait(client, url, lambda v: v["status"] == "stopped")


def test_native_workers_finish_authenticated_report(client, model):
    from misaka.config import profiles

    wid = workspace(client)
    catalog = json.loads(home.path("models").read_text())
    models = catalog["providers"]["local-fixture"]["models"]
    models.append({**models[0], "id": "local-sister", "name": "Collaborator"})
    home.path("models").write_text(json.dumps(catalog))
    for sid in ["10032", "10033"]:
        assert client.post(API + "/setup/sister", json={"id": sid}).status_code == 200
        profiles.persist_role_default_model(home.path("profiles_root") / sid, "local-fixture/local-sister")
    added = client.post(f"{API}/workspaces/{wid}/materials", params={"name": "甲县志.txt"},
                        content="甲县志记载水灾在八月。".encode()).json()
    data = {"workspaceId": wid, "question": "水灾发生在几月？", "requestId": "launch",
            "sourceIds": [added["id"]], "maxDepth": 1, "maxNodes": 1, "planApproval": True, "maxCalls": 100,
            "outputLanguage": "en"}
    unselected = client.post(f"{API}/workspaces/{wid}/materials", params={"name": "未选.txt"},
                             content="绝不外发的原文".encode()).json()
    other = workspace(client, "另一项目")
    assert client.post(RUNS, json={**data, "workspaceId": other}).status_code == 404
    assert unselected["id"] not in data["sourceIds"]
    started = client.post(RUNS, json=data).json()
    rid = started["id"]
    url = f"{RUNS}/{rid}"
    view = wait(client, url, lambda v: v["reviews"])
    allow = command(view, "approve", "approve", review=view["reviews"][0])
    assert client.post(url + "/commands", json=allow).json()["status"] == "completed"
    assert client.post(url + "/commands", json=allow).json()["status"] == "completed"
    race = client.post(url + "/commands", json={**allow, "requestId": "another"})
    assert race.status_code == 409
    # Each of the four native cards starts a separate interpreter on Windows.
    finished = wait(client, url, lambda v: v["status"] == "done", timeout=150)
    assert "八月 [1:1]" in finished["report"]
    cards = finished["nodes"][0]["cards"]
    assert {c["kind"] for c in cards} == {"research", "red_team", "divergence", "final_review"}
    assert all(c["status"] == "done" and c["assignee"] and c["attempts"] for c in cards)
    assert finished["budget"]["used"] > 0
    assert finished["budget"]["calls"]["confirmed"] == len(model.requests)
    export = client.post(API + "/exports", json={"runId": rid}).json()
    result = client.get(f"{API}/artifacts/{export['id']}")
    assert result.status_code == 200 and "八月 [1:1]" in result.text and "甲县志.txt" in result.text
    assert "未完成" not in result.text and str(home.home()) not in result.text
    assert any("水灾在八月" in str(request.body) for request in model.requests)
    assert all("绝不外发的原文" not in str(request.body) for request in model.requests)
    for request in model.requests:
        names = {t["name"] for t in request.body.get("tools", [])}
        assert request.body["model"] == ("local-sister" if "misaka_card_complete" in names else "local-model")
        assert not names.intersection({"bash", "web_search", "misaka_research_start", "misaka_research_consent"})
    assert any(
        "English" in str(request.body)
        for request in model.requests
        if "misaka_research_assign" in {t["name"] for t in request.body.get("tools", [])}
    )
    assert any(
        "English" in str(request.body)
        for request in model.requests
        if "misaka_card_complete" in {t["name"] for t in request.body.get("tools", [])}
    )

def test_interruption_rechecks_owner_and_restores_pending_plan(client, model, monkeypatch):
    original = asyncio.create_subprocess_exec
    children = []

    async def capture(*args, **kwargs):
        proc = await original(*args, **kwargs)
        if "misaka.serve.research_worker" in args:
            children.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
    wid = workspace(client)
    for sid in ["10032", "10033"]:
        assert client.post(API + "/setup/sister", json={"id": sid}).status_code == 200
    started = client.post(RUNS, json={"requestId": "start", "workspaceId": wid, "question": "发生时间？",
                                      "maxCalls": 12}).json()
    url = f"{RUNS}/{started['id']}"
    first = wait(client, url, lambda v: v["reviews"])
    assert "resume" not in first["allowedActions"]
    assert len(children) == 1
    client.portal.call(children[0].kill)
    interrupted = wait(client, url, lambda v: v["status"] == "interrupted")
    assert "resume" in interrupted["allowedActions"] and "approve" not in interrupted["allowedActions"]
    resume = command(interrupted, "resume", "recover")
    assert client.post(url + "/commands", json=resume).json()["status"] == "accepted"
    restored = wait(client, url, lambda v: v["reviews"])
    assert restored["ownerInstanceId"] != first["ownerInstanceId"]
    assert restored["reviews"] == first["reviews"]
    stale = command(first, "approve", "stale", review=first["reviews"][0])
    assert client.post(url + "/commands", json=stale).status_code == 409
    assert client.post(url + "/commands", json=command(restored, "stop", "stop")).status_code == 200
    wait(client, url, lambda v: v["status"] == "stopped")
    assert not client.app.state.research.jobs


def test_waiting_question_refreshes_inbox_and_requires_answer(client, model):
    wid = workspace(client)
    for sid in ["10032", "10033"]:
        assert client.post(API + "/setup/sister", json={"id": sid}).status_code == 200
    started = client.post(RUNS, json={"requestId": "start", "workspaceId": wid, "question": "询问范围",
                                      "maxCalls": 12}).json()
    url = f"{RUNS}/{started['id']}"
    prior = client.app.state.events.sequence[wid]
    question = wait(client, url, lambda v: "resume" in v["allowedActions"])
    assert question["questions"] == ["查哪一个县？"]
    assert client.app.state.events.sequence[wid] > prior
    assert client.get(RUNS, params={"workspaceId": wid}).json()["runs"][0]["needsReview"]
    assert client.post(url + "/commands", json=command(question, "resume", "empty")).status_code == 400
    answer = command(question, "resume", "answer", text="以甲县为准")
    assert client.post(url + "/commands", json=answer).json()["status"] == "accepted"
    ready = wait(client, url, lambda v: v["reviews"])
    assert not ready["questions"] and ready["reviews"][0]["toolCallId"] == "planA"
    assert client.post(url + "/commands", json=command(ready, "stop", "stop")).status_code == 200
    wait(client, url, lambda v: v["status"] == "stopped")

def test_expected_models_are_checked_before_launch_decisions_and_resume(client, model):
    wid = workspace(client)
    for sid in ["10032", "10033"]:
        assert client.post(API + "/setup/sister", json={"id": sid}).status_code == 200
    setup = client.get(API + "/setup").json()
    expected = {"model": setup["coordinatorModel"], "sisterModels": setup["sisterModels"]}
    data = {"requestId": "start", "workspaceId": wid, "question": "发生时间？", "expectedModels": expected,
            "maxCalls": 12}
    wrong = {**expected, "model": "other/model"}
    assert client.post(RUNS, json={**data, "expectedModels": wrong}).status_code == 409
    assert not model.requests
    started = client.post(RUNS, json=data).json()
    url = f"{RUNS}/{started['id']}"
    first = wait(client, url, lambda v: v["reviews"])
    from misaka.config import profiles
    pin = Path(profiles.settings_path(home.path("profiles_root") / "10032"))
    pin.write_text(json.dumps({"defaultProvider": "other", "defaultModel": "model"}))
    accept = command(first, "approve", "approve", review=first["reviews"][0])
    assert client.post(url + "/commands", json=accept).status_code == 409
    assert client.post(url + "/commands", json=command(first, "stop", "stop")).status_code == 200
    stopped = wait(client, url, lambda v: "resume" in v["allowedActions"])
    assert client.post(url + "/commands", json=command(stopped, "resume", "resume")).status_code == 409
    assert len(model.requests) == first["budget"]["calls"]["confirmed"] == 1


def test_revision_without_tool_stays_pending_and_clarification_reopens_questions(client, model):
    wid = workspace(client)
    for sid in ["10032", "10033"]:
        assert client.post(API + "/setup/sister", json={"id": sid}).status_code == 200
    started = client.post(RUNS, json={"requestId": "rev", "workspaceId": wid, "question": "何时？",
                                      "maxCalls": 12}).json()
    url = f"{RUNS}/{started['id']}"
    first = wait(client, url, lambda v: v["reviews"])
    revise = command(first, "revise", "change", review=first["reviews"][0], text="只回复文字")
    assert client.post(url + "/commands", json=revise).json()["status"] == "accepted"
    unchanged = wait(client, url, lambda v: v.get("error") and v["reviews"], timeout=8)
    assert unchanged["reviews"] == first["reviews"]
    revise = command(unchanged, "revise", "question", review=first["reviews"][0], text="请询问范围")
    assert client.post(url + "/commands", json=revise).json()["status"] == "accepted"
    waiting = wait(client, url, lambda v: v["questions"], timeout=8)
    assert waiting["questions"] == ["查哪一个县？"]
    assert not waiting["reviews"]
