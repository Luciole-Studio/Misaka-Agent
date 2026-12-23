"""Every model request a metered session makes, leased against the token cap and recorded.

All of them pass one point, ``misaka.ai.api._meter``: the built-in APIs (``lazyApi``) and the api registry ask it --
the agent's own turns, compaction summaries, the vision bridge, MoA's member calls, LCM's summaries, the cache
warmer. :func:`install` puts :func:`meter` there. A request finds the ledger it is billed to
(``budget.ledger``: the window turn's usage context, else the ``MISAKA_USAGE_*`` environment of a
card, node or sub-agent process); with none it passes through untouched, as a plain chat does.

Billed, it leases its worst case -- the context's upper bound, the output it may write, and the
thinking an adapter asks for beyond that (``thinking_allowance``) -- waits while other requests in
flight fill the cap, stops with ``budget.EXHAUSTED_MESSAGE`` when spending already has, sends with
``maxTokens`` cut to the lease, and records what it used when it ends. Reasoning is left as the
caller asked: the lease pays for it. 2026-10-07 (issue #10 plan, token_cap): a run used to get one
fixed 32,768-token slice for its whole life, smaller than one of its requests, and only the
session's own turns were bounded at all.
"""
from __future__ import annotations

import asyncio
import contextvars
import copy
import logging
import os
import time
from contextlib import contextmanager
from typing import Any

from misaka.agent.request_budget import context_token_upper_bound, usage_tokens
from misaka.ai.api._thinking_allowance import thinking_allowance
from misaka.ai.runtime_observation import observation_metadata, observe
from misaka.ai.types import AssistantMessage, ErrorEvent
from misaka.ai.utils._sdk_error import provider_error_status
from misaka.ai.utils.diagnostics import (
    AssistantMessageDiagnostic,
    appendAssistantMessageDiagnostic,
    guardProviderAttempts,
)
from misaka.ai.utils.event_stream import AssistantMessageEventStream, spawn_stream_task
from misaka.core.platform import budget
from misaka.utils.values import read_field

logger = logging.getLogger(__name__)

MIN_OUTPUT_TOKENS = 1024
FALLBACK_OUTPUT_TOKENS = 32_000
RENEW_SECONDS = 300
WAIT_FIRST, WAIT_MOST = 0.5, 5.0

_last: dict[tuple, tuple[int, int]] = {}
_local: contextvars.ContextVar = contextvars.ContextVar("misaka_local_allowance", default=None)
_warned_uncapped: set[str] = set()


class _Local:
    """A session's own allowance with no board behind it (the skill review's input budget)."""

    def __init__(self, limit: int):
        self.limit, self.used, self.in_flight = int(limit), 0, 0


@contextmanager
def local_allowance(limit: int):
    """Bound the model requests made inside this block to ``limit`` tokens in all."""
    token = _local.set(_Local(limit))
    try:
        yield
    finally:
        _local.reset(token)


def allowance() -> tuple[int, int] | None:
    """``(remaining, cap)`` -- the cap less what the run has spent, as the meter last read and then
    settled it -- for the guards' wind-down hint; None when nothing caps this turn. Leases in flight
    are not taken off: they are worst cases that mostly come back, and counting them (0.18.9) wound
    sessions down with most of the cap unspent. No lookup: the reading is the meter's own."""
    local = _local.get()
    if local is not None:
        return max(0, local.limit - local.used), local.limit
    current = budget.ledger()
    return _last.get((current[0], current[1])) if current else None


def install() -> None:
    from misaka.ai.api import _meter
    _meter.set_request_meter(meter)


def _limited(options: Any, max_tokens: int) -> Any:
    """The caller's options with ``maxTokens`` cut to the lease: a shallow copy, so the provider
    still holds the caller's ``signal`` (0.18.9 copied deep: the copy's signal never fired, and an
    Event a provider had already waited on dragged the running loop into the copy -- "cannot
    pickle '_asyncio.Task' object" on a card's second request)."""
    updates = {"maxTokens": max(1, int(max_tokens))}
    if options is None:
        from misaka.ai.types import SimpleStreamOptions
        return SimpleStreamOptions(**updates)
    if hasattr(options, "model_copy"):
        return options.model_copy(update=updates)
    if isinstance(options, dict):
        return {**options, **updates}
    limited = copy.copy(options)
    for key, value in updates.items():
        setattr(limited, key, value)
    return limited


def _empty_message(model: Any, reason: str, text: str | None, startedAt: int) -> AssistantMessage:
    from misaka.ai.api._common import _empty_usage
    return AssistantMessage(content=[], api=model.api, provider=model.provider, model=model.id,
                            usage=_empty_usage(), stopReason=reason, errorMessage=text, timestamp=startedAt)


def _ended(out: AssistantMessageEventStream, model: Any, reason: str, text: str | None, startedAt: int) -> None:
    """Return a timed error or abort when admission failed before dispatch."""
    message = _empty_message(model, reason, text, startedAt)
    out.push(ErrorEvent(reason=reason, error=message))
    out.end(message)


def _exhausted_text(reading: dict, need: int) -> str:
    left = max(0, int(reading.get("cap", 0)) - int(reading.get("used", 0)))
    return (f"{budget.EXHAUSTED_MESSAGE}: the next request needs up to {need:,} tokens and this run "
            f"has {left:,} of its {int(reading.get('cap', 0)):,} left. It stops here; raise the cap and resume it "
            f"to go on.")


def _observe_admission(event: str, reading: dict, estimate: dict) -> None:
    cap = reading.get("cap")
    used = reading.get("used")
    leased = reading.get("lease") is not None
    granted = reading.get("tokens", 0)
    balance = {}
    if cap or reading.get("local"):
        # The Board returns held after inserting our lease. Report other requests' holds at admission.
        balance = {
            "budget_scope": "local" if reading.get("local") else "board",
            "budget_cap": cap,
            "budget_used": used,
            "budget_remaining": max(0, cap - used),
            "budget_held": reading["held"] - (granted if leased else 0),
        }
    observe(event, status=reading["status"], budget_granted=granted, budget_leased=leased, **estimate, **balance)


async def _lease(current, local, need: int, want: int, signal: Any, on_wait) -> dict:
    path, task_id, generation, cap = current if current else (None, None, None, 0)
    wait = WAIT_FIRST
    waiting = False
    while True:
        if local is not None:
            local_reading = {"used": local.used, "held": local.in_flight, "cap": local.limit, "local": True}
            room = local.limit - local.used - local.in_flight
            if room < need:
                return {"status": "exhausted", **local_reading}
            want = min(want, room)
        if current and cap:
            reading = await asyncio.to_thread(budget.lease_request_path, path, cap, task_id, generation, need, want)
        else:
            reading = {"status": "granted", "lease": None, "tokens": want}
        if reading["status"] != "wait":
            if reading["status"] == "granted" and local is not None:
                local.in_flight += reading["tokens"]
            if current and reading.get("cap"):
                _last[(path, task_id)] = (max(0, reading["cap"] - reading["used"]), reading["cap"])
            if local is not None and not reading.get("cap"):
                return {**reading, **local_reading}
            return reading
        if not waiting:
            on_wait(reading)
            waiting = True
        if read_field(signal, "aborted"):
            return {**reading, "status": "aborted"}
        await asyncio.sleep(wait)
        wait = min(WAIT_MOST, wait * 2)


def request_estimate(model: Any, context: Any, options: Any = None) -> dict[str, int]:
    """Estimate the cost of admitting a request without reserving tokens."""
    bound = context_token_upper_bound(context)
    model_max = int(getattr(model, "maxTokens", 0) or 0) or FALLBACK_OUTPUT_TOKENS
    configured = int(read_field(options, "maxTokens", 0) or 0) if options is not None else 0
    if model.api == "openai-codex-responses":
        # The adapter cannot enforce maxTokens. A short lease cannot make this request smaller.
        output = minimum_output = model_max
    else:
        output = min(configured or model_max, model_max)
        minimum_output = min(MIN_OUTPUT_TOKENS, output)
    extra = thinking_allowance(model, options)
    return {"budget_input_bound": bound, "budget_minimum_output": minimum_output,
            "budget_thinking_allowance": extra, "budget_need": bound + minimum_output + extra,
            "budget_desired": bound + output + extra}


def metered():
    """Whether an outgoing request is subject to a token or study call reservation."""
    return budget.ledger() is not None or _local.get() is not None or bool(os.environ.get("MISAKA_MANAGED_RESEARCH"))


def meter(model: Any, context: Any, options: Any, send) -> AssistantMessageEventStream:
    """The registry's request meter: ``send(options)`` is the provider's own stream call."""
    current = budget.ledger()
    local = _local.get()
    managed = bool(os.environ.get("MISAKA_MANAGED_RESEARCH"))
    if current is None and local is None and not managed:
        return send(options)
    out = AssistantMessageEventStream()
    startedAt = time.time_ns() // 1_000_000

    async def run() -> None:
        estimate = request_estimate(model, context, options)
        bound = estimate["budget_input_bound"]
        extra = estimate["budget_thinking_allowance"]
        need, want = estimate["budget_need"], estimate["budget_desired"]
        if model.api == "openai-codex-responses" and model.api not in _warned_uncapped:
            _warned_uncapped.add(model.api)
            logger.warning("%s takes no output limit: the token cap leases its whole output, "
                           "but cannot cut a reply short", model.api)

        def waiting(reading):
            _observe_admission("budget_wait", reading, estimate)

        try:
            reading = await _lease(current, local, need, want, read_field(options, "signal"), waiting)
        except Exception as error:  # noqa: BLE001 - a ledger that cannot be read sends nothing: fail closed, visibly
            _observe_admission("budget_unavailable", {"status": "unavailable"}, estimate)
            _ended(out, model, "error", f"token ledger unavailable: {type(error).__name__}: {error}", startedAt)
            return
        if reading["status"] == "aborted":
            _observe_admission("budget_aborted", reading, estimate)
            _ended(out, model, "aborted", "Request was aborted", startedAt)
            return
        if reading["status"] == "exhausted":
            _observe_admission("budget_refused", reading, estimate)
            if reading.get("local"):
                _ended(out, model, "error", f"this session's allowance of {reading['cap']:,} tokens is used up", startedAt)
                return
            # Refusing an optional profile refresh must not stop the owning run.
            if current and current[3] and observation_metadata().get("purpose") != "profile_summary":
                await asyncio.to_thread(budget.cap_reached_path, current[0], current[1], current[3])
            _ended(out, model, "error", _exhausted_text(reading, need), startedAt)
            return
        lease, granted = reading.get("lease"), int(reading["tokens"])
        _observe_admission("budget_admitted", reading, estimate)
        streamed, started = 0, False
        message = terminal = None
        cause = None
        study_call = None
        try:
            # Cancellation can race a successful admission in a worker thread.
            # Settle that reservation without starting a request.
            if read_field(read_field(options, "signal"), "aborted"):
                _observe_admission("budget_aborted", {**reading, "status": "aborted"}, estimate)
                _ended(out, model, "aborted", "Request was aborted", startedAt)
                return
            limited = _limited(options, granted - bound - extra)
            if managed:
                from misaka.core import generation
                from misaka.core.research.scope import StudyCall
                study_call = StudyCall(model, current, context=context)
                generation.bind_native(limited, model, extra, study_call.reject_payload)
                await asyncio.to_thread(study_call.reserve)
                if read_field(read_field(options, "signal"), "aborted"):
                    await asyncio.shield(asyncio.to_thread(study_call.release_unsent))
                    _ended(out, model, "aborted", "Request was aborted", startedAt)
                    return
                # Provider stream tasks inherit this guard, including internal retries.
                with guardProviderAttempts(study_call.before_attempt):
                    inner = send(limited)
            else:
                inner = send(limited)
            try:
                renewed = time.monotonic()
                async for event in inner:
                    started = started or read_field(event, "type") == "start"
                    delta = read_field(event, "delta")
                    if isinstance(delta, str):
                        streamed += len(delta)
                    if lease and time.monotonic() - renewed > RENEW_SECONDS:
                        renewed = time.monotonic()
                        await asyncio.to_thread(budget.renew_request_path, current[0], lease)
                    if read_field(event, "type") in ("done", "error"):
                        terminal = event
                        cause = getattr(inner, "error_cause", None)
                        continue
                    out.push(event)
                message = await inner.result()
            finally:
                # A terminal event resolves result() before transport cleanup. Keep
                # the lease until the producer exits, even after a failed result.
                join = getattr(inner, "settled", None)
                if join is not None:
                    try:
                        await join()
                    except asyncio.CancelledError:
                        if asyncio.current_task().cancelling():
                            raise
                    except Exception:
                        logger.warning("provider stream cleanup failed", exc_info=True)
        except Exception as error:  # noqa: BLE001 - a provider that raised instead of reporting still ends the stream
            # Direct exceptions and streamed errors must carry the same retry
            # decision before either terminal event can reach the consumer.
            cause = error
            message = _empty_message(model, "error", f"{type(error).__name__}: {error}", startedAt)
            terminal = ErrorEvent(reason="error", error=message)
        finally:
            unconfirmed = False
            if study_call is not None:
                if study_call.rejected_before_send:
                    await asyncio.shield(asyncio.to_thread(study_call.release_unsent))
                    observe("budget_refused", status="refused", reason="payload_rejected")
                    if message is not None:
                        message.retryStop = "provider_terminal"
                receipt = generation.classify(message, tools=True)
                confirmed = receipt.confirmed_call
                conflict = receipt.usage_status == "conflicting"
                if conflict:
                    # Keep the text on the failed turn. No tool execution or provider retry may follow.
                    from misaka.ai.api._common import _empty_usage
                    message.usage = _empty_usage()
                    message.stopReason = "error"
                    message.errorMessage = "Conflicting provider usage. Reconcile this call before resuming."
                    terminal = ErrorEvent(reason="error", error=message)
                unconfirmed = (study_call.number is not None and not confirmed
                               and (conflict or provider_error_status(cause) is None))
                if unconfirmed and message is not None:
                    message.retryStop = "unconfirmed_delivery"
                    appendAssistantMessageDiagnostic(message, AssistantMessageDiagnostic(
                        type="managed_request_unconfirmed", timestamp=time.time_ns() // 1_000_000,
                        details={"number": study_call.number, "usage_status": receipt.usage_status}))
                try:
                    await asyncio.shield(asyncio.to_thread(study_call.finish, confirmed))
                except Exception:
                    logger.warning("Managed study call receipt unavailable. Reservation retained.", exc_info=True)
            used = usage_tokens(read_field(message, "usage", {}) or {}) if message is not None else 0
            if study_call is not None and study_call.rejected_before_send:
                used = 0
            elif unconfirmed and used <= 0:
                # Charge the lease conservatively. The provider-confirmed usage
                # remains missing, and the trace names the estimated hold.
                used = granted
                observe("budget_unconfirmed", status="unknown", budget_held=granted)
            elif used <= 0 and started:
                used = bound + streamed
            if local is not None:
                local.in_flight -= granted
                local.used += used
            key = (current[0], current[1]) if current else None
            if key in _last:
                _last[key] = (max(0, _last[key][0] - used), _last[key][1])
            if current:
                try:
                    await asyncio.shield(asyncio.to_thread(
                        budget.settle_request_path, current[0], lease, current[1], current[2], used))
                except Exception:
                    logger.warning("token ledger: a request's usage (%s tokens) was not recorded", used, exc_info=True)
        if terminal is not None:
            out.push(terminal, cause=cause)
        out.end(message)

    spawn_stream_task(run(), stream=out)
    return out


__all__ = ["allowance", "install", "local_allowance", "meter"]
