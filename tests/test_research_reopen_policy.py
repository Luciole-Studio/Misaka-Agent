"""Reopening a saved research window never substitutes a new decision for a saved one."""
from __future__ import annotations

import asyncio
import socket
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from misaka.core.platform import repo, tasks
from misaka.core.research import recovery, runs, workflow
from misaka.core.session_manager import SessionManager
from misaka.extensions import research_recovery as extension


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(repo, "enabled", lambda *_: False)
    path = str(tmp_path / "board.db")
    monkeypatch.setitem(extension.CFG, "db", path)
    with closing(tasks.connect(path)) as con:
        runs.init(con)
        yield con


def chat(directory):
    sm = SessionManager.create(str(directory), str(directory / "talk"))
    sm.appendMessage({"role": "user", "content": "Compare the sources.", "timestamp": 1})
    return sm


def pending(con, sm, question="First study", *, automatic=False):
    run = runs.create(con, workspace=sm.getCwd(), question=question, origin_session=sm.sessionId,
                      limits={"plan_approval": not automatic})
    rid = run["id"]
    root = runs.root(con, rid)
    path = sm.getSessionFile()
    runs.set_state(con, rid, phase="active", root_session=path)
    runs.set_node(con, root["id"], status="planning" if automatic else "awaiting_approval", session_file=path)
    plan = {"status": "ready", "tasks": []}
    if automatic:
        plan["reframed_question"] = "New research question?"
    runs.record_action(con, run, root, "plan", plan, session_file=path, tool_call_id="plan-a")
    return rid


def extension_host(sm):
    hooks, tools, notices = {}, {}, []
    extension.register(SimpleNamespace(on=hooks.__setitem__, registerTool=lambda t: tools.update({t.name: t})))
    ctx = SimpleNamespace(sessionManager=sm, cwd=sm.getCwd(), isIdle=lambda: True, submitCoreCommand=AsyncMock(),
                          ui=SimpleNamespace(notify=lambda msg, *_: notices.append(msg)))
    return hooks, tools["misaka_research_resume_assistant"], notices, ctx


@pytest.mark.parametrize("remove", [False, True])
async def test_number_matches_presented_run_after_reorder_or_close(board, tmp_path, remove):
    sm = chat(tmp_path)
    a = pending(board, sm)
    hooks, tool, notices, ctx = extension_host(sm)
    await hooks["session_start"]({}, ctx)
    assert len(notices) == 1
    b = pending(board, sm, "Another subject")
    board.execute("UPDATE research_runs SET updated_at=updated_at+30 WHERE id=?", (b,))
    if remove:
        runs.set_state(board, a, status="stopped")
        assert runs.close(board, a, sm.sessionId)
    await hooks["before_agent_start"]({"systemPromptOptions": {"sections": {}}}, ctx)
    ctx.submitCoreCommand.return_value = {"run_id": a, "resumed": True, "awaiting_approval_count": 1}
    result = await tool.execute("call", {"choice": 1, "user_confirmed": True}, None, None, ctx)
    if remove:
        ctx.submitCoreCommand.assert_not_called()
        assert not result["details"].get("resumed")
    else:
        assert ctx.submitCoreCommand.call_args.args[1]["run_id"] == a
        assert result["details"]["resumed"]


async def test_no_repeated_board_scan_or_recovery_prompt_in_ordinary_turns(board, tmp_path, monkeypatch):
    sm = chat(tmp_path)
    rid = pending(board, sm)
    hooks, _, _, ctx = extension_host(sm)
    await hooks["session_start"]({}, ctx)
    monkeypatch.setattr(recovery, "inspect_recoverable_runs", lambda *a, **k: pytest.fail("unexpected board scan"))
    for i in range(3):
        sections = {}
        await hooks["before_agent_start"]({"systemPromptOptions": {"sections": sections}}, ctx)
        assert (rid in sections.get("research_recovery", "")) == (i == 0)


async def test_closed_study_stays_quiet_even_when_workspace_and_root_match(board, tmp_path):
    sm = chat(tmp_path)
    rid = pending(board, sm)
    runs.set_state(board, rid, status="stopped")
    assert runs.close(board, rid, sm.sessionId)
    hooks, _, notices, ctx = extension_host(sm)
    await hooks["session_start"]({}, ctx)
    assert not notices
    assert not await recovery.for_run(board, rid)
    assert not await recovery.for_session_file(sm.sessionFile)
    assert (await recovery.verify_takeover(board, rid)).ok  # Explicit /research resume remains available.


async def test_interrupted_initial_root_reservation_is_recoverable_only_when_proven(board, tmp_path, monkeypatch):
    run = runs.create(board, workspace=str(tmp_path), question="Interrupted initialization")
    rid = run["id"]
    root = runs.root(board, rid)
    lock = f"driver:{socket.gethostname()}:54321:old"
    assert runs.acquire_driver(board, rid, lock)
    runs.prepare_runner(board, "research_execution", root["id"])
    monkeypatch.setattr(runs, "_lease_holder_is_dead", lambda value: False)
    assert not (await recovery.verify_takeover(board, rid)).ok
    monkeypatch.setattr(runs, "_lease_holder_is_dead", lambda value: value == lock)
    assert (await recovery.verify_takeover(board, rid)).ok
    runs.set_state(board, rid, phase="active")
    assert not (await recovery.verify_takeover(board, rid)).ok


async def test_automatic_run_with_reframed_question_still_needs_approval(board, tmp_path):
    sm = chat(tmp_path)
    rid = pending(board, sm, automatic=True)
    found = await recovery.inspect_recoverable_runs(board, workspace=str(tmp_path))
    assert found[0]["awaiting_approval_nodes"] == [runs.root(board, rid)["id"]]


async def test_branch_exit_does_not_lose_pending_decision(board, tmp_path):
    sm = chat(tmp_path)
    rid = pending(board, sm)
    run = runs.get(board, rid)
    branch = runs.create_node(board, rid, parents=[runs.root(board, rid)["id"]], question="Child")
    nid = branch["id"]
    runs.record_action(board, run, branch, "plan", {"status": "ready"}, session_file=sm.sessionFile, tool_call_id="p")
    runs.set_node(board, nid, status="awaiting_approval", session_file=sm.sessionFile)
    assert not workflow._note_node_exit(board, run, runs.node(board, nid), None, "window closed")
    assert runs.node(board, nid)["status"] == "awaiting_approval"


def interrupted_study(board, sm, monkeypatch):
    rid = pending(board, sm)
    root = runs.root(board, rid)
    runs.record_action(board, runs.get(board, rid), root, "start", {"plan_tool_call_id": "plan-a"},
                       session_file=sm.sessionFile, tool_call_id="approved")
    runs.set_node(board, root["id"], status="executing")
    lock = f"driver:{socket.gethostname()}:54321:dead"
    assert runs.acquire_driver(board, rid, lock)
    runs.prepare_runner(board, "research_execution", root["id"])
    monkeypatch.setattr(runs, "_lease_holder_is_dead", lambda candidate: candidate == lock)
    return {"id": sm.sessionId, "path": sm.sessionFile, "role": "last-order", "session_kind": "foreground",
            "run_id": rid, "depth": 0, "run_status": "active"}


def root_session(sm):
    sm.attachWriter()
    return SimpleNamespace(sessionManager=sm, isIdle=True, model=SimpleNamespace(
        api="openai-completions", provider="local", id="fixture", contextWindow=132000, maxTokens=4096),
        systemPrompt="Root", agent=SimpleNamespace(state=SimpleNamespace(tools=[])), moments=SimpleNamespace(parts=[]))


@pytest.mark.parametrize("variant", ["ordinary", "stop", "waiting", "other", "changed", "approval", "lease",
                                     "tiny-budget", "reserved", "busy", "wrong-session", "archived", "no-limit"])
async def test_panel_reopen_rejects_unconfirmed_work(board, tmp_path, monkeypatch, variant):
    from misaka.core.research import reopen
    sm = chat(tmp_path)
    row = interrupted_study(board, sm, monkeypatch)
    rid = row["run_id"]
    session = root_session(sm)
    ticket = reopen.issue(board, row)
    assert ticket
    try:
        if variant == "ordinary":
            assert not reopen.issue(board, {**row, "session_kind": "node"})
            assert not reopen.issue(board, {**row, "role": "sisters/10032"})
            ticket = None
        elif variant == "stop":
            runs.request_stop(board, rid)
        elif variant == "waiting":
            runs.set_node(board, runs.root(board, rid)["id"], status="waiting_input")
        elif variant == "other":
            pending(board, sm, "second task")
        elif variant == "changed":
            runs.set_state(board, rid, status="failed")
        elif variant == "approval":
            runs.delete_action(board, rid, runs.root(board, rid)["id"], "start")
        elif variant == "lease":
            monkeypatch.setattr(runs, "_lease_holder_is_dead", lambda *_: False)
        elif variant == "reserved":
            board.execute("INSERT INTO budget_reservations(id,task_id,generation,tokens,expires_at,created_at) "
                          "VALUES('held',?,1,99001,4102444800,1)", (rid,))
        elif variant == "busy":
            session.isIdle = False
        elif variant == "wrong-session":
            session.sessionManager.sessionId = "another"
        elif variant == "archived":
            session.sessionManager.closeWriter()
        cap = {"no-limit": 0, "tiny-budget": 200}.get(variant, 100000)
        monkeypatch.setattr(workflow.budget, "default_cap", lambda: cap)
        state, notice = await reopen.consume(board, ticket, session)
        assert state is None
        if variant == "no-limit":
            assert "上限" in notice and rid in notice
            assert await reopen.consume(board, reopen.issue(board, row), session) == (None, "")
        assert runs.get(board, rid)["driver_lock"].endswith(":dead")
    finally:
        sm.closeWriter()


async def test_new_approval_between_reopen_check_and_lease_cannot_retarget(board, tmp_path, monkeypatch):
    from misaka.core.research import reopen
    sm = chat(tmp_path)
    row = interrupted_study(board, sm, monkeypatch)
    rid = row["run_id"]
    session = root_session(sm)
    monkeypatch.setattr(workflow.budget, "default_cap", lambda: 100000)
    ticket = reopen.issue(board, row)
    try:
        grant, _ = await reopen.consume(board, ticket, session)
        assert grant
        assert not (await reopen.consume(board, ticket, session))[0]
        current, root = runs.get(board, rid), runs.root(board, rid)
        runs.replace_action(board, current, root, "plan", {"status": "ready", "tasks": []},
                            session_file=sm.sessionFile, tool_call_id="revised")
        denied = workflow.ResumeHandoff(sm.sessionFile, lambda: pytest.fail("committed stale approval"), automatic=grant)
        with pytest.raises(RuntimeError, match="changed|接续"):
            await workflow.run(board, {}, None, run_id=rid, origin_session=sm.sessionId, session=session, handoff=denied)
        assert runs.get(board, rid)["driver_lock"].endswith(":dead")
    finally:
        sm.closeWriter()


async def test_explicit_panel_click_enters_the_driver_once_without_manual_resume(board, tmp_path, monkeypatch):
    from misaka.cli import app
    from misaka.core.network.wiring.capabilities import SisterCapabilitiesPart
    from misaka.core.research.wiring import research
    from misaka.core.session_catalog import CatalogPart
    from misaka.ui.panel import panel
    from tests.suite_harness import createHarness, createTestUiContext

    monkeypatch.setattr(research, "_con", lambda: board)
    monkeypatch.setattr(research, "_cfg", lambda: {"token_cap": 10_000_000})
    monkeypatch.setattr(tasks, "task_state_dir", lambda tid: str(tmp_path / "state" / tid))
    monkeypatch.setattr(workflow.budget, "default_cap", lambda: 10_000_000)
    monkeypatch.setattr(runs, "resume", lambda *a, **kw: pytest.fail("automatic launch cleared stop or retried cards"))
    monkeypatch.setattr(workflow, "_reconcile", AsyncMock(return_value="stopped"))
    monkeypatch.setattr(workflow, "_settle_stopped_tasks", AsyncMock())
    monkeypatch.setattr(workflow, "_partial_result", lambda *a, **kw: {"reason": "stopped"})
    sm = chat(tmp_path)
    row = interrupted_study(board, sm, monkeypatch)
    rid = row["run_id"]
    argv = panel._reopen_chat_argv(row, is_fork=False)
    assert "--research-reopen" not in panel._reopen_chat_argv(row, is_fork=True)
    parsed = app._parser().parse_args(argv[3:])
    assert parsed.session == sm.sessionFile and parsed.research_reopen[0] == rid
    sm.attachWriter()
    part = research.ResearchPart()
    notices = []
    async with createHarness(parts=[CatalogPart(), SisterCapabilitiesPart(str(tmp_path), []), part],
                             sessionManager=sm) as harness:
        ui = createTestUiContext(notify=lambda msg, *_: notices.append(msg))
        await harness.session.bindExtensions({"uiContext": ui})
        ctx = harness.session.extensionRunner.createContext()
        workflow._reconcile.assert_not_called()
        for _ in range(2):
            part.panel_reopen = parsed.research_reopen
            await part.session_start({}, ctx)
            for _ in range(150):
                if workflow._reconcile.await_count and not runs.get(board, rid)["driver_lock"]:
                    break
                await asyncio.sleep(0.01)
        assert [msg for msg in notices if "已从上次中断处接续" in msg], notices
        workflow._reconcile.assert_awaited_once()
        assert not runs.get(board, rid)["driver_lock"]
        await part._cleanup({}, ctx)


@pytest.mark.parametrize("conflict", ["failed", "review", "claimed", "reviewer", "done"])
def test_existing_cards_are_never_implicitly_retried_or_reassigned(board, tmp_path, monkeypatch, conflict):
    from misaka.core.research import reopen
    row = interrupted_study(board, chat(tmp_path), monkeypatch)
    rid = row["run_id"]
    status = conflict if conflict in ("failed", "review", "done") else "ready"
    board.execute("INSERT INTO tasks(id,title,assignee,status,workspace,created_at,claim_lock,review_identity) "
                  "VALUES('t_1', 'Task', '10032', ?, ?, 1, ?, ?)",
                  (status, str(tmp_path), "pending" if conflict == "claimed" else None,
                   "unknown" if conflict == "reviewer" else None))
    board.execute("INSERT INTO research_cards(task_id,run_id,branch_id,kind,created_at) "
                  "VALUES('t_1', ?, ?, 'research', 1)", (rid, runs.root(board, rid)["id"]))
    assert bool(reopen.issue(board, row)) is (conflict == "done")
    assert board.execute("SELECT status FROM tasks WHERE id='t_1'").fetchone()[0] == status


@pytest.mark.parametrize("api,admitted", [("openai-completions", True), ("openai-codex-responses", False), ("", False)])
async def test_reopen_estimates_projected_context_and_minimum_output(board, tmp_path, monkeypatch, api, admitted):
    from misaka.core.research import reopen
    sm = chat(tmp_path)
    row = interrupted_study(board, sm, monkeypatch)
    session = root_session(sm)
    session.model.api = api
    monkeypatch.setattr(workflow.budget, "default_cap", lambda: 7000)
    try:
        grant, notice = await reopen.consume(board, reopen.issue(board, row), session)
        assert bool(grant) is admitted
        if grant:
            assert 4096 + 1024 <= grant.need <= 7000
            session.model.id = "replacement"
            assert not reopen.valid(board, grant, session)
        else:
            assert notice and row["run_id"] in notice
    finally:
        sm.closeWriter()


async def test_child_window_exit_keeps_its_reframed_plan_visible_in_saved_history(board, tmp_path):
    sm = chat(tmp_path)
    rid = pending(board, sm, automatic=True)
    nid = runs.root(board, rid)["id"]
    board.execute("UPDATE research_execution SET last_error=? WHERE id=?",
                  ("the node's window was closed before its routine finished", nid))
    assert rid in (await recovery.for_session_file(sm.sessionFile) or "")
    assert (await recovery.inspect_recoverable_runs(board, workspace=sm.getCwd()))[0]["waiting_plans"] == ((nid, "plan-a"),)


async def test_root_replaced_by_another_session_cannot_be_taken_over(board, tmp_path):
    sm = chat(tmp_path)
    rid = pending(board, sm)
    board.execute("UPDATE research_runs SET origin_session='wrong-session' WHERE id=?", (rid,))
    assert not (await recovery.verify_takeover(board, rid)).ok


async def test_already_dispatched_plan_is_not_reviewed_again_after_explicit_resume(board, tmp_path, monkeypatch):
    sm = chat(tmp_path)
    rid = pending(board, sm)
    root = runs.root(board, rid)
    runs.set_node(board, root["id"], status="planning")
    board.execute("INSERT INTO research_cards(task_id,run_id,branch_id,kind,created_at) "
                  "VALUES('t_history', ?, ?, 'research', 1)", (rid, root["id"]))
    resumed = runs.resume(board, rid)
    monkeypatch.setattr(workflow, "_await_approval", AsyncMock(return_value="stopped"))
    monkeypatch.setattr(workflow, "_write_plan", lambda *a, **k: None)
    monkeypatch.setattr(workflow.planner, "publish_project_brief", lambda *a, **k: None)
    monkeypatch.setattr(workflow, "_close", lambda *a, **k: "closed")
    await workflow._expand_owned(board, {}, None, None, resumed, runs.root(board, rid),
                                 context=None, tool_call_id="continue", poll_seconds=0, progress=None)
    workflow._await_approval.assert_not_awaited()


def test_clarification_already_committed_before_handoff_timeout_is_not_appended_twice(board, tmp_path):
    sm = chat(tmp_path)
    rid = pending(board, sm)
    for _ in range(2):
        runs.resume(board, rid, clarification="Through 1820")
    assert len(runs.artifacts(board, rid, kind="clarification")) == 1
    assert runs.get(board, rid)["question"].count("Through 1820") == 1


@pytest.mark.parametrize("state", ["idle", "draft", "busy", "inbox", "paused"])
def test_only_an_idle_waiting_child_hands_its_window_back_to_the_root(state):
    from misaka.core.research.wiring.node import _handoff_waiting_window

    exits = []
    ctx = SimpleNamespace(ui=SimpleNamespace(getEditorText=lambda: "unfinished" if state == "draft" else ""),
                          isIdle=lambda: state != "busy", hasPendingMessages=lambda: state == "inbox",
                          shutdown=lambda: exits.append(True))
    _handoff_waiting_window(ctx, SimpleNamespace(paused=state == "paused", inputs=[]))
    assert bool(exits) is (state == "idle")


async def test_explicit_status_builds_its_summary_off_the_event_loop(board, tmp_path, monkeypatch):
    import threading

    from misaka.core.research.wiring import research

    rid = pending(board, chat(tmp_path))
    monkeypatch.setattr(research, "_con", lambda: board)
    part = research.ResearchPart()
    main = threading.get_ident()
    threads = []
    monkeypatch.setattr(research, "_status", lambda *a, **k: threads.append(threading.get_ident()) or "status")
    ctx = SimpleNamespace(cwd=str(tmp_path), ui=SimpleNamespace(notify=lambda *args: None))
    await part.commands[0].handler(f"status {rid}", ctx)
    assert threads and main != threads[0]


async def test_four_saved_approvals_resume_through_command_and_dispatch_one_card_once(board, tmp_path, monkeypatch):
    """Exercise the command, driver, approval tools and card board. Only pane and Sister I/O are local."""
    from misaka.core.network.wiring.capabilities import SisterCapabilitiesPart
    from misaka.core.research.wiring import research
    from misaka.core.session_catalog import CatalogPart
    from tests.suite_harness import createHarness, createTestUiContext

    sm = chat(tmp_path)
    rid = pending(board, sm)
    root = runs.root(board, rid)
    runs.set_node(board, root["id"], status="closed")
    run = runs.get(board, rid)
    windows = {}
    for index in range(4):
        child = runs.create_node(board, rid, question=f"Child {index}", parents=[root["id"]])
        manager = chat(tmp_path)
        plan = {"status": "ready", "plan_markdown": f"Study {index}",
                "tasks": [{"local_id": "sources", "title": f"Sources {index}", "assignee": "10032",
                           "instructions": "Compare two accounts."}]}
        runs.record_action(board, run, child, "plan", plan, session_file=manager.sessionFile, tool_call_id=f"p{index}")
        runs.set_node(board, child["id"], status="planning", session_file=manager.sessionFile)
        windows[child["id"]] = manager
    runs.set_state(board, rid, status="stopped")
    assert len(recovery.waiting_plans(board, rid)) == 4

    loop = asyncio.get_running_loop()
    tools, started, children, notices = {}, [], [], []
    ready, launched = asyncio.Event(), asyncio.Event()

    async def launch_ready(*, task_ids, **kwargs):
        started.extend(task_ids)
        launched.set()
        await asyncio.Event().wait()  # Stop at the real launch boundary, without provider calls.

    async def child_window(nid, key):
        def register(definitions):
            for tool in definitions:
                if tool.name == "misaka_research_start":
                    tools[nid] = tool
                    if len(tools) == 4:
                        ready.set()

        worker = SimpleNamespace(session=SimpleNamespace(registerCustomTools=register, unregisterCustomTools=lambda _t: None))
        try:
            await workflow.expand_node(board, {}, SimpleNamespace(launch_ready=launch_ready), worker,
                                       run_id=rid, node_id=nid,
                                       owner=(runs.get(board, rid), {"id": nid, "runner_key": key}))
        finally:
            runs.release_runner(board, "research_execution", nid, key)

    class Panes:
        @staticmethod
        def spawn(argv, *, cwd):
            future = asyncio.run_coroutine_threadsafe(child_window(argv[-3], argv[-1]), loop)
            children.append(future)
            return future

        @staticmethod
        def alive(handle):
            return not handle.done()

        @staticmethod
        def stop(handle):
            handle.cancel()

    monkeypatch.setattr(research, "_con", lambda: board)
    monkeypatch.setattr(research, "_cfg", lambda: {"research_plan_approval": False})
    monkeypatch.setattr(research.research_node, "ProcessSpawner", Panes)
    monkeypatch.delenv("MISAKA_NET_PANE", raising=False)
    monkeypatch.setattr(tasks, "task_state_dir", lambda tid: str(tmp_path / "state" / tid))
    monkeypatch.setattr(workflow.planner, "_roster", lambda cfg: [])
    monkeypatch.setattr(workflow, "_roster_check", AsyncMock())
    monkeypatch.setattr(workflow, "_reconcile", AsyncMock(return_value=None))
    monkeypatch.setattr(workflow, "POLL_SECONDS", .01)
    monkeypatch.setattr(workflow, "_halt_scope", AsyncMock())
    monkeypatch.setattr(workflow, "_settle_stopped_tasks", AsyncMock())
    monkeypatch.setattr(workflow, "_partial_result", lambda *a, **kw: {"reason": "stopped"})
    part = research.ResearchPart()
    sm.attachWriter()
    async with createHarness(parts=[CatalogPart(), SisterCapabilitiesPart(str(tmp_path), []), part],
                             sessionManager=sm) as harness:
        ui = createTestUiContext(notify=lambda msg, *_: notices.append(msg))
        await harness.session.bindExtensions({"uiContext": ui})
        ctx = harness.session.extensionRunner.createContext()
        try:
            await part.commands[0].handler(f"resume {rid}", ctx)
            await part.commands[0].handler(f"resume {rid}", ctx)
            await asyncio.wait_for(ready.wait(), 8)
            assert len(children) == len(tools) == 4 and not runs.tasks(board, rid) and not started
            assert all(not runs.plan_started(board, rid, nid) for nid in windows)
            chosen = list(windows)[2]
            for call in ("approval-3", "approval-3", "redelivery"):
                await tools[chosen].execute(call, {"summary": "User approved the third plan"}, None, None,
                                            SimpleNamespace(sessionManager=windows[chosen]))
            await asyncio.wait_for(launched.wait(), 5)
            cards = runs.tasks(board, rid)
            assert len(cards) == 1 and started == [cards[0]["id"]] and cards[0]["branch_id"] == chosen
            assert len(recovery.waiting_plans(board, rid)) == 3
            assert [nid for nid in windows if runs.plan_started(board, rid, nid)] == [chosen]
            assert board.execute("SELECT COUNT(*) FROM graph_journal WHERE graph=? AND key='start'", (rid,)).fetchone()[0] == 1
        except TimeoutError:
            failures = [str(f.exception()) for f in children if f.done() and not f.cancelled()]
            pytest.fail(f"{notices!r}, {failures!r}, {runs.get(board, rid)['last_error']}")
        finally:
            await part._cleanup({}, ctx)


async def test_stale_approval_during_probe_is_rejected_without_scheduling(board, tmp_path, monkeypatch):
    sm = chat(tmp_path)
    rid = pending(board, sm)
    hooks, tool, _, ctx = extension_host(sm)
    await hooks["session_start"]({}, ctx)
    verify = recovery.verify_takeover

    async def changed(con, run_id):
        root = runs.root(board, rid)
        runs.replace_action(board, runs.get(board, rid), root, "plan", {"status": "ready"},
                            session_file=sm.sessionFile, tool_call_id="revised")
        return await verify(con, run_id)

    monkeypatch.setattr(recovery, "verify_takeover", changed)
    await tool.execute("stale", {"choice": 1, "user_confirmed": True}, None, None, ctx)
    ctx.submitCoreCommand.assert_not_called()


async def test_duplicate_clicks_two_windows_and_an_unknown_owner_never_steal_a_lease(board, tmp_path, monkeypatch):
    from misaka.core.research import reopen
    from misaka.core.session_write_lock import SessionWriteConflictError

    sm = chat(tmp_path)
    row = interrupted_study(board, sm, monkeypatch)
    rid = row["run_id"]
    first, second = reopen.issue(board, row), reopen.issue(board, row)
    another = SessionManager.open(sm.sessionFile)
    session = root_session(sm)
    try:
        with pytest.raises(SessionWriteConflictError):
            another.attachWriter()
        monkeypatch.setattr(workflow.budget, "default_cap", lambda: 7000)
        results = await asyncio.gather(reopen.consume(board, first, session), reopen.consume(board, second, session))
        assert sum(grant is not None for grant, _ in results) == 1
        assert not (await reopen.consume(board, second, session))[0]
        old = runs.get(board, rid)["driver_lock"]
        runs.release_driver(board, rid, old)
        assert runs.acquire_driver(board, rid, "driver:another-host:54321:unknown")
        grant, notice = await reopen.consume(board, reopen.issue(board, row), session)
        assert not grant and rid in notice and runs.get(board, rid)["driver_lock"].endswith(":unknown")
    finally:
        sm.closeWriter()


async def test_prelaunch_reservation_is_checked_again_before_takeover(board, tmp_path, monkeypatch):
    rid = runs.create(board, workspace=str(tmp_path), question="Root reservation")["id"]
    nid = runs.root(board, rid)["id"]
    lock = f"driver:{socket.gethostname()}:54321:dead"
    assert runs.acquire_driver(board, rid, lock)
    key = runs.prepare_runner(board, "research_execution", nid)
    monkeypatch.setattr(runs, "_lease_holder_is_dead", lambda holder: holder == lock)
    checked = await recovery.verify_takeover(board, rid)
    assert checked.ok

    def acquire():
        return runs.acquire_driver(board, rid, "replacement", expected_lock=checked.expected_lock,
                                   expected_claims=checked.expected_claims, expected_root_session=None,
                                   verified_stale_lock=checked.verified_stale_lock)

    runs.set_node(board, nid, status="planning")
    assert not acquire() and runs.node(board, nid)["runner_key"] == key
    runs.set_node(board, nid, status="queued")
    assert acquire()
    assert runs.get(board, rid)["driver_lock"] == "replacement" and not runs.node(board, nid)["runner_key"]


async def test_close_before_first_message_invalidates_saved_prompt(board, tmp_path):
    sm = chat(tmp_path)
    rid = pending(board, sm)
    hooks, _, notices, ctx = extension_host(sm)
    await hooks["session_start"]({}, ctx)
    assert notices
    runs.set_state(board, rid, status="stopped")
    assert runs.close(board, rid, sm.sessionId)
    sections = {}
    await hooks["before_agent_start"]({"systemPromptOptions": {"sections": sections}}, ctx)
    assert "research_recovery" not in sections


@pytest.mark.parametrize("change", ["close", "plan", "move", "stop", "lease-plan", "leased-close"])
async def test_queued_confirmation_cannot_cross_an_intervening_decision(board, tmp_path, monkeypatch, change):
    from misaka.core.research.wiring import research

    sm = chat(tmp_path)
    rid = pending(board, sm)
    old = runs.root(board, rid)
    if change in {"close", "leased-close"}:
        runs.set_state(board, rid, status="stopped")
    hooks, tool, _, ctx = extension_host(sm)
    await hooks["session_start"]({}, ctx)
    ctx.isIdle = lambda: False
    result = await tool.execute("approve", {"user_confirmed": True, "adopt_here": True}, None, None, ctx)
    assert result["details"]["handoff_scheduled"]
    ctx.isIdle = lambda: True
    ctx.submitCoreCommand.return_value = {"resumed": False}
    await hooks["agent_settled"]({}, ctx)
    spec = ctx.submitCoreCommand.call_args.args[1]

    def revise():
        runs.replace_action(board, runs.get(board, rid), old, "plan", {"status": "ready"},
                            session_file=sm.sessionFile, tool_call_id="changed")

    if change == "close":
        assert runs.close(board, rid, sm.sessionId)
    elif change == "plan":
        revise()
    elif change == "move":
        other = chat(tmp_path)
        runs.set_state(board, rid, root_session=other.sessionFile)
        board.execute("UPDATE research_runs SET origin_session=? WHERE id=?", (other.sessionId, rid))
    elif change == "stop":
        runs.set_state(board, rid, status="active")
        runs.request_stop(board, rid)
    elif change == "lease-plan":
        original = recovery.verify_takeover

        async def intervene(*args):
            check = await original(*args)
            revise()
            return check

        monkeypatch.setattr(recovery, "verify_takeover", intervene)
    elif change == "leased-close":
        monkeypatch.setattr(runs, "recover_publications", lambda *a: runs.close(board, rid, sm.sessionId))

    monkeypatch.setattr(research, "_con", lambda: board)
    monkeypatch.setattr(research, "_cfg", dict)
    claims, resumed = [], []
    acquire = runs.acquire_driver

    def record_claim(*args, **kwargs):
        claims.append(args[1])
        return acquire(*args, **kwargs)

    def record_resume(*args, **kwargs):
        resumed.append(args[1])
        raise RuntimeError("A changed study was resumed")

    monkeypatch.setattr(runs, "acquire_driver", record_claim)
    monkeypatch.setattr(runs, "resume", record_resume)
    part = research.ResearchPart()
    session = root_session(sm)
    session.moments.send_message = lambda *args: None
    part.attach(session)
    try:
        with pytest.raises((ValueError, RuntimeError)):
            await part.commands[0].request_handler(spec, ctx)
        assert not resumed
        assert claims == ([rid] if change == "leased-close" else [])
        assert runs.get(board, rid)["driver_lock"] is None
        if change in {"close", "leased-close"}:
            assert runs.explicitly_closed(board, rid)
            assert runs.get(board, rid)["status"] == "stopped"
    finally:
        await part._cleanup({}, ctx)
        sm.closeWriter()


@pytest.mark.parametrize("state", ["waiting_input", "blocked", "uncapped"])
async def test_original_session_explains_manual_action_once_without_changing_model_prompt(board, tmp_path, monkeypatch, state):
    from misaka.core.research import reopen
    from misaka.core.research.wiring import research

    sm = chat(tmp_path)
    row = interrupted_study(board, sm, monkeypatch)
    rid = row["run_id"]
    if state == "waiting_input":
        runs.set_state(board, rid, status="waiting_input")
        runs.set_node(board, runs.root(board, rid)["id"], status="waiting_input")
    elif state == "blocked":
        runs.set_node(board, runs.root(board, rid)["id"], status="failed")
    monkeypatch.setattr(research, "_con", lambda: board)
    monkeypatch.setattr(workflow.budget, "default_cap", lambda: 0)
    session = root_session(sm)
    session.extensionRunner = SimpleNamespace(getToolDefinition=lambda *_: object())
    try:
        hooks, _, notices, ctx = extension_host(sm)
        part = research.ResearchPart()
        part.attach(session)
        for _ in range(2):
            part.panel_reopen = reopen.issue(board, row)
            await part.session_start({}, ctx)
            await hooks["session_start"]({}, ctx)
        sections = {}
        await hooks["before_agent_start"]({"systemPromptOptions": {"sections": sections}}, ctx)
        assert not sections
        assert len(notices) == 1 and rid in notices[0]
        assert {"waiting_input": "YOUR_ANSWER", "blocked": "/research status", "uncapped": "上限"}[state] in notices[0]
    finally:
        sm.closeWriter()


async def test_saved_skip_before_close_does_not_create_a_card(board, tmp_path, monkeypatch):
    sm = chat(tmp_path)
    rid = pending(board, sm)
    run = runs.get(board, rid)
    child = runs.create_node(board, rid, question="Not selected", parents=[runs.root(board, rid)["id"]])
    plan = {"status": "ready", "plan_markdown": "Rejected", "tasks": [
        {"local_id": "unused", "title": "Skipped work", "instructions": "Skip", "assignee": "10032"}]}
    runs.record_action(board, run, child, "plan", plan, session_file=sm.sessionFile, tool_call_id="p-skip")
    runs.record_action(board, run, child, "skip", {"reason": "Excluded by user"},
                       session_file=sm.sessionFile, tool_call_id="skip")
    runs.set_node(board, child["id"], status="planning", session_file=sm.sessionFile)
    monkeypatch.setattr(workflow, "_submit_tasks", AsyncMock(side_effect=AssertionError("skipped card created")))
    result = await workflow._expand_owned(board, {}, None, None, run, runs.node(board, child["id"]),
                                          context=None, tool_call_id="replay", poll_seconds=0, progress=None)
    assert result == "parked"
    assert not runs.tasks(board, rid)


def test_second_unbound_study_from_the_same_session_requires_selection(board, tmp_path, monkeypatch):
    from misaka.core.research import reopen

    sm = chat(tmp_path)
    row = interrupted_study(board, sm, monkeypatch)
    runs.create(board, workspace=str(tmp_path), question="Another study", origin_session=sm.sessionId)
    assert not reopen.issue(board, row)


async def test_legacy_failed_window_does_not_inherit_automatic_approval_on_resume(board, tmp_path, monkeypatch):
    sm = chat(tmp_path)
    run = runs.create(board, workspace=str(tmp_path), question="Original research", origin_session=sm.sessionId)
    assert "plan_approval" not in runs.limits(run)
    rid = run["id"]
    child = runs.create_node(board, rid, question="Legacy child", parents=[runs.root(board, rid)["id"]])
    plan = {"status": "ready", "plan_markdown": "Needs a decision", "tasks": [
        {"local_id": "one", "title": "Review", "assignee": "10032", "instructions": "Wait for approval"}]}
    runs.record_action(board, run, child, "plan", plan, session_file=sm.sessionFile, tool_call_id="original")
    runs.set_node(board, child["id"], status="failed", session_file=sm.sessionFile)
    board.execute("UPDATE research_execution SET last_error=? WHERE id=?",
                  ("the node's window was closed before its routine finished", child["id"]))
    runs.set_state(board, rid, status="failed")
    resumed = runs.resume(board, rid)
    wait = AsyncMock(return_value="stopped")
    submit = AsyncMock(side_effect=AssertionError("Legacy plan dispatched without explicit approval"))
    monkeypatch.setattr(workflow, "_await_approval", wait)
    monkeypatch.setattr(workflow, "_submit_tasks", submit)
    await workflow._expand_owned(board, {"research_plan_approval": False}, None, None, resumed,
                                 runs.node(board, child["id"]), context=None, tool_call_id="reopen",
                                 poll_seconds=0, progress=None)
    assert recovery.waiting_plans(board, rid) == ((child["id"], "original"),)
    wait.assert_awaited_once()
    submit.assert_not_awaited()


async def test_missing_recovery_menu_requires_a_new_choice_on_a_later_turn(board, tmp_path, monkeypatch):
    sm = chat(tmp_path)
    rid = pending(board, sm)
    hooks, tool, notices, ctx = extension_host(sm)
    with monkeypatch.context() as m:
        m.setattr(recovery, "inspect_recoverable_runs", AsyncMock(side_effect=RuntimeError("busy")))
        await hooks["session_start"]({}, ctx)
    assert not notices
    ctx.isIdle = lambda: False
    args = {"choice": 1, "user_confirmed": True}
    for call in ("first", "same-turn-redelivery"):
        result = await tool.execute(call, args, None, None, ctx)
        assert not result["details"].get("handoff_scheduled")
        assert "重新确认" in result["content"][0]["text"]
    assert len(notices) == 1 and "First study" in notices[0]
    await hooks["agent_settled"]({}, ctx)
    ctx.submitCoreCommand.assert_not_called()
    ctx.isIdle = lambda: True
    ctx.submitCoreCommand.return_value = {"run_id": rid, "resumed": True, "awaiting_approval_count": 1}
    result = await tool.execute("after-confirmation", args, None, None, ctx)
    assert result["details"]["resumed"] and result["details"]["run_id"] == rid
    ctx.submitCoreCommand.assert_awaited_once()


async def test_revoked_study_cannot_be_resumed_taken_over_or_offered_for_recovery(board, tmp_path):
    rid = pending(board, chat(tmp_path))
    runs.set_state(board, rid, phase="withdrawn", status="revoked", final_artifact="")
    with pytest.raises(ValueError, match="revoked"):
        runs.resume(board, rid, driver_lock="driver:test")
    assert runs.get(board, rid)["status"] == "revoked"
    checked = await recovery.verify_takeover(board, rid)
    assert not checked.ok and checked.state == "revoked"
    assert await recovery.inspect_recoverable_runs(board, workspace=str(tmp_path)) == []
    assert await recovery.inspect_recoverable_runs(board) == []
    with pytest.raises(RuntimeError, match="revoked"):
        await workflow.run(board, {}, None, run_id=rid, resume=True)
    assert runs.get(board, rid)["status"] == "revoked"
