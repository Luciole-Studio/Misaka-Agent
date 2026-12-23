"""A card is submitted only by a turn that called ``misaka_card_complete``.

2026-09-18 (B27): a turn ending in plain text used to complete the card whatever it had
produced, so every note Last Order sent a running Sister -- "continue", "not approved,
rework", a side errand -- ended a turn and the turn ended the card, even one whose reply
said "not submitting yet". Ten of ten submissions that day answered a message, never the
contract. Now completion is explicit, gated on the contract deliverable, and a turn without
it leaves the card running."""
import asyncio
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from misaka.core.network import todo, worker
from misaka.core.platform import tasks

BODY = ("## research question\nWhy?\n\n## deliverable\nchoson-tusol-genealogy.md\n"
        "Write it under the deliverable location the card names.\n\n## boundaries\nnone\n")


class _Moments:
    def __init__(self):
        self.sent = []

    def send_message(self, message, options):
        self.sent.append((message, options))


class _Agent:
    async def waitForIdle(self):
        return None


class _Session:
    isStreaming = False

    def __init__(self):
        self.moments = _Moments()
        self.agent = _Agent()

    def resumeQueuedMessagesAfterSettle(self):
        pass


def _board(tmp_path, request, body=BODY, *, local_work=None):
    """A running card the way the daemon leaves one: file written (the file is the contract),
    row claimed under ``lock1`` at generation 1, output directory set."""
    from misaka.core.platform import cards
    con = tasks.connect(str(tmp_path / "board.db"))
    request.addfinalizer(con.close)
    out = tmp_path / "nodes" / "cards" / "t1"
    out.mkdir(parents=True)
    tid = cards.create(con, str(tmp_path), "T5 genealogy", body, "10032", local_work=local_work)
    con.execute("UPDATE tasks SET status='running', claim_lock='lock1', claim_expires=?, output_dir=?, "
                "worker_pid=? WHERE id=?", (int(time.time()) + 1800, str(out), os.getpid(), tid))
    from misaka.core.network import worker
    worker.record_output_baseline(con, tasks.get(con, tid))
    return con, tid, out


def _part(monkeypatch, con, tid, **options):
    monkeypatch.setenv("MISAKA_USAGE_TASK_ID", tid)
    monkeypatch.setenv("MISAKA_USAGE_CLAIM_LOCK", "lock1")
    monkeypatch.setenv("MISAKA_USAGE_GENERATION", "1")
    monkeypatch.delenv("MISAKA_SISTER_OWNER_CLAIM_LOCK", raising=False)
    part = todo.TodoPart(tid, "10032", **options)
    part._con = con
    part.attach(_Session())
    return part


def test_bounded_finding_resolves_output_basename_past_an_unapproved_root_file(tmp_path, request):
    (tmp_path / "input.txt").write_text("Declared input", encoding="utf-8")
    con, tid, output_dir = _board(tmp_path, request, local_work={"input_paths": ["input.txt"]})
    row = tasks.get(con, tid)
    deliverable = output_dir / "choson-tusol-genealogy.md"
    deliverable.write_text("Approved card output", encoding="utf-8")
    shadow = tmp_path / deliverable.name
    shadow.write_text("Unapproved file with the same basename", encoding="utf-8")

    findings = worker.scoped_findings(con, row, [{"text": "From the output", "source_file": deliverable.name}])
    assert findings[0]["source_file"] == deliverable.relative_to(tmp_path).as_posix()
    with pytest.raises(worker.InvalidLocalWork, match="declared local input"):
        worker.scoped_findings(con, row, [{"text": "From the root", "source_file": str(shadow)}])


def _turn(reason, text):
    return {"type": "agent_end", "messages": [
        {"role": "assistant", "stopReason": reason, "content": [{"type": "text", "text": text}]}]}


def _tool(part, name):
    return next(tool for tool in part.tools if tool.name == name)


async def _end_turn(part, text="done for now"):
    await part.agent_end(_turn("stop", text))
    await part.agent_settled()


def test_the_contract_deliverable_is_read_from_the_card_body(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    task = {"body": BODY, "output_dir": str(out)}
    assert worker.contract_deliverable(task) == "choson-tusol-genealogy.md"
    assert worker.missing_deliverable(task) == "choson-tusol-genealogy.md"
    (out / "choson-tusol-genealogy.md").write_text("", encoding="utf-8")
    assert worker.missing_deliverable(task) == "choson-tusol-genealogy.md"
    (out / "choson-tusol-genealogy.md").write_text("# report\n", encoding="utf-8")
    assert worker.missing_deliverable(task) is None
    assert worker.missing_deliverable({"body": "## research question\nq\n", "output_dir": str(out)}) is None
    assert worker.contract_deliverable({"body": "## deliverable\n`quoted.md`\n"}) == "quoted.md"


async def test_a_reply_turn_leaves_the_card_running_and_says_so_once(tmp_path, monkeypatch, request):
    con, tid, _out = _board(tmp_path, request)
    part = _part(monkeypatch, con, tid)
    await _end_turn(part, "Received, working on the genealogy next.")
    await _end_turn(part, "Still working.")
    assert tasks.get(con, tid)["status"] == "running"
    held = [(m, options) for m, options in part.session.moments.sent if m["customType"] == "submission-held"]
    assert len(held) == 1
    assert "choson-tusol-genealogy.md" in held[0][0]["content"]
    assert "keep working" in held[0][0]["content"]
    assert held[0][1]["triggerTurn"] is True
    assert tasks.latest_payload(con, tid, "submitted") is None


async def test_complete_refuses_while_the_deliverable_is_missing(tmp_path, monkeypatch, request):
    con, tid, _out = _board(tmp_path, request)
    part = _part(monkeypatch, con, tid)
    with pytest.raises(ValueError, match="choson-tusol-genealogy.md"):
        await _tool(part, "misaka_card_complete").execute(None, {"summary": "all done"}, None, None, None)
    await _end_turn(part, "all done")
    assert tasks.get(con, tid)["status"] == "running"


async def test_complete_then_a_turn_end_submits_the_card(tmp_path, monkeypatch, request):
    con, tid, out = _board(tmp_path, request)
    part = _part(monkeypatch, con, tid)
    (out / "choson-tusol-genealogy.md").write_text("# genealogy\nKwon Kun -> Toegye.\n", encoding="utf-8")
    reply = await _tool(part, "misaka_card_complete").execute(
        None, {"summary": "Genealogy traced from Kwon Kun to the Horak debate."}, None, None, None)
    assert "Completion recorded" in reply["content"][0]["text"]
    await _end_turn(part, "Finished; see the deliverable.")
    row = tasks.get(con, tid)
    assert row["status"] == "done"
    assert "Kwon Kun" in (tasks.latest_payload(con, tid, "submitted") or "")


async def test_bounded_card_note_records_only_declared_evidence(tmp_path, monkeypatch, request):
    source = tmp_path / "input.txt"
    source.write_text("approved evidence", encoding="utf-8")
    (tmp_path / "other.txt").write_text("another card's material", encoding="utf-8")
    con, tid, _out = _board(tmp_path, request, local_work={"input_paths": ["input.txt"]})
    part = _part(monkeypatch, con, tid, bounded_card=True)
    note = _tool(part, "misaka_card_note")

    with pytest.raises(ValueError, match="declared local input"):
        await note.execute("rejected", {"text": "out of scope", "findings": [
            {"text": "One record", "source_file": "other.txt"},
        ]}, None, None, None)
    assert tasks.latest_payload(con, tid, "card_evidence") is None

    await note.execute("accepted", {"text": "checked", "findings": [
        {"text": "One record", "source_file": str(source)},
    ]}, None, None, None)
    evidence = json.loads(tasks.latest_payload(con, tid, "card_evidence"))
    assert evidence["findings"][0]["source_file"] == "input.txt"


def test_dispatch_blocks_a_card_whose_approved_scope_changed(tmp_path, monkeypatch, request):
    from misaka.core.network import dispatch
    from misaka.core.platform import cards

    (tmp_path / "input.txt").write_text("approved evidence", encoding="utf-8")
    con, tid, _out = _board(tmp_path, request, local_work={"input_paths": ["input.txt"]})
    assert tasks.back_to_ready(con, tid, generation=1, claim_lock="lock1")
    cards.set_fields(str(tmp_path), tid, local_work=None)
    monkeypatch.setattr(dispatch, "_profile_dir", lambda *_: str(tmp_path))
    assert not dispatch.run_task(con, tasks.get(con, tid), {"provider": "p", "default_model": "m"})
    row = tasks.get(con, tid)
    assert row["status"] == "blocked" and row["block_kind"] == "needs_input"
    assert "local work mirror" in row["block_reason"]
    assert row["claim_lock"] is None


def _terminal_end(*, is_error=False, terminated=True):
    return {"type": "agent_end", "toolBatchTerminated": terminated, "messages": [
        {"role": "assistant", "stopReason": "toolUse", "content": [
            {"type": "toolCall", "id": "complete", "name": "misaka_card_complete"},
        ]},
        {"role": "toolResult", "toolCallId": "complete", "toolName": "misaka_card_complete", "isError": is_error},
    ]}


@pytest.mark.parametrize(("stop_reason", "queue", "mode", "batch_sizes"), [
    ("toolUse", "steer", "one-at-a-time", [1, 2]), ("stop", "followUp", "all", [2]),
    ("toolUse", "mail", "one-at-a-time", [1, 2]), ("toolUse", "notification", "one-at-a-time", [2]),
    ("toolUse", "cancelled-mail", "one-at-a-time", []),
])
async def test_queued_input_is_processed_after_the_bounded_card_submits(
    tmp_path, monkeypatch, request, stop_reason, queue, mode, batch_sizes,
):
    from misaka.ai.providers.faux import fauxAssistantMessage, fauxToolCall
    from misaka.core.session_manager import SessionManager
    from tests.suite_harness import createHarness, getUserTexts

    con, tid, out = _board(tmp_path, request)
    part = _part(monkeypatch, con, tid, bounded_card=True)
    (out / "choson-tusol-genealogy.md").write_text("Verified card evidence.\n", encoding="utf-8")
    observed = []
    delivered = []
    settling = asyncio.Event()
    receipted = queue in {"mail", "notification", "cancelled-mail"}

    def extension(pi):
        async def after_tool(event, ctx):
            if event["toolName"] != "misaka_card_complete":
                return
            for index in range(2):
                text = f"Queued while completing {index}"
                if receipted:
                    await harness.session.sendCustomMessage(
                        {"customType": "task-notification" if queue == "notification" else "agent-messages",
                         "content": text, "display": True},
                        {"triggerTurn": True, "deliverAs": "followUp" if queue == "notification" else "steer",
                         "_deliveryId": f"fixture-delivery-{index}",
                         "_onPersist": lambda: delivered.append("saved"), "_onError": lambda _: delivered.append("failed")},
                    )
                else:
                    await harness.session.prompt(text, {"streamingBehavior": queue})

        pi.on("tool_result", after_tool)
        if queue == "cancelled-mail":
            async def wait_during_settlement(_event, _ctx):
                await harness.session.sendCustomMessage(
                    {"customType": "agent-messages", "content": "Deferred during settlement", "display": True},
                    {"triggerTurn": True, "_deliveryId": "settled-delivery",
                     "_onError": lambda _: delivered.append("deferred failed")},
                )
                settling.set()
                await asyncio.Event().wait()

            pi.on("agent_settled", wait_during_settlement)

    def answer_queued(*_args):
        count = len(delivered) if receipted else len(getUserTexts(harness)) - 1
        observed.append((tasks.get(con, tid)["status"], count))
        return fauxAssistantMessage("Answered the queued follow-up.")

    sessions = SessionManager.create(str(tmp_path), str(tmp_path / "sessions"))
    async with createHarness(parts=[part], initialActiveToolNames=["misaka_card_complete"], sessionManager=sessions,
                             extensionFactories=[extension]) as harness:
        harness.session.setSteeringMode(mode)
        harness.session.setFollowUpMode(mode)
        harness.setResponses([fauxAssistantMessage(fauxToolCall("misaka_card_complete", {"summary": "verified"}),
                                                    {"stopReason": stop_reason}), *([answer_queued] * 2)])
        if queue == "cancelled-mail":
            run = asyncio.create_task(harness.session.prompt("Finish the card"))
            await asyncio.wait_for(settling.wait(), timeout=5)
            run.cancel()
            with pytest.raises(asyncio.CancelledError):
                await run
            assert delivered == ["failed", "failed", "deferred failed"]
            assert not harness.session.agent.hasQueuedMessages()
            assert observed == []
            part._con = None
            return
        await harness.session.prompt("Finish the card")
        assert observed == [("done", count) for count in batch_sizes]
        if receipted:
            assert delivered == ["saved", "saved"]
        else:
            assert getUserTexts(harness) == ["Finish the card", "Queued while completing 0", "Queued while completing 1"]
        assert con.execute("SELECT COUNT(*) FROM events WHERE task_id=? AND kind='submitted'", (tid,)).fetchone()[0] == 1
        part._con = None  # keep the fixture connection owned by request teardown


@pytest.mark.parametrize("interruption", [None, "aborted", "failed_receipt", "lost_claim", "no_termination", "mixed",
                                          "duplicate", "before_settle_failure"])
async def test_bounded_completion_uses_a_successful_settled_tool_end(tmp_path, monkeypatch, request, interruption):
    from misaka.core.subagent import extension as subagent

    con, tid, out = _board(tmp_path, request)
    part = _part(monkeypatch, con, tid, bounded_card=True)
    (out / "choson-tusol-genealogy.md").write_text("# result\n", encoding="utf-8")
    reply = await _tool(part, "misaka_card_complete").execute("complete", {"summary": "verified result"}, None, None, None)
    assert reply["terminate"] is True
    end = _terminal_end(is_error=interruption == "failed_receipt", terminated=interruption != "no_termination")
    if interruption in {"mixed", "duplicate"}:
        name = "misaka_card_note" if interruption == "mixed" else "misaka_card_complete"
        end["messages"][0]["content"].append({"type": "toolCall", "id": "other", "name": name})
        end["messages"].append({"role": "toolResult", "toolName": name, "toolCallId": "other", "isError": False})
    await part.agent_end(end)
    assert tasks.get(con, tid)["status"] == "running"
    if interruption == "lost_claim":
        con.execute("UPDATE tasks SET claim_lock='lock2' WHERE id=?", (tid,))

    background = True

    async def wait_for_background():
        nonlocal background
        assert tasks.get(con, tid)["status"] == "running"
        background = False

    monkeypatch.setattr(subagent, "has_background_tasks", lambda: background)
    monkeypatch.setattr(subagent, "wait_for_background_tasks", wait_for_background)
    monkeypatch.setattr(subagent, "has_async_hooks", lambda: False)
    await part.agent_settled({"aborted": interruption == "aborted", "interrupted": interruption == "before_settle_failure"})
    if interruption is None:
        assert not background
        assert tasks.get(con, tid)["status"] == "done"
        assert '"summary": "verified result"' in tasks.latest_payload(con, tid, "submitted")
    else:
        assert tasks.get(con, tid)["status"] == "running"
        assert tasks.latest_payload(con, tid, "submitted") is None
    if interruption in {"aborted", "mixed", "no_termination"}:
        await _end_turn(part, "Progress update")
        assert tasks.latest_payload(con, tid, "submitted") is None
        await part.agent_start()
        await _tool(part, "misaka_card_complete").execute("complete", {"summary": "retried correctly"}, None, None, None)
        await part.agent_end(_terminal_end())
        await part.agent_settled()
        assert '"summary": "retried correctly"' in tasks.latest_payload(con, tid, "submitted")


@pytest.mark.parametrize("change", [None, "artifact", "expired", "new_claim"])
async def test_reconciler_only_reuses_frozen_terminal_completion(tmp_path, monkeypatch, request, change):
    from misaka.core.network import dispatch

    con, tid, out = _board(tmp_path, request)
    part = _part(monkeypatch, con, tid, bounded_card=True)
    artifact = out / "choson-tusol-genealogy.md"
    artifact.write_text("# result\n", encoding="utf-8")
    await _tool(part, "misaka_card_complete").execute("complete", {"summary": "verified result"}, None, None, None)
    await part.agent_end(_terminal_end())
    original_accept = dispatch.accept_state

    def interrupt(*args, **kwargs):
        raise asyncio.CancelledError

    with monkeypatch.context() as m:
        m.setattr(dispatch, "accept_state", interrupt)
        with pytest.raises(asyncio.CancelledError):
            await part.agent_settled()
    assert dispatch.accept_state is original_accept
    if change == "expired":
        con.execute("UPDATE tasks SET claim_expires=0 WHERE id=?", (tid,))
    abandoned = tasks.get(con, tid)
    if change == "new_claim":
        con.execute("UPDATE tasks SET claim_lock='lock2' WHERE id=?", (tid,))
    if change == "artifact":
        artifact.write_text("# changed after completion\n", encoding="utf-8")
    expected = {"new_claim": None, "artifact": "reclaimed"}.get(change, "submitted")
    assert dispatch.finish_abandoned(con, abandoned) == expected
    assert bool(tasks.latest_payload(con, tid, "submitted")) == (expected == "submitted")
    assert dispatch.finish_abandoned(con, abandoned) is None


@pytest.mark.parametrize("change", [None, "artifact", "busy"])
async def test_attached_supervisor_recovers_only_a_matching_checkpoint(tmp_path, request, monkeypatch, change):
    import sqlite3

    from misaka.core.network import dispatch, sister_runtime

    con, tid, out = _board(tmp_path, request)
    evidence = out / "choson-tusol-genealogy.md"
    evidence.write_text("# verified", encoding="utf-8")
    row = tasks.get(con, tid)
    worker.declare_completion(con, row, "verified")
    prepared = dispatch.prepare_submission(row, worker.build_submission(con, row, "verified"))
    assert dispatch.record_terminal_submission(con, row, prepared)
    if change == "artifact":
        evidence.write_text("# changed after checkpoint", encoding="utf-8")

    recover = dispatch.recover_terminal_submission
    attempts = []

    def recover_after_contention(connection, observed):
        attempts.append(observed["claim_lock"])
        if change == "busy" and len(attempts) == 1:
            error = sqlite3.OperationalError("database is locked")
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise error
        return recover(connection, observed)

    monkeypatch.setattr(dispatch, "recover_terminal_submission", recover_after_contention)
    monkeypatch.setattr(sister_runtime, "_OUTPUT_POLL_SECONDS", 0.01)

    runner = asyncio.get_running_loop().create_future()
    runner.set_result(None)
    runtime = sister_runtime.SisterRuntime(None, lambda: con, dict)
    runtime._notify = AsyncMock()
    manager = SimpleNamespace(close=AsyncMock())
    agent = SimpleNamespace(runner=runner, status="failed", error="Sister exited", retry_stop=None,
                            current_output=lambda: "verified")
    handle = sister_runtime.SisterHandle(tid, "10032", manager, agent, None, claim_lock="lock1")
    runtime._handles[tid] = handle
    runtime._owned_claims.add("lock1")
    await asyncio.wait_for(runtime._supervise(handle, handle.run_token, handle.done), timeout=3)

    assert handle.done.is_set()
    assert tasks.get(con, tid)["status"] == ("ready" if change == "artifact" else "done")
    assert attempts == ["lock1"] * (2 if change == "busy" else 1)
    events = con.execute("SELECT kind FROM events WHERE task_id=? AND kind IN ('sister_result','submitted') "
                         "ORDER BY id", (tid,)).fetchall()
    expected = ["sister_result"] if change == "artifact" else ["sister_result", "submitted"]
    assert [event["kind"] for event in events] == expected


async def test_completion_does_not_carry_into_a_turn_that_did_not_end_cleanly(tmp_path, monkeypatch, request):
    con, tid, out = _board(tmp_path, request)
    part = _part(monkeypatch, con, tid)
    (out / "choson-tusol-genealogy.md").write_text("# genealogy\n", encoding="utf-8")
    await _tool(part, "misaka_card_complete").execute(None, {"summary": "done"}, None, None, None)
    await part.agent_end(_turn("aborted", ""))
    await part.agent_settled()
    assert tasks.get(con, tid)["status"] == "running"
    await _end_turn(part, "and now it ends")
    assert tasks.get(con, tid)["status"] == "done"


async def test_a_run_that_ends_in_an_error_fails_the_attempt_instead_of_holding_the_card(tmp_path, monkeypatch, request):
    """2026-09-27: eight research panes whose first turn died on a broken LCM cache sat with
    their cards running, claims heartbeated and nobody to type. A headless card fails the same
    attempt; the board's failure model takes it from there."""
    con, tid, _out = _board(tmp_path, request)
    part = _part(monkeypatch, con, tid)
    await part.agent_end({"type": "agent_end", "messages": [
        {"role": "assistant", "stopReason": "error", "content": [],
         "errorMessage": "Not a MISAKA LCM cache; leave existing files untouched: /p/.misaka/lcm"}]})
    await part.agent_settled()
    row = tasks.get(con, tid)
    assert row["status"] == "ready" and row["claim_lock"] is None and row["consecutive_failures"] == 1
    assert "Not a MISAKA LCM cache" in row["last_failure_error"]
    assert "Not a MISAKA LCM cache" in (tasks.latest_payload(con, tid, "failed") or "")


async def test_terminated_truncated_calls_do_not_trigger_new_prompts_or_dispatch(tmp_path, monkeypatch, request):
    con, tid, _out = _board(tmp_path, request)
    part = _part(monkeypatch, con, tid)
    await part.agent_end({"type": "agent_end", "toolBatchTerminated": True, "messages": [
        {"role": "assistant", "stopReason": "length", "content": [
            {"type": "toolCall", "id": "cut", "name": "misaka_card_complete", "arguments": {}}]},
        {"role": "toolResult", "toolCallId": "cut", "isError": True}]})
    await part.agent_settled()
    assert not [m for m, _ in part.session.moments.sent if m["customType"] == "submission-incomplete"]
    assert tasks.get(con, tid)["status"] == "failed"
    assert "repeated_truncation" in tasks.latest_payload(con, tid, "gave_up")
    assert not tasks.latest_payload(con, tid, "retry_scheduled")


async def test_a_cut_reply_gets_one_more_turn_and_a_second_cut_fails_the_attempt(tmp_path, monkeypatch, request):
    con, tid, _out = _board(tmp_path, request)
    part = _part(monkeypatch, con, tid)
    cut = {"type": "agent_end", "messages": [
        {"role": "assistant", "stopReason": "length", "content": [], "usage": {"output": 32000}}]}
    await part.agent_end(cut)
    await part.agent_settled()
    assert tasks.get(con, tid)["status"] == "running"
    [(message, options)] = [(m, o) for m, o in part.session.moments.sent if m["customType"] == "submission-incomplete"]
    assert "cut off" in message["content"] and "32000 tokens" in message["content"]
    assert options == {"deliverAs": "followUp", "triggerTurn": True}
    await part.agent_end(cut)
    await part.agent_settled()
    row = tasks.get(con, tid)
    assert row["status"] == "ready" and row["consecutive_failures"] == 1
    assert "32000 tokens" in row["last_failure_error"]


async def test_an_aborted_run_is_a_person_at_the_pane_and_changes_nothing(tmp_path, monkeypatch, request):
    con, tid, _out = _board(tmp_path, request)
    part = _part(monkeypatch, con, tid)
    await part.agent_end(_turn("aborted", ""))
    await part.agent_settled()
    row = tasks.get(con, tid)
    assert row["status"] == "running" and row["consecutive_failures"] == 0


def test_a_deliverable_written_by_an_earlier_attempt_is_still_the_cards_product(tmp_path, request):
    """2026-09-27: a divergence card reopened after a resume declared again without rewriting its
    file; only files changed in the attempt were listed, and divergence.md lost its registration."""
    con, tid, out = _board(tmp_path, request)
    (out / "choson-tusol-genealogy.md").write_text("# genealogy\n", encoding="utf-8")
    con.execute("UPDATE tasks SET generation=2 WHERE id=?", (tid,))
    worker.record_output_baseline(con, tasks.get(con, tid))
    submission = worker.build_submission(con, tasks.get(con, tid), "declared again")
    assert (out / "choson-tusol-genealogy.md").relative_to(tmp_path).as_posix() in submission["artifacts"]


def test_the_completion_tool_is_listed_where_sisters_and_the_contract_name_it():
    from misaka.core.network.wiring.collaboration import SISTER_TOOLS
    assert "misaka_card_complete" in SISTER_TOOLS
    assert "misaka_card_complete" in worker.COMPLETION_INSTRUCTIONS


async def test_an_earlier_attempts_declaration_does_not_submit_the_next(tmp_path, monkeypatch, request):
    """A card sent back to ready keeps its generation; the next attempt's first turn submitted it
    with the last attempt's summary -- a reviewer's request for changes bypassed, silently."""
    import os

    from misaka.core.network import todo
    from misaka.core.platform import tasks
    con, tid, out = _board(tmp_path, request)
    con.execute("UPDATE tasks SET reviewer='10033' WHERE id=?", (tid,))
    con.commit()
    part = _part(monkeypatch, con, tid)
    (out / "choson-tusol-genealogy.md").write_text("# v1\n", encoding="utf-8")
    await _tool(part, "misaka_card_complete").execute(None, {"summary": "v1 summary"}, None, None, None)
    await _end_turn(part, "done")
    assert tasks.claim_review(con, tid, "10033", "rv1", generation=1)
    assert tasks.request_review_changes(con, tid, "rv1", "Section 2 is wrong; rewrite it.", generation=1)
    assert tasks.claim(con, tid, "lock2", generation=1, pid=os.getpid())
    monkeypatch.setenv("MISAKA_USAGE_CLAIM_LOCK", "lock2")
    rework = todo.TodoPart(tid, "10032")
    rework._con = con
    rework.attach(_Session())
    await rework.agent_start()
    await _end_turn(rework, "Read the feedback; I will rewrite section 2 next.")
    assert tasks.get(con, tid)["status"] == "running"
    assert con.execute("SELECT COUNT(*) FROM events WHERE task_id=? AND kind='submitted'", (tid,)).fetchone()[0] == 1


REFUSED = ("Cannot complete: the contract deliverable `choson-tusol-genealogy.md` is not under the output "
           "directory yet. Write it, then call misaka_card_complete again.")


async def _refused(part):
    await part.tool_result({"toolName": "misaka_card_complete", "isError": True, "input": {}, "details": {},
                            "content": [{"type": "text", "text": REFUSED}]})


async def test_a_card_left_idle_after_the_notice_ends_its_attempt_unsettled(tmp_path, monkeypatch, request):
    """2026-10-27: a card whose completion was refused ended its turns without the call; after the one
    notice nothing would wake it again, and it sat running. Its attempt now ends as a card process
    that exits without settling does: one failure, and the next attempt is told why."""
    con, tid, _out = _board(tmp_path, request)
    monkeypatch.setattr(todo, "UNSETTLED_GRACE_SECONDS", 0)
    part = _part(monkeypatch, con, tid)
    await _refused(part)
    await _end_turn(part, "I could not complete it.")
    assert part._idle_watch is None
    await _end_turn(part, "Waiting.")
    await part._idle_watch
    row = tasks.get(con, tid)
    assert row["status"] == "ready" and row["claim_lock"] is None and row["consecutive_failures"] == 1
    assert "nothing was left to wake the session" in row["last_failure_error"]
    assert "choson-tusol-genealogy.md" in row["last_failure_error"]
    assert "Cannot complete" in row["last_failure_error"]
    assert '"failure_kind": "protocol_violation"' in tasks.latest_payload(con, tid, "retry_scheduled")
    assert "## Previous attempt" in worker.card_prompt({**dict(row), "_handoffs": [], **worker.card_extras(con, row)})


async def test_a_turn_that_starts_keeps_the_card_running(tmp_path, monkeypatch, request):
    con, tid, _out = _board(tmp_path, request)
    monkeypatch.setattr(todo, "UNSETTLED_GRACE_SECONDS", 0)
    part = _part(monkeypatch, con, tid)
    await _end_turn(part)
    await _end_turn(part)
    watch = part._idle_watch
    await part.agent_start()
    await asyncio.gather(watch, return_exceptions=True)
    assert watch.cancelled() and tasks.get(con, tid)["status"] == "running"


async def test_a_session_already_running_again_keeps_the_card_running(tmp_path, monkeypatch, request):
    con, tid, _out = _board(tmp_path, request)
    monkeypatch.setattr(todo, "UNSETTLED_GRACE_SECONDS", 0)
    part = _part(monkeypatch, con, tid)
    await _end_turn(part)
    await _end_turn(part)
    part.session.isStreaming = True
    await part._idle_watch
    assert tasks.get(con, tid)["status"] == "running"


async def test_a_background_agent_still_out_keeps_the_card_running(tmp_path, monkeypatch, request):
    """Its notice starts her next turn."""
    from misaka.core.subagent import extension as subagent

    con, tid, _out = _board(tmp_path, request)
    monkeypatch.setattr(todo, "UNSETTLED_GRACE_SECONDS", 0)
    monkeypatch.setattr(subagent, "has_background_tasks", lambda: True)
    part = _part(monkeypatch, con, tid)
    await _end_turn(part)
    await _end_turn(part)
    for _ in range(5):
        await asyncio.sleep(0)
    assert not part._idle_watch.done() and tasks.get(con, tid)["status"] == "running"
    await part.session_shutdown()


def test_card_evidence_preserves_line_ranges_when_resolving_a_collected_output(tmp_path, request):
    import hashlib
    from pathlib import Path

    from misaka.core.network import worker
    from misaka.core.research import runs

    con, tid, _ = _board(tmp_path, request)
    run = runs.create(con, workspace=str(tmp_path), question="Compare the years.")
    runs.link_task(con, run["id"], tid, kind="research", node=runs.root(con, run["id"]), local_id="comparison")
    output = Path(tasks.get(con, tid)["output_dir"])
    output.mkdir(parents=True, exist_ok=True)
    article = output / "two-period-comparison.md"
    article.write_text("one\ntwo\nthree\n", encoding="utf-8")
    raw = tmp_path / "sources" / "data.txt"
    raw.parent.mkdir(exist_ok=True)
    raw.write_text("Input", encoding="utf-8")
    claims = ["two-period-comparison.md#L1,L3", "sources/data.txt#L1", "../other.md#L1"]
    tasks.add_event(con, tid, "card_evidence", {"findings":[{"text":"count","source_file":s} for s in claims]},
                    generation=1, claim_lock="lock1")
    result = worker.build_submission(con, tasks.get(con, tid), "Ready")
    ref = article.relative_to(tmp_path).as_posix()
    assert [f["source_file"] for f in result["findings"]] == [ref+"#L1,L3", *claims[1:]]
    assert result["evidence_digests"][ref+"#L1,L3"] == hashlib.sha256(article.read_bytes()).hexdigest()
    assert result["evidence_digests"]["sources/data.txt#L1"] == hashlib.sha256(raw.read_bytes()).hexdigest()
    assert result["evidence_digests"]["../other.md#L1"] == ""
    assert result["artifacts"].count(ref) == 1
    assert not any("#L" in item or item == "sources/data.txt" for item in result["artifacts"])


async def test_compacted_research_card_remembers_completed_work_without_triggering_another_turn(
    tmp_path, request, monkeypatch
):
    from misaka.core.research.progress import Progress

    con, tid, _ = _board(tmp_path, request)
    part = _part(monkeypatch, con, tid)
    old, _ = todo.add(con, tid, "Saved original")
    todo.mark(con, tid, old, "done")
    pending, _ = todo.add(con, tid, "Check its date")
    await part.session_compact({})
    assert part.session.moments.sent == []
    part._progress = Progress()
    await part.session_compact({"willRetry":True})
    assert part.session.moments.sent == []
    await part.session_compact({"willRetry":False})
    await part.session_compact({"willRetry":False})
    [(note,opts)] = part.session.moments.sent
    assert old in note["content"] and pending in note["content"] and "misaka_todo_list" in note["content"]
    assert len(note["content"]) < 1150 and opts == {"deliverAs":"steer","triggerTurn":False}
    todo.add(con,tid,"One new question")
    con.execute("UPDATE tasks SET claim_lock='different' WHERE id=?", (tid,))
    await part.session_compact({})
    assert len(part.session.moments.sent)==1
