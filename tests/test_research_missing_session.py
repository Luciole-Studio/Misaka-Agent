"""A run whose root conversation was recorded but never written (it failed before the first entry
was persisted) is resumed in a new conversation: asked for by name, the missing file raised
FileNotFoundError on every resume, and the CLI showed a traceback (0.18.10 sweep)."""
import os
from contextlib import closing

import pytest

from misaka.config import current_config
from misaka.core.platform import repo, tasks
from misaka.core.platform import session as platform_session
from misaka.core.research import node as research_node
from misaka.core.research import runs, workflow


async def test_a_resume_does_not_ask_for_a_conversation_that_was_never_written(tmp_path, monkeypatch):
    monkeypatch.setattr(repo, "enabled", lambda *a: False)
    cfg = dict(current_config())
    cfg["db"] = str(tmp_path / "board.db")
    with closing(tasks.connect(cfg["db"])) as con:
        runs.init(con)
        run = runs.create(con, workspace=str(tmp_path), question="Fixture question")
        missing = str(tmp_path / "sessions" / "root.jsonl")
        os.makedirs(os.path.dirname(missing))
        runs.set_state(con, run["id"], status="failed", root_session=missing)
        async def open_without_model(flags, cwd, assembly):
            assert "--session" not in flags and "--continue" not in flags
            return None, None, "No model is available"

        monkeypatch.setattr(platform_session, "open_session", open_without_model)
        with pytest.raises(RuntimeError) as raised:
            await workflow.run(con, cfg, research_node.ProcessSpawner(), run_id=run["id"], resume=True,
                               poll_seconds=0.01)
        assert not isinstance(raised.value.__context__, FileNotFoundError)
        assert "No model is available" in str(raised.value)


async def test_resume_refuses_to_replace_a_missing_saved_approval_transcript(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    monkeypatch.setattr(repo, "enabled", lambda *a: False)
    with closing(tasks.connect(str(tmp_path / "board.db"))) as con:
        run = runs.create(con, workspace=str(tmp_path), question="Saved plan")
        rid, root = run["id"], runs.root(con, run["id"])
        path = str(tmp_path / "missing-root.jsonl")
        runs.record_action(con, run, root, "plan", {"status": "ready"}, session_file=path, tool_call_id="original")
        runs.set_node(con, root["id"], status="awaiting_approval", session_file=path)
        runs.set_state(con, rid, status="stopped", root_session=path)
        opener = AsyncMock()
        monkeypatch.setattr(platform_session, "open_session", opener)

        with pytest.raises(RuntimeError, match="original Last Order session.*missing"):
            await workflow.run(con, {}, None, run_id=rid, resume=True)

        opener.assert_not_awaited()
        assert runs.get(con, rid)["status"] == "stopped" and runs.get(con, rid)["root_session"] == path
        assert runs.current_plan(con, rid, root["id"])[1]["tool_call_id"] == "original"


async def test_preassigned_plan_binds_a_readable_session_before_the_first_model_turn(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from misaka.core.research import window
    from misaka.core.session_manager import SessionManager, loadEntriesFromFile

    monkeypatch.setattr(repo, "enabled", lambda *a: False)
    cfg = dict(current_config(), db=str(tmp_path / "board.db"))
    with closing(tasks.connect(cfg["db"])) as con:
        run = runs.create(con, workspace=str(tmp_path), question="Ready at startup")
        rid = run["id"]
        node = runs.root(con, rid)
        runs.record_action(con, run, node, "plan", {"status": "ready"}, session_file=None, tool_call_id="seed")
        manager = SessionManager.create(str(tmp_path), str(tmp_path / "sessions"))
        manager.attachWriter()
        session = SimpleNamespace(sessionManager=manager)
        async def opened(*args, **kwargs):
            return None, session, None

        class Bound(Exception):
            pass

        saved_state = runs.set_state
        def before_state(db, run_id, **state):
            if state.get("root_session"):
                entries = loadEntriesFromFile(state["root_session"], strict=True)
                assert entries[0]["id"] == manager.getSessionId()
                assert manager.flushed
                raise Bound()
            return saved_state(db, run_id, **state)
        async def close():
            pass
        monkeypatch.setattr(platform_session, "open_session", opened)
        monkeypatch.setattr(window, "WindowLO", lambda *a, **kw: SimpleNamespace(
            close=close, session_file=manager.getSessionFile()))
        monkeypatch.setattr(runs, "set_state", before_state)
        monkeypatch.setattr(runs, "check_owner", lambda *a, **kw: None)
        try:
            with pytest.raises(Bound):
                async with window.node_session(con, cfg, run, node):
                    pytest.fail("The root should have been bound first")
        finally:
            manager.closeWriter()


async def test_first_window_write_cannot_overwrite_a_concurrent_message(tmp_path, monkeypatch):
    import asyncio
    import threading
    from types import SimpleNamespace

    from misaka.core import session_manager
    from misaka.core.research import window

    manager = session_manager.SessionManager.create(str(tmp_path), str(tmp_path / "sessions"))
    manager.attachWriter()
    loop = asyncio.get_running_loop()
    owner = threading.get_ident()
    saved = threading.Event()
    write = session_manager.atomic.write_text
    def deliver():
        manager.appendMessage({"role": "user", "content": "arrived", "timestamp": 1})
        saved.set()

    def between_snapshot_and_replace(*args, **kwargs):
        monkeypatch.setattr(session_manager.atomic, "write_text", write)
        loop.call_soon_threadsafe(deliver)
        if owner != threading.get_ident():
            assert saved.wait(3)
        return write(*args, **kwargs)

    monkeypatch.setattr(session_manager.atomic, "write_text", between_snapshot_and_replace)
    try:
        await window.persist_window(SimpleNamespace(sessionManager=manager))
        await asyncio.sleep(0)
        assert saved.is_set()
        stored = session_manager.loadEntriesFromFile(manager.getSessionFile(), strict=True)
        assert [entry["type"] for entry in stored] == ["session", "message"]
        assert stored[-1]["id"] == manager.getLeafId()
    finally:
        manager.closeWriter()
