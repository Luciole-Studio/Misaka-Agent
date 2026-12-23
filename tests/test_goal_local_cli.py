"""Tests for standalone local /goal CLI execution (no desktop port or pairing code)."""
from __future__ import annotations

import json

from misaka.cli import goal as goal_cli
from misaka.cli import goal_local


def test_local_goal_create_confirm_list_pause_resume_stop(tmp_path, capsys):
    launched = []

    def fake_launcher(root, objective, *, mode, budget_cap):
        launched.append((root, objective, mode, budget_cap))
        return "r_local_001"

    rc = goal_local.run(["核对地方志水灾日期", "--yes", "--json"], project_dir=tmp_path, launcher=fake_launcher)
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

    assert goal_local.run(["pause", "--json"], project_dir=tmp_path) == 0
    paused = json.loads(capsys.readouterr().out)
    assert paused["status"] == "paused"

    assert goal_local.run(["resume", "--json"], project_dir=tmp_path) == 0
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

    rc = goal_cli.run(["核对水灾日期", "--yes", "--no-run", "--json"])
    assert rc == 0
    item = json.loads(capsys.readouterr().out)
    assert item["objective"] == "核对水灾日期"
    assert item["status"] == "running"
