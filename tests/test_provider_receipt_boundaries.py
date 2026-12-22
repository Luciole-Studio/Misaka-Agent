"""Request identity, recovery lookups and local callback failures across provider boundaries."""
import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from misaka.ai.runtime_observation import observation_context
from misaka.ai.utils import diagnostics
from misaka.ai.utils.overflow import isContextOverflow
from misaka.extensions import research_recovery
from misaka.extensions.misaka_lcm.host import auxiliary


def _failure(text, *, session="window-a", request="a", **extra):
    message = {"provider": "fixture", "model": "mock", "stopReason": "error", "errorMessage": text}
    with observation_context(request_id=request, session_id=session, **extra):
        diagnostics.recordProviderFailure(message, ValueError(text), stage="response_headers", status_code=500)


async def test_explain_failure_scopes_before_limiting_and_omits_raw_text():
    tools = {}
    research_recovery.register(SimpleNamespace(
        on=lambda *_: None,
        registerTool=lambda tool: tools.update({tool.name: tool}),
    ))
    tool = tools["misaka_explain_last_failure"]
    _failure("private A /project/docs", role="last_order")
    _failure("private B", session="window-b", request="b")
    _failure("unowned", session=None, request="c")
    _failure("auxiliary", request="d", auxiliary=True, parent_request_id="a", purpose="lcm_summary")
    _failure("background", request="e", purpose="profile_summary")
    ctx = SimpleNamespace(sessionManager=SimpleNamespace(sessionId="window-a"))
    event = await tool.execute("e", {"limit": 1}, None, None, ctx)
    text = event["content"][0]["text"]
    [receipt] = json.loads(text)
    assert receipt["category"] == "provider_service_error"
    assert not {"session_id", "role", "error_message", "logical_request_id", "parent_request_id"} & receipt.keys()
    for needle in ("private", "unowned", "auxiliary", "background", "/project"):
        assert needle not in text
    lost = await tool.execute("e", {}, None, None, SimpleNamespace())
    assert lost["details"].get("count", 0) == 0
    assert "private" not in str(lost)
    raw = diagnostics.recentFailureReceipts(provider="fixture")
    assert len(raw) == 5
    assert raw[-2]["purpose"] == "lcm_summary" and raw[-2]["parent_request_id"] == "a"


@pytest.mark.parametrize(("detail", "status", "overflow"), [
    ("Rate limit reached: too many tokens per minute", 429, False),
    ("HTTP 429: Too many tokens", None, False),
    ("rate_limit_exceeded: too many tokens", None, False),
    ("ThrottlingException: too many tokens", None, False),
    ("too many tokens per minute", None, False),
    ("Throttling error: Too many tokens, please wait before trying again.", 429, False),
    ("Range of input length should be [1, 64000]", 400, True),
    ("model_context_window_exceeded", 400, True),
    ("context_length_exceeded", 400, True),
])
def test_context_diagnosis_agrees_with_runtime(detail, status, overflow):
    message = SimpleNamespace(stopReason="error", errorMessage=detail, diagnostics=[], provider="mock")
    assert isContextOverflow(message) is overflow
    result = diagnostics.classifyProviderFailure(message=message, status_code=status)
    assert result == ("context_overflow" if overflow else "auth_or_quota")


def test_http_429_without_rate_limit_prose_is_not_an_overflow():
    message = SimpleNamespace(stopReason="error", errorMessage="Too many tokens", diagnostics=[], provider="mock")
    diagnostics.recordProviderFailure(message, RuntimeError(message.errorMessage), status_code=429)
    assert not isContextOverflow(message)
    assert diagnostics.classifyProviderFailure(message=message) == "auth_or_quota"


@pytest.mark.parametrize("token", ["private value", 'private "quoted", private', "private" + chr(92)])
def test_nested_error_json_secrets_are_not_kept(token):
    raw = json.dumps({"request": json.dumps({"api_key": token, "max_tokens": 42, "token": "private value"})})
    cleaned = diagnostics.sanitizeDiagnosticText(raw)
    assert "private" not in cleaned
    assert "max_tokens" in cleaned


async def test_async_receipts_write_initial_and_enriched_versions_in_order_off_loop(monkeypatch):
    event_loop_thread = threading.get_ident()
    gate = threading.Event()
    seen = []

    def write(_path, receipt):
        if threading.get_ident() != event_loop_thread:
            gate.wait(3)
        seen.append((threading.get_ident(), receipt.get("attempts")))

    monkeypatch.setattr(diagnostics, "_persist_receipt", write)
    try:
        _failure("bad")
        receipt = diagnostics.enrichLatestFailureReceipt(
            provider="fixture", request_id="a", session_id="window-a", attempts=2, retry_delays_ms=[100],
        )
        assert receipt["attempts"] == 2
    finally:
        gate.set()
        await asyncio.wrap_future(diagnostics._persist_executor().submit(lambda: None))
    assert [n for _, n in seen] == [None, 2]
    assert all(tid != event_loop_thread for tid, _ in seen)


async def test_worker_thread_retry_enrichment_uses_the_same_ordered_writer(monkeypatch):
    writes = []
    monkeypatch.setattr(diagnostics, "_persist_receipt", lambda _, row: writes.append(
        (threading.get_ident(), row.get("attempts"))))
    _failure("bad")
    await asyncio.to_thread(diagnostics.enrichLatestFailureReceipt, provider="fixture", request_id="a",
                            session_id="window-a", attempts=2)
    await asyncio.wrap_future(diagnostics._persist_executor().submit(lambda: None))
    assert [attempts for _, attempts in writes] == [None, 2]
    assert len({thread for thread, _ in writes}) == 1


@pytest.mark.parametrize("detail", ["Error code: 401", "connection reset", "unsupported parameter temperature"])
async def test_auxiliary_callback_is_terminal_at_every_recovery_layer(monkeypatch, detail):
    monkeypatch.setattr(auxiliary, "_backoff", AsyncMock())
    primary = AsyncMock(side_effect=diagnostics.ProviderCallbackError("onPayload", ValueError(detail)))
    refresh, fallback = AsyncMock(return_value=True), AsyncMock(return_value=None)
    with pytest.raises(diagnostics.ProviderCallbackError):
        await auxiliary.recover(primary, task="compression", base_url="mock", temperature=0.3, max_tokens=200,
                                refresh=refresh, fallback=fallback)
    assert primary.await_count == 1
    refresh.assert_not_awaited()
    fallback.assert_not_awaited()


@pytest.mark.parametrize("classifier", ["typesafe", "decisions"])
async def test_classifier_callback_has_one_scoped_failure_receipt(classifier):
    if classifier == "typesafe":
        from tests.test_classifier_apis import CONTEXT, MODEL, typesafeClassify
        classify, model, context = typesafeClassify, MODEL, CONTEXT
    else:
        from tests.test_ai_openai_decisions import classify, context, model

    hook = AsyncMock(side_effect=RuntimeError("failed locally"))
    result = await classify(model, context, {"apiKey": "test", "onPayload": hook})
    assert result.stopReason == "error"
    hook.assert_awaited_once()
    [receipt] = diagnostics.recentFailureReceipts(provider=model.provider)
    assert (receipt["origin"], receipt["callback"], receipt["stage"]) == ("local_callback", "onPayload", "prepare_payload")
    assert diagnostics.activeProviderConcurrency(model.provider) == 0


@pytest.mark.parametrize("status", [200, 500])
async def test_pi_http_and_stream_errors_leave_one_failure_receipt(status):
    from misaka.ai.api.pi_messages import stream
    from tests.test_ai_pi_messages import context, createModel, normalizeContext, usage

    body = json.dumps({"type": "error", "reason": "error", "usage": usage, "errorMessage": "Upstream failed"})

    def respond(request):
        if status == 500:
            return httpx.Response(status, text="backend unavailable")
        return httpx.Response(status, text=f"data: {body}\n\n", headers={"Content-Type": "text/event-stream"})

    model = createModel("https://fixture.invalid/v1")
    options = {"apiKey": "test", "httpTransport": httpx.MockTransport(respond)}
    result = await stream(model, normalizeContext(context), options).result()
    assert result.stopReason == "error"
    [receipt] = diagnostics.recentFailureReceipts(provider=model.provider)
    if status == 500:
        assert receipt["status_code"] == 500 and receipt["category"] == "provider_service_error"
    else:
        assert receipt["stage"] == "stream_read"


async def test_bedrock_modeled_event_is_in_failure_ledger(monkeypatch):
    from tests.test_ai_bedrock_stream import (
        EventStreamError,
        respondWithFailingStream,
        runBedrock,
        useFakeBedrock,
    )

    error = EventStreamError({"Error": {"Code": "throttlingException", "Message": "Too many requests"}}, "ConverseStream")
    useFakeBedrock(monkeypatch, respondWithFailingStream(error))
    result = await runBedrock()
    assert result.stopReason == "error"
    [receipt] = diagnostics.recentFailureReceipts(provider=result.provider)
    assert receipt["stage"] == "stream_read"


async def test_explain_failure_ignores_other_research_in_same_window():
    from misaka.core.runtime_trace import trace_scope

    tools = {}
    research_recovery.register(SimpleNamespace(
        on=lambda *_: None,
        registerTool=lambda tool: tools.update({tool.name: tool}),
    ))
    ctx = SimpleNamespace(sessionManager=SimpleNamespace(sessionId="window-a"))
    tool = tools["misaka_explain_last_failure"]
    with trace_scope("r_first", False):
        _failure("first", run_id="r_first", purpose="main")
        _failure("second", run_id="r_second", purpose="main")
        _failure("unassigned")
        result = await tool.execute("e", {}, None, None, ctx)
    assert result["details"]["count"] == 1


def test_summary_callback_never_enters_fallback_or_records_provider_strike(monkeypatch):
    from misaka.extensions.misaka_lcm.host import llm
    from misaka.extensions.misaka_lcm.vendor import escalation

    llm.install()
    failed = AsyncMock(side_effect=diagnostics.ProviderCallbackError("onPayload", ValueError("connection reset")))
    monkeypatch.setattr(llm, "_complete", failed)
    strikes = []
    circuit = SimpleNamespace(allows=lambda _: True, record_failure=strikes.append)
    with pytest.raises(diagnostics.ProviderCallbackError), llm.runtime(None):
        escalation.summarize_with_escalation(
            "A detailed source document. " * 500, 800, 2000, timeout=8, fallback_models=["backup"], circuit_breaker=circuit,
        )
    assert failed.await_count == 1
    assert strikes == []


async def test_local_callback_failure_in_parameter_retry_propagates_and_skips_fallback():
    callback = diagnostics.ProviderCallbackError("onResponse", ValueError("unsupported_parameter max_tokens"))
    primary = AsyncMock(side_effect=[ValueError("unsupported parameter temperature"), callback])
    fallback = AsyncMock()
    with pytest.raises(diagnostics.ProviderCallbackError) as caught:
        await auxiliary.recover(primary, task="compression", base_url="mock", temperature=0.3, max_tokens=200,
                                fallback=fallback)
    assert caught.value is callback
    assert primary.await_count == 2
    fallback.assert_not_awaited()


def test_escaped_redaction_starts_only_at_the_backslash_run_boundary():
    raw = "\\" * 16384 + json.dumps({"request": json.dumps({"token": "private", "body": "retained"})})
    cleaned = diagnostics.sanitizeDiagnosticText(raw)
    assert "private" not in cleaned and "retained" in cleaned
    assert cleaned.startswith("\\" * 16384)
