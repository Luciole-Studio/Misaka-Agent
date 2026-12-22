"""`/research resume` typed in a window other than the run's Last Order conversation used to
adopt that window silently: root_session and the root node's session file were rebound to a
Last Order that remembered none of the run's turns, and the red team's deliberation source
moved with them (2026-09-23 23:27). The window path now refuses unless the session matches or
`--here` says the adoption is meant; the CLI path, which reopens the saved session, is
unchanged."""
import asyncio
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from misaka.ai.providers.faux import fauxAssistantMessage, fauxToolCall
from misaka.config import home
from misaka.core.network.wiring.capabilities import SisterCapabilitiesPart
from misaka.core.platform import repo, tasks
from misaka.core.research import recovery, runs, workflow
from misaka.core.research.wiring import research
from misaka.core.session_catalog import CatalogPart
from misaka.core.session_manager import SessionManager
from misaka.extensions import research_recovery
from misaka.utils.values import read_field
from tests.suite_harness import createHarness, createTestUiContext, getToolResult


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setattr(repo, "enabled", lambda *a: False)
    with closing(tasks.connect(str(tmp_path / "board.db"))) as con:
        runs.init(con)
        yield con


@pytest.fixture
async def chat(board, tmp_path, monkeypatch):
    state = SimpleNamespace(notices=[], driven=[], started=asyncio.Event())
    monkeypatch.setattr(research, "_con", lambda: board)
    monkeypatch.setattr(research, "_cfg", dict)
    monkeypatch.delenv("MISAKA_NET_PANE", raising=False)

    async def drive(con, cfg, spawner, **kwargs):
        state.driven.append(kwargs)
        if handoff := kwargs.get("handoff"):
            handoff.acknowledge()
        state.started.set()
        return {"reason": "stopped", "final": {"artifact": None, "path": None, "content": ""},
                "run": runs.summary(con, kwargs["run_id"])}

    monkeypatch.setattr(workflow, "run", drive)
    state.part = research.ResearchPart()
    state.part.attach(SimpleNamespace(moments=SimpleNamespace(
        send_message=lambda payload, options: None, send_user_message=lambda text: None)))
    state.ctx = SimpleNamespace(
        cwd=str(tmp_path), isIdle=lambda: True,
        sessionManager=SimpleNamespace(sessionId="fixture", sessionFile=str(tmp_path / "other-window.jsonl")),
        ui=SimpleNamespace(notify=lambda text, kind: state.notices.append((text, kind))))
    state.command = state.part.commands[0].handler
    run = runs.create(board, workspace=research._workspace(state.ctx), question="Fixture question")
    runs.set_state(board, run["id"], status="stopped", root_session=str(tmp_path / "root-window.jsonl"))
    state.run = run
    try:
        yield state
    finally:
        await state.part._cleanup({}, state.ctx)


def test_the_parser_reads_here_only_right_after_the_run_id():
    assert research.parse_command("resume r_1 --here") == {
        "action": "resume", "run_id": "r_1", "clarification": "", "here": True}
    assert research.parse_command("resume r_1 --here 1805 onwards") == {
        "action": "resume", "run_id": "r_1", "clarification": "1805 onwards", "here": True}
    assert research.parse_command("resume --here") == {
        "action": "resume", "run_id": None, "clarification": "", "here": True}
    assert research.parse_command("resume r_1 an answer that mentions --here") == {
        "action": "resume", "run_id": "r_1", "clarification": "an answer that mentions --here", "here": False}


async def test_a_foreign_window_is_refused_and_told_which_session_to_open(chat):
    await chat.command(f"resume {chat.run['id']}", chat.ctx)
    text, kind = chat.notices[-1]
    assert kind == "error" and "root-window.jsonl" in text and "--here" in text
    assert chat.driven == []


async def test_the_saved_window_and_an_explicit_here_both_resume(chat, tmp_path):
    chat.ctx.sessionManager.sessionFile = str(tmp_path / "root-window.jsonl")
    await chat.command(f"resume {chat.run['id']}", chat.ctx)
    assert chat.notices[-1][0].startswith("正在恢复研究")
    await asyncio.wait_for(chat.started.wait(), 3)
    assert chat.driven[-1]["run_id"] == chat.run["id"] and chat.driven[-1]["resume"] is True
    assert chat.notices[-1][0].startswith("已接管研究")

    chat.started.clear()
    chat.ctx.sessionManager.sessionFile = str(tmp_path / "other-window.jsonl")
    await chat.command(f"resume {chat.run['id']} --here", chat.ctx)
    await asyncio.wait_for(chat.started.wait(), 3)
    assert len(chat.driven) == 2 and chat.driven[-1]["clarification"] == ""


async def test_windows_case_difference_does_not_require_adopting_the_saved_window(chat, tmp_path, monkeypatch):
    monkeypatch.setattr(home, "FOLDS_CASE", True)
    chat.ctx.sessionManager.sessionFile = str(tmp_path / "ROOT-WINDOW.JSONL")
    await chat.command(f"resume {chat.run['id']}", chat.ctx)
    await asyncio.wait_for(chat.started.wait(), 3)
    assert chat.notices[-1][0].startswith("已接管研究")


async def test_closing_an_unconfirmed_resume_leaves_the_other_driver_running(chat, board, tmp_path, monkeypatch):
    rid = chat.run["id"]
    runs.set_state(board, rid, status="active")
    assert runs.acquire_driver(board, rid, "other-driver")
    waiting = asyncio.Event()

    async def drive(*args, **kwargs):
        waiting.set()
        await asyncio.Future()  # The request was still waiting for verification when the window closed.

    monkeypatch.setattr(workflow, "run", drive)
    chat.ctx.sessionManager.sessionFile = str(tmp_path / "root-window.jsonl")
    await asyncio.wait_for(chat.command(f"resume {rid}", chat.ctx), 3)
    await asyncio.wait_for(waiting.wait(), 3)
    await asyncio.wait_for(chat.part._cleanup({}, chat.ctx), 3)

    current = runs.get(board, rid)
    assert current["driver_lock"] == "other-driver"
    assert current["status"] == "active" and not current["stop_requested"]


async def test_native_resume_refuses_while_turn_is_busy(chat, tmp_path):
    chat.ctx.sessionManager.sessionFile = str(tmp_path / "root-window.jsonl")
    chat.ctx.isIdle = lambda: False
    await chat.command(f"resume {chat.run['id']}", chat.ctx)
    assert chat.notices[-1][1] == "error"
    assert chat.driven == []


async def test_failed_explicit_adoption_preserves_the_original_conversation_binding(board, tmp_path, monkeypatch):
    original = SessionManager.create(str(tmp_path), str(tmp_path / "original"))
    current = SessionManager.create(str(tmp_path), str(tmp_path / "current"))
    for manager in (original, current):
        manager.appendMessage({"role": "user", "content": "Recorded turn", "timestamp": 1})
    run = runs.create(board, workspace=str(tmp_path), question="Saved research", origin_session=original.getSessionId())
    rid = run["id"]
    root_path = original.getSessionFile()
    runs.set_state(board, rid, status="stopped", root_session=root_path)
    monkeypatch.setattr(workflow.budget, "exhausted", lambda *a, **k: True)
    monkeypatch.setattr(workflow, "settle_done_tasks", lambda *a, **k: None)
    monkeypatch.setattr(workflow, "_partial_result", lambda *a, **k: {"reason": "stopped"})
    acknowledge = Mock()

    current.attachWriter()
    try:
        await workflow.run(board, {}, None, run_id=rid, resume=True, origin_session=current.getSessionId(),
                           session=SimpleNamespace(sessionManager=current),
                           handoff=workflow.ResumeHandoff(root_path, acknowledge, adopt_here=True))
    finally:
        current.closeWriter()

    acknowledge.assert_not_called()
    saved = runs.get(board, rid)
    assert saved["root_session"] == root_path
    assert saved["origin_session"] == original.getSessionId()


@pytest.mark.parametrize("assistant_active", [True, False])
async def test_recovery_startup_keeps_orphan_check_and_uses_one_banner(chat, monkeypatch, assistant_active):
    rid = chat.run["id"]
    settle = Mock(return_value=[rid])
    hint = AsyncMock(return_value="Existing approval hint")
    monkeypatch.setattr(chat.part, "_settle_orphans", settle)
    monkeypatch.setattr(recovery, "for_run", hint)
    chat.part.session.extensionRunner = SimpleNamespace(getToolDefinition=lambda name: object() if assistant_active else None)

    await chat.part.session_start({}, chat.ctx)

    settle.assert_called_once_with(chat.ctx)
    assert chat.notices == ([] if assistant_active else [("Existing approval hint", "info")])


def test_recovery_assistant_does_not_register_in_workflow_or_node_windows(monkeypatch):
    from misaka.core.research.wiring import node

    monkeypatch.setattr(node, "node_identity", lambda: None)
    assert research_recovery.activate(SimpleNamespace(workflow_context=True)) is None
    assert research_recovery.activate(SimpleNamespace(node="b_saved")) is None
    monkeypatch.setattr(node, "node_identity", lambda: ("r_saved", "b_saved"))
    assert research_recovery.activate(SimpleNamespace()) is None


@pytest.mark.parametrize("idle", [True, False])
async def test_recovery_tool_does_not_claim_unacknowledged_resume(chat, tmp_path, monkeypatch, idle):
    monkeypatch.setitem(research_recovery.CFG, "db", str(tmp_path / "board.db"))
    rid = chat.run["id"]
    monkeypatch.setattr(recovery, "inspect_recoverable_runs", AsyncMock(return_value=[{
        "run_id": rid, "question": "Saved research", "awaiting_approval_nodes": ["b_saved"], "state": "recoverable",
    }]))
    chat.ctx.sessionManager.sessionFile = str(tmp_path / "root-window.jsonl")
    chat.ctx.isIdle = lambda: idle
    hooks, tools = {}, {}
    send = Mock(return_value=None)
    harn = SimpleNamespace(
        registerTool=lambda tool: tools.__setitem__(tool.name, tool),
        on=hooks.__setitem__,
        sendUserMessage=send,
    )
    research_recovery.register(harn)
    chat.ctx.submitCoreCommand = Mock(return_value=None)

    await hooks["session_start"]({}, chat.ctx)
    tool = tools["misaka_research_resume_assistant"]
    result = await tool.execute("t1", {"user_confirmed": True}, None, None, chat.ctx)
    assert result["details"]["resumed"] is False
    send.assert_not_called()
    if not idle:
        assert result["details"]["handoff_scheduled"] is True
        await hooks["agent_settled"]({"aborted": True}, chat.ctx)
        send.assert_not_called()
        chat.ctx.submitCoreCommand.assert_not_called()

    sections = {}
    await hooks["before_agent_start"]({"systemPromptOptions": {"sections": sections}}, chat.ctx)
    assert rid in sections["research_recovery"]


@pytest.mark.parametrize("outcome", ["committed", "budget", "lost_lease", "aborted", "late_abort"])
async def test_real_session_handoff_waits_for_settle_and_lease_commit(board, tmp_path, monkeypatch, outcome):
    monkeypatch.setattr(research, "_con", lambda: board)
    monkeypatch.setattr(research, "_cfg", lambda: {"research_plan_approval": False})
    monkeypatch.setitem(research_recovery.CFG, "db", str(tmp_path / "board.db"))
    monkeypatch.setattr(tasks, "task_state_dir", lambda tid: str(tmp_path / "state" / tid))
    monkeypatch.delenv("MISAKA_NET_PANE", raising=False)
    manager = SessionManager.create(str(tmp_path), str(tmp_path / "sessions"))
    manager.appendMessage({"role": "user", "content": "Original research", "timestamp": 1})
    manager.attachWriter()
    saved_path = manager.getSessionFile()
    run = runs.create(
        board, workspace=str(tmp_path), question="Original research", origin_session=manager.getSessionId(),
    )
    rid = run["id"]
    node = runs.root(board, rid)
    runs.record_action(
        board, run, node, "plan", {"status": "ready", "tasks": [], "plan_markdown": "Saved plan"},
        session_file=saved_path, tool_call_id="same-plan",
    )
    runs.set_node(board, node["id"], status="planning", session_file=saved_path)
    runs.set_state(board, rid, status="stopped", root_session=saved_path)
    # The budget refusal ends before the window binds; success ends before model work.
    monkeypatch.setattr(workflow.budget, "exhausted", lambda *a, **k: outcome == "budget")

    def partial(con, current, _reason, *, status, driver_lock):
        runs.set_state(con, current["id"], status=status, phase=status, driver_lock=driver_lock)
        return {"reason": status}

    monkeypatch.setattr(workflow, "_partial_result", partial)
    monkeypatch.setattr(workflow, "_reconcile", AsyncMock(return_value="stopped"))
    monkeypatch.setattr(workflow, "_settle_stopped_tasks", AsyncMock())
    started = []
    real_resume = runs.resume
    real_acquire = runs.acquire_driver

    def acquire(*args, **kwargs):
        assert phase[-1] == "settled", "lease acquired before the confirmation turn settled"
        return False if outcome == "lost_lease" else real_acquire(*args, **kwargs)

    def resume(con, run_id, *, driver_lock, clarification):
        assert runs.get(con, run_id)["driver_lock"] == driver_lock
        resumed = real_resume(con, run_id, driver_lock=driver_lock, clarification=clarification)
        started.append((run_id, clarification))
        return resumed

    monkeypatch.setattr(runs, "acquire_driver", acquire)
    monkeypatch.setattr(runs, "resume", resume)

    def abort_after_tool(harn):
        def stop(event, ctx):
            if outcome == "aborted" and event.get("toolName") == "misaka_research_resume_assistant":
                ctx.abort()

        harn.on("tool_result", stop)
        if outcome == "late_abort":
            harn.on("agent_settled", lambda _event, ctx: ctx.abort())

    part = research.ResearchPart()
    phase, notices = [], []
    async with createHarness(
        parts=[CatalogPart(), SisterCapabilitiesPart(str(tmp_path), []), part], sessionManager=manager,
        extensionFactories=[research_recovery.register, abort_after_tool],
    ) as harness:
        ui = createTestUiContext(notify=lambda text, level: notices.append(text))
        await harness.session.bindExtensions({"uiContext": ui})

        def observe(event):
            if read_field(event, "type") == "agent_settled":
                phase.append("settled")

        harness.session.subscribe(observe)
        harness.setResponses([
            fauxAssistantMessage(
                fauxToolCall("misaka_research_resume_assistant", {"user_confirmed": True, "clarification": "--here is literal"}),
                {"stopReason": "toolUse"},
            ),
            fauxAssistantMessage("I will wait for the recovery notice."),
        ])
        await harness.session.prompt("Yes, resume the saved run.")
        await part._cleanup({}, harness.session.extensionRunner.createContext())

        result = getToolResult(harness, "misaka_research_resume_assistant")
        assert read_field(result, "details") == {"run_id": rid, "resumed": False, "handoff_scheduled": True}
        expected = [(rid, "--here is literal")] if outcome in {"committed", "budget"} else []
        assert started == expected
        assert any("已恢复研究" in text for text in notices) is (outcome == "committed")
        assert home.folded(runs.get(board, rid)["root_session"]) == home.folded(saved_path)
        assert runs.current_plan(board, rid, node["id"])[1]["tool_call_id"] == "same-plan"
        assert not runs.plan_started(board, rid, node["id"])
        assert phase
