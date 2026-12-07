"""Counterexample tests for cross-provider diagnostics, local callback isolation, and compaction display order."""

from __future__ import annotations

import base64
import json

import pytest

from misaka.ai.api import openai_codex_responses
from misaka.ai.types import (
    AssistantMessage,
    Model,
    ModelCost,
    TextContent,
    TranscriptContext,
    Usage,
    UsageCost,
    UserMessage,
)
from misaka.ai.utils.diagnostics import (
    ProviderCallbackError,
    callProviderCallback,
    classifyProviderFailure,
    explainFailure,
    isLocalProviderCallbackFailure,
    recentFailureReceipts,
    recordProviderFailure,
    trackProviderRequest,
)
from misaka.ai.utils.overflow import isContextOverflow
from misaka.ai.utils.retry import isRetryableAssistantError
from misaka.core.session_manager import (
    SessionManager,
    buildDisplayEntries,
    partitionCompactionDisplayEntries,
)


def _fake_jwt() -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').decode().rstrip("=")
    payload = base64.urlsafe_b64encode(
        json.dumps({"https://api.openai.com/auth": {"chatgpt_account_id": "acct_diag_test"}}).encode()
    ).decode().rstrip("=")
    return f"{header}.{payload}.sig"


def _codex_model() -> Model:
    return Model(
        id="gpt-5.4",
        name="GPT-5.4",
        api="openai-codex-responses",
        provider="openai-codex",
        baseUrl="https://chatgpt.com/backend-api",
        reasoning=True,
        input=["text"],
        cost=ModelCost(input=0, output=0, cacheRead=0, cacheWrite=0),
        contextWindow=200000,
        maxTokens=16384,
    )


def _error_msg(
    error_text: str,
    *,
    ts: int = 1000,
    content: list | None = None,
    request_id: str | None = None,
    response_id: str | None = None,
    diagnostics: list | None = None,
) -> dict:
    msg = {
        "role": "assistant",
        "content": content if content is not None else [],
        "api": "openai-codex-responses",
        "provider": "openai-codex",
        "model": "gpt-5.4",
        "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0,
                  "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0}},
        "stopReason": "error",
        "errorMessage": error_text,
        "timestamp": ts,
    }
    if request_id is not None:
        msg["requestId"] = request_id
    if response_id is not None:
        msg["responseId"] = response_id
    if diagnostics is not None:
        msg["diagnostics"] = diagnostics
    return msg


@pytest.mark.parametrize(
    "error_text",
    [
        "Server disconnected without sending a response.",
        "401 Unauthorized: token expired",
        "Your input exceeds the context window of this model",
    ],
)
async def test_codex_on_payload_local_failure_never_posts_retries_or_compacts(monkeypatch, error_text):
    post_calls = []

    def fail_if_called(*args, **kwargs):
        post_calls.append((args, kwargs))
        raise AssertionError("HTTP transport must not be called when onPayload fails")

    monkeypatch.setattr(openai_codex_responses.httpx, "AsyncClient", fail_if_called)

    payload_calls = 0

    def bad_on_payload(body, model):
        nonlocal payload_calls
        payload_calls += 1
        raise RuntimeError(error_text)

    ctx = TranscriptContext(messages=[UserMessage(content="hello", timestamp=1)])
    stream = openai_codex_responses.stream(
        _codex_model(),
        ctx,
        {"apiKey": _fake_jwt(), "transport": "sse", "onPayload": bad_on_payload},
    )
    final = await stream.result()

    assert payload_calls == 1
    assert post_calls == []
    assert final.stopReason == "error"
    assert final.retryStop == "provider_terminal"
    assert isLocalProviderCallbackFailure(final) is True
    assert isRetryableAssistantError(final) is False
    assert isContextOverflow(final, 200000) is False
    receipts = recentFailureReceipts(limit=5, provider="openai-codex")
    assert receipts and receipts[-1]["category"] == "local_callback"
    assert receipts[-1]["callback"] == "onPayload"


async def test_call_provider_callback_preserves_mutation_and_wraps_exception():
    mutated = await callProviderCallback("onPayload", lambda body, _m: {**body, "extra": 1}, {"a": 1}, None)
    assert mutated == {"a": 1, "extra": 1}

    with pytest.raises(ProviderCallbackError) as exc_info:
        await callProviderCallback("onPayload", lambda _b, _m: (_ for _ in ()).throw(ValueError("bad hook")), {}, None)
    assert exc_info.value.callback == "onPayload"
    assert isinstance(exc_info.value.cause, ValueError)


def test_five_category_attribution_and_six_field_receipt_with_concurrency():
    msg = AssistantMessage(
        content=[TextContent(text="partial reply")],
        api="anthropic-messages",
        provider="anthropic",
        model="claude-sonnet-4-5",
        usage=Usage(input=0, output=0, cacheRead=0, cacheWrite=0, totalTokens=0,
                    cost=UsageCost(input=0, output=0, cacheRead=0, cacheWrite=0, total=0)),
        stopReason="error",
        errorMessage="",
        timestamp=123,
    )
    with trackProviderRequest("anthropic"), trackProviderRequest("anthropic"):
        recordProviderFailure(msg, ConnectionResetError("peer reset"), stage="stream_read", request_id="req_123")

    receipt = recentFailureReceipts(limit=1, provider="anthropic")[-1]
    assert receipt["category"] == "stream_interrupted"
    assert receipt["stage"] == "stream_read"
    assert receipt["request_id"] == "req_123"
    assert receipt["active_concurrency"] == 2
    assert receipt["error_name"] == "ConnectionResetError"
    explained = explainFailure(msg)
    assert explained["category"] == "stream_interrupted"
    assert "断流" in explained["label"]

    assert classifyProviderFailure(RuntimeError("HTTP 429 usage limit"), status_code=429) == "auth_or_quota"
    assert classifyProviderFailure(RuntimeError("prompt is too long: 300000 tokens")) == "context_overflow"
    assert classifyProviderFailure(TimeoutError("connect timed out"), stage="connect") == "network_disconnect"
    assert classifyProviderFailure(ProviderCallbackError("onPayload", RuntimeError("boom"))) == "local_callback"


def test_same_millisecond_distinct_failures_are_not_swallowed_by_dedup():
    user_turn = {"role": "user", "content": "q", "timestamp": 1}
    first_err = _error_msg("Rate limit", ts=5000, request_id="req-1")
    second_err = _error_msg("Rate limit", ts=5000, request_id="req-2")
    entries = [
        {"type": "message", "id": "u1", "parentId": None, "timestamp": "2026-12-06T00:00:00Z", "message": user_turn},
        {"type": "message", "id": "e1", "parentId": "u1", "timestamp": "2026-12-06T00:00:01Z", "message": first_err},
        {"type": "message", "id": "e2", "parentId": "e1", "timestamp": "2026-12-06T00:00:01Z", "message": second_err},
        {
            "type": "compaction",
            "id": "c1",
            "parentId": "e2",
            "timestamp": "2026-12-06T00:00:02Z",
            "summary": "LCM",
            "firstKeptEntryId": "e1",
            "tokensBefore": 10000,
            "contextMessages": [user_turn, first_err],
        },
    ]
    display = buildDisplayEntries(entries)
    assert [e["id"] for e in display] == ["c1", "e2"]

    # Legacy records without IDs but different partial content must also NOT be swallowed.
    legacy_first = _error_msg("Connection lost", ts=5000, content=[{"type": "text", "text": "part A"}])
    legacy_second = _error_msg("Connection lost", ts=5000, content=[{"type": "text", "text": "part B"}])
    legacy_entries = [
        {"type": "message", "id": "u1", "parentId": None, "timestamp": "2026-12-06T00:00:00Z", "message": user_turn},
        {"type": "message", "id": "e1", "parentId": "u1", "timestamp": "2026-12-06T00:00:01Z", "message": legacy_first},
        {"type": "message", "id": "e2", "parentId": "e1", "timestamp": "2026-12-06T00:00:01Z", "message": legacy_second},
        {
            "type": "compaction",
            "id": "c1",
            "parentId": "e2",
            "timestamp": "2026-12-06T00:00:02Z",
            "summary": "LCM",
            "firstKeptEntryId": "e1",
            "tokensBefore": 10000,
            "contextMessages": [user_turn, legacy_first],
        },
    ]
    assert [e["id"] for e in buildDisplayEntries(legacy_entries)] == ["c1", "e2"]


def test_legacy_non_context_messages_compaction_places_restored_error_after_summary(tmp_path):
    manager = SessionManager.inMemory(str(tmp_path))
    u1 = manager.appendMessage({"role": "user", "content": "earlier question", "timestamp": 1})
    manager.appendMessage(_error_msg("Quota exceeded", ts=2))
    # Legacy compaction (no contextMessages) keeps only u1 (firstKeptEntryId='nonexistent' or earlier pruned).
    # Simulate a legacy compaction whose firstKeptEntryId is after the error (so error was pruned from context).
    branch = manager.getBranch()
    entries = [
        branch[0],
        branch[1],
        {
            "type": "compaction",
            "id": "c-legacy",
            "parentId": branch[1]["id"],
            "timestamp": "2026-12-06T00:00:03Z",
            "summary": "Legacy summary",
            "firstKeptEntryId": "missing-so-pruned",
            "tokensBefore": 12000,
        },
    ]
    display = buildDisplayEntries(entries)
    before, after = partitionCompactionDisplayEntries(display, entries)
    assert [e["id"] for e in before] == []
    assert [e["id"] for e in after] == [branch[1]["id"]]
    # Kept messages before compaction stay in `before`, while restored error goes to `after` (after summary).
    kept_branch = [
        branch[0],
        {"type": "message", "id": "kept-u", "parentId": u1, "timestamp": "2026-12-06T00:00:01Z",
         "message": {"role": "user", "content": "kept turn", "timestamp": 2}},
        {"type": "message", "id": "pruned-err", "parentId": "kept-u", "timestamp": "2026-12-06T00:00:02Z",
         "message": _error_msg("Quota exceeded", ts=3)},
        {
            "type": "compaction",
            "id": "c-legacy-2",
            "parentId": "pruned-err",
            "timestamp": "2026-12-06T00:00:03Z",
            "summary": "Legacy summary 2",
            "firstKeptEntryId": "kept-u",
            "tokensBefore": 12000,
        },
    ]
    # Here pruned-err IS kept because kept-u precedes it, so both stay in `before` in exact original order.
    d2 = buildDisplayEntries(kept_branch)
    b2, a2 = partitionCompactionDisplayEntries(d2, kept_branch)
    assert [e["id"] for e in b2] == ["kept-u", "pruned-err"]
    assert a2 == []


def test_receipt_sanitizes_secrets_persists_across_restarts_and_records_retry_ledger(tmp_path, monkeypatch):
    from misaka.ai.utils import diagnostics

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    with diagnostics._RECEIPTS_LOCK:
        diagnostics._RECENT_RECEIPTS.clear()

    msg = AssistantMessage(
        content=[],
        api="openai-responses",
        provider="openai",
        model="gpt-5.4",
        usage=Usage(input=0, output=0, cacheRead=0, cacheWrite=0, totalTokens=0,
                    cost=UsageCost(input=0, output=0, cacheRead=0, cacheWrite=0, total=0)),
        stopReason="error",
        errorMessage="Auth failed with Bearer eyJhbGciOi.secretToken123 and sk-liveSecretKey987654 and api_key=my_secret_val",
        requestId="req-secret-1",
        timestamp=1234,
    )
    recordProviderFailure(msg, RuntimeError("401 unauthorized"), stage="response_headers", status_code=401)
    diagnostics.enrichLatestFailureReceipt(
        provider="openai",
        request_id="req-secret-1",
        session_id="sess-ledger-1",
        attempts=3,
        retry_delays_ms=[1000, 2000],
        stop_reason="terminal",
    )

    # Simulate process restart by clearing in-memory deque; receipts must reload from durable JSONL.
    with diagnostics._RECEIPTS_LOCK:
        diagnostics._RECENT_RECEIPTS.clear()
    reloaded = recentFailureReceipts(limit=5, provider="openai")
    assert reloaded
    latest = reloaded[-1]
    assert latest["request_id"] == "req-secret-1"
    assert latest["session_id"] == "sess-ledger-1"
    assert latest["attempts"] == 3
    assert latest["retry_delays_ms"] == [1000, 2000]
    assert "secretToken123" not in latest["error_message"]
    assert "sk-liveSecretKey987654" not in latest["error_message"]
    assert "my_secret_val" not in latest["error_message"]
    assert "[REDACTED]" in latest["error_message"]


async def test_anthropic_on_response_and_stream_event_callback_errors_are_isolated():
    from types import SimpleNamespace

    from misaka.ai.api import anthropic_messages
    from misaka.ai.utils.provider_retry import providerRetryDisposition

    # 1. ProviderCallbackError is immediately terminal in provider_retry.
    assert providerRetryDisposition(ProviderCallbackError("onResponse", TimeoutError("timeout"))) == "provider_terminal"

    # 2. Anthropic stream isolates onResponse callback failure -> retryStop='provider_terminal', 0 retries.
    model = Model(
        id="claude-sonnet-4-5",
        name="Claude Sonnet",
        api="anthropic-messages",
        provider="anthropic",
        baseUrl="https://api.anthropic.com",
        reasoning=False,
        input=["text"],
        cost=ModelCost(input=0, output=0, cacheRead=0, cacheWrite=0),
        contextWindow=200000,
        maxTokens=4096,
    )
    calls = 0

    class _FakeResponse:
        status_code = 200

        def __init__(self) -> None:
            self.headers = {"x-request-id": "req-anth-1"}

        async def close(self):
            return None

    async def _fake_create_raw(client, params, req_opts, req_headers):
        nonlocal calls
        calls += 1
        return _FakeResponse()

    orig_create = anthropic_messages._anthropic_sdk._create_raw_response
    anthropic_messages._anthropic_sdk._create_raw_response = _fake_create_raw
    try:
        ctx = TranscriptContext(messages=[UserMessage(content="hi", timestamp=1)])
        final = await anthropic_messages.stream(
            model,
            ctx,
            {
                "client": SimpleNamespace(),
                "maxRetries": 3,
                "onResponse": lambda _info, _m: (_ for _ in ()).throw(RuntimeError("rate_limit_error local hook bug")),
            },
        ).result()
    finally:
        anthropic_messages._anthropic_sdk._create_raw_response = orig_create

    assert calls == 1
    assert final.stopReason == "error"
    assert final.retryStop == "provider_terminal"
    assert isLocalProviderCallbackFailure(final) is True
    assert isRetryableAssistantError(final) is False


def test_dedup_falls_through_one_sided_request_id_to_matching_response_id():
    from misaka.core.session_manager import _same_failed_assistant_message

    # Candidate has requestId + responseId; target only has responseId -> same message via responseId.
    cand = _error_msg("Stream dropped", ts=5000, request_id="req-1", response_id="resp-shared")
    targ = _error_msg("Stream dropped", ts=5000, response_id="resp-shared")
    assert _same_failed_assistant_message(cand, targ) is True

    # Candidate has requestId only; target has neither -> still conservatively False (never merge).
    cand_only_req = _error_msg("Stream dropped", ts=5000, request_id="req-1")
    targ_no_id = _error_msg("Stream dropped", ts=5000)
    assert _same_failed_assistant_message(cand_only_req, targ_no_id) is False
