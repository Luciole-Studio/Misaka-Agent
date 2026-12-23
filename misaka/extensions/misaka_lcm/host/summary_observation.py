"""Host observations for LCM model attempts and the summary policy's final choice."""

from __future__ import annotations

import asyncio
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps

from misaka.ai.runtime_observation import (
    has_observation_sink,
    observation_context,
    observation_metadata,
    observe,
    request_identity,
)
from misaka.ai.utils._sdk_error import provider_error_status
from misaka.ai.utils.diagnostics import ProviderCallbackError
from misaka.ai.utils.event_stream import capture_stream_timing

from . import capacity, summary_budget


@dataclass
class Attempts:
    count: int = 0
    initial_model: tuple[str, str] | None = None


_summary_attempts: ContextVar[Attempts | None] = ContextVar("lcm_summary_attempts", default=None)


def current_attempts() -> Attempts:
    return _summary_attempts.get() or Attempts()


@dataclass
class Timing:
    total: asyncio.Timeout | None = None
    idle: asyncio.Timeout | None = None
    status: str = "completed"
    wire_thinking: int | None = None
    wire_reasoning_none: int | None = None
    output_limit: int | None = None
    partial_response: object | None = None
    partial_content: bool = False


def _ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))


@contextmanager
def model_attempt(attempts, task, selected, configured, total, idle, *, fallback, session_id):
    """Let the request meter assign a fresh ID even during a main request's preflight."""
    timing = Timing()
    parent = request_identity()
    purpose = "lcm_summary" if task == "compression" else "lcm_auxiliary"
    with observation_context(request_id=None, parent_request_id=parent, purpose=purpose,
                             auxiliary=True, session_id=observation_metadata().get("session_id") or session_id):
        if not has_observation_sink():
            yield timing
            return
        started = time.monotonic()
        route = (selected.provider, selected.id)
        attempts.count += 1
        attempts.initial_model = attempts.initial_model or route
        counts = {"attempt": attempts.count, "fallback": int(fallback or route != attempts.initial_model),
                  "configured_timeout_ms": _ms(configured), "total_timeout_ms": _ms(total)}
        if idle is not None:
            counts["idle_timeout_ms"] = _ms(idle)
        try:
            with capture_stream_timing() as stream:
                yield timing
        except TimeoutError:
            if timing.total is not None and timing.total.expired():
                timing.status = "total_timeout"
            elif timing.idle is not None and timing.idle.expired():
                timing.status = "idle_timeout"
            else:
                timing.status = "provider_timeout"
            raise
        except asyncio.CancelledError:
            decision = summary_budget.current()
            if timing.status != "aborted":
                timing.status = "total_timeout" if decision and decision.remaining() <= 0 else "cancelled"
            raise
        except ProviderCallbackError as error:
            timing.status = "capacity_refused" if isinstance(error.cause, capacity.CapacityError) else "local_callback"
            raise
        except Exception as error:
            status = provider_error_status(error)
            if type(status) is int:
                counts["http_status"] = status
            timing.status = "provider_error"
            raise
        finally:
            if timing.wire_thinking is not None:
                counts["wire_thinking"] = timing.wire_thinking
            if timing.wire_reasoning_none is not None:
                counts["wire_reasoning_none"] = timing.wire_reasoning_none
            if timing.output_limit is not None:
                counts["output_tokens"] = timing.output_limit
            if stream.first_content_at is not None:
                counts["first_content_ms"] = _ms(stream.first_content_at - started)
            if stream.first_text_at is not None:
                counts["first_text_ms"] = _ms(stream.first_text_at - started)
            observe("context_lcm_attempt", request_id=stream.request_id,
                    provider=selected.provider, model=selected.id, status=timing.status,
                    duration_ms=_ms(time.monotonic() - started), counts=counts)


def summary_result(summarize, local_failure):
    """Count retries across both policy levels. A skipped model can still yield a level-3 summary."""
    @wraps(summarize)
    def measured(text, source_tokens, *args, **kwargs):
        decision = summary_budget.current()
        if decision and decision.cached is not None:
            observe("context_lcm_result", purpose="lcm_summary", status="reused_summary", duration_ms=0,
                    counts={"attempts": 0, "level": decision.cached[1], "source_tokens": source_tokens,
                            **decision.counts()})
            return decision.cached
        if not has_observation_sink():
            return summarize(text, source_tokens, *args, **kwargs)
        started = time.monotonic()
        attempts = Attempts()
        token = _summary_attempts.set(attempts)
        status = "error"
        counts = {"source_tokens": source_tokens}
        try:
            result, level = summarize(text, source_tokens, *args, **kwargs)
            counts["level"] = level
            status = {1: "model_summary", 2: "aggressive_summary", 3: "deterministic_truncation"}.get(level, "unknown")
            return result, level
        except local_failure:
            status = "local_callback"
            raise
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            _summary_attempts.reset(token)
            counts["attempts"] = attempts.count
            if decision is not None:
                counts.update(decision.counts())
            observe("context_lcm_result", purpose="lcm_summary", status=status,
                    duration_ms=_ms(time.monotonic() - started), counts=counts)

    return measured
