"""Research output capped before a tool call, and durable delivery across restarts."""
import asyncio
import hashlib
import json
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_research_node_routine
from test_research_truncation_continuation import _reply, _window

from misaka.core import graph
from misaka.core.network import dispatch, todo, worker
from misaka.core.platform import cards, tasks
from misaka.core.research import drafts, report, runs, workflow

lab = test_research_node_routine.lab
CFG = {"roles_root": "/roles", "provider": "p", "default_model": "m"}


def test_stream_preview_reopens_without_sealing_or_overwriting_a_section(lab):
    run, root = lab.run, lab.root
    draft = drafts.Draft(lab.con, run["id"], root["id"], "draft")
    writer = drafts.StreamWriter(draft, run, run["root_session"])

    def send(kind, delta):
        writer.observe({"type": "message_update", "assistantMessageEvent": {"type": kind, "delta": delta}})

    send("thinking_delta", "private")
    assert drafts.working_text(lab.con, run["id"], root["id"]) == ""
    send("text_delta", "正文一")
    send("text_delta", "，尚未完成。")
    writer.flush()
    with closing(tasks.connect(str(lab.tmp / "board.db"))) as con:
        assert drafts.working_text(con, run["id"], root["id"]) == "正文一，尚未完成。"
        reopened = drafts.Draft(con, run["id"], root["id"], "draft")
        assert not reopened.entries() and "正文一" in reopened.hint()
        assert not runs.action(con, run["id"], root["id"], "draft")
    assert writer("正文一，尚未完成。")
    assert len(draft.entries()) == 1
    assert drafts.working_text(lab.con, run["id"], root["id"]) == "正文一，尚未完成。"
    assert "Interrupted" not in draft.hint()


def test_unfinished_report_arguments_are_preview_only(lab):
    run, root = lab.run, lab.root
    draft = drafts.Draft(lab.con, run["id"], root["id"], "draft")
    writer = drafts.StreamWriter(draft, run, run["root_session"])
    writer.observe({"type": "message_update", "assistantMessageEvent": {
        "type": "toolcall_delta", "contentIndex": 0, "delta": "一段未提交的正文",
        "partial": {"content": [{"name": drafts.TOOL, "arguments": {"markdown": "一段未提交的正文"}}]},
    }})
    assert drafts.working_text(lab.con, run["id"], root["id"]) == "一段未提交的正文"
    assert not draft.entries()
    assert not runs.action(lab.con, run["id"], root["id"], "draft")


def test_continuation_keeps_code_indentation_and_does_not_repeat_long_echo():
    text = "An already written explanation with the source [1:2].\n```python\nif data:\n"
    assert drafts.continue_text(text, text[-40:] + "    n = len(data)") == text + "    n = len(data)"


async def test_native_window_continues_a_split_table_without_inserting_a_line(lab):
    run, root = lab.run, lab.root
    folder = Path(run["root_session"]).parent
    prefix = "| 人数 |\n|---|\n| 1"
    tail = "00 |\n"
    window, sent = _window(folder, [_reply(prefix, "length"), _reply(tail, "stop")])
    draft = drafts.Draft(lab.con, run["id"], root["id"], "draft")
    try:
        _, answer, error = await window._execute_turn(
            "table", {"session_dir": str(folder), "drafting": True, "continue_truncated": True,
                      "save_cut": drafts.StreamWriter(draft, run, run["root_session"])})
    finally:
        await window.close()
    assert not error and len(sent) == 2
    assert answer == prefix + tail
    assert draft.text(draft.entries()) == prefix


def test_native_preview_cannot_be_written_by_a_stale_driver(lab):
    draft = drafts.Draft(lab.con, lab.run["id"], lab.root["id"], "draft")
    writer = drafts.StreamWriter(draft, dict(lab.run, driver_lock="stale"), lab.run["root_session"])
    with pytest.raises(ValueError, match="superseded"):
        writer.observe({"type": "message_update",
                        "assistantMessageEvent": {"type": "text_delta", "delta": "old"}})
    assert not drafts.working_text(lab.con, lab.run["id"], lab.root["id"])


async def _card(lab):
    spec = runs.current_plan(lab.con, lab.run["id"], lab.root["id"])[1]["payload"]["tasks"][0]
    ids = await workflow._submit_tasks(lab.con, lab.run, lab.root, [spec], kind="research")
    return ids[spec["local_id"]]


def _claim(lab, con, tid, lock):
    assert tasks.claim(con, tid, lock)
    row = tasks.get(con, tid)
    for name, value in {"DB": lab.tmp / "board.db", "TASK_ID": tid, "CLAIM_LOCK": lock,
                        "GENERATION": row["generation"]}.items():
        lab.monkeypatch.setenv("MISAKA_USAGE_" + name, str(value))
    worker.record_output_baseline(con, row)
    task = {**dict(row), **worker.card_extras(con, row)}
    _, assembly, prompt, _ = worker.card_session_setup(
        task, str(lab.tmp), str(lab.tmp / "profiles" / row["assignee"]), "p", "m")
    part = next(part for part in assembly.parts if isinstance(part, todo.TodoPart))
    part._con = con
    sent = []
    part.attach(SimpleNamespace(moments=SimpleNamespace(send_message=lambda m, _: sent.append(m["content"])),
                                model={"contextWindow": 128000}, getActiveToolNames=lambda: [report.REPORT_TOOL]))
    return part, assembly, prompt, sent


def _tool(tools, name):
    return next(item for item in tools if item.name == name)


async def _turn(part, reply):
    await part.agent_end({"messages": [reply]})
    await part.agent_settled()


async def test_submit_cited_text_with_objection_without_retyping_the_file(lab):
    from test_card_completion import _terminal_end

    tid = await _card(lab)
    part, _, prompt, _ = _claim(lab, lab.con, tid, "lease")
    complete = _tool(part.tools, "misaka_card_complete")
    assert "misaka_card_complete(text=" in prompt
    text = "The original reports were compiled before the reform [2:3]."
    item = {"claim": "start", "evidence": "1992 [2:3]", "impact": "predates reform",
            "minimal_check": "verify date", "change_condition": "revised edition"}
    reply = await complete.execute("complete", {"text": text, "objections": [item]}, None, None, None)
    assert reply["terminate"]
    target = Path(tasks.get(lab.con, tid)["output_dir"], "fiscal.md")
    assert target.read_text(encoding="utf-8") == text
    with pytest.raises(ValueError):
        await complete.execute("changed", {"text":"changed"}, None, None, None)
    await part.agent_end(_terminal_end())
    await part.agent_settled()
    row = tasks.get(lab.con, tid)
    assert row["status"] == "done"
    payload = json.loads(tasks.latest_payload(lab.con, tid, "submitted"))
    assert payload["objections"][0]["evidence"] == item["evidence"]
    assert payload["summary"] == text
    assert payload["findings"] == []
    assert payload["candidate_passages"] == [{"line": 1, "citations": ["[2:3]"]}]
    assert target.read_text(encoding="utf-8") == text


async def test_member_can_explicitly_submit_previous_complete_prose_without_reprinting(lab):
    from test_card_completion import _terminal_end

    tid = await _card(lab)
    part, _, _, _ = _claim(lab, lab.con, tid, "lease")
    complete = _tool(part.tools, "misaka_card_complete")
    target = Path(tasks.get(lab.con, tid)["output_dir"], "fiscal.md")
    confirm = {"use_last_reply": True}
    for stop, blocks in [("length", [{"type":"text", "text":"partial"}]),
                         ("stop", [{"type":"text", "text":"text"}, {"type":"toolCall"}])]:
        await part.agent_end({"messages":[{"role":"assistant", "stopReason":stop, "content":blocks}]})
        with pytest.raises(ValueError, match="No eligible"):
            await complete.execute("cut", confirm, None, None, None)
    text = "记录有缺，无法复算 [1:1]。"
    await part.agent_end({"messages":[{"role":"assistant", "stopReason":"stop", "content":[
        {"type":"thinking", "thinking":"private"}, {"type":"text", "text":text}]}]})
    assert not target.exists()
    await part.agent_start()
    assert (await complete.execute("complete", confirm, None, None, None))["terminate"]
    await part.agent_end(_terminal_end())
    await part.agent_settled()
    assert tasks.get(lab.con, tid)["status"] == "done"
    assert target.read_text("utf8") == text


async def test_member_can_send_sections_without_a_separate_log_or_file(lab):
    from test_card_completion import _terminal_end

    tid = await _card(lab)
    part, _, _, _ = _claim(lab, lab.con, tid, "lease")
    complete = _tool(part.tools, "misaka_card_complete")
    target = Path(tasks.get(lab.con, tid)["output_dir"], "fiscal.md")
    first = {"text": "甲 [1:2]\n", "more": True}
    for call in ["one", "duplicate"]:
        ack = await complete.execute(call, first, None, None, None)
        assert not ack.get("terminate") and ack["details"]["version"] == 1
        assert not target.exists() and not tasks.latest_payload(lab.con, tid, "submitted")
    with pytest.raises(ValueError, match="version 1"):
        await complete.execute("stale", {"text": "乙", "base_version": 0}, None, None, None)
    ack = await complete.execute("complete", {"text": "但另一表反驳 [2:1]", "base_version": 1}, None, None, None)
    assert ack["terminate"]
    await part.agent_end(_terminal_end())
    await part.agent_settled()
    assert tasks.get(lab.con, tid)["status"] == "done"
    assert target.read_text("utf8") == "甲 [1:2]\n但另一表反驳 [2:1]"
    payload = json.loads(tasks.latest_payload(lab.con, tid, "submitted"))
    assert [row["line"] for row in payload["candidate_passages"]] == [1, 2]


async def test_ninth_line_can_reverse_the_first_eight_in_a_short_handoff(lab):
    from test_card_completion import _terminal_end

    from misaka.core.research import planner

    tid = await _card(lab)
    part, _, _, _ = _claim(lab, lab.con, tid, "lease")
    complete = _tool(part.tools, "misaka_card_complete")
    text = "".join(f"档案中列有女工姓名{'甲'*61} [1:{i}]\n" for i in range(1,9)) + "反证：统计样本仅有白班记录 [1:9]"
    await complete.execute("complete", {"text": text}, None, None, None)
    await part.agent_end(_terminal_end())
    await part.agent_settled()
    workflow.settle_done_tasks(lab.con, run_id=lab.run["id"])
    lab.monkeypatch.setenv("MISAKA_MANAGED_RESEARCH_RUN", lab.run["id"])
    handoff, = planner.task_sources(lab.con, lab.run, [tasks.get(lab.con, tid)])
    assert "反证" not in handoff["summary"]
    assert handoff["unverified_citation_lines"][0]["line"] == 9
    assert "仅有白班" in handoff["unverified_citation_lines"][0]["qualification"]
    assert "fiscal.md" in handoff["lookup"]
    assert handoff["cited_line_count"] == 9


async def test_six_capped_table_replies_reopen_from_the_last_saved_version(lab):
    """The measurement card and its runner stop with no call made on any capped reply."""
    tid = await _card(lab)
    table = ["| Source | Estimate |\n|---|---|\n"] + [f"| source {i} | {i} |\n" * 400 for i in range(1, 6)]
    part, _, _, sent = _claim(lab, lab.con, tid, "lease-1")
    target = Path(tasks.get(lab.con, tid)["output_dir"], "fiscal.md")
    for section in table[:3]:
        await _turn(part, _reply(section, "length"))
        assert tasks.get(lab.con, tid)["status"] == "running"
    assert "version 3" in sent[-1]
    assert not target.exists() and not runs.artifacts(lab.con, lab.run["id"], task_id=tid)
    assert tasks.mark_stopped(lab.con, tid, generation=1, claim_lock="lease-1")
    with closing(tasks.connect(str(lab.tmp / "board.db"))) as con:
        runs.resume(con, lab.run["id"], driver_lock=lab.run["driver_lock"])
        part, assembly, _, sent = _claim(lab, con, tid, "lease-2")
        assert tasks.get(con, tid)["generation"] == 2
        tool = _tool(assembly.custom_tools, report.REPORT_TOOL)
        status = await tool.execute("status", {}, None, None, None)
        assert status["details"]["version"] == 3
        assert "version 3" in " ".join(tool.promptGuidelines)
        for section in table[3:]:
            await _turn(part, _reply(section, "length"))
        assert "version 6" in sent[-1] and not target.exists()
        assert tasks.latest_payload(con, tid, "submitted") is None
        with pytest.raises(ValueError, match="version"):
            await tool.execute("stale", {"base_version": 3, "markdown": "stale", "final": True}, None, None, None)
        last = {"base_version": 6, "markdown": "\n## Sources\n- records.md\n", "final": True}
        for call in ("finish", "retry"):
            await tool.execute(call, last, None, None, None)
        expected = ("".join(table) + last["markdown"]).encode()
        assert target.read_bytes() == expected and tasks.latest_payload(con, tid, "submitted") is None
        complete = _tool(part.tools, "misaka_card_complete")
        await complete.execute("done", {"summary": "measured"}, None, None, None)
        await _turn(part, _reply("measured", "stop"))
        await part.agent_settled()
        for _ in range(2):
            workflow.settle_done_tasks(con, run_id=lab.run["id"])
        assert tasks.get(con, tid)["status"] == "done"
        rows = con.execute("SELECT kind FROM events WHERE task_id=? AND kind IN "
                           "('submitted','research_v2_settled') ORDER BY id", (tid,)).fetchall()
        assert [row["kind"] for row in rows] == ["submitted", "research_v2_settled"]
        assert con.execute("SELECT count(*) FROM events WHERE task_id=? AND kind='artifact_written'",
                           (tid,)).fetchone()[0] == 1
        [artifact] = runs.artifacts(con, lab.run["id"], task_id=tid)
        assert artifact["sha256"] == hashlib.sha256(expected).hexdigest()
        assert runs.artifact_text(artifact) == expected.decode()


def test_unfinished_report_survives_restart_without_becoming_a_draft(lab):
    ctx = SimpleNamespace(sessionManager=SimpleNamespace(sessionFile=lab.run["root_session"]))
    calls = []
    key = "draft"

    def write(_profile, prompt, _provider, _model, **options):
        calls.append(prompt)
        tool = _tool(options["extra_tools"], report.REPORT_TOOL)
        if len(calls) == 1:
            asyncio.run(tool.execute("a", {"base_version": 0, "markdown": "first\n", "final": False},
                                     None, None, ctx))
            return None, "", "request aborted"
        assert "version 1" in prompt
        asyncio.run(tool.execute("b", {"base_version": 1, "markdown": "second", "final": True},
                                 None, None, ctx))
        return None, "status only", None

    def stage(con):
        return report._stage(con, lab.run, CFG, SimpleNamespace(run_llm_json=write), "report",
                             key=key, model=report.commands.ReportText, reply=lambda _: "accepted")
    with pytest.raises(RuntimeError, match="aborted"):
        stage(lab.con)
    assert runs.action(lab.con, lab.run["id"], lab.root["id"], key) is None
    with closing(tasks.connect(str(lab.tmp / "board.db"))) as con:
        payload = stage(con)
        assert stage(con) == payload and len(calls) == 2
        assert payload["markdown"] == "first\nsecond"
        assert report._save(con, lab.run, "draft", payload["markdown"])["sha256"] == hashlib.sha256(
            b"first\nsecond").hexdigest()


async def test_node_resume_reaches_review_only_after_its_saved_conclusion_is_finished(lab):
    con, run, root = lab.con, lab.run, lab.root
    tid = await _card(lab)
    con.execute("UPDATE tasks SET status='done' WHERE id=?", (tid,))
    cards.set_fields(str(lab.tmp), tid, status="done")
    tasks.add_event(con, tid, "submitted", {"summary": "measured"}, generation=1)
    runs.set_node(con, root["id"], status="synthesizing")

    class ReviewStarted(Exception):
        pass

    async def progress(event):
        if event["stage"] == "red_team":
            raise ReviewStarted

    async def expand(connection, caller):
        await workflow._expand_owned(connection, CFG, None, caller, run, root, context=None,
                                     tool_call_id="test", poll_seconds=0, progress=progress)

    bridge, _ = _window(Path(run["root_session"]).parent, [_reply("# Conclusion\n", "length"),
                                                         _reply("cut call", "length", tool=True)])
    active = []
    bridge.session.getActiveToolNames = lambda: [tool.name for tool in active]
    bridge.session.registerCustomTools = active.extend
    bridge.session.unregisterCustomTools = lambda _: active.clear()
    try:
        with pytest.raises(RuntimeError, match="output token limit"):
            await expand(con, bridge)
    finally:
        await bridge.close()
    assert not runs.artifacts(con, run["id"], kind="synthesis")

    def finish(_profile, prompt, _provider, _model, **options):
        assert "version 1" in prompt and "# Conclusion" in prompt and "cut call" not in prompt
        tool = _tool(options["extra_tools"], report.REPORT_TOOL)
        ctx = SimpleNamespace(sessionManager=SimpleNamespace(sessionFile=run["root_session"]))
        asyncio.run(tool.execute("finish", {"base_version": 1, "markdown": "Measured.", "final": True},
                                 None, None, ctx))
        return None, "short status", None

    with closing(tasks.connect(str(lab.tmp / "board.db"))) as reopened:
        with pytest.raises(ReviewStarted):
            await expand(reopened, SimpleNamespace(run_llm_json=finish))
        [row] = runs.artifacts(reopened, run["id"], kind="synthesis")
        assert runs.artifact_text(row) == "# Conclusion\nMeasured.\n"
        assert runs.node(reopened, root["id"])["status"] == "critiquing"


async def test_a_stale_attempt_or_an_interrupted_call_cannot_complete_a_card(lab):
    tid = await _card(lab)
    part, assembly, _, _ = _claim(lab, lab.con, tid, "lease-1")
    tool = _tool(assembly.custom_tools, report.REPORT_TOOL)
    start = {"base_version": 0, "markdown": "first\n", "final": False}
    await tool.execute("start", start, None, None, None)
    await _turn(part, _reply("partial args", "length", tool=True))
    assert (await tool.execute("status", {}, None, None, None))["details"]["version"] == 1
    row = tasks.get(lab.con, tid)
    target = Path(row["output_dir"], "fiscal.md")
    target.write_text("unrelated", encoding="utf-8")
    with pytest.raises(worker.IncompleteSubmission):
        await _tool(part.tools, "misaka_card_complete").execute("done", {"summary": "wrong"}, None, None, None)
    finish = {"base_version": 1, "markdown": "last", "final": True}
    with pytest.raises(ValueError, match="different content"):
        await tool.execute("finish", finish, None, None, None)
    assert (await tool.execute("status", {}, None, None, None))["details"]["version"] == 1
    assert tasks.back_to_ready(lab.con, tid, generation=1, claim_lock="lease-1")
    _claim(lab, lab.con, tid, "lease-2")
    with pytest.raises(ValueError, match="owns"):
        await tool.execute("stale", finish, None, None, None)
    assert target.read_text() == "unrelated"
    assert tasks.latest_payload(lab.con, tid, "submitted") is None


def test_cli_reclaims_a_worker_after_its_first_section(tmp_path, monkeypatch):
    """Use the real CLI and Sister processes, with only a loopback provider fixture."""
    import threading

    from misaka.config import home
    from tests import test_research_process_recovery as cli
    from tests.http_capture import captureServer

    project = tmp_path / "project"
    project.mkdir()
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("MISAKA_HOME", str(isolated))
    python, env = cli._interpreter()
    env = {k: v for k, v in env.items() if not k.endswith(("_API_KEY", "_BASE_URL")) and k != "MISAKA_NET_PANE"}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", NO_PROXY="127.0.0.1", MISAKA_OFFLINE="1",
               GIT_CEILING_DIRECTORIES=str(tmp_path))
    parked, resumed = threading.Event(), threading.Event()
    header = "# Measurements\n\n| Sample | Count |\n|---|---:|\n"
    body = "".join(f"| sample {i} | {i} |\n" for i in range(1, 151))
    footer = "\nThe final sample contains 150 observations.\n"
    seen = []

    def respond(request):
        side = "south" if b"Fixture-south" in request.raw else "north"
        tools = {item["function"]["name"] for item in request.body["tools"]}
        results = {m["tool_call_id"]: m["content"] for m in request.body["messages"] if m["role"] == "tool"}
        if report.REPORT_TOOL not in tools or len(seen) > 20:
            seen.append("missing tool or excessive requests")
            return cli.Reply(status=400)

        def call(name, tag, **args):
            seen.append(f"{side}-{tag}")
            return cli._reply({"tool_calls": [cli._tool_call(name, tag, **args)]}, "tool_calls")

        if "complete" in results:
            return cli._reply({"content": "Delivered."}, "stop")
        if "finish" in results:
            return call("misaka_card_complete", "complete", summary="Measured")
        if side == "south" and resumed.is_set():
            if "inspect" not in results:
                return call(report.REPORT_TOOL, "inspect")
            seen.append(results["inspect"])
            return call(report.REPORT_TOOL, "finish", base_version=1, markdown=footer, final=True)
        if side == "south" and "start" in results:
            seen.append(results["start"])
            parked.set()
            resumed.wait(70)
            return cli.Reply(status=503)
        if side == "south":
            return call(report.REPORT_TOOL, "start", base_version=0, markdown=header + body, final=False)
        if "north-cut" not in seen:
            seen.append("north-cut")
            return cli._reply({"content": header + body}, "length")
        if "cut" not in results:
            seen.append("truncated call")
            return cli._reply({"tool_calls": [cli._tool_call(report.REPORT_TOOL, "cut",
                                                              base_version=1, markdown="WRONG", final=True)]},
                              "length")
        return call(report.REPORT_TOOL, "finish", base_version=1, markdown=footer, final=True)

    with captureServer(respond) as server, closing(tasks.connect(str(home.path("db")))) as con:
        rid, by_side = cli._prepare(project, server, bounded=False)
        first, second = tmp_path / "initial.log", tmp_path / "resume.log"
        try:
            with cli._launch(python, env, project, first, rid) as (proc, _):
                cli._until(proc, first, lambda: parked.is_set() and tasks.get(con, by_side["north"]["id"])["status"] == "done")
                assert not Path(by_side["south"]["output_dir"], "evidence.md").exists()
        finally:
            resumed.set()
        with cli._launch(python, env, project, second, rid) as (proc, _):
            assert proc.wait(timeout=60) == 0, second.read_text(encoding="utf-8")
        assert any("version 1" in item and "sample 150" in item for item in seen)
        assert seen.count("south-start") == seen.count("south-finish") == seen.count("north-finish") == 1
        for row in by_side.values():
            assert Path(row["output_dir"], "evidence.md").read_bytes() == (header + body + footer).encode()
            assert tasks.latest_payload(con, row["id"], "indexed")
            assert tasks.get(con, row["id"])["status"] == "done"
            for event in ("submitted", "research_v2_settled"):
                assert con.execute("SELECT count(*) FROM events WHERE task_id=? AND kind=?",
                                   (row["id"], event)).fetchone()[0] == 1


async def test_report_text_cut_is_only_a_draft_until_the_owning_review_finishes(lab):
    run, con = lab.run, lab.con
    bridge, sent = _window(Path(run["root_session"]).parent, [_reply("provisional", "length"),
                                                            _reply("status", "stop")])
    active = []
    bridge.session.getActiveToolNames = lambda: [tool.name for tool in active]
    bridge.session.registerCustomTools = active.extend
    bridge.session.unregisterCustomTools = lambda _: active.clear()

    def stage(caller, review):
        return report._stage(con, run, CFG, caller, "final", key="final", model=report.commands.ReportText,
                             target={"review_generation": review}, reply=lambda _: "accepted")
    try:
        with pytest.raises(RuntimeError, match="no command accepted"):
            await asyncio.to_thread(stage, bridge, 1)
    finally:
        await bridge.close()
    assert "version 1" in sent[-1] and "provisional" in sent[-1]
    assert not runs.action(con, run["id"], lab.root["id"], "final")
    ctx = SimpleNamespace(sessionManager=SimpleNamespace(sessionFile=run["root_session"]))

    def finish(_profile, prompt, _provider, _model, **options):
        assert "provisional" not in prompt
        tool = _tool(options["extra_tools"], report.REPORT_TOOL)
        first = {"markdown": "incorrect", "base_version": 0, "final": False}
        asyncio.run(tool.execute("first", first, None, None, ctx))
        last = {"markdown": "reviewed", "base_version": 1, "final": True, "replace": True}
        for call in ("finish", "replay"):
            asyncio.run(tool.execute(call, last, None, None, ctx))
        with pytest.raises(ValueError, match="version"):
            asyncio.run(tool.execute("other", {**last, "markdown": "wrong"}, None, None, ctx))
        return None, "Not the report", None

    caller = SimpleNamespace(run_llm_json=finish)
    assert (await asyncio.to_thread(stage, caller, 2))["markdown"] == "reviewed"
    with pytest.raises(ValueError, match="different review"):
        stage(caller, 1)


async def test_card_log_append_does_not_unbind_a_pending_draft_on_reopen(lab):
    tid = await _card(lab)
    part, assembly, _, _ = _claim(lab, lab.con, tid, "one")
    await _tool(assembly.custom_tools, report.REPORT_TOOL).execute(
        "first", {"base_version": 0, "markdown": "First row.\n", "final": False}, None, None, None)
    await _tool(part.tools, "misaka_card_note").execute(
        "note", {"text": "Measured the first row."}, None, None, None)
    assert tasks.mark_stopped(lab.con, tid, generation=1, claim_lock="one")
    runs.resume(lab.con, lab.run["id"], driver_lock=lab.run["driver_lock"])
    part, assembly, _, _ = _claim(lab, lab.con, tid, "two")
    row = tasks.get(lab.con, tid)
    assert row["generation"] == 2 and "Measured the first row." in row["body"]
    tool = _tool(assembly.custom_tools, report.REPORT_TOOL)
    assert (await tool.execute("status", {}, None, None, None))["details"]["version"] == 1
    Path(row["output_dir"], "fiscal.md").write_text("only half the table", encoding="utf-8")
    with pytest.raises(worker.IncompleteSubmission, match="version 1"):
        await _tool(part.tools, "misaka_card_complete").execute("done", {"summary": "wrong"}, None, None, None)
    assert tasks.latest_payload(lab.con, tid, "completion_declared") is None


def _reviewed(lab):
    con, run = lab.con, lab.run
    report._save(con, run, "survey", "Summary of the measurement results.\n")
    draft = report._save(con, run, "draft", "Initial article reviewing the evidence.\n")
    review_id = cards.create(con, run["workspace"], "Final review", "## deliverable\ncritique.md", "10033",
                             after_row=lambda tid: runs.link_task(con, run["id"], tid, kind="final_review",
                                                                   node=lab.root, local_id="@final-review"))
    target = {"artifact": draft["id"], "sha256": draft["sha256"]}
    tasks.add_event(con, review_id, "research_review_target", target)
    assert tasks.claim(con, review_id, "reviewer")
    row = tasks.get(con, review_id)
    worker.record_output_baseline(con, row)
    path = Path(row["output_dir"], "critique.md")
    path.write_text("First review of the evidence. Check the sample size.", encoding="utf-8")
    assert tasks.add_event(con, review_id, "research_critique", {"issues": [], "claim_lock": "reviewer"},
                           generation=1, claim_lock="reviewer")
    assert dispatch.accept(con, row, worker.build_submission(con, row, "Reviewed"), generation=1, claim_lock="reviewer")
    workflow.settle_done_tasks(con, run_id=run["id"])

    def redeclare():
        path.write_text("Replacement review. Verify the administrative records.", encoding="utf-8")
        assert dispatch.redeclare(con, tasks.get(con, review_id))
        workflow.settle_done_tasks(con, run_id=run["id"])
        assert tasks.get(con, review_id)["generation"] == 1

    return review_id, redeclare


def _adjudicate(lab, review_id, write):
    ctx = SimpleNamespace(sessionManager=SimpleNamespace(sessionFile=lab.run["root_session"]))

    def run_llm_json(_profile, prompt, _provider, _model, **options):
        tool = _tool(options["extra_tools"], report.REPORT_TOOL)

        def send(call, **args):
            return asyncio.run(tool.execute(call, args, None, None, ctx))

        return write(prompt, send)

    return report.finalize(lab.con, lab.run, CFG, SimpleNamespace(run_llm_json=run_llm_json), review_task_id=review_id)


@pytest.mark.parametrize("sealed", [False, True])
def test_same_generation_review_redeclaration_invalidates_sections_and_sealed_commands(lab, sealed):
    tid, redeclare = _reviewed(lab)

    def first(prompt, send):
        assert "First review" in prompt
        send("first", markdown="outdated adjudication", base_version=0, final=sealed)
        redeclare()
        return None, "", None if sealed else "request aborted"

    with pytest.raises((ValueError, RuntimeError), match="review changed" if sealed else "request aborted"):
        _adjudicate(lab, tid, first)
    assert not runs.artifacts(lab.con, lab.run["id"], kind="final")

    def finish(prompt, send):
        assert "Replacement review" in prompt and "outdated adjudication" not in prompt
        assert send("status")["details"]["version"] == 0
        send("second", markdown="Revised article", base_version=0, final=True)
        return None, "done", None

    final = _adjudicate(lab, tid, finish)
    assert final["content"] == "Revised article\n"
    metadata = json.loads(runs.artifact(lab.con, final["artifact"])["metadata_json"])
    assert metadata["review_submission_id"] == workflow._submitted_event_id(lab.con, tid, 1)


def test_legacy_final_command_without_target_is_preserved_and_adjudicated_again(lab):
    tid, _ = _reviewed(lab)
    con, run = lab.con, lab.run
    runs.record_run_action(con, run, "final", {"markdown": "legacy text"},
                           session_file=run["root_session"], tool_call_id="legacy")

    def finish(prompt, send):
        assert "First review" in prompt
        send("fresh", markdown="Freshly adjudicated.")
        return None, "done", None

    final = _adjudicate(lab, tid, finish)
    assert final["content"] == "Freshly adjudicated.\n"
    legacy, current = graph.entries(con, run["id"], scope=lab.root["id"], key="final")
    assert legacy.status == graph.VOID and legacy.payload == {"markdown": "legacy text"}
    assert current.payload["target"]["review_task_id"] == tid


def test_a_command_for_an_explicitly_different_review_is_never_replaced(lab):
    tid, _ = _reviewed(lab)
    con, run = lab.con, lab.run
    wrong = {"markdown": "wrong document", "target": {"review_task_id": tid, "artifact": "different"}}
    runs.record_run_action(con, run, "final", wrong, session_file=run["root_session"], tool_call_id="wrong")
    with pytest.raises(ValueError, match="different review"):
        _adjudicate(lab, tid, lambda *_: pytest.fail("A mismatched review must block publication"))
    assert runs.action(con, run["id"], lab.root["id"], "final")["payload"] == wrong
    assert not runs.artifacts(con, run["id"], kind="final")


async def test_sealed_card_can_record_an_explicitly_reviewed_file_edit_once(lab):
    from misaka.core.network.worker import IncompleteSubmission
    tid = await _card(lab)
    part, assembly, _, _ = _claim(lab, lab.con, tid, "holder")
    target = Path(tasks.get(lab.con, tid)["output_dir"], "fiscal.md")
    tool = _tool(assembly.custom_tools, report.REPORT_TOOL)
    finish = _tool(part.tools, "misaka_card_complete")

    async def save(key, **request):
        return await tool.execute(key, request, None, None, None)

    old = b"Table 3: 399/410\n"
    new = "表 3，399/410 ≈ 97.3%\r\n".encode()
    old_id, new_id = (hashlib.sha256(data).hexdigest() for data in (old, new))
    await save("write", markdown=old.decode())
    target.write_bytes(new)
    with pytest.raises(IncompleteSubmission, match=new_id):
        await finish.execute("wrong", {"summary": "not reviewed"}, None, None, None)
    with pytest.raises(ValueError, match="changed"):
        await save("stale", base_version=1, adopt_file_sha256=old_id)
    with pytest.raises(ValueError, match="version"):
        await save("wrong-base", base_version=0, adopt_file_sha256=new_id)
    assert (await save("status"))["details"]["version"] == 1
    for key in ("ack", "retry"):
        accepted = await save(key, base_version=1, adopt_file_sha256=new_id)
        assert accepted["details"] == {"version": 2, "final": True}
    assert "399/410" in (await save("original", read_version=1))["content"][0]["text"]
    target.write_bytes(new + b"!")
    with pytest.raises(IncompleteSubmission):
        await finish.execute("late", {"summary": "changed again"}, None, None, None)
    target.write_bytes(new)
    await finish.execute("submit", {"summary": "corrected"}, None, None, None)
    await _turn(part, _reply("corrected", "stop"))
    await part.agent_settled()
    workflow.settle_done_tasks(lab.con, run_id=lab.run["id"])
    [artifact] = runs.artifacts(lab.con, lab.run["id"], task_id=tid)
    assert artifact["sha256"] == new_id
    assert target.read_bytes() == new


async def test_preparation_and_consulting_cannot_adopt_unapproved_bytes(lab):
    from misaka.core.network import dispatch, worker

    tid = await _card(lab)
    part, assembly, _, _ = _claim(lab, lab.con, tid, "owner")
    row = tasks.get(lab.con, tid)
    target = Path(row["output_dir"], "fiscal.md")
    approved = b"measured\n"
    await _tool(assembly.custom_tools, report.REPORT_TOOL).execute(
        "write", {"markdown": approved.decode()}, None, None, None)
    submission = worker.build_submission(lab.con, row, "ready")
    target.write_bytes(b"changed in the middle")
    with pytest.raises(worker.IncompleteSubmission, match="changed"):
        dispatch.prepare_submission(row, submission)
    target.write_bytes(approved)
    await _tool(part.tools, "misaka_card_complete").execute("finish", {"summary": "ready"}, None, None, None)
    await _turn(part, _reply("ready", "stop"))
    await part.agent_settled()
    assert tasks.get(lab.con, tid)["status"] == "done"
    target.write_bytes(b"unconfirmed edit in consultation")
    assert not dispatch.redeclare(lab.con, tasks.get(lab.con, tid))
    rows = lab.con.execute("SELECT kind FROM events WHERE task_id=? AND kind='submitted'", (tid,)).fetchall()
    assert len(rows) == 1


def test_legacy_draft_key_requires_a_matching_contract_and_whole_log_prefix(lab):
    from misaka.core.research import card_drafts, drafts

    run_id, node_id = lab.run["id"], lab.root["id"]
    context = {"run_id": run_id, "node_id": node_id}
    first = "Task A\n\n## log\n- 2026-12-01 owner: Started"
    row = {"id": "t_legacy", "generation": 1, "body": first + "\n- 2026-12-12 owner: revised"}
    saved = drafts.Draft(lab.con, run_id, node_id, "card:t_legacy:1:" + drafts.digest(first))
    with tasks.write_txn(lab.con):
        saved.apply(drafts.ReportText(markdown="accepted draft"), proposer={"attempt": "one"})
    assert card_drafts._draft(lab.con, row, context).entries() == saved.entries()
    for altered in (row["body"].replace("Task A", "Task B"), first + " edited"):
        assert not card_drafts._draft(lab.con, {**row, "body": altered}, context).entries()
