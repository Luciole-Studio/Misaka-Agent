"""A shared, bounded decision across the native summary policy and its actual provider attempts."""

from __future__ import annotations

import hashlib
import json
import math
import os
import time
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from inspect import signature

from misaka.utils.values import read_field

from ..vendor.tokens import count_tokens
from . import config_bridge, execution

_SCOPE = ContextVar("lcm_summary_reuse", default=None)


@contextmanager
def reuse_scope(owner, entries=None):
    """The retry memo belongs to the current engine. It never persists provider text on disk."""
    token = _SCOPE.set((owner, entries if entries is not None else OrderedDict()))
    try:
        yield
    finally:
        _SCOPE.reset(token)


@contextmanager
def retry_scope(engine, transcript, route):
    """Only a repeat of the same branch and request permissions may reuse accepted work."""
    scope = _SCOPE.get()
    if scope is None:
        yield
        return
    if not hasattr(engine, "_misaka_summary_memo"):
        engine._misaka_summary_memo = OrderedDict()
    owner = (
        scope[0],
        transcript.session_id,
        transcript.project,
        route,
        tuple(entry.get("id") for entry in transcript.branch),
    )
    with reuse_scope(owner, engine._misaka_summary_memo):
        yield


def current():
    from ..vendor.escalation import _active_decision

    return _active_decision.get()


@dataclass
class Decision:
    deadline: float
    seconds: float
    output_limit: int
    target: int
    thinking: str
    generated: int = 0
    charged: int = 0
    reached: bool = False
    reused: bool = False
    round_limit: int | None = None
    round_end: float = 0
    paid_in_dispatch: bool = False
    cached: tuple[str, int] | None = None
    cut_short: bool = False

    @classmethod
    def create(cls, timeout, target, source):
        seconds = (
            float(timeout)
            if timeout is not None
            else int(os.getenv("LCM_SUMMARY_TIMEOUT_MS", "60000")) / 1000
        )
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("A summary decision requires a positive finite timeout")
        thinking = os.getenv("LCM_SUMMARY_THINKING", "off").strip().lower()
        if thinking not in ("off", "low", "medium", "high"):
            raise ValueError("LCM_SUMMARY_THINKING must be off, low, medium or high")
        # Target is the retained summary text. Shared output also covers model reasoning.
        target_ceiling = int(os.getenv("LCM_SUMMARY_TARGET_TOKENS", "2400"))
        if target_ceiling <= 0:
            raise ValueError("LCM_SUMMARY_TARGET_TOKENS must be positive")
        goal = min(target, max(160, source // 4), target_ceiling)
        # On short excerpts the measured reasoning overhead can exceed the text
        # target, even with explicit off. Allow up to 4x text for the first pass,
        # keeping the 2k target's existing 4k + 2k ceiling for smaller material.
        allowance = max(
            512, min(6000, 6 * goal), (3 if thinking == "off" else 4) * goal
        )
        limit = int(os.getenv("LCM_SUMMARY_OUTPUT_TOKENS", str(allowance)))
        if limit < 0:
            raise ValueError("LCM_SUMMARY_OUTPUT_TOKENS must be nonnegative")
        return cls(time.monotonic() + seconds, seconds, limit, goal, thinking)

    def exhausted(self):
        self.reached = (
            self.reached
            or self.deadline <= time.monotonic()
            or bool(self.output_limit and self.charged >= self.output_limit)
        )
        return self.reached

    def offer(self, requested):
        """Reserve a fraction for a second, shorter summary if the first cannot complete."""
        now = time.monotonic()
        left = self.deadline - now
        first = self.round_end == 0
        self.round_end = (
            min(self.deadline, now + self.seconds * 0.70) if first else self.deadline
        )
        self.round_limit = None
        self.paid_in_dispatch = False
        self.cut_short = False
        if self.output_limit:
            amount = min(self.output_limit - self.charged, max(256, requested * 2))
            self.round_limit = (
                max(1, min(amount, max(1, 2 * self.output_limit // 3)))
                if first
                else max(1, amount)
            )
        return self.round_limit, min(self.round_end - now, left)

    def remaining(self):
        return min(self.deadline, self.round_end) - time.monotonic()

    def remaining_output(self, requested):
        if not self.output_limit:
            return requested
        return min(self.output_limit - self.charged, requested or self.output_limit)

    def charge(self, response, limit):
        usage = read_field(response, "usage")
        tokens = read_field(usage, "completion_tokens", read_field(usage, "output", 0))
        if type(tokens) is int and tokens > 0:
            self.generated += tokens
            self.charged += tokens
        elif limit:
            # An interrupted generation with no receipt may have used its entire allowance.
            # This reservation is local to this decision, never synthesized provider usage.
            self.charged += limit

    def complete(self, response):
        if not self.paid_in_dispatch:
            self.charge(response, self.round_limit)
        self.cut_short = getattr(response.choices[0], "finish_reason", None) == "length"
        return self.remaining() >= 0 and (
            not self.output_limit or self.charged <= self.output_limit
        )

    def counts(self):
        return {
            "generated_tokens": self.generated,
            "output_tokens": self.output_limit,
            "target_tokens": self.target,
            "deadline_ms": round(self.seconds * 1000),
            "limit_hit": int(self.exhausted()),
            "reused": int(self.reused),
        }


def _key(owner, options, policy):
    # Do not retain source, credentials or configuration values as memo keys.
    relevant = {
        k: v for k, v in options.items() if k not in ("spend_guard", "circuit_breaker")
    }
    routing = (
        config_bridge.load_auxiliary_config().get("auxiliary", {}).get("compression")
    )
    identity = (
        owner,
        relevant,
        routing,
        policy.thinking,
        policy.output_limit,
        policy.target,
        policy.seconds,
    )
    raw = json.dumps(identity, ensure_ascii=True, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).digest()


def bounded(policy, budget_var):
    """Wrap the vendor's policy without changing independent expansion-tool calls."""
    bind = signature(policy).bind

    @wraps(policy)
    def run(text, source_tokens, *args, **kwargs):
        scope = _SCOPE.get()
        if scope is None:
            return policy(text, source_tokens, *args, **kwargs)
        execution.check_cancelled()
        args_in = bind(text, source_tokens, *args, **kwargs)
        args_in.apply_defaults()
        options = args_in.arguments
        decision = Decision.create(
            options["timeout"], options["token_budget"], source_tokens
        )
        owner, entries = scope
        key = _key(owner, options, decision)
        cached = entries.get(key)
        token = budget_var.set(decision)
        try:
            if cached is not None and time.monotonic() < cached[0]:
                decision.reused = True
                decision.cached = cached[1]
            options["token_budget"] = decision.target
            result, level = policy(*args_in.args, **args_in.kwargs)
            execution.check_cancelled()
            if (
                not decision.reused
                and level in (1, 2)
                and result.strip()
                and count_tokens(result) < source_tokens
            ):
                entries[key] = (time.monotonic() + 600, (result, level))
                entries.move_to_end(key)
                while len(entries) > 24:
                    entries.popitem(last=False)
            return result, level
        finally:
            budget_var.reset(token)

    return run


_CAP_FIELDS = ("max_tokens", "max_completion_tokens", "max_output_tokens")


def output_cap(payload):
    values = {k: payload[k] for k in _CAP_FIELDS if type(payload.get(k)) is int and payload[k] > 0}
    return (next(iter(values)), min(values.values())) if values else None


def preserve_cap(payload, native, limit):
    """A provider override may lower, but never enlarge or duplicate, the leased output field."""
    configured = output_cap(payload)
    if not (native or configured):
        return
    key, size = native or configured
    if configured:
        size = min(size, configured[1])
    if limit:
        size = min(size, limit)
    for field in _CAP_FIELDS:
        payload.pop(field, None)
    payload[key] = size


def check_payload(payload, model, limit, deepseek, timing):
    """Clamp user extras as well as the provider's own defaults, after compatibility conversion."""
    from . import capacity

    if deepseek:
        # The Chat Completions adapter already encoded the native control. Avoid an
        # incompatible second generic reasoning object from the auxiliary profile.
        payload.pop("reasoning", None)
        state = read_field(payload.get("thinking"), "type")
        timing.wire_thinking = {"enabled": 1, "disabled": 0}.get(state)
        if state == "disabled":
            payload.pop("reasoning_effort", None)
    effort = payload.get("reasoning_effort")
    if effort is not None:
        timing.wire_reasoning_none = int(effort == "none")
    if limit:
        for key in ("max_tokens", "max_completion_tokens", "max_output_tokens"):
            if key in payload:
                value = payload[key]
                payload[key] = (
                    min(value, limit) if type(value) is int and value > 0 else limit
                )
                timing.output_limit = payload[key]
    capacity.validate_request(payload, model, reserve=timing.output_limit or 0)
