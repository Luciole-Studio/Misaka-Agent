"""Project grants for the local service. Only the desktop picker may supply a path."""

from __future__ import annotations

import asyncio
import secrets
import sqlite3
import time
import unicodedata
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.config import home
from misaka.core.platform import cards

from .reading import context_for
from .reading import routes as reading_routes
from .sources import (
    MAX_SOURCES,
    Source,
    checked_child,
    import_file,
    read_upload,
    safe_filename,
)

__all__ = ["context_for", "material_list", "routes", "workspace_path"]

_PREFIX = "/api/v1/workspaces"
_FORBIDDEN = "目录未获授权、已变动或存在重定向，请在桌面端重新选择独立的项目目录。"


@contextmanager
def catalog(root: Path):
    """Keep grants outside projects. Never trust a registry supplied by the project itself."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "workspaces.db")) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY, name TEXT, nameKey TEXT UNIQUE, createdAt TEXT,
            directory TEXT UNIQUE, identity TEXT UNIQUE)""")
        db.execute("""CREATE TABLE IF NOT EXISTS sources (
            id TEXT PRIMARY KEY, workspace TEXT, record TEXT)""")
        db.execute("CREATE INDEX IF NOT EXISTS project_sources ON sources(workspace)")
        db.execute("""CREATE TABLE IF NOT EXISTS readings (
            id TEXT PRIMARY KEY, workspace TEXT, run TEXT, sourceIds TEXT)""")
        yield db


def _identity(directory: Path) -> str:
    try:
        if directory.is_absolute() and directory.resolve(strict=True) == directory and directory.is_dir():
            info = directory.stat()
            return f"{info.st_dev}:{info.st_ino}"
    except (OSError, RuntimeError, ValueError):
        pass
    raise HTTPException(403, _FORBIDDEN)


def workspace_path(root: Path, workspace_id: str) -> Path:
    if not isinstance(workspace_id, str) or not workspace_id:
        raise HTTPException(400, "请选择项目。")
    with catalog(root) as db:
        row = db.execute("SELECT directory, identity FROM projects WHERE id=?", (workspace_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "找不到项目。")
    directory = Path(row["directory"])
    if _identity(directory) != row["identity"]:
        raise HTTPException(403, _FORBIDDEN)
    return directory


@dataclass(frozen=True)
class _Choice:
    directory: Path
    identity: str
    writes: tuple[str, ...]


def _inspect(root: Path, directory: Path) -> _Choice:
    identity = _identity(directory)
    if directory.parent == directory or Path.home().resolve().is_relative_to(directory):
        raise HTTPException(403, _FORBIDDEN)
    for protected in (home.home(), root.resolve()):
        if directory.is_relative_to(protected) or protected.is_relative_to(directory):
            raise HTTPException(403, _FORBIDDEN)

    writes = []
    for name in ("PROJECT.md", ".gitignore", "cards/"):
        child = checked_child(directory / name)
        if not child.exists():
            writes.append(name)
        elif not (child.is_dir() if name.endswith("/") else child.is_file()):
            raise HTTPException(409, "项目文件与目录冲突，请选择其他目录。")
    for card in (directory / "cards").glob("t_*.md"):
        if not checked_child(card).is_file():
            raise HTTPException(403, _FORBIDDEN)
    for name in ("downloads/", ".pageindex/", "reading/", "research/"):
        checked_child(directory / name)
    return _Choice(directory, identity, tuple(writes))


def _issue(request: Request, step: str, choice: _Choice) -> str:
    state = request.app.state
    now = time.monotonic()
    active = getattr(state, "directory_grants", {})
    state.directory_grants = {k: v for k, v in active.items() if v[0] > now}
    if len(state.directory_grants) >= 64:
        raise HTTPException(429, "待确认的目录过多，请稍后重试。")
    token = secrets.token_urlsafe(32)
    state.directory_grants[token] = (now + 180, request.state.client_id, step, choice)
    return token


def _consume(request: Request, step: str, token: str) -> _Choice:
    if not request.state.is_desktop or not isinstance(token, str):
        raise HTTPException(403, _FORBIDDEN)
    ticket = getattr(request.app.state, "directory_grants", {}).pop(token, None)
    if not ticket or ticket[0] <= time.monotonic() or ticket[1:3] != (request.state.client_id, step):
        raise HTTPException(403, _FORBIDDEN)
    return ticket[3]


async def pick(request: Request):
    if not request.state.is_manager:
        raise HTTPException(403, _FORBIDDEN)
    body = await request.json()
    if not isinstance(body, dict) or not isinstance(body.get("directory"), str):
        raise HTTPException(400, "请选择本地项目目录。")
    choice = await asyncio.to_thread(_inspect, request.app.state.root, Path(body["directory"]))
    return JSONResponse({"code": _issue(request, "preview", choice)})


async def preview(request: Request):
    body = await request.json()
    choice = _consume(request, "preview", body.get("directory") if isinstance(body, dict) else None)
    return JSONResponse(
        {
            "name": choice.directory.name,
            "path": str(choice.directory),
            "writes": choice.writes,
            "grant": _issue(request, "create", choice),
        }
    )


def _create(root: Path, name: str, choice: _Choice | None) -> dict:
    key = unicodedata.normalize("NFC", name).casefold()
    with catalog(root) as db:
        db.execute("BEGIN IMMEDIATE")
        if choice and choice != _inspect(root, choice.directory):
            raise HTTPException(403, _FORBIDDEN)
        if choice:
            existing = db.execute(
                "SELECT id, name, createdAt FROM projects WHERE identity=?", (choice.identity,)
            ).fetchone()
            if existing:
                return dict(existing)
        if db.execute("SELECT 1 FROM projects WHERE nameKey=?", (key,)).fetchone():
            raise HTTPException(409, "同名项目已存在，请从列表打开或换个名称。")
        if choice:
            directory = choice.directory
        else:
            directory = checked_child(root.resolve() / "projects") / name
            try:
                directory.mkdir(mode=0o700, parents=True)
            except FileExistsError:
                raise HTTPException(409, "该目录已经存在，请更换项目名称。") from None
        identity = _identity(directory)
        cards.init_project(str(directory), git=False)
        wid = secrets.token_hex(16)
        created = datetime.now(UTC).isoformat()
        db.execute(
            "INSERT INTO projects VALUES(?,?,?,?,?,?)", (wid, name, key, created, str(directory), identity)
        )
    return {"id": wid, "name": name, "createdAt": created}


def _list(root: Path):
    with catalog(root) as db:
        return [
            dict(row) for row in db.execute("SELECT id, name, createdAt FROM projects ORDER BY rowid DESC")
        ]


async def workspaces(request: Request):
    state = request.app.state
    if request.method != "POST":
        return JSONResponse({"workspaces": await asyncio.to_thread(_list, state.root)})
    body = await request.json()
    if not isinstance(body, dict) or set(body) - {"name", "grant"} or not isinstance(body.get("name"), str):
        raise HTTPException(400, "请填写项目名称，已有目录需先通过桌面端选择。")
    name = body["name"].strip()
    if not safe_filename(name):
        raise HTTPException(400, "请使用有效且简短的项目名称，不要包含路径或特殊符号。")
    choice = _consume(request, "create", body["grant"]) if "grant" in body else None
    try:
        project = await asyncio.to_thread(_create, state.root, name, choice)
    except (OSError, RuntimeError, sqlite3.Error):
        raise HTTPException(409, "无法初始化项目，请检查目录写入权限及磁盘空间。") from None
    state.emit(project["id"], "workspace", project["id"])
    return JSONResponse(project)


def selected(root: Path, workspace_id: str, source_ids: list[str] | None) -> tuple[Path, list[Source]]:
    workspace = workspace_path(root, workspace_id)
    with catalog(root) as db:
        if source_ids is None:
            rows = db.execute("SELECT record FROM sources WHERE workspace=? ORDER BY rowid", (workspace_id,))
            return workspace, [Source.model_validate_json(row[0]) for row in rows]
        if (
            not isinstance(source_ids, list)
            or len(source_ids) > MAX_SOURCES
            or any(not isinstance(sid, str) for sid in source_ids)
        ):
            raise HTTPException(400, f"请一次选择至多 {MAX_SOURCES} 份材料。")
        records = []
        for sid in source_ids:
            row = db.execute(
                "SELECT record FROM sources WHERE workspace=? AND id=?", (workspace_id, sid)
            ).fetchone()
            if row is None:
                raise HTTPException(404, "项目中不存在这份材料。")
            records.append(Source.model_validate_json(row[0]))
        return workspace, records


def material_list(root: Path, workspace_id: str, source_ids: list[str] | None = None) -> list[dict]:
    return [source.public() for source in selected(root, workspace_id, source_ids)[1]]


def _register(root: Path, wid: str, source: Source):
    with catalog(root) as db:
        db.execute("INSERT INTO sources VALUES(?,?,?)", (source.id, wid, source.model_dump_json()))


async def materials(request: Request):
    state, wid = request.app.state, request.path_params["id"]
    if request.method != "POST":
        return JSONResponse({"materials": await asyncio.to_thread(material_list, state.root, wid)})
    # Reject missing grants early, then verify the directory identity again after
    # the streaming request, before creating any directories or files in it.
    await asyncio.to_thread(workspace_path, state.root, wid)
    name, data = await read_upload(request)
    workspace = await asyncio.to_thread(workspace_path, state.root, wid)
    source = await import_file(workspace, name, data)
    await asyncio.to_thread(_register, state.root, wid, source)
    state.emit(wid, "materials", source.id)
    return JSONResponse(source.public())


async def page(request: Request):
    wid, sid = request.query_params.get("workspaceId"), request.path_params["id"]
    workspace, (source,) = await asyncio.to_thread(selected, request.app.state.root, wid, [sid])
    number = request.path_params["page"]
    if not number.isascii() or not number.isdigit() or len(number) > 8:
        raise HTTPException(404, "材料中没有这一页。")
    last = request.query_params.get("last")
    if last is not None and not request.url.path.endswith("/image"):
        if not last.isascii() or not last.isdigit() or len(last) > 8:
            raise HTTPException(400, "请核对结束页码。")
        return await asyncio.to_thread(source.page_batch, workspace, int(number), int(last))
    return await asyncio.to_thread(
        source.page, workspace, int(number), image=request.url.path.endswith("/image")
    )


routes = [
    *reading_routes,
    Route(_PREFIX + "/{id}/materials", materials, methods=["GET", "POST"]),
    Route("/api/v1/sources/{id}/pages/{page}", page),
    Route("/api/v1/sources/{id}/pages/{page}/image", page),
    Route(_PREFIX, workspaces, methods=["GET", "POST"]),
    Route(_PREFIX + "/pick", pick, methods=["POST"]),
    Route(_PREFIX + "/preview", preview, methods=["POST"]),
]
