"""Translated from pi's ``packages/ai/src/utils/diagnostics.ts`` (v1.1.0).

MISAKA fork: the two interfaces are pydantic models; an error's name falls back to its class name and it has a stack
only when it carries a ``stack`` string; ``appendAssistantMessageDiagnostic`` also takes a dict-shaped message (durable
and LCM records).
"""

from __future__ import annotations

import re
import time
from typing import Any

from pydantic import BaseModel, ConfigDict

from misaka.utils.values import read_field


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


_MAX_DIAGNOSTIC_CAUSE_CHARS = 240
_URL_USERINFO_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s@]+)@")
_URL_SECRET_QUERY_RE = re.compile(
    r"(?i)([?&](?:api[_-]?key|token|access[_-]?token|auth|secret|key|password|passwd)=)([^&\s#]+)"
)


def _redactCauseText(text: str) -> str:
    from misaka.utils.redact import redact

    cleaned = _URL_USERINFO_RE.sub(r"\1***@", text)
    cleaned = _URL_SECRET_QUERY_RE.sub(r"\1[REDACTED]", cleaned)
    return redact(cleaned)


def _nextChainedException(error: BaseException) -> BaseException | None:
    if error.__cause__ is not None:
        return error.__cause__
    if not error.__suppress_context__:
        return error.__context__
    return None


def _innermostCauseSummary(error: BaseException) -> str:
    """Summarize the innermost chained exception with secrets redacted, without duplicating an empty outer class name."""
    cause = _nextChainedException(error)
    seen = {id(error)}
    for _ in range(8):
        if cause is None or id(cause) in seen:
            break
        seen.add(id(cause))
        nxt = _nextChainedException(cause)
        if nxt is None or id(nxt) in seen:
            break
        cause = nxt
    if cause is None:
        return ""
    name = type(cause).__name__
    if name == "LocalProtocolError":
        return f"{name}: the request could not be sent"

    detail = " ".join(_redactCauseText(str(cause)).split())
    if len(detail) > _MAX_DIAGNOSTIC_CAUSE_CHARS:
        detail = detail[: _MAX_DIAGNOSTIC_CAUSE_CHARS - 3] + "..."
    if detail:
        return f"{name}: {detail}"
    return "" if name == type(error).__name__ else name


def _nonBlankText(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def recordEmptyProviderFailureDiagnostic(message: Any, error: Any) -> None:
    """Preserve exception class and redacted cause chain in diagnostics when ``errorMessage`` is empty.

    ``isRetryableAssistantError`` reads ``errorMessage``, so leaving ``errorMessage`` untouched
    guarantees that recording diagnostics never alters session-level retry counts.
    """
    if (
        read_field(message, "stopReason") == "aborted"
        or _nonBlankText(read_field(message, "errorMessage"))
        or not isinstance(error, BaseException)
    ):
        return
    appendAssistantMessageDiagnostic(
        message,
        AssistantMessageDiagnostic(
            type="provider_request_failure",
            timestamp=time.time_ns() // 1_000_000,
            error=DiagnosticErrorInfo(
                name=type(error).__name__,
                message=_innermostCauseSummary(error),
            ),
        ),
    )


def displayedRequestError(message: Any, default: str = "Error") -> str:
    """Human-readable failure text for an assistant message, falling back to terminal failure diagnostics."""
    text = _nonBlankText(read_field(message, "errorMessage"))
    if text:
        return text
    diagnostics = read_field(message, "diagnostics")
    if not isinstance(diagnostics, (list, tuple)):
        return default
    for diagnostic in reversed(diagnostics):
        if read_field(diagnostic, "type") != "provider_request_failure":
            continue
        err = read_field(diagnostic, "error")
        name = _nonBlankText(read_field(err, "name"))
        detail = _nonBlankText(read_field(err, "message"))
        if name:
            return f"{name} ({detail})" if detail else name
        if detail:
            return detail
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
    "appendAssistantMessageDiagnostic",
    "createAssistantMessageDiagnostic",
    "displayedRequestError",
    "extractDiagnosticError",
    "formatThrownValue",
    "recordEmptyProviderFailureDiagnostic",
]
