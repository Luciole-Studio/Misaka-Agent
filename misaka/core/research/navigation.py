"""Bounded, versioned research navigation. Only line fingerprints are cached."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import Counter, OrderedDict
from dataclasses import replace

from misaka.core.platform.prompt_guard import untrusted
from misaka.utils.values import read_field

_OVERVIEW = 8192
_DETAIL = 32768
_indexes = OrderedDict()
_lock = threading.Lock()


_HANDOFF = re.compile(
    r'^<<<UNTRUSTED-DATA name="(research-material-map|member-dispositions|review-and-checks)">>>\n'
    r'.*?\n<<<END-UNTRUSTED-DATA>>>', re.MULTILINE | re.DOTALL)


_PAGE_HEADER = re.compile(r"^p(\d+) \[\d+:\d+\] sources\.md#L\d+-L\d+$", re.MULTILINE)
_PRIORITY = re.compile(r"反例|反证|更正|勘误|撤回|作废|erratum|correction|counterevidence|retraction", re.IGNORECASE)
_QUALIFIER = re.compile(
    r"反例|反证|更正|勘误|但是|相反|局限|无法|不能|不足以|"
    r"\b(?:however|but|limitation[s]?|contrary|cannot|correction|exception|caveat|erratum)\b", re.IGNORECASE)


def project_reads(messages):
    """Only project old, recoverable excerpts in this request. Preserve original tool pairs."""
    reads = []
    for index, message in enumerate(messages):
        if (read_field(message, "role") != "toolResult" or read_field(message, "toolName") != "doc_read"
                or read_field(message, "isError")):
            continue
        spans = (read_field(message, "details") or {}).get("study_spans")
        content = read_field(message, "content") or []
        if not spans or len(content) != 1 or read_field(content[0], "type") != "text" or read_field(content[0], "textSignature"):
            continue
        text = read_field(content[0], "text", "")
        if not text.startswith('<<<UNTRUSTED-DATA name="sources.md">>>\n'):
            continue
        labels = list(_PAGE_HEADER.finditer(text))
        if (not isinstance(spans, (list, tuple)) or any(
                not isinstance(s, (list, tuple)) or len(s) != 3 or any(type(n) is not int for n in s)
                for s in spans) or [int(m[1]) for m in labels] != [s[0] for s in spans]):
            continue
        reads.append((index, text, labels, spans))

    projected = messages
    used = 0
    for number, (index, text, labels, spans) in enumerate(reversed(reads)):
        used += len(text)
        if number < 2 or used <= 36000:
            continue
        rows = ["Earlier excerpts. Reopen a page with doc_read(doc_id='sources.md', pages='N', offset=start, repeat=true)."]
        for i, label in enumerate(labels):
            body = text[label.end():labels[i+1].start() if i+1 < len(labels) else len(text)]
            body = body.split("\n<<<END-UNTRUSTED-DATA>>>", 1)[0].removeprefix("\n")
            rows.append(f"{label[0]} start={spans[i][1]} end={spans[i][2]}")
            rows.append(" ".join(body.split())[:140])
            priority = list(_PRIORITY.finditer(body))
            others = [m for m in _QUALIFIER.finditer(body) if not _PRIORITY.search(m[0])]
            positions = priority + others
            limit = max(2, len(priority))
            for match in positions[:limit]:
                rows.append("… " + " ".join(body[max(0, match.start()-38):match.end()+148].split()) + " …")
            if len(positions) > limit:
                offsets = [str(spans[i][1] + max(0, m.start()-38)) for m in positions[limit:]]
                rows.append(f"Other possible qualifications on p{label[1]} at offsets " + ", ".join(offsets))
        replacement = untrusted("sources.md", "\n".join(rows))
        if len(replacement) >= len(text):
            continue
        if projected is messages:
            projected = list(messages)
        message = messages[index]
        block = read_field(message, "content")[0]
        updated = ({**block, "text": replacement} if isinstance(block, dict)
                   else block.model_copy(update={"text": replacement}))
        projected[index] = ({**message, "content": [updated]} if isinstance(message, dict)
                            else message.model_copy(update={"content": [updated]}))
    return projected


def compact_phases(messages):
    """Shorten only later identical sections still present in this request, never the transcript."""
    from misaka.core.research.planner import STANDARD_SYNTHESIS, SYNTHESIS_CONTRACT

    seen = {}
    projected = messages
    for index, message in enumerate(messages):
        if read_field(message, "role") != "custom" or read_field(message, "customType") != "research-phase":
            continue
        run_id = (read_field(message, "details") or {}).get("run_id")
        text = read_field(message, "content")
        if not isinstance(run_id, str) or not run_id or not isinstance(text, str):
            continue
        last = seen.setdefault(run_id, {})
        updated = text
        for template in (STANDARD_SYNTHESIS, SYNTHESIS_CONTRACT):
            if text.startswith(template):
                if last.get("template") == template:
                    updated = ("# Research report\nContinue under the same report instructions as above. "
                               "Use the current round and its evidence below.\n" + text[len(template):])
                last["template"] = template
                break

        def reference(match, last=last):
            name = match[1]
            old = last.get(name)
            last[name] = match[0]
            if old == match[0] and len(old) > 512:
                return (f'<<<UNTRUSTED-DATA name="{name}">>>\n'
                        f'[Unchanged. See preceding {name} block in this run.]\n<<<END-UNTRUSTED-DATA>>>')
            return match[0]

        updated = _HANDOFF.sub(reference, updated)
        if updated != text:
            if projected is messages:
                projected = list(messages)
            projected[index] = ({**message, "content": updated} if isinstance(message, dict)
                                else replace(message, content=updated))
    return projected


def current_phase(messages, run_id):
    """Project complete managed phase boundaries, leaving the original session intact.

    A retry or continuation may refer to the previous request. Only a new,
    self-contained handoff with a run-bound research marker can start a view.
    """
    if not run_id:
        return messages
    phases = []
    for i, msg in enumerate(messages):
        if read_field(msg, "role") != "custom" or read_field(msg, "customType") != "research-phase":
            continue
        if (read_field(msg, "details") or {}).get("run_id") != run_id:
            return messages
        text = read_field(msg, "content")
        if not isinstance(text, str):
            return messages
        if any(f'<<<UNTRUSTED-DATA name="{label}">>>' in text for label in (
            "research-material-map", "member-objections", "review-and-checks"
        )):
            if "[Unchanged. See preceding" in text or "Previous visible record." in text:
                return messages
            phases.append(i)
    if not phases:
        return messages
    cut = phases[-1]
    before = messages[:cut]
    if not any(read_field(m, "customType") == "research-phase" for m in before):
        return messages
    # Keep real user instructions, system updates and non-phase notifications.
    kept = [m for m in before if read_field(m, "role") not in ("assistant", "toolResult")
            and read_field(m, "customType") not in ("research-phase", "research-draft-reminder")]
    return [*kept, *messages[cut:]]


def _digest(text):
    return hashlib.blake2s(text.encode("utf-8"), digest_size=12).hexdigest()


def _changes(version, previous, text):
    rows = text.splitlines(keepends=True)
    hashes = [_digest(row) for row in rows]
    with _lock:
        prior = _indexes.get(previous)
        if len(rows) <= 40000:
            _indexes[version] = tuple(hashes)
            _indexes.move_to_end(version)
            while len(_indexes) > 12:
                _indexes.popitem(last=False)
    if not previous:
        return text, "Snapshot"
    if prior is None:
        return text, "Prior index unavailable. Fresh snapshot"
    remaining = Counter(prior)
    changes = []
    for row, fingerprint in zip(rows, hashes, strict=True):
        if remaining[fingerprint]:
            remaining[fingerprint] -= 1
        else:
            changes.append(row)
    return (
        "".join(changes),
        f"Changed or added lines {len(changes)}, removed or replaced {sum(remaining.values())}",
    )


def page(scope, text, params):
    version = _digest(
        json.dumps(
            [scope, params.node, params.card, params.query, params.detail, text],
            ensure_ascii=False,
        )
    )
    size = _DETAIL if params.detail or params.cursor else _OVERVIEW
    total = len(text.splitlines())
    if version == params.version and not params.cursor:
        return {
            "content": [{"type": "text", "text": f"Workspace unchanged at {version}."}],
            "details": {"version": version, "unchanged": True, "total_lines": total},
        }
    body, status = _changes(version, params.version, text)
    signature = _digest(version + status + (params.version or ""))
    start = 0
    if params.cursor:
        token, _, offset = params.cursor.partition(":")
        if (
            token != signature
            or not offset.isdecimal()
            or not 0 < int(offset) < len(body)
        ):
            raise ValueError(
                "Workspace or filter changed. Clear cursor and version and request a fresh snapshot."
            )
        start = int(offset)
    chunk = (
        body[start : start + size]
        .encode("utf-8")[: size - 480]
        .decode("utf-8", "ignore")
    )
    if start + len(chunk) < len(body) and "\n" in chunk:
        chunk = chunk[: chunk.rfind("\n") + 1]
    end = start + len(chunk)
    cursor = f"{signature}:{end}" if end < len(body) else None
    head = f"{status}. Workspace version {version}. Use version only to poll for changes.\n"
    tail = (
        f"\nPage limit reached. Continue with cursor={cursor}, retaining the filters and original version "
        "argument. Use doc_find or find / grep for a specific item."
        if cursor
        else ""
    )
    details = {
        "truncated": bool(cursor),
        "total_lines": total,
        "version": version,
        "next_cursor": cursor,
        "remaining_chars": len(body) - end,
    }
    return {
        "content": [
            {
                "type": "text",
                "text": head + untrusted("research-workspace", chunk) + tail,
            }
        ],
        "details": details,
    }


def filtered(tree, con, run, params):
    """Keep ancestry for selected nodes. Never resolve a path supplied by the caller."""
    from misaka.core.research import runs

    if not (params.node or params.card or params.query or params.detail):
        return tree
    allowed = set()
    if params.node or params.card:
        tasks = [
            row
            for row in runs.tasks(con, run["id"])
            if (not params.node or row["branch_id"] == params.node)
            and (not params.card or row["id"] == params.card)
        ]
        for task in tasks:
            allowed.update(("task:" + task["id"], "session:card:" + task["id"]))
        if params.node and not params.card:
            allowed.update(("branch:" + params.node, "session:node:" + params.node))
        if params.card and tasks:
            allowed.update(
                "artifact:" + a["id"]
                for a in runs.artifacts(con, run["id"], task_id=params.card)
            )
    query = (params.query or "").casefold()

    def pick(row, parent=False):
        key = row.get("node_id", "")
        selected = parent or key in allowed or not (params.node or params.card)
        matches = not query or any(
            query in str(row.get(k, "")).casefold()
            for k in ("title", "node_id", "path", "source")
        )
        children = [
            found for child in row.get("nodes", ()) if (found := pick(child, selected))
        ]
        if not children and not (selected and matches):
            return None
        return {**row, "nodes": children}

    return pick(tree) or {"title": "No matching workspace entries"}


def expanded(tree):
    """Detailed traversal includes entries which the ordinary overview folds by directory."""

    def walk(row, indent):
        yield indent + " ".join(
            str(row[k])
            for k in ("node_id", "title", "summary", "path", "source")
            if row.get(k)
        )
        for child in row.get("nodes", ()):
            yield from walk(child, indent + "  ")

    return "\n".join(walk(tree, ""))


def visible_session(path):
    """Only consult the active projection. An unreadable or compacted session needs the full material."""
    if not path:
        return ()
    from misaka.core.session_manager import SessionManager

    try:
        return SessionManager.open(path).buildSessionProjection().messages
    except (ValueError, TypeError, OSError, KeyError):
        return ()


def materials(label, rows, messages):
    """Reuse an exact record still visible inside a previous trusted handoff envelope."""
    visible = []
    for message in messages:
        if (
            read_field(message, "role") != "custom"
            or read_field(message, "customType") != "research-phase"
        ):
            continue
        content = read_field(message, "content")
        if isinstance(content, str):
            visible.append(content)
        elif isinstance(content, list):
            visible.extend(
                read_field(part, "text")
                for part in content
                if isinstance(read_field(part, "text"), str)
            )
    data = []
    for row in rows:
        encoded = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
        # Fence every row, even one substituted for a previously visible copy. Matching a digest
        # alone cannot show that the original data remains in the active context.
        block = untrusted(label, encoded)
        if len(block) > 480 and any(block in message for message in visible):
            data.append(
                untrusted(
                    label,
                    json.dumps(
                        {
                            "task_id": row.get("task_id"),
                            "id": row.get("id"),
                            "unchanged": _digest(encoded),
                            "lookup": "Previous visible record. Use misaka_research_view(view='findings',card=task_id).",
                        }
                    ),
                )
            )
        else:
            data.append(block)
    return "\n".join(data) if data else untrusted(label, "[]")
