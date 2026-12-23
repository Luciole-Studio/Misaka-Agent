"""Structured, local-only operations on an existing native session or material."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from copy import deepcopy
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.core.session_manager import SessionManager
from misaka.core.session_write_lock import SessionWriteConflictError, SessionWriteLock
from misaka.serve.generation import Settings

from . import sessions, worker, workspaces
from .action_catalog import (
    CONTRACT_VERSION,
    SESSION_CHANGES,
    action_ids,
    catalog,
    contract,
)
from .contracts import Identifier


class Parameters(BaseModel):
    """Typed superset; the selected action admits only its declared fields."""

    model_config = ConfigDict(strict=True, extra="forbid")

    query: str | None = Field(default=None, max_length=4000)
    term: str | None = Field(default=None, max_length=128)
    text: str | None = Field(default=None, max_length=32000)
    question: str | None = Field(default=None, max_length=8000)
    summary: str | None = Field(default=None, max_length=12000)
    quote: str | None = Field(default=None, max_length=4096)
    title: str | None = Field(default=None, max_length=160)
    body: str | None = Field(default=None, max_length=8000)
    steps: str | None = Field(default=None, max_length=2000)
    actual: str | None = Field(default=None, max_length=2000)
    expected: str | None = Field(default=None, max_length=2000)
    kind: str | None = None
    category: str | None = None
    focus: str | None = Field(default=None, max_length=4000)
    sourceIds: list[Identifier] | None = Field(default=None, max_length=12)
    entryId: Identifier | None = None
    runId: Identifier | None = None
    readingId: Identifier | None = None
    nodeId: Identifier | None = None
    taskId: Identifier | None = None
    methodId: Identifier | None = None
    bundleId: Identifier | None = None
    connectionId: Identifier | None = None
    presetId: Identifier | None = None
    directoryGrant: Identifier | None = None
    member: Identifier | None = None
    model: str | None = Field(default=None, min_length=1, max_length=650)
    expectedProvider: str | None = Field(default=None, min_length=1, max_length=128)
    expectedModel: str | None = Field(default=None, min_length=1, max_length=512)
    generationSettings: Settings | None = None
    maxCalls: int | None = Field(default=None, ge=1, le=2**63 - 1)
    maxNodes: int | None = Field(default=None, ge=1, le=30)
    maxDepth: int | None = Field(default=None, ge=1, le=5)
    parallel: int | None = Field(default=None, ge=1, le=4)
    sisterParallel: int | None = Field(default=None, ge=1, le=4)
    limit: int | None = Field(default=None, ge=1, le=5000)
    mode: str | None = None
    outputLanguage: str | None = None
    lenses: list[Identifier] | None = Field(default=None, max_length=4)
    using: list[Identifier] | None = Field(default=None, max_length=8)
    carry: bool | None = None


_LEGACY_PARAMETERS = {
    "summary": "summary",
    "quote": "quote",
    "sourceIds": "sourceIds",
    "entryId": "entryId",
}


def normalized_parameters(action, parameters):
    """Return only declared parameters, including their documented defaults."""
    result = {}
    for spec in contract(action)["parameters"]:
        name = spec["name"]
        value = getattr(parameters, name, None)
        if isinstance(value, Settings):
            value = value.model_dump(exclude_unset=True)
        elif isinstance(value, list):
            value = list(value)
        if value is None and spec["default"] is not None:
            value = deepcopy(spec["default"])
        result[name] = value
    return result


def _validate_parameters(action, parameters):
    try:
        specs = contract(action)["parameters"]
    except KeyError:
        raise ValueError("未知桌面动作。") from None
    allowed = {spec["name"] for spec in specs}
    unknown = parameters.model_fields_set - allowed
    if unknown:
        raise ValueError("此动作不接受参数：" + "、".join(sorted(unknown)))
    values = normalized_parameters(action, parameters)
    for spec in specs:
        name = spec["name"]
        value = values[name]
        if spec["required"] and (
            value is None or value == "" or value == [] or
            (isinstance(value, str) and not value.strip())
        ):
            raise ValueError(f"缺少必填参数：{name}")
        if value is not None and spec["options"] and value not in spec["options"]:
            raise ValueError(f"参数取值无效：{name}")
    if values.get("sourceIds") and len(values["sourceIds"]) != len(set(values["sourceIds"])):
        raise ValueError("每份材料只能选择一次。")
    if action == "read" or action.startswith("read."):
        for name in ("lenses", "using"):
            if values.get(name) and len(values[name]) != len(set(values[name])):
                raise ValueError(f"参数重复：{name}")
    if action == "chat" and bool(values.get("expectedProvider")) != bool(values.get("expectedModel")):
        raise ValueError("服务商和模型必须成对确认。")
    return values


class Action(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    requestId: Identifier
    workspaceId: Identifier
    action: Identifier
    sessionId: Identifier | None = None
    ownerInstanceId: Identifier | None = None
    revision: int = Field(default=0, ge=0)
    entryId: Identifier | None = None
    summary: str = Field(default="", max_length=12000)
    quote: str = Field(default="", max_length=4096)
    sourceIds: list[Identifier] = Field(default_factory=list, max_length=12)
    confirmation: str = Field(default="", max_length=128)
    parameters: Parameters | None = None

    @model_validator(mode="after")
    def validate_payload(self):
        if self.action not in action_ids():
            raise ValueError("未知桌面动作。")
        legacy = self.parameters is None
        supplied = self.parameters or Parameters()
        values = supplied.model_dump(exclude_unset=True)
        declared = {spec["name"] for spec in contract(self.action)["parameters"]}
        for envelope_name, parameter_name in _LEGACY_PARAMETERS.items():
            if envelope_name not in self.model_fields_set:
                continue
            previous = getattr(self, envelope_name)
            if parameter_name not in declared:
                if previous not in (None, "", []):
                    raise ValueError(f"此动作不接受参数：{parameter_name}")
                continue
            if parameter_name in values and values[parameter_name] != previous:
                raise ValueError(f"参数冲突：{parameter_name}")
            values[parameter_name] = previous
        parameters = Parameters.model_validate(values)
        allowed = {spec["name"] for spec in contract(self.action)["parameters"]}
        unknown = parameters.model_fields_set - allowed
        if unknown:
            raise ValueError("此动作不接受参数：" + "、".join(sorted(unknown)))
        object.__setattr__(self, "parameters", parameters)
        if legacy:
            # Old v1 packets keep their historical digest byte-for-byte.
            self.__pydantic_fields_set__.discard("parameters")
        return self

    def digest(self):
        if "parameters" not in self.model_fields_set:
            return hashlib.sha256(
                self.model_dump_json(exclude={"confirmation", "parameters"}).encode()
            ).hexdigest()
        payload = self.model_dump(exclude={"confirmation", "parameters"}, mode="json")
        payload["contractVersion"] = CONTRACT_VERSION
        payload["parameters"] = normalized_parameters(self.action, self.parameters)
        body = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
        return hashlib.sha256(body).hexdigest()


def _confirmation(manager, cmd):
    return hmac.digest(manager.instance, cmd.digest().encode(), "sha256").hex()


def _check_confirmation(manager, cmd, *, required=True):
    token = _confirmation(manager, cmd)
    if not cmd.confirmation:
        if required:
            raise HTTPException(409, "请先预览并确认当前操作。")
        return
    if not cmd.confirmation.isascii() or not hmac.compare_digest(token, cmd.confirmation):
        raise HTTPException(409, "请先预览并确认当前操作。")


def _execution_plan(row):
    execution = row["execution"]
    if execution["handler"] == "session":
        steps = ["validate-session", "check-owner-and-revision"]
        steps.append("apply-confirmed-change" if execution["writes"] else "read-session-tree")
    elif execution["handler"] == "verify":
        steps = ["resolve-selected-materials", "locate-exact-quotation"]
    else:
        steps = ["validate-parameters", "open-workbench-entry"]
    return {
        "mode": execution["mode"],
        "handler": execution["handler"],
        "steps": steps,
        "sideEffects": execution["sideEffects"],
        "delegateRoute": execution["delegateRoute"],
        "guiPath": row["guiPath"],
    }


def _envelope(manager, cmd, row, result, *, token=None):
    payload = {
        **result,
        "requestId": cmd.requestId,
        "action": cmd.action,
        "contractVersion": CONTRACT_VERSION,
        "parameters": normalized_parameters(cmd.action, cmd.parameters),
        "executionPlan": _execution_plan(row),
        "cost": deepcopy(row["cost"]),
        "permission": deepcopy(row["permission"]),
        "recipient": deepcopy(row["recipient"]),
        "guiPath": row["guiPath"],
        "confirmationDigest": cmd.digest(),
    }
    if token is not None:
        payload["confirmation"] = token
    return payload


def _verify(root, cmd):
    parameters = cmd.parameters
    if not parameters.sourceIds or not parameters.quote.strip():
        raise HTTPException(400, "请选择材料并填写原句。")
    folder, sources = workspaces.selected(root, cmd.workspaceId, parameters.sourceIds)
    pages, hits, complete = 0, [], True
    for source in sources:
        source.path(folder)
        for page in range(1, source.pages + 1):
            if pages >= 2000 or len(hits) >= 100:
                complete = False
                break
            text = source.text(folder, page)
            pages += 1
            offset = text.find(parameters.quote)
            if offset >= 0:
                hits.append(
                    {
                        "sourceId": source.id,
                        "name": source.name,
                        "page": page,
                        "start": offset,
                        "end": offset + len(parameters.quote),
                        "quote": parameters.quote,
                    }
                )
    return {"hits": hits, "scanned": pages, "complete": complete, "calls": 0}


def _entries(manager):
    # Only completed turns can become branch heads. Never return an internal prompt.
    rows = []
    ancestors = {}
    for entry in manager.getEntries():
        parent = ancestors.get(entry.get("parentId"))
        local = (
            entry.get("type") == "custom" and entry.get("customType") == worker.LOCAL
        )
        reply = (
            entry.get("type") == "message"
            and entry["message"].get("role") == "assistant"
        )
        if local or (
            reply
            and entry["message"].get("stopReason")
            not in ("toolUse", "error", "aborted")
        ):
            value = entry["data"]["text"] if local else worker._text(entry["message"])
            if value:
                rows.append(
                    {
                        "id": entry["id"],
                        "parent": parent,
                        "label": value[:120],
                        "local": local,
                    }
                )
                parent = entry["id"]
        ancestors[entry["id"]] = parent
    return rows


def _session_tree(manager, cmd):
    """Recompute a read-only tree for a duplicate receipt without storing its text."""
    if not cmd.sessionId:
        raise HTTPException(400, "未知会话操作。")
    if cmd.ownerInstanceId != manager._owner(cmd.sessionId):
        raise HTTPException(409, worker.BUSY)
    row, path, cwd = manager._lookup(cmd.sessionId)
    if row["workspaceId"] != cmd.workspaceId:
        raise HTTPException(403, "该会话不属于当前项目。")
    try:
        with (
            manager._reserve(cmd.sessionId, path),
            SessionWriteLock.acquire(str(path)) as lock,
        ):
            row = manager.ledger.row(cmd.sessionId)
            if row["revision"] != cmd.revision:
                raise HTTPException(409, "会话已变更，请刷新。")
            worker.check_file(path, cmd.sessionId, cwd, row["stamp"])
            native = SessionManager.openWritable(str(path), writer_lock=lock)
            return {"entries": _entries(native), "calls": 0}
    except SessionWriteConflictError:
        raise HTTPException(409, worker.BUSY) from None


def _receipt(manager, cmd):
    return manager.ledger.receipt(cmd.requestId, cmd.digest())


def _change(manager, cmd, path, row, native):
    sid = cmd.sessionId
    if cmd.action == "session.compact":
        if not cmd.parameters.summary.strip():
            raise HTTPException(400, "请先确认保留的摘要。")
    elif cmd.action == "session.fork":
        if not any(x["id"] == cmd.parameters.entryId for x in _entries(native)):
            raise HTTPException(409, "分支位置无效。")
    elif not native.getLeafId():
        raise HTTPException(409, "当前会话尚无内容。")
    with manager.ledger.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM requests WHERE id=?", (cmd.requestId,)).fetchone():
            raise HTTPException(409, "请使用新的请求编号。")
        cursor = db.execute(
            "INSERT OR IGNORE INTO session_operations VALUES(?,?,NULL)",
            (cmd.requestId, cmd.digest()),
        )
        if not cursor.rowcount:
            prior = db.execute(
                "SELECT digest,result FROM session_operations WHERE id=?",
                (cmd.requestId,),
            ).fetchone()
            if prior[0] != cmd.digest():
                raise HTTPException(409, "请求编号已用于其他操作。")
            return json.loads(prior[1]) if prior[1] else {
                "requestId": cmd.requestId, "status": "unknown"}
    if cmd.action == "session.compact":
        native.appendCompaction(cmd.parameters.summary, None, 0, details={"origin": "author"})
        manager.ledger.advance(sid, stamp=worker.stamp(path))
    else:
        # The branch owns its own transcript. The parent file stays unchanged.
        fork = SessionManager.open(str(path))
        leaf = cmd.parameters.entryId if cmd.action == "session.fork" else fork.getLeafId()
        target = Path(fork.createBranchedSession(leaf))
        title = row["title"][:145] + (" · 分支" if cmd.parameters.entryId else " · 副本")
        fork.appendSessionInfo(title)
        fork.rewrite_file()
        sid = fork.getSessionId()
        manager.ledger.add(
            sid, cmd.workspaceId, title, target.name, worker.stamp(target)
        )
    result = {"requestId": cmd.requestId, "sessionId": sid, "status": "completed"}
    with manager.ledger.db() as db:
        db.execute(
            "UPDATE session_operations SET result=? WHERE id=?",
            (json.dumps(result), cmd.requestId),
        )
    return result


def _session_action(manager, cmd, execute):
    if execute:
        existing = _receipt(manager, cmd)
        if existing:
            return existing
    if cmd.action not in SESSION_CHANGES | {"session.tree"} or not cmd.sessionId:
        raise HTTPException(400, "未知会话操作。")
    if cmd.ownerInstanceId != manager._owner(cmd.sessionId):
        raise HTTPException(409, worker.BUSY)
    row, path, cwd = manager._lookup(cmd.sessionId)
    if row["workspaceId"] != cmd.workspaceId:
        raise HTTPException(403, "该会话不属于当前项目。")
    try:
        with (
            manager._reserve(cmd.sessionId, path),
            SessionWriteLock.acquire(str(path)) as lock,
        ):
            row = manager.ledger.row(cmd.sessionId)
            if row["revision"] != cmd.revision:
                raise HTTPException(409, "会话已变更，请刷新。")
            worker.check_file(path, cmd.sessionId, cwd, row["stamp"])
            native = SessionManager.openWritable(str(path), writer_lock=lock)
            if cmd.action == "session.tree":
                return {"entries": _entries(native), "calls": 0}
            if not execute:
                return {
                    "calls": 0,
                    "action": cmd.action,
                    "title": row["title"],
                }
            _check_confirmation(manager, cmd)
            return _change(manager, cmd, path, row, native)
    except SessionWriteConflictError:
        raise HTTPException(409, worker.BUSY) from None


def _safe_action_result(result):
    """Receipts retain digests and status, never prompts, quotes or transcript text."""
    safe = ("requestId", "action", "status", "clientRequired", "calls", "scanned", "complete")
    return {
        **{key: result[key] for key in safe if key in result},
        "actionReceipt": True,
    }


def _receipt_view(stored):
    return {key: value for key, value in stored.items() if key != "actionReceipt"}


def _restore_action_result(manager, cmd, row, stored):
    return _envelope(manager, cmd, row, _receipt_view(stored))


def _client_action(manager, cmd, execute):
    if not execute:
        return {"calls": 0, "action": cmd.action}
    _check_confirmation(manager, cmd)
    return {
        "requestId": cmd.requestId,
        "action": cmd.action,
        "status": "completed",
        "clientRequired": True,
        "calls": 0,
    }


async def available(request):
    state = request.app.state
    wid = request.query_params.get("workspaceId")
    sid = request.query_params.get("sessionId")
    if wid:
        workspaces.workspace_path(state.root, wid)
    valid = bool(
        sid and sessions._manager(request.app).ledger.row(sid)["workspaceId"] == wid
    )
    return JSONResponse(
        {
            "actions": catalog(state.capabilities, valid, bool(wid)),
            "capabilities": state.capabilities,
        }
    )


async def perform(request):
    cmd = Action.model_validate(await request.json())
    state = request.app.state
    execute = request.url.path.endswith("/execute")
    row = contract(cmd.action)
    manager = sessions._manager(request.app)
    if execute:
        existing = await asyncio.to_thread(_receipt, manager, cmd)
        if existing:
            if existing.get("actionReceipt"):
                if cmd.action == "doc.verify":
                    try:
                        existing = {
                            **existing,
                            **await asyncio.to_thread(_verify, state.root, cmd),
                        }
                    except HTTPException:
                        return JSONResponse(_receipt_view(existing))
                elif cmd.action == "session.tree":
                    try:
                        existing = {
                            **existing,
                            **await asyncio.to_thread(_session_tree, manager, cmd),
                        }
                    except HTTPException:
                        return JSONResponse(_receipt_view(existing))
                return JSONResponse(_restore_action_result(manager, cmd, row, existing))
            return JSONResponse(_receipt_view(existing))
    try:
        _validate_parameters(cmd.action, cmd.parameters)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    await asyncio.to_thread(workspaces.workspace_path, state.root, cmd.workspaceId)
    missing = set(row["permission"]["capabilities"]) - set(state.capabilities)
    if missing:
        raise HTTPException(403, "当前服务未开放此动作所需能力。")
    if cmd.action == "doc.verify":
        if execute:
            _check_confirmation(
                manager, cmd, required="parameters" in cmd.model_fields_set
            )
        result = await asyncio.to_thread(_verify, state.root, cmd)
    elif cmd.action in SESSION_CHANGES | {"session.tree"}:
        result = await asyncio.to_thread(_session_action, manager, cmd, execute)
    else:
        result = await asyncio.to_thread(_client_action, manager, cmd, execute)
    if not execute:
        return JSONResponse(_envelope(manager, cmd, row, result, token=_confirmation(manager, cmd)))
    if cmd.action in SESSION_CHANGES:
        # Preserve the original session-operation receipt shape for old clients.
        if result.get("status") == "completed":
            state.emit(cmd.workspaceId, "session", result["sessionId"])
        return JSONResponse(result)
    result = {**result, "status": result.get("status", "completed")}
    safe_result = _safe_action_result(result)
    result = _envelope(manager, cmd, row, result)
    created, stored = await asyncio.to_thread(
        manager.ledger.complete_action, cmd.requestId, cmd.digest(), safe_result,
    )
    if not created:
        if cmd.action == "doc.verify":
            try:
                result = {
                    **stored,
                    **await asyncio.to_thread(_verify, state.root, cmd),
                }
            except HTTPException:
                return JSONResponse(_receipt_view(stored))
        elif cmd.action == "session.tree":
            try:
                result = {
                    **stored,
                    **await asyncio.to_thread(_session_tree, manager, cmd),
                }
            except HTTPException:
                return JSONResponse(_receipt_view(stored))
        else:
            result = stored
        result = _restore_action_result(manager, cmd, row, result)
    return JSONResponse(result)


routes = [
    Route("/api/v1/capabilities", available),
    Route("/api/v1/actions", available),
    Route("/api/v1/actions/preview", perform, methods=["POST"]),
    Route("/api/v1/actions/execute", perform, methods=["POST"]),
]
