"""Translated from pi's ``packages/ai/src/utils/retry.ts`` (v1.3.0).

MISAKA fork: a few more patterns (marked where they stand), and callbacks are called the way JavaScript calls them:
the optional trailing ``finalError`` only reaches a callback that accepts it.
"""

from __future__ import annotations

import asyncio
import inspect
import math
import random
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from misaka.ai.runtime_observation import observe
from misaka.ai.types import AssistantMessage
from misaka.ai.utils.diagnostics import isLocalProviderCallbackFailure
from misaka.utils.js import addAbortListener
from misaka.utils.values import maybe_await, signal_aborted


def _buildProviderErrorPattern(patterns: list[str]) -> re.Pattern[str]:
    # `new RegExp(patterns.join("|"), "i")`; `.test` on an unanchored pattern is `search`.
    return re.compile("|".join(patterns), re.IGNORECASE)


_NON_RETRYABLE_PROVIDER_LIMIT_ERROR_PATTERN = _buildProviderErrorPattern(
    [
        # OpenCode Go/free-tier limits returned as 429 JSON error types by OpenCode's
        # Zen API. These are subscription/account limits, not transient throttles.
        "GoUsageLimitError",
        "FreeUsageLimitError",
        # OpenCode Go subscription-limit text asks users to enable available-balance
        # usage after rolling/weekly/monthly limits are reached.
        "Monthly usage limit reached",
        "available balance",
        # Generic quota/budget/billing exhaustion. `insufficient_quota` is OpenAI's
        # quota/billing error code; the other strings cover common gateway wording.
        "insufficient_quota",
        "out of budget",
        "quota exceeded",
        "billing",
        # Sign in with ChatGPT: the subscription's shared usage limit, which resets
        # after hours rather than seconds.
        "subscription_sharing_usage_limit_exceeded",
        "usage_limit_reached",
        "usage_not_included",
        "token_cap[_ ]reached",
    ]
)

_RETRYABLE_PROVIDER_ERROR_PATTERN = _buildProviderErrorPattern(
    [
        # Generic provider load, HTTP status, and server-side transient failures.
        "overloaded",
        "server_busy",
        "servers are currently busy",
        "currently experiencing high demand",
        "model is at capacity",
        "rate.?limit",
        "too many requests",
        "429",
        "500",
        "502",
        "503",
        "504",
        "520",
        "524",
        # Also matches "The service is temporarily unavailable" (#10965).
        "service.?(?:is.?)?(?:temporarily.?)?unavailable",
        "server.?error",
        "internal.?error",
        "temporarily_unavailable",
        # Wrapper/provider text for transient upstream failures, including OpenRouter
        # "Provider returned error" responses (#2264) and gateway wording such as
        # "The upstream provider returned an error" (#10842).
        "provider.?returned.?(?:an.?)?error",
        "exceeded request buffer limit while retrying upstream",
        # Gateway failure relaying the upstream response stream, sent as an OpenAI
        # Responses `response.failed` event without an error code (#10920).
        "unable to forward upstream",
        # Network, proxy, and fetch transport failures. This includes OpenAI Codex
        # raw-fetch failures such as "upstream connect", "connection refused", and
        # "reset before headers" (#733), plus OpenRouter connection drops (#3317).
        "network.?error",
        "connection.?error",
        "connection.?refused",
        "connection.?lost",
        "other side closed",
        "fetch failed",
        "getaddrinfo",
        "ENOTFOUND",
        "EAI_AGAIN",
        "upstream.?connect",
        "reset before headers",
        "socket hang up",
        "socket connection was closed",
        "timed? out",
        "timeout",
        "terminated",
        # WebSocket transports can report close/error text instead of HTTP/fetch text.
        "websocket.?closed",
        "websocket.?error",
        # Premature stream endings from SDKs and transports. Anthropic can throw
        # "stream ended without ..." and "Anthropic stream ended before message_stop"
        # (#4433); Bedrock/Smithy can throw an HTTP/2 no-response error (#3594).
        "ended without",
        "stream ended before message_stop",
        "stream ended before a terminal response event",
        "http2 request did not get a response",
        # Node ERR_HTTP2_STREAM_CANCEL: the HTTP/2 session died before the request was
        # sent, e.g. after the Bedrock SDK's 5-minute session timeout (#10379).
        "pending stream has been canceled",
        "stream.?disconnected",
        "unexpected EOF",
        "stream_read_error",
        "peer closed connection",
        "incomplete chunked read",
        "connection.?reset",
        "connection.?aborted",
        "WinError 1005[34]",
        # Explicit retry guidance emitted mid-stream by OpenAI Responses and Bedrock
        # stream exceptions (#6019).
        "you can retry your request",
        "try your request again",
        "please retry your request",
        # gRPC based providers (e.g. NVIDIA NIM)
        "ResourceExhausted",
        # Sign in with ChatGPT: usage or user data temporarily unavailable. Usage
        # failures can arrive mid-stream without an HTTP 503 in the message.
        "subscription_sharing_usage_unavailable",
        "subscription_sharing_user_unavailable",
    ]
)


@dataclass(slots=True)
class RetryPolicy:
    """Retry policy: bounded attempts with exponential backoff (`baseDelayMs * 2^(attempt-1)`).
    `maxAgentDelayMs` caps each computed delay and defaults to 60 seconds.
    Matches `settings.retry` (`enabled`, `maxRetries`, `baseDelayMs`, `maxAgentDelayMs`) in coding-agent; kept
    here so the classifier and the policy-driven retry loop live together and stay reusable
    by the SDK and other callers."""

    enabled: bool
    # Max retry attempts (0 = no retries). The initial call never counts as a retry.
    maxRetries: int
    # Base delay in ms. Per-attempt delay is `baseDelayMs * 2^(attempt-1)` before jitter.
    baseDelayMs: float
    # Optional cap for agent-level retry delays in ms. Defaults to 60 seconds.
    maxAgentDelayMs: float | None = None


DEFAULT_MAX_AGENT_RETRY_DELAY_MS = 60_000
_MAX_SAFE_INTEGER = 2**53 - 1


def retryDelayMs(policy: Any, attempt: int) -> int:
    delay = policy.baseDelayMs * 2 ** max(0, attempt - 1)
    safeDelay = delay if -_MAX_SAFE_INTEGER <= delay <= _MAX_SAFE_INTEGER else _MAX_SAFE_INTEGER
    cap = policy.maxAgentDelayMs if policy.maxAgentDelayMs is not None else DEFAULT_MAX_AGENT_RETRY_DELAY_MS
    return math.floor(min(safeDelay, cap))


def fullJitterMs(ceiling: float) -> int:
    return random.randint(0, math.floor(max(0, ceiling)))


def retryDelayLimitMessage(delay_ms: float, cap_ms: float, detail: str | None) -> str:
    reason = f"Server requested {math.ceil(delay_ms / 1000)}s retry delay (max: {math.ceil(cap_ms / 1000)}s)."
    return f"{reason} {detail}" if detail else reason


def assistantRetryDelay(message: AssistantMessage, policy: RetryPolicy, attempt: int) -> tuple[float | None, str]:
    if message.retryAfterMs is None:
        return fullJitterMs(retryDelayMs(policy, attempt)), "jitter"
    cap = policy.maxAgentDelayMs if policy.maxAgentDelayMs is not None else DEFAULT_MAX_AGENT_RETRY_DELAY_MS
    if 0 < cap < message.retryAfterMs:
        return None, "server"
    return message.retryAfterMs, "server"


@dataclass(slots=True)
class RetryCallbacks:
    """Optional callbacks emitted by `retryAssistantCall` around each retry."""

    # Emitted before the backoff sleep of each retry attempt (1-indexed).
    onRetryScheduled: Callable[[int, int, float, str], Awaitable[None] | None] | None = None
    # Emitted after the backoff sleep, immediately before the retried call starts.
    onRetryAttemptStart: Callable[[], Awaitable[None] | None] | None = None
    # Emitted once when the loop ends: success if a later call completed normally.
    onRetryFinished: (
        Callable[[bool, int], Awaitable[None] | None] | Callable[[bool, int, str | None], Awaitable[None] | None] | None
    ) = None


class _RetrySleepAbortError(Exception):
    def __init__(self) -> None:
        super().__init__("Aborted")


async def _sleep(ms: float, signal: Any = None) -> None:
    if signal_aborted(signal):
        raise _RetrySleepAbortError()
    loop = asyncio.get_running_loop()
    done: asyncio.Future[None] = loop.create_future()
    timeout = loop.call_later(max(0.0, ms) / 1000, lambda: None if done.done() else done.set_result(None))

    def onAbort() -> None:
        timeout.cancel()
        if not done.done():
            done.set_exception(_RetrySleepAbortError())

    remove = addAbortListener(signal, onAbort) if signal is not None else (lambda: None)
    try:
        await done
    finally:
        timeout.cancel()
        remove()


async def _invoke_callback(callback: Callable[..., Any] | None, *args: Any) -> None:
    """MISAKA fork: ``await callbacks?.x?.(...)``."""
    if callback is None:
        return
    await maybe_await(callback(*args))


async def _invoke_finished_callback(
    callback: Callable[..., Any] | None,
    success: bool,
    attempt: int,
    *finalError: str | None,
) -> None:
    """MISAKA fork: ``callbacks?.onRetryFinished?.(success, attempt[, finalError])``. JavaScript passes the call's
    arguments, drops those a callback does not declare, and reads a declared one left out as ``undefined``."""
    if callback is None:
        return
    arguments = (success, attempt, *finalError)
    try:
        parameters = list(inspect.signature(callback).parameters.values())
    except (TypeError, ValueError):
        result = callback(*arguments)
    else:
        acceptsVarargs = any(parameter.kind == inspect.Parameter.VAR_POSITIONAL for parameter in parameters)
        positional = [
            parameter
            for parameter in parameters
            if parameter.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        if acceptsVarargs or (len(positional) >= 3 and finalError):
            result = callback(*arguments)
        elif len(positional) >= 3 and positional[2].default is inspect.Parameter.empty:
            result = callback(success, attempt, None)
        else:
            result = callback(success, attempt)
    await maybe_await(result)


async def retryAssistantCall(
    produce: Callable[[], Awaitable[AssistantMessage]],
    policy: RetryPolicy | None,
    signal: Any | None,
    callbacks: RetryCallbacks | None = None,
) -> AssistantMessage:
    """Run a single assistant-producing call with bounded retry on transient errors.

    Behavior:
    - A successful response is returned immediately. Aborts are terminal and never
      retried, but reported as unsuccessful if they happen after a retry was scheduled.
      Aborts during the backoff sleep are normalized to an aborted `AssistantMessage`
      too, so callers do not need to care when cancellation happened.
    - A non-retryable error (per `isRetryableAssistantError`, including quota/
      billing exhaustion) is returned immediately so deterministic errors fail fast.
    - Otherwise retries up to `maxRetries` times with exponential backoff, emitting
      `onRetryScheduled` before each sleep, `onRetryAttemptStart` after each sleep before
      the retried call starts, and `onRetryFinished` once at the end (whether the loop
      ends in success, exhausted retries, or an aborted backoff).

    When `policy` is undefined or disabled, the first response is returned unchanged
    (equivalent to calling `produce()` directly).
    """
    maxAttempts = policy.maxRetries if policy is not None and policy.enabled else 0

    attempt = 0
    lastRetry: dict[str, Any] | None = None
    while True:
        response = await produce()

        # Abort: terminal but not successful. Never retry an aborted message.
        if response.stopReason == "aborted":
            if lastRetry is not None:
                await _invoke_finished_callback(callbacks.onRetryFinished if callbacks else None, False, lastRetry["attempt"])
            return response

        # Success: non-error, non-abort responses return as-is.
        if response.stopReason != "error":
            if lastRetry is not None:
                await _invoke_finished_callback(callbacks.onRetryFinished if callbacks else None, True, lastRetry["attempt"])
            return response

        # Non-retryable, or budget exhausted: return the final error message.
        if attempt >= maxAttempts or not isRetryableAssistantError(response):
            if lastRetry is not None:
                await _invoke_finished_callback(
                    callbacks.onRetryFinished if callbacks else None, False, lastRetry["attempt"], response.errorMessage
                )
            return response

        delayMs, source = assistantRetryDelay(response, policy, attempt + 1)
        if delayMs is None:
            observe("provider_retry_stopped", reason="retry_delay_limit", retry_source=source, delay_ms=response.retryAfterMs)
            if lastRetry is not None:
                await _invoke_finished_callback(
                    callbacks.onRetryFinished if callbacks else None, False, lastRetry["attempt"], response.errorMessage
                )
            return response
        attempt += 1
        lastRetry = {"attempt": attempt, "errorMessage": response.errorMessage or "Unknown error"}
        observe("provider_retry", retry_number=attempt, retry_source=source, delay_ms=delayMs, reason="assistant")
        await _invoke_callback(
            callbacks.onRetryScheduled if callbacks else None, attempt, maxAttempts, delayMs, lastRetry["errorMessage"]
        )

        # Normalize aborts during retry backoff to the same AssistantMessage shape as
        # provider stream aborts, so callers do not need to care when cancellation happened.
        try:
            await _sleep(delayMs, signal)
        except Exception as error:
            await _invoke_finished_callback(
                callbacks.onRetryFinished if callbacks else None, False, attempt, lastRetry["errorMessage"]
            )
            if isinstance(error, _RetrySleepAbortError):
                return response.model_copy(update={"stopReason": "aborted", "errorMessage": None})
            raise
        await _invoke_callback(callbacks.onRetryAttemptStart if callbacks else None)


def isRetryableAssistantError(message: AssistantMessage) -> bool:
    """Classifies whether a failed assistant message looks like a transient provider
    or transport error, so callers can decide if the last assistant turn should be
    restarted.

    This does not implement retry policy. Callers should first handle context
    overflow separately, then apply their own retry budget, backoff, and reporting
    before restarting the assistant turn.
    """
    if message.stopReason != "error" or not message.errorMessage:
        return False
    if message.retryStop is not None or isLocalProviderCallbackFailure(message):
        return False
    if any(getattr(item, "type", None) == "managed_request_unconfirmed" for item in getattr(message, "diagnostics", None) or ()):
        # A persisted message may be missing the ephemeral retryStop field.
        return False
    if message.retryTransient:
        return True
    errorMessage = message.errorMessage
    if re.search(r"(?:\b(?:HTTP|error code|status(?: code)?)\s*[:(]?\s*|^)(?:400|413)\b", errorMessage, re.IGNORECASE):
        return False
    if _NON_RETRYABLE_PROVIDER_LIMIT_ERROR_PATTERN.search(errorMessage):
        return False
    return bool(_RETRYABLE_PROVIDER_ERROR_PATTERN.search(errorMessage))


__all__ = [
    "DEFAULT_MAX_AGENT_RETRY_DELAY_MS",
    "RetryCallbacks",
    "RetryPolicy",
    "isRetryableAssistantError",
    "retryAssistantCall",
    "retryDelayMs",
]
