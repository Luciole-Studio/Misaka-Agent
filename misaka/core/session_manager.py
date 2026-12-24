"""Append-only JSONL session storage and tree traversal helpers."""

from __future__ import annotations

import asyncio
import builtins
import copy
import functools
import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, NotRequired, Protocol, TypedDict, runtime_checkable

from misaka.agent.types import AgentMessage
from misaka.ai.types import ImageContent, MessageValue, TextContent, Usage
from misaka.ai.utils.transcript import getCurrentSystemMessage
from misaka.ai.utils.uuid import uuidv7
from misaka.config import get_sessions_dir
from misaka.core.messages import (
    BashExecutionMessage,
    CustomMessage,
    convertToLlm,
    createBranchSummaryMessage,
    createCompactionSummaryMessage,
    createCustomMessage,
)
from misaka.core.session_write_lock import SessionWriteConflictError, SessionWriteLock
from misaka.utils import atomic
from misaka.utils.collation import localeCompare
from misaka.utils.js import jsCall, jsTrim, throwIfAborted
from misaka.utils.paths import canonicalizePath, normalizePath, resolvePath
from misaka.utils.values import read_field

CURRENT_SESSION_VERSION = 3

type SessionHeader = dict[str, Any]
type SessionEntryBase = dict[str, Any]
type SessionMessageEntry = dict[str, Any]
type ThinkingLevelChangeEntry = dict[str, Any]
type ModelChangeEntry = dict[str, Any]
type CompactionEntry = dict[str, Any]


class BranchSummaryEntry(TypedDict):
    type: Literal["branch_summary"]
    id: str
    parentId: str | None
    timestamp: str
    fromId: str
    summary: str
    details: NotRequired[Any]
    usage: NotRequired[Usage | Mapping[str, Any]]
    fromHook: NotRequired[bool | None]


type CustomEntry = dict[str, Any]
type LabelEntry = dict[str, Any]
type SessionInfoEntry = dict[str, Any]
type CustomMessageEntry = dict[str, Any]
type ContextEditEntry = dict[str, Any]
type SessionEntry = dict[str, Any]
type FileEntry = dict[str, Any]
type SessionModelInfo = dict[str, str]
# `partialSessions`: sessions loaded so far, sorted by activity. Present on periodic updates. Callers may take two
# arguments; the listing calls it through `jsCall`, as JavaScript drops the arguments a function does not declare.
type SessionListProgress = Callable[[int, int, Sequence[SessionInfo] | None], None]


@dataclass(slots=True)
class SessionContext:
    messages: list[AgentMessage]
    thinkingLevel: str
    model: SessionModelInfo | None = None


@dataclass(slots=True)
class SessionProjectionEntry:
    """One context entry and the model messages it contributes after edits and compaction."""

    sourceEntry: SessionEntry
    messages: list[AgentMessage]


@dataclass(slots=True)
class SessionProjection:
    """Provenance-preserving, compaction-aware model context (pi ``SessionProjection``)."""

    entries: list[SessionProjectionEntry]
    messages: list[AgentMessage]
    thinkingLevel: str
    model: SessionModelInfo | None

_LEAF_UNSET = object()
_UNSET = object()
MAX_CONCURRENT_SESSION_INFO_LOADS = 10
CURRENT_SESSION_LIST_PUBLISH_INTERVAL = 10
ALL_SESSION_LIST_PUBLISH_INTERVAL = 100


class InvalidSessionFileError(ValueError):
    """Raised when an explicitly selected session is not valid JSONL."""

    def __init__(self, file_path: str, reason: str = "empty or invalid") -> None:
        super().__init__(f"Invalid session file ({reason}): {file_path}")
        self.file_path = file_path


@dataclass(slots=True, frozen=True)
class _InvalidSessionDate:
    raw: str | None = None

    def timestamp(self) -> float:
        return float("nan")

    def __str__(self) -> str:
        return "Invalid Date"

    def __repr__(self) -> str:
        return "Invalid Date"


@dataclass(slots=True)
class NewSessionOptions:
    id: str | None = None
    parentSession: str | None = None


@dataclass(slots=True)
class SessionTreeNode:
    entry: SessionEntry
    children: list[SessionTreeNode] = field(default_factory=list)
    label: str | None = None
    labelTimestamp: str | None = None


@dataclass(slots=True)
class SessionInfo:
    path: str
    id: str
    cwd: str
    created: datetime | _InvalidSessionDate
    modified: datetime
    messageCount: int
    firstMessage: str
    allMessagesText: str
    name: str | None = None
    parentSessionPath: str | None = None


@runtime_checkable
class ReadonlySessionManager(Protocol):
    def getCwd(self) -> str: ...

    def getSessionDir(self) -> str: ...

    def getSessionId(self) -> str: ...

    def getSessionFile(self) -> str | None: ...

    def getLeafId(self) -> str | None: ...

    def getLeafEntry(self) -> SessionEntry | None: ...

    def getEntry(self, id: str) -> SessionEntry | None: ...

    def getLabel(self, id: str) -> str | None: ...

    def getBranch(self, fromId: str | None = None) -> list[SessionEntry]: ...

    def buildContextEntries(self) -> list[SessionEntry]: ...

    def getHeader(self) -> SessionHeader | None: ...

    def getEntries(self) -> list[SessionEntry]: ...

    def getTree(self) -> list[SessionTreeNode]: ...

    def getSessionName(self) -> str | None: ...


def createSessionId() -> str:
    return uuidv7()


def assertValidSessionId(id: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", id):
        raise ValueError(
            "Session id must be non-empty, contain only alphanumeric characters, '-', '_', and '.', and start and end "
            "with an alphanumeric character"
        )


def generateId(byId: Mapping[str, Any] | set[str]) -> str:
    for _ in range(100):
        candidate = uuid.uuid4().hex[:8]
        if candidate not in byId:
            return candidate
    return uuid.uuid4().hex


def require_current_version(entries: list[FileEntry], file_path: str) -> None:
    """A session file is version 3 or it is refused.

    pi carries v1->v2->v3 rewrites for files its own older releases wrote; MISAKA never wrote
    an earlier version, so a file at one was made by something else and is not reshaped here.
    """
    header = next((entry for entry in entries if entry.get("type") == "session"), None)
    version = int(header.get("version", 1)) if isinstance(header, dict) else 1
    if version > CURRENT_SESSION_VERSION:
        raise InvalidSessionFileError(file_path, f"session version {version} was written by a newer MISAKA; "
                                                 f"this build reads v{CURRENT_SESSION_VERSION}. Update MISAKA (`misaka update`)")
    if version != CURRENT_SESSION_VERSION:
        raise InvalidSessionFileError(file_path, f"session version {version}; this build reads v{CURRENT_SESSION_VERSION}")


def getLatestCompactionEntry(entries: list[SessionEntry]) -> SessionEntry | None:
    for entry in reversed(entries):
        if entry.get("type") == "compaction":
            return entry
    return None


_FENCE = re.compile(r'\A<<<([A-Z-]+) name="[^"]*">>>\n(.*)\n<<<END-\1>>>\n.*\Z', re.DOTALL)


def _unfenced(text: str) -> str:
    """The text inside a prompt-guard fence, or the text itself: the fence is for the model."""
    match = _FENCE.match(text)
    return match.group(2) if match else text


def _content_text(message: Any) -> str:
    content = read_field(message, "content")
    if isinstance(content, str):
        return content
    return "\n".join(str(read_field(block, "text") or "") for block in (content or [])
                     if read_field(block, "type") == "text")


def session_entry_to_display_messages(entry: SessionEntry) -> list[AgentMessage]:
    """What the transcript shows for one entry.

    The same as the model's view, with one exception. A compaction whose engine wrote a
    complete context (``contextMessages``) carries that engine's summaries as user turns,
    because that is where the model expects them; on screen they are compaction summaries,
    shown the way pi shows its own and never remembered as something the user typed
    (2026-09-18, B30: the LCM summaries were being replayed into the editor's input
    history on every reopen). The engine names its own messages by index in
    ``contextSummaries``; nothing here reads their text to guess, or the engine's own ``details``.
    """
    if entry.get("type") != "compaction" or entry.get("contextMessages") is None:
        return sessionEntryToContextMessages(entry)
    scaffolds = set(entry.get("contextSummaries") or [])
    shown: list[AgentMessage] = []
    for index, message in enumerate(_copy_context_messages(entry["contextMessages"])):
        if index in scaffolds and _message_role(message) == "user":
            shown.append(createCompactionSummaryMessage(
                _unfenced(_content_text(message)), int(entry.get("tokensBefore", 0) or 0),
                entry.get("timestamp")))
        else:
            shown.append(message)
    return shown


def _entry_starts_transcript(entry: SessionEntry) -> bool:
    """A user or assistant message starts the file (upstream `_hasConversation`).

    MISAKA fork: a delivered custom message and an adopted compaction checkpoint start it
    too, so mail receipts and imported checkpoints are durable before the first turn.
    """
    return (entry.get("type") == "custom_message"
            or (entry.get("type") == "compaction" and entry.get("contextMessages") is not None)
            or (entry.get("type") == "message" and _message_role(entry.get("message")) in {"user", "assistant"}))


def _copy_context_messages(messages: list[AgentMessage]) -> list[AgentMessage]:
    """Validate a complete replay view before publishing it, and detach its ownership."""
    if not isinstance(messages, list):
        raise TypeError("contextMessages must be a list")
    supported = {"user", "assistant", "toolResult", "custom", "bashExecution",
                 "branchSummary", "compactionSummary"}
    if any(_message_role(message) not in supported for message in messages):
        raise ValueError("contextMessages contains an unsupported message role")
    snapshot = copy.deepcopy(messages)
    # Use the actual provider projection, including native content-block validation.
    # Keep the original native shapes, not its lossy user-role projection.
    convertToLlm(snapshot)
    return snapshot


def sessionEntryToContextMessages(entry: SessionEntry) -> list[AgentMessage]:
    """Project one session entry into the messages consumed by the active context."""
    entry_type = entry.get("type")
    if entry_type == "message":
        message = entry.get("message")
        if message is None:
            return []
        # Session files are parsed without message validation; old versions, forks, or
        # hand-edited files can contain standard messages with null/missing content.
        if _message_role(message) == "system" and read_field(message, "content") is None:
            if isinstance(message, Mapping):
                return [{**message, "content": ""}]
            model_copy = getattr(message, "model_copy", None)
            if callable(model_copy):
                return [model_copy(update={"content": ""})]
        if (
            _message_role(message) in {"user", "assistant", "toolResult"}
            and read_field(message, "content") is None
        ):
            if isinstance(message, Mapping):
                return [{**message, "content": []}]
            model_copy = getattr(message, "model_copy", None)
            if callable(model_copy):
                return [model_copy(update={"content": []})]
        return [message]
    if entry_type == "custom_message":
        content = entry.get("content")
        return [
            createCustomMessage(
                str(entry.get("customType")),
                [] if content is None else content,
                bool(entry.get("display")),
                entry.get("details"),
                entry.get("timestamp"),
            )
        ]
    if entry_type == "branch_summary" and entry.get("summary"):
        return [
            createBranchSummaryMessage(
                str(entry.get("summary")),
                str(entry.get("fromId")),
                entry.get("timestamp"),
            )
        ]
    if entry_type == "compaction":
        system_message = entry.get("systemMessage")
        if entry.get("contextMessages") is not None:
            replaced = _copy_context_messages(entry["contextMessages"])
            return [system_message, *replaced] if system_message else replaced
        summary = createCompactionSummaryMessage(
            str(entry.get("summary")),
            int(entry.get("tokensBefore", 0)),
            entry.get("timestamp"),
        )
        return [system_message, summary] if system_message else [summary]
    return []


def buildSessionPath(
    entries: list[SessionEntry],
    leaf_id: str | None | object = _LEAF_UNSET,
    by_id: Mapping[str, SessionEntry] | None = None,
) -> list[SessionEntry]:
    if by_id is None:
        by_id = {
            entry_id: entry
            for entry in entries
            if isinstance((entry_id := entry.get("id")), str)
        }

    if leaf_id is None:
        return []

    leaf: SessionEntry | None = None
    if isinstance(leaf_id, str):
        leaf = by_id.get(leaf_id)
    if leaf is None and entries:
        leaf = entries[-1]
    if leaf is None:
        return []

    path: list[SessionEntry] = []
    current: SessionEntry | None = leaf
    while current is not None:
        path.append(current)
        parent_id = current.get("parentId")
        current = by_id.get(parent_id) if isinstance(parent_id, str) else None
    path.reverse()
    return path


def _context_entries_from_path(path: list[SessionEntry]) -> list[SessionEntry]:
    compaction = next(
        (entry for entry in reversed(path) if entry.get("type") == "compaction"),
        None,
    )
    if compaction is None:
        return path

    compaction_id = compaction.get("id")
    compaction_index = next(
        index for index, entry in enumerate(path) if entry.get("id") == compaction_id
    )
    context_entries = [compaction]
    if compaction.get("contextMessages") is not None:
        return context_entries + path[compaction_index + 1 :]
    first_kept_entry_id = compaction.get("firstKeptEntryId")
    found_first_kept = False
    for entry in path[:compaction_index]:
        if entry.get("id") == first_kept_entry_id:
            found_first_kept = True
        if found_first_kept and not (
            entry.get("type") == "message" and _message_role(entry.get("message")) == "system"
        ):
            context_entries.append(entry)
    context_entries.extend(path[compaction_index + 1 :])
    return context_entries


def buildContextEntries(
    entries: list[SessionEntry],
    leaf_id: str | None | object = _LEAF_UNSET,
    by_id: Mapping[str, SessionEntry] | None = None,
) -> list[SessionEntry]:
    """Return the active leaf path after applying the latest compaction boundary."""
    return _context_entries_from_path(buildSessionPath(entries, leaf_id, by_id))


def _normalized_diagnostics(value: Any) -> tuple[tuple[Any, ...], ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    out = []
    for item in value:
        err = read_field(item, "error")
        details = read_field(item, "details")
        normalized_details = (
            tuple(sorted((k, v) for k, v in details.items() if v is not None))
            if isinstance(details, Mapping)
            else details
        )
        out.append((
            read_field(item, "type"),
            read_field(item, "timestamp"),
            read_field(err, "name") if err is not None else None,
            read_field(err, "message") if err is not None else None,
            normalized_details,
        ))
    return tuple(out)


def _message_identifier(message: Any, field: str, diag_key: str) -> str | None:
    direct = read_field(message, field)
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    diagnostics = read_field(message, "diagnostics")
    if isinstance(diagnostics, (list, tuple)):
        for item in diagnostics:
            val = read_field(read_field(item, "details"), diag_key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _normalized_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _normalized_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return tuple(_normalized_value(item) for item in value)
    return value


def _normalized_content(value: Any) -> Any:
    if not isinstance(value, (list, tuple)):
        return _normalized_value(value)
    blocks = []
    for block in value:
        if hasattr(block, "model_dump"):
            block = block.model_dump(mode="json", exclude_none=True)
        if isinstance(block, Mapping):
            # A missing optional block field is serialized as null by some older clients.
            # Nested nulls in tool arguments are part of what the assistant actually sent.
            block = {key: item for key, item in block.items() if item is not None}
        blocks.append(_normalized_value(block))
    return tuple(blocks)


def _same_failed_assistant_message(candidate: Any, target: Any) -> bool:
    if _message_role(candidate) != "assistant" or read_field(candidate, "stopReason") != "error":
        return False
    # Priority 1: request ID; Priority 2: response ID.
    # If one side lacks requestId, fall through to check responseId; if no shared ID exists
    # while either side carried an ID, conservatively return False so distinct turns never merge.
    saw_one_sided_id = False
    for id_field, diag_key in (("requestId", "request_id"), ("responseId", "response_id")):
        c_id = _message_identifier(candidate, id_field, diag_key)
        t_id = _message_identifier(target, id_field, diag_key)
        if c_id is not None and t_id is not None:
            return c_id == t_id
        if c_id is not None or t_id is not None:
            saw_one_sided_id = True
    if saw_one_sided_id:
        return False
    # Fallback for legacy records without IDs: require full visible content, timestamp, error, and diagnostics to match.
    target_ts = read_field(target, "timestamp")
    if target_ts is None or read_field(candidate, "timestamp") != target_ts:
        return False
    return (
        read_field(candidate, "errorMessage") == read_field(target, "errorMessage")
        and _normalized_diagnostics(read_field(candidate, "diagnostics"))
        == _normalized_diagnostics(read_field(target, "diagnostics"))
        and _normalized_content(read_field(candidate, "content"))
        == _normalized_content(read_field(target, "content"))
    )


def _message_in_compaction_context(context: list[SessionEntry], target_message: Any) -> bool:
    for entry in context:
        if entry.get("type") != "compaction":
            continue
        for message in entry.get("contextMessages") or ():
            if _same_failed_assistant_message(message, target_message):
                return True
    return False


def buildDisplayEntries(
    entries: list[SessionEntry],
    leaf_id: str | None | object = _LEAF_UNSET,
    by_id: Mapping[str, SessionEntry] | None = None,
) -> list[SessionEntry]:
    """Return entries to display in conversation viewers without altering model context."""
    branch = buildSessionPath(entries, leaf_id, by_id)
    context = list(_context_entries_from_path(branch))
    if len(context) < len(branch):
        # Compaction can prune a failed request from model context while it is still
        # the final reply the user needs to see in the conversation.
        last_turn = next(
            (
                entry
                for entry in reversed(branch)
                if entry.get("type") == "message" and _message_role(entry.get("message")) in {"user", "assistant"}
            ),
            None,
        )
        last_message = None if last_turn is None else last_turn.get("message")
        if (
            last_turn is not None
            and _message_role(last_message) == "assistant"
            and read_field(last_message, "stopReason") == "error"
            and all(entry is not last_turn for entry in context)
            and not _message_in_compaction_context(context, last_message)
        ):
            context.append(last_turn)
    return context


def partitionCompactionDisplayEntries(
    display_entries: list[SessionEntry],
    branch: list[SessionEntry],
) -> tuple[list[SessionEntry], list[SessionEntry]]:
    """Split non-contextMessages compaction display entries into (before_summary, after_summary).

    Kept messages from before compaction remain before the summary in original order; entries after
    compaction and any pruned final error restored by ``buildDisplayEntries`` render after the summary.
    """
    if not display_entries or read_field(display_entries[0], "type") != "compaction":
        return display_entries, []
    compaction_id = read_field(display_entries[0], "id")
    compaction_index = next(
        (i for i, entry in enumerate(branch) if read_field(entry, "id") == compaction_id),
        -1,
    )
    if compaction_index < 0:
        return list(display_entries[1:]), []
    after_ids = {read_field(entry, "id") for entry in branch[compaction_index + 1 :]}
    context_ids = {read_field(entry, "id") for entry in _context_entries_from_path(branch)}
    before, after = [], []
    for entry in display_entries[1:]:
        entry_id = read_field(entry, "id")
        if entry_id in after_ids or entry_id not in context_ids:
            after.append(entry)
        else:
            before.append(entry)
    return before, after


def projectContextEntry(entry: SessionEntry, edit: ContextEditEntry | None) -> list[AgentMessage]:
    messages = sessionEntryToContextMessages(entry)
    if not edit:
        return messages
    replacement = edit.get("replacement")
    if replacement is None:
        return []
    projected: list[AgentMessage] = []
    for message in messages:
        role = _message_role(message)
        if role not in {"user", "assistant", "toolResult", "custom"}:
            projected.append(message)
            continue
        content = (
            [TextContent(text=replacement["content"])]
            if role in {"assistant", "toolResult"} and isinstance(replacement.get("content"), str)
            else replacement.get("content")
        )
        if isinstance(message, Mapping):
            projected.append({**message, "content": content})
        else:
            projected.append(message.model_copy(update={"content": content}))
    return projected


def _session_context_settings(path: list[SessionEntry]) -> tuple[str, SessionModelInfo | None]:
    thinking_level = "off"
    model: SessionModelInfo | None = None
    for entry in path:
        entry_type = entry.get("type")
        if entry_type == "thinking_level_change":
            thinking_level = str(entry.get("thinkingLevel"))
        elif entry_type == "model_change":
            provider = entry.get("provider")
            model_id = entry.get("modelId")
            if isinstance(provider, str) and isinstance(model_id, str):
                model = {"provider": provider, "modelId": model_id}
        elif entry_type == "message" and _message_role(entry.get("message")) == "assistant":
            provider = read_field(entry.get("message"), "provider")
            model_id = read_field(entry.get("message"), "model")
            if isinstance(provider, str) and isinstance(model_id, str):
                model = {"provider": provider, "modelId": model_id}
    return thinking_level, model


def buildSessionProjection(
    entries: list[SessionEntry],
    leaf_id: str | None | object = _LEAF_UNSET,
    by_id: Mapping[str, SessionEntry] | None = None,
) -> SessionProjection:
    """Build provenance-preserving, compaction-aware model context."""
    path = buildSessionPath(entries, leaf_id, by_id)
    thinking_level, model = _session_context_settings(path)
    context_entries = _context_entries_from_path(path)
    edits: dict[str, ContextEditEntry] = {}
    for entry in context_entries:
        if entry.get("type") == "context_edit":
            edits[str(entry.get("targetId"))] = entry
    projected_entries = [
        SessionProjectionEntry(
            sourceEntry=source_entry,
            # buildContextEntries() may retain an older compaction entry because its
            # raw ID lies inside the newest retained range. Only the newest compaction
            # at index zero contributes a checkpoint and summary.
            messages=(
                []
                if source_entry.get("type") == "compaction" and index > 0
                else projectContextEntry(source_entry, edits.get(str(source_entry.get("id"))))
            ),
        )
        for index, source_entry in enumerate(context_entries)
    ]
    return SessionProjection(
        entries=projected_entries,
        messages=[message for entry in projected_entries for message in entry.messages],
        thinkingLevel=thinking_level,
        model=model,
    )


def buildSessionContext(
    entries: list[SessionEntry],
    leaf_id: str | None | object = _LEAF_UNSET,
    by_id: Mapping[str, SessionEntry] | None = None,
) -> SessionContext:
    """Build the finalized model context from the canonical session projection."""
    projection = buildSessionProjection(entries, leaf_id, by_id)
    return SessionContext(messages=projection.messages, thinkingLevel=projection.thinkingLevel, model=projection.model)


def _canonical_cwd(cwd: str) -> str:
    return os.path.normcase(canonicalizePath(resolvePath(cwd)))


def encode_cwd(cwd: str) -> str:
    """Encode a canonical working directory as a readable, collision-resistant segment."""
    canonical_cwd = _canonical_cwd(cwd)
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", canonical_cwd.strip("/\\")).strip("-")
    digest = hashlib.sha256(os.fsencode(canonical_cwd)).hexdigest()
    return f"--{(slug or 'root')[-64:]}-{digest}--"


def get_session_dir_for_cwd(cwd: str, sessions_root: str) -> str:
    """The canonical bucket for this working directory."""
    session_dir = os.path.join(resolvePath(sessions_root), encode_cwd(_canonical_cwd(cwd)))
    os.makedirs(session_dir, mode=0o700, exist_ok=True)
    try:
        os.chmod(session_dir, 0o700)              # buckets from before privacy was enforced
    except OSError:
        pass
    return session_dir


def getDefaultSessionDir(cwd: str, agent_dir: str | None = None) -> str:
    """The bucket for ``cwd`` when no session directory was given.

    With an ``agent_dir`` named by the caller -- an embedder running the engine out of its
    own home, or a test -- the layout is pi's: ``<agent_dir>/sessions/<bucket>``. Without
    one, the store is ``get_sessions_dir()``: MISAKA's product tree (see
    ``config.sessions``), never ``~/.misaka/agent/sessions``, which nothing lists.
    """
    if agent_dir is not None:
        return get_session_dir_for_cwd(cwd, os.path.join(resolvePath(agent_dir), "sessions"))
    return get_session_dir_for_cwd(cwd, get_sessions_dir())


def sessions_root_of(session_dir: str | None) -> str | None:
    """The store the "any bucket" lookup must search, given this run's session directory.

    Chats pass a cwd bucket (``--<slug>-<sha256>--``, see :func:`encode_cwd`), so the
    same role's other folders are its siblings: the store is the bucket's parent.
    Flat directories -- DM, cards and the ``sessionDir`` setting -- stay as they are.
    ``None`` keeps the engine default.

    Both ends of "all sessions" go through here: the CLI picker (``cli/engine.py``) and the TUI
    ``/resume`` selector (``modes/interactive/interactive_mode.py``), which is why it lives with
    ``encode_cwd`` rather than in either caller.
    """
    if not session_dir:
        return None
    normalized = os.path.normpath(normalizePath(session_dir))
    parent, name = os.path.split(normalized)
    return parent if name.startswith("--") and name.endswith("--") else normalized


def iter_session_files(root: str, *, recursive: bool = False) -> Iterator[str]:
    """Enumerate transcript files without reading, creating or migrating a store."""
    for directory, dirs, files in os.walk(normalizePath(root)):
        dirs[:] = [d for d in dirs if d not in {".git", ".catalog"}]
        for name in files:
            path = os.path.join(directory, name)
            if name.endswith(".jsonl") and os.path.isfile(path):
                yield path
        if not recursive:
            break


def _is_session_header(value: Any) -> bool:
    return isinstance(value, dict) and value.get("type") == "session" and isinstance(value.get("id"), str)


def sessionCwdMatches(actual: str | None, cwd: str) -> bool:
    return isinstance(actual, str) and bool(actual) and _canonical_cwd(actual) == _canonical_cwd(cwd)


def readSessionHeader(file_path: str) -> dict[str, Any]:
    """The header line of a session file (``id``, ``cwd``, ``timestamp``), or ``{}``.
    Reads one line: the panel calls this for every file it lists."""
    try:
        path = normalizePath(file_path)
        with open(path, "rb") as handle:
            entry = json.loads(handle.readline().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return entry if _is_session_header(entry) else {}


def loadEntriesFromFile(
    file_path: str,
    *,
    strict: bool = False,
    repair_unterminated: bool = False,
    writer_lock: SessionWriteLock | None = None,
) -> list[FileEntry]:
    """Load a session, optionally terminating a fully validated writable JSONL file."""
    resolved_file_path = normalizePath(file_path)
    if repair_unterminated and (not strict or writer_lock is None or not writer_lock.holds(resolved_file_path)):
        raise ValueError("Session tail repair requires its write lock and strict validation.")
    path = Path(resolved_file_path)
    if not path.exists():
        return []

    from misaka.core.session_history import read_bytes
    content = read_bytes(path).decode("utf-8")
    try:
        entries = _parse_jsonl_entries(content, strict=strict)
    except (json.JSONDecodeError, TypeError) as error:
        raise InvalidSessionFileError(resolved_file_path, str(error)) from error
    if not entries:
        if strict:
            raise InvalidSessionFileError(resolved_file_path)
        return entries

    header = entries[0]
    if not _is_session_header(header):
        if strict:
            raise InvalidSessionFileError(resolved_file_path, "missing session header")
        return []
    if strict and repair_unterminated and not content.endswith("\n"):
        require_current_version(entries, resolved_file_path)
        with path.open("ab") as handle:
            handle.write(b"\n")
    return entries


def findMostRecentSession(session_dir: str, cwd: str | None = None) -> str | None:
    """The newest session whose header matches. Candidates are checked in modification-time
    order and the scan stops at the first match, so `--continue` reads one header, not every
    file's (pi 0.86)."""
    files: list[tuple[str, float]] = []
    for path in iter_session_files(session_dir):
        try:
            files.append((path, os.stat(path).st_mtime))
        except OSError:
            continue
    files.sort(key=lambda item: item[1], reverse=True)
    for path, _mtime in files:
        header = readSessionHeader(path)
        if header and (cwd is None or sessionCwdMatches(header.get("cwd"), cwd)):
            return path
    return None


def _file_stamp(path: str) -> tuple[int, int, int] | None:
    try:
        info = os.stat(path)
        return info.st_ino, info.st_size, info.st_mtime_ns
    except FileNotFoundError:
        return None


class SessionManager:
    def __init__(
        self,
        cwd: str,
        sessionDir: str,
        sessionFile: str | None = None,
        persist: bool = True,
        newSessionOptions: NewSessionOptions | None = None,
        preloadedFileEntries: list[FileEntry] | None = None,
        *,
        readOnly: bool = False,
        writer_lock: SessionWriteLock | None = None,
        owns_writer: bool = False,
    ) -> None:
        self.cwd = resolvePath(cwd)
        self.sessionDir = normalizePath(sessionDir)
        self.persist = persist
        self.sessionId = ""
        self.sessionFile: str | None = None
        self.flushed = False
        self.fileEntries: list[FileEntry] = []
        self.byId: dict[str, SessionEntry] = {}
        self.labelsById: dict[str, str] = {}
        self.labelTimestampsById: dict[str, str] = {}
        self.leafId: str | None = None
        self._readOnly = readOnly
        self._writer = writer_lock
        self._ownsWriter = owns_writer
        self._controllerAttached = False
        self._standaloneStamp: tuple[int, int, int] | None = None
        self._explicitLeaf = False

        if self.persist and not readOnly and self.sessionDir and not os.path.exists(self.sessionDir):
            os.makedirs(self.sessionDir, mode=0o700, exist_ok=True)

        if sessionFile:
            self._setSessionFile(sessionFile, preloadedFileEntries)
        elif preloadedFileEntries:
            self._loadEntries(preloadedFileEntries, newSessionOptions)
        else:
            self.newSession(newSessionOptions)

    def _loadEntries(self, entries: list[FileEntry], options: NewSessionOptions | None = None) -> None:
        header = next((entry for entry in entries if entry.get("type") == "session"), None)

        if header is not None:
            self.fileEntries = entries
            self.sessionId = str(header.get("id"))
            require_current_version(self.fileEntries, "<preloaded entries>")
        else:
            self.newSession(options)
            self.fileEntries = self.fileEntries + entries

        self._buildIndex()

    def setSessionFile(self, sessionFile: str) -> None:
        """Switch to a different session file (used for resume and branching)"""
        path = os.path.realpath(resolvePath(sessionFile))
        if not os.path.exists(path):
            self._resetSession(None, path)
            return
        if self._writer is None or self.holdsWriter(path):
            self._setSessionFile(path)
            return
        writer = SessionWriteLock.acquire(path)
        try:
            self._setSessionFile(path, writer_lock=writer)
        except BaseException:
            writer.close()
            raise
        self._replaceWriter(writer, owns=True)

    def _setSessionFile(
        self, sessionFile: str, preloadedFileEntries: list[FileEntry] | None = None, *,
        writer_lock: SessionWriteLock | None = None,
    ) -> None:
        path = resolvePath(sessionFile)
        if preloadedFileEntries is not None or os.path.exists(path):
            writer = writer_lock or self.writerFor(path)
            standalone = self.persist and not self._readOnly and writer is None
            stamp = _file_stamp(path) if standalone else None
            entries = (
                preloadedFileEntries
                if preloadedFileEntries is not None
                else loadEntriesFromFile(path, strict=True, repair_unterminated=writer is not None, writer_lock=writer)
            )
            if not entries:
                raise InvalidSessionFileError(path)
            if standalone:
                if preloadedFileEntries is not None:
                    saved = loadEntriesFromFile(path, strict=True)
                    if _dump_jsonl(saved) != _dump_jsonl(entries):
                        raise SessionWriteConflictError(path, "Supplied entries do not match the saved session")
                if stamp is None or stamp != _file_stamp(path):
                    raise SessionWriteConflictError(path, "Session changed during the initial read")

            require_current_version(entries, path)
            self.sessionFile = path
            self.fileEntries = entries
            header = entries[0]
            self.sessionId = (
                str(header.get("id"))
                if isinstance(header, dict) and header.get("id")
                else createSessionId()
            )
            self._buildIndex()
            self.flushed = True
            self._standaloneStamp = stamp
            return

        if writer_lock is not None or self.holdsWriter(path):
            raise FileNotFoundError(path)
        self._resetSession(None, path)

    def newSession(self, options: NewSessionOptions | None = None) -> str | None:
        return self._resetSession(options)

    def _resetSession(self, options: NewSessionOptions | None, explicit_path: str | None = None) -> str | None:
        if options is not None and options.id is not None:
            assertValidSessionId(options.id)
        session_id = options.id if options is not None and options.id is not None else createSessionId()
        timestamp = _iso_now()
        header: SessionHeader = {
            "type": "session",
            "version": CURRENT_SESSION_VERSION,
            "id": session_id,
            "timestamp": timestamp,
            "cwd": self.cwd,
        }
        if options is not None and options.parentSession is not None:
            header["parentSession"] = options.parentSession

        path = explicit_path
        if self.persist:
            file_timestamp = timestamp.replace(":", "-").replace(".", "-")
            path = path or os.path.join(self.getSessionDir(), f"{file_timestamp}_{session_id}.jsonl")
        # For an unpublished session, the first disk write takes a short lock.
        # A running controller reserves its next path before leaving the old one.
        writer = SessionWriteLock.acquire(path) if path and self._writer and not self.holdsWriter(path) else None
        if writer is not None and os.path.lexists(path):
            writer.close()
            raise SessionWriteConflictError(path, "Session file was created by another writer")
        self.sessionId = session_id
        self.sessionFile = path
        self.fileEntries = [header]
        self._buildIndex()
        self.flushed = False
        self._readOnly = False
        self._standaloneStamp = None
        if writer is not None:
            self._replaceWriter(writer, owns=True)
        return self.sessionFile

    def writerFor(self, path: str) -> SessionWriteLock | None:
        return self._writer if self._writer is not None and self._writer.holds(resolvePath(path)) else None

    def holdsWriter(self, path: str) -> bool:
        return self.writerFor(path) is not None

    def _replaceWriter(self, writer: SessionWriteLock, *, owns: bool) -> None:
        if self._ownsWriter and self._writer is not None and self._writer is not writer:
            self._writer.close()
        self._writer, self._ownsWriter, self._readOnly = writer, owns, False

    def reserveWriter(self) -> None:
        """Prepare a writable session before its controller reads or publishes it."""
        path = self.sessionFile
        if not self.persist or path is None:
            return
        if self._controllerAttached:
            raise SessionWriteConflictError(path)
        if self._writer is not None:
            if not self.holdsWriter(path):
                raise SessionWriteConflictError(path, "Session write lock was closed or no longer matches")
            return
        path = os.path.realpath(path)
        writer = SessionWriteLock.acquire(path)
        try:
            if self.flushed:
                if not os.path.isfile(path):
                    raise FileNotFoundError(path)
                entries = loadEntriesFromFile(path, strict=True)
                selected = self.leafId
                explicit = self._explicitLeaf
                if not entries or entries[0].get("id") != self.sessionId:
                    raise SessionWriteConflictError(path, "The selected session was replaced")
                if explicit and selected is not None and not any(e.get("id") == selected for e in entries[1:]):
                    raise SessionWriteConflictError(path, "The selected branch is no longer present")
                self._setSessionFile(path, preloadedFileEntries=entries, writer_lock=writer)
                if explicit:
                    self.leafId = selected
                    self._explicitLeaf = True
            elif os.path.exists(path):
                raise SessionWriteConflictError(path, "Session file was created by another writer")
            self._replaceWriter(writer, owns=True)
        except BaseException:
            writer.close()
            raise

    def attachWriter(self) -> None:
        self.reserveWriter()
        self._controllerAttached = self.persist

    def transferWriter(self, replacement: SessionManager) -> bool:
        """Hand the original window's lock to an already validated reload of it."""
        if self._writer is None or self._writer is not replacement._writer:
            return False
        replacement._ownsWriter, self._ownsWriter = self._ownsWriter, False
        return True

    def reloadWriter(self) -> None:
        if self.sessionFile is not None and self.holdsWriter(self.sessionFile):
            self._setSessionFile(self.sessionFile)

    def clearedCopy(self) -> SessionManager:
        """Build a fresh controller snapshot for the same transcript and session ID."""
        manager = SessionManager.inMemory(self.cwd)
        manager.sessionId = self.sessionId
        manager.fileEntries[0]["id"] = self.sessionId
        manager.persist = self.persist
        manager.sessionDir = self.sessionDir
        manager.sessionFile = self.sessionFile
        manager._writer = self._writer
        return manager

    def closeWriter(self) -> None:
        try:
            if self._ownsWriter and self._writer is not None:
                self._writer.close()
        finally:
            self._writer, self._ownsWriter, self._controllerAttached = None, False, False
            self._readOnly = self.persist

    @contextmanager
    def _writeAccess(self, path: str) -> Iterator[None]:
        if self._readOnly:
            raise ValueError(f"Session is open read-only: {path}. Use the writable session opener.")
        if self._writer is not None:
            if not self._writer.holds(path):
                raise SessionWriteConflictError(path, "Session write lock was closed or no longer matches")
            yield
            return
        # Standalone builders have no controller. Serialize the disk write and
        # refuse a stale builder if a controller has since changed its file.
        with SessionWriteLock.acquire(path):
            if _file_stamp(path) != self._standaloneStamp:
                raise SessionWriteConflictError(path, "Session changed since it was read")
            yield
            self._standaloneStamp = _file_stamp(path)

    def _buildIndex(self) -> None:
        self.byId.clear()
        self.labelsById.clear()
        self._explicitLeaf = False
        self.labelTimestampsById.clear()
        self.leafId = None
        for entry in self.fileEntries:
            if entry.get("type") == "session":
                continue
            entry_id = entry.get("id")
            if isinstance(entry_id, str):
                self.byId[entry_id] = entry
                self.leafId = entry_id
            if entry.get("type") == "label":
                target_id = entry.get("targetId")
                if isinstance(target_id, str):
                    if entry.get("label"):
                        self.labelsById[target_id] = str(entry["label"])
                        self.labelTimestampsById[target_id] = str(entry.get("timestamp"))
                    else:
                        self.labelsById.pop(target_id, None)
                        self.labelTimestampsById.pop(target_id, None)

    def persistBinding(self) -> None:
        """Give a newly bound window a durable identity even before its first model turn."""
        path = self.sessionFile
        if not self.persist or not path:
            return
        if not self.holdsWriter(path):
            raise SessionWriteConflictError(path, "Binding a saved window requires its writer")
        if self.flushed:
            if readSessionHeader(path).get("id") != self.sessionId:
                raise SessionWriteConflictError(path, "The saved window changed before binding")
            return
        with self._writeAccess(path):
            if os.path.lexists(path):
                raise SessionWriteConflictError(path, "A different writer populated the reserved path")
            atomic.write_text(path, _dump_jsonl(self.fileEntries), mode=0o600)
            self.flushed = True

    def rewrite_file(self) -> None:
        """Persist the in-memory entries to the session file now (public entry for extensions)."""
        self._rewriteFile()

    def _rewriteFile(self) -> None:
        if not self.persist or not self.sessionFile:
            return
        with self._writeAccess(self.sessionFile):
            atomic.write_text(self.sessionFile, _dump_jsonl(self.fileEntries), mode=0o600)

    def isPersisted(self) -> bool:
        return self.persist

    def getCwd(self) -> str:
        return self.cwd

    def getSessionDir(self) -> str:
        return self.sessionDir

    def getSessionId(self) -> str:
        return self.sessionId

    def getSessionFile(self) -> str | None:
        return self.sessionFile

    def _hasConversation(self) -> bool:
        """A new session file is created only once the session contains a user or assistant message.

        Setup entries alone (model, thinking level, system prompt) stay in memory so opening and
        closing MISAKA without chatting leaves no file behind. Starting at the user message (not the
        first assistant reply) keeps the prompt on disk if the first turn never completes (#10000).
        """
        return any(_entry_starts_transcript(item) for item in self.fileEntries)

    def _persist(self, entry: SessionEntry) -> bool:
        """Persist a candidate entry without changing the live session state."""
        if not self.persist or not self.sessionFile:
            return self.flushed

        if not self.flushed and not self._hasConversation() and not _entry_starts_transcript(entry):
            return False
        serialized_entry = _dump_json(entry)
        with self._writeAccess(self.sessionFile):
            if not self.flushed or not os.path.exists(self.sessionFile):
                atomic.write_text(self.sessionFile, f"{_dump_jsonl(self.fileEntries)}{serialized_entry}\n", mode=0o600)
            else:
                # Standalone readers and lock handoffs can see a valid final record without LF.
                # Decide under the same lock as the append, without rewriting the archive.
                with Path(self.sessionFile).open("a+b") as handle:
                    if handle.tell():
                        handle.seek(-1, os.SEEK_END)
                        if handle.read(1) != b"\n":
                            handle.write(b"\n")
                    handle.write((serialized_entry + "\n").encode("utf-8"))
        return True

    def _appendEntry(self, entry: SessionEntry) -> None:
        if self.persist and "usageRunId" not in entry and (
            entry.get("usage") is not None or read_field(entry.get("message"), "usage") is not None
        ):
            from misaka.core.runtime_trace import current_scope

            scope = current_scope()
            # A null owner records ordinary spending. An absent field is old history.
            entry["usageRunId"] = scope.run_id if scope is not None else None
        flushed = self._persist(entry)
        self.fileEntries.append(entry)
        self._explicitLeaf = False
        entry_id = entry.get("id")
        if isinstance(entry_id, str):
            self.byId[entry_id] = entry
            self.leafId = entry_id
        self.flushed = flushed

    def appendMessage(self, message: MessageValue | dict[str, Any] | CustomMessage[Any] | BashExecutionMessage) -> str:
        entry: SessionEntry = {
            "type": "message",
            "id": generateId(self.byId),
            "parentId": self.leafId,
            "timestamp": _iso_now(),
            "message": message,
        }
        self._appendEntry(entry)
        return str(entry["id"])

    def appendThinkingLevelChange(self, thinkingLevel: str) -> str:
        entry: SessionEntry = {
            "type": "thinking_level_change",
            "id": generateId(self.byId),
            "parentId": self.leafId,
            "timestamp": _iso_now(),
            "thinkingLevel": thinkingLevel,
        }
        self._appendEntry(entry)
        return str(entry["id"])

    def appendModelChange(self, provider: str, modelId: str) -> str:
        entry: SessionEntry = {
            "type": "model_change",
            "id": generateId(self.byId),
            "parentId": self.leafId,
            "timestamp": _iso_now(),
            "provider": provider,
            "modelId": modelId,
        }
        self._appendEntry(entry)
        return str(entry["id"])

    def appendUsage(
        self, kind: str, provider: str, model: str, usage: Usage | Mapping[str, Any], note: str | None = None
    ) -> SessionEntry:
        """Append model-attributed usage that does not participate in LLM context. Returns the appended entry."""
        entry: SessionEntry = {
            "type": "usage",
            "id": generateId(self.byId),
            "parentId": self.leafId,
            "timestamp": _iso_now(),
            "kind": kind,
            "provider": provider,
            "model": model,
            "usage": usage,
            **({"note": note} if note else {}),
        }
        self._appendEntry(entry)
        return entry

    def appendCompaction(
        self,
        summary: str,
        firstKeptEntryId: str | None,
        tokensBefore: int,
        details: Any = _UNSET,
        fromHook: bool | None | object = _UNSET,
        usage: Usage | Mapping[str, Any] | None | object = _UNSET,
        *,
        contextMessages: list[AgentMessage] | None = None,
        contextSummaries: list[int] | None = None,
    ) -> str:
        """Append a compaction summary as child of current leaf, then advance leaf. Returns entry id.

        A `None` `firstKeptEntryId` is retain-none compaction: the entry's own id is its kept
        boundary. The current system message (prompt and tools replayed from the branch) is
        stored on the entry so the context after the boundary still starts with it."""
        timestamp = _iso_now()
        system_message = getCurrentSystemMessage(self.buildSessionProjection().messages)
        entry_id = generateId(self.byId)
        entry: SessionEntry = {
            "type": "compaction",
            "id": entry_id,
            "parentId": self.leafId,
            "timestamp": timestamp,
            "summary": summary,
            "firstKeptEntryId": firstKeptEntryId if firstKeptEntryId is not None else entry_id,
            "tokensBefore": tokensBefore,
        }
        if details is not _UNSET:
            entry["details"] = details
        if fromHook is not _UNSET:
            entry["fromHook"] = fromHook
        if usage is not _UNSET and usage is not None:
            entry["usage"] = usage
        if system_message:
            entry["systemMessage"] = system_message.model_copy(
                update={"timestamp": int(_datetime_from_iso(timestamp).timestamp() * 1000)}
            )
        if contextMessages is not None:
            entry["contextMessages"] = _copy_context_messages(contextMessages)
            if contextSummaries:
                entry["contextSummaries"] = list(contextSummaries)
        self._appendEntry(entry)
        return str(entry["id"])

    def appendCustomEntry(self, customType: str, data: Any = _UNSET) -> str:
        entry: SessionEntry = {
            "type": "custom",
            "customType": customType,
            "id": generateId(self.byId),
            "parentId": self.leafId,
            "timestamp": _iso_now(),
        }
        if data is not _UNSET:
            entry["data"] = data
        self._appendEntry(entry)
        return str(entry["id"])

    def appendSessionInfo(self, name: str, *, is_user: bool = True) -> str:
        sanitizedName = jsTrim(re.sub(r"[\r\n]+", " ", name))
        from misaka.config import sessions

        header = self.getHeader() or {}
        role = sessions.canonical_contact(self.sessionFile, self.getSessionName(), header.get("parentSession"))
        if role is not None:
            if sanitizedName != sessions.CONTACT_TITLE and is_user:
                raise ValueError(sessions.contact_rename_refusal(role))
            return ""
        entry: SessionEntry = {
            "type": "session_info",
            "id": generateId(self.byId),
            "parentId": self.leafId,
            "timestamp": _iso_now(),
            "name": sanitizedName,
        }
        self._appendEntry(entry)
        return str(entry["id"])

    def getSessionName(self) -> str | None:
        # Footer calls this on every frame; cache the answer against (fileEntries identity, length)
        # and walk only newly appended entries (Pi #11567 / #13078).
        entries = self.fileEntries
        cached = getattr(self, "_sessionNameCache", None)
        if cached is not None and cached[0] is entries and cached[1] <= len(entries):
            start = cached[1]
            name = cached[2]
        else:
            start = 0
            name = None
        for idx in range(len(entries) - 1, start - 1, -1):
            entry = entries[idx]
            if entry.get("type") == "session_info":
                raw_name = entry.get("name")
                name = str(raw_name).strip() or None if raw_name is not None else None
                break
        self._sessionNameCache = (entries, len(entries), name)
        return name

    def appendCustomMessageEntry(
        self,
        customType: str,
        content: str | list[TextContent | ImageContent | dict[str, Any]],
        display: bool,
        details: Any = _UNSET,
    ) -> str:
        entry: SessionEntry = {
            "type": "custom_message",
            "customType": customType,
            "content": content,
            "display": display,
            "id": generateId(self.byId),
            "parentId": self.leafId,
            "timestamp": _iso_now(),
        }
        if details is not _UNSET:
            entry["details"] = details
        self._appendEntry(entry)
        return str(entry["id"])

    def appendContextEdit(self, targetId: str, replacement: Mapping[str, Any] | None) -> str:
        """Append a branch-local edit to an earlier model-visible entry."""
        if replacement is not None and (
            not isinstance(replacement, Mapping)
            or "content" not in replacement
            or (not isinstance(replacement["content"], str) and not isinstance(replacement["content"], list))
        ):
            raise ValueError("Context edit replacement must be null or contain string/array content")
        target = self.byId.get(targetId)
        if not target:
            raise ValueError(f"Entry {targetId} not found")
        if not any(entry.get("id") == targetId for entry in self.getBranch()):
            raise ValueError(f"Entry {targetId} is not on the active branch")
        editable = target.get("type") == "custom_message" or (
            target.get("type") == "message"
            and _message_role(target.get("message")) in {"user", "assistant", "toolResult"}
        )
        if not editable:
            raise ValueError(f"Entry {targetId} does not contribute editable model content")
        target_role = _message_role(target.get("message")) if target.get("type") == "message" else "custom"
        normalized_replacement = (
            {"content": [{"type": "text", "text": replacement["content"]}]}
            if replacement is not None
            and target_role in {"assistant", "toolResult"}
            and isinstance(replacement["content"], str)
            else (dict(replacement) if replacement is not None else None)
        )
        entry: SessionEntry = {
            "type": "context_edit",
            "id": generateId(self.byId),
            "parentId": self.leafId,
            "timestamp": _iso_now(),
            "targetId": targetId,
            "replacement": normalized_replacement,
        }
        self._appendEntry(entry)
        return str(entry["id"])

    def getLeafId(self) -> str | None:
        return self.leafId

    def getLeafEntry(self) -> SessionEntry | None:
        return self.byId.get(self.leafId) if self.leafId else None

    def getEntry(self, id: str) -> SessionEntry | None:
        return self.byId.get(id)

    def getChildren(self, parentId: str) -> list[SessionEntry]:
        return [entry for entry in self.byId.values() if entry.get("parentId") == parentId]

    def getLabel(self, id: str) -> str | None:
        return self.labelsById.get(id)

    def appendLabelChange(self, targetId: str, label: str | None) -> str:
        if targetId not in self.byId:
            raise ValueError(f"Entry {targetId} not found")
        entry: SessionEntry = {
            "type": "label",
            "id": generateId(self.byId),
            "parentId": self.leafId,
            "timestamp": _iso_now(),
            "targetId": targetId,
            "label": label,
        }
        self._appendEntry(entry)
        if label:
            self.labelsById[targetId] = label
            self.labelTimestampsById[targetId] = str(entry["timestamp"])
        else:
            self.labelsById.pop(targetId, None)
            self.labelTimestampsById.pop(targetId, None)
        return str(entry["id"])

    def getBranch(self, fromId: str | None = None) -> list[SessionEntry]:
        path: list[SessionEntry] = []
        start_id = fromId if fromId is not None else self.leafId
        current = self.byId.get(start_id) if isinstance(start_id, str) else None
        while current is not None:
            path.insert(0, current)
            parent_id = current.get("parentId")
            current = self.byId.get(parent_id) if isinstance(parent_id, str) else None
        return path

    def buildContextEntries(self) -> list[SessionEntry]:
        return buildContextEntries(self.getEntries(), self.leafId, self.byId)

    def buildDisplayEntries(self) -> list[SessionEntry]:
        return buildDisplayEntries(self.getEntries(), self.leafId, self.byId)

    def buildSessionProjection(self) -> SessionProjection:
        return buildSessionProjection(self.getEntries(), self.leafId, self.byId)

    def buildSessionContext(self) -> SessionContext:
        """Build the session context (what gets sent to the LLM). Uses tree traversal from current leaf."""
        projection = self.buildSessionProjection()
        return SessionContext(messages=projection.messages, thinkingLevel=projection.thinkingLevel, model=projection.model)

    def getHeader(self) -> SessionHeader | None:
        header = next((entry for entry in self.fileEntries if entry.get("type") == "session"), None)
        return header if isinstance(header, dict) else None

    def getEntryCount(self) -> int:
        """Number of session entries (excludes header), without copying them like `getEntries()`."""
        return len(self.byId)

    def getEntries(self) -> list[SessionEntry]:
        return [entry for entry in self.fileEntries if entry.get("type") != "session"]

    def getTree(self) -> list[SessionTreeNode]:
        entries = self.getEntries()
        node_map: dict[str, SessionTreeNode] = {}
        roots: list[SessionTreeNode] = []

        for entry in entries:
            entry_id = entry.get("id")
            if not isinstance(entry_id, str):
                continue
            node_map[entry_id] = SessionTreeNode(
                entry=entry,
                children=[],
                label=self.labelsById.get(entry_id),
                labelTimestamp=self.labelTimestampsById.get(entry_id),
            )

        for entry in entries:
            entry_id = entry.get("id")
            if not isinstance(entry_id, str) or entry_id not in node_map:
                continue
            node = node_map[entry_id]
            parent_id = entry.get("parentId")
            if parent_id is None or parent_id == entry_id:
                roots.append(node)
                continue
            parent = node_map.get(parent_id)
            if parent is None:
                roots.append(node)
            else:
                parent.children.append(node)

        stack = list(roots)
        while stack:
            node = stack.pop()
            node.children.sort(key=lambda child: _timestamp_ms(child.entry.get("timestamp")))
            stack.extend(node.children)
        return roots

    def branch(self, branchFromId: str) -> None:
        if branchFromId not in self.byId:
            raise ValueError(f"Entry {branchFromId} not found")
        self.leafId = branchFromId
        self._explicitLeaf = True

    def resetLeaf(self) -> None:
        self.leafId = None
        self._explicitLeaf = True

    def branchWithSummary(
        self,
        branchFromId: str | None,
        summary: str,
        details: Any = _UNSET,
        fromHook: bool | None | object = _UNSET,
        usage: Usage | Mapping[str, Any] | None | object = _UNSET,
    ) -> str:
        if branchFromId is not None and branchFromId not in self.byId:
            raise ValueError(f"Entry {branchFromId} not found")
        from_id = self.leafId if self.leafId is not None else "root"
        entry: SessionEntry = {
            "type": "branch_summary",
            "id": generateId(self.byId),
            "parentId": branchFromId,
            "timestamp": _iso_now(),
            "fromId": from_id,
            "summary": summary,
        }
        if details is not _UNSET:
            entry["details"] = details
        if fromHook is not _UNSET:
            entry["fromHook"] = fromHook
        if usage is not _UNSET and usage is not None:
            entry["usage"] = usage
        self._appendEntry(entry)
        return str(entry["id"])

    def createBranchedSession(self, leafId: str) -> str | None:
        previous_session_file = self.sessionFile
        path = self.getBranch(leafId)
        if not path:
            raise ValueError(f"Entry {leafId} not found")

        # Filter out LabelEntry from path - we'll recreate them from the resolved map.
        # Because labels are real tree entries, later entries can be children of labels;
        # removing labels requires re-chaining the retained path to avoid orphaned subtrees.
        path_without_labels: list[SessionEntry] = []
        replacementByLabelId: dict[str, str] = {}
        pendingLabelIds: list[str] = []
        pathParentId: str | None = None
        for entry in path:
            if entry.get("type") == "label":
                pendingLabelIds.append(str(entry["id"]))
                continue
            for labelId in pendingLabelIds:
                replacementByLabelId[labelId] = str(entry["id"])
            pendingLabelIds.clear()
            path_without_labels.append(
                {
                    **entry,
                    "parentId": pathParentId,
                    "firstKeptEntryId": entry["id"]
                    if entry.get("firstKeptEntryId") == entry["id"]
                    else replacementByLabelId.get(entry.get("firstKeptEntryId"), entry.get("firstKeptEntryId")),
                }
                if entry.get("type") == "compaction"
                else {**entry, "parentId": pathParentId}
            )
            pathParentId = str(entry["id"])
        new_session_id = createSessionId()
        timestamp = _iso_now()
        file_timestamp = timestamp.replace(":", "-").replace(".", "-")
        new_session_file = os.path.join(self.getSessionDir(), f"{file_timestamp}_{new_session_id}.jsonl")
        header: SessionHeader = {
            "type": "session",
            "version": CURRENT_SESSION_VERSION,
            "id": new_session_id,
            "timestamp": timestamp,
            "cwd": self.cwd,
        }
        if self.persist and previous_session_file is not None:
            header["parentSession"] = previous_session_file

        path_entry_ids = {
            entry_id
            for entry in path_without_labels
            if isinstance((entry_id := entry.get("id")), str)
        }
        labels_to_write: list[tuple[str, str, str]] = []
        for target_id, label in self.labelsById.items():
            if target_id in path_entry_ids and target_id in self.labelTimestampsById:
                labels_to_write.append((target_id, label, self.labelTimestampsById[target_id]))

        label_entries: list[SessionEntry] = []
        parent_id = path_without_labels[-1].get("id") if path_without_labels else None
        existing_ids = set(path_entry_ids)
        for target_id, label, label_timestamp in labels_to_write:
            label_entry: SessionEntry = {
                "type": "label",
                "id": generateId(existing_ids),
                "parentId": parent_id,
                "timestamp": label_timestamp,
                "targetId": target_id,
                "label": label,
            }
            label_entries.append(label_entry)
            existing_ids.add(str(label_entry["id"]))
            parent_id = label_entry["id"]

        candidate = [header, *path_without_labels, *label_entries]
        flush = self.persist and any(_entry_starts_transcript(entry) for entry in candidate)
        if self.persist:
            if flush:
                os.makedirs(self.getSessionDir(), mode=0o700, exist_ok=True)
            if flush or self._writer is not None:
                writer = SessionWriteLock.acquire(new_session_file)
                try:
                    if os.path.exists(new_session_file):
                        raise FileExistsError(new_session_file)
                    if flush:
                        from misaka.core.session_history import fork_text
                        atomic.write_text(new_session_file,
                                          fork_text(new_session_file, header, path_without_labels, label_entries),
                                          mode=0o600)
                        self._standaloneStamp = _file_stamp(new_session_file)
                    if self._writer is not None:
                        self._replaceWriter(writer, owns=True)
                finally:
                    if self._writer is not writer:
                        writer.close()
            if not flush:
                self._standaloneStamp = None

        self.fileEntries = candidate
        self.sessionId = new_session_id
        if self.persist:
            self.sessionFile = new_session_file
        self._buildIndex()
        self.flushed = flush
        self._readOnly = False
        return new_session_file if self.persist else None

    @classmethod
    def create(cls, cwd: str, sessionDir: str | None = None, options: NewSessionOptions | None = None) -> SessionManager:
        directory = normalizePath(sessionDir) if sessionDir else getDefaultSessionDir(cwd)
        return cls(cwd, directory, None, True, options)

    @classmethod
    def open(
        cls,
        path: str,
        sessionDir: str | None = None,
        cwdOverride: str | None = None,
    ) -> SessionManager:
        """Read a persisted session without reserving its writer or repairing its tail."""
        return cls._openFile(resolvePath(path), sessionDir, cwdOverride)

    @classmethod
    def openWritable(
        cls, path: str, sessionDir: str | None = None, cwdOverride: str | None = None, *,
        writer_lock: SessionWriteLock | None = None, take_lock: bool = False,
    ) -> SessionManager:
        """Open as the sole writer, or use the caller's reserved lock for this path."""
        resolved = os.path.realpath(resolvePath(path))
        if not os.path.isfile(resolved):
            raise FileNotFoundError(f"Session file not found: {resolved}")
        owns = writer_lock is None or take_lock
        writer = SessionWriteLock.acquire(resolved) if writer_lock is None else writer_lock
        try:
            return cls._openFile(resolved, sessionDir, cwdOverride, writer=writer, owns_writer=owns)
        except BaseException:
            if writer_lock is None:
                writer.close()
            raise

    @classmethod
    def _openFile(
        cls, resolved_path: str, sessionDir: str | None, cwdOverride: str | None, *,
        writer: SessionWriteLock | None = None, owns_writer: bool = False,
    ) -> SessionManager:
        if not os.path.isfile(resolved_path):
            raise FileNotFoundError(f"Session file not found: {resolved_path}")
        entries = loadEntriesFromFile(
            resolved_path, strict=True, repair_unterminated=writer is not None, writer_lock=writer,
        )
        if not entries:
            raise FileNotFoundError(f"Session file not found: {resolved_path}")
        saved_cwd = entries[0].get("cwd")
        cwd = cwdOverride if cwdOverride is not None else saved_cwd if isinstance(saved_cwd, str) else os.getcwd()
        directory = normalizePath(sessionDir) if sessionDir else str(Path(resolved_path).parent)
        return cls(cwd, directory, resolved_path, preloadedFileEntries=entries,
                   readOnly=writer is None, writer_lock=writer, owns_writer=owns_writer)

    @classmethod
    def openInMemory(
        cls,
        path: str,
        cwdOverride: str | None = None,
    ) -> SessionManager:
        """Load a session snapshot without retaining or modifying its source file."""
        resolved_path = resolvePath(path)
        if not os.path.isfile(resolved_path):
            raise FileNotFoundError(resolved_path)
        try:
            entries = loadEntriesFromFile(
                resolved_path,
                strict=True,
                repair_unterminated=False,
            )
        except UnicodeError as error:
            raise InvalidSessionFileError(resolved_path, str(error)) from error
        header = entries[0]
        cwd = (
            cwdOverride
            if cwdOverride is not None
            else (str(header.get("cwd")) if isinstance(header.get("cwd"), str) else os.getcwd())
        )
        manager = cls.inMemory(cwd)
        manager.fileEntries = entries
        manager.sessionId = str(header["id"]) if header.get("id") else createSessionId()
        require_current_version(manager.fileEntries, resolved_path)
        manager._buildIndex()
        return manager

    @classmethod
    def findById(cls, cwd: str, id: str, sessionDir: str | None = None) -> str | None:
        """Find an exact session ID without loading transcript bodies (pi #9601)."""
        directory = normalizePath(sessionDir) if sessionDir else getDefaultSessionDir(cwd)
        filter_cwd = sessionDir is not None and directory != getDefaultSessionDir(cwd)
        resolved_cwd = resolvePath(cwd)
        try:
            for path in iter_session_files(directory):
                header = readSessionHeader(path)
                if not header or header.get("id") != id:
                    continue
                if filter_cwd and not sessionCwdMatches(header.get("cwd"), resolved_cwd):
                    continue
                return path
        except OSError:
            # Exact session discovery is best-effort, matching list().
            pass
        return None

    @classmethod
    def continueRecent(cls, cwd: str, sessionDir: str | None = None) -> SessionManager:
        directory = normalizePath(sessionDir) if sessionDir else getDefaultSessionDir(cwd)
        most_recent = findMostRecentSession(directory, cwd=cwd)
        if most_recent:
            return cls.openWritable(most_recent, directory, cwd)
        return cls(cwd, directory, None, True)

    @classmethod
    def inMemory(
        cls,
        cwd: str | None = None,
        options: NewSessionOptions | None = None,
        entries: list[FileEntry] | None = None,
    ) -> SessionManager:
        return cls(os.getcwd() if cwd is None else cwd, "", None, False, options, entries)

    @classmethod
    def forkFrom(
        cls,
        sourcePath: str,
        targetCwd: str,
        sessionDir: str | None = None,
        options: NewSessionOptions | None = None,
    ) -> SessionManager:
        resolved_source_path = resolvePath(sourcePath)
        resolved_target_cwd = resolvePath(targetCwd)
        try:
            source_entries = loadEntriesFromFile(resolved_source_path, strict=True)
        except (OSError, UnicodeError, InvalidSessionFileError) as error:
            raise RuntimeError(
                f"Cannot fork: source session file is empty or invalid: {resolved_source_path}"
            ) from error
        if not source_entries:
            raise RuntimeError(f"Cannot fork: source session file is empty or invalid: {resolved_source_path}")

        source_header = next((entry for entry in source_entries if entry.get("type") == "session"), None)
        if source_header is None:
            raise RuntimeError(f"Cannot fork: source session has no header: {resolved_source_path}")

        directory = normalizePath(sessionDir) if sessionDir else getDefaultSessionDir(resolved_target_cwd)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        if options is not None and options.id is not None:
            assertValidSessionId(options.id)
        new_session_id = options.id if options is not None and options.id is not None else createSessionId()
        timestamp = _iso_now()
        file_timestamp = timestamp.replace(":", "-").replace(".", "-")
        new_session_file = os.path.join(directory, f"{file_timestamp}_{new_session_id}.jsonl")
        header: SessionHeader = {
            "type": "session",
            "version": CURRENT_SESSION_VERSION,
            "id": new_session_id,
            "timestamp": timestamp,
            "cwd": resolved_target_cwd,
            "parentSession": resolved_source_path,
        }
        copied_entries = [entry for entry in source_entries if entry.get("type") != "session"]
        # Atomic publish (pi #7707/f4bbbdb): writing the final name directly and getting
        # interrupted halfway (Ctrl-C, crash, disk full) leaves a truncated JSONL under the
        # real name that loads as a valid session next time. Write a temp file in the same
        # directory, then os.replace, which is atomic on one filesystem.
        entries = [header, *copied_entries]
        with SessionWriteLock.acquire(new_session_file):
            if os.path.exists(new_session_file):
                raise FileExistsError(new_session_file)
            atomic.write_text(new_session_file, _dump_jsonl(entries), mode=0o600)
            return cls(resolved_target_cwd, directory, new_session_file, preloadedFileEntries=entries)

    @classmethod
    async def list(
        cls,
        cwd: str,
        sessionDir: str | None = None,
        onProgress: SessionListProgress | None = None,
        signal: Any = None,
    ) -> list[SessionInfo]:
        directory = normalizePath(sessionDir) if sessionDir else getDefaultSessionDir(cwd)

        def includeSession(session: SessionInfo) -> bool:
            return sessionCwdMatches(session.cwd, cwd)

        progress: SessionListProgress | None = None
        if onProgress is not None:
            report = onProgress

            def progress(loaded: int, total: int, partialSessions: Sequence[SessionInfo] | None) -> None:
                jsCall(
                    report,
                    loaded,
                    total,
                    [session for session in partialSessions if includeSession(session)]
                    if partialSessions is not None
                    else None,
                )

        sessions = [s for s in await listSessionsFromDir(directory, progress, signal) if includeSession(s)]
        return sortSessionInfos(sessions)

    @classmethod
    async def listAll(
        cls,
        sessionsRoot: str | SessionListProgress | None = None,
        onProgress: SessionListProgress | Any = None,
        signal: Any = None,
    ) -> builtins.list[SessionInfo]:
        """Every session under one sessions root (its per-cwd buckets), newest first.

        pi overloads this the same way: the root is optional, so ``listAll(onProgress, signal)`` and
        ``listAll(root, onProgress, signal)`` both work."""
        if callable(sessionsRoot):
            sessionsRoot, onProgress, signal = None, sessionsRoot, onProgress if signal is None else signal
        progress: SessionListProgress | None = onProgress if callable(onProgress) else None
        abortSignal = signal if callable(onProgress) or isinstance(sessionsRoot, str) else (onProgress or signal)
        throwIfAborted(abortSignal)
        explicit_root = sessionsRoot is not None
        sessions_dir = normalizePath(sessionsRoot) if sessionsRoot else get_sessions_dir()
        try:
            directories = [os.path.join(sessions_dir, entry) for entry in os.listdir(sessions_dir)
                           if entry not in {".git", ".catalog"} and os.path.isdir(os.path.join(sessions_dir, entry))]
        except OSError:
            throwIfAborted(abortSignal)
            return []
        if explicit_root:
            directories.insert(0, sessions_dir)
        allFiles = list(dict.fromkeys(path for directory in directories for path in iter_session_files(directory)))
        throwIfAborted(abortSignal)

        def mtimeMs(path: str) -> float:
            try:
                return os.stat(path).st_mtime * 1000
            except OSError:
                return float("-inf")

        mtimes = {path: mtimeMs(path) for path in allFiles}

        def byActivity(a: str, b: str) -> int:
            return (mtimes[b] > mtimes[a]) - (mtimes[b] < mtimes[a]) or localeCompare(
                os.path.basename(b), os.path.basename(a)
            )

        candidates = sorted(allFiles, key=functools.cmp_to_key(byActivity))

        totalFiles = len(candidates)
        loaded = 0
        firstCandidateLoaded = False
        partialSessions: list[SessionInfo] = []

        def onLoaded(info: SessionInfo | None, index: int) -> None:
            nonlocal loaded, firstCandidateLoaded
            loaded += 1
            if index == 0:
                firstCandidateLoaded = True
            if info is not None:
                partialSessions.append(info)
            publishPartial = firstCandidateLoaded and (
                index == 0 or loaded % ALL_SESSION_LIST_PUBLISH_INTERVAL == 0 or loaded == totalFiles
            )
            if progress is not None:
                jsCall(progress, loaded, totalFiles, sortSessionInfos([*partialSessions]) if publishPartial else None)

        results = await buildSessionInfosWithConcurrency(candidates, onLoaded, abortSignal)
        return sortSessionInfos([info for info in results if info is not None])


def _parse_jsonl_entries(content: str, *, strict: bool = False) -> list[FileEntry]:
    entries: list[FileEntry] = []
    # JSONL records end at LF; U+0085/U+2028/U+2029 are valid JSON string content.
    for line in content.split("\n"):
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            if strict:
                raise
            continue
        if isinstance(parsed, dict):
            entries.append(parsed)
        elif strict:
            raise TypeError("session entries must be JSON objects")
    return entries


def _message_role(message: Any) -> str | None:
    role = read_field(message, "role")
    return role if isinstance(role, str) else None


def isMessageWithContent(message: Any) -> bool:
    if not isinstance(_message_role(message), str):
        return False
    if isinstance(message, dict):
        return "content" in message
    return hasattr(message, "content")


def _set_message_role(message: Any, role: str) -> None:
    if isinstance(message, dict):
        message["role"] = role
    elif message is not None:
        message.role = role


def textContent(message: Any) -> str:
    content = read_field(message, "content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        block_type = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
        if block_type == "text":
            text = block.get("text") if isinstance(block, dict) else getattr(block, "text", None)
            if isinstance(text, str):
                parts.append(text)
    return " ".join(parts)


def lastActivityTime(entries: list[FileEntry]) -> int | None:
    last_activity: int | None = None
    for entry in entries:
        if entry.get("type") != "message":
            continue

        message = entry.get("message")
        if not isMessageWithContent(message):
            continue
        if _message_role(message) not in {"user", "assistant"}:
            continue

        message_timestamp = read_field(message, "timestamp")
        if isinstance(message_timestamp, (int, float)) and not isinstance(message_timestamp, bool):
            current = int(message_timestamp)
        else:
            current = _timestamp_ms(entry.get("timestamp"))

        if current > 0:
            last_activity = current if last_activity is None else max(last_activity, current)
    return last_activity


def _session_modified_date(entries: list[FileEntry], header: SessionHeader, stats_mtime: float) -> datetime:
    last_activity = lastActivityTime(entries)
    if last_activity is not None:
        return datetime.fromtimestamp(last_activity / 1000, UTC)

    header_timestamp = _timestamp_ms(header.get("timestamp"))
    if header_timestamp > 0:
        return datetime.fromtimestamp(header_timestamp / 1000, UTC)
    return datetime.fromtimestamp(stats_mtime, UTC)


def _build_session_info_sync(file_path: str) -> SessionInfo | None:
    try:
        path = Path(file_path)
        from misaka.core.session_history import read_bytes
        content = read_bytes(path).decode("utf-8")
        entries = _parse_jsonl_entries(content)
        if not entries:
            return None

        header = entries[0]
        if not _is_session_header(header):
            return None

        stats = path.stat()
        message_count = 0
        first_message = ""
        all_messages: list[str] = []
        name: str | None = None

        for entry in entries:
            if entry.get("type") == "session_info":
                raw_name = entry.get("name")
                name = str(raw_name).strip() or None if raw_name is not None else None

            if entry.get("type") != "message":
                continue

            message_count += 1
            message = entry.get("message")
            if _message_role(message) not in {"user", "assistant"}:
                continue

            text = textContent(message)
            if not text:
                continue

            all_messages.append(text)
            if not first_message and _message_role(message) == "user":
                first_message = text

        cwd = str(header.get("cwd")) if isinstance(header.get("cwd"), str) else ""
        parent_session_path = header.get("parentSession")
        header_timestamp = str(header.get("timestamp"))
        created = _datetime_from_iso(header_timestamp) or _InvalidSessionDate(header_timestamp)
        modified = _session_modified_date(entries, header, stats.st_mtime)
        return SessionInfo(
            path=file_path,
            id=str(header.get("id")),
            cwd=cwd,
            name=name,
            parentSessionPath=str(parent_session_path) if isinstance(parent_session_path, str) else None,
            created=created,
            modified=modified,
            messageCount=message_count,
            firstMessage=first_message or "(no messages)",
            allMessagesText=" ".join(all_messages),
        )
    except Exception:  # noqa: BLE001 - a corrupt session file is skipped in the picker
        return None


async def buildSessionInfo(file_path: str) -> SessionInfo | None:
    return await asyncio.to_thread(_build_session_info_sync, file_path)


def sortSessionInfos(sessions: list[SessionInfo]) -> list[SessionInfo]:
    sessions.sort(key=lambda session: session.modified.timestamp(), reverse=True)
    return sessions


async def buildSessionInfosWithConcurrency(
    files: list[str],
    on_loaded: Callable[[SessionInfo | None, int], None],
    signal: Any = None,
) -> list[SessionInfo | None]:
    results: list[SessionInfo | None] = [None] * len(files)
    in_flight: set[asyncio.Task[None]] = set()
    next_index = 0

    def start_next() -> None:
        nonlocal next_index
        index = next_index
        if index >= len(files):
            return
        next_index += 1

        async def run() -> None:
            try:
                results[index] = await buildSessionInfo(files[index])
            except Exception:  # noqa: BLE001 - a corrupt session file is skipped in the picker
                results[index] = None
            # pi's `buildSessionInfo` reads through a stream the signal closes, and rethrows the abort.
            throwIfAborted(signal)
            on_loaded(results[index], index)

        task = asyncio.create_task(run())
        in_flight.add(task)
        task.add_done_callback(lambda completed: in_flight.discard(completed))

    while next_index < len(files) or in_flight:
        while next_index < len(files) and len(in_flight) < MAX_CONCURRENT_SESSION_INFO_LOADS:
            throwIfAborted(signal)
            start_next()
        if in_flight:
            done, _pending = await asyncio.wait(in_flight, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                error = None if task.cancelled() else task.exception()
                if error is not None:
                    for other in in_flight:
                        other.cancel()
                    raise error

    return results


async def listSessionsFromDir(
    session_dir: str,
    onProgress: SessionListProgress | None = None,
    signal: Any = None,
) -> list[SessionInfo]:
    throwIfAborted(signal)
    def byNameDescending(a: str, b: str) -> int:
        return localeCompare(os.path.basename(b), os.path.basename(a))

    files = sorted(iter_session_files(session_dir), key=functools.cmp_to_key(byNameDescending))
    total = len(files)
    partialSessions: list[SessionInfo] = []
    loaded = 0

    def onLoaded(info: SessionInfo | None, _index: int) -> None:
        nonlocal loaded
        loaded += 1
        if info is not None:
            partialSessions.append(info)
        publishPartial = loaded == 1 or loaded % CURRENT_SESSION_LIST_PUBLISH_INTERVAL == 0 or loaded == len(files)
        if onProgress is not None:
            jsCall(onProgress, loaded, total, sortSessionInfos([*partialSessions]) if publishPartial else None)

    results = await buildSessionInfosWithConcurrency(files, onLoaded, signal)
    return [info for info in results if info is not None]


def _iso_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _datetime_from_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _timestamp_ms(value: Any) -> int:
    if isinstance(value, datetime):
        return int(value.timestamp() * 1000)
    if not isinstance(value, str):
        return 0
    parsed = _datetime_from_iso(value)
    return int(parsed.timestamp() * 1000) if parsed is not None else 0


def _jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump())
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(item) for item in value]
    return value


def _dump_json(value: Any) -> str:
    r"""Serialize one entry, keeping non-ASCII readable but never failing to write.

    A provider can stream a lone surrogate: OpenAI-compatible endpoints emit one when an
    emoji is split across token boundaries, which is why every request builder here runs
    `sanitize_surrogates` on the way out. Nothing sanitizes on the way *in*, and upstream
    does not either -- `JSON.stringify` escapes a lone surrogate to `\udXXX` and the write
    succeeds. Python's `ensure_ascii=False` leaves it in the str, and encoding that to
    UTF-8 raises, so a single bad chunk used to take down the whole session file.

    Falling back to escaped output for just that entry reproduces upstream's result: the
    character survives the round trip (`json.loads` gives it back), and every other entry
    keeps its unescaped CJK.
    """
    jsonable = _jsonable(value)
    dumped = json.dumps(jsonable, ensure_ascii=False, separators=(",", ":"))
    try:
        dumped.encode("utf-8")
    except UnicodeEncodeError:
        return json.dumps(jsonable, ensure_ascii=True, separators=(",", ":"))
    return dumped


def _dump_jsonl(entries: list[FileEntry]) -> str:
    return "".join(f"{_dump_json(entry)}\n" for entry in entries)



__all__ = [
    "CURRENT_SESSION_VERSION",
    "BranchSummaryEntry",
    "CompactionEntry",
    "CustomEntry",
    "CustomMessageEntry",
    "FileEntry",
    "LabelEntry",
    "ModelChangeEntry",
    "NewSessionOptions",
    "ReadonlySessionManager",
    "SessionContext",
    "SessionEntry",
    "SessionEntryBase",
    "SessionHeader",
    "SessionInfo",
    "SessionInfoEntry",
    "SessionListProgress",
    "SessionManager",
    "SessionMessageEntry",
    "SessionTreeNode",
    "ThinkingLevelChangeEntry",
    "assertValidSessionId",
    "buildContextEntries",
    "buildDisplayEntries",
    "buildSessionContext",
    "partitionCompactionDisplayEntries",
    "sessionEntryToContextMessages",
    "sessions_root_of",
]
