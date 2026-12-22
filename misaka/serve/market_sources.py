"""Opt-in local source connectors. Browser-selected uploads or Zotero's loopback library only."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

import httpx
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import desk_store, sources, workspaces
from .desk_commands import Note

BASE = "/api/v1/workspaces/{id}/market"
ZOTERO = "http://127.0.0.1:23119/api/users/0/"
KEY = re.compile(r"[A-Z0-9]{8}")
CHANGED = "Zotero 条目或附件已变更，请刷新并重新选择。原有材料保持原版本。"


def _key(value):
    if not isinstance(value, str) or not KEY.fullmatch(value):
        raise HTTPException(400, "请选择 Zotero 列表中的项目。")
    return value


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS desk_origins(
        workspace TEXT, source TEXT, origin TEXT, digest TEXT, metadata TEXT,
        PRIMARY KEY(workspace,origin,digest))""")


def _history(root, wid):
    workspaces.workspace_path(root, wid)
    with workspaces.catalog(root) as db:
        _schema(db)
        rows = db.execute(
            "SELECT source,origin,digest,metadata FROM desk_origins WHERE workspace=? ORDER BY rowid DESC",
            (wid,),
        )
        return [
            {
                **json.loads(row["metadata"]),
                "sourceId": row["source"],
                "origin": row["origin"],
                "digest": row["digest"],
            }
            for row in rows
        ]


async def history(request):
    rows = await asyncio.to_thread(
        _history, request.app.state.root, request.path_params["id"]
    )
    return JSONResponse({"records": rows})


def _save(root, wid, source, origin, meta, notes):
    imported, skipped = 0, 0
    workspace = workspaces.workspace_path(root, wid)
    with desk_store.transaction(root, wid) as (db, state):
        _schema(db)
        match = db.execute(
            "SELECT source FROM desk_origins WHERE workspace=? AND origin=? AND digest=?",
            (wid, origin, source.digest),
        ).fetchone()
        if match and match[0] != source.id:
            raise HTTPException(409, "另一窗口已导入相同版本，请刷新后查看。")
        limited = set(state.get("localOnly", ()))
        inherit = False
        if not match:
            # A change to Zotero metadata or the PDF creates a new source.
            # Carry a local-only choice across refresh without changing the old record.
            family = (
                origin.rsplit(":", 2)[0] + ":" if meta["kind"] == "zotero" else origin
            )
            if limited:
                inherit = any(
                    r["source"] in limited
                    and (r["origin"].startswith(family) or r["digest"] == source.digest)
                    for r in db.execute(
                        "SELECT source,origin,digest FROM desk_origins WHERE workspace=?",
                        (wid,),
                    )
                )
                if inherit:
                    state["localOnly"] = sorted(limited | {source.id})
            db.execute(
                "INSERT INTO sources VALUES(?,?,?)",
                (source.id, wid, source.model_dump_json()),
            )
            db.execute(
                "INSERT INTO desk_origins VALUES(?,?,?,?,?)",
                (
                    wid,
                    source.id,
                    origin,
                    source.digest,
                    json.dumps({**meta, "name": source.name}),
                ),
            )
        known = {
            n.get("zoteroAnnotation")
            for n in state["notes"]
            if n["sourceId"] == source.id
        }
        for annotation in notes:
            tag = annotation["key"] + ":" + str(annotation["version"])
            if tag in known:
                continue
            number, quote = annotation["page"], annotation["quote"]
            if (
                not 1 <= number <= source.pages
                or not quote.strip()
                or len(quote) > 8000
            ):
                skipped += 1
                continue
            page = source.text(workspace, number)
            if page.count(quote) != 1:
                skipped += 1
                continue
            note = Note(
                requestId=secrets.token_hex(16),
                revision=state["revision"],
                action="note",
                sourceId=source.id,
                page=number,
                quote=quote,
                text=annotation["comment"].strip() or "Zotero 划线",
            )
            desk_store.upsert_note(state, note, source, page)
            state["notes"][0]["zoteroAnnotation"] = tag
            known.add(tag)
            imported += 1
        if imported or inherit:
            desk_store.save(db, wid, state)
    return {
        **source.public(),
        "reused": bool(match),
        "localOnly": inherit or source.id in limited,
        "annotations": imported,
        "skipped": skipped,
    }


async def _import(request, name, data, origin, meta, notes=(), connected=None):
    app, wid = request.app.state, request.path_params["id"]
    # Serialize explicit refreshes so a repeated click or retry reuses the existing version.
    if not hasattr(app, "market_ingest"):
        app.market_ingest = asyncio.Lock()
    async with app.market_ingest:
        workspace = await asyncio.to_thread(workspaces.workspace_path, app.root, wid)
        digest = hashlib.sha256(data).hexdigest()
        rows = await asyncio.to_thread(_history, app.root, wid)
        prior = next(
            (r for r in rows if r["origin"] == origin and r["digest"] == digest), None
        )
        if prior:
            _, source = await asyncio.to_thread(
                desk_store.material, app.root, wid, prior["sourceId"]
            )
        else:
            source = await sources.import_file(workspace, name, bytearray(data))
        if connected:
            connected()
        result = await asyncio.to_thread(
            _save, app.root, wid, source, origin, meta, notes
        )
        app.emit(wid, "materials", source.id)
        return JSONResponse(result)


async def folder(request):
    fingerprint = request.path_params["fingerprint"]
    if not re.fullmatch("[a-f0-9]{64}", fingerprint):
        raise HTTPException(400, "请重新选择本地文件夹。")
    await asyncio.to_thread(
        workspaces.workspace_path, request.app.state.root, request.path_params["id"]
    )
    name, data = await sources.read_upload(request)
    return await _import(
        request, name, data, "folder:" + fingerprint, {"kind": "folder"}
    )


class Client:
    """Pin the instance when Zotero supplies a server ID. Never follow URLs via HTTP."""

    def __init__(self, server=None):
        self.server = server

    async def get(self, path, *, plain=False, **params):
        headers = {"Zotero-API-Version": "3"}
        if self.server:
            headers["Zotero-Server-ID"] = self.server
        try:
            async with (
                httpx.AsyncClient(
                    base_url=ZOTERO, timeout=5, trust_env=False, follow_redirects=False
                ) as client,
                client.stream("GET", path, params=params, headers=headers) as response,
            ):
                if response.status_code == 404:
                    raise HTTPException(
                        404,
                        "找不到此条目，或 Zotero 版本不支持此请求。请刷新列表。",
                    )
                if response.status_code != 200:
                    raise HTTPException(
                        409, "无法读取本机 Zotero，请检查本地 API 设置或重新连接。"
                    )
                server = response.headers.get("Zotero-Server-ID", "")
                if self.server is not None and self.server != server:
                    raise HTTPException(409, "本机 Zotero 实例变化，请断开后重新连接。")
                if not re.fullmatch(r"[\w.-]{0,120}", server):
                    raise ValueError
                self.server = server
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > 4_000_000:
                        raise HTTPException(
                            413, "Zotero 返回内容过大，请缩小查询范围。"
                        )
                    body.extend(chunk)
                return body.decode().strip() if plain else json.loads(body)
        except httpx.HTTPError:
            raise HTTPException(
                503,
                "请打开本机 Zotero，在高级设置中允许其他应用通过本地 API 访问后重试。",
            ) from None
        except (ValueError, UnicodeError):
            raise HTTPException(
                502, "Zotero 返回格式异常，请确认本机服务后重试。"
            ) from None


def _object(row):
    if not isinstance(row, dict) or not isinstance(row.get("data"), dict):
        raise HTTPException(502, "本机 Zotero 返回的条目格式不受支持。")
    _key(row.get("key"))
    return row["data"]


def _rows(payload):
    if not isinstance(payload, list):
        raise HTTPException(502, "无法读取本机 Zotero 列表。")
    for row in payload:
        yield row, _object(row)


def _entry(row):
    data = _object(row)
    authors = [
        " ".join(filter(None, [a.get("firstName"), a.get("lastName")]))
        or a.get("name", "")
        for a in data.get("creators", [])[:8]
    ]
    return {
        "key": row["key"],
        "version": row["version"],
        "title": data.get("title") or "未命名条目",
        "author": "、".join(authors),
        "date": data.get("date", ""),
        "type": data.get("itemType", ""),
        "publication": data.get("publicationTitle", ""),
        "doi": data.get("DOI", ""),
    }


def _file_uri(uri, key, name):
    # Only managed storage …/storage/<attachment key>/<expected filename>. Linked
    # files require the regular file picker, never a client-supplied local path.
    parts = urlsplit(uri)
    if (
        parts.scheme != "file"
        or parts.netloc
        or parts.query
        or parts.fragment
        or not sources.safe_filename(name)
    ):
        raise HTTPException(403, "请通过本地文件选择器导入此附件。")
    path = Path(url2pathname(parts.path))
    if (
        not path.is_absolute()
        or str(path).startswith(("//", "\\\\"))
        or path.name != name
        or path.parent.name != key
        or path.parent.parent.name != "storage"
        or path.suffix.lower() != ".pdf"
    ):
        raise HTTPException(
            403, "此附件不在 Zotero 的本地附件目录中，请从文件夹手动选择。"
        )
    try:
        sources.checked_child(path)
        if not path.is_file() or path.stat().st_size > sources.MAX_BYTES:
            raise HTTPException(413, "附件尚未下载或超过 32 MiB。")
        with path.open("rb") as fp:
            data = fp.read(sources.MAX_BYTES + 1)
        if len(data) > sources.MAX_BYTES or b"%PDF-" not in data[:1024]:
            raise HTTPException(422, "附件格式不支持，请选择已下载的 PDF。")
        return data
    except OSError:
        raise HTTPException(409, "请确认附件已下载并可读取。") from None


def _pdf(row, parent):
    data = _object(row)
    if (
        data.get("itemType") != "attachment"
        or data.get("contentType") != "application/pdf"
        or data.get("parentItem", row["key"]) != parent
    ):
        return None
    return {
        "key": row["key"],
        "version": row["version"],
        "name": data.get("filename") or data.get("title"),
        "managed": data.get("linkMode") in ("imported_file", "imported_url"),
    }


async def _children(client, parent):
    return await client.get(f"items/{_key(parent)}/children", limit=100)


async def _notes(client, key):
    annotations = []
    for row, data in _rows(await _children(client, key)):
        if data.get("itemType") != "annotation" or data.get("parentItem") != key:
            continue
        try:
            index = json.loads(data["annotationPosition"])["pageIndex"]
            if type(index) is not int or index < 0:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        quote = data.get("annotationText", "")
        comment = data.get("annotationComment", "")
        if quote and len(comment) <= 16000:
            annotations.append(
                {
                    "key": row["key"],
                    "version": row["version"],
                    "page": index + 1,
                    "quote": quote,
                    "comment": comment,
                }
            )
    return annotations


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: str
    collection: str = ""
    search: str = Field(default="", max_length=250)
    start: int = Field(default=0, ge=0, le=1000000)
    item: str = ""
    attachment: str = ""
    version: int = Field(default=0, ge=0)
    itemVersion: int = Field(default=0, ge=0)
    annotations: dict[str, int] = Field(default_factory=dict, max_length=100)
    digest: str = ""
    session: str = ""


async def zotero(request):
    app, wid = request.app.state, request.path_params["id"]
    await asyncio.to_thread(workspaces.workspace_path, app.root, wid)
    cmd = Query.model_validate(await request.json())
    who = (request.state.client_id, wid)
    if not hasattr(app, "zotero_sessions"):
        app.zotero_sessions = {}
    sessions = app.zotero_sessions
    if cmd.action == "disconnect":
        ticket = sessions.get(who)
        if ticket and ticket[0] == cmd.session:
            sessions.pop(who)
        return JSONResponse({})
    from . import preferences
    if preferences.no_external(wid):
        raise HTTPException(403,"本项目未允许外部连接。仍可使用已导入的本机副本。")
    if cmd.action == "connect":
        client = Client()
        collections = await client.get("collections", limit=100)
        session = secrets.token_hex(16)
        sessions[who] = (session, client.server)
        return JSONResponse(
            {
                "session": session,
                "collections": [
                    {"key": row["key"], "name": data["name"]}
                    for row, data in _rows(collections)
                ],
            }
        )

    def connected():
        if preferences.no_external(wid):
            raise HTTPException(403,"项目已停用外部连接。")
        ticket = sessions.get(who)
        if not ticket or ticket[0] != cmd.session:
            raise HTTPException(409, "已断开 Zotero，请重新连接。")
        return ticket[1]

    client = Client(connected())
    if cmd.action == "list":
        prefix = f"collections/{_key(cmd.collection)}/" if cmd.collection else ""
        params = {"q": cmd.search} if cmd.search else {}
        rows = await client.get(
            prefix + "items/top", limit=25, start=cmd.start, **params
        )
        connected()
        return JSONResponse({"entries": [_entry(row) for row, _ in _rows(rows)]})
    if cmd.action == "files":
        key = _key(cmd.item)
        entry = await client.get(f"items/{key}")
        if _object(entry).get("itemType") == "attachment":
            files = [_pdf(entry, key)]
        else:
            files = [_pdf(row, key) for row, _ in _rows(await _children(client, key))]
        connected()
        return JSONResponse(
            {"item": _entry(entry), "attachments": [f for f in files if f]}
        )
    if cmd.action == "notes":
        notes = await _notes(client, _key(cmd.attachment))
        connected()
        return JSONResponse({"notes": notes})
    if cmd.action not in ("import", "check"):
        raise HTTPException(400, "未知的 Zotero 操作。")
    key, attachment = _key(cmd.item), _key(cmd.attachment)
    item = _entry(await client.get(f"items/{key}"))
    file = _pdf(await client.get(f"items/{attachment}"), key)
    if (
        not file
        or not file["managed"]
        or item["key"] != key
        or file["key"] != attachment
    ):
        raise HTTPException(403, "请选择此条目的本机 PDF 附件。")
    uri = await client.get(f"items/{attachment}/file/view/url", plain=True)
    connected()
    raw = await asyncio.to_thread(_file_uri, uri, attachment, file["name"])
    digest = hashlib.sha256(raw).hexdigest()
    connected()
    if cmd.action == "check":
        return JSONResponse(
            {
                "changed": digest != cmd.digest
                or item["version"] != cmd.itemVersion
                or file["version"] != cmd.version
            }
        )
    if item["version"] != cmd.itemVersion or file["version"] != cmd.version:
        raise HTTPException(409, CHANGED)
    selected = []
    if cmd.annotations:
        selected = [
            n
            for n in await _notes(client, attachment)
            if cmd.annotations.get(n["key"]) == n["version"]
        ]
        if len(selected) != len(cmd.annotations):
            raise HTTPException(409, CHANGED)
    connected()
    origin = (
        f"zotero:{client.server}:{key}:{attachment}:{item['version']}:{file['version']}"
    )
    return await _import(
        request,
        file["name"],
        raw,
        origin,
        {"kind": "zotero", "item": item, "attachment": file},
        selected,
        connected,
    )


routes = [
    Route(BASE + "/origins", history),
    Route(BASE + "/zotero", zotero, methods=["POST"]),
    Route(BASE + "/folder/{fingerprint}/materials", folder, methods=["POST"]),
]
