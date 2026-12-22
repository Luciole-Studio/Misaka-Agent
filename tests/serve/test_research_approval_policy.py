"""G1: Explicit planApproval policy must persist from preview through execution and resume."""
from contextlib import closing
from unittest.mock import AsyncMock

import pytest

from misaka.config import CFG
from misaka.core.platform import tasks
from misaka.core.research import planner, runs
from misaka.serve import research
from tests.serve.test_research_api import (  # noqa: F401
    API,
    RUNS,
    client,
    model,
    workspace,
)


def _setup_workspace(client):
    wid = workspace(client)
    for sid in ("10032", "10033"):
        assert client.post(API + "/setup/sister", json={"id": sid}).status_code == 200
    added = client.post(
        f"{API}/workspaces/{wid}/materials",
        params={"name": "审批测试.txt"},
        content="光绪二十年本县办理赈粮，在册一百户。".encode(),
    ).json()
    return wid, added["id"]


def test_explicit_plan_approval_persists_across_preview_and_launch(client, model, monkeypatch):  # noqa: F811
    wid, sid = _setup_workspace(client)
    launch = AsyncMock()
    monkeypatch.setattr(research.Research, "launch", launch)

    # 1. Explicit planApproval=False must be honored in preview, launch, snapshot, and persisted limits.
    auto_body = {
        "workspaceId": wid,
        "question": "核对赈粮户数",
        "requestId": "auto-policy-1",
        "sourceIds": [sid],
        "mode": "standard",
        "planApproval": False,
        "maxCalls": 4,
    }
    preview = client.post(RUNS + "/preview", json=auto_body)
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["limits"]["plan_approval"] is False
    legacy_digest = research.digest([research.Launch(**auto_body).model_dump(
        exclude={"previewDigest", "expectedModels", "outputLanguage"}),
        plan["models"], plan["excerpt"], plan["maxCalls"]])
    assert client.post(RUNS, json={**auto_body, "expectedModels": plan["models"],
                                  "previewDigest": legacy_digest}).status_code == 409
    launch.assert_not_awaited()

    # Changing planApproval after preview must invalidate the preview digest.
    tampered = {
        **auto_body,
        "planApproval": True,
        "expectedModels": plan["models"],
        "previewDigest": plan["digest"],
    }
    assert client.post(RUNS, json=tampered).status_code == 409

    created = client.post(
        RUNS,
        json={**auto_body, "expectedModels": plan["models"], "previewDigest": plan["digest"]},
    )
    assert created.status_code == 201, created.text
    view = created.json()
    assert view["limits"]["planApproval"] is False
    assert view["limits"]["mode"] == "standard"

    # Idempotent replay with same requestId & policy returns the same run.
    replay = client.post(
        RUNS,
        json={**auto_body, "expectedModels": plan["models"], "previewDigest": plan["digest"]},
    )
    assert replay.status_code == 201
    assert replay.json()["id"] == view["id"]

    # Reusing requestId with a different approval policy must conflict.
    assert client.post(RUNS, json=tampered).status_code == 409

    with closing(tasks.connect(CFG["db"])) as con:
        run = runs.get(con, view["id"])
        assert runs.limits(run)["plan_approval"] is False
        # Even if global setting is True, persisted run policy wins on resume and follow-ups.
        assert planner.plan_waits_for_user({"research_plan_approval": True}, run) is False
        # Reframing the original question still forces manual approval.
        assert planner.plan_needs_user(
            {"research_plan_approval": True}, run, {"reframed_question": "改问另一个县"}
        ) is True

    # 2. Omitting planApproval preserves the legacy manual-approval default.
    legacy_body = {
        "workspaceId": wid,
        "question": "默认手动审批",
        "requestId": "legacy-default-1",
        "sourceIds": [sid],
        "maxCalls": 4,
    }
    legacy_preview = client.post(RUNS + "/preview", json=legacy_body)
    assert legacy_preview.status_code == 200, legacy_preview.text
    legacy_plan = legacy_preview.json()
    assert legacy_plan["limits"]["plan_approval"] is True

    legacy_created = client.post(
        RUNS,
        json={
            **legacy_body,
            "expectedModels": legacy_plan["models"],
            "previewDigest": legacy_plan["digest"],
        },
    )
    assert legacy_created.status_code == 201, legacy_created.text
    assert legacy_created.json()["limits"]["planApproval"] is True
    assert launch.await_count == 2


def test_snapshot_exposes_waiting_reason_for_approval_clarify_and_budget(client, model, monkeypatch):  # noqa: F811
    wid, sid = _setup_workspace(client)
    monkeypatch.setattr(research.Research, "launch", AsyncMock())

    body = {
        "workspaceId": wid,
        "question": "核对等待原因",
        "requestId": "waiting-reason-1",
        "sourceIds": [sid],
        "mode": "deep",
        "planApproval": True,
        "maxCalls": 4,
    }
    plan = client.post(RUNS + "/preview", json=body).json()
    rid = client.post(
        RUNS, json={**body, "expectedModels": plan["models"], "previewDigest": plan["digest"]}
    ).json()["id"]

    # Waiting for clarification
    with closing(tasks.connect(CFG["db"])) as con:
        runs.set_state(con, rid, status="waiting_input")
    detail = client.get(f"{RUNS}/{rid}").json()
    assert detail["waitingReason"] == "clarification"

    # Active with a pending plan review
    target = AsyncMock()
    target.public = {"kind": "plan", "nodeId": "n1", "round": 1, "toolCallId": "tc1", "summary": "计划"}
    target.record = {"instance": "inst-1"}
    target.identity = {"kind": "plan", "nodeId": "n1", "round": 1, "toolCallId": "tc1"}
    target.revision_failed = False
    with closing(tasks.connect(CFG["db"])) as con:
        runs.set_state(con, rid, status="active")
    monkeypatch.setattr(research.approvals, "proposals", AsyncMock(return_value=[target]))
    detail = client.get(f"{RUNS}/{rid}").json()
    assert detail["waitingReason"] == "plan_approval"

    # Call cap exhausted
    monkeypatch.setattr(research.approvals, "proposals", AsyncMock(return_value=[]))
    with closing(tasks.connect(CFG["db"])) as con:
        for i in range(1, 5):
            con.execute(
                "INSERT INTO desktop_research_calls VALUES(?,?,?,?,?,?,?)",
                (rid, i, f"t{i}", "local-fixture/local-model", 1, "id", "confirmed"),
            )
    detail = client.get(f"{RUNS}/{rid}").json()
    assert detail["waitingReason"] == "call_cap"
