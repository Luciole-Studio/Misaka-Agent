"""G2/A1: /goal persistent state machine, scoped auto-approval, trust boundaries, and restart reconciliation."""
from contextlib import closing
import hashlib
import json
import time

import pytest
from starlette.testclient import TestClient

from misaka.config import CFG
from misaka.core import goal
from misaka.core.platform import tasks
from unittest.mock import AsyncMock

import misaka.serve
from misaka.serve import research_store
from misaka.serve.app import ServeConfig, create_app

SCOPE = {"materials": [{"sourceId": "s1", "sourceVersion": "a" * 64, "ranges": [{"first": 1, "last": 4}]}],
         "models": ["westlake/Qwen"], "tools": ["read"], "mode": "standard", "allowSupplement": True}
API = "/api/v1"
GOALS = API + "/goals"


@pytest.fixture
def client(tmp_path, monkeypatch):
    from misaka.serve import goal_service
    monkeypatch.setattr(goal_service, "changed", AsyncMock())
    app = create_app(ServeConfig(port=8676, root=tmp_path))
    with TestClient(app, base_url=app.state.origin, headers={"Origin": app.state.origin}) as c:
        token = c.post("/api/pair", json={"code": app.state.auth.issue_code(desktop=True)}).json()["token"]
        c.headers.update({"Authorization": f"Bearer {token}"})
        yield c


def _workspace(client, name="目标研究"):
    return client.post(API + "/workspaces", json={"name": name}).json()["id"]


def _seed_bound_artifact(con, root, workspace_id, run_id, artifact_id, study_dir, filename="report.md", content="# 报告\n\n已核验内容。"):
    study_dir.mkdir(parents=True, exist_ok=True)
    art_path = study_dir / filename
    art_path.write_text(content, encoding="utf-8")
    sha = hashlib.sha256(art_path.read_bytes()).hexdigest()
    now = int(time.time())
    con.execute(
        """INSERT OR REPLACE INTO research_runs(
            id, workspace, question, phase, status, wave, limits_json, token_start, stop_requested, created_at, updated_at
        ) VALUES(?, ?, '研究问题', 'report', 'completed', 1, '{}', 0, 0, ?, ?)""",
        (run_id, str(study_dir.resolve()), now, now),
    )
    con.execute(
        """INSERT OR REPLACE INTO desktop_studies(
            run_id, root, workspace_id, question, sources, models, call_cap
        ) VALUES(?, ?, ?, '研究问题', '[]', '{}', 10)""",
        (run_id, str(root.resolve()), workspace_id),
    )
    con.execute(
        """INSERT OR REPLACE INTO research_artifacts(
            id, run_id, kind, title, path, sha256, metadata_json, created_at
        ) VALUES(?, ?, 'report', '研究报告', ?, ?, '{}', ?)""",
        (artifact_id, run_id, filename, sha, now),
    )
    con.commit()
    return art_path, sha


def test_goal_lifecycle_edit_clear_and_zero_cost_reads(client):
    wid = _workspace(client)
    created = client.post(
        GOALS,
        json={
            "requestId": "create", "workspaceId": wid,
            "objective": "核对光绪二十年赈粮名册与流民附注",
            "acceptance": ["区分在册与未入册", "保留原文页码"],
            "budgetCap": 10,
            "closeoutReserve": 2,
        },
    )
    assert created.status_code == 201, created.text
    g = created.json()
    gid = g["id"]
    assert g["status"] == "waiting_decision"
    assert g["bound"] is True
    assert g["budgetCap"] == 10 and g["closeoutReserve"] == 2
    assert g["authVersion"] == 1

    # Listing & reading are zero-cost and return current binding
    listed = client.get(GOALS, params={"workspaceId": wid}).json()
    assert listed["currentId"] == gid
    assert len(listed["goals"]) == 1

    # Confirm authorization moves to running
    confirmed = client.post(
        f"{GOALS}/{gid}/commands",
        json={
            "action": "confirm", "requestId": "confirm", "expectedVersion": 1,
            "expectedAuthVersion": g["authVersion"],
            "authScope": SCOPE,
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    g2 = confirmed.json()
    assert g2["status"] == "running"
    assert g2["authVersion"] == 2
    assert g2["authorizationActive"] is True

    # Edit keeps history and forces re-confirmation (invalidates previous authVersion)
    edited = client.post(
        f"{GOALS}/{gid}/commands",
        json={
            "action": "edit", "requestId": "edit", "expectedVersion": 2, "expectedAuthVersion": 2,
            "objective": "核对光绪二十年赈粮名册、流民附注及邻县对照",
            "acceptance": ["区分在册与未入册", "核对邻县口径", "保留原文页码"],
        },
    )
    assert edited.status_code == 200, edited.text
    g3 = edited.json()
    assert g3["status"] == "waiting_decision"
    assert g3["blocker"] == "objective_changed"
    assert g3["authVersion"] == 3
    assert len(g3["history"]) >= 1
    assert g3["history"][0]["objective"] == "核对光绪二十年赈粮名册与流民附注"

    # Old authVersion cannot re-confirm or clear
    stale = client.post(
        f"{GOALS}/{gid}/commands",
        json={"action": "confirm", "requestId": "stale", "expectedVersion": 3, "expectedAuthVersion": 2, "authScope": {"sources": ["s1:1-6"]}},
    )
    assert stale.status_code == 409

    stale_clear = client.post(
        f"{GOALS}/{gid}/commands",
        json={"action": "clear", "requestId": "clear", "expectedVersion": 3, "expectedAuthVersion": 2},
    )
    assert stale_clear.status_code == 409

    missing_version_clear = client.post(
        f"{GOALS}/{gid}/commands",
        json={"action": "clear"},
    )
    assert missing_version_clear.status_code == 400

    # Clear with matching version unbinds current goal but retains full history
    cleared = client.post(
        f"{GOALS}/{gid}/commands",
        json={"action": "clear", "requestId": "clear", "expectedVersion": 3, "expectedAuthVersion": g3["authVersion"]},
    )
    assert cleared.status_code == 200, cleared.text
    after_clear = client.get(GOALS, params={"workspaceId": wid}).json()
    assert after_clear["currentId"] is None
    assert len(after_clear["goals"]) == 1
    assert client.get(f"{GOALS}/{gid}").json()["history"][0]["objective"] == "核对光绪二十年赈粮名册与流民附注"

    # Creating a new goal and attempting to clear with the old goal id fails closed
    g_new = client.post(
        GOALS,
        json={"requestId": "new", "workspaceId": wid, "objective": "新目标"},
    ).json()
    wrong_clear = client.post(
        f"{GOALS}/{gid}/commands",
        json={"action": "clear", "requestId": "late", "expectedVersion": 4, "expectedAuthVersion": 3},
    )
    assert wrong_clear.status_code == 409
    assert client.get(GOALS, params={"workspaceId": wid}).json()["currentId"] == g_new["id"]


def test_in_scope_auto_approval_dedup_and_hard_stops():
    with closing(tasks.connect(CFG["db"])) as con:
        goal.init(con)
        g = goal.create_goal(
            con, "w1", "调查县志", acceptance=["有依据"], budget_cap=10, closeout_reserve=2
        )
        g = goal.confirm_authorization(
            con,
            g["id"],
            expected_version=g["authVersion"],
            auth_scope=SCOPE,
        )

        # In-scope actions auto-approve while running & within budget
        for kind in ("plan", "dispatch", "supplement", "review", "revise", "local_export"):
            res = goal.evaluate_decision(
                con,
                g["id"],
                kind,
                {**SCOPE, "step": kind},
                auth_version=g["authVersion"],
            )
            assert res["approved"] is True and res["reason"] == "in_scope_auto"

        # Actual requested scope validation denies out-of-range sources, ungranted model/tool, or excess cost
        assert goal.evaluate_decision(
            con, g["id"], "dispatch", {"sources": ["s1:3-6"]}, auth_version=g["authVersion"]
        )["approved"] is False
        assert goal.evaluate_decision(
            con, g["id"], "dispatch", {"sources": ["s2:1"]}, auth_version=g["authVersion"]
        )["approved"] is False
        assert goal.evaluate_decision(
            con, g["id"], "dispatch", {**SCOPE, "models": ["other/model"]}, auth_version=g["authVersion"]
        )["approved"] is False
        assert goal.evaluate_decision(
            con, g["id"], "dispatch", {**SCOPE, "tools": ["shell"]}, auth_version=g["authVersion"]
        )["approved"] is False
        assert goal.evaluate_decision(
            con, g["id"], "dispatch", {**SCOPE, "cost": 9}, auth_version=g["authVersion"]
        )["reason"] == "closeout_reserve_reached"

        # High-risk actions NEVER auto-approve and deduplicate identical requests
        for forbidden in (
            "reframe",
            "expand_sources",
            "external_send",
            "tool_escalation",
            "account_escalation",
            "increase_budget",
            "public_publish",
            "adopt_on_behalf",
        ):
            r1 = goal.evaluate_decision(con, g["id"], forbidden, {"detail": forbidden}, auth_version=g["authVersion"])
            r2 = goal.evaluate_decision(con, g["id"], forbidden, {"detail": forbidden}, auth_version=g["authVersion"])
            assert r1["approved"] is False
            assert r1["decisionId"] == r2["decisionId"]
            assert r2["deduplicated"] is True

        # Replay after budget drops into reserve MUST recheck and deny
        replay_details = {**SCOPE, "step": "replay_budget", "cost": 2}
        first = goal.evaluate_decision(con, g["id"], "dispatch", replay_details, auth_version=g["authVersion"])
        assert first["approved"] is True
        goal.record_budget_charge(con, g["id"], 8, receipt_id="r1")
        replay_budget = goal.evaluate_decision(con, g["id"], "dispatch", replay_details, auth_version=g["authVersion"])
        assert replay_budget["deduplicated"] is True
        assert replay_budget["approved"] is False
        assert replay_budget["reason"] == "closeout_reserve_reached"

        # Replay after revoke/version change MUST recheck and deny
        goal.revoke_authorization(con, g["id"], reason="user_revoked")
        blocked_replay = goal.evaluate_decision(con, g["id"], "dispatch", replay_details, auth_version=g["authVersion"])
        assert blocked_replay["deduplicated"] is True
        assert blocked_replay["approved"] is False


def test_stall_notice_then_pause_and_no_unbacked_completion(tmp_path):
    with closing(research_store.connect()) as con:
        goal.init(con)
        root = tmp_path / "root_complete"
        root.mkdir()
        g = goal.create_goal(
            con,
            "w2",
            "研究概念变迁",
            root=root,
            acceptance=["证据充分"],
            required_answers=["q_main"],
            budget_cap=5,
            closeout_reserve=1,
        )
        g = goal.confirm_authorization(
            con, g["id"], root=root, expected_version=g["authVersion"], auth_scope=SCOPE
        )

        # Verbal claim of done without evidence cannot complete the goal
        with pytest.raises(ValueError):
            goal.complete_goal(con, g["id"], root=root, status="achieved", evidence_refs=[], basis="模型认为已完成")

        # Unbound or fake artifact references cannot complete the goal
        with pytest.raises(ValueError):
            goal.complete_goal(con, g["id"], root=root, status="bounded_closeout", evidence_refs=["s1:5"], basis="伪造引用")

        # First non-progress round emits notice, second pauses
        p1 = goal.record_progress(con, g["id"], root=root, kind="model_claim_done", summary="好像做完了")
        assert p1["status"] == "running" and p1["stalledRounds"] == 1 and p1["stalledNoticeSent"] is True
        p2 = goal.record_progress(con, g["id"], root=root, kind="idle", summary="无新增证据")
        assert p2["status"] == "paused" and p2["blocker"] == "stalled"

        # Real progress resets stall counter
        goal.resume_goal(con, g["id"], root=root)
        p3 = goal.record_progress(con, g["id"], root=root, kind="new_evidence", summary="找到第5页附注")
        assert p3["status"] == "running" and p3["stalledRounds"] == 0

        # Seed real bound research run + artifact on disk
        art_path, _sha = _seed_bound_artifact(
            con, root, "w2", "run_ok_1", "art_ok_1", root / "studies" / "run_ok_1"
        )
        goal.bind_research_run(con, g["id"], "run_ok_1", root=root, workspace_id="w2")

        # Still fails until required answer q_main is verified against a bound artifact
        with pytest.raises(ValueError):
            goal.complete_goal(
                con,
                g["id"],
                root=root,
                status="achieved",
                evidence_refs=["art_ok_1"],
                basis="产物已存在但必需回答未核验",
            )

        # Verify required answer, then test tamper detection
        goal.verify_required_answer(
            con, g["id"], "q_main", artifact_id="art_ok_1", verified_by="worker", basis="核验一致", root=root
        )
        original_text = art_path.read_text(encoding="utf-8")
        art_path.write_text("tampered", encoding="utf-8")
        with pytest.raises(ValueError):
            goal.complete_goal(
                con, g["id"], root=root, status="achieved", evidence_refs=["art_ok_1"], basis="摘要应不匹配"
            )

        # Restore original file and complete cleanly
        art_path.write_text(original_text, encoding="utf-8")
        done = goal.complete_goal(
            con, g["id"], root=root, status="bounded_closeout", evidence_refs=["art_ok_1"], basis="核心分歧已列明依据"
        )
        assert done["status"] == "bounded_closeout" and done["endReason"] == "核心分歧已列明依据"


def test_restart_reconciliation_and_stop_in_flight_disclosure():
    with closing(tasks.connect(CFG["db"])) as con:
        goal.init(con)
        # 1. Manual pause must never auto-resume
        g_pause = goal.create_goal(con, "w3", "暂停测试", budget_cap=5, closeout_reserve=1)
        g_pause = goal.confirm_authorization(con, g_pause["id"], expected_version=g_pause["authVersion"], auth_scope=SCOPE)
        goal.pause_goal(con, g_pause["id"])
        rec = goal.reconcile_on_restart(con, g_pause["id"])
        assert rec["action"] == "keep" and rec["status"] == "paused"

        # 2. Running goal with unknown receipt becomes blocked and resume CANNOT clear it
        g_unk = goal.create_goal(con, "w4", "未知回执测试", budget_cap=5, closeout_reserve=1)
        g_unk = goal.confirm_authorization(con, g_unk["id"], expected_version=g_unk["authVersion"], auth_scope=SCOPE)
        goal.record_budget_charge(con, g_unk["id"], 3, receipt_id="c1")
        rec_unk = goal.reconcile_on_restart(con, g_unk["id"], unknown_receipts=1, budget_spent=0)
        assert rec_unk["action"] == "blocked" and rec_unk["status"] == "blocked"
        assert goal.get_goal(con, g_unk["id"])["budgetSpent"] == 3  # monotonic charge
        assert goal.get_goal(con, g_unk["id"])["unknownReceipts"] == 1
        with pytest.raises(goal.GoalConflict):
            goal.resume_goal(con, g_unk["id"])  # even with default has_unknown_receipt=False!

        # Explicit server-only resolution allows resuming afterwards
        goal.resolve_unknown_receipts(con, g_unk["id"], count=1, basis="已核对服务端回执")
        resumed = goal.resume_goal(con, g_unk["id"])
        assert resumed["status"] == "running" and resumed["unknownReceipts"] == 0

        # 3. Stop discloses in-flight count and prevents next round
        g_stop = goal.create_goal(con, "w5", "停止测试", budget_cap=5, closeout_reserve=1)
        g_stop = goal.confirm_authorization(con, g_stop["id"], expected_version=g_stop["authVersion"], auth_scope=SCOPE)
        stopped = goal.stop_goal(con, g_stop["id"], in_flight=2)
        assert stopped["status"] == "stopped"
        assert stopped["inFlightOnStop"] == 2
        assert goal.evaluate_decision(con, g_stop["id"], "dispatch", {}, auth_version=g_stop["authVersion"])["approved"] is False


def test_root_workspace_isolation(tmp_path):
    root_a = tmp_path / "root_a"
    root_b = tmp_path / "root_b"
    root_a.mkdir()
    root_b.mkdir()
    with closing(tasks.connect(CFG["db"])) as con:
        goal.init(con)
        ga = goal.create_goal(con, "same_ws", "A项目目标", root=root_a)
        gb = goal.create_goal(con, "same_ws", "B项目目标", root=root_b)
        assert goal.current_goal(con, "same_ws", root=root_a)["id"] == ga["id"]
        assert goal.current_goal(con, "same_ws", root=root_b)["id"] == gb["id"]
        assert goal.get_goal(con, gb["id"], root=root_a) is None
        assert len(goal.list_goals(con, "same_ws", root=root_a)["goals"]) == 1
        goal.clear_binding(con, "same_ws", root=root_a, goal_id=ga["id"], expected_version=ga["authVersion"])
        assert goal.current_goal(con, "same_ws", root=root_a) is None
        assert goal.current_goal(con, "same_ws", root=root_b)["id"] == gb["id"]


def test_http_rejects_untrusted_runtime_fields_and_enforces_idempotency(client):
    wid = _workspace(client)
    create_payload = {
        "workspaceId": wid,
        "objective": "HTTP安全边界测试",
        "requestId": "req-create-1",
    }
    c1 = client.post(GOALS, json=create_payload)
    c2 = client.post(GOALS, json=create_payload)
    assert c1.status_code == 201 and c2.status_code == 201
    assert c1.json()["id"] == c2.json()["id"]
    assert c2.json().get("idempotentReplay") is True

    # Reusing requestId with different payload returns 409
    conflict = client.post(GOALS, json={**create_payload, "objective": "被篡改目标"})
    assert conflict.status_code == 409

    gid = c1.json()["id"]
    # Versioned idempotent confirm
    confirm_payload = {
        "action": "confirm",
        "requestId": "req-confirm-1",
        "expectedAuthVersion": 1,
        "authScope": SCOPE, "expectedVersion": 1, "budgetCap": 8, "closeoutReserve": 2,
    }
    ok1 = client.post(f"{GOALS}/{gid}/commands", json=confirm_payload)
    ok2 = client.post(f"{GOALS}/{gid}/commands", json=confirm_payload)
    assert ok1.status_code == 200 and ok2.status_code == 200
    assert ok2.json().get("idempotentReplay") is True
    assert client.post(
        f"{GOALS}/{gid}/commands",
        json={**confirm_payload, "expectedAuthVersion": 2},
    ).status_code == 409

    # HTTP-supplied owner/charges/receipts/completion/progress are rejected with 403
    for bad in (
        {"action": "resume", "unknownReceipts": 0},
        {"action": "resume", "ownerAlive": False},
        {"action": "stop", "inFlight": 0},
        {"action": "reconcile", "budgetSpent": 0},
        {"action": "complete", "status": "achieved", "evidenceRefs": ["fake"], "basis": "done"},
        {"action": "progress", "kind": "new_evidence", "summary": "fake"},
    ):
        resp = client.post(f"{GOALS}/{gid}/commands", json=bad)
        assert resp.status_code == 403, f"Expected 403 for {bad}, got {resp.status_code}: {resp.text}"

    # Revoke reflects in live fields of idempotent replay
    client.post(f"{GOALS}/{gid}/commands", json={"action": "revoke", "reason": "user_revoked", "requestId": "revoke", "expectedAuthVersion": 2, "expectedVersion": 2})
    replayed_after_revoke = client.post(f"{GOALS}/{gid}/commands", json=confirm_payload).json()
    assert replayed_after_revoke["authorizationActive"] is False

    assert misaka.serve.goal_service.changed.await_count == 2
    with closing(research_store.connect(client.app.state.root / "workspaces.db")) as con:
        assert goal.get_goal(con, gid)["authVersion"] == 3
        goal.reconcile_on_restart(con, gid, unknown_receipts=1)
    retry = {"requestId": "resume", "expectedAuthVersion": 3, "expectedVersion": 3}
    assert client.post(f"{GOALS}/{gid}/commands", json={**retry, "action": "resume"}).status_code == 409
    assert client.post(f"{GOALS}/{gid}/commands", json={**retry, "action": "confirm", "authScope": SCOPE}).status_code == 409
