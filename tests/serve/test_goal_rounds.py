"""Tests for native SQLite goal round fences and optional scoped goal extension."""
from __future__ import annotations

import sqlite3
import time

from misaka.core import goal, goal_extension, goal_rounds


def _make_con() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    goal.init(con)
    return con


def _seed_goal(
    con: sqlite3.Connection,
    gid: str = "g_test",
    *,
    root: str = "/ws",
    status: str = "running",
    version: int = 1,
    authorization_active: int = 1,
    budget_cap: int = 10,
    budget_spent: int = 0,
    closeout_reserve: int = 2,
    unknown_receipts: int = 0,
) -> None:
    now = int(time.time())
    con.execute(
        """INSERT INTO goal_runs(
               id, root, workspace_id, objective, status, version, auth_version,
               authorization_active, budget_cap, budget_spent, closeout_reserve,
               unknown_receipts, created_at, updated_at
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            gid,
            root,
            "w1",
            "verify objective",
            status,
            version,
            version,
            authorization_active,
            budget_cap,
            budget_spent,
            closeout_reserve,
            unknown_receipts,
            now,
            now,
        ),
    )
    con.commit()


def test_init_supports_outer_transaction():
    con = _make_con()
    _seed_goal(con)
    con.execute("BEGIN IMMEDIATE")
    goal_rounds.init(con)
    assert con.in_transaction
    con.rollback()

    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='goal_rounds'"
    ).fetchone()
    assert row is None


def test_reserve_admit_finish_lifecycle():
    con = _make_con()
    _seed_goal(con)
    goal_rounds.init(con)

    assert goal_rounds.active(con, "g_test") is None
    token = goal_rounds.reserve(con, "g_test", expected_version=1, owner_id="worker-a")
    assert isinstance(token, str) and token

    # At most one active round per goal.
    assert goal_rounds.reserve(con, "g_test", expected_version=1, owner_id="worker-b") is None
    act = goal_rounds.active(con, "g_test")
    assert act is not None
    assert act["token"] == token
    assert act["owner_id"] == "worker-a"
    assert act["phase"] == "reserved"

    # Wrong owner or wrong token cannot admit.
    assert goal_rounds.admit(con, token, owner_id="worker-b") is False
    assert goal_rounds.admit(con, "gr_missing", owner_id="worker-a") is False
    assert goal_rounds.admit(con, token, owner_id="worker-a") is True
    # Cannot admit twice.
    assert goal_rounds.admit(con, token, owner_id="worker-a") is False

    act = goal_rounds.active(con, "g_test")
    assert act is not None and act["phase"] == "admitted"

    # Wrong owner cannot finish.
    assert goal_rounds.finish(con, token, owner_id="worker-b") is False
    assert goal_rounds.finish(con, token, owner_id="worker-a") is True
    assert goal_rounds.active(con, "g_test") is None
    # Cannot finish twice.
    assert goal_rounds.finish(con, token, owner_id="worker-a") is False

    # A new round can be reserved after clean finish.
    token2 = goal_rounds.reserve(con, "g_test", expected_version=1, owner_id="worker-b")
    assert isinstance(token2, str) and token2 != token


def test_admit_fences_version_and_inactive_and_budget():
    con = _make_con()
    _seed_goal(con, budget_cap=10, budget_spent=7, closeout_reserve=2)
    goal_rounds.init(con)

    token = goal_rounds.reserve(con, "g_test", expected_version=1, owner_id="w1")
    assert token is not None
    # Version bump blocks admit.
    con.execute("UPDATE goal_runs SET version=2 WHERE id='g_test'")
    con.commit()
    assert goal_rounds.admit(con, token, owner_id="w1") is False
    assert goal_rounds.finish(con, token, owner_id="w1") is True

    # Inactive goal blocks reserve.
    con.execute("UPDATE goal_runs SET authorization_active=0 WHERE id='g_test'")
    con.commit()
    assert goal_rounds.reserve(con, "g_test", expected_version=2, owner_id="w1") is None

    # Exhausted budget incl reserve blocks reserve.
    con.execute("UPDATE goal_runs SET authorization_active=1, budget_spent=8 WHERE id='g_test'")
    con.commit()
    assert goal_rounds.reserve(con, "g_test", expected_version=2, owner_id="w1") is None


def test_unknown_finish_prevents_resend():
    con = _make_con()
    _seed_goal(con)
    goal_rounds.init(con)

    token = goal_rounds.reserve(con, "g_test", expected_version=1, owner_id="w1")
    assert token is not None
    assert goal_rounds.admit(con, token, owner_id="w1") is True
    assert goal_rounds.finish(con, token, owner_id="w1", unknown=True) is True

    act = goal_rounds.active(con, "g_test")
    assert act is not None and act["phase"] == "unknown"
    assert goal_rounds.reserve(con, "g_test", expected_version=1, owner_id="w2") is None

    row = con.execute("SELECT unknown_receipts FROM goal_runs WHERE id='g_test'").fetchone()
    assert row["unknown_receipts"] == 1
    assert goal_rounds.finish(con, token, owner_id="w1", unknown=False) is False


async def test_extension_scoped_tools_and_before_settle(tmp_path):
    from misaka.core.auth_storage import AuthStorage
    from misaka.core.event_bus import createEventBus
    from misaka.core.extensions.loader import (
        createExtensionRuntime,
        loadExtensionFromFactory,
    )
    from misaka.core.extensions.runner import ExtensionRunner
    from misaka.core.session_manager import SessionManager
    from tests.model_runtime_test_utils import createInMemoryModelRegistry

    con = _make_con()
    _seed_goal(con, gid="g_a", budget_spent=1)
    _seed_goal(con, gid="g_b")
    goal_rounds.init(con)
    token = goal_rounds.reserve(con, "g_a", expected_version=1, owner_id="w1")
    assert goal_rounds.admit(con, token, owner_id="w1")
    proposals, ready = [], []
    factory = goal_extension.create_goal_extension(
        con=con, goal_id="g_a", owner_id="w1", round_token=token,
        on_proposal=proposals.append, on_ready=lambda gid, v: ready.append((gid, v)))
    runtime = createExtensionRuntime()
    extension = await loadExtensionFromFactory(factory, str(tmp_path), createEventBus(), runtime)
    registry = await createInMemoryModelRegistry(AuthStorage.inMemory())
    runner = ExtensionRunner([extension], runtime, str(tmp_path), SessionManager.inMemory(), registry)
    get = runner.getToolDefinition("get_goal")
    propose = runner.getToolDefinition("propose_goal_update")
    assert len(runner.getAllRegisteredTools()) == 2
    result = (await get.execute("c1", {}, None, None, None))["details"]
    assert result["id"] == "g_a" and result["budgetSpent"] == 1
    assert "root" not in result and token not in str(result)
    other = await get.execute("c2", {"goal_id": "g_b"}, None, None, None)
    assert other["details"]["error"] == "goal_out_of_scope"
    result = await propose.execute("c3", {"summary": "done", "proposedStatus": "achieved"}, None, None, None)
    assert result["details"]["applied"] is False and len(proposals) == 1
    assert tuple(con.execute("SELECT status, version, authorization_active, budget_spent FROM goal_runs "
                             "WHERE id='g_a'").fetchone()) == ("running", 1, 1, 1)

    async def settle(tool=None, outcome="completed"):
        await runner.emit({"type": "agent_start"})
        if tool:
            await runner.emit({"type": "tool_execution_end", "toolName": tool, "isError": False})
        boundary = await runner.emitBoundary({"type": "agent_before_settle", "outcome": outcome},
                                            lambda entries: {"canContinue": False, "pendingMessages": []})
        assert not boundary["continue"]  # Only the service owns dispatch.

    await settle()
    await settle("read", "aborted")
    await settle("get_goal")
    con.execute("UPDATE goal_runs SET unknown_receipts=1")
    await settle("read")
    assert not ready
    con.execute("UPDATE goal_runs SET unknown_receipts=0")
    await settle("read")
    await settle("read")
    assert ready == [("g_a", 1)]
