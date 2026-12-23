"""Execute durable Sister task cards."""
import contextlib
import json
import logging
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

from misaka.config import profiles
from misaka.core.network.card_contract import (
    Finding,
    LocalWork,
    local_deliverable,
    local_output,
)
from misaka.core.platform import owners
from misaka.core.platform import tasks as task_store
from misaka.core.platform.prompt_guard import untrusted
from misaka.core.platform.session import run_coro, run_session
from misaka.core.platform.vocabulary import MANAGEMENT_TOOLS
from misaka.utils.paths import posix_relpath

logger = logging.getLogger(__name__)

MAX_ARTIFACT_PATH_CHARS = 1_024


def over_cap(usage_db, task_id, cap):
    """Whether the scope ``task_id`` belongs to has spent ``cap``: a card is not started then."""
    from misaka.core.platform import budget
    cap = budget.default_cap() if cap is None else int(cap or 0)
    if not usage_db or not task_id or not cap:
        return False
    return budget.status_path(str(usage_db), cap, task_id=str(task_id))["mode"] == "stop"


def budget_cap_reason():
    from misaka.core.platform import budget
    return f"{budget.EXHAUSTED_MESSAGE}; the card stays ready"


def stopped_at_cap(error, *, retry_stop=None):
    """Whether a run ended because a request did not fit under the token cap."""
    from misaka.core.platform import budget
    return not task_store.is_retry_stop(retry_stop) and budget.EXHAUSTED_MESSAGE in str(error or "")


COMPLETION_INSTRUCTIONS = """

---
## Completion
- When the work is complete, call `misaka_card_complete` with a concise summary, then end the turn. The system
  submits the card when that turn ends; do not write a submission file.
- A turn that ends without that call leaves the card running: that is how to answer a message from Last Order or
  report progress. A card whose contract names a deliverable cannot be completed until that file exists there.
- Put deliverables in the requested location: files written into the card's output directory are collected
  automatically.
- When the card asks for findings, record final evidence-backed findings and concrete uncertainties with
  `misaka_card_note`.
"""


@dataclass(frozen=True)
class CardFileScope:
    inputs: tuple[str, ...]
    output: str
    tools: tuple[str, ...]

    def allows_read(self, path):
        return Path(path) in map(Path, (*self.inputs, self.output))

    def readable_paths(self):
        return frozenset(map(Path, (*self.inputs, self.output)))


class InvalidLocalWork(ValueError):
    """The card's local work contract or evidence could not be verified."""


def _local_work_record(con, task) -> tuple[LocalWork | dict | None, str | None]:
    from misaka.core.platform import cards

    task_id, workspace = task["id"], task["workspace"]
    created = task_store.latest_payload(con, task_id, "created")
    try:
        recorded = json.loads(created) if created is not None else {}
    except (TypeError, ValueError) as error:
        raise InvalidLocalWork(f"Card {task_id}: its created event is unreadable.") from error
    if not isinstance(recorded, dict):
        raise InvalidLocalWork(f"Card {task_id}: its created event is invalid.")
    authoritative = "local_work" in recorded
    if authoritative and recorded["local_work"] is None:
        return None, None
    owner, context = owners.card(con, task_id) if not authoritative else (None, None)
    requires_mirror = authoritative or (owner is not None and owner.requires_card_file(context))
    if not workspace:
        if requires_mirror:
            raise InvalidLocalWork(f"Card {task_id}: local work requires a project folder.")
        return None, None
    path = Path(cards.card_path(workspace, task_id))
    try:
        regular = path.resolve() == path and path.is_file()
    except (OSError, RuntimeError, ValueError):
        regular = False
    card = cards.try_read(str(path)) if regular else None
    if card is None:
        if requires_mirror or path.exists():
            raise InvalidLocalWork(f"Card {task_id}: its local work mirror could not be read.")
        return None, None
    mirror = card["fields"].get("local_work")
    if mirror is None and not authoritative:
        return None, None
    try:
        name = contract_deliverable({"body": card["body"]})
        contract_data = recorded["local_work"] if authoritative else mirror
        expected = LocalWork.model_validate(contract_data)
        if (card["fields"].get("id") != task_id
                or (authoritative and LocalWork.model_validate(mirror) != expected)
                or name != contract_deliverable(task)
                or (authoritative and name != recorded.get("local_deliverable"))):
            raise ValueError("the card file and the Board disagree")
        if authoritative:
            root = Path(workspace).resolve(strict=True)
            if tuple(map(Path, expected.resolve_inputs(workspace))) != tuple(root / item for item in expected.input_paths):
                raise ValueError("a declared input now points to a different file")
    except (OSError, RuntimeError, ValueError) as error:
        raise InvalidLocalWork(f"Card {task_id}: its local work mirror does not match the Board. {error}") from error
    return expected, name


def load_card_file_scope(con, task):
    """Read the Board contract for submission, evidence and bundle consumers."""
    local_work, name = _local_work_record(con, task)
    return card_file_scope({**dict(task), "_local_work": local_work, "_local_deliverable": name}, task["workspace"])


def card_file_scope(task, workspace):
    """Resolve the Board's local-work contract anew when a native card session opens."""
    if reason := task.get("_local_work_error"):
        raise InvalidLocalWork(reason)
    local_work = task.get("_local_work")
    if local_work is None:
        return None
    try:
        contract = local_work if isinstance(local_work, LocalWork) else LocalWork.model_validate(local_work)
        inputs = contract.resolve_inputs(workspace)
        name = local_deliverable(task.get("_local_deliverable") or contract_deliverable(task))
        if not task.get("output_dir"):
            raise ValueError("Local work requires a card output directory.")
        output = local_output(workspace, task["output_dir"], name, inputs)
    except (OSError, RuntimeError, ValueError) as error:
        raise InvalidLocalWork(str(error)) from error
    return CardFileScope(inputs, str(output), contract.tool_names())


class IncompleteSubmission(ValueError):
    """The turn ended without what the card's kind requires; the model can supply it."""


_DELIVERABLE_CLAUSE = re.compile(r"^##[ \t]+deliverable[ \t]*\r?$", re.MULTILINE | re.IGNORECASE)


def _card_field(task, key):
    """A card row (``sqlite3.Row``) or a plain dict: rows have no ``get``."""
    try:
        return task[key]
    except (KeyError, IndexError, TypeError):
        return None


def card_trace(con, task, *, attempt_id=None):
    """Bind this worker to its card owner's trace scope."""
    card_id = _card_field(task, "id")
    if con is None or not card_id:
        return contextlib.nullcontext()

    try:
        if name := _card_field(task, "_owner"):
            owner, context = owners.named(name), _card_field(task, "_owner_context")
        else:
            owner, context = owners.card(con, card_id)
        if owner is not None and context is not None:
            return owner.card_trace(con, context, card_id=card_id, generation=_card_field(task, "generation"),
                                    attempt_id=attempt_id or _card_field(task, "current_run_id"))
    except sqlite3.Error:
        logger.warning("Card trace is incomplete: the owning run could not be read")
    return contextlib.nullcontext()


def load_card_trace(board, task, *, attempt_id=None):
    """Resolve trace settings in a standalone card process before its session opens."""
    try:
        with contextlib.closing(task_store.connect(board)) as con:
            row = task_store.get(con, task) if isinstance(task, str) else task
            if row is not None:
                return card_trace(con, row, attempt_id=attempt_id)
    except sqlite3.Error:
        logger.warning("Card trace is incomplete: the board could not be opened")
    return contextlib.nullcontext()


def contract_deliverable(task):
    """The file the card's contract names under ``## deliverable``, or None for a card without one."""
    from misaka.core.network.card_contract import split_deliverable

    body = str(_card_field(task, "body") or "")
    matches = list(_DELIVERABLE_CLAUSE.finditer(body))
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("Invalid deliverable: the card has multiple deliverable sections.")
    section = re.split(r"^##[ \t]+", body[matches[0].end():], maxsplit=1, flags=re.MULTILINE)[0]
    return split_deliverable(section)[0]


COMPLETION_EVENT = "completion_declared"


def claim_env(task_id):
    """``(generation, claim_lock)`` this process holds on ``task_id``, or ``(None, None)``.

    Whoever claimed the card -- the daemon for a pane, the dispatcher, a Last Order's Sister
    runtime -- hands the claim to the process doing the work through these variables, and to
    that process's own helpers (an ally's MCP bridge) the same way."""
    owner = os.environ.get("MISAKA_SISTER_OWNER_TASK_ID") or os.environ.get("MISAKA_USAGE_TASK_ID")
    generation = (os.environ.get("MISAKA_SISTER_OWNER_GENERATION")
                  or os.environ.get("MISAKA_USAGE_GENERATION"))
    claim_lock = (os.environ.get("MISAKA_SISTER_OWNER_CLAIM_LOCK")
                  or os.environ.get("MISAKA_USAGE_CLAIM_LOCK"))
    if owner != task_id or not generation or not claim_lock:
        return None, None
    try:
        return int(generation), claim_lock
    except ValueError:
        return None, None


CONSULT_RUN_ENV, CONSULT_LOCK_ENV = "MISAKA_CONSULT_RUN", "MISAKA_CONSULT_LOCK"


def consult_env(task_id):
    """``(generation, run_id, lock)`` of the consultation this process was started to answer
    (``tasks.start_consultation``), or ``(None, None, None)``. The daemon hands it over as it
    hands a claim; the card's generation is the one being consulted, and stays."""
    owner = os.environ.get("MISAKA_USAGE_TASK_ID")
    generation = os.environ.get("MISAKA_USAGE_GENERATION")
    run_id, lock = os.environ.get(CONSULT_RUN_ENV), os.environ.get(CONSULT_LOCK_ENV)
    if owner != task_id or not generation or not run_id or not lock:
        return None, None, None
    try:
        return int(generation), run_id, lock
    except ValueError:
        return None, None, None


def attempt_env(task_id):
    """``(generation, claim_lock)`` this process works ``task_id`` under: its claim, or for a
    consultation the consulted generation with no claim (``claim_lock`` None)."""
    generation, claim_lock = claim_env(task_id)
    if generation is not None:
        return generation, claim_lock
    return consult_env(task_id)[0], None


def owned_card(con, task_id, generation, claim_lock):
    """The running card this attempt still owns, its lease renewed; None once it is not."""
    row = task_store.get(con, task_id)
    if (generation is None or row is None or row["status"] != "running"
            or int(row["generation"]) != generation or row["claim_lock"] != claim_lock):
        return None
    if not task_store.heartbeat(con, task_id, claim_lock, generation=generation, ttl_seconds=1800):
        return None
    return row


def declare_completion(con, row, summary):
    """Record that this attempt's work is done. The host submits it when the turn ends: a
    Sister's session at ``agent_settled``, an ally's runner after its ACP turn. A board event,
    so a declaration made in another process (an ally's MCP bridge) reaches the host too."""
    if not task_store.add_event(con, row["id"], COMPLETION_EVENT, {"summary": summary, "claim_lock": row["claim_lock"]},
                                generation=row["generation"], claim_lock=row["claim_lock"]):
        raise ValueError("Card ownership changed before its completion was recorded.")


def attempt_payload(con, row, kind):
    """What this attempt of the card recorded under ``kind``, or None. A card sent back to ready --
    a retry, a dead worker reclaimed, a reviewer asking for changes -- keeps its generation, so an
    event of the generation can be an earlier attempt's: only one stamped with this attempt's claim
    lock counts. Before, the next attempt submitted with the last one's summary (0.18.10 sweep)."""
    raw = task_store.latest_payload(con, row["id"], kind, generation=row["generation"])
    try:
        value = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    return value if row["claim_lock"] is None or value.get("claim_lock") == row["claim_lock"] else None


def declared_completion(con, row):
    """The summary this attempt declared with ``misaka_card_complete``, or None."""
    value = attempt_payload(con, row, COMPLETION_EVENT)
    return str(value.get("summary") or "") if value is not None else None


def missing_deliverable(task):
    """The contract deliverable that is not yet a non-empty file under the card's output
    directory, or None when the card has no contract deliverable or it is in place.

    A turn that ends in plain text used to complete the card whatever it had produced
    (2026-09-18, B27): every note Last Order sent a running Sister -- "continue", "not
    approved, rework", a side errand -- ended a turn, and the turn ended the card, deliverable
    or not, even when the Sister had just written "not submitting yet". The contract names
    the file; until it exists the card is not done, whatever the turn said."""
    try:
        name = contract_deliverable(task)
    except ValueError as error:
        return str(error)
    return None if name is None or deliverable_path(task, name) else name


def unsettled_reason(task, refused=None):
    """Why an attempt told once that its card is still running ended unsettled when it went idle
    again (a Sister's ``todo.TodoPart._watch_idle``, an ally's ``Attempt.idle``). The next
    attempt reads it in its contract (``card_prompt``)."""
    reason = ("the turn after the notice that the card was still running ended again without "
              "`misaka_card_complete`, and nothing was left to wake the session")
    if missing := missing_deliverable(task):
        reason += f"; the deliverable `{missing}` is not under `{task['output_dir']}`"
    if refused:
        reason += f"; `misaka_card_complete` last answered: {refused}"
    return reason


def deliverable_path(task, name):
    """The delivered file for contract name ``name`` under the card's output directory, or None."""
    output_dir = _card_field(task, "output_dir")
    if not output_dir:
        return None
    try:
        root = Path(output_dir).resolve(strict=True)
        workspace = _card_field(task, "workspace")
        if workspace:
            root.relative_to(Path(workspace).resolve(strict=True))
        path = (root / name).resolve(strict=True)
        path.relative_to(root)
        if path.is_file() and path.stat().st_size > 0:
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def card_handoffs(con, task):
    """What the card's finished dependencies delivered: id, title, summary, artifacts.

    A card that ``needs`` others starts only once they are done, and their results are the
    reason it exists; without this the Sister had to know to go and look. Only the latest
    generation's submission counts, the one the parent's ``done`` stands on.
    """
    out = []
    for parent_id in task_store.parent_ids(con, task["id"]):
        parent = task_store.get(con, parent_id)
        if parent is None:
            continue
        try:
            submitted = json.loads(task_store.latest_payload(
                con, parent_id, "submitted", generation=parent["generation"]) or "{}")
        except (TypeError, ValueError):
            submitted = {}
        if not isinstance(submitted, dict) or not submitted.get("summary"):
            continue
        out.append({"id": parent_id, "title": parent["title"],
                    "summary": str(submitted["summary"]),
                    "artifacts": [str(a) for a in submitted.get("artifacts") or []]})
    return out


_MATERIAL_TITLE_CHARS = 200
_MATERIALS_LIMIT = 40


def _download_dir_name():
    from misaka.core.tools.path_utils import DOWNLOAD_DIR_NAME
    return DOWNLOAD_DIR_NAME


def materials_on_hand(workspace):
    """What is already downloaded into the workspace, as a prompt section -- so a Sister reads
    it instead of fetching it again: every file under downloads/, a saved page with the URL and
    title it came from, and the corpus document ID when a download was indexed on arrival.
    Returns "" when there is nothing to show."""
    if not workspace:
        return ""
    from misaka.core.web.evidence import read_provenance
    root = os.path.join(workspace, _download_dir_name())
    if not os.path.isdir(root):
        return ""
    doc_ids = {}
    with contextlib.suppress(Exception):
        from misaka.core.documents import index as corpus
        for doc in corpus.docs(workspace=workspace):
            for source in [doc.get("orig_path"), *(doc.get("paths") or [])]:
                if source:
                    doc_ids[os.path.realpath(source)] = doc["doc_id"]
    files = []
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            if name.startswith(".") or name.endswith(".part"):
                continue
            files.append(os.path.join(base, name))
    if not files:
        return ""
    lines = []
    for path in files[:_MATERIALS_LIMIT]:
        relative = posix_relpath(path, workspace)
        line = f"- `{relative}`"
        if path.endswith(".md"):
            try:
                provenance = read_provenance(path)
            except (OSError, UnicodeError):
                provenance = {}
            url = (provenance.get("source_url") or provenance.get("requested_url")
                   or provenance.get("final_url") or provenance.get("url"))
            if url:
                line += f" ← {url}"
            if provenance.get("title"):
                title = " ".join(str(provenance["title"]).split())
                line += f' "{title[:_MATERIAL_TITLE_CHARS]}"'
        doc_id = doc_ids.get(os.path.realpath(path))
        if doc_id:
            line += f" (doc {doc_id})"
        lines.append(line)
    if len(files) > _MATERIALS_LIMIT:
        lines.append(f"- … and {len(files) - _MATERIALS_LIMIT} more under `{_download_dir_name()}/`")
    lines = [untrusted("materials", "\n".join(lines))]
    lines.append("This material list is a snapshot. Reuse relevant items; check the current workspace "
                 "or an available document index when you need to discover additional or newer material.")
    return "\n".join(lines)


def card_extras(con, task, cfg=None, *, include_materials=True):
    """A workflow's context and the materials on hand, shared by every card entry point.

    Who else is on the board reaches a session through its system prompt's routing catalog,
    never through the task body. Restore paths can skip materials they will not publish,
    avoiding unrelated filesystem reads.
    """
    extras = {"_owner_context": None, "_owner": None, "_materials": "", "_session_overrides": {}}
    with contextlib.suppress(Exception):
        owner, context = owners.card(con, task["id"])
        if owner is not None:
            extras["_owner_context"], extras["_owner"] = context, owner.name
            extras["_session_overrides"] = owner.session_overrides(con, context)
    if (extras["_owner"] and (rebuild := getattr(owner, "resumed_contract", None))
            and (prompt := rebuild(con, dict(task), context))):
        extras["body"] = prompt
    if "output_dir" in dict(task):
        try:
            local_work, name = _local_work_record(con, task)
        except InvalidLocalWork as error:
            extras["_local_work_error"] = str(error)
        else:
            if local_work is not None:
                # Card extras can cross a process boundary and use a dictionary payload.
                if isinstance(local_work, LocalWork):
                    local_work = local_work.model_dump()
                extras.update(_local_work=local_work, _local_deliverable=name)
    if include_materials and "_local_work" not in extras and "_local_work_error" not in extras:
        extras["_materials"] = materials_on_hand(task["workspace"])
    return extras


def _delivers_there(task):
    """Whether the card is told about its output folder: a workflow's cards are, and so is a card whose
    contract names a file. Any other card works in the project, and a folder it never asked for would
    only draw its new files away from where they belong."""
    if task["output_dir"] != task_store.card_output_dir(task["workspace"], task["id"]):
        return True
    try:
        return contract_deliverable(task) is not None
    except ValueError:
        return True


def card_prompt(task, *, file_scope=None):
    """Build the durable card contract shared by foreground and Sister runtimes."""
    body = task.get("body") or task.get("title") or ""
    if review_feedback := task.get("review_feedback"):
        body = (
            "⚠️ Independent reviewer requested changes. Address each item and resubmit:\n"
            + str(review_feedback) + "\n\n---\n\n" + body
        )
    if handoffs := task.get("_handoffs"):
        sections = []
        for item in handoffs:
            section = f"### {item['id']} {item['title']}\n{item['summary']}"
            if item.get("artifacts"):
                section += "\nArtifacts: " + ", ".join(f"`{a}`" for a in item["artifacts"])
            sections.append(section)
        body += ("\n\n## Handoff from parent cards\n"
                 "This card waited for these cards; their results are its starting point.\n\n"
                 + "\n\n".join(sections))
    if not file_scope and (attachments := task.get("_attachments")):
        lines = []
        for item in attachments:
            target = item.get("path") or item.get("source") or item.get("name")
            lines.append(f"- Attachment: `{target}`")
        body += "\n\n## Task attachments\n" + "\n".join(lines)
    if not file_scope and (materials := task.get("_materials")):
        body += "\n\n## Materials already in this workspace\n" + materials
    if file_scope:
        body += "\n\n## Local input files\n" + "\n".join(f"- `{path}`" for path in file_scope.inputs)
        if any(Path(path).suffix.lower() == ".pdf" for path in file_scope.inputs):
            body += ("\nFor PDF files, read returns the embedded text with [PDF page N] labels. "
                     "Offset and limit count lines, not pages. Keep printed page numbers distinct. "
                     "If the text layer is absent, record the limitation and ask for a transcript.")
        body += f"\n\n## Deliverable location\n`{file_scope.output}`"
        if deliverable_path(task, Path(file_scope.output).name):
            body += "\nThis deliverable already exists. Read and verify it before rewriting it."
    elif (output_dir := task.get("output_dir")) and _delivers_there(task):
        body += (
            "\n\n## Deliverable location\n"
            f"Write every new deliverable under `{output_dir}`. Files there are recorded automatically.\n"
            "The project's searchable documents take what stands directly in that folder or under its "
            "`sources/` and `reports/`, and PDF, DjVu, EPUB and Office files anywhere in it. Put a transcription "
            "or reading report others should find under `reports/`, and working files in any other folder."
        )
    if failure := task.get("last_failure_error"):
        finish = ("by itself" if file_scope else "and end this turn with the plain-text summary")
        body += (
            "\n\n## Previous attempt\n"
            f"The previous attempt on this card failed: {failure}\n"
            f"Consecutive failures so far: {int(task.get('consecutive_failures') or 0)} of "
            f"{task_store.FAILURE_LIMIT} allowed. If the work is already complete, verify it, call "
            f"`misaka_card_complete` {finish}. A session that ends without that call "
            "counts as another failure regardless of what it did."
        )
    owner = owners.named(task.get("_owner"))
    if owner and owner.inline_submission(task.get("_owner_context") or {}) and not task.get("beast") and not file_scope:
        return body + ("\n\n## Completion\nSubmit your cited prose directly with misaka_card_complete(text=...). "
                       "If you already wrote the file, pass summary instead. Call it alone.")
    if file_scope:
        return body + ("\n\n## Completion\nUse the named input files and write the exact deliverable. "
                       "Separate evidence notes via `misaka_card_note` are optional. "
                       "When finished, call `misaka_card_complete` by itself with a concise summary. "
                       "The runtime submits the card from that call.")
    prompt = body + COMPLETION_INSTRUCTIONS
    if task.get("beast"):
        from misaka.core.platform import budget as _b

        prompt += _b.BEAST_SUFFIX
    return prompt


def _contract_artifact(task, root):
    """The contract deliverable, as the card's product whether or not this attempt rewrote it. A
    card reopened to declare again left an unchanged deliverable out of its submission -- only
    files changed since the attempt's baseline were listed -- and the run lost the file's
    registration (2026-09-27, a divergence review after a resume)."""
    try:
        name = contract_deliverable(task)
    except ValueError:
        return None
    path = deliverable_path(task, name) if name else None
    return _artifact(root, posix_relpath(path, root)) if path else None


def _artifact(root, value):
    """Return one existing workspace-relative regular file, else ``None``."""
    if not isinstance(value, str) or not value or "\0" in value or len(value) > MAX_ARTIFACT_PATH_CHARS:
        return None
    posix, windows = PurePosixPath(value), PureWindowsPath(value)
    if posix.is_absolute() or windows.drive or windows.root or ".." in posix.parts or ".." in windows.parts:
        return None
    try:
        path = (root / value).resolve(strict=True)
        path.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    return posix_relpath(path, root) if path.is_file() else None


def _output_files(root, workspace):
    """Workspace-relative files under ``root``, nested ones included; hidden entries and the
    board's own folders are not deliverables."""
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in ("cards", "node_modules"))
        out.extend(posix_relpath(os.path.join(base, name), workspace)
                   for name in sorted(files) if not name.startswith("."))
    return out


def _output_snapshot(task, root):
    """Current deliverables keyed by a revision stronger than mtime alone."""
    output_dir = task.get("output_dir")
    if not output_dir:
        return {}
    from misaka.utils.paths import getFileRevision

    output = Path(output_dir).resolve()
    output.relative_to(root)
    if not output.is_dir():
        return {}
    snapshot = {}
    for value in _output_files(str(output), str(root)):
        relative = _artifact(root, value)
        revision = getFileRevision(str(root / relative)) if relative else None
        if revision is not None:
            snapshot[relative] = list(revision)
    return snapshot


def _scoped_snapshot(scope, root):
    import stat

    from misaka.utils.paths import file_revision_from_stat

    try:
        target = Path(scope.output)
        if target.resolve() != target:
            raise InvalidLocalWork(f"Local work deliverable moved to a different path: {target}")
        info = target.lstat()
    except FileNotFoundError:
        return {}
    if not stat.S_ISREG(info.st_mode):
        return {}
    return {posix_relpath(target, root): list(file_revision_from_stat(info))}


def scoped_artifacts(con, task, artifacts, *, scope=None):
    """A bounded card publishes its exact deliverable as its sole artifact."""
    if scope is None:
        scope = load_card_file_scope(con, task)
    if scope is None:
        return artifacts
    relative = posix_relpath(scope.output, task["workspace"])
    return [relative] if any(value == relative for value in artifacts or ()) else []


def _scoped_source(path, root, scope):
    from misaka.core.documents.workspace import project_file

    for base in (root, Path(scope.output).parent):
        candidate = base / path
        if not candidate.is_relative_to(root) or ".." in candidate.parts:
            continue
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            continue
        if not scope.allows_read(resolved):
            continue
        real = project_file(resolved, str(root))
        if real is not None:
            return posix_relpath(real, root)
    return None


def scoped_findings(con, task, findings, *, scope=None):
    """Validate every evidence locator before recording or ingesting a bounded card's findings."""
    if scope is None:
        scope = load_card_file_scope(con, task)
    if scope is None:
        return findings
    from misaka.core.documents.workspace import doc_source
    from misaka.core.web.evidence import saved_page_url_key, saved_pages

    root = Path(task["workspace"]).resolve(strict=True)
    pages = None
    checked = []
    for finding in findings:
        try:
            finding = Finding.model_validate(finding).model_dump(exclude_none=True)
        except ValueError as error:
            raise InvalidLocalWork(f"Invalid local work finding: {error}") from error
        source = finding.get("source_file")
        doc_id = finding.get("doc_id")
        if doc_id and not scope.allows_read(doc_source(doc_id, root) or ""):
            raise InvalidLocalWork(f"Document {doc_id!r} does not resolve to a declared local input or the deliverable.")
        if source and source.startswith("doc:"):
            if not scope.allows_read(doc_source(source[4:].split("#", 1)[0], root) or ""):
                raise InvalidLocalWork(f"Evidence {source!r} does not resolve to a declared local input or the deliverable.")
        elif source and source.startswith(("http://", "https://")):
            if pages is None:
                pages, _titles = saved_pages(str(root), allowed=scope.readable_paths())
            if not scope.allows_read(pages.get(saved_page_url_key(source)) or ""):
                raise InvalidLocalWork(f"Evidence {source!r} does not resolve to a declared local input or the deliverable.")
        elif source:
            from misaka.core.documents.line_ranges import split_lines
            name, _span = split_lines(source)
            resolved = _scoped_source(name, root, scope)
            if resolved is None:
                raise InvalidLocalWork(f"Evidence {source!r} does not resolve to a declared local input or the deliverable.")
            finding = {**finding, "source_file": resolved + source[len(name):]}
        checked.append(finding)
    return checked


def _source_artifact(root, output_dir, value, artifacts):
    """Resolve evidence aliases only to files already collected for this card."""
    if path := _artifact(root, value):
        return path
    if not isinstance(value, str) or not value or len(value) > MAX_ARTIFACT_PATH_CHARS:
        return None
    if ".." in PurePosixPath(value).parts or ".." in PureWindowsPath(value).parts:
        return None
    candidate = Path(value)
    if not candidate.is_absolute():
        if not output_dir:
            return None
        candidate = Path(output_dir) / candidate
    try:
        relative = candidate.resolve(strict=True).relative_to(root).as_posix()
    except (OSError, RuntimeError, ValueError):
        return None
    return relative if relative in artifacts else None


def record_output_baseline(con, task):
    """Freeze output_dir once per generation, before its first model turn."""
    task = dict(task)
    if not task.get("output_dir") or con.execute(
        "SELECT 1 FROM events WHERE task_id=? AND kind='artifact_baseline' "
        "AND generation=? LIMIT 1",
        (task["id"], task["generation"]),
    ).fetchone():
        return
    root = Path(task["workspace"]).resolve(strict=True)
    scope = load_card_file_scope(con, task)
    task_store.add_event(
        con,
        task["id"],
        "artifact_baseline",
        {"files": _output_snapshot(task, root) if scope is None else _scoped_snapshot(scope, root)},
        generation=task["generation"],
        claim_lock=task["claim_lock"],
    )


def build_submission(con, task, summary):
    """Build the system-owned submission for one completed Sister run."""
    task = dict(task)
    root = Path(task["workspace"]).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("card workspace is not a directory")

    scope = load_card_file_scope(con, task)
    artifacts = []
    output_dir = task.get("output_dir")
    if output_dir:
        current = _output_snapshot(task, root) if scope is None else _scoped_snapshot(scope, root)
        baseline_row = con.execute(
            "SELECT payload FROM events WHERE task_id=? AND kind='artifact_baseline' "
            "AND generation=? ORDER BY id LIMIT 1",
            (task["id"], task["generation"]),
        ).fetchone()
        try:
            baseline = json.loads(baseline_row["payload"] or "{}").get("files")
        except (AttributeError, TypeError, ValueError):
            baseline = None
        if not isinstance(baseline, dict):
            raise ValueError("output directory baseline is missing for this generation")
        artifacts.extend(path for path, revision in current.items() if baseline.get(path) != revision)

    if scope is None:
        for event in con.execute(
            "SELECT payload FROM events WHERE task_id=? AND kind='artifact_written' "
            "AND generation=? ORDER BY id",
            (task["id"], task["generation"]),
        ):
            try:
                value = json.loads(event["payload"] or "{}").get("path")
            except (AttributeError, TypeError, ValueError):
                continue
            if path := _artifact(root, value):
                artifacts.append(path)
    if path := _contract_artifact(task, root):
        artifacts.append(path)

    findings, uncertain = [], []
    for event in con.execute(
        "SELECT payload FROM events WHERE task_id=? AND kind='card_evidence' "
        "AND generation=? ORDER BY id", (task["id"], task["generation"]),
    ):
        evidence = json.loads(event["payload"])
        findings.extend(Finding.model_validate(item, context={"stored": True}).model_dump(exclude_none=True)
                        for item in evidence.get("findings", []))
        uncertain.extend(evidence.get("uncertain", []))
    if scope is None:
        from misaka.core.documents.line_ranges import split_lines

        for finding in findings:
            source = finding.get("source_file") or ""
            name, span = split_lines(source)
            # A line reference to an original input must not become an output artifact.
            # Only expand a card-local alias if this generation collected that file.
            if span and _artifact(root, name):
                continue
            if path := _source_artifact(root, output_dir, name, artifacts):
                finding["source_file"] = path + source[len(name):]
                artifacts.append(path)
    else:
        findings = scoped_findings(con, task, findings, scope=scope)
        artifacts = scoped_artifacts(con, task, artifacts, scope=scope)

    submission = {
        "summary": str(summary or task.get("title") or "Task completed.").strip(),
        "artifacts": list(dict.fromkeys(artifacts)),
        "notes": "",
        "uncertain": uncertain,
        "findings": findings,
    }
    owner, context = owners.card(con, task["id"])
    if owner is not None:
        owner.submission(con, task, context, submission, lambda kind: attempt_payload(con, task, kind))
    return submission


def card_session_setup(task, workspace, profile_dir, provider, default_model):
    """Build the shared session configuration for headless and interactive cards."""
    model = profiles.explicit_model_override(profile_dir, task["model"])
    os.makedirs(workspace, exist_ok=True)
    state_dir = task_store.task_state_dir(task["id"])
    os.makedirs(state_dir, exist_ok=True)
    file_scope = card_file_scope(task, workspace)
    beast = file_scope is None and bool(task.get("beast"))
    prompt = card_prompt(task, file_scope=file_scope)

    role = profiles.role_of(profile_dir)
    from misaka.config import sessions as session_roots

    flags = ["--session-dir", session_roots.card_session_dir(task)]
    if model:
        flags += ["--model", model]
    sender = role.rsplit("/", 1)[-1]
    from misaka.core.wiring import SessionSpec, assemble, spec_overrides

    kind = "beast" if beast else "card"
    delegates = not profiles.is_last_order(profile_dir)
    if beast:
        if delegates:
            flags += ["-t", ",".join(MANAGEMENT_TOOLS)]
        else:
            flags += ["-nt"]
        flags.append("--no-mcp")
    elif file_scope is not None:
        flags += ["-t", ",".join(file_scope.tools), "--no-mcp"]
    assembly = assemble(SessionSpec(
        profile_dir=profile_dir,
        role=role,
        workspace=workspace,
        kind=kind,
        sender=sender,
        receive_messages=True,
        task_id=task.get("id"),
        tool_ceiling=(file_scope.tools if file_scope is not None
                      else MANAGEMENT_TOOLS if beast and delegates else None),
        card_file_scope=file_scope,
        workflow_context=bool(task.get("_owner_context")),
        overrides=spec_overrides(task.get("_session_overrides")),
    ))
    from misaka.config import identity
    for section in identity.base_prompt_sources(profile_dir, role):
        flags += ["--append-system-prompt", section]
    for owner in owners.registered():
        owner.configure_card_session(flags, assembly, task)
    return flags, assembly, prompt, role


def continue_flags(session_file, session_dir):
    """Engine flags that go on in a card's own conversation, or None when it has none: the newest
    transcript in its session folder -- after an in-pane fork the recorded path is the pre-fork
    line and the branched file is newer -- else the recorded one. One rule for a pane
    (``card_shell``) and a headless continuation (``run_card``)."""
    try:
        files = [os.path.join(session_dir, n) for n in os.listdir(session_dir) if n.endswith(".jsonl")]
    except OSError:
        files = []
    try:
        newest = max(files, key=os.path.getmtime) if files else None
    except OSError:
        newest = None
    if newest:
        return ["--session", newest]
    if session_file and os.path.isfile(session_file):
        return ["--session", session_file]
    return None


def run_card(
    task,
    workspace,
    profile_dir,
    provider,
    default_model,
    on_event,
    *,
    usage_db=None,
    usage_generation=None,
    usage_claim_lock=None,
    usage_token_cap=None,
    con=None,
):
    """Run one task card; its session lifecycle finalizes the board row."""
    task_id = task.get("id") if isinstance(task, dict) else None
    flags, assembly, prompt, role = card_session_setup(
        task, workspace, profile_dir, provider, default_model
    )
    if task.get("_say") is not None:
        from misaka.config import sessions as session_roots
        flags += continue_flags(task.get("session_file"), session_roots.card_session_dir(task)) or []
        prompt = task["_say"]
    from misaka.config import env as env_file

    env = {**env_file.role_overlay(profile_dir),
           "MISAKA_PROFILE_DIR": profile_dir,
           "MISAKA_WHO": role,
           "MISAKA_MCP_ROLE": role,
           "MISAKA_WORKSPACE": workspace,
           "MISAKA_TASK_OUTPUT_DIR": str(task.get("output_dir") or workspace)}
    if usage_db and task_id and usage_generation is not None:
        env.update({
            "MISAKA_USAGE_DB": str(usage_db),
            "MISAKA_USAGE_TASK_ID": str(task_id),
            "MISAKA_USAGE_GENERATION": str(usage_generation),
            "MISAKA_USAGE_TOKEN_CAP": str(int(usage_token_cap or 0)),
        })
        if usage_claim_lock:
            env["MISAKA_USAGE_CLAIM_LOCK"] = str(usage_claim_lock)
    if over_cap(usage_db, task_id, usage_token_cap):
        return {"ok": False, "reason": budget_cap_reason(), "exit_code": 0, "budget_stop": True}
    with card_trace(con, task):
        r = run_coro(run_session(flags, prompt, workspace, on_event=on_event, timeout=None,
                                 assembly=assembly, env=env))

    row = task_store.get(con, task_id) if con is not None and task_id else None
    if row is not None and row["status"] != "running":
        return {"ok": True, "settled": True, "exit_code": 0}
    reason = r["error"] or "session exited before the card was finalized"
    retry_stop = r.get("retry_stop")
    if stopped_at_cap(r.get("policy_error", r["error"]), retry_stop=retry_stop):
        return {"ok": False, "reason": reason, "exit_code": 0, "budget_stop": True}
    return {
        "ok": False,
        "reason": reason,
        "exit_code": 1 if r["error"] else 0,
        "stderr_tail": r["error"] or "",
        "retry_stop": retry_stop,
        **({"policy_reason": r["policy_error"]} if "policy_error" in r else {}),
    }
