"""Actual Last Order session and agent loop, replacing only the provider boundary."""
from pathlib import Path

import pytest

from misaka.ai.types import TextContent, ToolCall
from misaka.core.extensions.types import ToolDefinition
from misaka.core.research import planner, window
from misaka.core.research.scope import SCOPE_ENV
from misaka.utils.values import read_field
from tests.test_pi_150_port import _chat, _last_order
from tests.test_prompt_assembly_integration import (
    prompt_home,  # noqa: F401 - pytest fixture
)
from tests.test_tool_search import _assistant, _scripted

ASSIGN = "misaka_research_assign"
REPORT = "misaka_research_report"


async def drive(home, monkeypatch, turns, *, managed=True, drafting=False, stop=False, rejected=()):
    manager = _chat(home)
    session = await _last_order(home, "planner", manager, workflow=True)
    owner = window.WindowLO(session, lambda: None, describe=dict, headless=True)
    if managed:
        monkeypatch.setenv(SCOPE_ENV, str(home / "workspace"))
    else:
        monkeypatch.delenv(SCOPE_ENV, raising=False)
    executed, guard_calls, requests = [], [], []
    previous = session.agent.finishTurn

    async def guard(turn, signal=None):
        guard_calls.append(turn.message.stopReason)
        decision = await previous(turn, signal)
        if stop:
            from misaka.agent.types import AgentTurnDecision
            return AgentTurnDecision(action="end")
        return decision

    async def execute(call_id, *_args):
        executed.append(call_id)
        if call_id in rejected:
            raise ValueError("Missing assignment fields")
        return {"content": [{"type": "text", "text": "ok"}], "details": {}}

    def reply(index, reason, names):
        calls = [ToolCall(id=f"c{index}-{n}", name=name, arguments={}) for n, name in enumerate(names)]
        return _assistant([TextContent(text=f"part {index}"), *calls], reason)

    scripted = _scripted([reply(i, reason, names) for i, (reason, names) in enumerate(turns)]
                         + [_assistant([TextContent(text="unexpected extra request")])])

    def stream(*args, **kwargs):
        requests.append(1)
        return scripted(*args, **kwargs)

    session.agent.finishTurn = guard
    session.agent.streamFunction = stream
    tools = [ToolDefinition(name=name, label=name, description=name, execute=execute,
                            parameters={"type": "object", "properties": {}}) for name in (ASSIGN, REPORT)]
    try:
        _, text, error = await owner._execute_turn("Study", {
            "session_dir": str(Path(manager.sessionFile).parent), "extra_tools": tools,
            "continue_truncated": True, "drafting": drafting})
        assert session.agent.finishTurn is guard
        receipts = [m for m in session.messages if read_field(m, "role") == "toolResult"]
        return text, error, len(requests), executed, guard_calls, receipts
    finally:
        await owner.close()
        session.dispose()


async def test_managed_dispatch_stops_after_two_rejected_batches(prompt_home, monkeypatch):  # noqa: F811
    response = await drive(prompt_home, monkeypatch, [("toolUse", [ASSIGN])] * 3,
                           rejected={"c0-0", "c1-0"})
    assert "连续两次未通过提交检查" in response[1] and response[2] == 2


@pytest.mark.parametrize("drafting", [False, True])
async def test_second_cut_stops_before_third_request(prompt_home, monkeypatch, drafting):  # noqa: F811
    text, error, count, executed, guards, receipts = await drive(prompt_home, monkeypatch, [
        ("length", [ASSIGN, REPORT]), ("length", [ASSIGN])], drafting=drafting)
    assert count == 2 and guards == ["length", "length"]
    assert not executed and not text
    assert error and ASSIGN in error and "拆分" in error and not planner.missed_command(error)
    assert [r.toolCallId for r in receipts] == ["c0-0", "c0-1", "c1-0"]
    assert all(r.isError for r in receipts)
    assert "append" in receipts[0].content[0].text and "small" in receipts[0].content[0].text
    assert "not executed" in receipts[-1].content[0].text


async def test_single_cut_success_resets_guard(prompt_home, monkeypatch):  # noqa: F811
    text, error, count, executed, _, receipts = await drive(prompt_home, monkeypatch, [
        ("length", [ASSIGN]), ("toolUse", [ASSIGN]), ("length", [ASSIGN]), ("stop", [])])
    assert (text, error, count, executed) == ("part 3", None, 4, ["c1-0"])
    assert [r.isError for r in receipts] == [True, False, True]


async def test_unmanaged_keeps_original_tool_recovery(prompt_home, monkeypatch):  # noqa: F811
    text, error, count, executed, _, receipts = await drive(prompt_home, monkeypatch, [
        ("length", [ASSIGN]), ("length", [ASSIGN]), ("stop", [])], managed=False)
    assert (text, error, count, executed) == ("part 2", None, 3, [])
    assert "Re-issue" in receipts[0].content[0].text


async def test_existing_turn_stop_still_wins(prompt_home, monkeypatch):  # noqa: F811
    _, error, count, executed, guards, receipts = await drive(prompt_home, monkeypatch, [
        ("length", [ASSIGN]), ("stop", [])], stop=True)
    assert count == 1 and guards == ["length"] and not executed
    assert len(receipts) == 1 and error and not planner.missed_command(error)


async def test_different_tools_do_not_count_as_a_repeat(prompt_home, monkeypatch):  # noqa: F811
    text, error, count, executed, _, receipts = await drive(prompt_home, monkeypatch, [
        ("length", [ASSIGN]), ("length", [REPORT]), ("stop", [])])
    assert (text, error, count, executed) == ("part 2", None, 3, [])
    assert len(receipts) == 2 and all(row.isError for row in receipts)


async def test_managed_text_cut_still_continues(prompt_home, monkeypatch):  # noqa: F811
    text, error, count, executed, _, receipts = await drive(prompt_home, monkeypatch, [
        ("length", []), ("stop", [])])
    assert (text, error, count, executed, receipts) == ("part 0\npart 1", None, 2, [], [])


@pytest.mark.parametrize("split", [False, True, "cut", "unsolicited"])
async def test_last_root_call_is_plain_manuscript_even_after_a_read(prompt_home, monkeypatch, split):  # noqa: F811
    from contextlib import closing
    from types import SimpleNamespace

    from misaka.ai.utils.transcript import getCurrentTools
    from misaka.core.research import commands, drafts, runs, scope
    from misaka.serve import research_store as store

    manager = _chat(prompt_home)
    session = await _last_order(prompt_home, "planner", manager, workflow=True)
    owner = window.WindowLO(session, lambda: None, describe=dict, headless=True)
    prior = session.agent.prepareRequest
    with closing(store.connect()) as con:
        root = prompt_home / "workspace"
        run = runs.create(con, workspace=root, question="原页有何更正？", limits={"mode": "deep"})
        rid = run["id"]
        monkeypatch.setenv(scope.SCOPE_ENV, str(root))
        monkeypatch.setenv(scope.RUN_ENV, rid)
        grant = SimpleNamespace(workspaceId="wid", sourceIds=[], question=run["question"])
        store.bind(con, root, run, grant, {"model": "fixture/local", "sisterModels": {}}, 2)
        path = manager.getSessionFile()
        runs.set_state(con, rid, phase="active", root_session=path)
        runs.set_node(con, runs.root(con, rid)["id"], status="synthesizing", session_file=path)
        run, node = runs.get(con, rid), runs.root(con, rid)
        draft = drafts.Draft(con, rid, node["id"], "synthesis:1:1:closeout")
        prefix = "原表 [1:1]。\n" if split else ""
        if split == "cut":
            prefix = "前文。" + "已有段落中的限定 " * 9
            draft.save_cut(prefix, proposer={})
        elif split:
            draft.apply(drafts.ReportText(markdown=prefix, base_version=0, final=False), proposer={})
        writer = drafts.StreamWriter(draft, run, path, node)
        report = commands.report_tool(con, run, description="save", model=drafts.ReportText,
                                      node=node, key=draft.key, session_file=path, reply=lambda _: "OK", draft=draft)
        reads = []

        async def read(call_id, *_args):
            reads.append(call_id)
            con.execute("INSERT INTO desktop_research_calls VALUES (?,?,?,?,1,'pid','confirmed')",
                        (rid, 1, rid, "fixture/local"))
            return {"content":[{"type":"text","text":"更正，原表作废 [1:3]"}], "details":{}}

        probe = ToolDefinition(name="doc_find", label="test", description="find", execute=read,
                               parameters={"type":"object","properties":{}})
        seen = []

        def inspect(context):
            tail = [m.content for m in context.messages[-3:] if m.role != "system"]
            seen.append(([tool.name for tool in getCurrentTools(context.messages)], str(tail)))
            if len(seen) == 1:
                return _assistant([ToolCall(id="read", name="doc_find", arguments={})], "toolUse")
            if split == "unsolicited":
                return _assistant([ToolCall(id="late", name="doc_find", arguments={})], "toolUse")
            echo = prefix[-45:] if split == "cut" else ""
            return _assistant([TextContent(text=echo + "更正见 [1:3]。")])

        transform = session.agent.transformContext

        async def checkpoint(messages, signal=None):
            # Preflight can rebuild from the journal and discard transient messages.
            if split:
                messages = list(manager.buildSessionProjection().messages)
            return await transform(messages, signal)

        session.agent.transformContext = checkpoint
        session.agent.streamFunction = _scripted([inspect, inspect])
        try:
            _, text, error = await owner._execute_turn("Study", {
                "session_dir": str(Path(path).parent), "extra_tools": [probe, report], "usage_task_id":rid,
                "continue_truncated": True, "drafting": True, "save_cut":writer})
            assert len(seen) == 2 and reads == ["read"] and "doc_find" in seen[0][0]
            assert seen[1][0] == [] and "manuscript" in seen[1][1]
            assert session.agent.prepareRequest is prior
            saved = runs.action(con, rid, node["id"], draft.key)
            if split == "unsolicited":
                assert "未执行" in error and not text and not saved
                assert draft.text(draft.entries()) == prefix
                return
            assert not error and text and "更正" in text
            assert saved["payload"]["markdown"] == prefix + "更正见 [1:3]。"
            assert session.agent.transformContext is checkpoint
            with closing(store.connect()) as reopened:
                assert drafts.working_text(reopened, rid, node["id"]) == saved["payload"]["markdown"]
        finally:
            await owner.close()
            session.dispose()
