import asyncio
import os
import socket
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from misaka.config import home
from misaka.core import session_catalog, session_control
from misaka.core.platform import processes, tasks
from misaka.core.research import commands, runs
from misaka.core.research.wiring import research
from misaka.core.session_manager import SessionManager, readSessionHeader
from misaka.utils import local_socket


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    db = home.path("db")
    with closing(tasks.connect(str(db))) as con:
        sm = SessionManager.create(str(tmp_path), str(home.path("sessions") / "root"))
        sm.appendMessage({"role": "user", "content": "root", "timestamp": 1})
        run = runs.create(
            con, workspace=str(tmp_path), question="Fixture question", origin_session=sm.getSessionId()
        )
        rid = run["id"]
        runs.set_state(con, rid, phase="active", root_session=sm.getSessionFile())
        node = runs.create_node(con, rid, parents=[runs.root(con, rid)["id"]], question="Child question")
        child = SessionManager.create(str(tmp_path), runs.session_dir(run, "node-" + node["id"]))
        child.appendMessage({"role": "user", "content": "node", "timestamp": 2})
        path = child.getSessionFile()
        runs.set_node(con, node["id"], status="awaiting_approval", session_file=path)
        runs.record_action(
            con,
            runs.get(con, rid),
            runs.node(con, node["id"]),
            "plan",
            {"status": "ready"},
            session_file=path,
            tool_call_id="plan-one",
        )
        yield SimpleNamespace(
            con=con, rid=rid, nid=node["id"], root=sm.getSessionFile(), path=path, sid=child.getSessionId(), db=db
        )


def window(b, monkeypatch):
    monkeypatch.setattr(research, "_con", lambda: b.con)
    monkeypatch.setattr(research, "_cfg", dict)
    part = research.ResearchPart()
    notices = []
    part.attach(SimpleNamespace(moments=SimpleNamespace(send_message=lambda *args: None)))
    ctx = SimpleNamespace(
        cwd=str(Path(b.root).parent),
        isIdle=lambda: True,
        sessionManager=SimpleNamespace(sessionId=runs.get(b.con, b.rid)["origin_session"], sessionFile=b.root),
        ui=SimpleNamespace(notify=lambda text, level: notices.append(text)),
    )
    return part, notices, ctx


async def test_status_and_saved_session_offer_only_the_original_pending_plan(board, monkeypatch):
    from misaka.core.research import recovery

    b = board
    part, notices, ctx = window(b, monkeypatch)
    before = b.con.total_changes
    hint = await recovery.for_session_file(b.path)
    assert hint and f"/research resume {b.rid}" in hint and b.nid in hint and b.root in hint
    assert "--here" not in hint
    await part.commands[0].handler(f"status {b.rid}", ctx)
    assert hint in notices[-1]
    assert runs.get(b.con, b.rid)["driver_lock"] is None
    assert b.con.total_changes == before
    assert not runs.plan_started(b.con, b.rid, b.nid)
    runs.delete_action(b.con, b.rid, b.nid, "plan")
    assert await recovery.for_session_file(b.path) is None


async def test_settled_stop_shows_original_pending_plan_and_resume_command(board, monkeypatch):
    from misaka.core.platform import repo
    from misaka.core.research import recovery, workflow

    b = board
    monkeypatch.setattr(repo, "enabled", lambda *args: False)
    monkeypatch.setattr(workflow, "_bundle", lambda *args: None)
    monkeypatch.setattr(workflow, "_try_refresh_workspace_index", lambda *args: None)
    runs.request_stop(b.con, b.rid)
    while_stopping = await recovery.observe_session_file(b.path)
    result = await workflow.run(b.con, {}, object(), run_id=b.rid)
    assert result["reason"] == "stopped"
    assert runs.get(b.con, b.rid)["driver_lock"] is None
    assert runs.node(b.con, b.nid)["status"] == "awaiting_approval"
    plan = runs.action(b.con, b.rid, b.nid, "plan")
    assert plan["tool_call_id"] == "plan-one" and not runs.plan_started(b.con, b.rid, b.nid)

    hint, watch = await recovery.observe_session_file(b.path)
    assert hint and "was stopped" in hint and b.root in hint and f"/research resume {b.rid}" in hint
    assert watch and while_stopping == (None, True)
    part, notices, ctx = window(b, monkeypatch)
    await part.session_start({}, ctx)
    assert notices == [hint]
    await part.commands[0].handler(f"status {b.rid}", ctx)
    assert hint in notices[-1]
    assert runs.get(b.con, b.rid)["status"] == "stopped"
    await part.commands[0].handler(f"close {b.rid}", ctx)
    assert runs.get(b.con, b.rid)["origin_session"] is None
    notices.clear()
    await part.session_start({}, ctx)
    assert notices == []


@pytest.mark.parametrize(
    "variant", ["live-driver", "failed", "already-started", "unrelated-session", "missing-root"]
)
async def test_no_resume_command_when_the_original_wait_cannot_be_recovered(board, variant):
    from misaka.core.research import recovery

    b = board
    path = b.path
    if variant == "live-driver":
        assert runs.acquire_driver(b.con, b.rid, "valid-lease")
    elif variant == "failed":
        b.con.execute(
            "UPDATE research_execution SET status='failed',last_error='original failure' WHERE id=?", (b.nid,)
        )
    elif variant == "already-started":
        runs.record_action(
            b.con,
            runs.get(b.con, b.rid),
            runs.node(b.con, b.nid),
            "start",
            {"plan_tool_call_id": "plan-one"},
            session_file=path,
            tool_call_id="approved",
        )
    elif variant == "unrelated-session":
        path = b.root
    elif variant == "missing-root":
        runs.set_state(b.con, b.rid, root_session=str(Path(b.root).with_name("missing.jsonl")))
    hint = await recovery.for_session_file(path)
    assert "/research resume" not in (hint or "")
    assert runs.node(b.con, b.nid)["last_error"] == ("original failure" if variant == "failed" else None)


@pytest.mark.parametrize(
    "case", ["verified", "timeout", "pid-mismatch", "corrupt-index", "taken-over", "plan-approved"]
)
async def test_owner_evidence_is_checked_without_dispatch_or_takeover(board, monkeypatch, case):
    from misaka.core.research import recovery

    b = board
    owner = {
        "id": b.sid,
        "path": b.path,
        "pid": os.getpid(),
        "identity": processes.identity(os.getpid()),
        "instance": "registered-owner",
        "state": "idle",
        "control": "fixture-endpoint",
    }
    if case in {"taken-over", "plan-approved"}:
        # Without the new DB observation this missing control would produce a recovery command.
        monkeypatch.setattr(processes, "observe_liveness", lambda pid, expected:
                            processes.ProcessLiveness(False, "pid gone", "gone"))
    if case == "pid-mismatch":
        owner["identity"] = "different-host:1:1"
        owner.pop("control")

    def registration(path, *, strict=False):
        assert strict
        if case == "corrupt-index":
            raise ValueError("invalid JSON")
        return owner

    async def probe(record, operation, **kwargs):
        assert operation == "probe"
        if case == "verified":
            return {"id": b.sid, "instance": "registered-owner", "accepting": True}
        if case == "taken-over":
            runs.acquire_driver(b.con, b.rid, "successor")
            raise ConnectionRefusedError
        if case == "plan-approved":
            runs.record_action(
                b.con,
                runs.get(b.con, b.rid),
                runs.node(b.con, b.nid),
                "start",
                {"plan_tool_call_id": "plan-one"},
                session_file=b.path,
                tool_call_id="other",
            )
            raise ConnectionRefusedError
        raise TimeoutError

    monkeypatch.setattr(session_catalog, "owner_record", registration)
    monkeypatch.setattr(session_control, "request", probe)
    hint = await recovery.for_session_file(b.path)
    assert "/research resume" not in (hint or "")
    if case in {"timeout", "pid-mismatch", "corrupt-index"}:
        assert hint and "unverified" in hint.lower()
    if case == "verified":
        assert hint is None


async def test_a_history_file_creates_no_board(tmp_path, monkeypatch):
    from misaka.core.research import recovery

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "absent-home"))
    assert await recovery.for_session_file(tmp_path / "session.jsonl") is None
    assert not Path(home.path("db")).exists()


async def test_recovered_plan_records_one_approval_across_repeated_tool_deliveries(board):
    b = board
    assert runs.acquire_driver(b.con, b.rid, "replacement")
    run = runs.resume(b.con, b.rid, driver_lock="replacement")
    assert runs.node(b.con, b.nid)["session_file"] == b.path
    assert runs.action(b.con, b.rid, b.nid, "plan")["tool_call_id"] == "plan-one"
    assert not runs.plan_started(b.con, b.rid, b.nid)
    runs.set_node(b.con, b.nid, status="awaiting_approval")
    tools = commands.review_tools(
        b.con, run, runs.node(b.con, b.nid), validate=lambda plan: plan, session_file=b.path
    )
    start = next(t for t in tools if t.name == "misaka_research_start")
    ctx = SimpleNamespace(sessionManager=SimpleNamespace(sessionFile=b.path))
    for call in ("first", "repeat"):
        await start.execute(call, {"summary": "User approved this plan"}, None, None, ctx)
    assert runs.action(b.con, b.rid, b.nid, "start")["tool_call_id"] == "first"
    assert (
        b.con.execute(
            "SELECT count(*) FROM graph_journal WHERE graph=? AND scope=? AND key='start'", (b.rid, b.nid)
        ).fetchone()[0]
        == 1
    )


async def test_reachable_control_with_conflicting_real_pid_identity_stays_unverified(board, monkeypatch):
    from misaka.core.research import recovery

    b = board
    sm = SessionManager.open(b.path)
    session = SimpleNamespace(
        sessionManager=sm, sessionId=sm.sessionId, isIdle=True, subscribe=lambda listener: lambda: None
    )
    part = session_catalog.CatalogPart()
    part.attach(session)
    # Unix sockets use the product's short /tmp path; an entire pytest path can exceed sockaddr_un.
    if os.name == "nt":
        monkeypatch.setattr(session_catalog, "_CONTROL_PARENT", str(Path(b.root).parents[1]))
    await part.session_start(None, session)
    try:
        record = session_catalog.owner_record(b.path, strict=True)
        actual = processes.identity
        stale = record["identity"].rsplit(":", 1)[0] + ":0"
        with monkeypatch.context() as m:
            m.setattr(processes, "identity", lambda pid: stale if pid == os.getpid() else actual(pid))
            reply = await session_control.request(record, "probe")
            assert reply["id"] == b.sid and reply["accepting"]
            hint = await recovery.for_session_file(b.path)
            assert hint and "unverified" in hint.lower() and "/research resume" not in hint
        assert await recovery.for_session_file(b.path) is None
    finally:
        await part.session_shutdown(None, session)


async def test_legacy_absolute_pointer_and_original_root_window(board, monkeypatch):
    from misaka.core.research import recovery

    b = board
    # Current writes are home-relative. Earlier rows can still hold an absolute transcript path.
    raw = b.con.execute("SELECT session_file FROM research_execution WHERE id=?", (b.nid,)).fetchone()[0]
    assert not os.path.isabs(raw)
    b.con.execute("UPDATE research_execution SET session_file=? WHERE id=?", (b.path, b.nid))
    part, notices, ctx = window(b, monkeypatch)
    await part.session_start({}, ctx)
    assert notices == [await recovery.for_session_file(b.path)]
    notices.clear()
    ctx.sessionManager.sessionFile = b.path
    await part.session_start({}, ctx)
    assert not notices


async def test_resume_does_not_take_a_sibling_off_its_live_process(board):
    from misaka.core.research import recovery

    sibling = runs.create_node(
        board.con, board.rid, question="Another active node", parents=[runs.root(board.con, board.rid)["id"]]
    )
    key = runs.prepare_runner(board.con, "research_execution", sibling["id"])
    assert runs.claim_runner(board.con, "research_execution", sibling["id"], key)
    hint = await recovery.for_session_file(board.path)
    assert hint and "unverified" in hint.lower() and "/research resume" not in hint
    assert runs.node(board.con, sibling["id"])["runner_key"] == key


async def test_bound_transcript_outside_the_managed_node_directory(board, tmp_path):
    from misaka.core.research import recovery

    moved = SessionManager.create(str(tmp_path), str(tmp_path / "custom-store"))
    moved.appendMessage({"role": "user", "content": "saved session", "timestamp": 1})
    path = moved.getSessionFile()
    runs.set_node(board.con, board.nid, session_file=path)
    runs.replace_action(
        board.con,
        runs.get(board.con, board.rid),
        runs.node(board.con, board.nid),
        "plan",
        {"status": "ready"},
        session_file=path,
        tool_call_id="saved-in-custom-store",
    )
    assert f"/research resume {board.rid}" in await recovery.for_session_file(path)
    assert await recovery.for_session_file(board.path) is None


@pytest.mark.parametrize("reservation", ["sibling", "unowned-root", "expired-root-with-live-pid"])
async def test_a_reserved_worker_is_checked_before_recovery(board, reservation):
    from misaka.core.research import recovery

    root = runs.root(board.con, board.rid)
    runs.set_node(board.con, root["id"], session_file=board.root)
    other = root
    if reservation == "sibling":
        other = runs.create_node(board.con, board.rid, question="Reserved sibling", parents=[root["id"]])
    elif reservation == "expired-root-with-live-pid":
        lock = f"driver:{socket.gethostname()}:{os.getpid()}:existing"
        assert runs.acquire_driver(board.con, board.rid, lock, ttl_seconds=-1)
    key = runs.prepare_runner(board.con, "research_execution", other["id"])
    hint = await recovery.for_session_file(board.path)
    if reservation == "unowned-root":
        assert f"/research resume {board.rid}" in hint
    else:
        assert hint and "unverified" in hint.lower() and "/research resume" not in hint
    assert runs.node(board.con, other["id"])["runner_key"] == key


async def test_dead_driver_can_resume_the_root_nodes_own_saved_plan(board):
    from misaka.core.research import recovery
    from tests.test_research_orphan_settle import dead_lock

    root = runs.root(board.con, board.rid)
    assert runs.acquire_driver(board.con, board.rid, dead_lock())
    runs.set_node(board.con, root["id"], session_file=board.root, status="awaiting_approval")
    key = runs.prepare_runner(board.con, "research_execution", root["id"])
    current = runs.node(board.con, root["id"])
    runs.record_action(
        board.con,
        runs.get(board.con, board.rid),
        current,
        "plan",
        {"status": "ready"},
        session_file=board.root,
        tool_call_id="root-plan",
    )
    assert current["runner_pid"] is None
    hint = await recovery.for_session_file(board.root)
    assert hint and root["id"] in hint and board.root in hint and f"/research resume {board.rid}" in hint
    assert runs.node(board.con, root["id"])["runner_key"] == key
    assert not runs.plan_started(board.con, board.rid, root["id"])


async def test_reopened_root_chat_is_not_the_approval_workflow(board, monkeypatch):
    from misaka.core.research import recovery

    root = runs.root(board.con, board.rid)
    runs.set_node(board.con, root["id"], session_file=board.root, status="awaiting_approval")
    runs.record_action(board.con, runs.get(board.con, board.rid), runs.node(board.con, root["id"]), "plan",
                       {"status": "ready"}, session_file=board.root, tool_call_id="root-review")
    owner = {"id": readSessionHeader(board.root)["id"], "instance": "reopened", "path": board.root, "control": "test",
             "state": "idle", "pid": os.getpid(), "identity": processes.identity(os.getpid())}
    monkeypatch.setattr(session_catalog, "owner_record", lambda path, **kwargs: owner)
    async def probe(record, operation):
        assert operation == "probe"
        return {"id": record["id"], "instance": record["instance"], "accepting": True, "workflow": {}}
    monkeypatch.setattr(session_control, "request", probe)
    assert f"/research resume {board.rid}" in await recovery.for_session_file(board.root)


async def test_headless_root_recovery_names_the_shell_entrypoint(board):
    from misaka.core.research import recovery

    run = runs.get(board.con, board.rid)
    sm = SessionManager.create(str(Path(board.root).parent), runs.session_dir(run, "root-lo"))
    sm.appendMessage({"role": "user", "content": "shell root", "timestamp": 3})
    runs.set_state(board.con, board.rid, root_session=sm.getSessionFile())
    board.con.execute("UPDATE research_runs SET origin_session=NULL WHERE id=?", (board.rid,))
    hint = await recovery.for_session_file(board.path)
    assert f"misaka research --resume {board.rid}" in hint
    assert "/research resume" not in hint
    assert await recovery.observe_session_file(sm.getSessionFile()) == (None, True)
    board.con.execute("UPDATE research_runs SET root_session=NULL WHERE id=?", (board.rid,))
    assert await recovery.observe_session_file(sm.getSessionFile()) == (None, True)
    runs.set_state(board.con, board.rid, status="completed")
    assert await recovery.observe_session_file(sm.getSessionFile()) == (None, False)


async def test_expired_driver_lease_with_live_holder_stays_unverified_for_child_node(board):
    from misaka.core.research import recovery

    lock = f"driver:{socket.gethostname()}:{os.getpid()}:still-running"
    assert runs.acquire_driver(board.con, board.rid, lock, ttl_seconds=-1)
    hint = await recovery.for_session_file(board.path)
    assert hint and "unverified" in hint.lower() and "/research resume" not in hint


async def test_missing_local_worker_with_legacy_identity_still_allows_recovery(board, monkeypatch):
    import psutil

    from misaka.core.research import recovery

    pid = 4_194_297
    monkeypatch.setattr(processes, "identity", lambda candidate: None)
    monkeypatch.setattr(psutil, "pid_exists", lambda candidate: False)
    board.con.execute("UPDATE research_execution SET runner_pid=?, runner_identity=? WHERE id=?",
                      (pid, f"{socket.gethostname()}:{pid}", board.nid))
    assert f"/research resume {board.rid}" in await recovery.for_session_file(board.path)


@pytest.mark.parametrize("uncertain", [
    None, "driver-host", "lease-older-than-owner", "lease-newer-than-pid", "root-timeout", "other-worker-permission",
    "changed-root",
])
async def test_expired_reused_driver_and_reused_worker_need_matching_old_owners(board, monkeypatch, uncertain):
    from misaka.core.research import recovery

    b = board
    pid = os.getpid()
    host_pid, started = processes.identity(pid).rsplit(":", 1)
    old_identity = f"{host_pid}:{float(started) - 86400}"
    host = "different-host" if uncertain == "driver-host" else socket.gethostname()
    assert runs.acquire_driver(b.con, b.rid, f"driver:{host}:{pid}:old", ttl_seconds=-1)
    expiry = int(float(started)) - 300
    if uncertain == "lease-newer-than-pid":
        expiry = int(float(started)) + 5
    elif uncertain == "lease-older-than-owner":
        expiry = int(float(started)) - 86400 - 300
    b.con.execute("UPDATE graphs SET lease_expires=? WHERE id=?", (expiry, b.rid))
    worker = runs.create_node(b.con, b.rid, question="Another worker", parents=[runs.root(b.con, b.rid)["id"]])
    saved = SessionManager.create(str(Path(b.root).parent), runs.session_dir(runs.get(b.con, b.rid), f"node-{worker['id']}"))
    saved.appendMessage({"role": "user", "content": "saved sibling", "timestamp": 3})
    worker_path = saved.getSessionFile()
    runs.set_node(b.con, worker["id"], session_file=worker_path, status="executing")
    b.con.execute("UPDATE research_execution SET runner_pid=?,runner_identity=? WHERE id=?",
                  (pid, old_identity, worker["id"]))

    records = {
        b.root: {"id": readSessionHeader(b.root)["id"], "path": b.root, "pid": pid, "identity": old_identity,
                 "state": "idle", "instance": "old-root", "control": "root-pipe"},
        worker_path: {"id": saved.getSessionId(), "path": worker_path, "pid": pid, "identity": old_identity,
                      "state": "working", "instance": "old-worker", "control": "sibling-pipe"},
    }
    root_reads = 0

    def owner(path, *, strict=False):
        nonlocal root_reads
        assert strict
        if path == b.root:
            root_reads += 1
            if uncertain == "changed-root" and root_reads > 1:
                return {**records[path], "instance": "new-root"}
        return records.get(path, {})

    def connect(endpoint, timeout):
        if endpoint == "root-pipe" and uncertain == "root-timeout":
            raise TimeoutError
        if endpoint == "sibling-pipe" and uncertain == "other-worker-permission":
            raise PermissionError
        raise ConnectionRefusedError

    monkeypatch.setattr(session_catalog, "owner_record", owner)
    monkeypatch.setattr(local_socket, "connect", connect)
    hint = await recovery.for_session_file(b.path)
    if uncertain:
        assert "unverified" in hint.lower() and "/research resume" not in hint
        assert b.root in hint and b.rid in hint
    else:
        assert f"/research resume {b.rid}" in hint and b.root in hint
    assert not runs.plan_started(b.con, b.rid, b.nid)


async def test_non_managed_session_lookup_folds_case_and_separators(board, tmp_path):
    from misaka.core.research import recovery

    moved = SessionManager.create(str(tmp_path), str(tmp_path / "CustomStore"))
    moved.appendMessage({"role": "user", "content": "saved session", "timestamp": 1})
    path = moved.getSessionFile()
    stored_variant = path.replace("\\", "/")
    if os.name == "nt":
        stored_variant = stored_variant[0].swapcase() + stored_variant[1:]
    board.con.execute("UPDATE research_execution SET session_file=? WHERE id=?", (stored_variant, board.nid))
    runs.replace_action(
        board.con,
        runs.get(board.con, board.rid),
        runs.node(board.con, board.nid),
        "plan",
        {"status": "ready"},
        session_file=path,
        tool_call_id="saved-with-variant-case",
    )
    hint = await recovery.for_session_file(path)
    assert hint and f"/research resume {board.rid}" in hint


@pytest.mark.parametrize("role", ["ordinary-root", "custom-node", "late-root"])
async def test_open_history_follows_active_research_through_wait_disconnect_and_approval(board, monkeypatch, role):
    from misaka.cli import chat
    from misaka.core.settings_manager import SettingsManager
    from misaka.modes.interactive.conversation import Conversation
    from tests.test_session_live_viewer import ViewerUI

    root_id = runs.root(board.con, board.rid)["id"]
    nid = board.nid if role == "custom-node" else root_id
    path = Path(board.root)
    if role == "custom-node":
        sm = SessionManager.create(str(path.parent), str(path.parent / "custom"))
        sm.appendMessage({"role": "user", "content": "saved history", "timestamp": 3})
        path = Path(sm.getSessionFile())
    if role == "late-root":
        board.con.execute("UPDATE research_runs SET root_session=NULL WHERE id=?", (board.rid,))
    else:
        runs.set_node(board.con, nid, status="planning", session_file=str(path))
    assert runs.acquire_driver(board.con, board.rid, "fixture-driver")
    screen = Conversation(ViewerUI(), SettingsManager.inMemory({}), str(path.parent))
    command = f"/research resume {board.rid}"
    poll = 0
    now = 10.0

    async def advance(waiter, *, timeout):
        nonlocal poll, now
        waiter.close()
        poll += 1
        now += 6
        visible = screen.statusContainer.children[0].text
        if poll == 1:
            assert command not in visible
            if role == "late-root":
                runs.set_state(board.con, board.rid, root_session=str(path))
                runs.set_node(board.con, nid, session_file=str(path))
                manager = SessionManager.openWritable(str(path))
                try:
                    manager.appendMessage({"role": "user", "content": "now in Research", "timestamp": 4})
                finally:
                    manager.closeWriter()
            runs.replace_action(board.con, runs.get(board.con, board.rid), runs.node(board.con, nid), "plan",
                                {"status": "ready"}, session_file=str(path), tool_call_id="this-plan")
            runs.set_node(board.con, nid, status="awaiting_approval")
        elif poll == 2:
            assert command not in visible
            runs.release_driver(board.con, board.rid, "fixture-driver")
        elif poll == 3:
            assert command in visible
            assert not runs.plan_started(board.con, board.rid, nid)
            runs.record_action(board.con, runs.get(board.con, board.rid), runs.node(board.con, nid), "start",
                               {"plan_tool_call_id": "this-plan"}, session_file=str(path), tool_call_id="approved")
        else:
            assert command not in visible
            screen.ui.listener("\x04")
        raise TimeoutError

    monkeypatch.setattr(chat, "monotonic", lambda: now)
    monkeypatch.setattr(asyncio, "wait_for", advance)
    assert await chat.follow_session(screen, path) == 0
    assert poll == 4


async def test_recovery_reads_current_plan_once_per_initial_and_final_check(board, monkeypatch):
    from misaka.core.research import recovery

    reads = []
    current_plan = runs.current_plan

    def counted(con, rid, nid):
        reads.append((rid, nid))
        return current_plan(con, rid, nid)

    monkeypatch.setattr(runs, "current_plan", counted)
    assert f"/research resume {board.rid}" in await recovery.for_run(board.con, board.rid)
    assert reads == [(board.rid, board.nid)] * 2


async def test_status_checks_pending_rows_in_one_query_per_snapshot(board):
    from misaka.core.research import recovery

    run = runs.get(board.con, board.rid)
    root_id = runs.root(board.con, board.rid)["id"]
    node_ids = [board.nid]
    for i in range(3):
        node = runs.create_node(board.con, board.rid, parents=[root_id], question=f"Child {i}")
        session = SessionManager.create(run["workspace"], runs.session_dir(run, f"node-{node['id']}"))
        session.appendMessage({"role": "user", "content": f"saved transcript {i}", "timestamp": i + 3})
        path = session.getSessionFile()
        runs.set_node(board.con, node["id"], status="awaiting_approval", session_file=path)
        runs.record_action(board.con, run, node, "plan", {"status": "ready"}, session_file=path, tool_call_id=f"p{i}")
        node_ids.append(node["id"])

    queries = []
    board.con.set_trace_callback(queries.append)
    try:
        hint = await recovery.for_run(board.con, board.rid)
    finally:
        board.con.set_trace_callback(None)
    assert f"/research resume {board.rid}" in hint
    assert all(nid in hint for nid in node_ids)
    assert sum("JOIN graphs AS g ON g.id=r.id" in sql for sql in queries) == 2


async def test_unrelated_history_never_reads_a_plan(board, tmp_path, monkeypatch):
    from misaka.core.research import recovery
    calls = []
    read = runs.current_plan

    def counted(*args):
        calls.append(args[2])
        return read(*args)

    monkeypatch.setattr(runs, "current_plan", counted)
    assert await recovery.for_session_file(tmp_path / "unrelated.jsonl") is None
    assert calls == []


async def test_one_status_checks_each_worker_identity_once_and_rechecks_on_next_status(board, monkeypatch):
    from misaka.core.research import recovery
    calls = []
    def liveness(pid, identity):
        calls.append((pid, identity))
        return processes.ProcessLiveness(False, "pid gone", "gone")

    monkeypatch.setattr(processes, "observe_liveness", liveness)
    run = runs.get(board.con, board.rid)
    for i in range(4):
        node = runs.create_node(board.con, board.rid, question=f"worker {i}", parents=[runs.root(board.con, board.rid)["id"]])
        runs.set_node(board.con, node["id"], status="awaiting_approval", session_file=board.path)
        runs.record_action(board.con, run, node, "plan", {"status": "ready"}, session_file=board.path, tool_call_id=f"p{i}")
        board.con.execute("UPDATE research_execution SET runner_pid=?,runner_identity=? WHERE id=?",
                          (1000 + i, f"fixture:{i}", node["id"]))
    for _ in range(2):
        calls.clear()
        assert f"/research resume {board.rid}" in await recovery.for_run(board.con, board.rid)
        assert sorted(calls) == [(1000 + i, f"fixture:{i}") for i in range(4)]


async def test_managed_node_watches_for_its_pointer_without_advising_a_different_file(board):
    from misaka.core.research import recovery

    board.con.execute("UPDATE research_execution SET session_file=NULL WHERE id=?", (board.nid,))
    assert await recovery.observe_session_file(board.path) == (None, True)
    runs.set_node(board.con, board.nid, session_file=str(Path(board.path).with_name("different.jsonl")))
    assert await recovery.observe_session_file(board.path) == (None, False)
    runs.set_node(board.con, board.nid, session_file=board.path)
    hint, watch = await recovery.observe_session_file(board.path)
    assert f"/research resume {board.rid}" in hint and watch


@pytest.mark.parametrize("change", ["approved", "lease", "worker"])
async def test_final_board_snapshot_fences_changes_during_catalog_recheck(board, monkeypatch, change):
    from misaka.core.research import recovery

    reads = 0

    def registration(path, *, strict=False):
        nonlocal reads
        reads += 1
        if reads == 2:
            with closing(tasks.connect(str(board.db))) as writer:
                if change == "approved":
                    runs.record_action(
                        writer, runs.get(writer, board.rid), runs.node(writer, board.nid), "start",
                        {"plan_tool_call_id": "plan-one"}, session_file=board.path, tool_call_id="approved"
                    )
                elif change == "lease":
                    assert runs.acquire_driver(writer, board.rid, "new-driver")
                else:
                    sibling = runs.create_node(
                        writer, board.rid, question="New worker", parents=[runs.root(writer, board.rid)["id"]]
                    )
                    assert runs.prepare_runner(writer, "research_execution", sibling["id"])
        return {}

    monkeypatch.setattr(session_catalog, "owner_record", registration)
    result = await recovery.for_run(board.con, board.rid)
    assert reads == 2
    if change == "worker":
        assert "unverified" in result and "/research resume" not in result
    else:
        assert result is None
