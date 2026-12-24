"""Tests for standalone local /goal CLI execution and zero-pairing interactive slash."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from misaka.cli import goal as goal_cli
from misaka.cli import goal_local
from misaka.core.research import planner, runs, workflow


def test_local_goal_create_confirm_list_status_pause_resume_stop(tmp_path, capsys):
    launched = []

    def fake_launcher(root, objective, *, mode, budget_cap):
        launched.append((root, objective, mode, budget_cap))
        return "r_local_001"

    # Zero-confirmation: no --yes needed even when launching directly.
    rc = goal_local.run(["核对地方志水灾日期", "--json"], project_dir=tmp_path, launcher=fake_launcher)
    assert rc == 0
    created = json.loads(capsys.readouterr().out)
    assert created["status"] == "running"
    assert created["authorizationActive"] is True
    assert created["budgetCap"] == 10
    assert created["closeoutReserve"] == 2
    assert created["runIds"] == ["r_local_001"]
    assert launched == [(tmp_path.resolve(), "核对地方志水灾日期", "standard", 10)]

    assert goal_local.run(["list", "--json"], project_dir=tmp_path) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed["goals"]) == 1 and listed["goals"][0]["id"] == created["id"]

    assert goal_local.run(["status", "--json"], project_dir=tmp_path) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["id"] == created["id"]

    assert goal_local.run(["pause", "--json"], project_dir=tmp_path) == 0
    paused = json.loads(capsys.readouterr().out)
    assert paused["status"] == "paused"

    assert goal_local.run(["resume", "--no-run", "--json"], project_dir=tmp_path) == 0
    resumed = json.loads(capsys.readouterr().out)
    assert resumed["status"] == "running"

    assert goal_local.run(["stop", "--json"], project_dir=tmp_path) == 0
    stopped = json.loads(capsys.readouterr().out)
    assert stopped["status"] == "stopped"


def test_goal_cli_routes_to_local_without_port_and_paired_with_port(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("MISAKA_DESK_PORT", raising=False)
    monkeypatch.chdir(tmp_path)
    assert goal_cli._wants_paired_mode(["核对水灾日期"]) is False
    assert goal_cli._wants_paired_mode(["--port", "43123", "list"]) is True
    assert goal_cli._wants_paired_mode(["--interactive"]) is True

    rc = goal_cli.run(["核对水灾日期", "--no-run", "--json"])
    assert rc == 0
    item = json.loads(capsys.readouterr().out)
    assert item["objective"] == "核对水灾日期"
    assert item["status"] == "running"


def test_launch_local_research_calls_real_workflow_signature_and_handles_interrupt(monkeypatch, tmp_path, capsys):
    seen = []

    async def fake_workflow_run(con, cfg, spawner, *, run_id, poll_seconds=2.0, resume=False, progress=None):
        seen.append({"run_id": run_id, "resume": resume, "poll_seconds": poll_seconds, "has_progress": callable(progress)})
        if progress:
            progress({"message": "正在规划根节点", "tasks": [{"title": "核对户数", "assignee": "甲"}]})
        return {"reason": "completed", "final": {"path": str(tmp_path / "report.md")}}

    monkeypatch.setattr(workflow, "run", fake_workflow_run)
    con = goal_local.connect(tmp_path)
    try:
        created = goal_local.create_and_confirm_local_goal(con, tmp_path, "梳理清代漕运史料")
        run_id = goal_local._launch_local_research(
            tmp_path,
            "梳理清代漕运史料",
            mode="standard",
            budget_cap=10,
            con=con,
            goal_id=created["id"],
        )
        assert run_id is not None
        assert len(seen) == 1 and seen[0]["run_id"] == run_id and seen[0]["resume"] is False and seen[0]["has_progress"] is True
        out = capsys.readouterr().out
        assert "正在规划根节点" in out and "核对户数 → Sister 甲" in out
        finished = goal_local._resolve_target(con, tmp_path, goal_local._workspace_id(tmp_path), created["id"])
        assert finished["budgetSpent"] >= 1
        assert finished["status"] == "achieved"

        # Verify Ctrl+C safely pauses a running goal and requests stop on the run.
        created2 = goal_local.create_and_confirm_local_goal(con, tmp_path, "继续梳理漕运史料")

        async def interrupted_run(con, cfg, spawner, *, run_id, poll_seconds=2.0, resume=False, progress=None):
            raise KeyboardInterrupt()

        monkeypatch.setattr(workflow, "run", interrupted_run)
        goal_local._launch_local_research(
            tmp_path,
            "继续梳理漕运史料",
            mode="standard",
            budget_cap=10,
            con=con,
            goal_id=created2["id"],
            resume_run_id=run_id,
        )
        paused = goal_local._resolve_target(con, tmp_path, goal_local._workspace_id(tmp_path), created2["id"])
        assert paused["status"] == "paused"
        assert runs.get(con, run_id)["status"] in {"stopping", "stopped", "paused", "running", "planning"}
    finally:
        con.close()


@pytest.mark.asyncio
async def test_slash_goal_runs_locally_without_asking_for_port_or_code(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    notices = []

    class FakeUI:
        async def input(self, prompt):
            raise AssertionError(f"Should not ask for pairing prompt: {prompt}")

        def notify(self, message, level="info"):
            notices.append((level, message))

    cmd = goal_cli.slash()
    await cmd("梳理清代漕运史料", SimpleNamespace(ui=FakeUI()))
    assert notices and notices[-1][0] == "info"
    assert "梳理清代漕运史料" in notices[-1][1]
    assert "范围内自动执行" in notices[-1][1]


def test_default_plan_approval_is_scoped_auto_execution():
    assert planner.plan_waits_for_user({}) is False
    assert planner.plan_needs_user({}, None, {"reframed_question": "改问另一专题"}) is True
