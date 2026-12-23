import json

import pytest

from misaka.ai.api.openai_completions import stream
from misaka.ai.runtime_observation import observation_context, observation_sink
from misaka.ai.types import Context, Model, UserMessage
from misaka.cli.trace import _usage
from misaka.utils.js import AbortController
from tests.http_capture import Reply, captureServer


def _model(url):
    return Model.model_validate({
        "id": "fixture", "name": "Fixture", "provider": "test", "api": "openai-completions", "baseUrl": url + "/v1",
        "reasoning": False, "input": ["text"], "contextWindow": 1000, "maxTokens": 100,
        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
    })


def _reply(usage, *, finished=True):
    chunk = {"id": "fixture-response", "object": "chat.completion.chunk", "model": "fixture",
             "choices": [{"index": 0, "delta": {"content": "text"}, "finish_reason": "stop" if finished else None}]}
    if usage is not None:
        chunk["usage"] = usage
    return Reply(body=("data: " + json.dumps(chunk) + "\n\n" + ("data: [DONE]\n\n" if finished else "")).encode())


async def _observe(server, **options):
    observations = []
    with observation_sink(lambda kind, data: observations.append((kind, data))), observation_context(request_id="local-request"):
        context = Context(messages=[UserMessage(content="hi", timestamp=0)])
        message = await stream(_model(server.baseUrl), context, {"apiKey": "fixture", **options}).result()
    assert all(data["request_id"] == "local-request" for _, data in observations)
    return message, observations


@pytest.mark.parametrize("reported_model", ["fixture", "upstream-version", None])
async def test_complete_usage_survives_empty_tail_and_stream_interruption(monkeypatch, reported_model):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    first = {"id": "completion", "choices": [], "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}}
    if reported_model is not None:
        first["model"] = reported_model
    # No finish_reason and no [DONE] after the empty tail.
    body = "".join("data: " + json.dumps(c) + "\n\n" for c in (first, {"choices": [], "usage": {}}))
    with captureServer(lambda _: Reply(body=body.encode())) as server:
        message, events = await _observe(server)
    receipt = dict(events)["provider_usage"]
    assert message.stopReason == "error" and message.usage.totalTokens == 10
    assert receipt["reported_model"] == reported_model
    assert receipt["status"] == "reported" and receipt["normalized"]["total"] == 10


_TEN = {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}
_STOP = [{"index": 0, "delta": {}, "finish_reason": "stop"}]


async def _read_usage_frames(monkeypatch, frames, *, observing=True):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    body = "".join("data: " + json.dumps({"id": "same-response", **frame}) + "\n\n" for frame in frames)
    with captureServer(lambda _: Reply(body=(body + "data: [DONE]\n\n").encode())) as server:
        if not observing:
            context = Context(messages=[UserMessage(content="hi", timestamp=0)])
            return await stream(_model(server.baseUrl), context, {"apiKey": "fixture"}).result(), None
        message, events = await _observe(server)
    receipts = [data for kind, data in events if kind == "provider_usage"]
    assert len(receipts) == 1
    summary = _usage([{"event": kind, **data} for kind, data in events])
    assert summary["requests"] == summary["http_attempts"] == 1
    return message, summary["provider_confirmed"]


@pytest.mark.parametrize("tail", [
    {"prompt_tokens": 8}, {"completion_tokens": 2}, {"total_tokens": 10},
    {"prompt_tokens": 8, "completion_tokens": None, "total_tokens": 10},
    {"unexpected": "metadata"}, {"completion_tokens_details": {"reasoning_tokens": 1}},
])
async def test_usage_frames_complete_receipt_survives_a_nonempty_partial_tail(monkeypatch, tail):
    first = {**_TEN, "prompt_cache_hit_tokens": 3, "prompt_cache_miss_tokens": 5}
    message, confirmed = await _read_usage_frames(monkeypatch, [
        {"choices": _STOP, "usage": first}, {"choices": [], "usage": tail},
    ])
    assert message.stopReason == "stop"
    assert (message.usage.input, message.usage.cacheRead, message.usage.output, message.usage.totalTokens) == (5, 3, 2, 10)
    assert confirmed["tokens"] == 10 and confirmed["requests"] == 1
    assert confirmed["partial"] == confirmed["conflicting"] == 0


@pytest.mark.parametrize("observing", [True, False])
@pytest.mark.parametrize("finished", [True, False])
async def test_usage_frames_conflicting_terminal_receipts_are_not_charged_or_overwritten(monkeypatch, observing, finished):
    message, confirmed = await _read_usage_frames(monkeypatch, [
        {"choices": _STOP if finished else [], "usage": _TEN},
        {"choices": [], "usage": {**_TEN, "prompt_tokens": 9, "total_tokens": 11}},
        {"choices": [], "usage": _TEN},
    ], observing=observing)
    assert message.stopReason == ("stop" if finished else "error")
    assert message.usage.totalTokens == 10
    if observing:
        assert confirmed["conflicting"] == 1
        assert confirmed["requests"] == confirmed["tokens"] == confirmed["missing"] == 0


async def test_usage_frames_without_diagnostics_keep_first_complete_on_conflict(monkeypatch):
    message, _ = await _read_usage_frames(monkeypatch, [
        {"choices": _STOP, "usage": _TEN},
        {"choices": [], "usage": {**_TEN, "prompt_tokens": 9, "total_tokens": 11}},
    ], observing=False)
    assert message.usage.totalTokens == 10


@pytest.mark.parametrize("diagnostics", [True, False])
async def test_usage_frames_conflicting_totals_survive_trace_round_trip(monkeypatch, tmp_path, diagnostics):
    from misaka.core.runtime_trace import read_trace, trace_scope

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    with trace_scope("c5-completion", diagnostics), observation_context(request_id="request-a"):
        message, _ = await _read_usage_frames(monkeypatch, [
            {"choices": _STOP, "usage": _TEN},
            {"choices": [], "usage": {**_TEN, "prompt_tokens": 9, "total_tokens": 11, "unknown": "hidden"}},
        ], observing=False)
    events, incomplete = read_trace("c5-completion")
    [receipt] = [item for item in events if item["event"] == "provider_usage"]
    assert not incomplete and message.usage.totalTokens == 10
    assert receipt["raw"]["total_tokens"] == 10 and receipt["counts"]["conflict.total_tokens"] == 11
    assert receipt["request_id"] == "request-a" and "hidden" not in repr(events)
    confirmed = _usage(events)["provider_confirmed"]
    assert confirmed["conflicting"] == 1 and confirmed["requests"] == confirmed["tokens"] == 0


async def test_usage_frames_stream_progress_and_duplicate_final_are_one_receipt(monkeypatch):
    progress = [{"choices": [{"index": 0, "delta": {"content": "a"}}],
                 "usage": {"prompt_tokens": 8, "completion_tokens": output, "total_tokens": 8 + output}}
                for output in (0, 1)]
    message, confirmed = await _read_usage_frames(monkeypatch, [
        *progress, {"choices": _STOP, "usage": _TEN}, {"choices": [], "usage": _TEN},
    ])
    assert message.usage.totalTokens == confirmed["tokens"] == 10
    assert confirmed["requests"] == 1 and confirmed["conflicting"] == 0


@pytest.mark.parametrize("richer_first", [True, False])
async def test_usage_frames_compatible_terminal_receipts_keep_cache_details(monkeypatch, richer_first):
    rich = {**_TEN, "prompt_cache_hit_tokens": 3, "prompt_cache_miss_tokens": 5}
    first, second = (rich, _TEN) if richer_first else (_TEN, rich)
    message, confirmed = await _read_usage_frames(monkeypatch, [
        {"choices": _STOP, "usage": first}, {"choices": [], "usage": second},
    ])
    assert (message.usage.input, message.usage.cacheRead) == (5, 3)
    assert confirmed["tokens"] == 10 and confirmed["conflicting"] == 0


async def test_usage_frames_choice_fallback_works_with_top_level_metadata(monkeypatch):
    message, confirmed = await _read_usage_frames(monkeypatch, [
        {"choices": [{**_STOP[0], "usage": _TEN}], "usage": {"provider": "fixture"}},
    ])
    assert message.usage.totalTokens == confirmed["tokens"] == 10


async def test_sdk_clears_main_identity_and_purpose_before_starting_warmer(monkeypatch):
    from misaka.ai.providers.faux import fauxAssistantMessage
    from misaka.ai.runtime_observation import request_identity, request_purpose
    from misaka.core.cache_warmer import CacheWarmer
    from misaka.core.sdk import createAgentSession
    from tests.suite_harness import createHarness

    starts = []
    monkeypatch.setattr(CacheWarmer, "start", lambda *_: starts.append((request_identity(), request_purpose())))
    async with createHarness() as h:
        h.setResponses([fauxAssistantMessage("done")])
        built = await createAgentSession({"model": h.session.model, "modelRuntime": h.session._modelRuntime,
                                         "sessionManager": h.session.sessionManager, "settingsManager": h.session.settingsManager,
                                         "resourceLoader": h.session._resourceLoader, "noTools": "builtin"})
        session = built["session"]
        try:
            await session.prompt("one request")
        finally:
            session.dispose()
    assert starts == [(None, "cache_warm")]


@pytest.mark.parametrize("reported_total", [12, 15])
async def test_provider_usage_compares_independent_reported_total(monkeypatch, reported_total):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    raw = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": reported_total,
           "prompt_cache_hit_tokens": 3, "prompt_cache_miss_tokens": 7,
           "completion_tokens_details": {"reasoning_tokens": 1}, "unexpected": "not numeric metadata"}
    with captureServer(lambda _request: _reply(raw)) as server:
        result, observations = await _observe(server)

    assert result.stopReason == "stop"
    record = dict(observations)["provider_usage"]
    assert record["status"] == ("reported" if reported_total == 12 else "conflicting")
    assert record["raw"]["total_tokens"] == reported_total
    assert "unexpected" not in record["raw"]
    assert record["normalized"] == {"input": 7, "output": 2, "cache_read": 3, "cache_write": 0, "total": 12, "reasoning": 1}
    assert record["issues"] == ([] if reported_total == 12 else ["total_tokens_mismatch"])


@pytest.mark.parametrize("cache", [10, -3])
async def test_conflicting_provider_counts_are_kept_for_inspection_but_not_summed(monkeypatch, cache):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    valid = {"prompt_tokens": 7, "completion_tokens": 1, "total_tokens": 8}
    inconsistent = {"prompt_tokens": 2, "completion_tokens": 0, "total_tokens": 2, "cached_tokens": cache}
    with captureServer(lambda _request: _reply(inconsistent)) as server:
        _, bad = await _observe(server)
    with captureServer(lambda _request: _reply(valid)) as server:
        _, other = await _observe(server)
    record = dict(bad)["provider_usage"]
    assert record["raw"]["cached_tokens"] == cache
    assert record["issues"]
    events = [{"event": "provider_usage", **record},
              {"event": "provider_usage", **dict(other)["provider_usage"], "request_id": "good"}]
    result = _usage(events)
    assert result["conflicting"] == 1 and result["reported"] == 1
    assert result["reported_tokens"]["total"] == 8
    # Older v1 traces used the reported status even when they carried a warning.
    events[0]["status"] = "reported"
    assert _usage(events) == result


@pytest.mark.parametrize("reported", [True, False])
async def test_explicit_zero_is_distinct_from_missing_usage_when_stream_ends(monkeypatch, reported):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    raw = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0} if reported else None
    with captureServer(lambda _request: _reply(raw, finished=reported)) as server:
        result, observations = await _observe(server)

    assert result.stopReason == ("stop" if reported else "error")
    record = dict(observations)["provider_usage"]
    assert record["status"] == ("reported" if reported else "missing")
    if reported:
        assert record["normalized"]["total"] == 0
    else:
        assert "normalized" not in record
    summary = _usage([{"event": "provider_usage", **record}])
    assert summary["missing"] == int(not reported)
    assert (None if not reported else 0) == (summary["reported_tokens"] or {}).get("total")


async def test_partial_provider_usage_keeps_field_presence_outside_reported_totals(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with captureServer(lambda _request: _reply({"prompt_tokens": 9, "completion_tokens": None})) as server:
        _, observations = await _observe(server)
    record = dict(observations)["provider_usage"]
    assert record["status"] == "partial"
    assert record["raw"] == {"prompt_tokens": 9}
    assert record["present"] == ["prompt_tokens", "completion_tokens"]
    summary = _usage([{"event": "provider_usage", **record}])
    assert summary["partial"] == 1 and summary["reported_tokens"] is None


@pytest.mark.parametrize("code,attempts,stop", [("rate_limited", 2, "stop"), ("insufficient_quota", 1, "error")])
async def test_http_attempt_events_match_transport_retry_and_quota_rejection(monkeypatch, code, attempts, stop):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")

    def reply(_request):
        if len(server.requests) == 1:
            body = json.dumps({"error": {"message": "fixture", "code": code}}).encode()
            return Reply(429, {"content-type": "application/json", "retry-after-ms": "1"}, body)
        return _reply({"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12})

    with captureServer(reply) as server:
        result, observations = await _observe(server, maxRetries=1)

    assert len(server.requests) == attempts
    assert result.stopReason == stop
    assert [data["attempt"] for kind, data in observations if kind == "http_attempt"] == list(range(1, attempts + 1))
    statuses = [data["status_code"] for kind, data in observations if kind == "http_response"]
    assert statuses == ([429, 200] if attempts == 2 else [429])
    assert dict(observations)["provider_usage"]["status"] == ("reported" if attempts == 2 else "missing")


async def test_abort_before_dispatch_has_no_http_attempt(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    controller = AbortController()
    controller.abort()
    with captureServer() as server:
        result, observations = await _observe(server, signal=controller.signal)

    assert result.stopReason == "aborted"
    assert not server.requests
    assert [kind for kind, _ in observations] == ["http_observable", "provider_usage"]


def test_circuit_and_budget_refusals_are_distinct_from_missing_usage():
    requests = [
        {"event": "model_started", "request_id": "stopped"},
        {"event": "circuit_rejected", "request_id": "stopped"},
        {"event": "model_finished", "request_id": "stopped", "http_attempts": 0},
        {"event": "budget_refused", "request_id": "over-budget"},
        {"event": "model_finished", "request_id": "stream-interrupted"},
    ]
    result = _usage(requests)
    assert result["requests"] == 3 and result["http_attempts"] == 0
    assert result["circuit_refused"] == result["budget_refused"] == result["missing"] == 1
    assert result["reported_tokens"] is None
