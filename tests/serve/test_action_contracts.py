"""Typed desktop action contracts, confirmation binding and durable receipts."""

import hashlib
import json
import time
from pathlib import Path
from uuid import uuid4

import pytest

from misaka.serve import sessions
from misaka.serve.action_catalog import catalog, contract
from misaka.serve.actions import Action
from scripts import check_desktop_actions as coverage
from tests.serve.test_desk import Desk, browser


@pytest.fixture
def service(tmp_path):
    with browser(tmp_path / "contracts") as client:
        desk = Desk(client)
        desk.do("sample")
        yield client, desk


def populated_session(client, desk):
    created = client.post(
        "/api/v1/sessions", json={"workspaceId": desk.id, "title": "契约测试"}
    )
    assert created.status_code == 200, created.text
    snapshot = created.json()
    sent = client.post(
        "/api/v1/sessions/" + snapshot["id"] + "/commands",
        json={
            "ownerInstanceId": snapshot["ownerInstanceId"],
            "revision": snapshot["revision"],
            "requestId": uuid4().hex,
            "action": "extract",
            "sourceIds": [desk.state["sampleId"]],
            "text": "名册",
        },
    )
    assert sent.status_code == 200, sent.text
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        snapshot = client.get("/api/v1/sessions/" + snapshot["id"]).json()
        if snapshot["state"] == "idle":
            return snapshot
        time.sleep(0.02)
    pytest.fail("local extraction did not settle")


def compact_body(snapshot, wid, summary="保留水灾与赈济结论。"):
    return {
        "requestId": uuid4().hex,
        "workspaceId": wid,
        "action": "session.compact",
        "sessionId": snapshot["id"],
        "ownerInstanceId": snapshot["ownerInstanceId"],
        "revision": snapshot["revision"],
        "parameters": {"summary": summary},
    }


def test_catalog_has_complete_contracts_and_legacy_availability():
    features = {"nativeReading", "projectLinks", "feedback", "teamActions", "researchGraph"}
    rows = catalog(features, True, True)
    assert len(rows) == 47
    assert {row["id"] for row in rows} == {
        "search.all", "extract", "chat", "research", "research.deep",
        "research.graph", "research.history", "board", "links", "doc.add",
        "doc.list", "doc.verify", "read", "read.overview", "read.reconstruct",
        "read.presuppose", "read.transform", "read.compare", "read.translate",
        "read.reread", "read.generate", "skill", "bundles", "market",
        "connections", "model.presets", "models", "thinking", "task", "sister",
        "team", "session.new", "session.resume", "session.tree", "session.clone",
        "session.fork", "session.compact", "session.carry", "session.organize",
        "session.usage", "session.copy", "session.export", "settings",
        "appearance", "maintenance", "help", "feedback",
    }
    assert {row["alias"] for row in rows} == {
        "search", "find", "chat", "research", "research deep", "research graph",
        "research status", "board", "project", "doc add", "doc list",
        "doc verify", "read", "read overview", "read reconstruct",
        "read presuppose", "read transform", "read compare", "read translate",
        "read reread", "read generate", "skill", "bundles", "skills", "mcp",
        "moa", "model", "thinking", "task", "sister", "create", "new",
        "resume", "tree", "clone", "fork", "compact", "new --carry", "name",
        "usage", "copy", "export", "settings", "theme", "doctor", "help",
        "feedback",
    }
    coverage.validate_contracts({row["id"]: row for row in rows})
    assert len({row["id"] for row in rows}) == 47
    assert len({row["alias"] for row in rows}) == 47
    assert all(set(row["labels"]) == {"zh-CN", "ja", "en"} for row in rows)
    assert all(row["guiPath"] == "/" + row["alias"] for row in rows)

    by_id = {row["id"]: row for row in rows}
    team = by_id["team"]
    assert {"member", "title", "body", "model", "generationSettings"} <= {
        parameter["name"] for parameter in team["parameters"]
    }
    assert team["modelPolicy"]["requiresModel"] is True
    assert all(team["modelPolicy"][key] for key in (
        "allowModelOverride", "allowReasoningOverride",
        "allowContextWindowOverride", "allowMaxOutputOverride",
    ))
    assert {"outputLanguage", "mode"} <= {
        parameter["name"] for parameter in by_id["research.graph"]["parameters"]
    }
    assert {"focus", "readingId", "nodeId", "lenses", "using"} <= {
        parameter["name"] for parameter in by_id["read"]["parameters"]
    }

    unavailable = {row["id"]: row["unavailable"] for row in catalog(set(), False, False)}
    assert unavailable["sister"] == unavailable["task"] == "teamActions"
    assert unavailable["read.reread"] == "nativeReading"
    assert unavailable["links"] == "projectLinks"
    assert unavailable["feedback"] == "feedback"
    assert unavailable["session.clone"] == "session"
    assert unavailable["doc.verify"] == "materials"
    assert unavailable["session.new"] is None


def test_legacy_digest_is_unchanged_and_new_digest_binds_normalized_parameters():
    legacy = Action(
        requestId="r", workspaceId="w", action="session.clone",
        sessionId="s", ownerInstanceId="o", revision=1,
    )
    historical = (
        '{"requestId":"r","workspaceId":"w","action":"session.clone",'
        '"sessionId":"s","ownerInstanceId":"o","revision":1,"entryId":null,'
        '"summary":"","quote":"","sourceIds":[]}'
    )
    assert legacy.digest() == hashlib.sha256(historical.encode()).hexdigest()

    full_legacy = Action(
        requestId="r", workspaceId="w", action="session.clone",
        sessionId="s", ownerInstanceId="o", revision=1, entryId=None,
        summary="", quote="", sourceIds=[],
    )
    assert full_legacy.digest() == hashlib.sha256(
        full_legacy.model_dump_json(exclude={"confirmation", "parameters"}).encode()
    ).hexdigest()

    first = Action(
        requestId="r", workspaceId="w", action="session.new", parameters={}
    )
    explicit = Action(
        requestId="r", workspaceId="w", action="session.new",
        parameters={"title": "新对话"},
    )
    changed = Action(
        requestId="r", workspaceId="w", action="session.new",
        parameters={"title": "另一个标题"},
    )
    assert first.digest() == explicit.digest()
    assert first.digest() != changed.digest()


@pytest.mark.parametrize(
    "body",
    [
        {"action": "session.compact", "parameters": {"summary": "x", "command": "rm -rf /"}},
        {"action": "session.compact", "parameters": {"summary": 123}},
        {"action": "session.compact", "parameters": {}},
        {"action": "session.compact", "parameters": {"summary": "x"}, "command": "cmd.exe"},
        {"action": "chat", "parameters": {"expectedProvider": "local"}},
        {"action": "research", "parameters": {"outputLanguage": "fr"}},
        {"action": "read.overview", "parameters": {}},
    ],
)
def test_invalid_or_raw_parameters_are_rejected(service, body):
    client, desk = service
    payload = {"requestId": uuid4().hex, "workspaceId": desk.id, **body}
    response = client.post("/api/v1/actions/preview", json=payload)
    assert response.status_code == 400, response.text


def test_compact_preview_execute_idempotency_conflict_and_receipt(service):
    client, desk = service
    snapshot = populated_session(client, desk)
    body = compact_body(snapshot, desk.id)
    preview = client.post("/api/v1/actions/preview", json=body)
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["parameters"] == {"summary": "保留水灾与赈济结论。"}
    assert plan["executionPlan"]["handler"] == "session"
    assert plan["executionPlan"]["sideEffects"] == "session-write"
    assert plan["cost"] == {
        "kind": "zero", "modelCalls": 0, "budgetSource": "none",
        "mayIncurProviderFee": False,
    }
    assert plan["permission"]["capabilities"] == ["sessions"]
    assert plan["recipient"]["kind"] == "local"
    assert plan["guiPath"] == "/compact"
    assert len(plan["confirmationDigest"]) == 64
    assert len(plan["confirmation"]) == 64

    endpoint = "/api/v1/actions/execute"
    assert client.post(endpoint, json=body).status_code == 409
    assert client.post(endpoint, json=body | {"confirmation": "0" * 64}).status_code == 409
    command = body | {"confirmation": plan["confirmation"]}
    sequence = client.app.state.events.sequence[desk.id]
    executed = client.post(endpoint, json=command)
    assert executed.status_code == 200, executed.text
    assert client.app.state.events.sequence[desk.id] == sequence + 1
    assert executed.json()["status"] == "completed"
    assert executed.json()["sessionId"] == snapshot["id"]
    assert client.post(endpoint, json=command).json() == executed.json()
    assert client.post(
        endpoint, json=command | {"parameters": {"summary": "同号异内容"}}
    ).status_code == 409
    assert client.get("/api/v1/receipts/" + body["requestId"]).json() == executed.json()


def test_session_tree_execute_is_idempotent_without_storing_transcript_text(service):
    client, desk = service
    snapshot = populated_session(client, desk)
    body = {
        "requestId": uuid4().hex, "workspaceId": desk.id,
        "action": "session.tree", "sessionId": snapshot["id"],
        "ownerInstanceId": snapshot["ownerInstanceId"],
        "revision": snapshot["revision"], "parameters": {},
    }
    preview = client.post("/api/v1/actions/preview", json=body)
    assert preview.status_code == 200, preview.text
    command = body | {"confirmation": preview.json()["confirmation"]}
    executed = client.post("/api/v1/actions/execute", json=command)
    assert executed.status_code == 200, executed.text
    assert executed.json()["entries"]
    assert client.post("/api/v1/actions/execute", json=command).json() == executed.json()
    receipt = client.get("/api/v1/receipts/" + body["requestId"]).json()
    assert "entries" not in receipt
    assert "名册" not in json.dumps(receipt, ensure_ascii=False)


def test_legacy_top_level_compact_summary_still_executes(service):
    client, desk = service
    snapshot = populated_session(client, desk)
    body = compact_body(snapshot, desk.id)
    legacy = {key: value for key, value in body.items() if key != "parameters"}
    legacy["summary"] = body["parameters"]["summary"]
    preview = client.post("/api/v1/actions/preview", json=legacy)
    assert preview.status_code == 200, preview.text
    command = legacy | {"confirmation": preview.json()["confirmation"]}
    executed = client.post("/api/v1/actions/execute", json=command)
    assert executed.status_code == 200, executed.text
    assert client.post("/api/v1/actions/execute", json=command).json() == executed.json()


def test_typed_fork_uses_the_selected_entry(service):
    client, desk = service
    snapshot = populated_session(client, desk)
    tree = client.post(
        "/api/v1/actions/preview",
        json={
            "requestId": uuid4().hex, "workspaceId": desk.id,
            "action": "session.tree", "sessionId": snapshot["id"],
            "ownerInstanceId": snapshot["ownerInstanceId"],
            "revision": snapshot["revision"], "parameters": {},
        },
    )
    assert tree.status_code == 200, tree.text
    entry = tree.json()["entries"][0]["id"]
    body = {
        "requestId": uuid4().hex, "workspaceId": desk.id,
        "action": "session.fork", "sessionId": snapshot["id"],
        "ownerInstanceId": snapshot["ownerInstanceId"],
        "revision": snapshot["revision"],
        "parameters": {"entryId": entry},
    }
    preview = client.post("/api/v1/actions/preview", json=body)
    assert preview.status_code == 200, preview.text
    executed = client.post(
        "/api/v1/actions/execute",
        json=body | {"confirmation": preview.json()["confirmation"]},
    )
    assert executed.status_code == 200, executed.text
    assert executed.json()["sessionId"] != snapshot["id"]


def test_stale_revision_owner_and_workspace_permissions_fail_closed(service):
    client, desk = service
    snapshot = populated_session(client, desk)
    body = compact_body(snapshot, desk.id)
    assert client.post(
        "/api/v1/actions/preview", json=body | {"ownerInstanceId": "foreign"}
    ).status_code == 409
    other = client.post("/api/v1/workspaces", json={"name": "其他项目"})
    assert other.status_code == 200, other.text
    assert client.post(
        "/api/v1/actions/preview", json=body | {"workspaceId": other.json()["id"]}
    ).status_code == 403

    preview = client.post("/api/v1/actions/preview", json=body)
    assert preview.status_code == 200, preview.text
    sessions._manager(client.app).ledger.advance(snapshot["id"])
    assert client.post(
        "/api/v1/actions/execute",
        json=body | {"confirmation": preview.json()["confirmation"]},
    ).status_code == 409

    client.app.state.capabilities.remove("sessions")
    try:
        assert client.post("/api/v1/actions/preview", json=body).status_code == 403
    finally:
        client.app.state.capabilities.append("sessions")


def test_unknown_receipt_is_not_replayed(service):
    client, _ = service
    request_id = uuid4().hex
    response = client.get("/api/v1/receipts/" + request_id)
    assert response.status_code == 200
    assert response.json() == {"requestId": request_id, "status": "unknown"}


def test_defaults_and_client_only_execution_are_idempotent(service):
    client, desk = service
    body = {
        "requestId": uuid4().hex, "workspaceId": desk.id,
        "action": "session.new", "parameters": {},
    }
    preview = client.post("/api/v1/actions/preview", json=body)
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["parameters"] == {"title": "新对话"}
    assert plan["executionPlan"]["mode"] == "client"
    assert plan["executionPlan"]["delegateRoute"] == "/api/v1/sessions"
    assert plan["cost"]["modelCalls"] == 0
    command = body | {"confirmation": plan["confirmation"]}
    executed = client.post("/api/v1/actions/execute", json=command)
    assert executed.status_code == 200, executed.text
    assert executed.json()["clientRequired"] is True
    assert executed.json()["calls"] == 0
    assert client.post("/api/v1/actions/execute", json=command).json() == executed.json()
    assert client.post(
        "/api/v1/actions/execute",
        json=command | {"parameters": {"title": "另一个标题"}},
    ).status_code == 409


def test_quotation_parameters_are_preserved_and_zero_call(service):
    client, desk = service
    body = {
        "requestId": uuid4().hex, "workspaceId": desk.id, "action": "doc.verify",
        "parameters": {"sourceIds": [desk.state["sampleId"]], "quote": "外来流民"},
    }
    preview = client.post("/api/v1/actions/preview", json=body)
    assert preview.status_code == 200, preview.text
    result = preview.json()
    assert result["parameters"] == body["parameters"]
    assert result["hits"][0]["page"] == 5
    assert result["calls"] == 0
    assert result["cost"]["kind"] == "zero"
    assert result["recipient"]["kind"] == "local"

    endpoint = "/api/v1/actions/execute"
    assert client.post(endpoint, json=body).status_code == 409
    command = body | {"confirmation": result["confirmation"]}
    executed = client.post(endpoint, json=command)
    assert executed.status_code == 200, executed.text
    assert executed.json()["hits"] == result["hits"]
    assert client.post(endpoint, json=command).json() == executed.json()
    receipt = client.get("/api/v1/receipts/" + body["requestId"]).json()
    assert "外来流民" not in json.dumps(receipt, ensure_ascii=False)
    assert "parameters" not in receipt
    assert receipt["status"] == "completed"

    duplicate = body | {
        "parameters": {"sourceIds": [desk.state["sampleId"]] * 2, "quote": "外来流民"}
    }
    assert client.post("/api/v1/actions/preview", json=duplicate).status_code == 400


def test_external_recipient_contract_does_not_claim_a_server_write(service):
    client, desk = service
    body = {
        "requestId": uuid4().hex, "workspaceId": desk.id, "action": "feedback",
        "parameters": {
            "title": "一条待确认的反馈", "steps": "打开动作卡片",
            "actual": "显示契约", "expected": "确认后发送",
        },
    }
    preview = client.post("/api/v1/actions/preview", json=body)
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["recipient"] == {"kind": "external", "selection": "approved-service"}
    assert plan["executionPlan"]["sideEffects"] == "none"
    assert plan["executionPlan"]["delegateRoute"].endswith("/feedback")
    assert plan["parameters"] == body["parameters"] | {"category": "other", "kind": "bug"}
    command = body | {"confirmation": plan["confirmation"]}
    executed = client.post("/api/v1/actions/execute", json=command)
    assert executed.status_code == 200, executed.text
    receipt = client.get("/api/v1/receipts/" + body["requestId"]).json()
    assert "一条待确认的反馈" not in json.dumps(receipt, ensure_ascii=False)
    assert "parameters" not in receipt
    assert receipt["status"] == "completed"


def test_report_example_matches_a_shipped_contract():
    document = (
        Path(__file__).resolve().parents[2]
        / "docs" / "desktop" / "action-contracts.md"
    ).read_text(encoding="utf-8")
    example = json.loads(document.split("```json\n", 1)[1].split("\n```", 1)[0])
    shipped = {
        row["id"]: row for row in catalog(
            {"nativeReading", "projectLinks", "feedback", "teamActions", "researchGraph"},
            True, True,
        )
    }
    assert example["contract"] == shipped[example["contract"]["id"]]
    assert example["preview"]["parameters"] == {"summary": "保留水灾与赈济结论。"}
    assert contract(example["contract"]["id"])["execution"]["writes"] is True
