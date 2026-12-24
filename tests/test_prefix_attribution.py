"""Tests for A2 canonical tool schema comparison and A4 lightweight prefix attribution."""
from __future__ import annotations

from misaka.ai.types import Context, SystemMessage, Tool, UserMessage
from misaka.ai.utils.transcript import declarationsEqual, getToolStateChanges
from misaka.cli import trace as trace_cli
from misaka.core.prefix_attribution import (
    PrefixTracker,
    compare_fingerprints,
    fingerprint_context,
)
from misaka.core.runtime_trace import SessionTrace, read_trace, trace_scope


def test_a2_declarations_equal_ignores_dict_key_order_but_preserves_array_order():
    tool_a = Tool(
        name="search",
        description="Search docs",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["query", "limit"],
        },
    )
    tool_b = Tool(
        name="search",
        description="Search docs",
        parameters={
            "required": ["query", "limit"],
            "properties": {"limit": {"type": "integer"}, "query": {"type": "string"}},
            "type": "object",
        },
    )
    tool_reordered_array = Tool(
        name="search",
        description="Search docs",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["limit", "query"],
        },
    )

    assert declarationsEqual(tool_a, tool_b) is True
    delta = getToolStateChanges([tool_a], [tool_b])
    assert delta.toolsAdded == [] and delta.toolsRemoved == []
    assert declarationsEqual(tool_a, tool_reordered_array) is False


def test_a4_prefix_attribution_classifies_append_mutation_system_model_and_ttl():
    sys_msg = SystemMessage(content="Stable policy", timestamp=1)
    u1 = UserMessage(content="First question with SECRET_RAW_PROMPT_999", timestamp=2)
    u2 = UserMessage(content="Follow-up question", timestamp=3)
    u1_edited = UserMessage(content="Edited first question", timestamp=4)

    fp1 = fingerprint_context("openai/gpt-5", Context(messages=[sys_msg, u1]), request_id="r1", timestamp_ms=1000)
    assert "SECRET_RAW_PROMPT_999" not in repr(fp1)

    d_first = compare_fingerprints(None, fp1)
    assert d_first.kind == "first_request" and d_first.first_changed_section == "none"

    fp2 = fingerprint_context("openai/gpt-5", Context(messages=[sys_msg, u1, u2]), request_id="r2", timestamp_ms=5000)
    d_append = compare_fingerprints(fp1, fp2)
    assert d_append.kind == "append_only" and d_append.preserved_prefix_messages == 1 and d_append.total_messages == 2

    fp_mut = fingerprint_context("openai/gpt-5", Context(messages=[sys_msg, u1_edited, u2]), request_id="r3", timestamp_ms=6000)
    d_mut = compare_fingerprints(fp2, fp_mut)
    assert d_mut.kind == "history_mutated" and d_mut.first_changed_section == "messages" and d_mut.first_changed_index == 0

    fp_sys = fingerprint_context(
        "openai/gpt-5",
        Context(messages=[SystemMessage(content="Changed policy", timestamp=1), u1, u2]),
        request_id="r4",
        timestamp_ms=7000,
    )
    d_sys = compare_fingerprints(fp2, fp_sys)
    assert d_sys.kind == "system_changed" and d_sys.first_changed_section == "system"

    fp_model = fingerprint_context("anthropic/claude", Context(messages=[sys_msg, u1, u2]), request_id="r5", timestamp_ms=8000)
    d_model = compare_fingerprints(fp2, fp_model)
    assert d_model.kind == "model_changed" and d_model.first_changed_section == "model"

    fp_ttl = fingerprint_context("openai/gpt-5", Context(messages=[sys_msg, u1, u2]), request_id="r6", timestamp_ms=1000 + 6 * 60 * 1000)
    d_ttl = compare_fingerprints(fp1, fp_ttl)
    assert d_ttl.kind == "ttl_expired" and d_ttl.preserved_prefix_messages == 1


def test_a4_prefix_diff_trace_roundtrip_and_cli_prefix_view(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    run_id = "run_prefix_test_01"
    tracker = PrefixTracker()
    sys_msg = SystemMessage(content="Policy", timestamp=1)
    u1 = UserMessage(content="Q1", timestamp=2)
    u2 = UserMessage(content="Q2", timestamp=3)

    d1 = tracker.observe(run_id, "openai/gpt-5", Context(messages=[sys_msg, u1]), request_id="req1", timestamp_ms=1000)
    d2 = tracker.observe(run_id, "openai/gpt-5", Context(messages=[sys_msg, u1, u2]), request_id="req2", timestamp_ms=2000)

    with trace_scope(run_id, False):
        trace = SessionTrace(run_id)
        trace.observe(
            "context_prefix_diff",
            {"request_id": "req1", "status": d1.kind, "reason": d1.first_changed_section, "counts": d1.as_counts()},
        )
        trace.observe(
            "context_prefix_diff",
            {
                "request_id": "req2",
                "previous_request_id": d2.previous_request_id,
                "status": d2.kind,
                "reason": d2.first_changed_section,
                "counts": d2.as_counts(),
            },
        )

    events, incomplete = read_trace(run_id)
    assert not incomplete
    prefix_events = [ev for ev in events if ev["event"] == "context_prefix_diff"]
    assert [ev["status"] for ev in prefix_events] == ["first_request", "append_only"]

    rc = trace_cli.run(["show", run_id, "--prefix"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Prefix attribution for run_prefix_test_01 (2 requests)" in out
    assert "#1 first_request" in out
    assert "#2 append_only (1/2 msgs preserved)" in out
