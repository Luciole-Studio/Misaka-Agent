"""A reversible request view over the existing session archive."""
from __future__ import annotations

import sqlite3

from misaka.utils.values import read_field

_EXPAND_TOOL = "lcm_expand"
_SCOPED_TOOL = "misaka_research_recall"
_SCOPED_TOOL_NAMES = frozenset({"read", "doc_read"})
_RECALL_CHUNK_CHARS = 4096


def _text(message):
    if (read_field(message, "role") != "toolResult" or read_field(message, "isError")
            or str(read_field(message, "toolName", "")).startswith("lcm_")):
        return None
    blocks = read_field(message, "content")
    if not isinstance(blocks, list) or len(blocks) != 1 or read_field(blocks[0], "type") != "text":
        return None
    text = read_field(blocks[0], "text")
    return text if isinstance(text, str) and len(text) >= 4096 and len(text.encode("utf-8", "replace")) >= 16384 else None


def collect(engine, messages, tools, *, scoped=False):
    """Use only byte-identical records already readable through the current tool set."""
    from ..vendor.message_content import normalize_content_value
    from . import ingest

    tool_names = {read_field(tool, "name") for tool in tools or ()}
    if (_SCOPED_TOOL if scoped else _EXPAND_TOOL) not in tool_names:
        return {}
    end = len(messages) - max(2, engine._config.fresh_tail_count)
    pages = {}
    for index in range(end):
        message = messages[index]
        if scoped and read_field(message, "toolName") not in _SCOPED_TOOL_NAMES:
            continue
        text = _text(message)
        call = read_field(message, "toolCallId")
        if not call or not text:
            continue
        try:
            stored = normalize_content_value(ingest.to_upstream(message)["content"])
            match = engine._store._conn.execute(
                "SELECT store_id FROM messages WHERE session_id=? AND role='tool' "
                "AND tool_call_id=? AND content IN (?,?) AND pinned=0 ORDER BY store_id LIMIT 1",
                (engine.current_session_id, call, text, stored),
            ).fetchone()
        except (sqlite3.Error, UnicodeError):
            return {}
        if match:
            pages[index] = (call, text, match[0])
    return pages


def project(messages, pages, *, record=False, managed=None):
    """Never put a local archive handle in a checkpoint, a fork or the editable transcript."""
    result = list(messages)
    count = 0
    recall_tool = _SCOPED_TOOL if managed is not None else _EXPAND_TOOL
    for index, (call, text, key) in pages.items():
        if index >= len(messages):
            continue
        msg = messages[index]
        if recall_tool == _SCOPED_TOOL and read_field(msg, "toolName") not in _SCOPED_TOOL_NAMES:
            continue
        if read_field(msg, "toolCallId") != call or _text(msg) != text:
            continue
        count += 1
        if managed is not None:
            managed[key] = (call, text)
        hint = (f"[Archived tool result, {len(text)} characters. "
                f"Retrieve with {recall_tool}(store_id={key}, content_offset=0).]")
        if isinstance(msg, dict):
            result[index] = {**msg, "content": [{"type":"text", "text":hint}]}
        else:
            from misaka.ai.types import TextContent
            result[index] = msg.model_copy(update={"content":[TextContent(type="text", text=hint)]})
    if record and count:
        from misaka.ai.context_diagnostics import context_event
        context_event("context_cleaning", reason="archived_tool_results", counts={"pages":count})
    return result


def recall(managed, store_id, content_offset=0) -> str:
    """Return a bounded slice of a projected tool result with an explicit next offset."""
    if type(store_id) is not int or type(content_offset) is not int:
        raise TypeError("store_id and content_offset must be integers")
    key, offset = store_id, content_offset
    if offset < 0:
        raise ValueError("content_offset must be non-negative")
    if managed is None or key not in managed:
        raise ValueError(f"Unknown store_id: {key}")
    _, text = managed[key]
    total = len(text)
    if offset > total:
        raise ValueError(f"content_offset {offset} exceeds length {total}")
    end = min(offset + _RECALL_CHUNK_CHARS, total)
    chunk = text[offset:end]
    if end < total:
        header = f"[store_id={key}, chars {offset}-{end} of {total}, next_offset={end}]"
    else:
        header = f"[store_id={key}, chars {offset}-{end} of {total}, end]"
    return f"{header}\n{chunk}"


def cooling(branch, tokens, cap):
    """Only defer discretionary summaries. The final provider capacity guard stays active."""
    if not cap or tokens >= cap * 0.9:
        return False
    turns = 0
    for entry in reversed(branch):
        if entry["type"] == "compaction":
            details = entry.get("details") or {}
            return bool(details.get("lcm")) and details.get("contextChange") != "replay_updated"
        if entry["type"] == "message" and read_field(entry.get("message"), "role") == "assistant":
            turns += 1
            if turns >= 8:
                break
    return False
