"""Identify generated LCM rows by checkpoint provenance, independently of the wire role."""
from __future__ import annotations

from misaka.ai.context_diagnostics import context_event
from misaka.core.platform.prompt_guard import untrusted
from misaka.utils.values import read_field

from ..vendor.reconcile import _PRESERVED_OBJECTIVE_CONTEXT_PREFIX
from . import ingest

_SEPARATOR = "\n\n---\n\n"
_OBJECTIVE = _PRESERVED_OBJECTIVE_CONTEXT_PREFIX + "\n"


def _matches_frame(text: str, frame: str) -> bool:
    if text == frame:
        return True
    # A fork keeps its parent's rendered frame, including the original fence label.
    first, _, _ = text.partition("\n")
    if not first.startswith('<<<UNTRUSTED-DATA name="lcm:compaction:') or not first.endswith('">>>'):
        return False
    label = first.split('"', 2)[1]
    return text == untrusted(label, frame)


def _unknown():
    context_event("context_cleaning", reason="unverified_summary")


def projection(checkpoint):
    """Return scaffold positions and exact, non-mutating repairs for the active view.

    Only the complete, independently recorded node frames can prove that the old
    objective is actually a second copy. A true objective preceding the same nodes
    is left intact, as are incomplete or conflicting legacy records.
    """
    messages = checkpoint.get("contextMessages") or []
    lcm = (checkpoint.get("details") or {}).get("lcm") or {}
    marks = checkpoint.get("contextSummaries")
    stored = lcm.get("scaffolds")
    declared = [seq for seq in (marks, stored) if seq is not None]
    if any(not isinstance(seq, list) or any(type(i) is not int or not 0 <= i < len(messages)
                                            for i in seq) for seq in declared):
        _unknown()
        return set(), {}
    named = set(marks or stored or ())
    if marks is not None and stored is not None and set(marks) != set(stored):
        _unknown()
        return named | set(stored), {}
    nodes = lcm.get("nodes") or []
    if not nodes or not messages:
        return named, {}
    if not all(isinstance(n, dict) and type(n.get("depth", 0)) is int
               and isinstance(n.get("frame"), str) and n["frame"] for n in nodes):
        if not named:
            _unknown()
        return named, {}
    frame = _SEPARATOR.join(n["frame"] for n in sorted(nodes, key=lambda n: -n.get("depth", 0)))
    # Older replays may lack both position arrays. Only a unique intact leading
    # summary is eligible there. Never infer provenance in arbitrary user turns.
    # A complete frame may also occur in quoted material. Without a position,
    # a second copy prevents an unambiguous repair.
    if not named and (declared or any(
        read_field(row, "role") == "user" and isinstance(text := read_field(row, "content"), str)
        and (_matches_frame(text, frame) or text.endswith(_SEPARATOR + frame))
        for row in messages[1:]
    )):
        _unknown()
        return set(), {}
    candidates = sorted(named) or [0]
    for i in candidates:
        message = messages[i]
        text = read_field(message, "content")
        if read_field(message, "role") != "user" or not isinstance(text, str):
            continue
        if _matches_frame(text, frame):
            return named | {i}, {}
        suffix = _SEPARATOR + frame
        if text.startswith(_OBJECTIVE) and text.endswith(suffix):
            original = text[len(_OBJECTIVE):-len(suffix)]
            if _matches_frame(original, frame):
                return named | {i}, {i: original}
    if not named:
        _unknown()
    return named, {}


def map_positions(checkpoint, replay, positions):
    """Map native checkpoint offsets across non-memory rows and omitted failed attempts."""
    named, repairs = projection(checkpoint)
    active = {source: i for i, source in enumerate(positions)}
    mapped = {}
    offset = 0
    for index, msg in enumerate(checkpoint.get("contextMessages") or ()):
        if not ingest.is_memory(msg):
            continue
        if offset in active:
            mapped[index] = active[offset]
        offset += 1
    scaffolds = set()
    corrections = {}
    for index in named:
        if index not in mapped:
            continue
        target = mapped[index]
        saved = checkpoint["contextMessages"][index]
        live = replay.originals[target]
        if (read_field(saved, "role") != read_field(live, "role")
                or (read_field(saved, "role") == "user" and
                    read_field(saved, "content") != read_field(live, "content"))):
            # Never assign a scaffold identity or its native flags to an unrelated live edit.
            mapped.pop(index)
            _unknown()
            continue
        scaffolds.add(target)
        if index in repairs:
            corrections[target] = repairs[index]
    return mapped, scaffolds, corrections
