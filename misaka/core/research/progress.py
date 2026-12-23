"""Detect repeated observations at research card turn boundaries."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

from misaka.utils.values import read_field

_THRESHOLDS = {6: "hint", 12: "change", 20: "pause"}
_READ_FOOTER = re.compile(
    r"\n\n\[(?:\d+ more lines in file|Showing lines \d+-\d+ of \d+(?: \([^\n]+ limit\))?)"
    r"\. Use offset=\d+ to continue\.\]\Z"
)
_EVIDENCE = frozenset(
    {
        "doc_find",
        "doc_read",
        "doc_page_image",
        "doc_list",
        "doc_outline",
        "doc_verify",
        "read",
        "web_search",
        "web_fetch",
        "web_extract",
        "grep",
        "find",
        "bash",
    }
)
_RECORDS = frozenset(
    {
        "misaka_research_report",
        "misaka_card_note",
        "misaka_card_complete",
        "edit",
        "write",
        "office",
        "doc_add",
        "download_file",
        "SendMessage",
        "misaka_research_erratum",
    }
)


def _fingerprint(name, value):
    return hashlib.blake2s(
        (name + "\0" + value).encode("utf-8", errors="replace"), digest_size=16
    ).digest()


def _read_identity(arguments, details):
    """Two locations or editions can contain verbatim copies of the same table."""
    fields = ("doc_id", "path", "node", "pages", "ranges", "cell_range", "version", "sha256")
    identity = [arguments.get(k) for k in fields]
    identity.extend(read_field(details, k) for k in ("version", "sha256"))
    return _fingerprint("source", json.dumps(identity, default=str)).hex()


def _read_body(name, text):
    # A change in the tool's continuation hint is not a change in the file.
    return _READ_FOOTER.sub("", text) if name == "read" else text


def _inspection(name, arguments):
    return (name == "misaka_research_report" and isinstance(arguments, dict)
            and not arguments.get("markdown") and arguments.get("edits") is None)


@dataclass
class Progress:
    stalled: int = 0
    seen: set = field(default_factory=set)
    last: object = None
    earned: bool = False
    observed: bool = False
    last_error: bytes | None = None
    repeated_error: bool = False
    lines: set = field(default_factory=set, repr=False)
    pending_lines: set = field(default_factory=set, repr=False)
    last_overlap: int = 0
    last_lines: int = 0
    overlap_run: int = 0
    requests: dict = field(default_factory=dict, repr=False)

    def _remember_lines(self, body):
        # A new offset or a different shell pipeline can return the same material.
        # Line overlap is an advisory signal only. Keep neither the text nor command.
        for raw in body.splitlines():
            line = " ".join(raw.split())
            if len(line) < 20:
                continue
            self.pending_lines.add(_fingerprint("line", line))
            if len(self.pending_lines) >= 4096:
                break

    def _overlap(self):
        self.last_lines = len(self.pending_lines)
        self.last_overlap = len(self.pending_lines & self.lines)
        if len(self.lines) + self.last_lines > 32768:
            self.lines.clear()
        self.lines.update(self.pending_lines)
        self.pending_lines.clear()
        if self.last_lines >= 24 and self.last_overlap * 10 >= self.last_lines * 9:
            self.overlap_run += 1
        elif self.last_lines or self.earned:
            self.overlap_run = 0
        return self.overlap_run == 3 and self.last_lines >= 24

    def receipt(self, name, arguments, text, failed, *, details=None):
        self.observed = True
        if failed:
            error = _fingerprint(name, text)
            if error == self.last_error:
                self.repeated_error = True
            self.last_error = error
            return
        self.last_error = None
        if name in _RECORDS:
            value = json.dumps(
                arguments, ensure_ascii=False, sort_keys=True, default=str
            )
            if _inspection(name, arguments):
                value += _read_identity(arguments, details) + text
        elif name in _EVIDENCE:
            text = _read_body(name, text)
            if name in {"read", "bash", "doc_read", "grep"}:
                self._remember_lines(text)
            value = text.strip()
            if name in {"read", "doc_read", "doc_outline", "grep"} and isinstance(arguments, dict):
                # Keep page, node and cell locators. Ignore pagination only on a
                # substantial block; two identical short cells may be different facts.
                if name in {"read", "doc_read"} and len(set(text.splitlines())) >= 24:
                    arguments = {k: v for k, v in arguments.items() if k not in {"offset", "limit"}}
                value = _read_identity(arguments, details) + value
            if name in {
                "doc_page_image",
                "doc_find",
                "doc_read",
                "doc_verify",
                "doc_outline",
                "read",
            }:
                value = json.dumps(arguments, sort_keys=True, default=str) + value
        elif name in {
            "misaka_my_card",
            "misaka_board",
            "misaka_research_view",
            "misaka_todo",
            "misaka_todo_list",
            "ls",
        }:
            value = text.strip()
            if name == "misaka_research_view" and isinstance(arguments, dict):
                value += _read_identity(arguments, details) + str(arguments.get("finding_id") or "")
        else:
            # An unrecognised tool can produce new evidence. Don't stop it on a timer.
            self.earned = True
            return
        token = _fingerprint(name, value)
        if value and token not in self.seen:
            self.seen.add(token)
            self.earned = True

    def next_round(self, key):
        if not self.observed or self.last == key:
            self.observed = self.earned = False
            self.pending_lines.clear()
            return None
        overlap = self._overlap()
        self.last = key
        self.stalled = 0 if self.earned else self.stalled + 1
        self.observed = self.earned = False
        repeated, self.repeated_error = self.repeated_error, False
        action = _THRESHOLDS.get(self.stalled, "repeat_error" if repeated else None)
        return action or ("overlap" if overlap and not self.stalled else None)

    def record(self, turn):
        request = read_field(turn.message, "requestId")
        if request and request in self.requests:
            return None
        if request and turn.toolResults:
            # A late duplicate callback must not count as another turn.
            if len(self.requests) >= 4096:
                self.requests.pop(next(iter(self.requests)))
            self.requests[request] = None
        args = {
            read_field(b, "id"): read_field(b, "arguments")
            for b in read_field(turn.message, "content", []) or []
            if read_field(b, "type") == "toolCall"
        }
        for msg in turn.toolResults:
            name = read_field(msg, "toolName", "")
            body = "".join(
                str(read_field(b, "text", ""))
                for b in read_field(msg, "content", []) or []
            )
            for item in read_field(msg, "content", []) or []:
                if read_field(item, "type") == "image":
                    body += _fingerprint(
                        "image", str(read_field(item, "data", ""))
                    ).hex()
            self.receipt(
                name,
                args.get(read_field(msg, "toolCallId")) or {},
                body,
                bool(read_field(msg, "isError")),
                details=read_field(msg, "details"),
            )
        return self.next_round(request or id(turn.message))


class DraftStalled(RuntimeError):
    """The driver should keep saved sections and return a resumable partial report."""


class DraftReads:
    """Track one draft only. High overlap advises. A stop requires evidence of no progress."""

    def __init__(self, manager=None):
        self.manager = manager
        self.leaf = manager.getLeafId() if hasattr(manager, "getLeafId") else None
        self.reset()

    def reset(self):
        self.progress = Progress()
        self.repeated_reads = 0
        self.replayed = 0
        self.recoveries = 0
        self.pressure_hint = 0
        self.lines = set()
        self.documents = set()

    def _advance(self):
        # Use published checkpoints, independent of diagnostics. Never traverse an earlier turn.
        if self.leaf is None:
            return
        previous = self.leaf
        current = self.leaf = self.manager.getLeafId()
        for _ in range(128):
            if current == previous:
                return
            entry = self.manager.getEntry(current) if current else None
            if not entry:
                break
            kind = entry.get("type")
            if kind == "compaction" and (entry.get("details") or {}).get("contextChange") == "overflow_recovery":
                self.recoveries += 1
            if ((entry.get("message") or {}).get("role") == "user"
                    or (kind == "custom_message" and entry.get("customType") != "research-draft-reminder")):
                break
            current = entry.get("parentId")
        self.reset()

    def observe(self, turn):
        if not turn.toolResults or turn.toolBatchTerminated:
            return None
        if read_field(turn.message, "requestId") in self.progress.requests:
            return None
        self._advance()
        lines = set()
        novel_source = False
        batch = [b for b in read_field(turn.message, "content", []) if read_field(b, "type") == "toolCall"]
        calls = {read_field(b, "id"): b for b in batch}
        if None in calls or len(calls) != len(batch) or len(batch) != len(turn.toolResults):
            self.reset()
            return None
        for result in turn.toolResults:
            name = read_field(result, "toolName")
            call = calls.pop(read_field(result, "toolCallId"), None)
            if not call or name != read_field(call, "name"):
                self.reset()
                return None
            args = read_field(call, "arguments") or {}
            if _inspection(name, args) or (name == "misaka_research_report" and read_field(result, "isError")):
                # Inspecting the tail or a specific saved section does not append a version.
                continue
            if name not in {"grep", "ls", "read", "doc_read", "bash", "doc_outline",
                            "doc_find", "doc_verify", "misaka_research_view"}:
                self.reset()
                return None
            doc = ""
            if name != "bash" and isinstance(args, dict) and not read_field(result, "isError"):
                source = args.get("doc_id") or args.get("path") or args.get("finding_id")
                if source:
                    doc = _read_identity(args, read_field(result, "details"))
                    if args.get("finding_id"):
                        doc += str(args["finding_id"])
                    if doc not in self.documents:
                        novel_source = True
                        self.documents.add(doc)
            for part in read_field(result, "content", []) or []:
                if read_field(part, "type") != "text":
                    self.reset()
                    return None
                # Short cells and minus signs matter. Preserve spacing between fields.
                for raw in _read_body(name, read_field(part, "text") or "").splitlines():
                    if raw.strip():
                        # A column of file sizes may gain padding when other paths join a listing.
                        if re.fullmatch(r"\s+\d+\s+(?:nodes|final)/.+[.]md\s*", raw):
                            raw = raw.lstrip()
                        lines.add(_fingerprint("row" + doc, raw.rstrip()))
                    if len(lines) > 4096:
                        self.reset()
                        return None
        progress = self.progress
        previous = progress.last
        step = progress.record(turn)
        if previous == progress.last:
            return None
        if novel_source:
            progress.stalled = 0
            self.repeated_reads = 0
        if novel_source or not lines.issubset(self.lines):
            self.replayed = self.recoveries = 0
            self.pressure_hint = 0
        elif len(lines) >= 24:
            self.replayed += 1
        if len(self.lines) + len(lines) > 32768 or len(self.documents) > 2048:
            self.reset()
            return None
        self.lines.update(lines)
        if novel_source:
            return None
        if step == "pause" or (self.replayed >= 20 and self.recoveries >= 2):
            return "pause"
        # Only an observed chain of overflow checkpoints can accelerate a pause.
        # A narrow recheck or even one new signed cell must not trigger it.
        if self.manager is not None and len(lines) >= 24 and self.replayed >= 3 and self.recoveries >= 2:
            if not self.pressure_hint:
                self.pressure_hint = self.replayed
                return "save"
            if self.replayed >= self.pressure_hint + 3 and self.recoveries >= 3:
                return "pause"
            return None
        if progress.last_lines >= 24:
            if progress.last_overlap * 10 < progress.last_lines * 9:
                self.repeated_reads = 0
            else:
                self.repeated_reads += 1
                if self.repeated_reads % 12 == 0:
                    return "change"
                if self.repeated_reads == 6:
                    return "save"
        return {"hint": "save", "change": "change"}.get(step)
