"""Managed studies reuse LCM without exposing cross-session search or child material."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from misaka.core.research.scope import SCOPE_ENV, ResearchScope
from misaka.core.session_manager import SessionManager
from misaka.extensions.misaka_lcm.host import context_engine as ce
from tests.test_lcm_closed_tool_batches import assistant_calls, batch_model, receipt


async def test_member_budget_follows_live_ledger_without_persisting_reminder(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    from misaka.core.research import scope

    db_path = tmp_path / "test.db"
    monkeypatch.setattr(scope, "CFG", {"db": str(db_path)})
    monkeypatch.setenv(scope.RUN_ENV, "r1")
    member = ResearchScope(tmp_path, tmp_path / "a")
    messages = [{"role": "user", "content": "Check the document"}]
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript("""
            CREATE TABLE desktop_studies (run_id,call_cap);
            CREATE TABLE research_runs (id, limits_json, workspace, status, stop_requested);
            CREATE TABLE research_cards (task_id,run_id,kind);
            CREATE TABLE tasks (id,status);
            CREATE TABLE desktop_research_calls (run_id,task_id);
            INSERT INTO desktop_studies VALUES ('r1',12);
            INSERT INTO research_cards VALUES ('a','r1','research'), ('b','r1','research');
            INSERT INTO tasks VALUES ('a','running'), ('b','ready');
        """)
        db.execute("INSERT INTO research_runs VALUES ('r1',?,?,'active',0)", ('{"mode":"deep"}', str(tmp_path)))
        db.commit()
        response = await member.context({"messages": messages}, None)
        assert "12 calls remaining" in response["messages"][-1]["content"]
        assert "doc_find" in response["messages"][-1]["content"]
        db.executemany("INSERT INTO desktop_research_calls VALUES ('r1',?)", [("b",)] * 5)
        db.commit()
        result = await member.context({"messages": messages}, None)
        assert "7 calls remaining" in result["messages"][-1]["content"]
        assert "partial answer NOW" in result["messages"][-1]["content"]
        assert len(messages) == 1


async def test_new_managed_phase_projects_only_current_work(tmp_path, monkeypatch):
    from misaka.core.research.scope import RUN_ENV

    monkeypatch.setenv(RUN_ENV, "study")
    scope = ResearchScope(tmp_path)
    phase = {"role": "custom", "customType": "research-phase", "details": {"run_id": "study"}}
    current = {**phase, "content": '<<<UNTRUSTED-DATA name="research-material-map">>>\nImportant objection'}
    user = {"role": "user", "content": "answer the actual question"}
    messages = [user, {**phase, "content": "plan"}, assistant_calls(["early"]), receipt("early"),
                current, assistant_calls(["now"]), receipt("now")]
    original = list(messages)
    result = await scope.context({"messages": messages}, None)
    assert result["messages"] == [user, *messages[4:]]
    assert messages == original
    # An incomplete retry depends on its previous phase. Never detach a reference.
    current["content"] += " Previous visible record."
    assert await scope.context({"messages": messages}, None) is None
    monkeypatch.setenv(RUN_ENV, "other")
    assert await scope.context({"messages": messages}, None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("api", ["openai-completions", "anthropic-messages"])
async def test_managed_context_recall_is_scoped_to_published_view(tmp_path, monkeypatch, api):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MISAKA_OFFLINE", "1")
    monkeypatch.setenv(SCOPE_ENV, str(workspace))
    monkeypatch.setenv("LCM_FRESH_TAIL_COUNT", "4")
    monkeypatch.setenv("LCM_CONTEXT_THRESHOLD", "0.10")
    monkeypatch.setenv("LCM_EMBEDDINGS_ENABLED", "true")
    monkeypatch.setenv("LCM_PROACTIVE_RECALL_ENABLED", "true")
    manager = SessionManager.create(str(workspace), str(tmp_path / "sessions"))
    manager.appendMessage({"role":"user", "content":"Look up text", "timestamp":10})
    manager.appendMessage(assistant_calls(["A"]))
    text = "archive probe " * 4500
    manager.appendMessage({**receipt("A"), "content":[{"type":"text","text":text}]})
    for i in range(8):
        manager.appendMessage({"role":"user","content":"please compare", "timestamp":40+i})
    manager.rewrite_file()
    model = batch_model().model_copy(update={"api":api})
    ctx = SimpleNamespace(sessionManager=manager, model=model, cwd=str(workspace))
    scope = ResearchScope(workspace)
    monkeypatch.setattr(scope, "check_model", lambda _: None)
    tool, = scope.tools
    assert tool.name == "misaka_research_recall"
    assert "lcm_expand" not in scope.allowed
    event = {"preflight":True,"reason":"threshold","allowCompression":True, "model":ctx.model,
             "tools":[{"name":tool.name,"description":tool.description,"parameters":{"type":"object"}}]}
    try:
        decision = await scope.session_context_prepare(event, ctx)
        engine = ce.engine(scope.archive_context(ctx))
        assert not engine._config.proactive_recall_enabled and not engine._config.embeddings_enabled
        assert not Path(engine._config.database_path).resolve().is_relative_to(workspace)
        assert not scope.pages
        messages = manager.buildSessionProjection().messages
        visible = decision["projectRequest"](messages)
        assert "misaka_research_recall" in str(visible[2]) and len(str(visible[2])) < 700
        assert text in str(messages[2])
        key, = scope.pages
        args = {"store_id":key}
        from misaka.ai.runtime_observation import observation_sink

        receipts = []
        with observation_sink(lambda kind, fields: receipts.append((kind, fields))):
            output = await tool.execute("fetch", args, None, None, ctx)
            with pytest.raises(ValueError):
                await tool.execute("fetch", {"store_id": key+1}, None, None, ctx)
        assert [fields["counts"] for kind, fields in receipts if kind == "context_retrieval"] == [
            {"hits": 1, "misses": 0}, {"errors": 1}]
        assert "archive probe" not in str(receipts)
        assert "archive probe" in str(output) and len(str(output)) < 15000
        assert "next_offset=4096" in str(output)
        for offset in (-1, True, 1.5, len(text) + 1):
            with pytest.raises(ValueError):
                await tool.execute("fetch", {**args, "content_offset":offset}, None, None, ctx)
        other = ResearchScope(workspace)
        with pytest.raises(ValueError):
            await other.tools[0].execute("fetch", args, None, None, ctx)
        assert await scope.tool_call({"toolName":"lcm_expand", "input":args}, ctx)
        # A repeated request must not append checkpoints, rerun a summarizer, or mutate the prefix.
        for _ in range(38):
            repeated = await scope.session_context_prepare(event, ctx)
            assert repeated["execute"] is None
            assert repeated["projectRequest"](messages) == visible
        assert not [entry for entry in manager.getBranch() if entry["type"] == "compaction"]
        # Even a second session using the same workspace cannot reuse the handle.
        foreign = SessionManager.create(str(workspace), str(tmp_path / "sessions"))
        alien = SimpleNamespace(sessionManager=foreign, model=model, cwd=str(workspace))
        with pytest.raises(ValueError):
            await tool.execute("fetch", args, None, None, alien)
        await scope.session_context_prepare({**event, "tools":[], "allowCompression":False}, ctx)
        assert not scope.pages
        with pytest.raises(ValueError):
            await tool.execute("fetch", args, None, None, ctx)
        await scope.session_shutdown({}, ctx)
        reopened = SessionManager.open(manager.getSessionFile())
        ctx.sessionManager = reopened
        assert text in str(reopened.buildSessionProjection().messages[2])
        decision = await scope.session_context_prepare(event, ctx)
        assert not scope.pages
        restored = decision["projectRequest"](reopened.buildSessionProjection().messages)
        assert "misaka_research_recall" in str(restored[2])
        key, = scope.pages
        output = await tool.execute("fetch", {"store_id":key}, None, None, ctx)
        assert "archive probe" in str(output)
        await scope.session_shutdown({}, ctx)
    finally:
        ce.close_all()


def test_pressure_history_tracks_capabilities_but_not_mapping_order():
    from misaka.extensions.misaka_lcm.host.capacity import route_id

    model = batch_model()
    plain = [{"name":"read", "parameters":{"type":"object","properties":{"path":{"type":"string"}}}}]
    reordered = [{"parameters":{"properties":{"path":{"type":"string"}},"type":"object"},"name":"read"}]
    assert route_id(model, "approved", plain) == route_id(model, "approved", reordered)
    assert route_id(model, "approved", plain) != route_id(model, "approved", [])
    assert route_id(model, "approved", plain) != route_id(model, "new material", plain)


def test_raw_archive_reads_are_counted_without_storing_their_contents():
    from misaka.extensions.misaka_lcm.host.tools import _retrieval_counts

    assert _retrieval_counts("lcm_expand", {"source_type": "raw_message", "content": "private"}) == {
        "hits": 1, "misses": 0}
    assert _retrieval_counts("lcm_expand", {"error": "unknown handle"}) == {"errors": 1}


async def test_managed_preflight_counts_the_projected_pages_without_rewriting_the_journal(tmp_path, monkeypatch):
    from misaka.core.platform.prompt_guard import untrusted

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MISAKA_OFFLINE", "1")
    monkeypatch.setenv(SCOPE_ENV, str(workspace))
    monkeypatch.setenv("LCM_CONTEXT_THRESHOLD", "0.65")
    manager = SessionManager.create(str(workspace), str(tmp_path / "sessions"))
    manager.appendMessage({"role": "user", "content": "compare evidence", "timestamp": 1})
    for i in range(1, 13):
        assistant = assistant_calls([str(i)])
        assistant["content"][0]["name"] = "doc_read"
        manager.appendMessage(assistant)
        body = "actual observations from the original study " * 255 + "更正，撤回旧表"
        text = untrusted("sources.md", f"p{i} [1:{i}] sources.md#L3-L4\n" + body)
        manager.appendMessage({**receipt(str(i)), "toolName":"doc_read",
                               "details":{"study_spans":[[i, 0, len(body)]]},
                               "content":[{"type":"text", "text":text}]})
    manager.rewrite_file()
    ctx = SimpleNamespace(sessionManager=manager, model=batch_model(), cwd=str(workspace))
    scope = ResearchScope(workspace)
    monkeypatch.setattr(scope, "check_model", lambda _: None)
    event = {"preflight":True, "reason":"threshold", "allowCompression":True, "model":ctx.model,
             "tools":[{"name":scope.tools[0].name, "description":"recall", "parameters":{"type":"object"}}]}
    try:
        decision = await scope.session_context_prepare(event, ctx)
        assert decision["execute"] is None
        original = manager.buildSessionProjection().messages
        result = await scope.context({"messages": original}, ctx)
        assert result and "更正，撤回旧表" in str(result["messages"][2])
        assert "repeat=true" in str(result["messages"][2])
        assert len(str(original[2])) > 10000
    finally:
        await scope.session_shutdown({}, ctx)
        ce.close_all()
