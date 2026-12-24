"""A4 lightweight adjacent-request prefix attribution (hashes & positions only; never raw prompt text)."""
from __future__ import annotations

import hashlib
import json
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from misaka.ai.utils.transcript import (
    _canonical_json,
    getCurrentSystemPrompt,
    getCurrentTools,
    toToolDeclaration,
)
from misaka.utils.values import read_field

DEFAULT_CACHE_TTL_MS = 5 * 60 * 1000


def _short_hash(payload: Any) -> str:
    raw = json.dumps(_canonical_json(payload), ensure_ascii=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _message_payload(message: Any) -> Any:
    if hasattr(message, "model_dump"):
        data = message.model_dump(exclude_none=True)
    elif isinstance(message, dict):
        data = dict(message)
    else:
        data = {"role": read_field(message, "role"), "content": read_field(message, "content")}
    # Exclude ephemeral timestamps/request IDs that are not sent as prompt content.
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if k not in {"timestamp", "requestId", "usage", "stopReason", "errorMessage"}}
    return data


@dataclass(frozen=True, slots=True)
class RequestFingerprint:
    request_id: str | None
    model_key: str
    system_hash: str
    tools_hash: str
    message_hashes: tuple[str, ...]
    timestamp_ms: int


@dataclass(frozen=True, slots=True)
class PrefixDiff:
    kind: str  # first_request | append_only | model_changed | system_changed | tools_changed | history_mutated | ttl_expired
    first_changed_section: str  # none | model | system | tools | messages
    first_changed_index: int | None
    preserved_prefix_messages: int
    total_messages: int
    previous_request_id: str | None
    idle_ms: int

    def as_counts(self) -> dict[str, int]:
        counts = {
            "preserved_prefix_messages": self.preserved_prefix_messages,
            "total_messages": self.total_messages,
            "idle_ms": self.idle_ms,
        }
        if self.first_changed_index is not None:
            counts["first_changed_index"] = self.first_changed_index
        return counts


def fingerprint_context(
    model_key: str,
    llm_context: Any,
    *,
    request_id: str | None = None,
    timestamp_ms: int | None = None,
) -> RequestFingerprint:
    messages = list(read_field(llm_context, "messages") or ())
    system_text = getCurrentSystemPrompt(messages)
    tools = [toToolDeclaration(t).model_dump(exclude_none=True) for t in getCurrentTools(messages)]
    non_system = [m for m in messages if read_field(m, "role") != "system"]
    return RequestFingerprint(
        request_id=request_id,
        model_key=str(model_key or ""),
        system_hash=_short_hash(system_text),
        tools_hash=_short_hash(tools),
        message_hashes=tuple(_short_hash(_message_payload(m)) for m in non_system),
        timestamp_ms=int(time.time() * 1000) if timestamp_ms is None else int(timestamp_ms),
    )


def compare_fingerprints(
    previous: RequestFingerprint | None,
    current: RequestFingerprint,
    *,
    ttl_ms: int = DEFAULT_CACHE_TTL_MS,
) -> PrefixDiff:
    total = len(current.message_hashes)
    if previous is None:
        return PrefixDiff(
            kind="first_request",
            first_changed_section="none",
            first_changed_index=None,
            preserved_prefix_messages=0,
            total_messages=total,
            previous_request_id=None,
            idle_ms=0,
        )
    idle_ms = max(0, current.timestamp_ms - previous.timestamp_ms)
    if previous.model_key != current.model_key:
        return PrefixDiff(
            kind="model_changed",
            first_changed_section="model",
            first_changed_index=None,
            preserved_prefix_messages=0,
            total_messages=total,
            previous_request_id=previous.request_id,
            idle_ms=idle_ms,
        )
    if previous.system_hash != current.system_hash:
        return PrefixDiff(
            kind="system_changed",
            first_changed_section="system",
            first_changed_index=None,
            preserved_prefix_messages=0,
            total_messages=total,
            previous_request_id=previous.request_id,
            idle_ms=idle_ms,
        )
    if previous.tools_hash != current.tools_hash:
        return PrefixDiff(
            kind="tools_changed",
            first_changed_section="tools",
            first_changed_index=None,
            preserved_prefix_messages=0,
            total_messages=total,
            previous_request_id=previous.request_id,
            idle_ms=idle_ms,
        )
    prev_len = len(previous.message_hashes)
    common = min(prev_len, total)
    first_diff: int | None = None
    for idx in range(common):
        if previous.message_hashes[idx] != current.message_hashes[idx]:
            first_diff = idx
            break
    if first_diff is not None or total < prev_len:
        idx = first_diff if first_diff is not None else total
        return PrefixDiff(
            kind="history_mutated",
            first_changed_section="messages",
            first_changed_index=idx,
            preserved_prefix_messages=idx,
            total_messages=total,
            previous_request_id=previous.request_id,
            idle_ms=idle_ms,
        )
    if idle_ms > ttl_ms:
        return PrefixDiff(
            kind="ttl_expired",
            first_changed_section="none",
            first_changed_index=None,
            preserved_prefix_messages=prev_len,
            total_messages=total,
            previous_request_id=previous.request_id,
            idle_ms=idle_ms,
        )
    return PrefixDiff(
        kind="append_only",
        first_changed_section="none",
        first_changed_index=None,
        preserved_prefix_messages=prev_len,
        total_messages=total,
        previous_request_id=previous.request_id,
        idle_ms=idle_ms,
    )


class PrefixTracker:
    """Bounded per-scope tracker for adjacent-request prefix diffs."""

    def __init__(self, max_scopes: int = 128) -> None:
        self._max_scopes = max_scopes
        self._previous: OrderedDict[str, RequestFingerprint] = OrderedDict()
        self._latest_diff: dict[str, PrefixDiff] = {}

    def observe(
        self,
        scope_key: str,
        model_key: str,
        llm_context: Any,
        *,
        request_id: str | None = None,
        timestamp_ms: int | None = None,
    ) -> PrefixDiff:
        current = fingerprint_context(model_key, llm_context, request_id=request_id, timestamp_ms=timestamp_ms)
        prev = self._previous.get(scope_key)
        diff = compare_fingerprints(prev, current)
        self._previous[scope_key] = current
        self._latest_diff[scope_key] = diff
        self._previous.move_to_end(scope_key)
        while len(self._previous) > self._max_scopes:
            evicted, _ = self._previous.popitem(last=False)
            self._latest_diff.pop(evicted, None)
        return diff

    def latest(self, scope_key: str) -> PrefixDiff | None:
        return self._latest_diff.get(scope_key)


_GLOBAL_TRACKER = PrefixTracker()


def observe_context_prefix(
    scope_key: str,
    model_key: str,
    llm_context: Any,
    *,
    request_id: str | None = None,
) -> PrefixDiff:
    return _GLOBAL_TRACKER.observe(scope_key, model_key, llm_context, request_id=request_id)


def latest_prefix_diff(scope_key: str) -> PrefixDiff | None:
    return _GLOBAL_TRACKER.latest(scope_key)
