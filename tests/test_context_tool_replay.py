"""Provider-facing T01–T12 cases. No network, private transcripts or real projects."""

from copy import deepcopy

import pytest

from misaka.ai.api.anthropic_messages import _normalizeToolCallId
from misaka.ai.api.openai_completions import _getCompat, convertMessages
from misaka.ai.api.openai_responses_shared import convertResponsesMessages
from misaka.ai.api.transform_messages import transformMessages
from misaka.ai.context_diagnostics import RequestHistory, diagnostic_history
from misaka.ai.runtime_observation import observation_context, observation_sink
from misaka.ai.types import (
    ImageContent,
    SystemMessage,
    TextContent,
    ThinkingContent,
    TranscriptContext,
    UserMessage,
)
from misaka.core.messages import convertToLlm
from misaka.extensions.misaka_lcm.host import ingest
from tests.test_lcm_closed_tool_batches import assistant_calls, batch_model, receipt


def batch(*ids):
    return convertToLlm([assistant_calls(ids)])[0]


def result(id_, **updates):
    return convertToLlm([{**receipt(id_), **updates}])[0]


def replay(rows):
    return transformMessages(rows, batch_model())


def diagnostics(rows):
    events = []
    with observation_sink(lambda kind, data: events.append((kind, data))), diagnostic_history(
            RequestHistory(None)), observation_context(request_id="test-request"):
        output = replay(rows)
    return output, [event for kind, event in events if kind == "context_cleaning"]


def test_t08_before_dispatch_real_receipt_replaces_only_branded_placeholder():
    source = batch("A")
    pending = replay([source])
    before = deepcopy(pending)
    assert pending[1].isError and pending[1].details["misakaReplay"]["kind"] == "placeholder"
    assert replay([*pending, result("A")]) == [source, result("A")]
    assert pending == before
    # A real tool is allowed to return exactly the same text as our synthetic error.
    error = result("A", isError=True, content=[{"type": "text", "text": "No result provided"}])
    with pytest.raises(ValueError, match="conflict"):
        replay([source, error, result("A")])


def test_t09_noninjective_cross_provider_ids_pair_before_conversion():
    model = batch_model().model_copy(update={"provider": "anthropic", "api": "anthropic-messages"})
    ids = ["a+b", "a/b", "a_b", "x" * 65 + "a", "x" * 65 + "b"]
    raw = [batch(*ids), *(result(k) for k in reversed(ids))]
    saved = deepcopy(raw)
    projected = transformMessages(raw, model, _normalizeToolCallId)
    wire = [c.id for c in projected[0].content]
    assert len(set(wire)) == len(ids)
    assert all(0 < len(k) <= 64 for k in wire)
    assert {row.toolCallId: row.content[0].text for row in projected[1:]} == {
        key: "recorded-" + ident for key, ident in zip(wire, ids, strict=True)}
    assert transformMessages(raw, model, _normalizeToolCallId) == projected
    assert transformMessages(projected, model, _normalizeToolCallId) == projected
    assert raw == saved


def test_t08_generated_lcm_stub_can_yield_to_a_real_receipt_without_rebinding_source():
    view = ingest.Replay([assistant_calls(["A"]), receipt("A")])
    stub = {"role": "tool", "tool_call_id": "A", "content": "[earlier result]"}
    rows = convertToLlm(view.restore([view.messages[0], stub]))
    assert rows[-1].isError and rows[-1].toolName == "read"
    assert rows[-1].details["misakaReplay"]["kind"] == "placeholder"
    assert replay([*rows, result("A")]) == [batch("A"), result("A")]
    with pytest.raises(ValueError, match="identity"):
        view.restore([view.messages[0], {**view.messages[1], "tool_call_id": "different"}])


async def test_t08_lcm_keeps_the_genuine_receipt_when_both_arrive_before_compaction(tmp_path, monkeypatch):
    from misaka.core.session_manager import SessionManager
    from misaka.extensions.misaka_lcm.host import context_engine
    from misaka.extensions.misaka_lcm.host.extension import register
    from tests.suite_harness import createHarness
    from tests.test_lcm_closed_tool_batches import recorded_results

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MISAKA_OFFLINE", "1")
    monkeypatch.setenv("LCM_CONTEXT_THRESHOLD", "0.03")
    monkeypatch.setenv("LCM_RESERVE_TOKENS_FLOOR", "2048")
    manager = SessionManager.create(str(workspace), str(tmp_path / "sessions"))
    manager.appendMessage({"role": "user", "content": "seed evidence " * 580, "timestamp": 10})
    manager.appendMessage(assistant_calls(["A", "B"]))
    manager.appendMessage(replay([batch("A")])[1])
    manager.appendMessage(receipt("B"))
    manager.appendMessage(receipt("A"))
    manager.appendMessage({"role": "user", "content": "report both observations", "timestamp": 40})
    manager.rewrite_file()

    def lcm(pi):
        register(pi, kind="bare", workspace=str(workspace), source="test")

    try:
        async with createHarness(models=[{"id": "batch-test", "contextWindow": 32_000}],
                                 sessionManager=manager, extensionFactories=[lcm],
                                 tools=[], settings={"compaction": {"enabled": True}}) as harness:
            session = harness.session
            session._refreshFinalizedContext()
            await session.prepareContextMessages(list(session.messages))
            [checkpoint] = [e for e in manager.getBranch() if e["type"] == "compaction"]
            assert recorded_results(checkpoint["contextMessages"]) == recorded_results([receipt("A"), receipt("B")])
            assert len(recorded_results([e["message"] for e in manager.getBranch() if e["type"] == "message"])) == 3
    finally:
        context_engine.close_all()


def test_t09_real_openai_converters_preserve_distinct_id_pairs_on_wire():
    model = batch_model().model_copy(update={"provider": "openai"})
    ids = ["y" * 40 + "a", "y" * 40 + "b"]
    raw = TranscriptContext(messages=[batch(*ids), result(ids[1]), result(ids[0])])
    wire = convertMessages(model, raw, _getCompat(model))
    calls = [call["id"] for call in wire[0]["tool_calls"]]
    assert len(set(calls)) == 2 and all(len(k) <= 40 for k in calls)
    assert {row["tool_call_id"]: row["content"] for row in wire[1:]} == {
        k: "recorded-" + v for k, v in zip(calls, ids, strict=True)}
    # Responses transports split the stored call_id|item_id before serializing.
    ids = ["same|fc_first", "same|fc_second"]
    raw = TranscriptContext(messages=[batch(*ids), result(ids[1]), result(ids[0])])
    model = model.model_copy(update={"api": "openai-responses"})
    wire = convertResponsesMessages(model, raw, {"openai"})
    calls = [item["call_id"] for item in wire if item["type"] == "function_call"]
    assert len(set(calls)) == 2
    assert {row["call_id"]: row["output"] for row in wire if row["type"] == "function_call_output"} == {
        k: "recorded-" + v for k, v in zip(calls, ids, strict=True)}


def test_t09_raw_ambiguity_is_never_resolved_by_order_or_normalized_alias():
    with pytest.raises(ValueError, match="ambiguous"):
        replay([batch("A", "A"), result("A")])
    with pytest.raises(ValueError, match="mismatch"):
        replay([batch("A"), result("A", toolName="other")])
    model = batch_model().model_copy(update={"provider": "anthropic"})
    with pytest.raises(ValueError, match="unmatched"):
        transformMessages([batch("a+b", "a/b"), result("a_b")], model, _normalizeToolCallId)


def test_t01_t02_t03_system_only_is_transparent_and_projection_is_stable():
    system = SystemMessage(content="policy update", timestamp=35)
    rows = [batch("A", "B"), result("B"), system, result("A")]
    before = deepcopy(rows)
    clean, actions = diagnostics(rows)
    assert clean == [rows[0], rows[3], rows[1], system]
    assert replay(clean) == clean and before == rows
    assert {r["counts"]["receipt_index"] for r in actions if r.get("reason") == "paired"} == {1, 3}
    assert "recorded-" not in repr(actions)
    question = UserMessage(content="next", timestamp=38)
    split, actions = diagnostics([rows[0], rows[1], question, rows[3]])
    assert [m.role for m in split] == ["assistant", "toolResult", "toolResult", "user"]
    assert split[1].isError and split[2] == rows[1] and split[3] == question
    assert any(e["reason"] == "orphan" for e in actions)


def test_t04_t05_receipt_semantics_precede_image_downgrade_and_replacement_requires_evidence():
    first = result("A")
    second = first.model_copy(update={"timestamp": 55})
    output, actions = diagnostics([batch("A"), first, second])
    assert output == [batch("A"), first]
    assert [a["counts"]["receipt_index"] for a in actions if a["reason"] == "duplicate"] == [2]
    for updates in ({"isError": True}, {"details": {"different": True}}):
        with pytest.raises(ValueError, match="conflict"):
            replay([batch("A"), first, second.model_copy(update=updates)])
    images = [first.model_copy(update={"content": [*first.content, ImageContent(data=data, mimeType="image/png")]})
              for data in ("AAAA", "BBBB")]
    with pytest.raises(ValueError, match="conflict"):
        replay([batch("A"), *images])
    old = result("A", details={"misakaReplay": {"receiptId": "v1"}})
    corrected = result("A", details={"misakaReplay": {"receiptId": "v2", "supersedes": "v1"}}, isError=True)
    assert replay([batch("A"), corrected, old]) == [batch("A"), corrected]
    with pytest.raises(ValueError, match="conflict"):
        replay([batch("A"), old, corrected.model_copy(update={"details": {
            "misakaReplay": {"receiptId": "v2", "supersedes": "missing"}}})])


def test_t06_wait_for_inflight_and_identify_unknown_missing_receipt():
    source = batch("A")
    with pytest.raises(ValueError, match="pending"):
        replay([UserMessage(content="start", timestamp=1), source.model_copy(update={"stopReason": "pending"})])
    unknown, events = diagnostics([source.model_copy(update={"stopReason": "stop"})])
    assert unknown[-1].isError and any(e["reason"] == "unknown_result" for e in events)
    closed = replay([source])
    assert replay(closed) == closed
    assert closed[-1].isError and closed[-1].timestamp == source.timestamp


def test_t07_t11_unsafe_fragments_never_escape_or_execute():
    summary = UserMessage(content="summary before compaction cut", timestamp=1)
    orphan, actions = diagnostics([summary, result("A")])
    assert orphan == [summary] and any(e["reason"] == "orphan" for e in actions)
    for reason in ("aborted", "error"):
        source = batch("A", "B").model_copy(update={"stopReason": reason})
        output, actions = diagnostics([source, result("A")])
        assert not output and any(e["reason"] == "interrupted_batch" for e in actions)
    source = batch("A", "B").model_copy(update={"stopReason": "length"})
    broken, actions = diagnostics([source, result("A")])
    assert len(broken) == 3 and broken[1] == result("A") and broken[2].isError
    assert "truncated" in broken[2].content[0].text
    assert replay(broken) == broken


def test_t04_t10_lcm_source_alignment_detects_status_and_signed_content_changes():
    incoming = receipt("A")
    assert ingest.align_sources([incoming], [{**incoming, "isError": True}]) is None
    assert ingest.align_sources([incoming], [{**incoming, "details": {"sourceReceipt": "another"}}]) is None
    source = batch("A")
    signed = source.model_copy(update={"content": [
        ThinkingContent(thinking="", thinkingSignature="do not send"),
        TextContent(text="summary", textSignature="message signature"),
        source.content[0].model_copy(update={"thoughtSignature": "call signature"})]})
    assert ingest.align_sources([signed], [signed.model_copy(update={"content": [
        signed.content[0].model_copy(update={"thinkingSignature": "changed"}), *signed.content[1:]]})]) is None
    rows = [signed, result("A", content=[{"type": "image", "data": "AAAA", "mimeType": "image/png"}])]
    before = deepcopy(rows)
    switched = transformMessages(rows, batch_model().model_copy(update={"id": "new"}))
    assert [block.type for block in switched[0].content] == ["text", "toolCall"]
    assert switched[0].content[0].textSignature is switched[0].content[1].thoughtSignature is None
    assert "omitted" in switched[1].content[0].text
    assert switched[0].content[1].id == switched[1].toolCallId
    assert rows == before


async def test_t08_provider_acknowledgement_survives_reopen_and_late_result_is_a_correction(tmp_path, monkeypatch):
    from misaka.ai.api.openai_completions import stream
    from misaka.core.session_manager import SessionManager
    from tests.http_capture import captureServer
    from tests.test_openai_runtime_observation import _model, _reply

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    manager = SessionManager.create(str(tmp_path), str(tmp_path / "sessions"))
    manager.appendMessage(assistant_calls(["A"]))
    with captureServer(lambda _: _reply(None)) as server:
        model = _model(server.baseUrl)
        context = TranscriptContext(messages=convertToLlm(manager.buildSessionProjection().messages))
        with observation_context(request_id="original-request"):
            answer = await stream(model, context, {"apiKey": "offline-fixture", "maxRetries": 0}).result()
        assert answer.stopReason == "stop", answer.errorMessage
        prior = deepcopy(server.requests[0].body["messages"])
        assert prior[-1]["role"] == "tool" and prior[-1]["content"] == "No result provided"
        manager.appendMessage(answer)
        manager.appendMessage(receipt("A"))
        manager.rewrite_file()
        manager = SessionManager.open(manager.getSessionFile())
        raw = convertToLlm(manager.buildSessionProjection().messages)
        assert [m.role for m in raw] == ["assistant", "assistant", "toolResult"]
        context = TranscriptContext(messages=raw)
        assert (await stream(model, context, {"apiKey": "offline-fixture", "maxRetries": 0}).result()).stopReason == "stop"
        second = server.requests[1].body["messages"]
        assert second[:len(prior)] == prior == server.requests[0].body["messages"]
        assert [m["role"] for m in second] == ["assistant", "tool", "assistant", "user"]
        assert "correction" in str(second[-1]["content"]).lower()
        assert "recorded-A" in str(second[-1]["content"])
        assert "original-request" not in str(second)
        assert replay(replay(raw)) == replay(raw)


async def test_t12_recheck_executable_tools_after_branch_checkpoint_restore(tmp_path):
    from misaka.agent.agent_loop import agentLoop
    from misaka.agent.types import AgentContext, AgentRequestUpdate
    from misaka.ai.utils.transcript import getCurrentTools
    from misaka.core.session_manager import SessionManager
    from tests.test_agent_loop import (
        config,
        createAssistantMessage,
        createUserMessage,
        respond,
        text,
    )
    from tests.test_transcript_prefix import tool

    manager = SessionManager.inMemory(cwd=str(tmp_path))
    root = manager.appendMessage(SystemMessage(content="base", timestamp=0, toolsAdded=[tool("disabled")]))
    chosen = manager.appendCompaction("left", None, 100, contextMessages=[createUserMessage("chosen")])
    manager.branch(root)
    manager.appendCompaction("right", None, 100, contextMessages=[createUserMessage("other-branch")])
    manager.branch(chosen)
    selected = manager.buildSessionProjection().messages
    saved = deepcopy(selected)
    captured = []

    def restore(_event, _signal):
        return AgentRequestUpdate(context=AgentContext(messages=list(selected), tools=[]))

    def submit(model, context, options):
        captured.append(context)
        return respond(createAssistantMessage([text("complete")]))

    stream = agentLoop([createUserMessage("current")], AgentContext(messages=[], tools=[]),
                       config(prepareRequest=restore, convertToLlm=convertToLlm), None, submit)
    await stream.result()
    [projection] = captured
    assert not getCurrentTools(projection.messages)
    assert "chosen" in str(projection.messages) and "other-branch" not in str(projection.messages)
    assert selected == saved and manager.buildSessionProjection().messages == saved


def test_t08_late_receipt_during_next_tool_batch_cannot_displace_its_own_results():
    from misaka.ai.utils.diagnostics import (
        recordProviderRetryEvent,
        recordReplaySubmission,
        trackProviderRequest,
    )

    first, answer = batch("A"), batch("B")
    with trackProviderRequest("fixture"):
        projected = replay([first])
        recordProviderRetryEvent(attempt=True)
        recordReplaySubmission(answer)
    raw = [first, answer, result("A"), result("B")]
    before = deepcopy(raw)
    clean = replay(raw)
    assert clean[:4] == [*projected, answer, result("B")]
    assert clean[-1].role == "user" and "recorded-A" in str(clean[-1].content)
    assert replay(clean) == clean and raw == before
    assert replay([*raw, result("A")]) == clean
    with pytest.raises(ValueError, match="conflict"):
        replay([*raw, result("A", isError=True)])
    reused = answer.model_copy(update={"content": batch("A").content})
    with pytest.raises(ValueError, match="ambiguous"):
        replay([first, reused, result("A")])


def test_t06_t07_fragment_conversion_cannot_dispatch():
    from misaka.ai.utils.diagnostics import (
        recordProviderRetryEvent,
        trackProviderRequest,
    )

    for fragment in (result("A"), batch("A").model_copy(update={"stopReason": "pending"})):
        with trackProviderRequest("offline"):
            assert replay([fragment]) == [fragment]
            with pytest.raises(ValueError, match="incomplete"):
                recordProviderRetryEvent(attempt=True)


def test_t12_checkpoint_db_uri_handles_fragment_and_percent_signs(tmp_path):
    import sqlite3
    from contextlib import closing

    from misaka.extensions.misaka_lcm.host.context_engine import _readable

    folder = tmp_path / "sandbox#project%23"
    folder.mkdir()
    db = folder / "archive.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE valid (id INTEGER)")
    assert _readable(db)
    assert list(tmp_path.iterdir()) == [folder]


@pytest.mark.parametrize("received", [False, True])
async def test_replay_receipt_requires_response_evidence_on_error(received):
    from misaka.ai.types import ErrorEvent, StartEvent, TextDeltaEvent
    from misaka.ai.utils.diagnostics import (
        recordProviderRetryEvent,
        trackProviderRequest,
    )
    from misaka.ai.utils.event_stream import AssistantMessageEventStream

    stream = AssistantMessageEventStream()
    message = batch("B").model_copy(update={"stopReason": "error", "content": []})
    with trackProviderRequest("fixture"):
        replay([batch("A")])
        recordProviderRetryEvent(attempt=True)
        stream.push(StartEvent(partial=message))
        if received:
            stream.push(TextDeltaEvent(contentIndex=0, delta="partial", partial=message))
        stream.push(ErrorEvent(reason="error", error=message))
    terminal = await stream.result()
    notes = [d for d in terminal.diagnostics or [] if d.type == "tool_replay_submitted"]
    assert len(notes) == int(received)
