"""An in-memory page view of the current Desk grant. Never index the notes appendix."""
from __future__ import annotations

import os
import sqlite3
import stat
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from misaka.config import CFG
from misaka.core.research import desk_scope
from misaka.core.research.scope import MARKER, RUN_ENV, SCOPE_ENV


@dataclass(frozen=True, slots=True)
class Page:
    index: int  # One-based position in the excerpt, independent of the source page number.
    source: int
    page: int
    name: str
    start: int  # Inclusive physical lines of the body in sources.md.
    end: int
    text: str

    @property
    def label(self) -> str:
        return f"[{self.source}:{self.page}]"


@dataclass(frozen=True, slots=True)
class View:
    pages: tuple[Page, ...]


def _regular(path: Path) -> os.stat_result:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Expected an unlinked file in the study directory.")
    return info


def _verified_pages(stream, run, originals) -> View | None:
    # Mirror desk_native.build_excerpt at known offsets. A label or a notes heading
    # inside the original material never opens a page or terminates a body.
    grants = desk_scope.materials(run)
    pages = []
    start = 2
    for index, (key, body) in enumerate(originals.items(), 1):
        source, number = desk_scope.address(key)
        if source < 1 or number < 1:
            return None
        grant = grants[source - 1]
        name = PureWindowsPath(grant.get("name", "")).name
        printed = grant.get("printedPages", {}).get(str(number))
        text = body.replace("\r\n", "\n").replace("\r", "\n")
        page = Page(index, source, number, name, start, start + text.count("\n"), text)
        header = page.label + (f" (原书页码: {printed})" if printed else "")
        if index > 1 and stream.read(2) != "\n\n":
            return None
        if stream.readline() != header + "\n" or stream.read(len(text)) != text:
            return None
        pages.append(page)
        start = page.end + 3
    appendix = "\n\n# Selected author notes\n"
    if not pages or stream.read(len(appendix)) not in ("", appendix):
        return None
    return View(tuple(pages))


def load(root: Path) -> View | None:
    """Revalidate the active run, grant and file on every call, including after revocation."""
    rid = os.environ.get(RUN_ENV)
    if not rid or os.environ.get(SCOPE_ENV) != str(root):
        return None
    try:
        from starlette.exceptions import HTTPException

        from misaka.serve import desk_store, research_store
    except ImportError:
        return None
    try:
        if root != Path.cwd() or root.resolve(strict=True) != root:
            return None
        _regular(root / MARKER)
        source = root / "sources.md"
        before = _regular(source)
        uri = Path(CFG["db"]).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("""
                SELECT s.* FROM desktop_studies s JOIN research_runs r ON s.run_id = r.id
                WHERE s.run_id = ? AND r.workspace = ? AND r.status = 'active' AND r.stop_requested = 0
            """, (rid, str(root))).fetchone()
        if not row or root.parent != Path(row["root"]) / "studies":
            return None
        run = research_store.check_desk_grant(row, root, dispatch=True)
        if not run:
            return None
        _, originals = desk_store.permitted(Path(row["root"]), row["workspace_id"], run)
        with source.open(encoding="utf-8") as stream:
            if not os.path.samestat(before, os.fstat(stream.fileno())) or not os.path.samestat(before, _regular(source)):
                return None
            return _verified_pages(stream, run, originals)
    except (HTTPException, OSError, sqlite3.Error, ValueError, LookupError, TypeError, RuntimeError):
        return None
