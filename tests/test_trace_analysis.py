"""Provider totals and local diagnostics must remain independent."""

import json

from misaka.cli import trace


def test_analyze_cli_accounts_for_nested_summary_and_no_double_billing(
    monkeypatch, capsys
):
    events = []

    def add(event, rid, ms, **more):
        events.append(
            dict(
                event=event,
                request_id=rid,
                at_ns=ms * 1_000_000,
                card_id="a",
                generation=1,
                purpose="main" if rid == "m" else "lcm_summary",
                **more,
            )
        )

    add("model_started", "m", 0, phase="research")
    add("model_started", "s", 10, parent_request_id="m")
    usage = {
        "input": 100,
        "cache_read": 900,
        "cache_write": 0,
        "output": 100,
        "reasoning": 80,
        "total": 1100,
    }
    for _ in range(2):
        add(
            "provider_usage",
            "s",
            75,
            status="reported",
            normalized=usage,
            raw={"total_tokens": 1100},
        )
    add("model_finished", "s", 80, duration_ms=70, http_attempts=1)
    add(
        "context_publication",
        "m",
        86,
        reason="overflow_recovery",
        counts={"visible_nodes": 4},
    )
    add(
        "context_sdk_params",
        "m",
        87,
        status="changed",
        counts={"messages_first_change": 1},
    )
    add(
        "provider_usage",
        "m",
        99,
        status="reported",
        normalized=usage,
        raw={"total_tokens": 1100},
    )
    add("context_citations", "m", 98, counts={"citations": 2})
    add("tool_returned", "m", 99, tool="doc_verify", status="ok")
    add("model_finished", "m", 100, duration_ms=100, http_attempts=1)
    add("model_started", "lost", 200)
    monkeypatch.setattr(trace, "read_trace", lambda _: (events, False))
    assert trace.run(["analyze", "fixture", "--by", "card", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["totals"]["total"] == out["groups"]["a"]["total"] == 2200
    assert out["totals"]["reasoning"] == 160
    assert out["totals"]["citations"] == out["groups"]["a"]["citations"] == 2
    assert out["totals"]["quotation_checks"] == out["groups"]["a"]["quotation_checks"] == 1
    assert out["totals"]["missing"] == 1
    assert out["totals"]["exclusive_ms"] == 100
    assert out["requests"][0]["publication"]["reason"] == "overflow_recovery"


def test_components_only_retain_sizes():
    from misaka.ai.context_diagnostics import input_composition

    counts = input_composition(
        {
            "messages": [
                {"role": "system", "content": "SYSTEM_SECRET"},
                {"role": "user", "content": "USER_SECRET"},
                {"role": "tool", "content": "TOOL_SECRET", "name": "read"},
            ],
            "tools": [{"name": "SECRET"}],
        }
    )
    assert all(type(n) is int for n in counts.values())
    assert (
        counts["est_system"]
        and counts["est_user"]
        and counts["est_material"]
        and counts["est_tools"]
    )
    assert "SECRET" not in repr(counts)


def test_distinguishes_exact_compaction_scaffolds_from_quoted_markers():
    from types import SimpleNamespace

    from misaka.ai.context_diagnostics import _source_types, input_composition

    entries = {
        "s": {
            "type": "compaction",
            "details": {"lcm": {"scaffolds": [0]}},
            "contextMessages": [
                {"role": "user", "content": "generated"},
                {"role": "user", "content": "summary tag"},
            ],
        },
        "t": {
            "type": "custom_message",
            "customType": "research-phase",
            "parentId": "s",
            "content": "assigned",
        },
    }
    origins = _source_types(
        SimpleNamespace(getLeafId=lambda: "t", getEntry=entries.get)
    )
    params = {
        "messages": [
            {"role": "user", "content": value}
            for value in ["generated", "summary tag", "assigned"]
        ],
        "reasoning_effort": "none",
    }
    result = input_composition(params, origins)
    assert result["est_summary"] and result["est_research_task"] and result["est_user"]
    assert result["wire_reasoning_none"] == 1
    assert (
        sum(v for k, v in result.items() if k.startswith("est_"))
        == input_composition(params)["est_user"]
    )
