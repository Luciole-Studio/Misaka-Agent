"""Counterexample tests for unified Research ownership verification and safe takeover."""

from __future__ import annotations

import json
import socket
import time
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from misaka.config import home
from misaka.core import session_catalog, session_control
from misaka.core.platform import cards, processes, repo, tasks
from misaka.core.research import planner, recovery, runs, workflow


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setattr(repo, "enabled", lambda *a: False)
    monkeypatch.setattr(tasks, "task_state_dir", lambda tid: str(tmp_path / "state" / tid))
    with closing(tasks.connect(str(tmp_path / "board.db"))) as con:
        runs.init(con)
        yield con


def _write_session_file(path, session_id):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "session", "version": 3, "id": session_id, "cwd": str(path.parent)}) + "\n", encoding="utf-8")


async def test_headless_resume_refuses_a_live_legacy_root_before_claiming_driver(board, tmp_path, monkeypatch):
    path = tmp_path / "root.jsonl"
    _write_session_file(path, "root")
    run = runs.create(board, workspace=str(tmp_path), question="Original conversation is already open")
    rid, root = run["id"], runs.root(board, run["id"])
    runs.set_node(board, root["id"], session_file=str(path))
    runs.set_state(board, rid, root_session=str(path), status="stopped")
    record = {"id": "root", "path": str(path), "instance": "legacy", "control": "pipe", "state": "idle",
              "pid": 5000, "identity": "legacy-process"}
    monkeypatch.setattr(session_catalog, "owner_record", lambda *args, **kwargs: record)
    monkeypatch.setattr(session_control, "request", AsyncMock(side_effect=ValueError("Unknown session operation: probe")))
    monkeypatch.setattr(processes, "observe_liveness", lambda *args: SimpleNamespace(reason="alive"))
    monkeypatch.setattr(runs, "acquire_driver", lambda *args, **kwargs: pytest.fail("driver changed before checking root"))

    with pytest.raises(RuntimeError, match="original Last Order") as refused:
        await workflow.run(board, {}, None, run_id=rid, resume=True)
    assert rid in str(refused.value) and str(path) in str(refused.value)
    assert runs.get(board, rid)["status"] == "stopped"


@pytest.mark.parametrize("refusal", [
    "claim refused: runner key mismatch: row holds 'new', this process holds 'old'",
    "claim refused: this process was started without a runner key",
    "claim refused: runner identity mismatch: different process",
    "episode claim refused: runner key mismatch: prefix is unrelated",
])
async def test_only_historical_stale_claim_diagnostics_leave_original_approval_visible(board, tmp_path, refusal):
    run = runs.create(board, workspace=str(tmp_path), question="Original approval")
    rid, root = run["id"], runs.root(board, run["id"])
    path = tmp_path / "root.jsonl"
    _write_session_file(path, "root")
    runs.record_action(board, run, root, "plan", {"status": "ready"}, session_file=str(path), tool_call_id="plan")
    runs.set_node(board, root["id"], session_file=str(path), status="awaiting_approval")
    runs.set_state(board, rid, root_session=str(path), status="stopped")
    board.execute("UPDATE research_execution SET last_error=? WHERE id=?", (refusal, root["id"]))

    found = await recovery.inspect_recoverable_runs(board, workspace=str(tmp_path))
    expected = [root["id"]] if refusal.startswith(("claim refused: runner key mismatch:",
                                                    "claim refused: this process was started without a runner key")) else []
    assert found[0]["awaiting_approval_nodes"] == expected
    assert runs.node(board, root["id"])["last_error"] == refusal


@pytest.mark.parametrize("endpoint", ["absent", "live", "unverified"])
async def test_pidless_child_reservation_requires_a_dead_driver_and_an_absent_endpoint(
    board, tmp_path, monkeypatch, endpoint,
):
    run = runs.create(board, workspace=str(tmp_path), question="Driver exited during spawn")
    rid, root = run["id"], runs.root(board, run["id"])
    child = runs.create_node(board, rid, question="Child", parents=[root["id"]])
    path = tmp_path / "child.jsonl"
    _write_session_file(path, "child")
    runs.set_node(board, child["id"], session_file=str(path))
    lock = f"driver:{socket.gethostname()}:5001:old"
    assert runs.acquire_driver(board, rid, lock)
    key = runs.prepare_runner(board, "research_execution", child["id"])
    monkeypatch.setattr(runs, "_lease_holder_is_dead", lambda holder: holder == lock)
    record = {"id": "child", "path": str(path), "instance": "child", "control": "pipe", "state": "idle",
              "pid": 5000, "identity": "child-process"}
    monkeypatch.setattr(session_catalog, "owner_record", lambda *args, **kwargs: {} if endpoint == "absent" else record)
    probe = AsyncMock(return_value={"id": "child", "instance": "child", "accepting": True,
                                    "workflow": {"run_id": rid, "node": child["id"]}})
    if endpoint == "unverified":
        probe.side_effect = TimeoutError()
    monkeypatch.setattr(session_control, "request", probe)
    monkeypatch.setattr(processes, "observe_liveness", lambda *args: SimpleNamespace(reason="alive"))

    checked = await recovery.verify_takeover(board, rid)
    assert checked.ok is (endpoint == "absent")
    assert checked.state == {"absent": "recoverable", "live": "live", "unverified": "unverified"}[endpoint]
    assert runs.node(board, child["id"])["runner_key"] == key
    if checked.ok:
        assert checked.verified_stale_lock == lock
        assert runs.claim_runner(board, "research_execution", child["id"], key)
        assert not runs.acquire_driver(board, rid, "new-driver", expected_lock=checked.expected_lock,
                                       expected_root_session=checked.expected_root_session,
                                       expected_claims=checked.expected_claims, verified_stale_lock=lock)


async def test_a_delayed_crash_watch_does_not_mark_the_replacement_runner_failed(board, tmp_path):
    run = runs.create(board, workspace=str(tmp_path), question="Two consecutive reservations")
    root = runs.root(board, run["id"])
    nid = root["id"]
    old_key = runs.prepare_runner(board, "research_execution", nid)
    runs.set_node(board, nid, status="planning")
    events = []

    async def progress(event):
        events.append(event["stage"])
        if event["stage"] == "node":
            runs.release_runner(board, "research_execution", nid, old_key)
            runs.prepare_runner(board, "research_execution", nid)
            runs.set_node(board, nid, status="awaiting_approval")

    await workflow._wait_level(board, {}, SimpleNamespace(alive=lambda handle: False), run,
                               {nid: object()}, poll_seconds=0, progress=progress)

    current = runs.node(board, nid)
    assert current["runner_key"] not in (None, old_key)
    assert current["status"] == "awaiting_approval" and current["last_error"] is None
    assert "node_failed" not in events


async def test_a_stale_window_does_not_overwrite_the_successors_session_pointer(board, tmp_path, monkeypatch):
    from misaka.core import wiring
    from misaka.core.platform import session as platform_session
    from misaka.core.research import window

    created = runs.create(board, workspace=str(tmp_path), question="Original root")
    rid, root = created["id"], runs.root(board, created["id"])
    branch = runs.create_node(board, rid, question="Child", parents=[root["id"]])
    nid = branch["id"]
    assert runs.acquire_driver(board, rid, "driver")
    key = runs.prepare_runner(board, "research_execution", nid)
    run, branch = runs.get(board, rid), runs.node(board, nid)
    new_file = str(tmp_path / "current.jsonl")
    runtime = object()
    close = AsyncMock()
    dispose = AsyncMock()

    def stale_window(*args, **kwargs):
        runs.release_runner(board, "research_execution", nid, key)
        runs.prepare_runner(board, "research_execution", nid)
        runs.set_node(board, nid, session_file=new_file)
        return SimpleNamespace(session_file=str(tmp_path / "old.jsonl"), close=close)

    monkeypatch.setattr(wiring, "role_session_setup", lambda *a, **k: ([], object(), {}))
    monkeypatch.setattr(platform_session, "open_session", AsyncMock(return_value=(runtime, object(), None)))
    monkeypatch.setattr(platform_session, "dispose", dispose)
    monkeypatch.setattr(window, "WindowLO", stale_window)

    with pytest.raises(ValueError, match="superseded owner"):
        async with window.node_session(board, {"roles_root": str(tmp_path), "db": "fixture"}, run, branch):
            pytest.fail("a stale owner must never take control")
    assert runs.node(board, nid)["session_file"] == new_file
    close.assert_awaited_once()
    dispose.assert_awaited_once_with(runtime)


async def test_expired_lease_with_live_driver_refuses_takeover_without_killing_or_clearing(board, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    root_session = tmp_path / "root.jsonl"
    _write_session_file(root_session, "sess-root")
    run = runs.create(board, workspace=str(ws), question="Live driver test")
    root = runs.root(board, run["id"])
    old_lock = f"driver:{socket.gethostname()}:424242:abcdef"
    board.execute(
        "UPDATE graphs SET lease_token=?, lease_expires=? WHERE id=?",
        (old_lock, int(time.time()) - 120, run["id"]),
    )
    board.execute("UPDATE research_runs SET root_session=? WHERE id=?", (str(root_session), run["id"]))
    board.execute(
        "UPDATE research_execution SET runner_key=?, runner_pid=?, runner_identity=? WHERE id=?",
        ("secret-key", 424242, "live-id", root["id"]),
    )
    board.commit()

    terminated = []
    monkeypatch.setattr(runs, "_lease_holder_is_dead", lambda lock: False)
    monkeypatch.setattr(
        processes,
        "observe_liveness",
        lambda pid, identity: SimpleNamespace(alive=True, reason="alive", exit_kind=None, reuse_times=None),
    )
    monkeypatch.setattr(processes, "terminate", lambda pid: terminated.append(pid))
    monkeypatch.setattr(session_catalog, "owner_record", lambda path, strict=False: {})

    with pytest.raises(RuntimeError, match="still running or unverified"):
        await workflow.run(board, {}, None, run_id=run["id"], resume=True)

    assert terminated == []
    assert runs.get(board, run["id"])["driver_lock"] == old_lock
    assert runs.node(board, root["id"])["runner_key"] == "secret-key"


async def test_live_worker_node_blocks_takeover_even_when_driver_lease_is_gone(board, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    run = runs.create(board, workspace=str(ws), question="Live child worker")
    root = runs.root(board, run["id"])
    child = runs.create_node(board, run["id"], question="Child", parents=[root["id"]])
    board.execute(
        "UPDATE research_execution SET runner_key=?, runner_pid=?, runner_identity=? WHERE id=?",
        ("child-key", 515151, "child-id", child["id"]),
    )
    board.commit()

    terminated = []
    monkeypatch.setattr(
        processes,
        "observe_liveness",
        lambda pid, identity: SimpleNamespace(alive=True, reason="alive", exit_kind=None, reuse_times=None),
    )
    monkeypatch.setattr(processes, "terminate", lambda pid: terminated.append(pid))

    with pytest.raises(RuntimeError, match="still running in PID 515151"):
        await workflow.run(board, {}, None, run_id=run["id"], resume=True)

    assert terminated == []
    assert runs.node(board, child["id"])["runner_key"] == "child-key"


@pytest.mark.parametrize(
    ("status", "workflow_state", "control", "expected"),
    [
        ("running", "owned", "sock-child", "live"),
        ("closed", {}, "sock-child", "recoverable"),
        ("parked", None, "sock-child", "recoverable"),
        ("failed", {}, "sock-child", "live"),
        ("closed", "foreign", "sock-child", "unverified"),
        ("closed", {}, [], "unverified"),
        ("running", {}, None, "unverified"),
    ],
)
async def test_child_endpoint_must_be_verified_before_takeover(
    board, tmp_path, monkeypatch, status, workflow_state, control, expected
):
    ws = tmp_path / "ws"
    ws.mkdir()
    child_session = tmp_path / "child.jsonl"
    _write_session_file(child_session, "sess-child")
    run = runs.create(board, workspace=str(ws), question="Live child endpoint")
    root = runs.root(board, run["id"])
    child = runs.create_node(board, run["id"], question="Child", parents=[root["id"]])
    runs.set_node(board, child["id"], status=status, session_file=str(child_session))

    monkeypatch.setattr(
        session_catalog,
        "owner_record",
        lambda path, strict=False: {
            "id": "sess-child",
            "path": str(child_session),
            "pid": 616161,
            "identity": "child-win-id",
            "instance": "inst-child",
            "control": control,
            "state": "idle",
        },
    )
    monkeypatch.setattr(
        processes,
        "observe_liveness",
        lambda pid, identity: SimpleNamespace(alive=True, reason="alive", exit_kind=None, reuse_times=None),
    )
    if workflow_state == "owned":
        workflow_state = {"run_id": run["id"], "node": child["id"]}
    if workflow_state == "foreign":
        workflow_state = {"run_id": "r_other", "node": "b_other"}
    monkeypatch.setattr(
        session_control,
        "request",
        AsyncMock(return_value={
            "id": "sess-child", "instance": "inst-child", "accepting": True, "workflow": workflow_state,
        }),
    )

    check = await recovery.verify_takeover(board, run["id"])
    assert check.state == expected
    assert check.ok is (expected == "recoverable")


def test_acquire_driver_cas_rejects_when_claims_or_lock_change_after_verify(board, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    run = runs.create(board, workspace=str(ws), question="CAS guard")
    root = runs.root(board, run["id"])

    # Simulate another process claiming a runner after verify_takeover snapshotted empty claims.
    board.execute("UPDATE research_execution SET runner_key=? WHERE id=?", ("raced-key", root["id"]))
    board.commit()

    acquired = runs.acquire_driver(
        board,
        run["id"],
        "driver:host:1:new",
        expected_lock=None,
        expected_root_session=run["root_session"],
        expected_claims=(),
    )
    assert acquired is False
    assert runs.node(board, root["id"])["runner_key"] == "raced-key"


async def test_reopened_last_order_preserves_previous_owner_for_pid_reuse_recovery(board, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(ws)
    sessions_root = home.home() / "state" / "sessions"
    root_session = sessions_root / "last_order" / "root.jsonl"
    _write_session_file(root_session, "sess-reopened")
    monkeypatch.setattr(session_catalog.sessions, "sessions_root", lambda: str(sessions_root))

    # First owner (old crashed driver) writes catalog record.
    first = session_catalog.CatalogPart(SimpleNamespace(role="last_order", kind="foreground", task_id=None, workspace=str(ws), receive_messages=False))
    first.pid = 77777
    first.identity = "old-identity"
    first.instance = "old-instance"
    first.control = SimpleNamespace(path="old-control.sock", paused=False)
    mgr = SimpleNamespace(
        getSessionId=lambda: "sess-reopened",
        getSessionFile=lambda: str(root_session),
        isPersisted=lambda: True,
        flushed=True,
        getCwd=lambda: str(ws),
    )
    first._publish(SimpleNamespace(sessionManager=mgr), "idle")

    # Second owner (reopened Last Order) overwrites the record — must preserve previous_owner.
    second = session_catalog.CatalogPart(SimpleNamespace(role="last_order", kind="foreground", task_id=None, workspace=str(ws), receive_messages=False))
    second.pid = 88888
    second.identity = "new-identity"
    second.instance = "new-instance"
    second.control = SimpleNamespace(path="new-control.sock", paused=False)
    second._publish(SimpleNamespace(sessionManager=mgr), "idle")
    second._publish(SimpleNamespace(sessionManager=mgr), "working")  # subsequent update keeps previous_owner

    stored = session_catalog.owner_record(str(root_session), strict=True)
    assert stored["pid"] == 88888
    assert stored["previous_owner"]["pid"] == 77777
    assert stored["previous_owner"]["identity"] == "old-identity"
    assert home.folded(stored["previous_owner"]["path"]) == home.folded(root_session)
    raw = json.loads(next((sessions_root / ".catalog").glob("*.json")).read_text(encoding="utf-8"))
    assert raw["previous_owner"]["path"] == "state/sessions/last_order/root.jsonl"

    # Now verify takeover succeeds when PID 77777 is reused by a newer OS process and old control socket is absent.
    run = runs.create(board, workspace=str(ws), question="Reopened PID reuse")
    old_lock = f"driver:{socket.gethostname()}:77777:deadbeef"
    old_start = 1_700_000_000.0
    expired_at = int(old_start + 60)
    new_start = old_start + 500.0
    board.execute("UPDATE graphs SET lease_token=?, lease_expires=? WHERE id=?", (old_lock, expired_at, run["id"]))
    board.execute("UPDATE research_runs SET root_session=?, origin_session=? WHERE id=?", (str(root_session), "sess-reopened", run["id"]))
    board.commit()

    monkeypatch.setattr(runs, "_lease_holder_is_dead", lambda lock: False)
    monkeypatch.setattr(
        processes,
        "observe_liveness",
        lambda pid, identity: SimpleNamespace(
            alive=False,
            reason="pid reused",
            exit_kind="reused",
            reuse_times=(old_start, new_start),
        ),
    )
    monkeypatch.setattr(session_catalog, "control_endpoint_state", lambda path: "absent")

    check = await recovery.verify_takeover(board, run["id"])
    assert check.ok is True
    assert check.state == "recoverable"
    assert check.verified_stale_lock == old_lock


async def test_legacy_planning_node_without_plan_approval_setting_requires_explicit_approval_on_resume(board, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    run = runs.create(board, workspace=str(ws), question="Legacy stopped run without plan_approval")
    assert "plan_approval" not in runs.limits(run)
    node = runs.root(board, run["id"])
    plan = {
        "status": "ready",
        "plan_markdown": "Saved legacy plan",
        "red_team": {},
        "tasks": [{"local_id": "t1", "title": "T1", "assignee": "10032", "dependencies": []}],
    }
    runs.record_action(board, run, node, "plan", plan, session_file="legacy.jsonl", tool_call_id="legacy-plan")
    # Older version left status='planning' after stop/crash.
    runs.set_node(board, node["id"], status="planning")

    wait = AsyncMock(return_value="stopped")
    submit = AsyncMock(side_effect=AssertionError("legacy saved plan must not auto-submit"))
    monkeypatch.setattr(workflow, "_await_approval", wait)
    monkeypatch.setattr(workflow, "_submit_tasks", submit)
    monkeypatch.setattr(planner, "publish_project_brief", lambda *a, **k: None)

    # Legacy status='planning' without plan_approval in limits still awaits explicit approval when approval is enabled.
    result = await workflow._expand_owned(
        board,
        {"research_plan_approval": True},
        None,
        None,
        runs.get(board, run["id"]),
        runs.node(board, node["id"]),
        context=None,
        tool_call_id="resumed",
        poll_seconds=0,
        progress=None,
    )
    assert result == "stopped"
    wait.assert_awaited_once()
    submit.assert_not_awaited()

    # And an awaiting_approval node NEVER auto-approves even if global research_plan_approval is later set False.
    wait.reset_mock()
    runs.set_node(board, node["id"], status="awaiting_approval")
    result2 = await workflow._expand_owned(
        board,
        {"research_plan_approval": False},
        None,
        None,
        runs.get(board, run["id"]),
        runs.node(board, node["id"]),
        context=None,
        tool_call_id="resumed-2",
        poll_seconds=0,
        progress=None,
    )
    assert result2 == "stopped"
    wait.assert_awaited_once()
    submit.assert_not_awaited()


async def test_inspect_recoverable_runs_reports_awaiting_nodes_without_mutating_state(board, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    run = runs.create(board, workspace=str(ws), question="Four nodes waiting")
    root = runs.root(board, run["id"])
    plan = {"status": "ready", "plan_markdown": "Plan", "red_team": {}, "tasks": []}
    runs.record_action(board, run, root, "plan", plan, session_file="root.jsonl", tool_call_id="p1")
    runs.set_node(board, root["id"], status="awaiting_approval", session_file="root.jsonl")

    found = await recovery.inspect_recoverable_runs(board, workspace=str(ws))
    assert len(found) == 1
    assert found[0]["run_id"] == run["id"]
    assert found[0]["state"] == "recoverable"
    assert found[0]["awaiting_approval_nodes"] == [root["id"]]
    assert runs.get(board, run["id"])["driver_lock"] is None


async def test_inspect_recoverable_runs_includes_legacy_planning_node_without_plan_approval(board, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    run = runs.create(board, workspace=str(ws), question="Legacy planning run")
    root = runs.root(board, run["id"])
    plan = {"status": "ready", "plan_markdown": "Legacy saved plan", "red_team": {}, "tasks": []}
    runs.record_action(board, run, root, "plan", plan, session_file="legacy.jsonl", tool_call_id="p-legacy")
    runs.set_node(board, root["id"], status="planning", session_file="legacy.jsonl")

    found = await recovery.inspect_recoverable_runs(board, workspace=str(ws))
    assert len(found) == 1
    assert found[0]["run_id"] == run["id"]
    assert found[0]["awaiting_approval_nodes"] == [root["id"]]


@pytest.mark.parametrize("approval", [None, True, False])
async def test_resume_recovers_four_saved_plans_and_preserves_explicit_approval(
    board, tmp_path, monkeypatch, approval
):
    monkeypatch.setitem(recovery.CFG, "db", str(tmp_path / "board.db"))
    limits = {} if approval is None else {"plan_approval": approval}
    run = runs.create(board, workspace=str(tmp_path), question="Saved plans", limits=limits)
    root = runs.root(board, run["id"])
    nodes = [root, *(runs.create_node(board, run["id"], question=f"Child {i}", parents=[root["id"]]) for i in range(3))]
    expected = "planning" if approval is False else "awaiting_approval"
    root_path = tmp_path / "root.jsonl"
    for i, node in enumerate(nodes):
        path = root_path if i == 0 else tmp_path / f"child-{i}.jsonl"
        _write_session_file(path, f"saved-{i}")
        plan = {"status": "ready", "plan_markdown": f"Plan {i}", "red_team": {}, "tasks": []}
        runs.record_action(board, run, node, "plan", plan, session_file=str(path), tool_call_id=f"p{i}")
        runs.set_node(board, node["id"], status="planning", session_file=str(path))
    runs.set_state(board, run["id"], status="stopped", root_session=str(root_path))
    before = [runs.current_plan(board, run["id"], node["id"]) for node in nodes]

    notice = await recovery.for_session_file(root_path)
    assert (notice is not None and "waiting for approval" in notice) is (approval is not False)
    resumed = runs.resume(board, run["id"])

    assert [runs.node(board, node["id"])["status"] for node in nodes] == [expected] * 4
    assert [runs.current_plan(board, run["id"], node["id"]) for node in nodes] == before
    assert resumed["limits_json"] == run["limits_json"]
    if approval is not False:
        wait = AsyncMock(return_value="stopped")
        submit = AsyncMock(side_effect=AssertionError("resume must not approve a saved plan"))
        monkeypatch.setattr(workflow, "_await_approval", wait)
        monkeypatch.setattr(workflow, "_submit_tasks", submit)
        monkeypatch.setattr(planner, "publish_project_brief", lambda *a, **k: None)
        for node in nodes:
            await workflow._expand_owned(
                board, {"research_plan_approval": False}, None, None, resumed, runs.node(board, node["id"]),
                context=None, tool_call_id="resume", poll_seconds=0, progress=None,
            )
        assert wait.await_count == 4
        submit.assert_not_awaited()


@pytest.mark.parametrize("card_round", [1, 2])
async def test_resume_checks_submissions_for_the_saved_plans_own_round(board, tmp_path, card_round):
    run = runs.create(board, workspace=str(tmp_path), question="Saved second-round plan", limits={"plan_approval": True})
    rid = run["id"]
    node = runs.root(board, rid)
    plan = {"status": "ready", "plan_markdown": "Plan", "red_team": {}, "tasks": []}
    runs.record_action(board, run, node, runs.plan_key(2), plan, session_file="node.jsonl", tool_call_id="p2")
    card = cards.create(board, run["workspace"], "Existing card", "Sources", "Sister")
    local_id = "sources" if card_round == 1 else "r2/sources"
    runs.link_task(board, rid, card, kind="research", node=node, local_id=local_id, round=card_round)
    runs.set_node(board, node["id"], status="planning", session_file="node.jsonl")
    runs.set_state(board, rid, status="stopped")

    candidates = await recovery.inspect_recoverable_runs(board, workspace=str(tmp_path))
    assert candidates[0]["awaiting_approval_nodes"] == ([node["id"]] if card_round == 1 else [])
    runs.resume(board, rid)
    assert runs.node(board, node["id"])["status"] == ("awaiting_approval" if card_round == 1 else "planning")


async def test_child_window_endpoint_mismatch_fails_closed_as_unverified(board, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    child_session = tmp_path / "child_mismatch.jsonl"
    _write_session_file(child_session, "sess-child-m")
    run = runs.create(board, workspace=str(ws), question="Mismatch child endpoint")
    root = runs.root(board, run["id"])
    child = runs.create_node(board, run["id"], question="Child", parents=[root["id"]])
    runs.set_node(board, child["id"], session_file=str(child_session))

    monkeypatch.setattr(
        session_catalog,
        "owner_record",
        lambda path, strict=False: {
            "id": "sess-child-m",
            "path": str(child_session),
            "pid": 626262,
            "identity": "child-win-id",
            "instance": "inst-expected",
            "control": "sock-child",
            "state": "idle",
        },
    )
    monkeypatch.setattr(
        processes,
        "observe_liveness",
        lambda pid, identity: SimpleNamespace(alive=True, reason="alive", exit_kind=None, reuse_times=None),
    )
    # Endpoint responds with a DIFFERENT instance -> must fail closed as "unverified", not "absent".
    monkeypatch.setattr(
        session_control,
        "request",
        AsyncMock(return_value={"id": "sess-child-m", "instance": "inst-OTHER", "accepting": True}),
    )

    check = await recovery.verify_takeover(board, run["id"])
    assert check.ok is False
    assert check.state == "unverified"
    assert "unverified" in (check.message or "")
