"""Project-scoped read-only copies. No credentials, task handles or source paths are accepted."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.serve import exports, workspaces


class Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Visible(Fields):
    role: Literal["user", "assistant", "report"]
    text: str = Field(min_length=1, max_length=800_000)


class Record(Fields):
    kind: Literal["session", "research"]
    name: str = Field(min_length=1, max_length=255, pattern=r"^[^/\\\x00-\x1f]+$")
    title: str = Field(max_length=240)
    messages: list[Visible] = Field(min_length=1, max_length=10000)


class Action(Fields):
    action: Literal["preview", "import", "search", "open"]
    record: Record | None = None
    digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    query: str = Field(default="", max_length=160)
    offset: int = Field(default=0, ge=0)


def _safe(text):
    value = exports.public_text(text.strip())
    pattern = r"(?i)\b(?:bearer\s+\S+|sk-[\w-]{8,}|(?:api[_-]?key|step_5_api|managerToken|authorization)\b.{0,2}[:=].*)"
    return re.sub(pattern, "[已隐藏凭据]", value)


def preview(record):
    data = {"kind": record.kind, "name": _safe(record.name), "title": _safe(record.title),
            "messages": [{"role": msg.role, "text": _safe(msg.text)} for msg in record.messages if msg.text.strip()]}
    if not data["messages"] or any((m["role"] == "report") != (record.kind == "research") for m in data["messages"]):
        raise HTTPException(400, "没有符合类型的可见记录。")
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return {**data, "id": hashlib.sha256(encoded).hexdigest()}


def handle(root, wid, cmd):
    workspaces.workspace_path(root, wid)
    if cmd.action in ("preview", "import"):
        if cmd.record is None:
            raise HTTPException(400, "请选择记录并核对导入预览。")
        row = preview(cmd.record)
        if cmd.action == "preview":
            return row
        if row["id"] != cmd.digest:
            raise HTTPException(409, "内容已变化，请重新预览。")
    with workspaces.catalog(root) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS imported_history(
            workspace TEXT, digest TEXT, record TEXT, searchable TEXT, PRIMARY KEY (workspace, digest))""")
        if cmd.action == "import":
            searchable = "\n".join([row["title"], row["name"], *(m["text"] for m in row["messages"])])
            saved = db.execute("INSERT OR IGNORE INTO imported_history VALUES (?,?,?,?)",
                               (wid, row["id"], json.dumps(row, ensure_ascii=False), searchable.casefold()))
            return {"id": row["id"], "added": saved.rowcount == 1}
        if cmd.action == "open":
            found = db.execute("SELECT record FROM imported_history WHERE workspace=? AND digest=?",
                               (wid, cmd.digest)).fetchone()
            if not found:
                raise HTTPException(404, "本项目内没有这份历史副本。")
            return json.loads(found[0])
        results = db.execute("""SELECT record FROM imported_history WHERE workspace=? AND instr(searchable,?)>0
                             ORDER BY rowid DESC LIMIT 31 OFFSET ?""", (wid, cmd.query.strip().casefold(), cmd.offset))
        rows = []
        for entry in results:
            item = json.loads(entry[0])
            item["count"] = len(item.pop("messages"))
            rows.append(item)
        return {"items": rows[:30], "more": len(rows)>30}


async def dispatch(request):
    cmd = Action.model_validate(await request.json())
    data = await asyncio.to_thread(handle, request.app.state.root, request.path_params["id"], cmd)
    return JSONResponse(data)


routes = [Route("/api/v1/workspaces/{id}/migration", dispatch, methods=["POST"])]
