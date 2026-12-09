"""Counterexample tests for cross-provider diagnostics, local callback isolation, and compaction display order."""

from __future__ import annotations

import base64
import json

import httpx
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


def test_failure_attribution_and_six_field_receipt_with_concurrency():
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


@pytest.mark.parametrize(
    ("error", "status", "stage", "delivered", "expected"),
    [
        (ProviderCallbackError("onResponse", ValueError("prompt is too long")), 401, "response_headers", True,
         "local_callback"),
        (RuntimeError("prompt is too long"), 401, "response_headers", False, "context_overflow"),
        (RuntimeError("context_length_exceeded"), 400, "response_headers", False, "context_overflow"),
        (RuntimeError("invalid timeout for 429 pixels"), 400, "response_headers", False, "provider_request_rejected"),
        (RuntimeError("gateway timeout"), 503, "stream_read", True, "provider_service_error"),
        (RuntimeError("request rejected"), 422, "response_headers", False, "provider_request_rejected"),
        (RuntimeError("service unavailable"), 429, "response_headers", False, "auth_or_quota"),
        (RuntimeError("HTTP/2 403"), None, "response_headers", False, "auth_or_quota"),
        (RuntimeError("status code: 401"), None, "response_headers", False, "auth_or_quota"),
        (RuntimeError("Quota reached"), None, "stream_read", False, "auth_or_quota"),
        (RuntimeError("rate_limit_error"), None, "stream_read", False, "auth_or_quota"),
        (RuntimeError("429 pixels"), None, "prepare_payload", False, "request_failed"),
        (RuntimeError("tool license expired"), None, "response_headers", False, "request_failed"),
        (RuntimeError("unexpected model reply"), None, "response_headers", False, "request_failed"),
        (ValueError("invalid connection setting"), None, "connect", False, "request_failed"),
        (httpx.ConnectError(""), None, "connect", False, "network_disconnect"),
        (ConnectionResetError("peer disconnected"), 200, "stream_read", False, "stream_interrupted"),
        (TimeoutError("connection timed out"), None, "close", True, "stream_interrupted"),
    ],
)
def test_failure_attribution_requires_evidence_and_prioritizes_http(error, status, stage, delivered, expected):
    assert classifyProviderFailure(error, stage=stage, status_code=status, content_delivered=delivered) == expected


def test_reopened_old_receipts_reclassify_only_generic_categories_with_integer_status():
    from misaka.config import home

    examples = [
        (503, "network_disconnect", "provider", "provider_service_error"),
        (400, "request_failed", "provider", "provider_request_rejected"),
        (429, None, "provider", "auth_or_quota"),
        (200, "network_disconnect", "provider", "network_disconnect"),
        ("503", "network_disconnect", "provider", "network_disconnect"),
        (503.0, "request_failed", "provider", "request_failed"),
        (503, "auth_or_quota", "provider", "auth_or_quota"),
        (503, "stream_interrupted", "provider", "stream_interrupted"),
        (400, "context_overflow", "provider", "context_overflow"),
        (401, "local_callback", "local_callback", "local_callback"),
        (401, "network_disconnect", "local_callback", "network_disconnect"),
    ]
    rows = [
        {"timestamp": index, "request_id": str(index), "provider": "openai-codex", "status_code": status,
         "category": category, "origin": origin, "error_message": "gateway timeout"}
        for index, (status, category, origin, _) in enumerate(examples)
    ]
    raw = "".join(json.dumps(row) + "\n" for row in rows).encode()
    path = home.path("provider_failure_receipts")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)

    displayed = recentFailureReceipts(provider="openai-codex")
    assert [receipt["category"] for receipt in displayed] == [expected for *_, expected in examples]
    explanation = explainFailure(_error_msg("gateway timeout", request_id="0"))
    assert explanation["label"] == "模型服务返回错误"
    assert explanation["detail"] == "gateway timeout"
    assert path.read_bytes() == raw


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


async def test_concurrent_receipts_follow_logical_request_before_message_has_id():
    import asyncio

    from misaka.ai.runtime_observation import observation_context
    from misaka.ai.utils.diagnostics import enrichLatestFailureReceipt

    first = _error_msg("proxy reset")
    other = _error_msg("quota exhausted")
    summary = _error_msg("summary connection lost")
    ready = asyncio.Event()

    async def first_window():
        with observation_context(request_id="logical-a", session_id="window-a", role="last_order"):
            with trackProviderRequest(first["provider"]):
                recordProviderFailure(first, ConnectionResetError("proxy reset"), stage="connect",
                                      request_id="wire-a")
            ready.set()
            await asyncio.sleep(0)

    async def other_window():
        await ready.wait()
        with observation_context(request_id="logical-b", session_id="window-b", role="sisters/Ms.Katie"):
            recordProviderFailure(other, RuntimeError("quota exhausted"), stage="response_headers", status_code=429)
        with observation_context(request_id=None, session_id="window-a", role="last_order"):
            recordProviderFailure(summary, ConnectionError("summary connection lost"), stage="connect")

    await asyncio.gather(first_window(), other_window())
    first["requestId"] = "logical-a"
    other["requestId"] = "logical-b"
    linked = enrichLatestFailureReceipt(
        provider=first["provider"], request_id=first["requestId"], role="last_order", session_id="window-a",
        attempts=2, retry_delays_ms=[100],
    )

    assert linked is not None
    assert linked["request_id"] == "wire-a"
    assert linked["role"] == "last_order"
    assert linked["logical_request_id"] == "logical-a"
    assert explainFailure(first)["receipt"]["session_id"] == "window-a"
    assert explainFailure(other)["receipt"]["session_id"] == "window-b"
    assert explainFailure(_error_msg("unrecorded"))["receipt"] is None


async def test_receipt_keeps_provider_and_session_retry_delays_without_double_counting(monkeypatch):
    from unittest.mock import AsyncMock

    from misaka.ai.runtime_observation import observation_context
    from misaka.ai.utils import diagnostics, provider_retry

    transport = httpx.Request("POST", "https://provider.invalid/test")
    reply = httpx.Response(503, request=transport, headers={"retry-after-ms": "17"})
    failure = httpx.HTTPStatusError("unavailable", request=transport, response=reply)
    request = AsyncMock(side_effect=failure)
    monkeypatch.setattr(provider_retry, "_abortableSleep", AsyncMock())
    message = _error_msg("unavailable")
    with (
        observation_context(request_id="logical-ledger", session_id="session-ledger"),
        trackProviderRequest(message["provider"]),
    ):
        with pytest.raises(httpx.HTTPStatusError) as caught:
            await provider_retry.retryProviderRequest(request, {"maxRetries": 1})
        assert caught.value is failure
        recordProviderFailure(message, caught.value, stage="response_headers")
    assert request.await_count == 2
    message["requestId"] = "logical-ledger"
    kwargs = {
        "provider": message["provider"], "request_id": message["requestId"], "session_id": "session-ledger",
        "attempts": 2, "retry_delays_ms": [101],
    }
    for _ in range(2):
        linked = diagnostics.enrichLatestFailureReceipt(**kwargs)
        assert linked is not None
        assert linked["provider_attempts"] == 2
        assert linked["provider_retry_delays_ms"] == [17]
        assert linked["session_retry_delays_ms"] == [101]
        assert linked["attempts"] == 3
        assert linked["retry_delays_ms"] == [101, 17]
    assert len(recentFailureReceipts(provider=message["provider"])) == 1


def test_conflicting_legacy_ids_do_not_claim_a_new_failure():
    original = _error_msg("old policy failure", request_id="old-attempt", response_id="reused-response")
    recordProviderFailure(original, RuntimeError("old policy failure"), stage="response_headers", status_code=403)
    other = _error_msg("new connection failure", request_id="new-attempt", response_id="reused-response")
    assert explainFailure(other)["receipt"] is None
    assert explainFailure(original)["receipt"]["status_code"] == 403


def test_persisted_logical_match_beats_an_unowned_in_memory_response_id():
    from misaka.ai.runtime_observation import observation_context
    from misaka.ai.utils import diagnostics

    original = _error_msg("quota exhausted", response_id="reused")
    with observation_context(request_id="logical-owner", session_id="known-owner"):
        diagnostics.recordProviderFailure(original, RuntimeError("quota exhausted"), status_code=429)
    with diagnostics._RECEIPTS_LOCK:
        diagnostics._RECENT_RECEIPTS.clear()

    stale = _error_msg("other window disconnected", response_id="reused")
    diagnostics.recordProviderFailure(stale, ConnectionError("other window disconnected"))
    original["requestId"] = "logical-owner"
    assert explainFailure(original, session_id="known-owner")["receipt"]["status_code"] == 429
    assert explainFailure(_error_msg("unknown", response_id="reused"))["receipt"] is None
    repaired = diagnostics.enrichLatestFailureReceipt(
        provider=original["provider"], request_id="logical-owner", response_id="reused",
        session_id="known-owner", role="last_order", attempts=2,
    )
    assert repaired["logical_request_id"] == "logical-owner"
    assert repaired["role"] == "last_order"


def test_distinct_anonymous_receipts_in_the_same_millisecond_survive_reload(tmp_path, monkeypatch):
    from misaka.ai.utils import diagnostics

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(diagnostics.time, "time_ns", lambda: 12_000_000)
    for detail in ("first failure", "second failure"):
        recordProviderFailure(_error_msg(detail), RuntimeError(detail), stage="connect")

    with diagnostics._RECEIPTS_LOCK:
        diagnostics._RECENT_RECEIPTS.clear()
    reloaded = recentFailureReceipts(provider="openai-codex")
    assert [receipt["error_message"] for receipt in reloaded] == ["first failure", "second failure"]


def test_receipt_rollover_keeps_multiple_process_writes():
    import subprocess
    import sys
    from concurrent.futures import ThreadPoolExecutor

    from misaka.config import home

    path = home.path("provider_failure_receipts")
    path.parent.mkdir(parents=True, exist_ok=True)
    old = [
        {"receipt_id": f"old-{index}", "timestamp": index, "provider": "openai-codex", "error_message": "old"}
        for index in range(40)
    ]
    path.write_text("".join(json.dumps(item) + "\n" for item in old), encoding="utf-8")
    write = """\
import logging
import sys
from misaka.ai.utils import diagnostics
diagnostics._PERSIST_MAX_LINES = 40
diagnostics._PERSIST_COMPACT_THRESHOLD = 45
logging.disable(logging.CRITICAL)
for index in range(6):
    message = {"provider": "openai-codex", "model": "codex"}
    diagnostics.recordProviderFailureReceipt(message, RuntimeError(f"{sys.argv[1]}-{index}"))
"""
    def run_writer(name):
        return subprocess.run([sys.executable, "-B", "-c", write, name], capture_output=True, timeout=30, check=False)

    with ThreadPoolExecutor(max_workers=2) as pool:
        for result in pool.map(run_writer, ("first", "second")):
            assert result.returncode == 0, (result.stdout + result.stderr).decode("utf-8", errors="replace")
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert 40 <= len(records) <= 45
    errors = {row["error_message"] for row in records}
    assert {f"{name}-{index}" for name in ("first", "second") for index in range(6)} <= errors


def test_receipt_redacts_quoted_fields_query_keys_and_basic_credentials():
    detail = ('{"api_key": "quoted-value", "max_tokens": 4096, "access_token": "access-value"} '
              'https://provider.invalid?key=query-key&token=query-token '
              "Authorization: Basic YSBkdW1teSBjcmVkZW50aWFs "
              "Authorization: Basic authentication failed with too many tokens")
    recordProviderFailure(_error_msg(detail), RuntimeError(detail))
    sanitized = recentFailureReceipts(provider="openai-codex")[-1]["error_message"]
    for secret in ("quoted-value", "access-value", "query-key", "query-token", "YSBkdW1teSBjcmVkZW50aWFs"):
        assert secret not in sanitized
    assert '"max_tokens": 4096' in sanitized
    assert "Authorization: Basic authentication failed with too many tokens" in sanitized


def test_receipt_redacts_vendor_prefixed_secret_headers():
    detail = ('x-goog-api-key: header-value '
              '{"x-goog-api-key": "json-value"} '
              "https://generativelanguage.googleapis.com/v1beta?x-goog-api-key=query-value "
              'x-goog-api-key=form-value')
    recordProviderFailure(_error_msg(detail), RuntimeError(detail))
    sanitized = recentFailureReceipts(provider="openai-codex")[-1]["error_message"]
    for secret in ("header-value", "json-value", "query-value", "form-value"):
        assert secret not in sanitized
    assert sanitized.count("[REDACTED]") == 4


def test_explanation_does_not_assume_delivery_or_billing_from_stage():
    from misaka.ai.runtime_observation import observation_context

    cases = [
        ("payload", ProviderCallbackError("onPayload", ValueError("callback")), "prepare_payload", True),
        ("response", ProviderCallbackError("onResponse", ValueError("callback")), "response_headers", False),
        ("stream", ConnectionResetError("disconnected"), "stream_read", False),
    ]
    for request, error, stage, before_send in cases:
        message = _error_msg(str(error), request_id=request)
        with observation_context(request_id=request), trackProviderRequest(message["provider"]):
            recordProviderFailure(message, error, stage=stage)
        hint = explainFailure(message)["hint"]
        assert ("尚未发出" in hint) is before_send
        assert "已收到的文字仍在" not in hint


def test_strict_image_and_classifier_results_can_record_failures():
    from misaka.ai.types import AssistantImages, ClassifierResult

    for result in (
        AssistantImages(api="openrouter-images", provider="openrouter", model="image", output=[],
                        stopReason="error", timestamp=1),
        ClassifierResult(api="llama-cpp-classify", provider="llama-cpp", model="classify", answers={},
                         stopReason="error", timestamp=2),
    ):
        error = ProviderCallbackError("onResponse", RuntimeError("local callback failed"))
        recordProviderFailure(result, error, stage="response_headers")
        receipt = recentFailureReceipts(provider=result.provider)[-1]
        assert "diagnostics" not in result.model_dump()
        assert receipt["category"] == "local_callback"
        assert receipt["stage"] == "response_headers"
        assert receipt["callback"] == "onResponse"


async def test_failure_explanation_only_after_final_unaborted_agent_settled():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from misaka.modes.interactive.components.assistant_message import (
        AssistantMessageComponent,
    )
    from misaka.modes.interactive.interactive_mode import InteractiveMode
    from misaka.utils.ansi import stripAnsi

    fake = SimpleNamespace(
        isInitialized=True, footer=SimpleNamespace(invalidate=Mock()),
        programStatus=SimpleNamespace(handleEvent=Mock()), streamingComponent=None,
        ui=SimpleNamespace(requestRender=Mock()), showFailureExplanation=Mock(),
        checkShutdownRequested=AsyncMock(), _lastFailedAssistantMessage=None,
    )
    error = _error_msg("401 Unauthorized")
    await InteractiveMode.handleEvent(fake, {"type": "message_end", "message": error})
    fake.showFailureExplanation.assert_not_called()
    await InteractiveMode.handleEvent(fake, {"type": "agent_settled", "aborted": True})
    fake.showFailureExplanation.assert_not_called()

    await InteractiveMode.handleEvent(fake, {"type": "message_end", "message": error})
    await InteractiveMode.handleEvent(fake, {"type": "message_end", "message": {"role": "assistant", "stopReason": "stop"}})
    await InteractiveMode.handleEvent(fake, {"type": "agent_settled"})
    fake.showFailureExplanation.assert_not_called()

    await InteractiveMode.handleEvent(fake, {"type": "message_end", "message": error})
    await InteractiveMode.handleEvent(fake, {"type": "agent_settled"})
    await InteractiveMode.handleEvent(fake, {"type": "agent_settled"})
    fake.showFailureExplanation.assert_called_once_with(error)
    rendered = stripAnsi("\n".join(AssistantMessageComponent(error).render(120))).strip()
    assert rendered == "Error: 401 Unauthorized"


async def test_failure_explanation_warning_line_reports_the_recorded_retries(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from misaka.modes.interactive import interactive_mode as interactive_module
    from misaka.utils.ansi import stripAnsi

    rendered = []
    monkeypatch.setattr(interactive_module, "Spacer", lambda _lines: "spacer")
    monkeypatch.setattr(
        interactive_module, "ThemedText",
        lambda render, _pad, _width: rendered.append(render) or "warning",
    )
    fake = SimpleNamespace(
        chatContainer=SimpleNamespace(addChild=Mock()),
        ui=SimpleNamespace(requestRender=Mock()),
        sessionManager=SimpleNamespace(getSessionId=lambda: "sess-warning"),
        outputPad=0,
    )

    monkeypatch.setattr(
        interactive_module, "explainFailure",
        lambda _message, session_id=None: {
            "label": "模型请求失败", "hint": "检查凭据后重试", "receipt": {"attempts": 3},
        },
    )
    interactive_module.InteractiveMode.showFailureExplanation(fake, _error_msg("401 Unauthorized"))
    assert stripAnsi(rendered[0]()) == "模型请求失败（已重试 2 次）。检查凭据后重试"

    rendered.clear()
    monkeypatch.setattr(
        interactive_module, "explainFailure",
        lambda _message, session_id=None: {
            "label": "模型请求失败", "hint": "检查凭据后重试", "receipt": None,
        },
    )
    interactive_module.InteractiveMode.showFailureExplanation(fake, _error_msg("401 Unauthorized"))
    assert stripAnsi(rendered[0]()) == "模型请求失败。检查凭据后重试"


async def test_local_callback_failure_does_not_start_threshold_compaction(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from misaka.core.agent_session import AgentSession

    message = AssistantMessage.model_validate(_error_msg("onResponse failed"))
    recordProviderFailure(message, ProviderCallbackError("onResponse", ValueError("bad response hook")),
                          stage="response_headers")
    manager = SessionManager.inMemory(str(tmp_path))
    manager.appendMessage(message)
    run_compaction = AsyncMock(return_value=False)
    session = SimpleNamespace(
        model=_codex_model(), settingsManager=SimpleNamespace(getCompactionSettings=lambda model: {"enabled": True}),
        sessionManager=manager, _modelForMessage=lambda msg: _codex_model(),
        _findPersistedMessageEntryId=lambda msg: None, _runAutoCompaction=run_compaction,
        agent=SimpleNamespace(state=SimpleNamespace(messages=[UserMessage(content="x" * 80000, timestamp=1), message])),
    )
    assert await AgentSession._checkCompaction(session, message) is False
    run_compaction.assert_not_awaited()


def test_missing_compaction_branch_entry_keeps_visible_order():
    one, two = {"type": "message", "id": "one"}, {"type": "message", "id": "two"}
    shown = [{"type": "compaction", "id": "missing"}, two, one]
    assert partitionCompactionDisplayEntries(shown, [one]) == ([two, one], [])


def test_legacy_replies_normalize_nested_mappings_but_keep_explicit_null_arguments():
    from collections import UserDict

    from misaka.core.session_manager import _same_failed_assistant_message

    def failure(arguments):
        return _error_msg("disconnected", content=[{"type": "toolCall", "name": "inspect", "arguments": arguments}])

    saved = failure({"filters": {"author": None, "tags": ["A"]}})
    same = failure({"filters": UserDict({"author": None, "tags": ("A",)})})
    different = failure({"filters": {"tags": ["A"]}})
    assert _same_failed_assistant_message(saved, same)
    assert not _same_failed_assistant_message(saved, different)


@pytest.mark.parametrize("status_code,expected_category", [
    (400, "provider_request_rejected"),
    (429, "auth_or_quota"),
    (503, "provider_service_error"),
])
def test_http_status_failures_promote_connect_stage_to_response_headers(status_code, expected_category):
    class _HttpError(RuntimeError):
        def __init__(self, code: int) -> None:
            super().__init__(f"HTTP {code} response")
            self.status_code = code

    msg = _error_msg(f"HTTP {status_code} response", request_id=f"req-stage-{status_code}")
    recordProviderFailure(msg, _HttpError(status_code), stage="connect", request_id=f"req-stage-{status_code}")
    receipt = recentFailureReceipts(limit=5, provider=msg["provider"])[-1]
    assert receipt["status_code"] == status_code
    assert receipt["category"] == expected_category
    assert receipt["stage"] == "response_headers"


def test_transport_disconnect_without_status_keeps_connect_stage():
    msg = _error_msg("Server disconnected without sending a response.", request_id="req-stage-disconnect")
    recordProviderFailure(msg, ConnectionResetError("connection reset"), stage="connect", request_id="req-stage-disconnect")
    receipt = recentFailureReceipts(limit=5, provider=msg["provider"])[-1]
    assert receipt.get("status_code") is None
    assert receipt["category"] == "network_disconnect"
    assert receipt["stage"] == "connect"
