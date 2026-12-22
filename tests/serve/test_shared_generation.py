"""The one-shot Desk adapter and managed native requests apply one generation policy."""
import asyncio
import copy
from types import SimpleNamespace

import pytest

from misaka.ai.providers.faux import fauxAssistantMessage
from misaka.ai.runtime_observation import observation_context, observation_sink
from misaka.ai.types import Context, SimpleStreamOptions
from misaka.ai.utils.diagnostics import recordProviderRetryEvent
from misaka.ai.utils.event_stream import AssistantMessageEventStream, spawn_stream_task
from misaka.core import generation as core
from misaka.core.model_controls import capability
from misaka.core.platform import metering
from misaka.serve import desk_model, generation, research_store
from tests.serve.test_desk import desk as desk  # noqa: PLC0414
from tests.serve.test_desk import fake_model as fake_model  # noqa: PLC0414
from tests.serve.test_research_calls import study as study  # noqa: PLC0414


def model():
    return SimpleNamespace(id="local", provider="fixture", api="openai-completions",
                           baseUrl="http://127.0.0.1:10990/v1", contextWindow=4096, maxTokens=1024,
                           reasoning=False, thinkingLevelMap=None)


def delivered(stop="stop", body="original finding", *, total=24):
    result = fauxAssistantMessage(body, {"stopReason":stop})
    result.usage = result.usage.model_copy(update={"input":14, "cacheRead":3, "cacheWrite":0, "output":7,
                                                   "reasoning":6, "totalTokens":total})
    return result


async def lightweight(monkeypatch, selected, packet, sent, config, result):
    from misaka.cli import auth_overview
    from misaka.config import profiles

    def send(target, context, opts):
        assert len(context.messages) == 1 and not context.tools and opts.maxRetries == 0
        stream = AssistantMessageEventStream()
        payload = opts.onPayload(copy.deepcopy(packet), target)
        recordProviderRetryEvent(attempt=True)
        sent.append(payload)
        stream.end(result)
        return stream

    async def runtime(**kwargs):
        return SimpleNamespace(runtime=SimpleNamespace(getModel=lambda *_: selected, streamSimple=send))

    monkeypatch.setattr(auth_overview, "create_auth_runtime", runtime)
    monkeypatch.setattr(profiles, "resolve_model_reference", lambda ref,*args,**kw: ref)
    return await desk_model.ask("fixture/local", "test", lambda: None, config)


async def managed(selected, packet, sent, result, *, target=None):
    async def existing(payload, actual):
        return {**payload, **copy.deepcopy(packet)}

    def send(opts):
        stream = AssistantMessageEventStream()

        async def generate():
            try:
                payload = await opts.onPayload({}, target or selected)
                recordProviderRetryEvent(attempt=True)
            except ValueError as exc:
                stream.end(fauxAssistantMessage([], {"stopReason":"error", "errorMessage":str(exc)}))
                return
            sent.append(payload)
            stream.end(result)

        spawn_stream_task(generate(), stream=stream)
        return stream

    stream = metering.meter(selected, Context(messages=[]), SimpleStreamOptions(maxTokens=750, onPayload=existing), send)
    reply = await asyncio.wait_for(stream.result(), 10)
    await stream.settled()
    return reply


async def test_both_paths_measure_same_final_packet(study, monkeypatch):
    con, rid = study
    events, sent = [], []
    selected = model()
    packet = {"messages":[{"role":"system","content":"author instructions"},
                          {"role":"user","content":"archival excerpt"}],"max_tokens":750}
    config = generation.resolve(capability(selected), {"maxOutput":750}, research=True)
    with observation_sink(lambda name, fields: events.append((name,fields))):
        with observation_context(request_id="lightweight"):
            result = await lightweight(monkeypatch, selected, packet, sent, config, delivered())
        with observation_context(request_id="native"):
            reply = await managed(selected, packet, sent, delivered())
    assert result[0] == "original finding" and reply.stopReason == "stop"
    assert sent == [packet, packet]
    first, second = [row for name,row in events if name=="request_payload"]
    assert [first["request_id"], second["request_id"]] == ["lightweight", "native"]
    assert first["counts"] == second["counts"]
    assert first["counts"]["estimated_input"] == result[-1]["estimatedInput"]
    assert "archival excerpt" not in str(events)
    assert research_store.call_status(con, rid, 2)["confirmed"] == 1


async def test_legacy_single_turn_measured_and_no_additional_return_fields(monkeypatch):
    sent, records = [], []
    selected = model()
    with observation_sink(lambda name, fields: records.append((name, fields))):
        report = await lightweight(monkeypatch, selected, {"messages":[{"content":"input"}]},
                                   sent, None, delivered())
    assert len(report) == 4 and len(sent) == 1
    [payload] = [row for name, row in records if name == "request_payload"]
    assert payload["counts"]["estimated_input"] > 0
    with pytest.raises(desk_model.Unsent):
        await lightweight(monkeypatch, selected, {"max_tokens": 1200}, sent, None, delivered())
    assert len(sent) == 1


@pytest.mark.parametrize("packet", [
    {"max_tokens":751}, {"max_output_tokens":0}, {"max_tokens":500,"max_completion_tokens":910},
    {"model":"other", "max_tokens":750}, {"inferenceConfig":{"maxTokens":751}},
    {"messages":[{"role":"user","content":"large input "*6000}], "max_tokens":750}])
async def test_both_paths_reject_before_charge(study, monkeypatch, packet):
    con, rid = study
    selected, sent = model(), []
    config = generation.resolve(capability(selected), {"maxOutput":750}, research=True)
    with pytest.raises(desk_model.Unsent):
        await lightweight(monkeypatch, selected, packet, sent, config, delivered())
    reply = await managed(selected, packet, sent, delivered())
    assert not sent and reply.stopReason == "error" and reply.retryStop != "unconfirmed_delivery"
    assert research_store.call_status(con, rid, 2)["remaining"] == 2


async def test_recipient_change_before_wire_is_unsent(study):
    selected, actual, sent = model(), model(), []
    actual.baseUrl = "http://127.0.0.1:10001/v1"
    reply = await managed(selected, {"max_tokens":750}, sent, delivered(), target=actual)
    assert not sent and reply.stopReason == "error"
    assert research_store.call_status(*study, 2)["remaining"] == 2


async def test_known_metered_failures_are_not_charged_as_unknown(study):
    con, rid = study
    for total in (24, 25):
        sent = []
        reply = await managed(model(), {"max_tokens":750}, sent, delivered("error", "partial", total=total))
        assert len(sent) == 1 and reply.stopReason == "error"
        assert (reply.retryStop == "unconfirmed_delivery") == (total != 24)
    counts = research_store.call_status(con, rid, 2)
    assert counts["confirmed"] == counts["unknown"] == 1


@pytest.mark.parametrize(("stop", "body", "kind"), [
    ("length", "first paragraph", "truncated"), ("stop", "answer", "complete"),
    ("length", "", "reasoning_only"), ("stop", "", "empty"), ("error", "fragment", "failed")])
def test_shared_receipt_states(stop, body, kind):
    message = delivered(stop, body)
    receipt = core.classify(message)
    assert receipt.kind == kind
    assert receipt.reconciled and receipt.text == body
    assert not body or body not in repr(receipt)
    assert not body or body not in repr(receipt.usage)


def test_native_tool_use_not_a_manuscript():
    message = SimpleNamespace(stopReason="toolUse", usage=delivered().usage, content=[
        SimpleNamespace(type="thinking", thinking="hidden"),
        SimpleNamespace(type="toolCall", arguments={"raw":"restricted"})])
    assert core.classify(message, tools=True).kind == "tool"
    assert core.classify(message).kind == "failed"
    assert "hidden" not in repr(core.classify(message))
    assert "restricted" not in repr(core.classify(message, tools=True))


async def test_approved_qwen_off_for_both_paths_and_rejection_of_conflict():
    selected = model()
    selected.id = "Qwen"
    selected.reasoning = True
    selected.baseUrl = "https://hpc-api.westlake.edu.cn/v1"
    config = core.resolve(capability(selected), {"maxOutput":750}, research=True)
    packet = {"model":"Qwen", "max_tokens":750}
    assert core.prepare(packet, selected, config)["wireReasoning"] == "disabled"
    opts = {"maxTokens":750}
    refused = []
    core.bind_native(opts, selected, 0, lambda:refused.append(True))
    assert await opts["onPayload"]({"model":"Qwen","max_tokens":750}, selected) == packet
    with pytest.raises(core.InvalidSettings):
        await opts["onPayload"]({"chat_template_kwargs":{"enable_thinking":True}}, selected)
    assert refused == [True]


async def test_plain_call_does_not_acquire_a_study_policy(monkeypatch):
    monkeypatch.delenv("MISAKA_MANAGED_RESEARCH", raising=False)
    monkeypatch.setattr(metering.budget, "ledger", lambda:None)
    options = SimpleStreamOptions(maxTokens=750)
    assert metering.meter(model(), Context(messages=[]), options, lambda value:value) is options


@pytest.mark.parametrize(("stop", "kind"), [("stop","complete"), ("length","truncated"), ("toolUse","tool")])
@pytest.mark.parametrize("conflict", [False, True])
async def test_delivery_and_usage_status_are_independent(study, monkeypatch, stop, kind, conflict):
    from misaka.ai.api._common import _empty_usage
    from misaka.ai.types import ToolCall

    con, rid = study
    selected, sent = model(), []
    result = delivered(stop, "reply text", total=25)
    if not conflict:
        result.usage = _empty_usage()
    if stop == "toolUse":
        result.content.append(ToolCall(id="t", name="read", arguments={}))
    classified = core.classify(result, tools=True)
    assert classified.kind == kind and classified.text == "reply text"
    assert classified.usage_status == ("conflicting" if conflict else "missing")
    assert not classified.reconciled
    config = generation.resolve(capability(selected), {"maxOutput":750}, research=True)
    if conflict:
        with pytest.raises(desk_model.ConflictingReceipt) as reason:
            await lightweight(monkeypatch, selected, {}, sent, config, result)
        assert reason.value.receipt.text == "reply text"
    elif stop != "toolUse":
        answer = await lightweight(monkeypatch, selected, {}, sent, config, result)
        assert answer[0] == "reply text" and answer[1] is None
    with metering.local_allowance(5000):
        reply = await managed(selected, {}, sent, result)
        if conflict:
            assert reply.stopReason == "error" and reply.retryStop == "unconfirmed_delivery"
            assert reply.usage.totalTokens != 25
            assert metering.allowance()[0] <= 5000 - 750
        else:
            assert reply.stopReason == stop
    counts = research_store.call_status(con, rid, 2)
    assert counts["unknown"] == int(conflict) and counts["confirmed"] == int(not conflict)


def test_desk_preserves_conflicting_final_only_until_revoked(desk, fake_model, monkeypatch):
    texts = []
    async def conflict(model, prompt, check, *args):
        check()
        texts.append("candidate-PF91")
        raise desk_model.ConflictingReceipt(core.classify(delivered("stop", texts[0], total=25)))

    monkeypatch.setattr(desk_model, "ask", conflict)
    rid = desk.plan(practice=False, model="local/test", limit=2)
    desk.do("approve", runId=rid)
    run = desk.finish(rid)
    assert run["status"] == "interrupted" and run["used"] == len(texts) == 1
    last, = run["receipts"]
    assert last["status"] == "unknown" and last.get("tokens") is None
    assert last.get("partialText") == texts[0] and not run["versions"]
    desk.do("resume", runId=rid, code=409)
    assert len(texts) == 1
    desk.do("revoke", runId=rid)
    assert texts[0] not in str(desk.read())


def test_conflicting_member_text_stays_sealed(desk, fake_model, monkeypatch):
    async def conflict(model, prompt, check, *args):
        check()
        raise desk_model.ConflictingReceipt(core.classify(delivered("length", "sealed-ZT42", total=25)))

    monkeypatch.setattr(desk_model, "ask", conflict)
    rid = desk.plan(practice=False, model="local/test", limit=4, independent=True,
                    members=["甲"], memberModels={"甲":"local/test"})
    desk.do("approve", runId=rid)
    run = desk.finish(rid)
    assert run["status"] == "interrupted" and run["used"] == 1
    assert run["receipts"][0]["status"] == "unknown" and "sealed-ZT42" not in str(desk.read())


def test_incomplete_breakdown_can_emit_prose_without_confirming_total():
    item = SimpleNamespace(stopReason="stop", usage=SimpleNamespace(totalTokens=7),
                           content=[{"type":"text", "text":"chapter"}])
    result = core.classify(item)
    assert result.usage_status == "partial" and result.text == "chapter" and not result.reconciled
    item.usage = None
    assert core.classify(item).usage_status == "missing"
