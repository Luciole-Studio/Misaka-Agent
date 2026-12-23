"""What a research product rests on, gathered beside it.

Each research card's folder, each node's folder and the run's ``final/`` get two things once
their products are settled: a ``sources/`` folder holding the files those products cite, and a
``SOURCES.md`` saying what is there and why. A cited file is hard-linked from where it already
lives (``downloads/``, another node's folder) and copied only where a hard link is impossible;
the original never moves. Citations come from the ledger (each card's declared findings and
their locators) and from the ``## Sources`` lines and inline locators of the product text, and
they close over references: a conclusion that cites a card's output also gets that card's
sources; a final report that cites a node's conclusion gets that node's.

The bundle is derived state -- rebuilt on every call, never registered as an artifact, never
indexed. A rebuild removes only what the last one placed, so a file saved under ``sources/`` by
hand stays. Runs written before the research graph are left alone.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from misaka.core.documents import index as corpus
from misaka.core.documents.line_ranges import split_lines
from misaka.core.documents.workspace import SOURCE_DIRECTORY as SOURCES_DIR
from misaka.core.documents.workspace import SOURCE_MANIFEST as MANIFEST
from misaka.core.documents.workspace import document_file, project_file
from misaka.core.research import ledger, runs
from misaka.core.tools.path_utils import DOWNLOAD_DIR_NAME
from misaka.core.web import evidence
from misaka.utils.paths import posix_relpath

_SCAN_LIMIT = 4 * 1024 * 1024
_SCAN_SUFFIXES = (".md", ".markdown", ".txt", ".rst")
_NODE_SEEDS = ("synthesis",)
_RUN_SEEDS = ("final", "partial")
_STOP = r'''[^\s`'"<>\[\]()]'''
_SEG = r'''[^\s`'"<>\[\]()/]'''
_LOCATOR = re.compile(
    rf"(?<=[`<])(?:{DOWNLOAD_DIR_NAME}|{SOURCES_DIR}|nodes|final|cards)/[^`<>\n]+(?=[`>])"
    rf"|doc:[0-9a-f]{{8,64}}(?:#p\d+)?"
    rf"|https?://{_STOP}+"
    rf"|(?<![\w/.\-])(?:{DOWNLOAD_DIR_NAME}|{SOURCES_DIR}|nodes|final|cards)/{_STOP}+"
    rf"|(?<![\w:.])/(?:{_SEG}+/)+{_SEG}+"
    + (rf"|(?<![\w/\\.\-])(?:{DOWNLOAD_DIR_NAME}|{SOURCES_DIR}|nodes|final|cards)\\{_STOP}+"
       r'''|(?<![\w:.\\/])[A-Za-z]:[\\/](?:[^\s`'"<>\[\]()/\\]+[\\/])+[^\s`'"<>\[\]()/\\]+'''
       if os.name == "nt" else "")
)
_NOTE = ("Written by misaka when the products here were settled and rebuilt each time, so edit nothing in this "
         "file or in the files it lists under the sources folder. Each of those is a hard link to where it already "
         "lives in the project (a copy only where a hard link was not possible); the originals never move. "
         "Cite original project files, not this bundle's disposable sources paths.")
_PLACED = re.compile(r"^- `(?P<placed>[^`]+)` ← `(?P<source>[^`]+)`")


def _spellings(locator):
    """The ways a cited path may be meant, in order: as written; with a Markdown link's %-escapes
    decoded (downloads/my%20paper.pdf -- a file really named with a %20 is tried first); and, for a
    quoted span with words after the path (`downloads/a.pdf p. 3`), the path alone, as it was read
    before quoted spans were taken whole (0.18.9 sweep)."""
    found = [locator]
    name, span = split_lines(locator)
    if span:
        found.append(name)
    if "%" in name:
        found.append(urllib.parse.unquote(name))
    head = re.match(_STOP + "+", locator)
    if head:
        found.append(head.group(0).rstrip(".,;:!?*"))
    return [spelling for number, spelling in enumerate(found)
            if spelling and "\0" not in spelling and spelling not in found[:number]]


def locators_in(text):
    """Every source locator a text mentions, in order, once each: ``doc:<id>#p<n>``, URLs, paths
    under sources/, downloads/, nodes/, final/ or cards/, and absolute paths (which count only when they
    turn out to be inside the project)."""
    out = []
    for match in _LOCATOR.finditer(text or ""):
        token = match.group(0).rstrip(".,;:!?*")
        if token and token not in out:
            out.append(token)
    return out


def place(src, dst):
    """Put ``src`` at ``dst`` without moving it: a hard link, or a copy when the link is refused
    (another device, a filesystem without links). Returns True when it had to copy."""
    from misaka.core.research.scope import MARKER

    os.makedirs(os.path.dirname(dst), exist_ok=True)
    # A managed excerpt must remain a single-link file throughout the study.
    # Linking it into a card broke subsequent reads and revocation checks.
    excerpt = (os.path.basename(src) in ("sources.md", "planning.md")
               and os.path.isfile(os.path.join(os.path.dirname(src), MARKER)))
    if not excerpt:
        try:
            os.link(src, dst)
            return False
        except OSError as error:
            if (error.errno not in {errno.EXDEV, errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP}
                    and getattr(error, "winerror", None) not in (1, 5, 50)):
                raise
    out = open(dst, "xb")  # noqa: SIM115 - an existing target must stay outside failure cleanup
    try:
        with out, open(src, "rb") as source:
            shutil.copyfileobj(source, out)
        shutil.copystat(src, dst)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(dst)
        raise
    return True


def _clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class _Index:
    """What the project holds that a locator can point at: saved pages by URL, corpus documents
    by id, the title and URL of any file we know the provenance of, and which files each card's
    corpus links say it consulted."""

    def __init__(self, workspace):
        self.workspace = os.path.realpath(workspace)
        self._pages = None
        self.titles = {}
        self.docs = {}
        self.digests = {}
        self.consulted = {}
        try:
            docs = corpus.docs(workspace=self.workspace)
        except Exception:  # noqa: BLE001 - a corpus fault costs doc: resolution, not the bundle
            docs = []
        for doc in docs:
            real = document_file(doc, self.workspace)
            if not real:
                continue
            self.docs[str(doc.get("doc_id"))] = real
            self.titles.setdefault(real, (str(doc.get("title") or ""), ""))
            if doc.get("sha256"):
                self.digests[real] = str(doc["sha256"])
            for task_id in doc.get("task_ids") or []:
                self.consulted.setdefault(str(task_id), set()).add(real)

    @property
    def pages(self):
        if self._pages is None:
            self._pages, titles = evidence.saved_pages(self.workspace)
            self.titles.update(titles)
        return self._pages

    def provenance(self, real):
        path = Path(real)
        if path.parent == Path(self.workspace, DOWNLOAD_DIR_NAME, "pages") and path.suffix == ".md":
            meta = evidence.read_provenance(real)
            if meta:
                return (str(meta.get("title") or ""), str(meta.get("source_url") or meta.get("final_url") or ""))
        return self.titles.get(real, ("", ""))

    def file_inside(self, path):
        return project_file(path, self.workspace)

    def dir_inside(self, path):
        try:
            real = os.path.realpath(path)
        except ValueError:
            return None
        return real if os.path.isdir(real) and corpus.under(real, self.workspace) else None


@dataclass
class Source:
    real: str
    relative: str
    cited: list[str] = field(default_factory=list)
    placed: str | None = None
    copied: bool = False
    digest: str | None = None


class _Collector:
    """Walks citations from a card, a node or a document, closing over references."""

    def __init__(self, con, run, index):
        self.con, self.run, self.index = con, run, index
        self.sources = {}
        self.conflicts = set()
        self.unresolved = []
        self.unlocated = []
        self.folded = []
        self.consulted = set()
        self.seen = set()
        self.cards = {}
        self.scopes = {}
        self.scope_pages = {}
        self.nodes = {}
        for task in runs.tasks(con, run["id"]):
            if task["output_dir"]:
                self.cards[os.path.realpath(task["output_dir"])] = task
        self.digests = dict(index.digests)
        for row in runs.artifacts(con, run["id"]):
            real = os.path.realpath(row["path"])
            prior = self.digests.setdefault(real, row["sha256"])
            if row["kind"] == "task_output" and prior != row["sha256"]:
                # Re-indexing an edited file cannot ratify a different submitted version.
                self.conflicts.add(real)
        for node in runs.nodes(con, run["id"]):
            self.nodes[os.path.realpath(os.path.join(index.workspace, runs.node_dir(node["id"])))] = node

    def checked_digest(self, real):
        if self.index.file_inside(real) != real:
            raise ValueError("source is missing or outside the readable project material")
        actual = corpus.sha256_file(real)
        expected = self.digests.get(real)
        if real in self.conflicts or (expected and actual != expected):
            raise ValueError("source changed since its registered sha256; original evidence is unresolved")
        return actual

    def card_scope(self, task):
        from misaka.core.network import worker

        task_id = task["id"]
        if task_id not in self.scopes:
            try:
                scope = worker.load_card_file_scope(self.con, task)
            except worker.InvalidLocalWork as error:
                self.unresolved.append((task_id, str(error), ""))
                self.scopes[task_id] = (frozenset(), None)
            else:
                self.scopes[task_id] = (None, None) if scope is None else (
                    frozenset(map(Path, (*scope.inputs, scope.output))), Path(scope.output))
        return self.scopes[task_id]

    def _allowed(self, real, allowed):
        path = Path(real)
        if allowed is not None and path not in allowed:
            return False
        for parent in path.parents:
            task = self.cards.get(str(parent))
            if task is not None:
                scope, output = self.card_scope(task)
                return scope is None or path == output
        return True

    def cite(self, locator, by, bases, *, origin=None, allowed=None, expected=None, original_only=False):
        real, reason = self._resolve(locator, bases, allowed=allowed)
        if real is None:
            if reason and (locator, reason, by) not in self.unresolved:
                self.unresolved.append((locator, reason, by))
            return
        if original_only and not corpus.under(real, os.path.join(self.index.workspace, SOURCES_DIR)):
            return
        if expected and self.digests.setdefault(real, expected) != expected:
            self.conflicts.add(real)
        if real == origin:
            return real
        source = self.sources.get(real)
        if source is None:
            source = self.sources[real] = Source(real, posix_relpath(real, self.index.workspace))
        line = (f"as `{locator}` " if locator.startswith(("doc:", "http://", "https://")) else "") + by
        if line not in source.cited:
            source.cited.append(line)
        self.follow(real, allowed=allowed)
        return real

    def _resolve(self, locator, bases, *, allowed=None):
        if locator.startswith("doc:"):
            real = self.index.docs.get(locator[4:].split("#", 1)[0])
            reason = "not in this project's corpus"
        elif locator.startswith(("http://", "https://")):
            if allowed is None:
                pages = self.index.pages
            else:
                if allowed not in self.scope_pages:
                    self.scope_pages[allowed], _titles = evidence.saved_pages(self.index.workspace, allowed=allowed)
                pages = self.scope_pages[allowed]
            real = pages.get(evidence.saved_page_url_key(locator))
            reason = f"no saved copy under {DOWNLOAD_DIR_NAME}/"
        else:
            real = None
            reason = "" if os.path.isabs(locator) else "no such file in this project"
            for spelling in _spellings(locator):
                for base in ([""] if os.path.isabs(spelling) else bases):
                    candidate = os.path.join(base, spelling)
                    real = self.index.file_inside(candidate)
                    if real:
                        break
                    if self.index.dir_inside(candidate):
                        return None, ""
                if real:
                    break
        if real is None:
            return None, reason
        if not self._allowed(real, allowed):
            return None, "outside the card's local work scope"
        return real, ""

    def follow(self, real, *, allowed=None):
        """A cited card output brings that card's declared sources; a cited node product
        brings that node's."""
        for folder, task in self.cards.items():
            if real.startswith(folder + os.sep):
                self.card(task, allowed=allowed)
                return
        for folder, node in self.nodes.items():
            if real.startswith(folder + os.sep):
                self.node(node, allowed=allowed)
                return

    def scan(self, path, by, bases, *, allowed=None, originals_only=False):
        real = self.index.file_inside(path)
        if not real or not self._allowed(real, allowed) or not real.lower().endswith(_SCAN_SUFFIXES):
            return
        try:
            self.checked_digest(real)
            if os.path.getsize(real) > _SCAN_LIMIT:
                return
            with open(real, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except (OSError, ValueError) as error:
            self.unresolved.append((posix_relpath(real, self.index.workspace), str(error), by))
            return
        for locator in locators_in(text):
            if originals_only:
                # A shortened final report may no longer name this card. Carry only its
                # explicit project-source references across, within the original read scope.
                if not locator.replace("\\", "/").startswith(SOURCES_DIR + "/"):
                    continue
                if any(".." in Path(name).parts for name in _spellings(locator)):
                    continue
                self.cite(locator, by, [self.index.workspace], origin=real, allowed=allowed,
                          original_only=True)
            else:
                self.cite(locator, by, [*bases, os.path.dirname(real)], origin=real, allowed=allowed)

    def card(self, task, *, allowed=None):
        scope, output = self.card_scope(task)
        if scope is not None:
            allowed = scope if allowed is None else scope & allowed
        visit = ("card", task["id"], allowed)
        if visit in self.seen or (allowed is not None and not allowed):
            return
        self.seen.add(visit)
        bases = [self.index.workspace, *([task["output_dir"]] if task["output_dir"] else [])]
        for finding in ledger.findings(self.con, self.run["id"], task_id=task["id"]):
            by = f'by [{task["id"]}] "{_clip(finding["text"], 100)}" ({finding["claim_type"]})'
            for claim in ledger.claims(self.con, finding["id"]):
                if claim["source_file"]:
                    quote = f' — "{_clip(claim["quote"], 100)}"' if claim["quote"] else ""
                    real = self.cite(claim["source_file"], by + quote, bases, allowed=allowed,
                                     expected=claim["evidence_sha"])
                    if allowed is None or real is not None:
                        where = ledger.locate(claim, self.index.workspace)
                        if where and not where.startswith("located"):
                            self.unlocated.append((claim["source_file"], where, by + quote))
                        if where and where.startswith("located") and "[kana-folded match" in where:
                            # Folded matches away from their cited page are already listed (and
                            # labelled) under Quotations not where they are cited.
                            self.folded.append((claim["source_file"], where, by + quote))
        for row in runs.artifacts(self.con, self.run["id"], task_id=task["id"]):
            if scope is None or Path(row["path"]) == output:
                self.scan(row["path"], f"in `{posix_relpath(row['path'], self.index.workspace)}`", bases, allowed=allowed)
        self.consulted |= self.consulted_by(task, allowed=allowed)

    def declared_materials(self, task):
        """Keep original project materials even when the final author omits a card output link."""
        allowed, output = self.card_scope(task)
        if allowed is not None and not allowed:
            return
        if task["status"] == "done":
            for row in runs.artifacts(self.con, self.run["id"], task_id=task["id"], kind="task_output"):
                if allowed is None or Path(row["path"]) == output:
                    self.scan(row["path"], f'by [{task["id"]}] submitted material {row["id"]}',
                              [self.index.workspace], allowed=allowed, originals_only=True)
        for finding in ledger.findings(self.con, self.run["id"], task_id=task["id"]):
            for claim in ledger.claims(self.con, finding["id"]):
                locator = claim["source_file"]
                if locator.replace("\\", "/").startswith(SOURCES_DIR + "/") or locator.startswith("doc:"):
                    self.cite(locator, f'by [{task["id"]}] finding {finding["id"]}', [self.index.workspace],
                              allowed=allowed, expected=claim["evidence_sha"])

    def consulted_by(self, task, *, allowed=None):
        """Files a card looked at, whether or not it cited them: what its sessions fetched,
        downloaded, read or opened through the document tools, the corpus documents linked to
        it, and the downloads it declared as written."""
        out = set(self.index.consulted.get(task["id"], ()))
        for event in self.con.execute(
            "SELECT payload FROM events WHERE task_id=? AND kind='artifact_written' ORDER BY id", (task["id"],),
        ):
            try:
                rel = json.loads(event["payload"] or "{}").get("path")
            except (TypeError, ValueError):
                continue
            if isinstance(rel, str) and rel.split("/")[0] == DOWNLOAD_DIR_NAME:
                real = self.index.file_inside(os.path.join(self.index.workspace, rel))
                if real:
                    out.add(real)
        sessions = [row["session_file"] for row in self.con.execute(
            "SELECT session_file FROM task_runs WHERE task_id=? AND session_file IS NOT NULL ORDER BY started_at",
            (task["id"],))]
        current = self.con.execute("SELECT session_file FROM tasks WHERE id=?", (task["id"],)).fetchone()
        if current and current["session_file"]:
            sessions.append(current["session_file"])
        for session_file in dict.fromkeys(sessions):
            out |= consulted_in_session(session_file, self.index)
        scope, _output = self.card_scope(task)
        if scope is not None:
            allowed = scope if allowed is None else scope & allowed
        return {real for real in out if self._allowed(real, allowed)}

    def node(self, node, *, allowed=None):
        visit = ("node", node["id"], allowed)
        if visit in self.seen:
            return
        self.seen.add(visit)
        for row in _node_products(self.con, self.run, node, self.index):
            if row["kind"] in _NODE_SEEDS:
                self.scan(row["path"], f"in `{posix_relpath(row['path'], self.index.workspace)}`",
                          [self.index.workspace], allowed=allowed)
        for task in runs.tasks(self.con, self.run["id"], node_id=node["id"]):
            self.card(task, allowed=allowed)


_READ_TOOLS = ("read",)
_DOC_TOOLS = ("doc_outline", "doc_read", "doc_find", "doc_verify", "doc_page_image")
_SAVING_TOOLS = ("web_fetch", "web_extract", "download_file")


def consulted_in_session(session_file, index):
    """Files a session actually opened: paths read with ``read``, documents opened through the
    document tools (by id, via the corpus), and pages or files the web tools saved. Read from the
    session's tool calls and tool results; nothing else in the transcript is looked at."""
    out = set()

    def keep(value):
        if not isinstance(value, str) or not value:
            return
        real = index.file_inside(value if os.path.isabs(value) else os.path.join(index.workspace, value))
        if real:
            out.add(real)

    try:
        from misaka.core.session_history import read_bytes
        lines = read_bytes(session_file).decode("utf-8").split("\n")
    except (OSError, TypeError, ValueError):
        return out
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        message = entry.get("message") if isinstance(entry, dict) else None
        if not isinstance(message, dict):
            continue
        if message.get("role") == "assistant" and isinstance(message.get("content"), list):
            for block in message["content"]:
                if not isinstance(block, dict) or block.get("type") != "toolCall":
                    continue
                arguments = block.get("arguments") if isinstance(block.get("arguments"), dict) else {}
                if block.get("name") in _READ_TOOLS:
                    keep(arguments.get("path"))
                elif block.get("name") in _DOC_TOOLS:
                    real = index.docs.get(str(arguments.get("doc_id") or ""))
                    if real:
                        out.add(real)
        elif message.get("role") == "toolResult" and message.get("toolName") in _SAVING_TOOLS:
            details = message.get("details") if isinstance(message.get("details"), dict) else {}
            keep(details.get("saved_path"))
            keep(details.get("path"))
            for value in (details.get("saved_paths") or []):
                keep(value)
    return out


def _node_products(con, run, node, index):
    """The node's own registered files: under its folder, not under one of its cards."""
    folder = os.path.join(index.workspace, runs.node_dir(node["id"]))
    cards = os.path.join(folder, "cards") + os.sep
    return [row for row in runs.artifacts(con, run["id"], branch_id=node["id"])
            if (real := os.path.realpath(row["path"])).startswith(folder + os.sep) and not real.startswith(cards)]


def _placed_name(relative, taken):
    """Where a source goes under sources/: the last two levels of its project path, minus the
    downloads/ or nodes/ prefix (``downloads/pages/0c4b.md`` -> ``pages/0c4b.md``,
    ``nodes/b_1/cards/t_1/out.md`` -> ``t_1/out.md``), disambiguated when two collide."""
    parts = relative.split("/")
    if parts[0] in (DOWNLOAD_DIR_NAME, "nodes") and len(parts) > 1:
        parts = parts[1:]
    name = "/".join(parts[-2:])
    if name in taken:
        stem, ext = os.path.splitext(name)
        stem = f"{stem}-{hashlib.sha256(relative.encode()).hexdigest()[:8]}"
        name = f"{stem}{ext}"
        suffix = 1
        while name in taken:
            name = f"{stem}-{suffix}{ext}"
            suffix += 1
    return name


def placed_before(manifest, folder, workspace):
    """What the last build placed under the sources folder, read from its manifest. A file whose
    original has gone is the last copy, so it is left out."""
    try:
        with open(manifest, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except (OSError, UnicodeError):
        return set()
    return {os.path.normpath(os.path.join(folder, found["placed"]))
            for found in filter(None, map(_PLACED.match, lines))
            if os.path.exists(os.path.join(workspace, found["source"]))}


def _reset(path, *, keep, placed):
    """Remove from the sources folder what the last build ``placed`` (a symlink or a file at this
    path is somebody else's), recreating the folder when there is something to put in it."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        st = None
    if st is not None:
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"{path} is not a folder this bundle owns; refusing to rebuild it")
        for base, _dirs, files in os.walk(path, topdown=False):
            for name in files:
                if os.path.normpath(os.path.join(base, name)) in placed:
                    os.unlink(os.path.join(base, name))
            with contextlib.suppress(OSError):
                os.rmdir(base)
    if keep:
        os.makedirs(path, exist_ok=True)


def _build(collector, *, folder, manifest, sources_dir, title, products, cards=()):
    index = collector.index
    folder = os.path.realpath(folder)
    if not corpus.under(folder, index.workspace) or not sources_dir.startswith(folder + os.sep):
        raise ValueError("A bundle is written only inside the research project.")
    inside = lambda real: real.startswith(folder + os.sep)
    placed = placed_before(manifest, folder, index.workspace)
    valid = []
    for source in collector.sources.values():
        try:
            if os.path.normpath(source.real) in placed:
                raise ValueError("disposable bundle source; cite the original project file instead")
            source.digest = collector.checked_digest(source.real)
            valid.append(source)
        except (OSError, ValueError) as error:
            collector.unresolved.append((source.relative, str(error), ""))
    to_place = sorted((s for s in valid if not inside(s.real)), key=lambda s: s.relative)
    in_folder = sorted((s for s in valid if inside(s.real)), key=lambda s: s.relative)
    _reset(sources_dir, keep=bool(to_place), placed=placed)
    taken = {posix_relpath(os.path.join(base, name), sources_dir)
             for base, _dirs, files in os.walk(sources_dir) for name in files}
    for source in to_place:
        name = _placed_name(source.relative, taken)
        taken.add(name)
        dest = os.path.join(sources_dir, name)
        try:
            source.copied = place(source.real, dest)
            if corpus.sha256_file(dest) != source.digest:
                os.unlink(dest)
                raise ValueError("source changed during placement; original evidence is unresolved")
            source.placed = posix_relpath(dest, folder)
        except (OSError, ValueError) as error:
            collector.unresolved.append((source.relative, f"could not be placed: {error}", ""))

    def rel(path):
        return posix_relpath(path, index.workspace)

    def provenance(real):
        title_, url = index.provenance(real)
        return " — ".join(part for part in (f'"{_clip(title_, 120)}"' if title_ else "", url) if part)

    lines = [f"# Sources — {title}", "", _NOTE, "", "## Products", ""]
    lines += [f"- `{posix_relpath(row['path'], folder)}` — {row['title']} ({row['kind']}) SHA-256 {row['sha256']}"
              for row in products] \
        or ["- (none registered)"]
    if cards:
        lines += ["", "## Cards", ""]
        lines += [f"- `{posix_relpath(t['output_dir'], folder) if t['output_dir'] else '-'}` — "
                  f"[{t['id']}] {t['title']} ({t['research_kind']}, {t['status']})" for t in cards]
    lines += ["", f"## Cited sources (under `{posix_relpath(sources_dir, folder)}/`)", ""]
    for source in to_place:
        if source.placed is None:
            continue
        lines.append(f"- `{source.placed}` ← `{source.relative}`"
                     + (" (copied: a hard link was not possible)" if source.copied else ""))
        if detail := provenance(source.real):
            lines.append(f"  - {detail}")
        lines.append(f"  - sha256 {source.digest}")
        lines += [f"  - cited {how}" for how in source.cited]
    if not any(s.placed for s in to_place):
        lines.append("- (none)")
    if in_folder:
        lines += ["", "## Cited, already in this folder", ""]
        for source in in_folder:
            lines.append(f"- `{posix_relpath(source.real, folder)}`")
            lines += [f"  - cited {how}" for how in source.cited]
    consulted = sorted((r, real) for real in collector.consulted - set(collector.sources)
                       if (r := rel(real)).split("/")[0] in {DOWNLOAD_DIR_NAME, SOURCES_DIR})
    lines += ["", "## Consulted but not cited (left where they are)", ""]
    lines += [f"- `{r}`" + (f" — {detail}" if (detail := provenance(real)) else "")
              for r, real in consulted] or ["- (none)"]
    lines += ["", "## Quotations not where they are cited", ""]
    lines += [f"- `{loc}` — {where} ({by})" for loc, where, by in collector.unlocated] or ["- (none)"]
    folded = getattr(collector, "folded", [])
    if folded:
        lines += ["", "## Kana-folded matches (not verbatim quotations)", "",
                  ("Matched only after folding katakana onto hiragana; the wording shown is the page's own, "
                   "not the query's. Check the original page before quoting it verbatim.")]
        lines += [f"- `{loc}` — {where} ({by})" for loc, where, by in folded]
    lines += ["", "## Unresolved locators", ""]
    lines += [f"- `{loc}` — {reason}" + (f" ({by})" if by else "") for loc, reason, by in collector.unresolved] or ["- (none)"]
    text = "\n".join(lines) + "\n"
    handle, staging = tempfile.mkstemp(dir=os.path.dirname(manifest), prefix=".SOURCES-", suffix=".part")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.chmod(staging, 0o644)
        os.replace(staging, manifest)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(staging)
        raise
    return manifest


def project_index(workspace):
    """What the project holds, read once for several card bundles built back to back. Reading it
    walks the whole corpus: 27 s on a 33,308-document project (2026-10-27, R45)."""
    return _Index(workspace)


def card_bundle(con, run, task, index=None):
    """Beside one card's outputs: the sources its declared findings rest on and what its files cite.
    ``index`` is a ``project_index`` shared by the cards of one settle; without it one is read."""
    if not task["output_dir"]:
        return None
    if index is None:
        index = _Index(run["workspace"])
    folder = index.dir_inside(task["output_dir"])
    if folder is None:
        return None
    collector = _Collector(con, run, index)
    scope, output = collector.card_scope(task)
    collector.card(task)
    return _build(collector, folder=folder, manifest=os.path.join(folder, MANIFEST),
                  sources_dir=os.path.join(folder, SOURCES_DIR),
                  title=f"{posix_relpath(folder, index.workspace)} — [{task['id']}] {task['title']}",
                  products=[row for row in runs.artifacts(con, run["id"], task_id=task["id"])
                            if scope is None or Path(row["path"]) == output])


def node_bundle(con, run, node):
    """Beside a node's conclusion: what it cites, closed over its cards' declared sources."""
    index = _Index(run["workspace"])
    folder = index.dir_inside(os.path.join(index.workspace, runs.node_dir(node["id"])))
    if folder is None:
        return None
    collector = _Collector(con, run, index)
    collector.node(node)
    return _build(collector, folder=folder, manifest=os.path.join(folder, MANIFEST),
                  sources_dir=os.path.join(folder, SOURCES_DIR),
                  title=f"{posix_relpath(folder, index.workspace)} — {_clip(node['question'], 100)}",
                  products=_node_products(con, run, node, index),
                  cards=runs.tasks(con, run["id"], node_id=node["id"]))


def final_bundle(con, run):
    """Beside the run's delivered document (final.md, or partial.md when the run stopped early):
    what it cites, closed over the nodes and cards it names. Files keep the run's prefix so two
    runs of one project never overwrite each other's bundle."""
    index = _Index(run["workspace"])
    folder = index.dir_inside(os.path.join(index.workspace, "final"))
    if folder is None:
        return None
    prefix = os.path.join(folder, f"{run['id']}-")
    products = [row for row in runs.artifacts(con, run["id"], run_level=True)
                if os.path.realpath(row["path"]).startswith(prefix)]
    collector = _Collector(con, run, index)
    for kind in _RUN_SEEDS:
        seeds = [row for row in products if row["kind"] == kind]
        if seeds:
            metadata = json.loads(seeds[-1]["metadata_json"] or "{}")
            for path, expected in metadata.get("delivery_sources", {}).items():
                real = index.file_inside(os.path.join(index.workspace, path))
                if real and collector.digests.setdefault(real, expected) != expected:
                    collector.conflicts.add(real)
            collector.scan(seeds[-1]["path"], f"in `{posix_relpath(seeds[-1]['path'], index.workspace)}`",
                           [index.workspace])
            break
    for task in runs.tasks(con, run["id"]):
        collector.declared_materials(task)
        collector.consulted |= collector.consulted_by(task)
    return _build(collector, folder=folder, manifest=prefix + MANIFEST, sources_dir=prefix + SOURCES_DIR,
                  title=f"final/ — run {run['id']}", products=products)


def matches_delivery(run, artifact, metadata):
    """Check the report and each delivered original against the actual files in its own bundle."""
    root = Path(run["workspace"]).resolve()
    folder = root / "final"
    prefix = run["id"] + "-"
    if artifact["sha256"] != metadata["delivered_sha256"]:
        return False
    required = metadata.get("delivery_sources", {})
    try:
        manifest = folder / (prefix + MANIFEST)
        if not manifest.resolve().is_relative_to(root):
            return False
        lines = manifest.read_text(encoding="utf8").splitlines()
        product = f"- `{Path(artifact['path']).name}` — {artifact['title']} (final) SHA-256 {artifact['sha256']}"
        if lines.count(product) != 1:
            return False
        seen = set()
        for i, line in enumerate(lines):
            entry = _PLACED.match(line)
            if not entry or entry["source"] not in required:
                continue
            name = entry["source"]
            path = (folder / entry["placed"]).resolve()
            if (name in seen or not path.is_relative_to(folder / (prefix + SOURCES_DIR))
                    or f"  - sha256 {required[name]}" not in lines[i + 1:i + 3]
                    or corpus.sha256_file(path) != required[name]):
                return False
            seen.add(name)
        return seen == required.keys()
    except (OSError, UnicodeError, ValueError):
        return False
