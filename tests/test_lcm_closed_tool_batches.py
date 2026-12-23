"""Recovered tool batches retain each recorded result through LCM and the next request."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from misaka.ai.api import _openai_sdk, openai_completions
from misaka.ai.api._common import _empty_usage
from misaka.ai.types import Context, Model
from misaka.ai.utils.transcript import normalizeContext
from misaka.core.messages import convertToLlm
from misaka.core.session_manager import SessionManager
from misaka.extensions.misaka_lcm.host import context_engine, ingest
from misaka.extensions.misaka_lcm.host.extension import register
from misaka.utils.values import read_field
from tests.suite_harness import createHarness


def assistant_calls(ids):
    return {"role": "assistant", "content": [
        {"type": "toolCall", "id": id_, "name": "read", "arguments": {"label": id_}} for id_ in ids
    ], "api": "openai-completions", "model": "batch-test", "provider": "fixture",
        "usage": _empty_usage(), "stopReason": "toolUse", "timestamp": 20}


def receipt(id_):
    return {"role": "toolResult", "toolCallId": id_, "toolName": "read",
            "content": [{"type": "text", "text": "recorded-" + id_}], "isError": id_ == "B",
            "timestamp": 30 if id_ == "B" else 31, "details": {"sourceReceipt": "receipt-" + id_}}


def recorded_results(messages):
    return [(read_field(m, "toolCallId"), read_field(read_field(m, "content")[0], "text"),
             read_field(m, "isError"), read_field(m, "details"))
            for m in messages if read_field(m, "role") == "toolResult"]


def batch_model():
    return Model(id="batch-test", name="batch-test", api="openai-completions", provider="fixture",
                 baseUrl="http://127.0.0.1:9/v1", reasoning=False, input=["text"],
                 cost={"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                 contextWindow=32_000, maxTokens=512)


@pytest.mark.asyncio
async def test_closed_batch_survives_preflight_checkpoint_reopen_and_sdk_submission(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MISAKA_OFFLINE", "1")
    monkeypatch.setenv("LCM_CONTEXT_THRESHOLD", "0.03")
    monkeypatch.setenv("LCM_RESERVE_TOKENS_FLOOR", "2048")
    manager = SessionManager.create(str(workspace), str(tmp_path / "sessions"))
    manager.appendMessage({"role": "user", "content": "seed evidence " * 580, "timestamp": 10})
    manager.appendMessage(assistant_calls(["A", "B"]))
    expected = [receipt("A"), receipt("B")]
    entries = {id_: manager.appendMessage(receipt(id_)) for id_ in ("B", "A")}
    manager.appendMessage({"role": "user", "content": "report both observations", "timestamp": 40})
    session_file = Path(manager.getSessionFile())
    manager.rewrite_file()

    def lcm(pi):
        register(pi, kind="bare", workspace=str(workspace), source="test")

    try:
        async with createHarness(models=[{"id": "batch-test", "contextWindow": 32_000}],
                                 sessionManager=manager, extensionFactories=[lcm],
                                 tools=[], settings={"compaction": {"enabled": True}}) as harness:
            session = harness.session
            assert session._hasContextEngine()
            session._refreshFinalizedContext()
            await session.prepareContextMessages(list(session.messages))
            [checkpoint] = [e for e in manager.getBranch() if e["type"] == "compaction"]
            assert recorded_results(checkpoint["contextMessages"]) == recorded_results(expected)
            assert all(read_field(checkpoint["contextMessages"][i], "role") != "toolResult"
                       for i in checkpoint.get("contextSummaries", []))
    finally:
        context_engine.close_all()

    reopened = SessionManager.open(str(session_file))
    reloaded = reopened.buildSessionProjection().messages
    assert recorded_results(reloaded) == recorded_results(expected)
    original = [e for e in reopened.getBranch() if e["id"] in entries.values()]
    assert [e["id"] for e in original] == [entries["B"], entries["A"]]
    assert recorded_results([e["message"] for e in original]) == recorded_results([expected[1], expected[0]])
    payloads = []

    async def capture_sdk(_client, _method, params, *_args):
        payloads.append(copy.deepcopy(params))
        raise ValueError("fixture captured final SDK submission")

    monkeypatch.setattr(_openai_sdk, "_create_with_response", capture_sdk)
    model = batch_model()
    stream = openai_completions.stream(model, normalizeContext(Context(messages=convertToLlm(reloaded))),
                                       {"apiKey": "offline-fixture", "maxRetries": 0})
    await stream.result()
    [payload] = payloads
    assert [(m["tool_call_id"], m["content"]) for m in payload["messages"] if m["role"] == "tool"] == [
        ("A", "recorded-A"), ("B", "recorded-B")]


def test_only_unique_recorded_results_in_one_unbroken_batch_are_reordered():
    native = [assistant_calls(["A", "B"]), receipt("B"), receipt("A")]
    incoming = ingest.Replay(native).messages
    before = copy.deepcopy(incoming)
    ordered = ingest.order_closed_tool_results(incoming, frozenset())
    assert ordered == [incoming[0], incoming[2], incoming[1]]
    assert incoming == before
    assert ingest.order_closed_tool_results(ordered, frozenset()) is ordered

    broken = [
        incoming[:2],  # a tool is still outstanding
        [incoming[0], incoming[1], incoming[1]],  # conflicting or duplicate receipt ID
        [incoming[0], incoming[1], incoming[2], incoming[1]],  # an extra result
        [incoming[0], incoming[1], {"role": "user", "content": "next"}, incoming[2]],
        [incoming[0], {**incoming[1], ingest.SOURCE: 5}, incoming[2]],  # skipped source entry
        [incoming[0], {**incoming[1], ingest.SOURCE: []}, incoming[2]],
        [incoming[0], {k: v for k, v in incoming[1].items() if k != ingest.SOURCE}, incoming[2]],
        [incoming[0], {**incoming[1], "tool_name": "another_tool"}, incoming[2]],
        ingest.Replay([assistant_calls(["A", "A"]), receipt("B"), receipt("A")]).messages,
    ]
    for batch in broken:
        assert ingest.order_closed_tool_results(batch, frozenset()) is batch
    assert ingest.order_closed_tool_results(incoming, frozenset({1})) is incoming
