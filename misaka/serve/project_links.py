"""Pair one CLI project with explicitly selected desk studies on the existing runner."""

from __future__ import annotations

import asyncio
import json
import secrets
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.config import VERSION
from misaka.core.research import desk_scope
from misaka.serve import (
    desk,
    desk_model,
    desk_store,
    preferences,
    project_history,
    sources,
    workspaces,
)
from misaka.serve.contracts import Identifier

ENDPOINT = "/api/v1/workspaces/{id}/project-link"


class _Message(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class _Scope(_Message):
    sourceId: Identifier
    first: int = Field(ge=1)
    last: int = Field(ge=1)
    limit: int = Field(ge=0, le=5000)


class _Link(_Message):
    action: Literal["preview", "connect", "issue", "disconnect", "archive"]
    directory: Identifier | None = None
    grant: Identifier | None = None
    linkId: Identifier | None = None
    version: int | None = None
    fingerprint: Identifier | None = None
    history: bool = False
    runIds: list[Identifier] = Field(default_factory=list, max_length=50)
    proposal: _Scope | None = None


class _Command(_Message):
    identity: Identifier
    requestId: Identifier
    action: Literal["list", "verify", "plan", "resume", "stop"]
    runId: Identifier | None = None
    question: str | None = Field(default=None, min_length=2, max_length=4000)
    engine: Literal["native"] | None = None
    mode: Literal["standard","deep"] = "standard"
    planApproval: bool = True

    def stamp(self):
        # Existing handoff receipts predate native proposals.
        data = self.model_dump()
        if self.engine is None:
            for key in ("engine", "mode", "planApproval"):
                data.pop(key)
        return desk_store.request_digest(data)


class _Report(_Message):
    action: Literal["preview", "import"]
    linkId: Identifier
    runId: Identifier
    digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    originalDigest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def _reject():
    raise HTTPException(403, "项目连接未授权、已断开或目录已变动，请在桌面端重新核对。")


def _tables(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS project_links(workspace TEXT PRIMARY KEY, data TEXT NOT NULL)"
    )
    db.execute("""CREATE TABLE IF NOT EXISTS project_link_receipts(
        link TEXT, operation TEXT, digest TEXT, run TEXT, PRIMARY KEY(link, operation))""")
    db.execute("""CREATE TABLE IF NOT EXISTS project_link_history(
        workspace TEXT, link TEXT, snapshot TEXT, PRIMARY KEY(workspace, link))""")


def _set(db, wid, link):
    db.execute(
        "INSERT OR REPLACE INTO project_links VALUES(?,?)", (wid, json.dumps(link))
    )


def _get(db, wid):
    row = db.execute(
        "SELECT data FROM project_links WHERE workspace=?", (wid,)
    ).fetchone()
    return json.loads(row[0]) if row else None


def _check(root, link):
    folder = Path(link["directory"])
    if project_history.project(folder, root).identity != link["identity"]:
        _reject()
    return folder


def _scope(root, wid, state, spec):
    if not spec:
        return None
    _, source = desk_store.material(root, wid, spec.sourceId)
    if (
        not 1 <= spec.first <= spec.last <= source.pages
        or spec.last - spec.first >= 500
    ):
        raise HTTPException(400, "请选择有效页段，最多 500 页。")
    if spec.limit == 0:
        if spec.sourceId != state["sampleId"]:
            raise HTTPException(400, "仅六页示例可使用零调用演示。")
    else:
        desk_store.require_shareable(state, [source.id])
    return {**spec.model_dump(), "name": source.name, "version": source.digest}


def _summary(run):
    # Never return notes, user drafts, sealed readings, model prompts or tool arguments.
    result = {
        k: run.get(k)
        for k in (
            "id",
            "nativeRunId",
            "driver",
            "phase",
            "planApproval",
            "waitingReason",
            "question",
            "status",
            "planVersion",
            "mode",
            "model",
            "used",
            "limit",
            "practice",
        )
    }
    result["remaining"] = max(0, run["limit"] - run["used"])
    result["receipts"] = [
        {k: item.get(k) for k in ("id", "taskId", "status", "tokens", "pages")}
        for item in run["receipts"]
    ]
    result["materials"] = [
        {k: item.get(k) for k in ("sourceId", "name", "sourceVersion", "ranges")}
        for item in desk_scope.materials(run)
    ]
    result["evidence"] = [
        {k: item.get(k) for k in ("id", "sourceId", "version", "page", "start", "end")}
        for item in run["sources"]
    ]
    return result


def _available(state, link=None):
    return [
        _summary(r)
        for r in state["runs"]
        if r["status"] != "revoked" and (link is None or _selected(link, r))
    ]


def _selected(link, run):
    return run["id"] in link["runIds"] and link.get("approvedVersions", {}).get(
        run["id"]
    ) == run.get("planVersion", 1)


def _view(root, wid):
    with desk_store.transaction(root, wid) as (db, state):
        _tables(db)
        link = _get(db, wid)
        result = {
            "revision": state["revision"],
            "runs": _available(state),
            "sampleId": state["sampleId"],
            "materials": workspaces.material_list(root, wid, None),
            "agentVersion": VERSION,
            "link": link,
        }
        archive = db.execute(
            "SELECT snapshot FROM project_link_history WHERE workspace=? ORDER BY rowid DESC LIMIT 1",
            (wid,),
        ).fetchone()
        if archive:
            result["archive"] = json.loads(archive[0])
    if link:
        try:
            folder = _check(root, link)
            result["history"] = project_history.inspect(folder, details=link["history"])
        except HTTPException:
            result["unavailable"] = True
    return result


def _inspect(root, choice):
    if choice != project_history.project(choice.directory, root):
        _reject()
    data = project_history.inspect(choice.directory)
    return {
        "folder": str(choice.directory),
        "name": choice.directory.name,
        "history": data,
        "version": VERSION,
        "fingerprint": desk_store.request_digest(data),
    }


def _change(root, wid, data, choice=None):
    with desk_store.transaction(root, wid) as (db, state):
        _tables(db)
        link = _get(db, wid)
        if (link or {}).get("id") != data.linkId:
            _reject()
        if data.action == "disconnect" and link:
            db.execute("DELETE FROM project_links WHERE workspace=?", (wid,))
            return
        if data.action == "archive" and link and link["history"]:
            history = project_history.inspect(_check(root, link), details=True)
            if history["format"] not in ("current", "legacy"):
                raise HTTPException(409, "无法核对原记录结构。")
            db.execute(
                "INSERT OR IGNORE INTO project_link_history VALUES(?,?,?)",
                (wid, link["id"], json.dumps(history)),
            )
            return
        if data.action != "connect" or link or not choice:
            _reject()
        desk_store.require_version(state, data.version)
        if not (data.history or data.runIds or data.proposal):
            raise HTTPException(400, "请至少选择一项共享范围。")
        preview = _inspect(root, choice)
        if data.fingerprint != preview["fingerprint"]:
            raise HTTPException(409, "CLI 研究状态有变，请重新选择并核对。")
        if not set(data.runIds) <= {r["id"] for r in _available(state)}:
            _reject()
        proposal = _scope(root, wid, state, data.proposal)
        versions = {
            r["id"]: r.get("planVersion", 1)
            for r in state["runs"]
            if r["id"] in data.runIds
        }
        _set(
            db,
            wid,
            {
                "id": secrets.token_hex(16),
                "directory": str(choice.directory),
                "identity": choice.identity,
                "history": data.history,
                "runIds": data.runIds,
                "approvedVersions": versions,
                "proposal": proposal,
            },
        )


async def manage(request):
    if not request.state.is_desktop:
        _reject()
    root, wid = request.app.state.root, request.path_params["id"]
    if request.method == "POST":
        data = _Link.model_validate(await request.json())
        if data.action == "preview":
            choice = workspaces._consume(request, "preview", data.directory)
            info = await asyncio.to_thread(_inspect, root, choice)
            return JSONResponse(
                {**info, "grant": workspaces._issue(request, "link:" + wid, choice)}
            )
        if data.action == "issue":
            view = await asyncio.to_thread(_view, root, wid)
            link = view["link"]
            if (
                not link
                or link["id"] != data.linkId
                or view.get("unavailable")
                or not (link["proposal"] or link["runIds"])
            ):
                _reject()
            auth = request.app.state.auth
            code = auth.issue_code(project_link=wid + ":" + link["id"])
            return JSONResponse(
                {"code": f"{request.url.port or 80}-{code}", "seconds": auth.CODE_TTL}
            )
        choice = (
            workspaces._consume(request, "link:" + wid, data.grant)
            if data.action == "connect"
            else None
        )
        async with _transfer_lock(request.app):
            await asyncio.to_thread(_change, root, wid, data, choice)
    return JSONResponse(await asyncio.to_thread(_view, root, wid))


def _validate(db, root, wid, grant, data):
    link = _get(db, wid)
    if not link or link["id"] != grant or link["identity"] != data.identity:
        _reject()
    _check(root, link)
    if data.runId and data.runId not in link["runIds"]:
        _reject()
    return link


def _receipt(db, grant, data):
    prior = db.execute(
        "SELECT digest,run FROM project_link_receipts WHERE link=? AND operation=?",
        (grant, data.requestId),
    ).fetchone()
    if prior and prior[0] != data.stamp():
        raise HTTPException(409, "原操作编号已被其他请求使用。")
    return prior[1] if prior else None


def _result(root, wid, grant, data):
    with desk_store.transaction(root, wid) as (db, state):
        link = _validate(db, root, wid, grant, data)
        if any(_selected(link, r) and r.get("driver") == "native" for r in state["runs"]):
            from misaka.serve import desk_native_sync
            desk_native_sync.sync(db, root, wid, state)
        prior = _receipt(db, grant, data)
        selected = data.runId or prior
        rows = _available(state, link)
        if selected:
            rows = [desk_store.find(rows, selected)]
            if data.action == "verify":
                desk_store.permitted(
                    root, wid, desk_store.find(state["runs"], selected)
                )
        return {
            "revision": state["revision"],
            "runs": rows,
            "requestId": data.requestId,
            "proposal": link["proposal"],
            "recorded": bool(prior),
            "sourcesVerified": data.action == "verify",
        }


def _report_scope(db, root, wid, data):
    link = _get(db, wid)
    if not link or link["id"] != data.linkId or not link["history"]:
        _reject()
    folder = _check(root, link)
    target = workspaces.workspace_path(root, wid)
    if folder.is_relative_to(target) or target.is_relative_to(folder):
        raise HTTPException(409, "迁移副本需要与原目录独立的工作台项目。")
    return folder, target


def _report_preview(root, wid, data):
    with desk_store.transaction(root, wid) as (db, state):
        _tables(db)
        folder, target = _report_scope(db, root, wid, data)
        record = project_history.report(folder, data.runId)
        if data.action == "import" and (
            data.digest != record["digest"]
            or data.originalDigest != record["originalDigest"]
        ):
            raise HTTPException(409, "原件或脱敏副本与预览不符，请重新确认。")
        key = record["runId"] + ":" + record["originalDigest"]
        record["sourceId"] = state.get("linkedReports", {}).get(key, {}).get("sourceId")
        return record, target, key


def _save_copy(root, wid, data, record, source, key):
    with desk_store.transaction(root, wid) as (db, state):
        _report_scope(db, root, wid, data)
        previous = state.setdefault("linkedReports", {}).get(key)
        if previous:
            return previous
        db.execute(
            "INSERT INTO sources VALUES(?,?,?)",
            (source.id, wid, source.model_dump_json()),
        )
        state.setdefault("localOnly", []).append(source.id)
        item = {k: v for k, v in record.items() if k not in ("body", "question")}
        item["sourceId"] = source.id
        state["linkedReports"][key] = item
        desk_store.save(db, wid, state)
        return item


def _transfer_lock(app):
    if not hasattr(app.state, "project_transfer"):
        app.state.project_transfer = asyncio.Lock()
    return app.state.project_transfer


async def transfer(request):
    if not request.state.is_desktop:
        _reject()
    root, wid = request.app.state.root, request.path_params["id"]
    data = _Report.model_validate(await request.json())
    async with _transfer_lock(request.app):
        record, target, key = await asyncio.to_thread(_report_preview, root, wid, data)
        if data.action == "preview" or record.get("sourceId"):
            return JSONResponse(record)
        source = await sources.import_file(
            target, record["name"], bytearray(record["body"], "utf8")
        )
        item = await asyncio.to_thread(_save_copy, root, wid, data, record, source, key)
    request.app.state.emit(wid, "materials", item["sourceId"])
    return JSONResponse(item)


async def command(request):
    app, root = request.app, request.app.state.root
    if not request.state.project_link:
        _reject()
    wid, grant = request.state.project_link.split(":", 1)
    data = _Command.model_validate(await request.json())
    if data.engine and data.action != "plan" or not data.engine and (data.mode != "standard" or not data.planApproval):
        _reject()
    if bool(data.runId) != (data.action in {"verify", "resume", "stop"}) or bool(
        data.question
    ) != (data.action == "plan"):
        _reject()
    current = await asyncio.to_thread(_result, root, wid, grant, data)
    if data.action in ("list", "verify") or current["recorded"]:
        return JSONResponse(current)
    body = {
        "action": data.action,
        "requestId": data.requestId,
        "revision": current["revision"],
    }
    if data.action == "plan":
        scope = current["proposal"]
        if not scope:
            _reject()
        with preferences.research_scope(wid):
            model = (
                "演示"
                if not scope["limit"]
                else (await desk_model.inspect_setup()).coordinatorModel
            )
        body.update(
            question=data.question,
            sourceId=scope["sourceId"],
            first=scope["first"],
            last=scope["last"],
            model=model,
            limit=scope["limit"],
            practice=not scope["limit"],
            mode="standard",
            members=[],
            independent=False,
            planVersion=1,
        )
        if data.engine:
            from misaka.serve import research
            configured = await research.executable_models(wid)
            body.update(engine="native", mode=data.mode, planApproval=data.planApproval,
                        model=configured["model"], members=list(configured["sisterModels"]),
                        memberModels=configured["sisterModels"])
    else:
        body.update(runId=data.runId, planVersion=current["runs"][0]["planVersion"])

    def guard(db, state):
        link = _validate(db, root, wid, grant, data)
        if data.action == "plan":
            scope = link["proposal"]
            if not scope or len(link["runIds"]) >= 50:
                _reject()
            _, source = desk_store.material(root, wid, scope["sourceId"])
            if source.digest != scope["version"]:
                _reject()
        else:
            run = desk_store.find(state["runs"], data.runId)
            if not _selected(link, run) or run["status"] == "revoked" or run.get("_goalId"):
                _reject()
            if data.action == "resume" and any(
                r["status"] in {"unknown", "reserved"} for r in run["receipts"]
            ):
                raise HTTPException(409, "有未确定的调用，请先在原工作台核对。")

    def record(db, state):
        rid = data.runId
        if data.action == "plan":
            link = _get(db, wid)
            rid = state["runs"][0]["id"]
            link["runIds"].append(rid)
            link["approvedVersions"][rid] = state["runs"][0]["planVersion"]
            _set(db, wid, link)
        db.execute(
            "INSERT INTO project_link_receipts VALUES(?,?,?,?)",
            (grant, data.requestId, data.stamp(), rid),
        )

    await desk.submit(
        app, wid, "link:" + grant, "link:" + grant, body, guard=guard, on_commit=record
    )
    app.state.emit(wid, "research", data.runId or wid)
    return JSONResponse(await asyncio.to_thread(_result, root, wid, grant, data))


routes = [
    Route(ENDPOINT, manage, methods=["GET", "POST"]),
    Route(ENDPOINT + "/report", transfer, methods=["POST"]),
    Route("/api/v1/project-link/command", command, methods=["POST"]),
]
