"""Private working copies. These rows are never model inputs or approvals."""

import asyncio
import hashlib
import re
import unicodedata

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import workspaces

BASE = "/api/v1/workspaces/{id}"
_SECRET = re.compile(
    r'(?i)\b(?:sk-[\w-]{12,}|Bearer\s+\S+|(?:api[_-]?key|step_5_api|authorization|managerToken)\s*["\']?\s*[:=]\s*\S)'
)


class Change(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    slot: str = Field(pattern=r"^[a-z][a-zA-Z0-9:_-]{0,180}$")
    base: int = Field(ge=0)
    value: str = Field(max_length=750000)


class Label(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    pinned: bool
    archived: bool


def _init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS working_copies(
        workspace TEXT, slot TEXT, revision INTEGER, value TEXT, PRIMARY KEY(workspace,slot))""")
    db.execute("""CREATE TABLE IF NOT EXISTS workspace_labels(
        workspace TEXT PRIMARY KEY, name TEXT, pinned INTEGER, archived INTEGER)""")


def load(root, wid):
    workspaces.workspace_path(root, wid)
    with workspaces.catalog(root) as db:
        _init(db)
        return {
            slot: {"revision": revision, "value": value}
            for slot, revision, value in db.execute(
                "SELECT slot,revision,value FROM working_copies WHERE workspace=?",
                (wid,),
            )
        }


def _retain_writing(db, wid, slot, local, remote):
    """Capture both versions inside the failed comparison, before either window can retry."""
    saved = {}
    for text in (local, remote):
        if not text:
            continue
        key = f"saved:{slot}:" + hashlib.sha256(text.encode()).hexdigest()
        db.execute("INSERT OR IGNORE INTO working_copies VALUES(?,?,1,?)", (wid, key, text))
        saved[key] = {"revision": 1, "value": text}
    count, size = db.execute(
        "SELECT count(*), coalesce(sum(length(value)),0) FROM working_copies WHERE workspace=?", (wid,)
    ).fetchone()
    if count > 4096 or size > 8_000_000:
        raise HTTPException(409, "暂存空间不足，无法同时保存两份稿件，请先另存当前修改。")
    return saved


def update(root, wid, change):
    workspaces.workspace_path(root, wid)
    if change.slot.startswith("saved:writing:"):
        raise HTTPException(409, "冲突副本只可取回，不能覆盖。")
    if _SECRET.search(change.value):
        raise HTTPException(400, "草稿可能含有凭据，请移除后再保存。")
    with workspaces.catalog(root) as db:
        _init(db)
        db.execute("BEGIN IMMEDIATE")
        args = wid, change.slot
        rev, value = db.execute(
            "SELECT revision,value FROM working_copies WHERE workspace=? AND slot=?",
            args,
        ).fetchone() or (0, "")
        if change.value == value or rev != change.base:
            result = {"revision": rev, "value": value, "conflict": value != change.value}
            if result["conflict"] and change.slot.startswith("writing:"):
                result["retained"] = _retain_writing(db, wid, change.slot, change.value, value)
            return result
        count, used = db.execute(
            """SELECT count(*), coalesce(sum(length(value)),0)
                                  FROM working_copies WHERE workspace=? AND slot<>?""",
            args,
        ).fetchone()
        if count >= 4096 or used + len(change.value) > 8_000_000:
            raise HTTPException(409, "项目暂存空间已满，请先保存正式版本。")
        db.execute(
            "INSERT OR REPLACE INTO working_copies VALUES(?,?,?,?)",
            (*args, rev + 1, change.value),
        )
        return {"revision": rev + 1, "value": change.value, "conflict": False}


def organize(root, wid, label):
    workspaces.workspace_path(root, wid)
    name = unicodedata.normalize("NFC", label.name.strip())
    if not workspaces.safe_filename(name):
        raise HTTPException(400, "请填写有效的项目名称。")
    with workspaces.catalog(root) as db:
        _init(db)
        db.execute("BEGIN IMMEDIATE")
        if any(
            other != wid and shown.casefold() == name.casefold()
            for other, shown in db.execute(
                "SELECT id,coalesce(l.name,p.name) FROM projects p LEFT JOIN workspace_labels l ON l.workspace=p.id"
            )
        ):
            raise HTTPException(409, "已有同名项目。")
        db.execute(
            "INSERT OR REPLACE INTO workspace_labels VALUES(?,?,?,?)",
            (wid, name, label.pinned, label.archived),
        )


def index(root):
    with workspaces.catalog(root) as db:
        _init(db)
        return {
            wid: {"name": name, "pinned": bool(pin), "archived": bool(archived)}
            for wid, name, pin, archived in db.execute("SELECT * FROM workspace_labels")
        }


async def drafts(request):
    args = request.app.state.root, request.path_params["id"]
    if request.method == "GET":
        return JSONResponse(await asyncio.to_thread(load, *args))
    return JSONResponse(
        await asyncio.to_thread(
            update, *args, Change.model_validate(await request.json())
        )
    )


async def projects(request):
    root = request.app.state.root
    if request.method == "POST":
        await asyncio.to_thread(
            organize,
            root,
            request.path_params["id"],
            Label.model_validate(await request.json()),
        )
    return JSONResponse(await asyncio.to_thread(index, root))


def pending(root):
    from . import desk_store

    tasks = []
    for project in workspaces._list(root):
        wid = project["id"]
        try:
            with desk_store.transaction(root, wid) as (_, state):
                for run in state["runs"]:
                    if run["status"] == "revoked":
                        continue
                    reason = {
                        "planned": "待批准",
                        "stopped": "已暂停",
                        "interrupted": "意外中断",
                    }.get(run["status"])
                    if (
                        not reason
                        and run["status"] == "running"
                        and run["limit"] - run["used"] <= 1
                    ):
                        reason = "额度将尽"
                    if not reason and run.get("pending"):
                        reason = "待核对"
                    if reason:
                        tasks.append(
                            {
                                "workspace": wid,
                                "id": run["id"],
                                "reason": reason,
                                "question": run["question"][:140],
                            }
                        )
        except HTTPException:
            continue
    return {"items": tasks}


async def inbox(request):
    return JSONResponse(await asyncio.to_thread(pending, request.app.state.root))


def find_text(root, wid, sid, query, start):
    from . import desk_store

    workspace, source = desk_store.material(root, wid, sid)
    hits = []
    stop = min(source.pages, start + 99)
    for number in range(start, stop + 1):
        text = source.text(workspace, number)
        found = re.search(re.escape(query), text, re.IGNORECASE)
        if found:
            hits.append(
                {
                    "page": number,
                    "excerpt": text[max(0, found.start() - 40) : found.end() + 60],
                }
            )
    return {"hits": hits, "next": stop + 1 if stop < source.pages else None}


class Find(BaseModel):
    sourceId: str = Field(min_length=1, max_length=120)
    query: str = Field(min_length=1, max_length=128)
    start: int = Field(default=1, ge=1)


async def search(request):
    args = Find.model_validate(await request.json())
    return JSONResponse(
        await asyncio.to_thread(
            find_text,
            request.app.state.root,
            request.path_params["id"],
            args.sourceId,
            args.query,
            args.start,
        )
    )


routes = [
    Route(BASE + "/find", search, methods=["POST"]),
    Route("/api/v1/workspace-inbox", inbox),
    Route(BASE + "/drafts", drafts, methods=["GET", "POST"]),
    Route(BASE + "/label", projects, methods=["POST"]),
    Route("/api/v1/workspace-labels", projects),
]
