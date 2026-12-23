"""Desktop study grants, native workflow workers and versioned control endpoints."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from misaka.core import setup_actions
from misaka.core.platform import processes
from misaka.core.research import modes, runs
from misaka.core.research.actions import ResearchSpec, start_research
from misaka.core.research.review import digest
from misaka.core.research.scope import effective_call_cap
from misaka.serve import approvals, exports, preferences, recovery, workspaces
from misaka.serve import research_store as store
from misaka.serve.contracts import Identifier

_BASE = "/api/v1/research/runs"


class ConfirmedModels(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    model: str
    sisterModels: dict[str, str]


async def confirmed_models(expected=None):
    setup = await setup_actions.inspect_setup()
    models = {"model": setup.coordinatorModel, "sisterModels": setup.sisterModels}
    if expected is not None and models != expected:
        raise HTTPException(409, "研究模型或协作者已变化，请恢复原设置或重新确认并发起研究。")
    if not setup.configured:
        raise HTTPException(409, "请先配置可用的研究模型。")
    if not setup.sisters:
        raise HTTPException(409, "请先添加协作者。")
    return models


class Launch(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    requestId: Identifier
    workspaceId: Identifier
    question: str = Field(min_length=2, max_length=8000)
    sourceIds: list[Identifier] = Field(default_factory=list, max_length=12)
    mode: Literal["standard", "deep"] = "deep"
    outputLanguage: Literal["zh-CN", "en", "ja"] | None = None
    maxNodes: int = Field(default=6, ge=1, le=30)
    maxDepth: int = Field(default=1, ge=1, le=5)
    parallel: int = Field(default=1, ge=1, le=4)
    sisterParallel: int = Field(default=2, ge=1, le=4)
    planApproval: bool = True
    maxCalls: int | None = Field(default=None, gt=0, le=2**63 - 1)
    expectedModels: ConfirmedModels | None = None
    previewDigest: str | None = Field(default=None, pattern='^[0-9a-f]{64}$')


_GRAPH_CONTROLS = {
    "maxDepth": "max_depth",
    "maxNodes": "max_nodes",
    "parallel": "parallel",
    "sisterParallel": "sister_parallel",
}


def _limits(data):
    """Resolve the same mode contract as the CLI, preserving legacy deep defaults."""
    raw = {"mode": data.mode, "plan_approval": data.planApproval}
    if data.mode == "deep":
        raw.update({key: getattr(data, name) for name, key in _GRAPH_CONTROLS.items()})
    else:
        # The typed graph card carries deep defaults even when standard is
        # selected. They do not expand standard mode; explicit larger controls
        # are refused rather than silently discarded.
        defaults = {"maxDepth": 1, "maxNodes": 6, "parallel": 1, "sisterParallel": 2}
        ceilings = {"maxDepth": 1, "maxNodes": 1, "parallel": 1, "sisterParallel": 3}
        for name, ceiling in ceilings.items():
            value = getattr(data, name)
            if value != defaults[name] and value > ceiling:
                raise HTTPException(400, "标准研究不能扩大节点、深度或并行范围，请改用深度研究。")
    if data.outputLanguage:
        raw["output_language"] = data.outputLanguage
    try:
        return modes.for_start(raw, {})
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


class Target(BaseModel):
    model_config = ConfigDict(strict=True)
    nodeId: Identifier
    round: int = Field(ge=1)
    kind: Literal["plan", "reconcile", "consent"]
    toolCallId: Identifier
    version: str | None = None


class Command(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    requestId: Identifier
    ownerInstanceId: Identifier
    revision: int = Field(ge=0)
    action: Literal["stop", "resume", "approve", "revise", "reject"]
    review: Target | None = None
    text: str = Field(default="", max_length=8000)


class Export(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    runId: Identifier


async def executable_models(wid, expected=None):
    # The native CLI driver checks role profiles and process defaults in every child.
    # Do not approve a web-only override the native driver cannot enforce.
    prefs = preferences.effective(wid)
    custom = [prefs.generationSettings, *prefs.rolesGeneration.values(), *prefs.stageGeneration.values()]
    if prefs.stageModels or any(x.maxOutput or x.contextWindow or x.reasoning != "auto" for x in custom):
        raise HTTPException(409, "并行研究使用原生角色配置，不能应用单独的阶段或生成参数。请改用共读与研究，或先核对并恢复自动设置。")
    native = await confirmed_models(expected)
    with preferences.research_scope(wid):
        resolved = await confirmed_models()
    if native != resolved:
        raise HTTPException(409, "项目与原生角色的模型选择不同。请使用共读与研究或统一接收者。")
    return native


def _digest_exclusions(data):
    """New optional fields must not change the digest of an old request packet."""
    return {name for name in ("mode", "outputLanguage") if name not in data.model_fields_set}


def preview_digest(data, models, excerpt, cap):
    packet = [data.model_dump(exclude={"previewDigest", "expectedModels"} | _digest_exclusions(data)),
              models, excerpt, cap]
    # Legacy previews always enforced manual review even for an explicit false.
    if not data.planApproval:
        packet.append({"policyVersion": 2, "planApproval": False})
    return digest(packet)


async def preview(request):
    data = Launch.model_validate(await request.json())
    state = request.app.state
    workspaces.workspace_path(state.root, data.workspaceId)
    cap = effective_call_cap(data.maxCalls)
    limits = _limits(data)
    if not cap or not data.sourceIds or len(set(data.sourceIds)) != len(data.sourceIds):
        raise HTTPException(409, "请选择不重复的材料并确认调用上限。")
    preferences.enforce_research(data.workspaceId, {"limit": cap})
    models = await executable_models(data.workspaceId)
    excerpt = await asyncio.to_thread(workspaces.context_for, state.root, data.workspaceId,
                                      data.sourceIds, data.question)
    return JSONResponse({"models": models, "excerpt": excerpt, "maxCalls": cap,
                         "limits": limits, "digest": preview_digest(data, models, excerpt, cap)})


class Research:
    def __init__(self, state):
        self.root = state.root.resolve()
        self.server = state.server_instance_id
        self.emit = state.emit
        self.con = store.connect()
        self.lock = asyncio.Lock()
        self.jobs = {}
        self.downloads = {}
        self.stops = set()
        self.closing = False

    async def launch(self, row, run, *, resume=False, text="", request_id=None):
        rid, wid = run["id"], row["workspace_id"]
        if rid in self.jobs:
            raise HTTPException(409, "研究正在执行。")
        parent = os.getpid()
        payload = {"parentPid": parent, "parentIdentity": processes.identity(parent) or f"{socket.gethostname()}:{parent}",
                   "runId": rid, "workspace": run["workspace"], "rootSession": run["root_session"],
                   "resume": resume, "text": text, "requestId": request_id}
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "misaka.serve.research_worker",
            creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0)
                           if os.environ.get("MISAKA_DESKTOP_SERVICE") == "1" else 0),
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )

        async def watch():
            try:
                await proc.communicate((json.dumps(payload) + "\n").encode())
            finally:
                self.jobs.pop(rid, None)
                self.stops.discard(rid)
                if self.closing and not self.jobs:
                    self.con.close()
                self.emit(wid, "research", rid)

        async def update():
            task = asyncio.create_task(watch())
            while not task.done():
                # A just-queued resume may have been awaiting its handoff at quit time.
                if rid in self.stops:
                    runs.request_stop(self.con, rid)
                self.emit(wid, "research", rid)
                await asyncio.wait({task}, timeout=1.5)
            await task

        self.jobs[rid] = asyncio.create_task(update())

    async def create(self, data, client):
        # An old creation receipt must still replay without authorizing a new run.
        excluded = _digest_exclusions(data)
        if data.maxCalls is None:
            excluded.add("maxCalls")
        if data.previewDigest is None:
            excluded.add("previewDigest")
        stamp = digest(data.model_dump(exclude=excluded))
        prior = store.receipt(self.con, self.root, data.requestId, client=client, stamp=stamp)
        if prior:
            return prior["runId"]
        if not data.planApproval and not data.previewDigest:
            raise HTTPException(409, "自动执行需要重新预览并确认本次授权。")
        workspaces.workspace_path(self.root, data.workspaceId)
        try:
            cap = effective_call_cap(data.maxCalls)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        if cap is None:
            raise HTTPException(409, "请在配套新版设置本次调用上限。")
        preferences.enforce_research(data.workspaceId, {"limit": cap})
        limits = _limits(data)
        if len(data.sourceIds) != len(set(data.sourceIds)):
            raise HTTPException(400, "每份材料只能选择一次。")
        models = await executable_models(data.workspaceId, data.expectedModels.model_dump() if data.expectedModels else None)
        excerpt = await asyncio.to_thread(workspaces.context_for, self.root, data.workspaceId,
                                          data.sourceIds, data.question)
        if data.previewDigest and (not data.expectedModels or
                                   preview_digest(data, models, excerpt, cap) != data.previewDigest):
            raise HTTPException(409, "方法、模型、预算或摘录已变化，请重新核对研究计划。")
        folder = await asyncio.to_thread(store.study_folder, self.root, data.workspaceId,
                                         data.sourceIds, data.question, excerpt=excerpt)
        spec = ResearchSpec(
            self.con, folder, data.question,
            limits,
        )

        def register(run):
            store.reserve(self.con, self.root, run["id"], data.requestId, client, stamp, "completed")
            store.bind(self.con, self.root, run, data, models, cap)

        run = await start_research(spec, register=register)
        await self.launch({"workspace_id": data.workspaceId}, run)
        return run["id"]

    async def listing(self, wid):
        """Only the live owner knows when a plan, reconciliation or consent can be answered."""
        studies = store.listing(self.con, self.root, wid)

        async def inspect(study):
            rid = study["id"]
            study["needsReview"] = study["status"] == "waiting_input"
            if study["status"] == "stopped" and rid in self.jobs:
                study["status"] = "stopping"
            elif study["status"] == "active":
                try:
                    _, run = store.lookup(self.con, self.root, rid)
                except HTTPException:
                    return
                if rid not in self.jobs and await recovery.recoverable(self.con, run):
                    study["status"] = "interrupted"
                else:
                    study["needsReview"] = bool(await approvals.proposals(self.con, run))

        await asyncio.gather(*(inspect(study) for study in studies))
        return studies

    async def snapshot(self, rid):
        _, before = store.lookup(self.con, self.root, rid)
        targets = await approvals.proposals(self.con, before)
        # A revision can finish and record its cost while we wait for the owner.
        # Publish its approval with the new graph, never with the previous budget.
        row, run = store.lookup(self.con, self.root, rid)
        if run["driver_lock"] != before["driver_lock"] or run["status"] != "active":
            targets = []
        view = store.graph(self.con, row, run)
        view["reviews"] = [target.public for target in targets]
        view["ownerInstanceId"] = digest([self.server, rid, run["driver_lock"],
                                          [t.record["instance"] for t in targets]])
        allowed = []
        if run["status"] == "stopped" and (rid in self.jobs or not runs.driverless(run)):
            view["status"] = "stopping"
        if run["status"] in {"active", "waiting_input"}:
            allowed.append("stop")
        if run["status"] != "done" and rid not in self.jobs and await recovery.recoverable(self.con, run):
            if run["status"] == "stopping":
                allowed.append("stop")
            else:
                allowed.append("resume")
                if run["status"] == "active":
                    view["status"] = "interrupted"
        if targets:
            allowed.extend(["approve", "reject"])
            if any(t.identity["kind"] != "consent" for t in targets):
                allowed.append("revise")
            if any(t.revision_failed for t in targets):
                view["error"] = "未确认修改结果，请核对当前版本。"
        if run["status"] == "failed":
            view["error"] = "研究中断，请核对模型、协作者设置及工作量限制后再恢复。"
        calls = view["budget"].get("calls") if isinstance(view["budget"], dict) else None
        if (row["desk_digest"] is not None and calls and (calls["unknown"] or calls["inFlight"])
                and "resume" in allowed):
            allowed.remove("resume")
            view["error"] = "尚有在途或未确认的调用，请先核对回执。"
        if calls and not calls["remaining"] and run["status"] != "done":
            allowed = [action for action in allowed if action in {"stop", "reject"}]
            view["error"] = "研究已达到本次调用上限，可以导出已保存的内容。"
        if calls and not calls["remaining"] and run["status"] != "done":
            view["waitingReason"] = "call_cap"
        elif run["status"] == "waiting_input":
            view["waitingReason"] = "clarification"
        elif targets:
            kind = targets[0].identity["kind"]
            view["waitingReason"] = f"{kind}_approval"
        else:
            view["waitingReason"] = None
        try:
            if body := exports.report_text(self.con, run):
                view["report"] = body
            allowed.append("export")
        except HTTPException as exc:
            view["error"] = exc.detail
        if row["desk_digest"] is not None:
            linked = store.check_desk_grant(row, run["workspace"])
            if linked.get("_goalId"):
                view["goalId"] = linked["_goalId"]
                if "resume" in allowed and run["status"] != "waiting_input":
                    allowed.remove("resume")
        view["allowedActions"] = allowed
        view["revision"] = store.revision(self.con, rid, view)
        from misaka.serve.study_usage import native_usage
        if usage := await asyncio.to_thread(native_usage, rid, view["budget"]):
            view["budget"]["usage"] = usage
        return view, targets, row, run

    async def command(self, rid, data, client):
        stamp = digest([rid, data.model_dump()])
        prior = store.receipt(self.con, self.root, data.requestId, client=client, stamp=stamp)
        if prior:
            if prior["status"] == "rejected":
                raise HTTPException(409, approvals.CONFLICT)
            return prior
        view, targets, row, run = await self.snapshot(rid)
        store.reserve(self.con, self.root, rid, data.requestId, client, stamp)
        try:
            if (data.ownerInstanceId != view["ownerInstanceId"] or data.revision != view["revision"]
                    or data.action not in view["allowedActions"]):
                raise HTTPException(409, "研究状态或审批版本已变动，请刷新核对。")
            if data.action == "resume" and view.get("goalId") and not data.text.strip():
                raise HTTPException(409, "请先在研究图中答复具体问题，普通恢复请从持续目标操作。")
            if data.action in {"resume", "approve", "revise"} or (
                    data.action == "reject" and data.review and data.review.kind == "consent"):
                store.check_desk_grant(row, run["workspace"], dispatch=True)
                preferences.enforce_research(row["workspace_id"], {"limit": row["call_cap"]})
                await executable_models(row["workspace_id"],json.loads(row["models"]))
            if data.action in {"stop", "resume"}:
                result = await recovery.control_run(recovery.RunCommand(
                    self.con, run, data.action, data.requestId,
                    lambda **kwargs: self.launch(row, run, request_id=data.requestId, **kwargs), rid in self.jobs, data.text))
            else:
                if not data.review:
                    raise HTTPException(400, "请选择需要核对的计划。")
                identity = data.review.model_dump(exclude_none=True)
                target = next((t for t in targets if all(t.identity[k] == v for k, v in identity.items())), None)
                if not target:
                    raise HTTPException(409, approvals.CONFLICT)
                result = await approvals.decide(target, rid, data)
        except HTTPException:
            store.finish(self.con, data.requestId, "rejected")
            raise
        store.finish(self.con, data.requestId, result["status"])
        self.emit(row["workspace_id"], "research", rid)
        return {**result, "runId": rid}


def _manager(app):
    if not hasattr(app.state, "research"):
        app.state.research = Research(app.state)
    return app.state.research


async def collection(request):
    manager = _manager(request.app)
    if request.method == "GET":
        wid = request.query_params.get("workspaceId")
        workspaces.workspace_path(manager.root, wid)
        return JSONResponse({"runs": await manager.listing(wid)})
    data = Launch.model_validate(await request.json())
    async with manager.lock:
        rid = await manager.create(data, request.state.client_id)
        view, *_ = await manager.snapshot(rid)
        return JSONResponse(view, status_code=201)


async def detail(request):
    manager = _manager(request.app)
    async with manager.lock:
        view, *_ = await manager.snapshot(request.path_params["id"])
        return JSONResponse(view)


async def commands(request):
    manager = _manager(request.app)
    data = Command.model_validate(await request.json())
    async with manager.lock:
        return JSONResponse(await manager.command(request.path_params["id"], data, request.state.client_id))


async def get_research_receipt(request):
    manager = _manager(request.app)
    return store.receipt(manager.con, manager.root, request.path_params["requestId"])


async def make_export(request):
    manager = _manager(request.app)
    rid = Export.model_validate(await request.json()).runId
    row, run = store.lookup(manager.con, manager.root, rid)
    sources = workspaces.material_list(manager.root, row["workspace_id"], json.loads(row["sources"]))
    text = exports.prepare_export(exports.ExportSpec(manager.con, run, sources))
    key = "export_" + secrets.token_hex(16)
    name = f"{rid}{'' if run['status'] == 'done' else '-incomplete'}.md"
    if len(manager.downloads) >= 12:
        manager.downloads.pop(next(iter(manager.downloads)))
    manager.downloads[key] = (request.state.client_id, rid, name, text)
    return JSONResponse({"id": key, "name": name})


async def download(request):
    manager = _manager(request.app)
    key = request.path_params["id"]
    if entry := manager.downloads.get(key):
        client, rid, name, text = entry
        if client != request.state.client_id:
            raise HTTPException(403, "请在原窗口下载导出文件。")
        store.lookup(manager.con, manager.root, rid)
    else:
        row = runs.artifact(manager.con, key)
        if not row or not row["branch_id"] or not exports.displayable(row):
            raise HTTPException(404, "找不到成果。")
        _, run = store.lookup(manager.con, manager.root, row["run_id"])
        text = exports.verified_text(run, row)
        name = f"{key}.md"
    return Response(text, media_type="text/markdown", headers={"Content-Disposition": f'attachment; filename="{name}"'})


def active_count(app):
    return len(_manager(app).jobs) if hasattr(app.state, "research") else 0


async def stop_all(app):
    if hasattr(app.state, "research"):
        manager = _manager(app)
        async with manager.lock:
            for rid in manager.jobs:
                manager.stops.add(rid)
                runs.request_stop(manager.con, rid)


async def close(app):
    if hasattr(app.state, "research"):
        manager = _manager(app)
        await stop_all(app)
        if manager.jobs:
            await asyncio.wait(set(manager.jobs.values()), timeout=15)
        if manager.jobs:
            manager.closing = True  # Last worker owns the connection until its stop is confirmed.
        else:
            manager.con.close()


routes = [
    Route(_BASE + "/preview", preview, methods=["POST"]),
    Route(_BASE, collection, methods=["GET", "POST"]),
    Route(_BASE + "/{id}", detail),
    Route(_BASE + "/{id}/commands", commands, methods=["POST"]),
    Route("/api/v1/exports", make_export, methods=["POST"]),
    Route("/api/v1/artifacts/{id}", download),
]
