"""Offline end-to-end tests for /goal with authScope.engine='native'."""
from __future__ import annotations

import time
import json
import uuid
from contextlib import closing
from pathlib import Path

import pytest
from starlette.exceptions import HTTPException
from starlette.testclient import TestClient

from misaka.config import CFG
from misaka.core import goal
from misaka.core.platform import tasks
from misaka.core.research import runs
from misaka.core.research.scope import MARKER
from misaka.serve import desk_runner, desk_store, recovery, research, research_store
from misaka.serve.app import ServeConfig, create_app

GOALS = "/api/v1/goals"
API = "/api/v1/workspaces"


def _post(client: TestClient, path: str = GOALS, *, code: tuple[int, ...] = (200, 201), **payload):
    data = {"requestId": uuid.uuid4().hex, **payload}
    res = client.post(path, json=data)
    assert res.status_code in code, res.text
    return res.json()


def _control(client: TestClient, g: dict, action: str, *, code: tuple[int, ...] = (200,), **kwargs):
    return _post(
        client,
        f"{GOALS}/{g['id']}/commands",
        code=code,
        action=action,
        expectedVersion=g["version"],
        expectedAuthVersion=g["authVersion"],
        **kwargs,
    )


def _wait_until(fn, timeout: float = 10.0, message: str = "condition timed out"):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        last = fn()
        if last:
            return last
        time.sleep(0.05)
    pytest.fail(f"{message}: last={last!r}")


def _native_scope(root: Path, wid: str, sid: str, **overrides) -> dict:
    _, src = desk_store.material(root, wid, sid)
    base = {
        "engine": "native",
        "materials": [{"sourceId": sid, "sourceVersion": src.digest, "ranges": [{"first": 1, "last": 3}]}],
        "tools": ["read"],
        "models": ["local/test"],
        "model": "local/test",
        "members": ["甲", "乙"],
        "memberModels": {"甲": "local/test", "乙": "local/test"},
        "mode": "standard",
        "allowSupplement": True,
    }
    base.update(overrides)
    return base


def _mark_native_report(rid: str, *, body: str, verified_quality: bool = True):
    import hashlib
    with closing(research_store.connect(CFG["db"])) as con:
        run = runs.get(con, rid)
        folder = Path(run["workspace"]) / "final"
        folder.mkdir(parents=True, exist_ok=True)
        report_path = folder / "report.md"
        data = body.encode("utf-8")
        report_path.write_bytes(data)
        aid = "a_" + uuid.uuid4().hex[:8]
        now = int(time.time())
        root_branch = runs.root(con, rid)
        with tasks.write_txn(con):
            con.execute(
                "INSERT INTO research_artifacts(id, run_id, branch_id, task_id, kind, title, path, sha256, metadata_json, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (aid, rid, None, None, "final", "报告", str(report_path.resolve()),
                 hashlib.sha256(data).hexdigest(), json.dumps({"quality": "verified" if verified_quality else "limited"}), now),
            )
            runs.set_state(con, rid, status="done", phase="done", final_artifact=aid)
            con.execute(
                "UPDATE research_execution SET status=? WHERE id=?",
                ("complete" if verified_quality else "blocked", root_branch["id"]),
            )


@pytest.fixture
def goal_native_env(tmp_path, monkeypatch):
    models = {"model": "local/test", "sisterModels": {"甲": "local/test", "乙": "local/test"}}
    launched = []
    scoped_calls = []
    recoverable_state = {"value": False, "calls": 0}

    async def fake_executable_models(wid, expected=None):
        if expected is not None and expected != models:
            raise HTTPException(409, "研究模型或协作者已变化")
        return {"model": models["model"], "sisterModels": dict(models["sisterModels"])}

    async def fake_launch(self, row, run, *, resume=False, text="", request_id=None):
        launched.append({
            "row": dict(row),
            "run": dict(run),
            "resume": resume,
            "text": text,
            "request_id": request_id,
        })

    async def fake_recoverable(con, run):
        assert not con.in_transaction, "recovery.recoverable must be called outside SQLite transactions"
        recoverable_state["calls"] += 1
        return recoverable_state["value"]

    async def forbid_scoped(*args, **kwargs):
        scoped_calls.append((args, kwargs))
        raise AssertionError("desk_runner.execute must never be called for native goals")

    monkeypatch.setattr(research, "executable_models", fake_executable_models)
    monkeypatch.setattr(research.Research, "launch", fake_launch)
    monkeypatch.setattr(recovery, "recoverable", fake_recoverable)
    monkeypatch.setattr(desk_runner, "execute", forbid_scoped)

    app = create_app(ServeConfig(port=8743, root=tmp_path / "service"))
    with TestClient(app, base_url=app.state.origin, headers={"Origin": app.state.origin}) as client:
        token = client.post("/api/pair", json={"code": app.state.auth.issue_code(desktop=True)}).json()["token"]
        client.headers["Authorization"] = "Bearer " + token
        wid = client.post(API, json={"name": "原生目标"}).json()["id"]
        desk_path = f"{API}/{wid}/desk"
        state = client.get(desk_path).json()
        res = client.post(desk_path, json={"requestId": uuid.uuid4().hex, "revision": state["revision"], "action": "sample"})
        assert res.status_code == 200, res.text
        sid = res.json()["sampleId"]
        yield client, app.state.root, wid, sid, models, launched, scoped_calls, recoverable_state


def test_scope_validation_and_default_unchanged(goal_native_env):
    client, root, wid, sid, _, _, _, _ = goal_native_env
    _, src = desk_store.material(root, wid, sid)
    mats = [{"sourceId": sid, "sourceVersion": src.digest, "ranges": [{"first": 1, "last": 3}]}]

    # Default scope without engine still validates unchanged.
    goal.validate_scope({
        "materials": mats,
        "tools": ["read"],
        "models": ["local/test"],
        "mode": "standard",
        "allowSupplement": False,
    })

    # Unknown engine rejected.
    with pytest.raises(ValueError):
        goal.validate_scope({
            "engine": "other",
            "materials": mats,
            "tools": ["read"],
            "models": ["local/test"],
            "members": ["甲"],
            "mode": "standard",
            "allowSupplement": True,
        })

    # Native requires members, allowSupplement=True, and >=2 members for deep.
    for bad in (
        {"engine": "native", "materials": mats, "tools": ["read"], "models": ["local/test"], "mode": "standard", "allowSupplement": True},
        {"engine": "native", "materials": mats, "tools": ["read"], "models": ["local/test"], "members": ["甲"], "mode": "standard", "allowSupplement": False},
        {"engine": "native", "materials": mats, "tools": ["read"], "models": ["local/test"], "members": ["甲"], "mode": "deep", "allowSupplement": True},
    ):
        with pytest.raises(ValueError):
            goal.validate_scope(bad)

    # Engine cannot be swapped in evaluate_decision.
    g = _post(client, workspaceId=wid, objective="核对名册")
    scope = _native_scope(root, wid, sid)
    db = client.app.state.goals_con
    goal.confirm_authorization(db, g["id"], root=root, expected_version=g["authVersion"], auth_scope=scope, budget_cap=5, closeout_reserve=1)
    live = goal.get_goal(db, g["id"], root=root)
    denied = goal.evaluate_decision(
        db, g["id"], "dispatch",
        {**scope, "engine": None, "cost": 1},
        root=root, workspace_id=wid, auth_version=live["authVersion"],
    )
    assert not denied["approved"] and denied["reason"] == "scope_denied:engine"


def test_native_goal_member_mismatch_and_budget_reserve_block_dispatch(goal_native_env):
    client, root, wid, sid, models, launched, scoped_calls, _ = goal_native_env

    # Mismatched member scope must block before launching native research.
    g1 = _post(client, workspaceId=wid, objective="哪些人没有登记？")
    bad_scope = _native_scope(root, wid, sid, members=["甲"], memberModels={"甲": "local/test"})
    _control(client, g1, "confirm", authScope=bad_scope, budgetCap=5, closeoutReserve=1)
    blocked = _wait_until(lambda: (cur := client.get(f"{GOALS}/{g1['id']}").json()) and cur["status"] == "blocked" and cur)
    assert blocked["status"] == "blocked"
    assert launched == []
    assert scoped_calls == []

    # Insufficient budget after closeout reserve must block before launching.
    g2 = _post(client, workspaceId=wid, objective="哪些人没有登记？")
    ok_scope = _native_scope(root, wid, sid)
    rejected = _control(client, g2, "confirm", authScope=ok_scope, budgetCap=1, closeoutReserve=1, code=(409,))
    assert "收尾预留" in rejected["error"]
    assert launched == []
    assert scoped_calls == []


def test_native_goal_waits_without_duplicate_dispatch_and_tracks_ledger(goal_native_env):
    client, root, wid, sid, models, launched, scoped_calls, _ = goal_native_env

    g = _post(client, workspaceId=wid, objective="哪些人没有登记？")
    scope = _native_scope(root, wid, sid)
    _control(client, g, "confirm", authScope=scope, budgetCap=6, closeoutReserve=1)

    # Wait until native run is launched once and goal is waiting on awaiting_approval.
    launched_info = _wait_until(lambda: len(launched) == 1 and launched[0], message="expected single native launch")
    rid = launched_info["run"]["id"]

    with closing(research_store.connect(CFG["db"])) as con:
        root_branch = runs.root(con, rid)
        with tasks.write_txn(con):
            con.execute("UPDATE research_execution SET status='awaiting_approval' WHERE id=?", (root_branch["id"],))
            con.execute(
                "INSERT INTO desktop_research_calls VALUES (?,?,?,?,?,?,?)",
                (rid, 1, "task_1", "local/test", 1, "id1", "confirmed"),
            )
            con.execute(
                "INSERT INTO desktop_research_calls VALUES (?,?,?,?,?,?,?)",
                (rid, 2, "task_2", "local/test", 1, "id1", "confirmed"),
            )

    def _saw_waiting_and_ledger():
        cur = client.get(f"{GOALS}/{g['id']}").json()
        if cur["budgetSpent"] == 2 and cur["nextStep"] == "请在研究图中审核计划":
            return cur
        return None

    waiting = _wait_until(_saw_waiting_and_ledger, message="goal should track ledger and wait on approval")
    assert waiting["status"] == "running"
    assert waiting["taskIds"] == ["task_1", "task_2"]
    assert waiting["evidenceVersions"] == []
    assert len(launched) == 1
    assert scoped_calls == []

    # Complete native run with a valid cited report -> verifies manuscript and completes.
    _mark_native_report(rid, body="名册记载在册一百户 [1:2]。", verified_quality=False)
    done = _wait_until(
        lambda: (cur := client.get(f"{GOALS}/{g['id']}").json()) and cur["status"] != "running" and cur,
        message="goal should close after native delivery",
    )
    assert done["status"] == "bounded_closeout"
    assert f"{rid}:v1" in done["evidenceVersions"]
    assert done["budgetSpent"] == 2
    assert len(launched) == 1
    assert scoped_calls == []


def test_native_goal_pause_resume_revoke(goal_native_env, monkeypatch):
    client, root, wid, sid, models, launched, scoped_calls, _ = goal_native_env

    g = _post(client, workspaceId=wid, objective="核对赈粮范围")
    scope = _native_scope(root, wid, sid)
    _control(client, g, "confirm", authScope=scope, budgetCap=6, closeoutReserve=1)
    launched_info = _wait_until(lambda: len(launched) == 1 and launched[0])
    rid = launched_info["run"]["id"]

    # Pause requests stop on native run.
    cur = client.get(f"{GOALS}/{g['id']}").json()
    paused = _control(client, cur, "pause")
    assert paused["status"] == "paused"
    with closing(research_store.connect(CFG["db"])) as con:
        native = runs.get(con, rid)
        assert native["stop_requested"] == 1
        assert native["status"] == "stopping"

    # Resume while still stopping must fail with 409.
    res = _control(client, paused, "resume", code=(409,))
    assert res.get("error") or res.get("detail")

    # Mark native run cleanly stopped -> resume succeeds via recovery.control_run.
    called_control = []

    async def fake_control_run(cmd):
        called_control.append(cmd.action)
        # Model the worker acquiring the stopped run before publishing the launch.
        with closing(research_store.connect(CFG["db"])) as con:
            con.execute("UPDATE research_runs SET status='active',phase='active',stop_requested=0 WHERE id=?", (rid,))
        await cmd.launch(resume=True, text="")
        return {"requestId": cmd.request_id, "status": "accepted"}

    monkeypatch.setattr(recovery, "control_run", fake_control_run)
    with closing(research_store.connect(CFG["db"])) as con:
        runs.set_state(con, rid, status="stopped", phase="stopped")

    resumed = _control(client, paused, "resume")
    assert resumed["status"] == "running"
    _wait_until(lambda: len(launched) == 2 and launched[1]["resume"] is True, message="expected native resume")
    assert called_control == ["resume"]

    # Revoke withdraws sources.md and revokes native run + goal authorization.
    folder = Path(launched[0]["run"]["workspace"])
    assert (folder / MARKER).is_file()
    cur = client.get(f"{GOALS}/{g['id']}").json()
    assert cur["status"] == "running" and len(launched) == 2
    with closing(research_store.connect(CFG["db"])) as con:
        con.execute("INSERT INTO desktop_research_calls VALUES (?,?,?,?,?,?,?)",
                    (rid, 1, "task_before_withdrawal", "local/test", 1, "id", "confirmed"))
    revoked = _control(client, cur, "revoke")
    assert client.get(f"{GOALS}/{g['id']}").json()["budgetSpent"] == 1
    assert not revoked["authorizationActive"]
    assert "撤销" in (folder / "sources.md").read_text(encoding="utf-8")
    desk_run = client.get(f"{API}/{wid}/desk").json()["runs"][0]
    assert desk_run["status"] == "revoked"
    assert scoped_calls == []


def test_native_goal_requires_verification_for_required_answers(goal_native_env):
    client, root, wid, sid, models, launched, scoped_calls, _ = goal_native_env

    g = _post(
        client,
        workspaceId=wid,
        objective="哪些人没有登记？",
        acceptance=["限定范围"],
        requiredAnswers=["人数"],
    )
    scope = _native_scope(root, wid, sid)
    _control(client, g, "confirm", authScope=scope, budgetCap=6, closeoutReserve=1)
    launched_info = _wait_until(lambda: len(launched) == 1 and launched[0])
    rid = launched_info["run"]["id"]

    _mark_native_report(rid, body="名册记载在册一百户 [1:2]。", verified_quality=True)
    waiting = _wait_until(
        lambda: (cur := client.get(f"{GOALS}/{g['id']}").json()) and cur["status"] == "waiting_decision" and cur,
        message="goal should wait for author verification",
    )
    assert waiting["blocker"] == "awaiting_verification"
    assert waiting["evidenceVersions"] == []
    assert scoped_calls == []

    from tests.serve.test_desk import Desk
    desk = Desk(client, wid)
    version = desk.run["versions"][0]
    assert version["pending"]
    desk.do("revise", runId=rid, version=1, body=version["body"], checks=[
        dict(paragraphId=version["paragraphs"][0]["id"], page=2, quote="在册一百户",
             relation="support", reason="第二页原文明确限定为在册户。")
    ])
    assert desk.run["status"] == "done", desk.run["pending"]
    first = _control(client, waiting, "verify", item="限定范围", runId=rid, edition=2, reason="仅指在册户。")
    assert first["pendingItems"] == ["人数"]
    done = _control(client, first, "verify", item="人数", runId=rid, edition=2, reason="登记一百户。")
    assert done["status"] == "achieved"
    assert f"{rid}:v2" in done["evidenceVersions"]
    assert scoped_calls == []


def test_native_unknown_receipt_blocks_replay_after_stop(goal_native_env):
    client, root, wid, sid, _, launched, _, _ = goal_native_env
    goal_row = _post(client, workspaceId=wid, objective="核对登记范围")
    scope = _native_scope(root, wid, sid)
    _control(client, goal_row, "confirm", authScope=scope, budgetCap=3, closeoutReserve=1)
    rid = _wait_until(lambda: launched and launched[0]["run"]["id"])
    with closing(research_store.connect(CFG["db"])) as con:
        with tasks.write_txn(con):
            con.execute("INSERT INTO desktop_research_calls VALUES (?,?,?,?,?,?,?)",
                        (rid, 1, "task_uncertain", "local/test", 1, "id", "unknown"))
            runs.set_state(con, rid, status="stopped", phase="stopped")
    url = f"{GOALS}/{goal_row['id']}"
    blocked = _wait_until(lambda: (cur := client.get(url).json()) and cur["status"] == "blocked" and cur)
    assert blocked["blocker"] == "uncertain_in_flight"
    assert blocked["unknownReceipts"] == blocked["budgetSpent"] == 1
    _control(client, blocked, "resume", code=(409,))
    _control(client, blocked, "confirm", code=(409,), authScope=scope, budgetCap=20)
    assert len(launched) == 1


def test_stale_active_native_worker_interrupts_without_sync_overwrite_and_resumes_same_id(goal_native_env, monkeypatch):
    client, root, wid, sid, _, launched, scoped_calls, recoverable_state = goal_native_env
    g = _post(client, workspaceId=wid, objective="核对滞留执行者")
    scope = _native_scope(root, wid, sid)
    _control(client, g, "confirm", authScope=scope, budgetCap=5, closeoutReserve=1)
    rid = _wait_until(lambda: launched and launched[0]["run"]["id"])

    # While owner is still live (recoverable=False), goal keeps waiting without interrupting.
    with closing(research_store.connect(CFG["db"])) as con:
        with tasks.write_txn(con):
            runs.set_state(con, rid, status="active", phase="running")
    _wait_until(lambda: recoverable_state["calls"] >= 1, message="should verify owner liveness")
    assert client.get(f"{GOALS}/{g['id']}").json()["status"] == "running"

    # Once owner exit is confirmed (recoverable=True), mark interrupted and block for manual resume.
    recoverable_state["value"] = True
    blocked = _wait_until(
        lambda: (cur := client.get(f"{GOALS}/{g['id']}").json()) and cur["status"] == "blocked" and cur,
        message="stale active worker should block goal",
    )
    assert "退出" in (blocked["blocker"] or "")
    assert len(launched) == 1

    # Desk GET / sync must NOT overwrite interrupted back to running while native row is unchanged.
    desk_run = client.get(f"{API}/{wid}/desk").json()["runs"][0]
    assert desk_run["status"] == "interrupted"

    # Explicit /goal resume reuses the exact same run ID via native recovery.control_run.
    called_control = []

    async def fake_control_run(cmd):
        called_control.append((cmd.action, cmd.run["id"]))
        await cmd.launch(resume=True, text="")
        return {"requestId": cmd.request_id, "status": "accepted"}

    monkeypatch.setattr(recovery, "control_run", fake_control_run)
    recoverable_state["value"] = False
    resumed = _control(client, blocked, "resume")
    assert resumed["status"] == "running"
    _wait_until(
        lambda: len(launched) == 2 and launched[1]["resume"] is True and launched[1]["run"]["id"] == rid,
        message="should resume same native run ID without duplicate launch",
    )
    assert called_control == [("resume", rid)]
    assert scoped_calls == []


def test_stale_active_native_worker_preserves_waiting_input_and_unknown_fence(goal_native_env):
    client, root, wid, sid, _, launched, _, recoverable_state = goal_native_env

    # waiting_input must be preserved even if recoverable would be True.
    g1 = _post(client, workspaceId=wid, objective="核对等待补充")
    scope = _native_scope(root, wid, sid)
    _control(client, g1, "confirm", authScope=scope, budgetCap=5, closeoutReserve=1)
    rid1 = _wait_until(lambda: launched and launched[0]["run"]["id"])
    with closing(research_store.connect(CFG["db"])) as con:
        with tasks.write_txn(con):
            runs.set_state(con, rid1, status="waiting_input", phase="clarify")
    recoverable_state["value"] = True
    waiting = _wait_until(
        lambda: (cur := client.get(f"{GOALS}/{g1['id']}").json()) and cur["nextStep"] == "请在研究图中补充说明" and cur,
        message="waiting_input should be preserved",
    )
    assert waiting["status"] == "running"
    assert len(launched) == 1

    # Pause g1 cleanly before starting g2.
    paused = _control(client, waiting, "pause")
    assert paused["status"] == "paused"
    resumed = _control(client, paused, "resume")
    assert resumed["status"] == "running"
    def reattached():
        with closing(research_store.connect(CFG["db"])) as board:
            row, run = research_store.lookup(board, root, rid1)
            assert run["status"] == "waiting_input"
            try:
                research_store.check_desk_grant(row, run["workspace"], dispatch=True)
            except HTTPException:
                return False
            return True
    _wait_until(reattached, message="clarification not reattached")
    assert len(launched) == 1
    _control(client, resumed, "pause")

    # Stale active run with a reserved/in-flight receipt must fence as uncertain_in_flight.
    recoverable_state["value"] = False
    g2 = _post(client, workspaceId=wid, objective="核对未决回执")
    _control(client, g2, "confirm", authScope=scope, budgetCap=5, closeoutReserve=1)
    rid2 = _wait_until(lambda: len(launched) == 2 and launched[1]["run"]["id"])
    with closing(research_store.connect(CFG["db"])) as con:
        with tasks.write_txn(con):
            runs.set_state(con, rid2, status="active", phase="running")
            con.execute(
                "INSERT INTO desktop_research_calls VALUES (?,?,?,?,?,?,?)",
                (rid2, 1, "task_inflight", "local/test", 1, "id_dead", "inFlight"),
            )
    recoverable_state["value"] = True
    blocked = _wait_until(
        lambda: (cur := client.get(f"{GOALS}/{g2['id']}").json()) and cur["status"] == "blocked" and cur,
        message="stale active run with in-flight receipt should block as uncertain_in_flight",
    )
    assert blocked["blocker"] == "uncertain_in_flight"
    _control(client, blocked, "resume", code=(409,))
    assert len(launched) == 2


def test_native_failed_with_known_receipts_permits_explicit_resume_same_id(goal_native_env, monkeypatch):
    client, root, wid, sid, _, launched, scoped_calls, recoverable_state = goal_native_env
    g = _post(client, workspaceId=wid, objective="核对失败恢复")
    scope = _native_scope(root, wid, sid)
    _control(client, g, "confirm", authScope=scope, budgetCap=5, closeoutReserve=1)
    rid = _wait_until(lambda: launched and launched[0]["run"]["id"])

    with closing(research_store.connect(CFG["db"])) as con:
        with tasks.write_txn(con):
            con.execute(
                "INSERT INTO desktop_research_calls VALUES (?,?,?,?,?,?,?)",
                (rid, 1, "task_ok", "local/test", 1, "id1", "confirmed"),
            )
            runs.set_state(con, rid, status="failed", phase="failed")

    blocked = _wait_until(
        lambda: (cur := client.get(f"{GOALS}/{g['id']}").json()) and cur["status"] == "blocked" and cur,
        message="failed native run should block goal for manual resume",
    )
    assert blocked["budgetSpent"] == 1
    assert blocked["unknownReceipts"] == 0

    called_control = []

    async def fake_control_run(cmd):
        called_control.append((cmd.action, cmd.run["id"]))
        await cmd.launch(resume=True, text="")
        return {"requestId": cmd.request_id, "status": "accepted"}

    monkeypatch.setattr(recovery, "control_run", fake_control_run)
    resumed = _control(client, blocked, "resume")
    assert resumed["status"] == "running"
    _wait_until(
        lambda: len(launched) == 2 and launched[1]["resume"] is True and launched[1]["run"]["id"] == rid,
        message="failed native run should resume same run ID without duplicate launch",
    )
    assert called_control == [("resume", rid)]
    assert scoped_calls == []
