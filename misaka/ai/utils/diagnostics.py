"""Translated from pi's ``packages/ai/src/utils/diagnostics.ts`` (v1.1.0).

MISAKA fork: the two interfaces are pydantic models; an error's name falls back to its class name and it has a stack
only when it carries a ``stack`` string; ``appendAssistantMessageDiagnostic`` also takes a dict-shaped message (durable
and LCM records). Also provides cross-provider failure attribution, sanitized 6-field failure receipts,
active concurrency tracking, and shared local callback isolation.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from misaka.ai.runtime_observation import observation_metadata
from misaka.ai.utils._sdk_error import provider_error_status
from misaka.utils import atomic
from misaka.utils.values import read_field

_LOG = logging.getLogger("misaka.ai.diagnostics")
_CONCURRENCY_LOCK = threading.Lock()
_ACTIVE_PROVIDER_REQUESTS: dict[str, int] = {}
_RECEIPTS_LOCK = threading.Lock()
_RECENT_RECEIPTS: deque[dict[str, Any]] = deque(maxlen=200)
_RECENT_RECEIPTS_PATH: Path | None = None
_PERSIST_MAX_LINES = 500
_PERSIST_COMPACT_THRESHOLD = 600
_PERSIST_EXECUTOR: ThreadPoolExecutor | None = None
_PERSIST_EXECUTOR_LOCK = threading.Lock()


def _persist_executor() -> ThreadPoolExecutor:
    """One worker, so the file keeps the order the receipts were recorded in."""
    global _PERSIST_EXECUTOR
    with _PERSIST_EXECUTOR_LOCK:
        if _PERSIST_EXECUTOR is None:
            _PERSIST_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="misaka-receipts")
        return _PERSIST_EXECUTOR

_BEARER_SECRET_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]{6,}", re.IGNORECASE)
_SK_SECRET_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b")
_SECRET_FIELDS = (
    # The vendor prefix is part of the field so `x-goog-api-key` matches whole; matching the bare
    # `api-key` inside it would be blocked by the lookbehind on the hyphen in front of it.
    r"(?:(?:[a-z0-9]+-)*(?:api[_-]?key|x-api-key|authorization|access[_-]?token|refresh[_-]?token|"
    r"id[_-]?token|client[_-]?secret|auth[_-]?token|bearer[_-]?token|token))"
)
_QUOTED_SECRET_RE = re.compile(
    rf"""(?P<prefix>(?<![\w?&-])(?P<key_quote>['"]?){_SECRET_FIELDS}(?P=key_quote)\s*[:=]\s*)(?P<quote>['"])"""
    r"""(?:\\.|(?!(?P=quote))[^\\\r\n])*(?P=quote)""",
    re.IGNORECASE,
)
# In JSON nested inside a quoted string the delimiter is an escaped quote.
# A quote in the value has extra escaping. Each literal trailing backslash
# adds two runs of (delimiter escape + one slash) before the true end.
_ESCAPED_SECRET_RE = re.compile(
    rf"""(?P<key>(?<!\\)(?P<slash>\\+)["']{_SECRET_FIELDS}(?P=slash)["']\s*:\s*(?P=slash)(?P<quote>["']))"""
    r"""[^\r\n]*?(?:(?<!\\)(?:(?P=slash)\\(?P=slash)\\)*(?P<end>(?P=slash)(?P=quote))|(?=[\r\n]|$))""",
    re.IGNORECASE,
)
_QUERY_SECRET_RE = re.compile(rf"""([?&](?:key|secret|{_SECRET_FIELDS})=)[^&\s"'<>\#]*""", re.IGNORECASE)
_HEADER_SECRET_RE = re.compile(
    rf"""(?<![\w?&-])({_SECRET_FIELDS}\s*[:=]\s*)(?!Basic\s+authentication\b)"""
    r"""((?:Basic|Bearer)\s+)?(?:\[REDACTED\]|[^\s,;'"}\]]+)""",
    re.IGNORECASE,
)

_AUTH_OR_QUOTA_RE = re.compile(
    r"\b(?:usage[_ -]?limit(?:[_ -](?:reached|exceeded))?|rate[_ -]?limit(?:ed|ing|[_ -](?:exceeded|error))?|"
    r"subscription_sharing_usage_limit_exceeded|usage_not_included|insufficient[_ -]quota|"
    r"(?:exceeded|exhausted|out of) quota|quota[_ -](?:reached|exceeded|exhausted|limit)|"
    r"credit balance|insufficient credits?|billing[_ -](?:hard[_ -])?limit(?:[_ -]reached)?|"
    r"unauthorized|forbidden|permission_denied|authentication[_ -](?:error|fail(?:ed|s)?|required)|"
    r"(?:invalid|missing|no)[_ -](?:x-)?api[_ -]?key|api[_ -]?key (?:is )?(?:invalid|missing|expired)|"
    r"invalid_token|(?:token|credentials) (?:has |have )?expired|expired (?:access |refresh )?token)\b",
    re.IGNORECASE,
)
_HTTP_STATUS_RE = re.compile(
    r"^\s*(?:http(?:/\d+(?:\.\d+)?)?(?:\s+status(?:\s+code)?)?|status(?:\s+code)?)"
    r"(?:\s*[:=]\s*|\s+)([45][0-9]{2})(?=$|[\s:;,)\]}])",
    re.IGNORECASE,
)
_RATE_LIMIT_RE = re.compile(
    r"^\s*(?:error code\s*:\s*429\b|429\s*[:{])|\bthrottling(?:exception| error)\b|(?<![a-z])rate[_ -]?limit|"
    r"too many requests|tokens? per (?:minute|second|hour|day)\b",
    re.IGNORECASE,
)
_NETWORK_RE = re.compile(
    r"\b(?:timed out|(?:connect(?:ion)?|read|write|socket|network|request) timeout|"
    r"(?:api)?(?:connectionerror|timeouterror|timeoutexception)|(?:connect|read|write|pool)timeout|"
    r"(?:connection|socket|network) (?:refused|reset|closed|lost|unreachable|failed|error)|"
    r"connecterror|readerror|writeerror|remoteprotocolerror|disconnect(?:ed|ion)|"
    r"without (?:sending )?a response|no response (?:received|from)|unexpected eof|"
    r"dns (?:lookup|resolution)|getaddrinfo|gaierror)\b",
    re.IGNORECASE,
)


class _DiagnosticsModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DiagnosticErrorInfo(_DiagnosticsModel):
    name: str | None = None
    message: str
    stack: str | None = None
    code: str | int | None = None


class AssistantMessageDiagnostic(_DiagnosticsModel):
    type: str
    timestamp: int
    error: DiagnosticErrorInfo | None = None
    details: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class FailureReceiptMeta:
    stage: str | None = None
    status_code: int | None = None
    request_id: str | None = None
    response_id: str | None = None
    attempts: int | None = None
    retry_delays_ms: list[float] | None = None
    stop_reason: str | None = None
    callback: str | None = None
    role: str | None = None
    session_id: str | None = None


@dataclass(slots=True)
class _ProviderRetryLedger:
    attempts: int = 0
    delays_ms: list[float] = field(default_factory=list)
    placeholders: dict[str, tuple[str, str]] = field(default_factory=dict)
    incomplete_fragment: bool = False


_PROVIDER_RETRY_LEDGER: ContextVar[_ProviderRetryLedger | None] = ContextVar("provider_retry_ledger", default=None)
_ATTEMPT_GUARD: ContextVar[Callable[[], None] | None] = ContextVar("provider_attempt_guard", default=None)


@contextmanager
def guardProviderAttempts(guard: Callable[[], None]):
    """An adapter's retries and transport fallbacks can spend a new request allowance."""
    token = _ATTEMPT_GUARD.set(guard)
    try:
        yield
    finally:
        _ATTEMPT_GUARD.reset(token)


def providerAttemptsGuarded() -> bool:
    """A managed study cannot assume delivery failed after a lost connection."""
    return _ATTEMPT_GUARD.get() is not None


# Distinguish an SDK forwarder with no current consumer from a hook returning None.
NO_STREAM_EVENT_CONSUMER = object()


class ProviderCallbackError(RuntimeError):
    """A caller-supplied provider hook (onPayload/onResponse/onProviderStreamEvent) threw locally."""

    def __init__(self, callback: str, cause: Exception) -> None:
        super().__init__(formatThrownValue(cause))
        self.callback = callback
        self.cause = cause


async def callProviderCallback(
    name: str,
    callback: Callable[..., Any] | None,
    *args: Any,
) -> Any:
    if callback is None:
        return None
    try:
        result = callback(*args)
        if inspect.isawaitable(result):
            return await result
        return result
    except Exception as error:
        raise ProviderCallbackError(name, error) from error


@contextmanager
def trackProviderRequest(provider: str | None):
    """Track concurrent in-flight requests to ``provider`` in this process."""
    key = str(provider or "unknown")
    with _CONCURRENCY_LOCK:
        _ACTIVE_PROVIDER_REQUESTS[key] = _ACTIVE_PROVIDER_REQUESTS.get(key, 0) + 1
    token = _PROVIDER_RETRY_LEDGER.set(_ProviderRetryLedger())
    try:
        yield
    finally:
        _PROVIDER_RETRY_LEDGER.reset(token)
        with _CONCURRENCY_LOCK:
            remaining = _ACTIVE_PROVIDER_REQUESTS.get(key, 1) - 1
            if remaining <= 0:
                _ACTIVE_PROVIDER_REQUESTS.pop(key, None)
            else:
                _ACTIVE_PROVIDER_REQUESTS[key] = remaining


def recordProviderRetryEvent(*, attempt: bool = False, delay_ms: float | None = None) -> None:
    ledger = _PROVIDER_RETRY_LEDGER.get()
    if attempt and ledger is not None and ledger.incomplete_fragment:
        raise ValueError("Cannot dispatch an incomplete tool batch.")
    if attempt and (guard := _ATTEMPT_GUARD.get()) is not None:
        guard()
    if ledger is not None:
        ledger.attempts += int(attempt)
        if delay_ms is not None:
            ledger.delays_ms.append(delay_ms)


def markIncompleteToolFragment() -> None:
    """Single-message conversion is useful for previews, never for dispatch."""
    if (ledger := _PROVIDER_RETRY_LEDGER.get()) is not None:
        ledger.incomplete_fragment = True


def stageReplayPlaceholder(wire_id: str, identity: str, text: str) -> None:
    """A projection alone is not evidence that a provider ever saw this placeholder."""
    # Freeze the submitted set at dispatch. A later socket-cache preview of the
    # response describes the next conversation state, never this request's input.
    if (ledger := _PROVIDER_RETRY_LEDGER.get()) is not None and not ledger.attempts:
        ledger.placeholders[wire_id] = (identity, text)


def verifyChatPlaceholders(params: Any) -> None:
    """A payload hook can remove or replace a synthetic result before dispatch."""
    if (ledger := _PROVIDER_RETRY_LEDGER.get()) is None or not ledger.placeholders:
        return
    rows = params.get("messages", ()) if isinstance(params, dict) else ()
    retained = {}
    for row in rows:
        if isinstance(row, dict) and row.get("role") == "tool":
            wire_id = row.get("tool_call_id")
            value = ledger.placeholders.get(wire_id)
            if value and row.get("content") == value[1]:
                retained[wire_id] = value
    ledger.placeholders = retained


def recordReplaySubmission(message: Any) -> None:
    """Keep an opaque source reference with the response on this branch, independent of tracing."""
    ledger = _PROVIDER_RETRY_LEDGER.get()
    if ledger is None or not ledger.attempts or not ledger.placeholders:
        return
    appendAssistantMessageDiagnostic(message, AssistantMessageDiagnostic(
        type="tool_replay_submitted", timestamp=int(time.time() * 1000),
        details={"placeholders": [identity for identity, _ in ledger.placeholders.values()],
                 "requestId": observation_metadata().get("request_id")},
    ))
    ledger.placeholders.clear()


def activeProviderConcurrency(provider: str | None) -> int:
    key = str(provider or "unknown")
    with _CONCURRENCY_LOCK:
        return _ACTIVE_PROVIDER_REQUESTS.get(key, 0)


def formatThrownValue(value: Any) -> str:
    if isinstance(value, Exception):
        name = getattr(value, "name", value.__class__.__name__)
        return str(value) or name
    if isinstance(value, str):
        return value
    return str(value)


def extractDiagnosticError(error: Any) -> DiagnosticErrorInfo:
    if not isinstance(error, Exception):
        return DiagnosticErrorInfo(name="ThrownValue", message=formatThrownValue(error))

    code = getattr(error, "code", None)
    name = getattr(error, "name", None) or error.__class__.__name__ or None
    stack = getattr(error, "stack", None)
    if not isinstance(stack, str):
        stack = None
    return DiagnosticErrorInfo(
        name=name,
        message=str(error) or name,
        stack=stack,
        code=code if isinstance(code, (str, int)) else None,
    )


def createAssistantMessageDiagnostic(
    type: str,
    error: Any,
    details: dict[str, Any] | None = None,
) -> AssistantMessageDiagnostic:
    return AssistantMessageDiagnostic(
        type=type,
        timestamp=int(time.time() * 1000),
        error=extractDiagnosticError(error),
        details=details,
    )


def _nonBlankText(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def sanitizeDiagnosticText(text: str | None) -> str:
    """Scrub bearer tokens, API keys, and auth headers from diagnostic text before storage or display."""
    if not text:
        return ""
    cleaned = _BEARER_SECRET_RE.sub(r"\1[REDACTED]", text)
    cleaned = _SK_SECRET_RE.sub("[REDACTED]", cleaned)
    cleaned = _ESCAPED_SECRET_RE.sub(r"\g<key>[REDACTED]\g<end>", cleaned)
    cleaned = _QUOTED_SECRET_RE.sub(r"\g<prefix>\g<quote>[REDACTED]\g<quote>", cleaned)
    cleaned = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    return _HEADER_SECRET_RE.sub(r"\1\2[REDACTED]", cleaned)


def _receipts_file_path() -> Path | None:
    try:
        from misaka.config import home

        return home.path("provider_failure_receipts")
    except (OSError, ValueError):
        return None


def _memory_receipts(path: Path | None) -> deque[dict[str, Any]]:
    """The same process may switch homes. Receipts must follow their original home."""
    global _RECENT_RECEIPTS_PATH
    if path != _RECENT_RECEIPTS_PATH:
        _RECENT_RECEIPTS.clear()
        _RECENT_RECEIPTS_PATH = path
    return _RECENT_RECEIPTS


def _decode_receipt_lines(lines: Iterable[str]) -> list[dict[str, Any]]:
    items = []
    for line in lines:
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            items.append(parsed)
    return items


def _persist_receipt(path: Path | None, receipt: dict[str, Any]) -> None:
    if path is None:
        return
    # filelock drags in sqlite3; importing it here keeps misaka.durable free of it.
    from filelock import FileLock, Timeout

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(f"{path}.lock", timeout=2):
            with open(path, "a", encoding="utf-8", newline="\n",
                      opener=lambda name, flags: os.open(name, flags, 0o600)) as fh:
                fh.write(json.dumps(receipt, ensure_ascii=False) + "\n")
            lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
            if len(lines) - 1 > _PERSIST_COMPACT_THRESHOLD:
                retained = _unique_receipts(_decode_receipt_lines(lines))[-_PERSIST_MAX_LINES:]
                payload = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in retained)
                atomic.write_text(path, payload, mode=0o600)
    except (OSError, Timeout) as error:
        _LOG.warning("Failure receipt could not be saved (%s)", type(error).__name__)


def _load_persisted_receipts(path: Path | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    from filelock import FileLock, Timeout

    try:
        if not path.exists():
            return []
        with FileLock(f"{path}.lock", timeout=2), path.open(encoding="utf-8", errors="replace") as stream:
            return _decode_receipt_lines(stream)
    except (OSError, Timeout) as error:
        _LOG.warning("Failure receipts could not be read (%s)", type(error).__name__)
        return []


def _extract_status_code(cause: BaseException, status_code: int | None) -> int | None:
    if isinstance(status_code, int) and not isinstance(status_code, bool):
        return status_code
    direct = provider_error_status(cause)
    return direct if direct is not None else provider_error_status(cause.__cause__)


def _set_retry_stop_terminal(message: Any) -> None:
    if isinstance(message, dict):
        message["retryStop"] = "provider_terminal"
    elif hasattr(message, "retryStop"):
        try:
            message.retryStop = "provider_terminal"
        except Exception as err:  # noqa: BLE001
            _LOG.debug("Unable to set retryStop on message: %s", err)


def _http_status(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599 else None


def _effective_stage(stage: str | None, status_code: int | None) -> str | None:
    """An HTTP status code proves a response arrived even if the SDK raised inside the connect call."""
    if stage == "connect" and _http_status(status_code) is not None:
        return "response_headers"
    return stage


def _reported_http_status(error: Any, status_code: int | None, details: list[str]) -> int | None:
    status = _http_status(status_code)
    if status is None and isinstance(error, BaseException):
        status = _http_status(_extract_status_code(error, None))
    if status is not None:
        return status
    for detail in details:
        if match := _HTTP_STATUS_RE.match(detail):
            return int(match[1])
    return None


def _http_failure_category(status: int | None) -> str | None:
    if status in (401, 403, 429):
        return "auth_or_quota"
    if status is None or status < 400:
        return None
    return "provider_request_rejected" if status < 500 else "provider_service_error"


def _is_transport_failure(error: Any, text: str, stage: str | None) -> bool:
    if isinstance(error, (ConnectionError, TimeoutError)):
        return True
    name = type(error).__name__ if isinstance(error, BaseException) else ""
    return bool(_NETWORK_RE.search(f"{text} {name}")) or (stage == "connect" and not text)


def isRateLimitFailure(message: Any, text: str, status_code: int | None = None) -> bool:
    if _reported_http_status(None, status_code, [text]) == 429 or _RATE_LIMIT_RE.search(text):
        return True
    diagnostic = latestFailureReceipt(message)
    return diagnostic is not None and diagnostic["details"].get("status_code") == 429


def classifyProviderFailure(
    error: Any = None,
    message: Any = None,
    *,
    stage: str | None = None,
    status_code: int | None = None,
    content_delivered: bool = False,
) -> str:
    """Attribute a failure using the available response and transport evidence."""
    if isinstance(error, ProviderCallbackError) or (message is not None and isLocalProviderCallbackFailure(message)):
        return "local_callback"
    details = [part for part in (
        _nonBlankText(read_field(message, "errorMessage")),
        _nonBlankText(str(error)) if error is not None else None,
    ) if part]
    text = " ".join(details)
    from misaka.ai.utils.overflow import matchesContextOverflow

    status = _reported_http_status(error, status_code, details)
    if isRateLimitFailure(message, text, status):
        return "auth_or_quota"
    if matchesContextOverflow(text, read_field(message, "provider")):
        return "context_overflow"
    http_category = _http_failure_category(status)
    if http_category == "auth_or_quota" or _AUTH_OR_QUOTA_RE.search(text):
        return "auth_or_quota"
    if http_category is not None:
        return http_category
    content = read_field(message, "content")
    if content_delivered or stage == "stream_read" or (isinstance(content, (list, tuple)) and content):
        return "stream_interrupted"
    if status is None and _is_transport_failure(error, text, stage):
        return "network_disconnect"
    return "request_failed"


def recordEmptyProviderFailureDiagnostic(message: Any, error: Any) -> None:
    """Keep only the final exception's class when ``errorMessage`` is empty.

    ``isRetryableAssistantError`` reads ``errorMessage``, so leaving ``errorMessage`` untouched
    guarantees that recording diagnostics never alters session-level retry counts.
    """
    if (
        read_field(message, "stopReason") == "aborted"
        or _nonBlankText(read_field(message, "errorMessage"))
        or not isinstance(error, BaseException)
    ):
        return
    _appendProviderRequestFailureDiagnostic(message, error)


def recordProviderCallbackFailureDiagnostic(
    message: Any, error: Exception, callback: str, meta: FailureReceiptMeta | None = None,
) -> None:
    _appendProviderRequestFailureDiagnostic(message, error, {"origin": "local_callback", "callback": callback})
    stage = {
        "onPayload": "prepare_payload",
        "onResponse": "response_headers",
        "onProviderStreamEvent": "stream_read",
    }.get(callback)
    recordProviderFailureReceipt(
        message,
        error,
        meta,
        stage=stage or (meta.stage if meta is not None else None),
        callback=callback,
        stop_reason="local_callback_no_retry",
    )


def recordProviderFailureReceipt(
    message: Any,
    error: Any,
    meta: FailureReceiptMeta | None = None,
    **fields: Any,
) -> dict[str, Any] | None:
    """Record a sanitized diagnostic receipt without modifying the outcome of the request."""
    if read_field(message, "stopReason") == "aborted" or not isinstance(error, BaseException):
        return None
    meta = FailureReceiptMeta(**fields) if meta is None else replace(meta, **fields)
    receipt = _build_failure_receipt(message, error, meta)
    _store_failure_receipt(receipt)
    _log_failure_receipt(receipt)
    return receipt


def _build_failure_receipt(message: Any, error: BaseException, meta: FailureReceiptMeta) -> dict[str, Any]:
    cause = error.cause if isinstance(error, ProviderCallbackError) else error
    callback = meta.callback or (error.callback if isinstance(error, ProviderCallbackError) else None)
    provider = _nonBlankText(read_field(message, "provider"))
    code = _extract_status_code(cause, meta.status_code)
    effective_stage = _effective_stage(meta.stage, code)
    observation = observation_metadata()
    ledger = _PROVIDER_RETRY_LEDGER.get()
    concurrency = activeProviderConcurrency(provider)
    optional = {
        "callback": callback,
        "provider": provider,
        "model": _nonBlankText(read_field(message, "model")),
        "stage": effective_stage,
        "status_code": code,
        "request_id": meta.request_id or _nonBlankText(getattr(cause, "request_id", None))
        or _nonBlankText(read_field(message, "requestId")),
        "response_id": meta.response_id or _nonBlankText(read_field(message, "responseId")),
        "logical_request_id": _nonBlankText(observation.get("request_id")),
        "auxiliary": True if observation.get("auxiliary") else None,
        "purpose": _nonBlankText(observation.get("purpose")),
        "parent_request_id": _nonBlankText(observation.get("parent_request_id")),
        "run_id": _nonBlankText(observation.get("run_id")),
        "attempts": meta.attempts,
        "retry_delays_ms": list(meta.retry_delays_ms) if meta.retry_delays_ms is not None else None,
        "provider_attempts": ledger.attempts if ledger is not None else None,
        "provider_retry_delays_ms": list(ledger.delays_ms) if ledger else None,
        "stop_reason": meta.stop_reason,
        "role": meta.role or _nonBlankText(observation.get("role")),
        "session_id": meta.session_id or _nonBlankText(observation.get("session_id")),
        "active_concurrency": concurrency or None,
    }
    raw_msg = _nonBlankText(read_field(message, "errorMessage")) or _nonBlankText(str(cause)) or ""
    return {
        "receipt_id": uuid4().hex,
        "timestamp": time.time_ns() // 1_000_000,
        "error_name": type(cause).__name__,
        "error_message": sanitizeDiagnosticText(raw_msg),
        "origin": "local_callback" if callback else "provider",
        "category": "local_callback" if callback else classifyProviderFailure(
            cause, message, stage=effective_stage, status_code=code,
        ),
        **{key: value for key, value in optional.items() if value is not None},
    }


def _store_failure_receipt(receipt: dict[str, Any]) -> None:
    path = _receipts_file_path()
    with _RECEIPTS_LOCK:
        _memory_receipts(path).append(receipt)
        write = _schedule_persist(path, receipt)
    _wait_for_sync_write(write)


def _schedule_persist(path: Path | None, receipt: dict[str, Any]) -> Future[None] | None:
    # Keep writes in registration order, including enrichment from worker threads.
    # The in-memory receipt can change while an earlier version is still queued.
    try:
        return _persist_executor().submit(_persist_receipt, path, deepcopy(receipt))
    except RuntimeError:
        _LOG.warning("Failure receipt writer is shutting down")
        return None


def _wait_for_sync_write(write: Future[None] | None) -> None:
    """Synchronous callers can reopen immediately. An event loop never waits for disk."""
    if write is None:
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        write.result()


def _log_failure_receipt(receipt: dict[str, Any]) -> None:
    _LOG.warning(
        "provider_failure category=%s origin=%s provider=%s model=%s stage=%s status=%s "
        "logical_request_id=%s request_id=%s response_id=%s concurrency=%s error=%s",
        *(receipt.get(key, "-") for key in (
            "category", "origin", "provider", "model", "stage", "status_code", "logical_request_id",
            "request_id", "response_id", "active_concurrency", "error_name",
        )),
    )


def enrichLatestFailureReceipt(
    *,
    provider: str | None = None,
    request_id: str | None = None,
    response_id: str | None = None,
    model: str | None = None,
    role: str | None = None,
    session_id: str | None = None,
    attempts: int | None = None,
    retry_delays_ms: list[float] | None = None,
    previous_provider_receipts: Sequence[dict[str, Any] | None] = (),
    stop_reason: str | None = None,
) -> dict[str, Any] | None:
    """Attach session/retry-ledger metadata to the most recent matching failure receipt."""
    path = _receipts_file_path()
    write = None
    with _RECEIPTS_LOCK:
        receipt = _failure_receipt_in_home(
            path, request_id=request_id, response_id=response_id,
            provider=provider, model=model, session_id=session_id,
        )
        if receipt is None:
            return None
        updates = {key: value for key, value in {"role": role, "session_id": session_id}.items() if value is not None}
        if stop_reason and not receipt.get("stop_reason"):
            updates["stop_reason"] = stop_reason
        if attempts is not None:
            updates.update(_combined_retry_ledger(receipt, previous_provider_receipts, attempts, retry_delays_ms or []))
        elif retry_delays_ms is not None:
            updates["retry_delays_ms"] = list(retry_delays_ms)
        if any(receipt.get(key) != value for key, value in updates.items()):
            receipt.update(updates)
            candidates = _memory_receipts(path)
            if not any(item is receipt for item in candidates):
                candidates.append(receipt)
            write = _schedule_persist(path, receipt)
        visible = _receipt_for_display(receipt)
    _wait_for_sync_write(write)
    return visible


def _combined_retry_ledger(
    current: dict[str, Any],
    previous: Sequence[dict[str, Any] | None],
    session_attempts: int,
    session_delays: list[float],
) -> dict[str, Any]:
    """Merge provider retries for each failure in the session, preserving their order."""
    extra_attempts = 0
    delays = []
    for index, prior in enumerate(previous):
        if prior:
            extra_attempts += max(0, prior.get("provider_attempts", 0) - 1)
            delays.extend(prior.get("provider_retry_delays_ms", ()))
        if index < len(session_delays):
            delays.append(session_delays[index])
    delays.extend(session_delays[len(previous):])
    delays.extend(current.get("provider_retry_delays_ms", ()))
    extra_attempts += max(0, current.get("provider_attempts", 0) - 1)
    return {
        "session_attempts": session_attempts,
        "session_retry_delays_ms": list(session_delays),
        "attempts": session_attempts + extra_attempts,
        "retry_delays_ms": delays,
    }


def _receipt_identity(item: dict[str, Any]) -> tuple[Any, ...]:
    if receipt_id := _nonBlankText(item.get("receipt_id")):
        return (receipt_id,)
    return (
        _receipt_time(item),
        *(_nonBlankText(item.get(key)) for key in (
            "provider", "model", "request_id", "response_id", "error_name", "error_message",
        )),
    )


def _receipt_time(item: dict[str, Any]) -> int:
    try:
        return int(read_field(item, "timestamp", 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _unique_receipts(receipts: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    merged = {_receipt_identity(receipt): receipt for receipt in receipts}
    return sorted(merged.values(), key=_receipt_time)


def _receipt_for_display(receipt: dict[str, Any]) -> dict[str, Any]:
    # Files written by older versions may contain values the current filters now recognize.
    visible = {**receipt, "error_message": sanitizeDiagnosticText(_nonBlankText(receipt.get("error_message")))}
    status = _http_status(receipt.get("status_code"))
    if visible.get("stage") == "connect" and status is not None:
        visible["stage"] = "response_headers"
    if (
        status is not None and status >= 400
        and receipt.get("category") in (None, "", "request_failed", "network_disconnect")
        and receipt.get("origin") != "local_callback"
    ):
        visible["category"] = classifyProviderFailure(visible["error_message"], status_code=status)
    return visible


def recentFailureReceipts(
    limit: int = 20, *, provider: str | None = None, session_id: str | None = None,
    run_id: str | None = None, main_only: bool = False,
) -> list[dict[str, Any]]:
    path = _receipts_file_path()
    persisted = _load_persisted_receipts(path)
    with _RECEIPTS_LOCK:
        items = _unique_receipts([*persisted, *[dict(item) for item in _memory_receipts(path)]])
    filtered = [
        item for item in items
        if (provider is None or item.get("provider") == provider)
        and (session_id is None or item.get("session_id") == session_id)
        and (run_id is None or item.get("run_id", item.get("session_id")) == run_id)
        and (not main_only or (
            not item.get("auxiliary") and not item.get("parent_request_id")
            and item.get("purpose") in (None, "main") and item.get("logical_request_id")
        ))
    ]
    return [_receipt_for_display(item) for item in filtered[-max(1, limit):]]


def _select_failure_receipt(
    candidates: Iterable[dict[str, Any]],
    *,
    request_id: str | None,
    response_id: str | None,
    provider: str | None,
    model: str | None,
    session_id: str | None,
) -> dict[str, Any] | None:
    eligible = [
        item for item in candidates
        if (provider is None or item.get("provider") == provider)
        and (model is None or item.get("model") in (None, model))
        and (session_id is None or item.get("session_id") in (None, session_id))
    ]
    for key, value, other_key, other_id in (
        ("logical_request_id", request_id, None, None),
        ("request_id", request_id, "response_id", response_id),
        ("response_id", response_id, "request_id", request_id),
    ):
        if value is None:
            continue
        matched = [
            item for item in eligible
            if item.get(key) == value and (other_id is None or item.get(other_key) in (None, other_id))
        ]
        if matched:
            if session_id is not None:
                owned = [item for item in matched if item.get("session_id") == session_id]
                matched = owned or matched
            return matched[0] if len(matched) == 1 else None
        if key == "logical_request_id":
            # A different logical request cannot belong to this message, even if the
            # provider reused an external response ID or the model names coincide.
            eligible = [item for item in eligible if not item.get("logical_request_id")]
    return None


def _failure_receipt_in_home(path: Path | None, **match: str | None) -> dict[str, Any] | None:
    if not (match["request_id"] or match["response_id"]):
        return None
    candidates = _memory_receipts(path)
    receipt = _select_failure_receipt(candidates, **match)
    if (
        receipt is not None
        and match["request_id"] is not None
        and receipt.get("logical_request_id") == match["request_id"]
        and (match["session_id"] is None or receipt.get("session_id") == match["session_id"])
    ):
        return receipt
    # A provider response ID can recur. Compare durable and in-memory evidence before
    # accepting it as a fallback for a missing logical request ID.
    combined = _unique_receipts([*_load_persisted_receipts(path), *candidates])
    return _select_failure_receipt(combined, **match)


def failureReceiptForMessage(message: Any, *, session_id: str | None = None) -> dict[str, Any] | None:
    path = _receipts_file_path()
    with _RECEIPTS_LOCK:
        receipt = _failure_receipt_in_home(
            path, request_id=_nonBlankText(read_field(message, "requestId")),
            response_id=_nonBlankText(read_field(message, "responseId")),
            provider=_nonBlankText(read_field(message, "provider")), model=_nonBlankText(read_field(message, "model")),
            session_id=session_id,
        )
    return _receipt_for_display(receipt) if receipt is not None else None


def _has_visible_partial(message: Any) -> bool:
    content = read_field(message, "content")
    if isinstance(content, str):
        return bool(content.strip())
    if not isinstance(content, (list, tuple)):
        return False
    return any(
        read_field(block, "type") == "text" and _nonBlankText(read_field(block, "text"))
        for block in content
    )


def explainFailure(message: Any, *, session_id: str | None = None) -> dict[str, Any]:
    """Return a user-friendly attribution summary for a failed assistant message."""
    receipt = failureReceiptForMessage(message, session_id=session_id)
    category = read_field(receipt, "category") or classifyProviderFailure(message=message)
    labels = {
        "auth_or_quota": "账号额度受限或登录鉴权失效",
        "provider_request_rejected": "模型服务拒绝了请求",
        "provider_service_error": "模型服务返回错误",
        "network_disconnect": "网络连接中断或响应前超时",
        "stream_interrupted": "回复传输中途断流",
        "context_overflow": "对话上下文超出模型长度上限",
        "local_callback": "本地回调或参数准备出错",
    }
    hints = {
        "auth_or_quota": "可以检查账号额度和登录状态，再发「继续」。",
        "provider_request_rejected": "可以检查请求参数和模型设置。",
        "provider_service_error": "可以稍后发「继续」。",
        "network_disconnect": "可以检查网络连接，再发「继续」。",
        "stream_interrupted": "已收到的文字仍在，可发「继续」。" if _has_visible_partial(message) else "可发「继续」重新请求回复。",
        "context_overflow": "可以用 /compact 压缩当前对话后继续。",
        "local_callback": "可以检查最近修改的设置或扩展，再试一次。",
    }
    if (
        category == "local_callback"
        and read_field(receipt, "stage") == "prepare_payload"
        and read_field(receipt, "provider_attempts") == 0
        and read_field(receipt, "session_attempts", 1) == 1
    ):
        hints["local_callback"] = "本次尚未发出模型请求，可以检查最近修改的设置或扩展。"
    return {
        "category": category,
        "label": labels.get(category, "请求失败"),
        "hint": hints.get(category, ""),
        "detail": sanitizeDiagnosticText(displayedRequestError(message, default="Unknown error")),
        "receipt": receipt or latestFailureReceipt(message),
    }


def recordProviderFailure(
    message: Any,
    error: Any,
    *,
    stage: str | None = None,
    status_code: int | None = None,
    request_id: str | None = None,
    response_id: str | None = None,
    attempts: int | None = None,
    stop_reason: str | None = None,
) -> None:
    """Unified entry point for all providers' terminal error handler."""
    meta = FailureReceiptMeta(
        stage=stage, status_code=status_code, request_id=request_id, response_id=response_id,
        attempts=attempts, stop_reason=stop_reason,
    )
    if isinstance(error, ProviderCallbackError):
        _set_retry_stop_terminal(message)
        recordProviderCallbackFailureDiagnostic(message, error.cause, error.callback, meta)
    else:
        receipt = recordProviderFailureReceipt(message, error, meta)
        if receipt is not None and receipt.get("status_code") == 429:
            # Some SDKs omit the status from a bare "Too many tokens" error.
            # Preserve that evidence for later overflow checks after a replay.
            _appendProviderRequestFailureDiagnostic(message, error, {"status_code": 429})
        else:
            recordEmptyProviderFailureDiagnostic(message, error)


def isLocalProviderCallbackFailure(message: Any) -> bool:
    """Read the failure source even after the session's retry fields have been discarded."""
    diagnostics = read_field(message, "diagnostics")
    return isinstance(diagnostics, (list, tuple)) and any(
        read_field(diagnostic, "type") == "provider_request_failure"
        and read_field(read_field(diagnostic, "details"), "origin") == "local_callback"
        for diagnostic in diagnostics
    )


def _appendProviderRequestFailureDiagnostic(
    message: Any, error: BaseException, details: dict[str, Any] | None = None,
) -> None:
    appendAssistantMessageDiagnostic(
        message,
        AssistantMessageDiagnostic(
            type="provider_request_failure",
            timestamp=time.time_ns() // 1_000_000,
            error=DiagnosticErrorInfo(name=type(error).__name__, message=""),
            details=details,
        ),
    )


def latestFailureReceipt(message: Any) -> dict[str, Any] | None:
    diagnostics = read_field(message, "diagnostics")
    if not isinstance(diagnostics, (list, tuple)):
        return None
    for diagnostic in reversed(diagnostics):
        if read_field(diagnostic, "type") != "provider_request_failure":
            continue
        err = read_field(diagnostic, "error")
        details = read_field(diagnostic, "details")
        return {
            "timestamp": read_field(diagnostic, "timestamp"),
            "error_name": read_field(err, "name") if err is not None else None,
            "details": dict(details) if isinstance(details, dict) else {},
        }
    return None


def displayedRequestError(message: Any, default: str = "Error") -> str:
    """Human-readable failure text for an assistant message, falling back to terminal failure diagnostics."""
    text = _nonBlankText(read_field(message, "errorMessage"))
    if text:
        return text
    receipt = latestFailureReceipt(message)
    if receipt is not None:
        name = _nonBlankText(receipt.get("error_name"))
        return name or default
    return default


def appendAssistantMessageDiagnostic(message: Any, diagnostic: AssistantMessageDiagnostic) -> None:
    if isinstance(message, dict):
        diagnostics = list(message.get("diagnostics") or [])
        diagnostics.append(diagnostic)
        message["diagnostics"] = diagnostics
        return

    diagnostics = list(getattr(message, "diagnostics", None) or [])
    diagnostics.append(diagnostic)
    try:
        message.diagnostics = diagnostics
    except (AttributeError, ValueError):
        _LOG.debug("%s does not carry assistant message diagnostics", type(message).__name__)


__all__ = [
    "AssistantMessageDiagnostic",
    "DiagnosticErrorInfo",
    "FailureReceiptMeta",
    "ProviderCallbackError",
    "activeProviderConcurrency",
    "appendAssistantMessageDiagnostic",
    "callProviderCallback",
    "classifyProviderFailure",
    "createAssistantMessageDiagnostic",
    "displayedRequestError",
    "enrichLatestFailureReceipt",
    "explainFailure",
    "extractDiagnosticError",
    "failureReceiptForMessage",
    "formatThrownValue",
    "guardProviderAttempts",
    "isLocalProviderCallbackFailure",
    "isRateLimitFailure",
    "latestFailureReceipt",
    "recentFailureReceipts",
    "recordEmptyProviderFailureDiagnostic",
    "recordProviderCallbackFailureDiagnostic",
    "recordProviderFailure",
    "recordProviderFailureReceipt",
    "recordProviderRetryEvent",
    "sanitizeDiagnosticText",
    "trackProviderRequest",
]
