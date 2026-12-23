"""`misaka lcm repair`: name the summaries of checkpoints written before they were named.

A checkpoint that only replayed its context recorded no ``contextSummaries``, so those summaries
come back on screen and in the input history as things the user typed. The checkpoint itself says
which they are: each record's ``frame`` is the text it drew. A message holding every frame is the
summary; nothing is inferred from how a message reads, and a checkpoint that does not match exactly
is left as it is. Only that field changes. By default this reports what it would do.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from misaka.config import home
from misaka.config.sessions import sessions_root
from misaka.core import session_catalog
from misaka.core.session_write_lock import SessionWriteConflictError, SessionWriteLock
from misaka.utils import atomic

from .ingest import _text_of

_ESCAPED = "UNTRUSTED-DATA-ESCAPED"


def _plain(text):
    return text.replace(_ESCAPED, "UNTRUSTED-DATA")


def named(entry):
    """The indexes of the summaries ``entry`` carries, or None when there is nothing to name."""
    if entry.get("type") != "compaction" or entry.get("contextMessages") is None or entry.get("contextSummaries"):
        return None
    lcm = (entry.get("details") or {}).get("lcm")
    frames = [_plain(record.get("frame") or "") for record in (lcm or {}).get("nodes") or []]
    if not frames or not all(frames):
        return None
    found, left = [], set(frames)
    for index, message in enumerate(entry["contextMessages"]):
        if message.get("role") == "user":
            text = _plain(_text_of(message.get("content")))
            shown = {frame for frame in left if frame in text}
            if shown:
                found.append(index)
                left -= shown
    return None if left else found


def _repaired(raw):
    """``raw``, one line of a session file, with its summaries named, or None if it stays."""
    if b'"compaction"' not in raw[:300]:
        return None
    entry = json.loads(raw)
    indexes = named(entry)
    if indexes is None:
        return None
    entry["contextSummaries"] = indexes
    entry["details"]["lcm"]["scaffolds"] = indexes
    return json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


@dataclass(frozen=True)
class RepairPlan:
    root: Path
    files: tuple[dict, ...]
    entries: int
    busy: int
    workspace: Path | None = None
    invalid: int = 0

    @property
    def changed(self) -> int:
        return len(self.files)

    def public(self) -> dict:
        digest = hashlib.sha256(json.dumps(
            [{"path": item["path"], "sha256": item["sha256"], "entries": item["entries"]}
             for item in self.files], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return {
            "read_only": True,
            "plan_digest": digest,
            "target": str(self.root),
            "workspace": str(self.workspace) if self.workspace is not None else None,
            "files": [
                {"path": str(Path(item["path"]).relative_to(self.root)), "entries": item["entries"]}
                for item in self.files
            ],
            "changed_files": self.changed,
            "changed_entries": self.entries,
            "busy_files": self.busy,
            "invalid_files": self.invalid,
        }


def _in_workspace(lines, workspace: Path) -> bool:
    """Use the session header or its native project marker, never message contents."""
    try:
        header = json.loads(lines[0])
    except (ValueError, IndexError, TypeError):
        return False
    if not isinstance(header, dict):
        return False
    cwd = header.get("cwd")
    if isinstance(cwd, str):
        try:
            if Path(cwd).expanduser().resolve() == workspace:
                return True
        except (OSError, RuntimeError, ValueError):
            pass
    if not any(b'"lcm-project"' in line for line in lines):
        return False
    for raw in lines:
        try:
            entry = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if (isinstance(entry, dict) and entry.get("type") == "custom"
                and entry.get("customType") == "lcm-project"):
            value = (entry.get("data") or {}).get("workspace")
            if isinstance(value, str):
                try:
                    if Path(value).expanduser().resolve() == workspace:
                        return True
                except (OSError, RuntimeError, ValueError):
                    pass
    return False


def plan(*, root=None, workspace=None) -> RepairPlan:
    """Inspect session archives without changing them or invoking a model."""
    root = Path(root or sessions_root()).resolve()
    workspace = Path(workspace).expanduser().resolve() if workspace is not None else None
    files = []
    busy = invalid = 0
    for path in sorted(root.rglob("*.jsonl")):
        try:
            from misaka.core.session_history import read_bytes
            lines = read_bytes(path).splitlines(keepends=True)
        except OSError:
            invalid += 1
            continue
        if workspace is not None:
            try:
                header = json.loads(lines[0])
            except (ValueError, IndexError, TypeError):
                invalid += 1
                continue
            if not isinstance(header, dict) or not _in_workspace(lines, workspace):
                continue
        try:
            fixed = {index: line for index, raw in enumerate(lines) if (line := _repaired(raw)) is not None}
        except (ValueError, TypeError, AttributeError):
            invalid += 1
            continue
        if not fixed:
            continue
        try:
            header = json.loads(lines[0])
            session_id = str(header.get("id") or "") if isinstance(header, dict) else ""
        except (ValueError, IndexError, TypeError):
            busy += 1
            continue
        if session_catalog.live_session(session_id) is not None:
            busy += 1
            continue
        files.append({"path": str(path), "lines": lines, "fixed": fixed, "entries": len(fixed),
                      "sha256": hashlib.sha256(b"".join(lines)).hexdigest()})
    return RepairPlan(root, tuple(files), sum(item["entries"] for item in files), busy,
                      workspace, invalid)


def apply_plan(plan: RepairPlan, *, say=print) -> int:
    """Apply a previously previewed plan, copying every original file first."""
    if not plan.files:
        say("Named the summaries of 0 checkpoints in 0 session files.")
        return 0
    from misaka.core.session_history import read_bytes

    # Reserve the same stable locks as ordinary session writers. Hold all of them
    # until every original is backed up and the last replacement has finished.
    with ExitStack() as locks:
        ready = []
        for item in plan.files:
            path = Path(item["path"])
            if not path.resolve().is_relative_to(plan.root) or path.is_symlink():
                raise ValueError("Session repair target changed after preview")
            try:
                writer = locks.enter_context(SessionWriteLock.acquire(str(path)))
            except SessionWriteConflictError as exc:
                if exc.__cause__ is not None:
                    raise
                continue
            header = json.loads(item["lines"][0])
            if session_catalog.live_session(str(header.get("id") or "")) is not None:
                continue
            if not writer.holds(str(path)) or hashlib.sha256(read_bytes(path)).hexdigest() != item["sha256"]:
                raise ValueError("Session repair target changed after preview")
            ready.append(item)
        if not ready:
            say(f"Named the summaries of 0 checkpoints in 0 session files; {len(plan.files)} in use, left alone.")
            return 0

        backup = home.home() / "state" / f"lcm-repair-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        for item in ready:
            path = Path(item["path"])
            target = backup / path.relative_to(plan.root)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            atomic.write_bytes(target, b"".join(item["lines"]), mode=0o600)
        changed_entries = 0
        for item in ready:
            path = Path(item["path"])
            atomic.write_bytes(path, b"".join(item["fixed"].get(index, line)
                                             for index, line in enumerate(item["lines"])), mode=0o600)
            changed_entries += len(item["fixed"])
    skipped = len(plan.files) - len(ready)
    say(f"Named the summaries of {changed_entries} checkpoints in {len(ready)} session files"
        + (f"; {skipped} in use, left alone" if skipped else "") + ".")
    say(f"The files as they were: {backup}")
    return 0


def run(*, apply=False, root=None, say=print):
    preview = plan(root=root)
    if not apply:
        say(f"Would name the summaries of {preview.entries} checkpoints in {preview.changed} session files"
            + (f"; {preview.busy} in use, left alone" if preview.busy else "") + ".")
        if preview.changed:
            say("Nothing was changed. Run `misaka lcm repair --apply` to do it.")
        return 0
    if preview.changed:
        return apply_plan(preview, say=say)
    say("Named the summaries of 0 checkpoints in 0 session files.")
    return 0
