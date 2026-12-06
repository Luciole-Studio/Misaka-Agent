"""Translated from pi's ``packages/ai/src/utils/diagnostics.ts`` (v1.1.0).

MISAKA fork: the two interfaces are pydantic models; an error's name falls back to its class name and it has a stack
only when it carries a ``stack`` string; ``appendAssistantMessageDiagnostic`` also takes a dict-shaped message (durable
and LCM records).
"""

from __future__ import annotations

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


def _nonBlankText(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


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


def isLocalProviderCallbackFailure(message: Any) -> bool:
    """Read the failure source even after the session's retry fields have been discarded."""
    diagnostics = read_field(message, "diagnostics")
    return isinstance(diagnostics, (list, tuple)) and any(
        read_field(diagnostic, "type") == "provider_request_failure"
        and read_field(read_field(diagnostic, "details"), "origin") == "local_callback"
        for diagnostic in diagnostics
    )


def _appendProviderRequestFailureDiagnostic(
    message: Any, error: BaseException, details: dict[str, str] | None = None,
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
    "appendAssistantMessageDiagnostic",
    "createAssistantMessageDiagnostic",
    "displayedRequestError",
    "extractDiagnosticError",
    "formatThrownValue",
    "isLocalProviderCallbackFailure",
    "recordEmptyProviderFailureDiagnostic",
    "recordProviderCallbackFailureDiagnostic",
]
