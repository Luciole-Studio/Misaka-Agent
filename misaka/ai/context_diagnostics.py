"""Compare materialized Chat Completions parameters inside a diagnostic session.

Fingerprints never leave the session. Only structural positions and counts reach
the existing trace sink. A fresh process starts a fresh comparison baseline.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from misaka.ai.runtime_observation import observe, request_identity, request_purpose


def _content_digest(value):
    if isinstance(value, list):
        if any(not isinstance(b, dict) or b.get("type") != "text" for b in value):
            return None
        value = "".join(b.get("text") or "" for b in value)
    return _digest(value) if isinstance(value, str) and value else None


def _source_types(manager):
    """Classify exact, unique matches to records on this branch. Leave collisions unattributed."""
    if not hasattr(manager, "getEntry"):
        return {}
    types, visited = {}, set()
    leaf = manager.getLeafId()

    def note(content, role):
        key = _content_digest(content)
        if key:
            types[key] = None if key in types else role

    while leaf and leaf not in visited:
        visited.add(leaf)
        entry = manager.getEntry(leaf)
        if not entry:
            break
        if entry.get("type") == "compaction":
            messages = entry.get("contextMessages") or []
            details = entry.get("details") or {}
            scaffolds = {i for stream in details.values() if isinstance(stream, dict)
                         for i in (stream.get("scaffolds") or []) if type(i) is int}
            for i, msg in enumerate(messages):
                if isinstance(msg, dict) and msg.get("role") == "user":
                    note(msg.get("content"), "summary" if i in scaffolds else None)
            break
        if entry.get("type") == "custom_message" and entry.get("customType") == "research-phase":
            note(entry.get("content"), "research_task")
        elif entry.get("type") == "message":
            msg = entry.get("message") or {}
            if isinstance(msg, dict) and msg.get("role") == "user":
                note(msg.get("content"), None)
        leaf = entry.get("parentId")
    return types


def input_composition(params, source_types=None):
    """Approximate serialized text sizes. This never affects a budget or provider usage."""
    from collections import Counter

    def estimate(value):
        data = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        return (len(data.encode("utf-8", errors="replace")) + 3) // 4

    amounts = Counter()
    tools = {}
    for msg in params.get("messages", ()):
        role = msg.get("role", "")
        if role in ("developer", "system"):
            part = "system"
        elif role == "tool":
            tool = msg.get("name") or tools.get(msg.get("tool_call_id"))
            part = "material" if tool in ("read", "doc_read", "doc_find", "doc_page_image",
                                          "misaka_research_view") else "tool_results"
        elif role == "user":
            part = (source_types or {}).get(_content_digest(msg.get("content"))) or "user"
        else:
            part = "recent"
        for call in msg.get("tool_calls") or ():
            tools[call.get("id")] = (call.get("function") or {}).get("name")
        amounts["est_" + part] += estimate(msg)
    amounts["est_tools"] = estimate(params["tools"]) if params.get("tools") else 0
    control = params.get("thinking")
    if isinstance(control, dict) and control.get("type") in ("enabled","disabled"):
        amounts["thinking_control"] = int(control["type"] == "enabled")
    if "reasoning_effort" in params:
        amounts["wire_reasoning_none"] = int(params["reasoning_effort"] == "none")
    return dict(amounts)


def _digest(value, *, canonical=False):
    data = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=canonical, allow_nan=False)
    return hashlib.blake2b(data.encode("ascii"), digest_size=16).digest()


@dataclass(frozen=True, slots=True)
class _Snapshot:
    messages: tuple
    system: tuple
    tools: tuple
    tool_declarations: tuple
    options: bytes

    @classmethod
    def capture(cls, params):
        messages = params.get("messages", [])
        tools = params.get("tools", [])
        if not isinstance(messages, (tuple, list)) or not isinstance(tools, (tuple, list)):
            raise TypeError("unobserved SDK parameter shape")
        digests = tuple(_digest(message) for message in messages)
        system = tuple((i, digests[i]) for i, message in enumerate(messages)
                       if message.get("role") in {"system", "developer"})
        return cls(digests, system, tuple(_digest(tool) for tool in tools),
                   tuple(_digest(tool, canonical=True) for tool in tools),
                   _digest({k: v for k, v in params.items() if k not in {"messages", "tools"}}))


def _common(left, right):
    return next((i for i, pair in enumerate(zip(left, right)) if pair[0] != pair[1]), min(len(left), len(right)))


def _compare(old, new, counts):
    for field in ("messages", "system", "tools"):
        a, b = getattr(old, field), getattr(new, field)
        common = _common(a, b)
        counts[field + "_common"] = common
        if a != b:
            counts[field + "_first_change"] = common
    same_definitions = sorted(old.tool_declarations) == sorted(new.tool_declarations)
    counts["tools_content_changed"] = int(not same_definitions)
    counts["tools_reordered"] = int(same_definitions and old.tool_declarations != new.tool_declarations)
    counts["tools_key_order_only"] = int(old.tool_declarations == new.tool_declarations and old.tools != new.tools)
    counts["options_changed"] = int(old.options != new.options)
    if old == new:
        return "same"
    if (len(new.messages) > len(old.messages) and counts["messages_common"] == len(old.messages)
            and old.tools == new.tools and old.options == new.options):
        return "append"
    return "changed"


class RequestHistory:
    """Keep only the last parameter snapshot of each request purpose."""

    def __init__(self, session_manager):
        self.manager = session_manager
        self._last = {}
        self._generation = 0
        self._objective = None
        self._lock = threading.Lock()

    def branched(self):
        with self._lock:
            self._generation += 1
            self._objective = None

    def objective(self, entry_id):
        with self._lock:
            changed = self._objective is not None and self._objective != entry_id
            self._objective = entry_id
        observe("context_source", entry_id=entry_id, reason="objective_changed" if changed else "objective")

    def _same_branch(self, previous_leaf, leaf):
        seen = set()
        while leaf != previous_leaf:
            if leaf is None or leaf in seen:
                return False
            seen.add(leaf)
            entry = self.manager.getEntry(leaf)
            if entry is None:
                return False
            leaf = entry.get("parentId")
        return True

    def record(self, model, params, cache_scope, before_hook):
        started = time.perf_counter()
        purpose = request_purpose()
        identity = request_identity()
        if not identity:
            return
        with self._lock:
            previous = self._last.pop(purpose, None)
            final = _Snapshot.capture(params)
            route = (model.provider, model.api, model.id, model.baseUrl, params.get("model"), cache_scope,
                     params.get("prompt_cache_key"), params.get("prompt_cache_retention"))
            session_id, leaf = self.manager.getSessionId(), self.manager.getLeafId()
            counts = {"messages": len(final.messages), "system": len(final.system), "tools": len(final.tools)}
            counts.update(input_composition(params, _source_types(self.manager) if purpose == "main" else {}))
            if before_hook is not None:
                counts["payload_hook_changed"] = int(before_hook != final)
            status = "baseline"
            previous_id = None
            if previous is not None:
                old_route, old_session, old_leaf, previous_id, old, generation = previous
                if generation != self._generation or old_session != session_id or not self._same_branch(old_leaf, leaf):
                    status = "branch_changed"
                elif old_route != route:
                    status = "route_changed"
                    counts["model_changed"] = int(old_route[:3] != route[:3] or old_route[4] != route[4])
                else:
                    status = _compare(old, final, counts)
            self._last[purpose] = (route, session_id, leaf, identity, final, self._generation)
        observe("context_sdk_params", status=status, counts=counts, previous_request_id=previous_id,
                duration_ms=round((time.perf_counter() - started) * 1000))

    def gap(self):
        with self._lock:
            self._last.pop(request_purpose(), None)


_active: ContextVar[RequestHistory | None] = ContextVar("misaka_context_comparison", default=None)


@contextmanager
def diagnostic_history(history):
    token = _active.set(history)
    try:
        yield
    finally:
        _active.reset(token)


def observe_objective(entry_id):
    if entry_id and (history := _active.get()) is not None:
        history.objective(entry_id)


def context_event(kind, **metadata):
    if _active.get() is not None:
        observe(kind, **metadata)


def before_payload_hook(params):
    if _active.get() is not None:
        try:
            return _Snapshot.capture(params)
        except Exception:  # noqa: BLE001 - observation must not prevent the hook repairing a payload
            return None
    return None


def observe_sdk_params(model, params, cache_scope, before_hook=None):
    if (history := _active.get()) is not None:
        try:
            history.record(model, params, cache_scope, before_hook)
        except Exception:  # noqa: BLE001 - drop the comparison, preserve the provider call
            history.gap()
            observe("context_sdk_params", status="unavailable")
