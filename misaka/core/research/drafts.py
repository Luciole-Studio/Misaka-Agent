"""Versioned pieces of one research text, kept out of the artifact catalog until complete.

A piece is an immutable proposal in the run's existing journal. It has its own key so a retry
cannot replace a saved row. Only its owner can append, under the same Board transaction as
the version check. The ordinary report action or card submission remains the delivery receipt.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from misaka.core import graph
from misaka.core.platform.prompt_guard import untrusted
from misaka.utils.values import read_field

TOOL = "misaka_research_report"
GUIDE = (
    "For long documents and measurement tables use misaka_research_report in small sections or batches "
    "of complete rows. Call it with {} for the saved version and tail, or read_version=N for that piece. "
    "Send markdown, base_version (0 initially, then the returned version) and final=false. Include the "
    "exact line breaks between pieces. Check the saved text before resuming. Only the last call sets "
    "final=true. Use replace=true with the current version to start over if the draft contains unwanted text."
)


class ReportText(BaseModel):
    # Keep indentation, leading spaces and blank lines at section boundaries.
    model_config = ConfigDict(extra="forbid")
    markdown: str | None = Field(None, description="Complete Markdown, or the exact next section including line breaks.")
    base_version: int | None = Field(None, ge=0, strict=True, description="Last saved version. Start at 0.")
    final: bool | None = Field(None, strict=True, description="For versioned writes, true only on the last piece.")
    replace: bool = Field(False, strict=True, description="Replace the current draft from this version.")
    read_version: int | None = Field(None, ge=1, strict=True, description="Read a saved piece by number. Send only read_version, without base_version, final or markdown.")


def _full_manuscript(saved, incoming):
    """Only infer a repeat when the previous text is preserved in its entirety."""
    if not saved.strip():
        return False
    if incoming.strip() == saved.strip() or len(saved) >= 160 and incoming.startswith(saved):
        return True
    # Similar sections are not safe to merge or silently discard. Ask only
    # for the missing tail, leaving every previous version intact.
    if len(saved) >= 400 and incoming[:60] == saved[:60]:
        old = {line.strip() for line in saved.splitlines() if len(line.strip()) > 16}
        repeated = old.intersection(line.strip() for line in incoming.splitlines())
        if len(repeated) >= 3 and 2 * len(repeated) >= len(old):
            raise ValueError("Final text repeats saved sections. Send only the new ending, "
                             "or set replace=true for an intentional rewrite at this base_version.")
    return False


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def continue_text(prefix: str, tail: str) -> str:
    """Append at the exact character boundary, including inside code, tables and words."""
    # Some models echo the complete previous response or its last few lines.
    if tail.startswith(prefix):
        return tail
    limit = min(len(prefix), len(tail), 1600)
    for size in range(limit, 31, -1):
        if prefix.endswith(tail[:size]):
            return prefix + tail[size:]
    return prefix + tail


class StreamText:
    """Buffer only visible text between bounded, recoverable snapshots."""

    def __init__(self):
        self.parts = []
        self.pending = 0
        self.last = None

    def add(self, delta):
        if not delta:
            return None
        self.parts.append(delta)
        self.pending += len(delta)
        if self.last is None or self.pending >= 512 or time.monotonic() - self.last >= 1:
            return self.flush()
        return None

    def flush(self):
        if not self.pending:
            return None
        self.pending = 0
        self.last = time.monotonic()
        self.parts = ["".join(self.parts)]
        return self.parts[0]


@dataclass(frozen=True)
class Draft:
    con: sqlite3.Connection
    run_id: str
    node_id: str
    key: str

    @property
    def prefix(self):
        return f"sections:{self.key}:"

    def entries(self):
        return graph.entries(self.con, self.run_id, scope=self.node_id, key_prefix=self.prefix, op="research_section")

    def text(self, entries):
        pieces = []
        for index, entry in enumerate(entries):
            part = entry.payload
            if (entry.key != self.prefix + str(index + 1) or part["base_version"] != index
                    or part["sha256"] != digest(part["markdown"])):
                raise ValueError(f"Saved research version {index + 1} is inconsistent.")
            sealed = index > 0 and entries[index - 1].payload["final"]
            if sealed and not (part["replace"] and part["final"] and not part["cut"]
                               and part.get("revises") == digest("".join(pieces))):
                raise ValueError(f"Saved research version {index + 1} is inconsistent.")
            if part["replace"]:
                pieces.clear()
            pieces.append(part["markdown"])
        return "".join(pieces)

    def hint(self):
        entries = self.entries()
        fragment = _latest_fragment(self)
        if fragment:
            # A preview never advances the committed base_version. A fresh, complete tool
            # submission is required even when the previous call looked nearly complete.
            return ("\n" + self.receipt(entries, show_tail=True)["content"][0]["text"]
                    + "\nInterrupted, uncommitted fragment. Check it against the sources and submit "
                      "a complete section. No edit was applied.\n" + untrusted("fragment", fragment[-1600:]))
        if not entries:
            return ""
        return "\n" + self.receipt(entries, show_tail=True)["content"][0]["text"]

    def receipt(self, entries, *, show_tail=False, read_version=None):
        version = len(entries)
        final = bool(entries and entries[-1].payload["final"])
        text = f"Saved version {version} ({'complete' if final else 'draft'})."
        if read_version is not None:
            if read_version > version:
                raise ValueError(f"Only version {version} has been reached.")
            self.text(entries)
            text += "\n" + untrusted("saved-section", entries[read_version - 1].payload["markdown"])
        elif show_tail and entries:
            text += "\n" + untrusted("saved-tail", self.text(entries)[-600:])
        if not final:
            text += f" Continue with {TOOL} at base_version={version}."
        return {"content": [{"type": "text", "text": text}], "details": {"version": version, "final": final}}

    def apply(self, request, *, proposer, cut=False):
        """Inspect, append or seal. Call inside the owner's write transaction."""
        entries = self.entries()
        version = len(entries)
        if request.markdown is None:
            if request.base_version is not None or request.final is not None or request.replace:
                raise ValueError("Include markdown with the last piece, or call with {} to inspect the draft.")
            return self.receipt(entries, show_tail=True, read_version=request.read_version), None
        if request.read_version is not None or not request.markdown.strip():
            raise ValueError("Send a nonempty Markdown section in its own call.")
        base, final = request.base_version, request.final
        if base is None and final is None and not request.replace:
            base, final = 0, True  # Existing single-call report contract.
        if base is None or final is None:
            raise ValueError(f"Supply both base_version={version} and final for a section.")
        # A full manuscript occasionally comes back as the last "section".
        # Reconstruct the same base on acknowledgement retry as on first save.
        replace = request.replace
        if final and base and base in {version, version - 1} and not replace:
            replace = _full_manuscript(self.text(entries[:base]), request.markdown)
        part = {"base_version": base, "markdown": request.markdown, "sha256": digest(request.markdown),
                "replace": replace, "final": final, "cut": cut}
        if base == version - 1 and entries and entries[-1].payload == part:
            # The acknowledgement may have been lost. Never append or deliver it twice.
            return self.receipt(entries), self.text(entries) if final else None
        if base != version or (entries and entries[-1].payload["final"]):
            raise ValueError(f"Saved version {version} does not accept this write. Inspect it with {TOOL}({{}}).")
        self.text(entries)
        saved = graph.propose(self.con, self.run_id, "research_section", part,
                              scope=self.node_id, key=self.prefix + str(version + 1), proposer=proposer)
        entries = (*entries, saved)
        return self.receipt(entries), self.text(entries) if final else None

    def adopt_edit(self, text, *, base, proposer):
        """Preserve a checked file revision without unsealing or rewriting any earlier pieces."""
        entries = self.entries()
        if not entries or not entries[-1].payload["final"] or not text.strip():
            raise ValueError("Only a completed draft can accept an edited file.")
        version = len(entries)
        saved_text = self.text(entries)
        previous = entries[-1].payload
        if base == version - 1 and previous.get("revises") and saved_text == text:
            return self.receipt(entries)
        if base != version:
            raise ValueError(f"Check the current version {version} before confirming an edit.")
        if text == saved_text:
            return self.receipt(entries)
        part = {"base_version": version, "markdown": text, "sha256": digest(text),
                "replace": True, "final": True, "cut": False, "revises": digest(saved_text)}
        entry = graph.propose(self.con, self.run_id, "research_section", part,
                              scope=self.node_id, key=self.prefix + str(version + 1), proposer=proposer)
        return self.receipt((*entries, entry))

    def save_cut(self, text, *, proposer):
        """Keep only visible, text-only output. Never tack unsolicited prose onto a tool-written draft."""
        entries = self.entries()
        if entries and (not entries[-1].payload["cut"] or entries[-1].payload["markdown"] == text):
            return False
        self.apply(ReportText(markdown=text, base_version=len(entries), final=False), proposer=proposer, cut=True)
        return True


def _latest_fragment(draft):
    if not draft.con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_working_text'"
    ).fetchone():
        return ""
    row = draft.con.execute(
        "SELECT base,body FROM research_working_text WHERE run=? AND node=? AND stage=? ORDER BY rowid DESC LIMIT 1",
        (draft.run_id, draft.node_id, draft.key),
    ).fetchone()
    return row[1] if row and row[0] == len(draft.entries()) else ""


def working_text(con, run_id, node_id):
    """Read-only preview of the coordinator's manuscript. Never read a member's sealed work."""
    if not con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_working_text'"
    ).fetchone():
        return ""
    row = con.execute(
        "SELECT stage FROM research_working_text WHERE run=? AND node=? ORDER BY rowid DESC LIMIT 1",
        (run_id, node_id),
    ).fetchone()
    if not row:
        return ""
    draft = Draft(con, run_id, node_id, row[0])
    return draft.text(draft.entries()) + _latest_fragment(draft)


class StreamWriter:
    """Temporary visible text is separate from the immutable section/command journal."""

    def __init__(self, draft, run, session, node=None):
        self.draft = draft
        self.run = run
        self.session = session
        self.node = node
        self.reset()

    def reset(self):
        self.stream = secrets.token_hex(16)
        self.buffer = StreamText()
        self.base = None
        self.tool = False
        self.report_input = None

    def __call__(self, text):
        from misaka.core.research import runs

        with runs.owned_txn(self.draft.con, self.run, self.node):
            return self.draft.save_cut(text, proposer=runs._proposer(self.session, None))

    def _save(self, body):
        from misaka.core.research import runs

        draft = self.draft
        if not body and self.base is None:
            return
        with runs.owned_txn(draft.con, self.run, self.node, allow_stop=True):
            current = runs.get(draft.con, draft.run_id)
            if current["stop_requested"] or current["status"] != "active":
                return
            if self.base is None:
                self.base = len(draft.entries())
            draft.con.execute("""CREATE TABLE IF NOT EXISTS research_working_text (
                stream TEXT PRIMARY KEY, run TEXT, node TEXT, stage TEXT, base INTEGER, body TEXT)""")
            draft.con.execute("INSERT OR REPLACE INTO research_working_text VALUES(?,?,?,?,?,?)",
                              (self.stream, draft.run_id, draft.node_id, draft.key, self.base, body))

    def closeout_tail(self, answer, base):
        """Keep the candidate visible even when the provider returns one non-streaming reply."""
        entries = self.draft.entries()
        if len(entries) != base:
            raise ValueError("The manuscript changed during the closing request.")
        if base and entries[-1].payload["cut"]:
            saved = self.draft.text(entries)
            answer = continue_text(saved, answer)[len(saved):]
        if not answer.strip():
            raise ValueError("Closing reply did not add any manuscript text.")
        self._save(answer)
        return answer

    def observe(self, event):
        """Write only prose and the report's markdown field, never reasoning or other tool inputs."""
        kind = read_field(event, "type")
        if kind == "message_update":
            delta = read_field(event, "assistantMessageEvent")
            change = read_field(delta, "type")
            if change == "text_delta" and not self.tool:
                if text := self.buffer.add(read_field(delta, "delta")):
                    self._save(text)
            elif change in ("toolcall_start", "toolcall_delta", "toolcall_end"):
                if not self.tool:
                    self.tool = True
                    self.buffer = StreamText()
                    self._save("")
                blocks = read_field(read_field(delta, "partial"), "content") or []
                index = read_field(delta, "contentIndex")
                block = read_field(delta, "toolCall")
                if not block and isinstance(index, int) and 0 <= index < len(blocks):
                    block = blocks[index]
                if read_field(block, "name") == TOOL:
                    text = read_field(read_field(block, "arguments"), "markdown")
                    if isinstance(text, str) and text and (change == "toolcall_end" or
                            self.report_input is None or len(text) - len(self.report_input) >= 512):
                        self._save(text)
                        self.report_input = text
        elif kind == "message_end" and read_field(read_field(event, "message"), "role") == "assistant":
            self.flush()
            self.reset()

    def flush(self):
        if not self.tool and (text := self.buffer.flush()):
            self._save(text)
