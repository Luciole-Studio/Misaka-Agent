"""Tests for bundled misaka/extensions/goal, CLI local goal sync, and simplified /research."""
from __future__ import annotations

import pathlib
import re
from types import SimpleNamespace

import pytest

from misaka.cli import goal_local
from misaka.core import goal as goal_core
from misaka.core.research.wiring import research as research_wiring
from misaka.extensions import builtin_names
from misaka.extensions import goal as goal_ext


class _FakeApi:
    def __init__(self):
        self.events = {}
        self.tools = {}
        self.commands = {}

    def on(self, name, handler):
        self.events[name] = handler

    def registerTool(self, definition):
        self.tools[definition.name] = definition

    def registerCommand(self, name, spec):
        self.commands[name] = spec


def test_goal_extension_metadata_and_discovery():
    assert goal_ext.EXTENSION_NAME == "goal"
    assert goal_ext.BUILTIN is True
    assert goal_ext.ROLES == {"last_order"}
    assert goal_ext.SESSION_KINDS == {"foreground", "dm"}
    assert "goal" in builtin_names()


def test_core_never_imports_misaka_extensions():
    root = pathlib.Path(__file__).resolve().parents[1] / "misaka" / "core"
    hits = [
        str(p)
        for p in root.rglob("*.py")
        if re.search(r"(?:from|import)\s+misaka\.extensions", p.read_text(encoding="utf-8"))
    ]
    assert hits == []


@pytest.mark.asyncio
async def test_goal_extension_tools_no_goal_and_active_goal_without_mutating_grant(tmp_path):
    api = _FakeApi()
    register = goal_ext.activate(SimpleNamespace(workspace=str(tmp_path)))
    register(api)
    assert set(api.tools) == {"get_goal", "propose_goal_update"}
    assert "goal" in api.commands

    notices = []
    statuses = {}
    ctx = SimpleNamespace(
        cwd=str(tmp_path),
        ui=SimpleNamespace(
            notify=lambda msg, level="info": notices.append((level, msg)),
            setStatus=lambda key, val: statuses.__setitem__(key, val),
        ),
    )

    # No .misaka/goals.db yet: get_goal returns active=False cleanly.
    res_empty = await api.tools["get_goal"].execute("tc1", {}, None, None, ctx)
    assert res_empty["details"] == {"active": False}

    # Create a bound goal and verify get_goal + propose_goal_update safety.
    con = goal_local.connect(tmp_path)
    try:
        created = goal_local.create_and_confirm_local_goal(con, tmp_path, "整理清代方志灾异记录")
    finally:
        con.close()

    res_active = await api.tools["get_goal"].execute("tc2", {}, None, None, ctx)
    assert res_active["details"]["active"] is True
    assert res_active["details"]["id"] == created["id"]

    res_oob = await api.tools["get_goal"].execute("tc3", {"goal_id": "g_other"}, None, None, ctx)
    assert res_oob["details"]["error"] == "goal_out_of_scope"

    res_prop = await api.tools["propose_goal_update"].execute(
        "tc4",
        {"summary": "已完成前两卷核对", "proposedStatus": "achieved"},
        None,
        None,
        ctx,
    )
    assert res_prop["details"]["accepted"] is True
    assert res_prop["details"]["applied"] is False

    # Verify DB authorization/version/status were NOT mutated by propose_goal_update.
    con = goal_local.connect(tmp_path)
    try:
        reloaded = goal_core.get_goal(con, created["id"], root=tmp_path)
        assert reloaded["status"] == "running"
        assert reloaded["authVersion"] == created["authVersion"]
        assert reloaded["version"] == created["version"]
    finally:
        con.close()

    # session_start syncs footer status
    await api.events["session_start"]({}, ctx)
    assert "整理清代方志灾异记录" in (statuses.get("goal") or "")


def test_local_goal_sync_updates_budget_and_completion_status(tmp_path):
    con = goal_local.connect(tmp_path)
    try:
        created = goal_local.create_and_confirm_local_goal(con, tmp_path, "梳理民国报刊史料")
        assert created["budgetSpent"] == 0

        mid = goal_local.sync_goal_from_research(
            con,
            created["id"],
            "r_sync_1",
            root=tmp_path,
            calls_delta=2,
            next_step="正在核对申报影印本",
        )
        assert mid["budgetSpent"] == 2
        assert mid["nextStep"] == "正在核对申报影印本"
        assert mid["status"] == "running"

        done = goal_local.sync_goal_from_research(
            con,
            created["id"],
            "r_sync_1",
            root=tmp_path,
            finished_result={"reason": "completed", "final": {"path": str(tmp_path / "final.md")}},
        )
        assert done["status"] == "achieved"
        assert done["endReason"] == "completed"
        assert "final.md" in done["nextStep"]
    finally:
        con.close()


def test_parse_command_bare_vs_config_flag():
    bare = research_wiring.parse_command("")
    assert bare["action"] == "activate"
    assert bare["explicit"] is False
    assert "config" not in bare

    cfg = research_wiring.parse_command("--config")
    assert cfg["action"] == "activate"
    assert cfg["config"] is True
    assert cfg["explicit"] is False

    deep = research_wiring.parse_command("--mode deep 明清江南市镇")
    assert deep["action"] == "activate"
    assert "config" not in deep
    assert deep["explicit"] is True
    assert deep["question"] == "明清江南市镇"


def test_local_goal_sync_does_not_mark_stopped_partial_as_achieved(tmp_path):
    con = goal_local.connect(tmp_path)
    try:
        created = goal_local.create_and_confirm_local_goal(con, tmp_path, "核对地方志")
        stopped = goal_local.sync_goal_from_research(
            con,
            created["id"],
            "r_partial_1",
            root=tmp_path,
            finished_result={"reason": "stopped", "final": {"path": str(tmp_path / "partial.md")}},
        )
        assert stopped["status"] == "stopped"
        assert stopped["endReason"] == "user_stopped"
    finally:
        con.close()


@pytest.mark.asyncio
async def test_goal_extension_slash_dispatches_via_submit_core_command(tmp_path):
    api = _FakeApi()
    goal_ext.activate(SimpleNamespace(workspace=str(tmp_path)))(api)
    calls = []
    notices = []
    statuses = {}

    async def fake_submit(name, payload):
        calls.append((name, payload))
        if payload["action"] == "goal_is_active":
            return {"active": False}
        if payload["action"] == "goal_start":
            return {"run_id": "r_ext_01"}
        if payload["action"] == "goal_stop":
            return {"stopped": True, "run_id": payload["run_id"]}
        return {}

    ctx = SimpleNamespace(
        cwd=str(tmp_path),
        isIdle=lambda: True,
        submitCoreCommand=fake_submit,
        ui=SimpleNamespace(
            notify=lambda msg, level="info": notices.append((level, msg)),
            setStatus=lambda key, val: statuses.__setitem__(key, val),
        ),
    )
    await api.commands["goal"]["handler"]("梳理清代地方志", ctx)
    assert any(name == "research" and p["action"] == "goal_start" for name, p in calls)
    assert "r_ext_01" in notices[-1][1]
    assert "梳理清代地方志" in (statuses.get("goal") or "")

    await api.commands["goal"]["handler"]("stop", ctx)
    assert any(name == "research" and p["action"] == "goal_stop" and p["run_id"] == "r_ext_01" for name, p in calls)
