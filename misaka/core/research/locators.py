"""Resolve structured project evidence through the same material boundary as the document tools."""
from __future__ import annotations

import os
import re
from pathlib import Path

from misaka.core.documents import index as corpus
from misaka.core.documents.line_ranges import split_lines
from misaka.core.documents.workspace import document_file, project_file

DOC_LOCATOR = re.compile(r"^doc:([0-9a-f]{12})(?:#p([1-9]\d{0,8}))?$")


def scope_paths(con, task):
    """No contract means ordinary project access. A broken contract confers no access."""
    if not task or not dict(task).get("workspace"):
        return None
    from misaka.core.network import worker

    try:
        scope = worker.load_card_file_scope(con, task)
    except worker.InvalidLocalWork:
        return frozenset()
    return None if scope is None else frozenset(Path(p) for p in (*scope.inputs, scope.output))


def source_path(source, workspace, *, allowed=None):
    """Resolve a single declared source. Return no path or digest outside its read scope."""
    if not source or not workspace or "\0" in source or allowed == frozenset():
        return None
    if source.startswith("doc:"):
        ref = DOC_LOCATOR.fullmatch(source)
        if not ref:
            return None
        row = corpus.doc_row(ref[1], workspace=workspace)
        if not row or (ref[2] and int(ref[2]) > row["pages"]):
            return None
        real = document_file(row, workspace)
    elif source.startswith(("http://", "https://")):
        from misaka.core.web import evidence

        pages, _ = evidence.saved_pages(workspace, allowed=allowed)
        saved = pages.get(evidence.saved_page_url_key(source))
        real = project_file(saved, workspace) if saved else None
    else:
        name, _ = split_lines(source)
        if ".." in Path(name).parts or not name:
            return None
        real = project_file(os.path.join(workspace, name), workspace)
    if real and (allowed is None or Path(real) in allowed):
        return real
    return None


def captured_digest(source, workspace, *, allowed=None):
    try:
        real = source_path(source, workspace, allowed=allowed)
        if not real:
            return ""
        doc = DOC_LOCATOR.fullmatch(source)
        if doc:
            # The corpus records the indexed version. A newer file must not silently replace it.
            meta = corpus.doc_row(doc[1], workspace=workspace)
            return meta["sha256"] if meta else ""
        return corpus.sha256_file(real)
    except (OSError, KeyError, ValueError):
        return ""
