"""Read-only cross-project search over the same visible records as the workspace."""

import asyncio
import json
import re

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import desk_store, notebook, sessions, worker, workspaces


def _titles(db, wid):
    """Only parse the local display cards, never arbitrary working drafts."""
    names = {}
    for slot, value in db.execute(
        "SELECT slot,value FROM working_copies WHERE workspace=? AND slot LIKE 'chat:%'",
        (wid,),
    ):
        try:
            card = json.loads(value)
        except (ValueError, TypeError):
            continue
        if (
            isinstance(card, dict)
            and isinstance(card.get("title"), str)
            and card["title"]
        ):
            names[slot[5:]] = card["title"]
    return names


class Query(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    term: str = Field(min_length=1, max_length=128)
    archives: bool = False
    privateNotes: bool = False
    fullText: bool = False


def search(manager, query):
    root = manager.root
    if not query.term.strip():
        raise HTTPException(400, "请填写关键词。")
    pattern = re.compile(re.escape(query.term.strip()), re.IGNORECASE)
    rows = []
    pages = 0
    skipped = 0
    labels = notebook.index(root)

    def add(kind, text, **refs):
        if len(rows) >= 100:
            return
        found = pattern.search(text)
        if found:
            rows.append(
                dict(
                    workspace=wid,
                    kind=kind,
                    excerpt=text[max(0, found.start() - 38) : found.end() + 60],
                    **refs,
                )
            )

    for project in workspaces._list(root):
        if len(rows) >= 100:
            break
        wid = project["id"]
        label = labels.get(wid, {})
        if label.get("archived") and not query.archives:
            continue
        try:
            folder, materials = workspaces.selected(root, wid, None)
            add("project", label.get("name", project["name"]))
            with workspaces.catalog(root) as db:
                names = _titles(db, wid)
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desks'"
                ).fetchone():
                    desk = desk_store.snapshot(db, wid)
                else:
                    desk = {"runs": [], "notes": []}
            for run in desk["runs"]:
                if run["status"] == "revoked":
                    continue
                add("research", run["question"], run=run["id"])
                if run.get("versions"):
                    version = run.get("adopted") or len(run["versions"])
                    add(
                        "manuscript",
                        run["versions"][version - 1]["body"],
                        run=run["id"],
                        version=version,
                    )
            if query.privateNotes:
                for n in desk["notes"]:
                    add(
                        "note",
                        n["text"] + " " + n["question"],
                        note=n["id"],
                        source=n["sourceId"],
                        page=n["page"],
                    )
            for row in manager.ledger.listing(wid):
                if len(rows) >= 100:
                    break
                add("session", names.get(row["id"], row["title"]), session=row["id"])
                _, path, _ = manager._lookup(row["id"])
                for msg in worker.messages(path):
                    add("message", msg["text"], session=row["id"])
            for source in materials:
                add("material", source.name, source=source.id, page=1)
                if query.fullText and pages < 2000:
                    source.path(folder)
                    for page in range(1, source.pages + 1):
                        if pages >= 2000 or len(rows) >= 100:
                            break
                        add(
                            "passage",
                            source.text(folder, page),
                            source=source.id,
                            page=page,
                        )
                        pages += 1
        except (HTTPException, OSError, ValueError):
            skipped += 1
    return {
        "items": rows,
        "pages": pages,
        "limited": pages >= 2000 or len(rows) >= 100,
        "skipped": skipped,
    }


async def find(request):
    query = Query.model_validate(await request.json())
    return JSONResponse(
        await asyncio.to_thread(search, sessions._manager(request.app), query)
    )


routes = [Route("/api/v1/search", find, methods=["POST"])]
