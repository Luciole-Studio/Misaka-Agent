"""Translated from pi's ``packages/ai/src/utils/diagnostics.ts`` (v1.1.0).

MISAKA fork: the two interfaces are pydantic models; an error's name falls back to its class name and it has a stack
only when it carries a ``stack`` string; ``appendAssistantMessageDiagnostic`` also takes a dict-shaped message (durable
and LCM records). Also provides cross-provider failure attribution (5 categories), sanitized 6-field failure receipts,
active concurrency tracking, and shared local callback isolation.
"""

from __future__ import annotations

import inspect
import json
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from misaka.ai.utils._sdk_error import provider_error_status
from misaka.utils.values import read_field

_LOG = logging.getLogger("misaka.ai.diagnostics")
_CONCURRENCY_LOCK = threading.Lock()
_ACTIVE_PROVIDER_REQUESTS: dict[str, int] = {}
_RECEIPTS_LOCK = threading.Lock()
_RECENT_RECEIPTS: deque[dict[str, Any]] = deque(maxlen=200)
_PERSIST_MAX_LINES = 500
_PERSIST_COMPACT_THRESHOLD = 600

_BEARER_SECRET_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]{6,}", re.IGNORECASE)
_SK_SECRET_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b")
_HEADER_SECRET_RE = re.compile(
    r"((?:api[_-]?key|x-api-key|authorization)\s*[:=]\s*)(?!\[REDACTED\])[^\s,;'\"}\]]+",
    re.IGNORECASE,
)

_AUTH_OR_QUOTA_RE = re.compile(
    r"usage.?limit|quota|billing|credit|insufficient_quota|rate.?limit|429|401|403|unauthorized|forbidden|authentication|invalid.?api.?key|expired",
    re.IGNORECASE,
)
_OVERFLOW_RE = re.compile(
    r"context[_ ]length|context window|too many tokens|token limit|prompt (?:is )?too long|request_too_large|maximum context length|exceeds.*maximum",
    re.IGNORECASE,
)
_NETWORK_RE = re.compile(
    r"timeout|timed out|connection|disconnect|reset|aborted|eof|socket|dns|getaddrinfo|remoteprotocolerror|readerror|connecterror|network",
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
    try:
        yield
    finally:
        with _CONCURRENCY_LOCK:
            remaining = _ACTIVE_PROVIDER_REQUESTS.get(key, 1) - 1
            if remaining <= 0:
                _ACTIVE_PROVIDER_REQUESTS.pop(key, None)
            else:
                _ACTIVE_PROVIDER_REQUESTS[key] = remaining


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
    return _HEADER_SECRET_RE.sub(r"\1[REDACTED]", cleaned)


def _receipts_file_path() -> Path | None:
    try:
        from misaka.config import home

        return home.home() / "state" / "provider-failure-receipts.jsonl"
    except Exception:  # noqa: BLE001
        return None


def _persist_receipt(receipt: dict[str, Any]) -> None:
    path = _receipts_file_path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(receipt, ensure_ascii=False) + "\n")
        lines = path.read_text(encoding="utf-8").splitlines()
        if len(lines) > _PERSIST_COMPACT_THRESHOLD:
            kept = lines[-_PERSIST_MAX_LINES:]
            path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    except OSError:
        return


def _load_persisted_receipts() -> list[dict[str, Any]]:
    path = _receipts_file_path()
    if path is None or not path.exists():
        return []
    items: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                items.append(parsed)
    except OSError:
        return []
    return items


def _extract_status_code(cause: BaseException, status_code: int | None) -> int | None:
    if isinstance(status_code, int) and not isinstance(status_code, bool):
        return status_code
    return provider_error_status(cause)


def _set_retry_stop_terminal(message: Any) -> None:
    if isinstance(message, dict):
        message["retryStop"] = "provider_terminal"
    elif hasattr(message, "retryStop"):
        try:
            message.retryStop = "provider_terminal"
        except Exception as err:  # noqa: BLE001
            _LOG.debug("Unable to set retryStop on message: %s", err)


def classifyProviderFailure(
    error: Any = None,
    message: Any = None,
    *,
    stage: str | None = None,
    status_code: int | None = None,
    content_delivered: bool = False,
) -> str:
    """Classify a failure into one of the 5 user-facing root-cause categories."""
    if isinstance(error, ProviderCallbackError) or (message is not None and isLocalProviderCallbackFailure(message)):
        return "local_callback"
    if status_code in (401, 403, 429):
        return "auth_or_quota"
    text = " ".join(
        part
        for part in (
            _nonBlankText(read_field(message, "errorMessage")) if message is not None else None,
            str(error) if error is not None else None,
            type(error).__name__ if isinstance(error, BaseException) else None,
        )
        if part
    )
    if _OVERFLOW_RE.search(text):
        return "context_overflow"
    if _AUTH_OR_QUOTA_RE.search(text):
        return "auth_or_quota"
    if not content_delivered and message is not None:
        content = read_field(message, "content")
        content_delivered = bool(isinstance(content, (list, tuple)) and len(content) > 0)
    if content_delivered or stage == "stream_read":
        return "stream_interrupted"
    if stage in {"connect", "response_headers", "close"} or _NETWORK_RE.search(text):
        return "network_disconnect"
    return "network_disconnect" if status_code is None else "auth_or_quota"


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


def recordProviderCallbackFailureDiagnostic(message: Any, error: Exception, callback: str) -> None:
    _appendProviderRequestFailureDiagnostic(message, error, {"origin": "local_callback", "callback": callback})
    recordProviderFailureReceipt(
        message,
        error,
        stage="local_callback",
        callback=callback,
        stop_reason="local_callback_no_retry",
    )


def recordProviderFailureReceipt(
    message: Any,
    error: Any,
    *,
    stage: str | None = None,
    status_code: int | None = None,
    request_id: str | None = None,
    response_id: str | None = None,
    attempts: int | None = None,
    retry_delays_ms: list[int] | None = None,
    stop_reason: str | None = None,
    callback: str | None = None,
    role: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any] | None:
    """Record a sanitized 6-field diagnostic receipt in memory, durable JSONL, and logger without altering retries."""
    if read_field(message, "stopReason") == "aborted" or not isinstance(error, BaseException):
        return None
    cause = error.cause if isinstance(error, ProviderCallbackError) else error
    cb_name = callback or (error.callback if isinstance(error, ProviderCallbackError) else None)
    provider = _nonBlankText(read_field(message, "provider"))
    model = _nonBlankText(read_field(message, "model"))
    content = read_field(message, "content")
    code = _extract_status_code(cause, status_code)
    req_id = request_id or _nonBlankText(read_field(message, "requestId")) or _nonBlankText(getattr(cause, "request_id", None))
    resp_id = response_id or _nonBlankText(read_field(message, "responseId"))
    category = (
        "local_callback"
        if cb_name
        else classifyProviderFailure(
            cause,
            message,
            stage=stage,
            status_code=code,
            content_delivered=bool(isinstance(content, (list, tuple)) and len(content) > 0),
        )
    )
    concurrency = activeProviderConcurrency(provider)
    optional = {
        "callback": cb_name,
        "provider": provider,
        "model": model,
        "stage": stage,
        "status_code": code,
        "request_id": req_id,
        "response_id": resp_id,
        "attempts": attempts,
        "retry_delays_ms": list(retry_delays_ms) if retry_delays_ms else None,
        "stop_reason": stop_reason,
        "role": role,
        "session_id": session_id,
        "active_concurrency": concurrency if concurrency > 0 else None,
    }
    details: dict[str, Any] = {
        "origin": "local_callback" if cb_name else "provider",
        "category": category,
        **{k: v for k, v in optional.items() if v is not None},
    }
    raw_msg = _nonBlankText(read_field(message, "errorMessage")) or _nonBlankText(str(cause)) or ""
    receipt = {
        "timestamp": time.time_ns() // 1_000_000,
        "error_name": type(cause).__name__,
        "error_message": sanitizeDiagnosticText(raw_msg),
        **details,
    }
    with _RECEIPTS_LOCK:
        _RECENT_RECEIPTS.append(receipt)
        _persist_receipt(receipt)
    _LOG.warning(
        "provider_failure category=%s origin=%s provider=%s model=%s stage=%s status=%s request_id=%s response_id=%s concurrency=%s error=%s",
        category,
        details["origin"],
        provider or "-",
        model or "-",
        stage or "-",
        code if code is not None else "-",
        req_id or "-",
        resp_id or "-",
        concurrency,
        type(cause).__name__,
    )
    return receipt


def enrichLatestFailureReceipt(
    *,
    provider: str | None = None,
    request_id: str | None = None,
    response_id: str | None = None,
    role: str | None = None,
    session_id: str | None = None,
    attempts: int | None = None,
    retry_delays_ms: list[int] | None = None,
    stop_reason: str | None = None,
) -> dict[str, Any] | None:
    """Attach session/retry-ledger metadata to the most recent matching failure receipt."""
    updates = {
        k: v
        for k, v in {
            "role": role,
            "session_id": session_id,
            "attempts": attempts,
            "retry_delays_ms": list(retry_delays_ms) if retry_delays_ms else None,
            "stop_reason": stop_reason,
        }.items()
        if v is not None
    }
    if not updates:
        return None
    with _RECEIPTS_LOCK:
        for receipt in reversed(_RECENT_RECEIPTS):
            if request_id and receipt.get("request_id") != request_id:
                continue
            if response_id and receipt.get("response_id") != response_id:
                continue
            if provider and receipt.get("provider") != provider:
                continue
            receipt.update(updates)
            _persist_receipt(dict(receipt))
            return dict(receipt)
    return None


def _receipt_identity(item: dict[str, Any]) -> tuple[Any, ...]:
    return (
        item.get("timestamp"),
        item.get("provider"),
        item.get("request_id"),
        item.get("response_id"),
        item.get("error_name"),
    )


def recentFailureReceipts(limit: int = 20, *, provider: str | None = None) -> list[dict[str, Any]]:
    with _RECEIPTS_LOCK:
        mem_items = list(_RECENT_RECEIPTS)
        disk_items = _load_persisted_receipts()
    merged: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in disk_items:
        merged[_receipt_identity(item)] = item
    for item in mem_items:
        merged[_receipt_identity(item)] = item
    items = sorted(merged.values(), key=lambda entry: int(entry.get("timestamp") or 0))
    if provider:
        items = [item for item in items if item.get("provider") == provider]
    return items[-max(1, limit) :]


def _matching_recent_receipt(message: Any) -> dict[str, Any] | None:
    req_id = _nonBlankText(read_field(message, "requestId"))
    resp_id = _nonBlankText(read_field(message, "responseId"))
    provider = _nonBlankText(read_field(message, "provider"))
    model = _nonBlankText(read_field(message, "model"))
    with _RECEIPTS_LOCK:
        candidates = list(reversed(_RECENT_RECEIPTS))
    for item in candidates:
        if req_id and item.get("request_id") == req_id:
            return dict(item)
        if resp_id and item.get("response_id") == resp_id:
            return dict(item)
    for item in candidates:
        if provider and item.get("provider") == provider and (not model or item.get("model") == model):
            return dict(item)
    return None


def explainFailure(message: Any) -> dict[str, Any]:
    """Return a user-friendly attribution summary for a failed assistant message."""
    category = classifyProviderFailure(message=message)
    labels = {
        "auth_or_quota": "账号额度受限或登录鉴权失效",
        "network_disconnect": "网络连接中断或响应前超时",
        "stream_interrupted": "回复传输中途断流（已保留已收到的前半段）",
        "context_overflow": "对话上下文超出模型长度上限",
        "local_callback": "本地回调或参数准备出错（未向服务器发送请求）",
    }
    return {
        "category": category,
        "label": labels.get(category, "请求失败"),
        "detail": sanitizeDiagnosticText(displayedRequestError(message, default="Unknown error")),
        "receipt": latestFailureReceipt(message) or _matching_recent_receipt(message),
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
    if isinstance(error, ProviderCallbackError):
        _set_retry_stop_terminal(message)
        recordProviderCallbackFailureDiagnostic(message, error.cause, error.callback)
    else:
        recordEmptyProviderFailureDiagnostic(message, error)
        recordProviderFailureReceipt(
            message,
            error,
            stage=stage,
            status_code=status_code,
            request_id=request_id,
            response_id=response_id,
            attempts=attempts,
            stop_reason=stop_reason,
        )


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
    message.diagnostics = diagnostics


__all__ = [
    "AssistantMessageDiagnostic",
    "DiagnosticErrorInfo",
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
    "formatThrownValue",
    "isLocalProviderCallbackFailure",
    "latestFailureReceipt",
    "recentFailureReceipts",
    "recordEmptyProviderFailureDiagnostic",
    "recordProviderCallbackFailureDiagnostic",
    "recordProviderFailure",
    "recordProviderFailureReceipt",
    "sanitizeDiagnosticText",
    "trackProviderRequest",
]
