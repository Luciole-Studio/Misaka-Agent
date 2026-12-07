"""Tests for windows_repair and research_recovery bundled extensions."""

from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from misaka import extensions
from misaka.ai.types import AssistantMessage, Usage, UsageCost
from misaka.ai.utils.diagnostics import recordProviderFailure, trackProviderRequest
from misaka.core.platform import repo, tasks
from misaka.core.research import recovery, runs
from misaka.extensions import research_recovery, windows_repair
from misaka.utils import windows_security


class _FakeHarness:
    def __init__(self):
        self.tools = {}
        self.hooks = {}
        self.sent_user_messages = []

    def registerTool(self, tool):
        self.tools[tool.name] = tool

    def on(self, event, fn):
        self.hooks[event] = fn

    def sendUserMessage(self, content, options=None):
        self.sent_user_messages.append((content, dict(options or {})))


def test_extensions_discover_and_command_registration(tmp_path):
    from misaka.config import home
    from misaka.core.wiring import SessionSpec

    cmds = extensions.commands()
    assert "doctor" in cmds
    lo_spec = SessionSpec(
        role="last_order",
        profile_dir=str(home.path("roles_root") / "last_order"),
        kind="foreground",
        workspace=str(tmp_path),
    )
    sister_spec = SessionSpec(
        role="sisters/Katie",
        profile_dir=str(home.path("profiles_root") / "Katie"),
        kind="foreground",
        workspace=str(tmp_path),
    )
    lo_names = {item["name"] for item in extensions.discover(lo_spec)}
    sister_names = {item["name"] for item in extensions.discover(sister_spec)}
    assert "windows_repair" in lo_names
    assert "research_recovery" in lo_names
    assert "windows_repair" not in sister_names
    assert "research_recovery" not in sister_names


def test_windows_repair_rejects_paths_outside_misaka_home(tmp_path, monkeypatch):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("MISAKA_HOME", str(home_dir))

    res = windows_repair.repair_profile_permissions(outside, allow_uac=False)
    assert res["ok"] is False
    assert res["method"] == "rejected"
    assert "restricted strictly to MISAKA home" in res["message"]


async def test_windows_repair_tool_requires_confirmation_and_supports_uac_fallback(tmp_path, monkeypatch):
    home_dir = tmp_path / "home"
    sisters_dir = home_dir / "profiles" / "sisters"
    (sisters_dir / "Katie").mkdir(parents=True)
    (sisters_dir / "Katie" / "DESCRIBE.md").write_text("# Katie", encoding="utf-8")
    monkeypatch.setenv("MISAKA_HOME", str(home_dir))

    harn = _FakeHarness()
    windows_repair.register(harn)
    tool = harn.tools["misaka_fix_profile_permissions"]

    # Refuses without user confirmation.
    refused = await tool.execute("c1", {"user_confirmed": False}, None, None, SimpleNamespace())
    assert "Refused" in refused["content"][0]["text"]

    # Bundled skill is exposed via resources_discover.
    discovered = await harn.hooks["resources_discover"]({}, SimpleNamespace())
    skill_md = Path(discovered["skillPaths"][0]) / "windows-permission-repair" / "SKILL.md"
    assert skill_md.is_file()

    # Verify icacls argument builder includes /L symlink guard and rejects invalid SIDs.
    args = windows_security.build_icacls_grant_args(sisters_dir / "Katie", "S-1-5-21-1000-1001", recursive=True)
    assert "/L" in args and "/T" in args
    assert windows_security.is_valid_windows_sid("S-1-5-21-1000-1001") is True
    assert windows_security.is_valid_windows_sid("not-a-sid") is False

    # Simulate direct ACL heal denied -> triggers UAC helper -> succeeds.
    uac_calls = []
    monkeypatch.setattr(windows_repair.sys, "platform", "win32")
    monkeypatch.setattr(windows_repair, "heal_windows_acl", lambda path, recursive=True: (False, "Access denied"))
    monkeypatch.setattr(windows_repair, "current_windows_user_sid", lambda: "S-1-5-21-1000-1001")
    monkeypatch.setattr(
        windows_repair,
        "_launch_uac_icacls",
        lambda path, sid: (uac_calls.append((str(path), sid)), (True, ""))[1],
    )
    ok_res = await tool.execute("c2", {"user_confirmed": True, "sister": "Katie"}, None, None, SimpleNamespace())
    assert ok_res["details"]["ok"] is True
    assert ok_res["details"]["method"] == "uac"
    assert uac_calls == [(str((sisters_dir / "Katie").resolve()), "S-1-5-21-1000-1001")]


def test_windows_repair_verify_accessible_detects_unreadable_child_directory(tmp_path, monkeypatch):
    import os

    root = tmp_path / "profiles" / "sisters"
    child = root / "Ms.Katie"
    child.mkdir(parents=True)
    (child / "DESCRIBE.md").write_text("# Ms.Katie", encoding="utf-8")
    assert windows_repair.verify_accessible(root)[0] is True

    real_scandir = os.scandir

    def blocked_child_scandir(path):
        if Path(path).resolve() == child.resolve():
            raise PermissionError("Access is denied")
        return real_scandir(path)

    monkeypatch.setattr(windows_repair.os, "scandir", blocked_child_scandir)
    ok, reason = windows_repair.verify_accessible(root)
    assert ok is False
    assert "Ms.Katie" in reason


async def test_research_recovery_extension_proactively_prompts_gates_on_confirmation_and_respects_live_guard(
    tmp_path, monkeypatch
):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(repo, "enabled", lambda *a: False)
    monkeypatch.setattr(tasks, "task_state_dir", lambda tid: str(tmp_path / "state" / tid))
    db_path = tmp_path / "board.db"
    monkeypatch.setitem(research_recovery.CFG, "db", str(db_path))

    with closing(tasks.connect(str(db_path))) as con:
        runs.init(con)
        # First create an older interrupted run with NO awaiting plan, then one WITH an awaiting plan.
        # Candidate #1 shown to the user and resolved by choice=1 MUST stay aligned!
        other_run = runs.create(con, workspace=str(ws), question="Background run without awaiting plan")
        other_root = runs.root(con, other_run["id"])
        runs.set_node(con, other_root["id"], status="running")

        run = runs.create(con, workspace=str(ws), question="Chengdu football fandom ethnography")
        root = runs.root(con, run["id"])
        plan = {"status": "ready", "plan_markdown": "Saved plan", "red_team": {}, "tasks": []}
        runs.record_action(con, run, root, "plan", plan, session_file="root.jsonl", tool_call_id="p1")
        runs.set_node(con, root["id"], status="awaiting_approval", session_file="root.jsonl")
        rid = run["id"]

    harn = _FakeHarness()
    research_recovery.register(harn)
    notified: list[tuple[str, str]] = []
    ctx = SimpleNamespace(
        cwd=str(ws),
        hasUI=True,
        ui=SimpleNamespace(notify=lambda msg, level="info": notified.append((level, msg))),
        sessionManager=SimpleNamespace(getSessionId=lambda: "s1", getSessionFile=lambda: None),
    )

    # session_start shows a friendly Chinese banner without leaking raw .jsonl paths.
    await harn.hooks["session_start"]({}, ctx)
    assert notified and "检测到中断的研究" in notified[0][1]
    assert ".jsonl" not in notified[0][1]

    sections: dict = {}
    await harn.hooks["before_agent_start"]({"systemPromptOptions": {"sections": sections}}, ctx)
    assert "research_recovery" in sections
    assert rid in sections["research_recovery"]
    assert "saved plans awaiting approval: 1" in sections["research_recovery"]
    # Choice #1 in the prompt must be the awaiting-approval run `rid`, NOT `other_run`.
    assert f"- #1: {rid}" in sections["research_recovery"]

    tool = harn.tools["misaka_research_resume_assistant"]

    # 1. Refuses without explicit user confirmation.
    res_unconfirmed = await tool.execute("t1", {"choice": 1, "user_confirmed": False}, None, None, ctx)
    assert "Refused" in res_unconfirmed["content"][0]["text"]

    # 2. Refuses if verify_takeover sees a live process.
    monkeypatch.setattr(
        recovery,
        "verify_takeover",
        AsyncMock(return_value=recovery.TakeoverCheck(False, "live", "Old driver still alive", "lock", None, ())),
    )
    res_live = await tool.execute("t2", {"choice": 1, "user_confirmed": True}, None, None, ctx)
    assert "Old driver still alive" in res_live["content"][0]["text"]

    # 3. Succeeds and hands off to native `/research resume <rid>` via harn.sendUserMessage (ResearchPart owner).
    monkeypatch.setattr(
        recovery,
        "verify_takeover",
        AsyncMock(return_value=recovery.TakeoverCheck(True, "recoverable", None, None, None, ())),
    )
    res_ok = await tool.execute("t3", {"choice": 1, "user_confirmed": True}, None, None, ctx)
    assert res_ok["details"]["resumed"] is True
    assert res_ok["details"]["run_id"] == rid
    assert "none were auto-approved" in res_ok["content"][0]["text"]
    assert harn.sent_user_messages == [
        (f"/research resume {rid}", {"deliverAs": "followUp", "expandPromptTemplates": True})
    ]

    # 4. Dismissed after resume -> before_agent_start no longer prompts again this session.
    sections2: dict = {}
    await harn.hooks["before_agent_start"]({"systemPromptOptions": {"sections": sections2}}, ctx)
    assert "research_recovery" not in sections2


async def test_explain_last_failure_tool_surfaces_sanitized_receipt():
    harn = _FakeHarness()
    research_recovery.register(harn)
    msg = AssistantMessage(
        content=[],
        api="openai-codex-responses",
        provider="openai-codex",
        model="gpt-5.4",
        usage=Usage(input=0, output=0, cacheRead=0, cacheWrite=0, totalTokens=0,
                    cost=UsageCost(input=0, output=0, cacheRead=0, cacheWrite=0, total=0)),
        stopReason="error",
        errorMessage="You have hit your ChatGPT usage limit.",
        timestamp=1,
    )
    with trackProviderRequest("openai-codex"):
        recordProviderFailure(msg, RuntimeError("429 quota"), stage="response_headers", status_code=429)
    tool = harn.tools["misaka_explain_last_failure"]
    res = await tool.execute("e1", {"provider": "openai-codex", "limit": 3}, None, None, SimpleNamespace())
    data = json.loads(res["content"][0]["text"])
    assert data[-1]["category"] == "auth_or_quota"
    assert data[-1]["status_code"] == 429
    assert data[-1]["active_concurrency"] >= 1
