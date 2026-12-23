"""Usage keeps unknown receipts unknown and never adds cache or reasoning twice."""
from __future__ import annotations

import json

from misaka.ai.runtime_observation import observation_sink
from misaka.core.request_usage import summarize_requests
from misaka.core.runtime_trace import Scope, SessionTrace, read_trace


def _receipt(request_id, *, status="reported", normalized=None, price=None, purpose="main", parent=None):
    row = {
        "event": "provider_usage",
        "request_id": request_id,
        "purpose": purpose,
        "status": status,
        "raw": {},
        "normalized": normalized,
        "issues": [],
    }
    if price is not None:
        row["estimated_cost_usd"] = price
    if parent:
        row["parent_request_id"] = parent
    return row


def test_usage_separates_sent_cache_miss_output_reasoning_and_unknown_cost():
    reported = {
        "input": 40, "cache_read": 60, "cache_write": 0,
        "output": 20, "reasoning": 5, "total": 120,
    }
    events = [
        {"event": "model_started", "request_id": "main", "run_id": "r_1", "card_id": "t_1",
         "card_attempt": 2, "purpose": "main"},
        {"event": "http_attempt", "request_id": "main", "attempt": 1},
        {"event": "http_attempt", "request_id": "main", "attempt": 1},
        _receipt("main", normalized=reported),
        _receipt("main", normalized=reported),
        {"event": "request_payload", "request_id": "main", "counts": {"estimated_input": 95}},
        {"event": "context_retrieval", "request_id": "main", "counts": {"hits": 3, "misses": 1}},
        {"event": "context_citations", "request_id": "main", "counts": {"citations": 2}},
        {"event": "context_lcm_result", "request_id": "main", "counts": {"source_tokens": 500}},
        _receipt("partial", status="partial", normalized={"input": 9}),
        _receipt("conflict", status="conflicting", normalized=reported),
        {"event": "model_started", "request_id": "missing"},
    ]
    result = summarize_requests(events, include_details=True)
    assert result["requests"] == 4
    assert result["http_attempts"] == 1
    assert result["sent_input_tokens"] == 100
    assert result["cache_miss_tokens"] == 40
    assert result["reasoning_tokens"] == 5
    assert result["estimated_input_tokens"] == 95
    assert result["retrieval"] == {"hits": 3, "misses": 1, "citations": None, "errors": None, "events": 1}
    assert result["citations"]["citations"] == 2
    assert result["compression"]["source_tokens"] == 500
    confirmed = result["provider_confirmed"]
    assert confirmed["tokens"] == 120 and confirmed["sent_input"] == 100
    assert confirmed["estimated_cost_usd"] is None
    assert (confirmed["missing"], confirmed["partial"], confirmed["conflicting"]) == (1, 1, 1)
    main = next(item for item in confirmed["receipts"] if item["request_id"] == "main")
    assert main["sent_input"] == 100 and main["cache_miss"] == 40
    assert main["reasoning"] == 5 and main["network_attempt_count"] == 1
    assert main["run_id"] == "r_1" and main["card_id"] == "t_1" and main["card_attempt"] == 2
    assert "tokens" not in next(item for item in confirmed["receipts"] if item["request_id"] == "partial")
    assert "tokens" not in next(item for item in confirmed["receipts"] if item["request_id"] == "conflict")


def test_missing_measurements_stay_none_instead_of_zero():
    result = summarize_requests([{ "event": "model_started", "request_id": "lost" }], include_details=True)
    assert result["reported_tokens"] is None
    assert result["sent_input_tokens"] is None
    assert result["cache_miss_tokens"] is None
    assert result["reasoning_tokens"] is None
    assert result["estimated_input_tokens"] is None
    assert result["retrieval"] is None and result["citations"] is None and result["compression"] is None
    assert result["provider_confirmed"]["estimated_cost_usd"] is None


def test_trace_records_only_counts_for_payload_retrieval_citations_and_compression(monkeypatch, tmp_path):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    trace = SessionTrace("usage-fixture", scope=Scope("usage-fixture", False))
    with observation_sink(trace.observe):
        trace.observe("model_started", {"request_id": "main", "purpose": "main"})
        trace.observe("request_payload", {"request_id": "main", "counts": {"estimated_input": 10}})
        trace.observe("context_retrieval", {"counts": {"hits": 1, "misses": 0}})
        trace.observe("context_lcm_result", {"counts": {"source_tokens": 50}})
        trace.receipt({"role": "assistant", "requestId": "main", "content": [
            {"type": "text", "text": "PRIVATE_ANSWER [lcm:12:0-4] [1:2] [lcm:12:0-4]"}
        ]}, "entry")
    events, incomplete = read_trace("usage-fixture")
    assert not incomplete
    assert "PRIVATE_ANSWER" not in json.dumps(events)
    summary = summarize_requests(events, include_details=True)
    assert summary["retrieval"]["hits"] == 1
    assert summary["citations"]["citations"] == 2
    assert summary["compression"]["source_tokens"] == 50
    assert summary["estimated_input_tokens"] == 10
