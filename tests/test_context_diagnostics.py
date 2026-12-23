"""A diagnostic compares local SDK parameters without recording their contents."""

import json
from types import SimpleNamespace

import pytest

from misaka.ai.context_diagnostics import (
    RequestHistory,
    diagnostic_history,
    observe_sdk_params,
)
from misaka.ai.runtime_observation import observation_context, observation_sink
from misaka.cli.trace import _context_requests


def test_final_params_distinguish_append_schema_spelling_and_branch():
    root = SimpleNamespace(getSessionId=lambda: "session", getLeafId=lambda: leaf[0],
                           getEntry=lambda entry: {"parentId": {"b": "a", "c": "a"}.get(entry)})
    leaf = ["a"]
    history = RequestHistory(root)
    model = SimpleNamespace(provider="local", api="openai-completions", id="sample", baseUrl="http://local/v1")
    records = []
    rules = {"role": "system", "content": "secret rules"}
    question = {"role": "user", "content": "secret question"}
    tool = {"type": "function", "function": {"name": "private_tool", "parameters": {"type": "object", "properties": {}}}}
    reordered = {"type": "function", "function": {"name": "private_tool", "parameters": {"properties": {}, "type": "object"}}}

    def submit(id, msgs, tools):
        with observation_context(request_id=id, auxiliary=False):
            observe_sdk_params(model, {"messages": msgs, "tools": tools}, ("none", None))

    with observation_sink(lambda kind, event: records.append(event)), diagnostic_history(history):
        submit("one", [rules], [tool])
        leaf[0] = "b"
        submit("two", [rules, question], [tool])
        submit("three", [rules, question], [reordered])
        submit("four", [{**rules, "content": "changed"}, question], [reordered])
        leaf[0] = "c"
        submit("five", [rules], [tool])

    assert [r["status"] for r in records] == ["baseline", "append", "changed", "changed", "branch_changed"]
    assert records[1]["counts"]["messages_common"] == 1
    assert records[1]["previous_request_id"] == "one"
    assert records[2]["counts"]["tools_first_change"] == 0
    assert records[2]["counts"]["tools_content_changed"] == 0
    assert records[2]["counts"]["tools_key_order_only"] == 1
    assert records[3]["counts"]["system_first_change"] == 0
    assert all(text not in repr(records) for text in ("secret", "private_tool", "http://local"))


async def test_actual_sdk_payload_hook_retries_and_cancellation_are_observer_independent(monkeypatch):
    from misaka.ai.api.openai_completions import stream
    from misaka.ai.types import Context, UserMessage
    from misaka.core.runtime_trace import Scope, SessionTrace, read_trace
    from misaka.utils.js import AbortController
    from tests.http_capture import Reply, captureServer
    from tests.test_openai_runtime_observation import _model, _reply

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    manager = SimpleNamespace(getSessionId=lambda: "compare", getLeafId=lambda: None)
    usage = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
    captures = []
    for enabled in (False, True):
        observer = SessionTrace("compare", scope=Scope(f"compare-{enabled}", enabled))
        hook_count = 0

        def hook(params, _model):
            nonlocal hook_count
            hook_count += 1
            params["messages"][0]["content"] = "private hook mutation"

        def reply(_):
            if len(server.requests) == 1:
                return Reply(429, {"content-type": "application/json", "retry-after-ms": "1"},
                             b'{"error":{"code":"rate_limited","message":"fixture"}}')
            return _reply(usage)

        with captureServer(reply) as server, observation_sink(observer.observe), diagnostic_history(
                RequestHistory(manager) if enabled else None):
            model = _model(server.baseUrl)
            ctx = Context(messages=[UserMessage(content="private source passage", timestamp=0)])
            with observation_context(request_id="active", auxiliary=False):
                message = await stream(model, ctx, {"apiKey": "fixture", "maxRetries": 1, "onPayload": hook}).result()
            assert message.stopReason == "stop"
            captures.append([request.body for request in server.requests])
            assert hook_count == 1 and len(captures[-1]) == 2
            stop = AbortController()
            stop.abort()
            with observation_context(request_id="cancelled", auxiliary=False):
                aborted = await stream(model, ctx, {"apiKey": "fixture", "signal": stop.signal}).result()
            assert aborted.stopReason == "aborted" and len(server.requests) == 2
        events, incomplete = read_trace(f"compare-{enabled}")
        assert not incomplete
        assert "private" not in json.dumps(events)
        diagnostics = [row for row in events if row["event"].startswith("context_")]
        if enabled:
            assert len([r for r in diagnostics if r["event"] == "context_sdk_submit"]) == 2
            [params] = [r for r in diagnostics if r["event"] == "context_sdk_params" and r["request_id"] == "active"]
            assert params["counts"]["payload_hook_changed"] == 1
        else:
            assert not diagnostics
    assert captures[0] == captures[1] and captures[0][0]["messages"][0]["content"] == "private hook mutation"


async def test_prepare_failure_has_no_sdk_submission_or_usage():
    from misaka.agent.agent_loop import agentLoop
    from misaka.agent.types import AgentContext
    from tests.test_agent_loop import config, createUserMessage

    def fail(*_):
        raise RuntimeError("private preparation failure")

    events = []
    with observation_sink(lambda kind, data: events.append({"event": kind, **data})), diagnostic_history(RequestHistory(None)):
        stream = agentLoop([createUserMessage("start")], AgentContext(messages=[], tools=[]),
                           config(prepareRequest=fail), None, lambda *_: pytest.fail("SDK should not be reached"))
        with pytest.raises(RuntimeError, match="private preparation failure"):
            await stream.result()
    [row] = _context_requests(events, [])
    assert row["prepare"] == "error" and row["sdk_submissions"] == 0 and row["http_attempts"] is None
    assert "usage" not in row


def test_run_roles_keep_receipts_unique_and_unknowns_visible():
    from misaka.core.request_usage import summarize_requests

    fields = {"event": "provider_usage", "status": "reported", "raw": None,
              "normalized": {"input": 7, "cache_read": 2, "cache_write": 0, "output": 1, "total": 10}}
    main = {**fields, "request_id": "primary", "session_id": "panel", "purpose": "main"}
    aux = {**fields, "request_id": "summary", "parent_request_id": "primary", "purpose": "lcm_summary",
           "card_id": "card", "estimated_cost_usd": 0.001}
    events = [main, aux, aux, {**fields, "request_id": "unknown-owner"}]
    confirmed = summarize_requests(events, roles=({"card": "reviewer"}, {"panel": "coordinator"}),
                                   include_details=True)["provider_confirmed"]
    assert confirmed["tokens"] == 30
    assert {k: v["tokens"] for k, v in confirmed["by_role"].items()} == {"reviewer": 10, "coordinator": 10, "unknown": 10}
    assert len(confirmed["receipts"]) == 3
    assert confirmed["receipts"][1]["parent_request_id"] == "primary"
    assert confirmed["unpriced_requests"] == 2


def test_lcm_attempts_and_unbound_fallback_are_not_extra_model_requests():
    from misaka.cli.trace import report
    from misaka.core.runtime_trace import Scope, SessionTrace
    trace = SessionTrace("session", scope=Scope("diag-lcm", True))
    trace.observe("model_started", {"request_id": "aux", "auxiliary": True, "purpose": "lcm_summary"})
    trace.observe("context_lcm_attempt", {"request_id": "aux", "parent_request_id": "main", "auxiliary": True,
                  "purpose": "lcm_summary", "status": "total_timeout", "counts": {"total_timeout_ms": 60000}})
    trace.observe("context_lcm_result", {"status": "deterministic_truncation", "counts": {"level": 3}})
    result = report("diag-lcm")
    assert result["usage"]["requests"] == 1
    assert result["context_requests"][0]["lcm_attempts"][0]["status"] == "total_timeout"
    assert result["context_events"][-1]["status"] == "deterministic_truncation"


async def test_native_summary_is_a_child_of_the_observed_main_request():
    from misaka.ai.runtime_observation import observation_metadata
    from misaka.ai.types import SimpleStreamOptions
    from misaka.core.compaction.compaction import completeSummarization

    meta = []

    def stub(*args):
        meta.append(observation_metadata())
        class Stream:
            async def result(self):
                return SimpleNamespace(stopReason="stop")
        return Stream()

    with observation_context(request_id="main", session_id="s"):
        await completeSummarization(None, {}, SimpleStreamOptions(), streamFn=stub)
        assert observation_metadata()["request_id"] == "main"
    assert meta[0]["request_id"] is None and meta[0]["parent_request_id"] == "main"
    assert meta[0]["session_id"] == "s" and meta[0]["purpose"] == "compaction"


def test_provider_coverage_reasons_and_partial_observation():
    def event(name, **fields):
        return {"event": name, "request_id": "r", **fields}
    [row] = _context_requests([
        event("model_started", provider="anthropic", model="claude"),
        event("context_prepare", status="completed"),
        event("context_source", reason="objective_changed", entry_id="e1"),
        event("context_publication", status="committed", reason="summary_updated", entry_id="e2"),
        event("model_finished", status="stop"),
    ], [])
    assert row["sdk_submissions"] is None and row["coverage"] == "partial"
    assert row["objective_entry"] == "e1" and row["published_entry"] == "e2"
    assert row["changes"] == ["objective_changed", "summary_updated"]
    [row] = _context_requests([
        event("context_sdk_params", status="changed", counts={"tools_content_changed": 1,
              "payload_hook_changed": 1, "system_first_change": 0, "messages_first_change": 0}),
        event("context_sdk_submit"),
    ], [])
    assert row["coverage"] == "sdk_params" and row["sdk_submissions"] == 1
    assert {"tools_changed", "system_changed", "payload_hook"} <= set(row["changes"])
