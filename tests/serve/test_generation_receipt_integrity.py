from types import SimpleNamespace

import pytest

from misaka.serve import desk_model, generation


def reply(stop, total=24, reasoning=6, body=""):
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking="never expose"),
                 SimpleNamespace(type="text", text=body)],
        stopReason=stop,
        usage=SimpleNamespace(totalTokens=total, input=14, output=7, cacheRead=3,
                              cacheWrite=0, reasoning=reasoning, cost=None),
    )


@pytest.mark.parametrize("stop", ["error", "aborted", "toolUse"])
def test_metered_failure_keeps_receipt_without_returning_private_text(stop):
    record = desk_model._incomplete_response(reply(stop, body="unfinished"), {"wireOutput":7})
    assert record.tokens == 24 and record.stop_reason == stop
    assert not record.visible_empty and not record.reasoning_only
    assert record.usage["reportedReasoning"] == 6 and record.usage["wireOutput"] == 7
    assert "never expose" not in repr(record.usage) and "unfinished" not in repr(record.usage)


def test_unmetered_failure_and_contradictory_usage_remain_unknown():
    assert desk_model._incomplete_response(reply("error", total=0), {}) is None
    assert desk_model._incomplete_response(reply("aborted", total=22), {}) is None
    assert desk_model._incomplete_response(reply("error", reasoning=8), {}) is None


def test_non_reasoning_output_is_an_estimate_only_when_breakdown_is_reported():
    assert generation.usage_info(reply("stop").usage)["nonReasoningOutput"] == 1
    assert generation.usage_info(reply("stop", reasoning=None).usage)["nonReasoningOutput"] is None
