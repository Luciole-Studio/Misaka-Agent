"""Zero-cost read endpoints and versioned control commands for /goal."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.core import goal, goal_research, goal_rounds
from misaka.core.platform import tasks
from misaka.serve import desk_store, research_store, workspaces

_BASE = "/api/v1/goals"
_SERVER_ONLY_FIELDS = frozenset({"inFlight", "unknownReceipts", "ownerAlive", "budgetSpent"})
_SERVER_ONLY_ACTIONS = frozenset({"complete", "progress", "reconcile"})


class CreateGoal(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    workspaceId: str = Field(min_length=1, max_length=128)
    objective: str = Field(min_length=1, max_length=8000)
    acceptance: list[str] = Field(default_factory=list, max_length=30)
    requiredAnswers: list[str] = Field(default_factory=list, max_length=30)
    authScope: dict = Field(default_factory=dict)
    budgetCap: int = Field(default=0, ge=0, le=2**63 - 1)
    closeoutReserve: int = Field(default=0, ge=0, le=2**63 - 1)
    bind: bool = True
    requestId: str = Field(min_length=1, max_length=128)


class GoalCommand(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    action: Literal[
        "confirm",
        "edit",
        "pause",
        "resume",
        "stop",
        "clear",
        "revoke",
        "verify",
    ]
    requestId: str = Field(min_length=1, max_length=128)
    objective: str | None = Field(default=None, max_length=8000)
    acceptance: list[str] | None = Field(default=None, max_length=30)
    expectedAuthVersion: int = Field(ge=1)
    expectedVersion: int = Field(ge=1)
    authScope: dict | None = None
    budgetCap: int | None = Field(default=None, ge=0, le=2**63 - 1)
    closeoutReserve: int | None = Field(default=None, ge=0, le=2**63 - 1)
    reason: str = Field(default="", max_length=1000)
    runId: str | None = Field(default=None, max_length=128)
    edition: int | None = Field(default=None, ge=1)
    item: str | None = Field(default=None, max_length=8000)


def _canon_root(root: str | Path) -> Path:
    return Path(root).resolve()


def _digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _con(app):
    if not hasattr(app.state, "goals_con"):
        app.state.goals_con = research_store.connect(app.state.root / "workspaces.db")
        goal.init(app.state.goals_con)
        goal_rounds.init(app.state.goals_con)
        desk_store.empty_schema(app.state.goals_con)
    return app.state.goals_con


def _verify(con, root, item, data):
    from misaka.serve import desk_manuscript, goal_service

    run = desk_store.find(goal_service._ledger(con, item), data.runId)
    if not run["versions"] or data.edition != run["versions"][-1]["number"] or run.get("draft"):
        raise goal.GoalConflict("当前稿件已变化或仍有未保存的修改，请刷新后核对。")
    edition = run["versions"][-1]
    desk_manuscript.checked_sources(run, edition, *desk_store.permitted(root, item["workspaceId"], run))
    return goal_research.verify_delivery(con, root, item, run, edition, key=data.item, reason=data.reason)


def _apply(con, root, existing, data):
    gid = existing["id"]
    wid = existing["workspaceId"]
    if data.expectedVersion != existing["version"] or data.expectedAuthVersion != existing["authVersion"]:
        raise goal.GoalConflict("目标已更新，请刷新后再操作。")
    if data.action == "verify":
        return _verify(con, root, existing, data)
    if data.action in {"confirm", "resume", "stop"}:
        state = desk_store.snapshot(con, wid)
        runs = [run for run in state["runs"] if run.get("_goalId") == gid]
        if any(run.get("driver") == "native" for run in runs):
            # A stopped worker can settle after the pause response, without a Desk GET.
            from misaka.serve import desk_native_sync, goal_service
            desk_native_sync.sync(con, root, wid, state)
            goal_service._ledger(con, existing)
        receipts = [r["status"] for run in runs for r in run.get("receipts", ())]
        if data.action == "stop":
            return goal.stop_goal(con, gid, root=root, in_flight=receipts.count("reserved"),
                                  reason=data.reason or "user_stopped")
        def executing(run):
            waiting = (data.action == "resume" and existing["status"] == "paused"
                       and run.get("_goalAuthVersion") == existing["authVersion"]
                       and run.get("driver") == "native" and run.get("waitingReason") == "clarification")
            return run.get("status") == "running" and not waiting
        if (goal_rounds.active(con, gid) or any(executing(run) for run in runs)
                or any(r in ("unknown", "reserved") for r in receipts)):
            raise goal.GoalConflict("目标仍有执行者、在途请求或未知回执。")
        if data.action == "resume":
            current = next((r for r in runs if r.get("_goalAuthVersion") == existing["authVersion"]), None)
            if (current and current.get("driver") == "native"
                    and current["status"] in ("stopped", "interrupted")
                    and current.get("nativeRunId")
                    and current["used"] < current["limit"]):
                current["_pausedByGoal"] = True
                desk_store.save(con, wid, state)
            return goal.resume_goal(con, gid, root=root, research_runs=runs)
        if existing["status"] not in {"waiting_decision", "paused", "blocked"}:
            raise goal.GoalConflict("当前状态不能重新授权。")
        return goal.confirm_authorization(
            con, gid, root=root, expected_version=data.expectedAuthVersion,
            auth_scope=data.authScope, budget_cap=data.budgetCap, closeout_reserve=data.closeoutReserve,
        )
    if data.action == "edit":
        return goal.edit_goal(con, gid, data.objective or "", root=root, acceptance=data.acceptance, reason=data.reason)
    if data.action == "pause":
        return goal.pause_goal(con, gid, root=root, reason=data.reason or "user_paused")
    if data.action == "revoke":
        return goal.revoke_authorization(con, gid, root=root, reason=data.reason or "revoked")
    if data.action == "clear":
        goal.clear_binding(con, wid, root=root, goal_id=gid, expected_version=data.expectedAuthVersion)
        return goal.get_goal(con, gid, root=root)
    raise ValueError("未知的目标操作。")


def _mutate(con, root, data, gid=""):
    """Serialize lookup, version check, mutation and receipt on the same native board."""
    with tasks.write_txn(con):
        if gid:
            existing = goal.get_goal(con, gid, root=root)
            if not existing:
                raise HTTPException(404, "找不到该目标。")
            wid, action, version = existing["workspaceId"], data.action, data.expectedAuthVersion
        else:
            wid, action, version = data.workspaceId, "create", 1
        workspaces.workspace_path(root, wid)
        key = {"root": root, "workspace_id": wid, "request_id": data.requestId, "goal_id": gid, "action": action,
                   "auth_version": version, "digest": _digest(data.model_dump())}
        cached = goal.lookup_command_receipt(con, **key)
        if cached:
            current = goal.get_goal(con, cached["id"], root=root)
            return {**current, "idempotentReplay": True}
        if gid:
            result = _apply(con, root, existing, data)
        else:
            result = goal.create_goal(con, wid, data.objective, root=root, acceptance=data.acceptance,
                                      required_answers=data.requiredAnswers, auth_scope=data.authScope,
                                      budget_cap=data.budgetCap, closeout_reserve=data.closeoutReserve, bind=data.bind)
        goal.record_command_receipt(con, **key, response={"id": result["id"]})
        return result


async def _write(request, gid=""):
    body = await request.json()
    if isinstance(body, dict) and (body.keys() & _SERVER_ONLY_FIELDS or body.get("action") in tuple(_SERVER_ONLY_ACTIONS)):
        raise HTTPException(403, "执行状态、费用、回执与完成依据只能由服务端核实。")
    data = (GoalCommand if gid else CreateGoal).model_validate(body)
    root = _canon_root(request.app.state.root)
    try:
        result = _mutate(_con(request.app), root, data, gid)
    except goal.GoalConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if not result.get("idempotentReplay"):
        request.app.state.emit(result["workspaceId"], "goal", result["id"])
        if gid:
            from misaka.serve import goal_service

            await goal_service.changed(request.app, result, data.action)
    return JSONResponse(result, status_code=200 if gid else 201)


def _resume_action(con, item):
    if (item["status"] in ("paused", "blocked") and item["authScope"].get("allowCloseout")
            and 0 < item["budgetRemaining"] <= item["closeoutReserve"]):
        state = desk_store.snapshot(con, item["workspaceId"])
        item["canResumeCloseout"] = goal_research.can_resume_closeout(con, item, state["runs"])
    return item


async def collection(request):
    if request.method == "POST":
        return await _write(request)
    root = _canon_root(request.app.state.root)
    wid = request.query_params.get("workspaceId")
    if wid is not None:
        workspaces.workspace_path(root, wid)
    con = _con(request.app)
    listing = goal.list_goals(con, wid, root=root)
    for item in listing["goals"]:
        _resume_action(con, item)
    return JSONResponse(listing)


async def detail(request):
    root = _canon_root(request.app.state.root)
    item = goal.get_goal(_con(request.app), request.path_params["id"], root=root)
    if not item or request.query_params.get("workspaceId", item["workspaceId"]) != item["workspaceId"]:
        raise HTTPException(404, "找不到该目标。")
    workspaces.workspace_path(root, item["workspaceId"])
    return JSONResponse(_resume_action(_con(request.app), item))


async def command(request):
    return await _write(request, request.path_params["id"])


async def close(app):
    if hasattr(app.state, "goals_con"):
        app.state.goals_con.close()


routes = [
    Route(_BASE, collection, methods=["GET", "POST"]),
    Route(_BASE + "/{id}", detail),
    Route(_BASE + "/{id}/commands", command, methods=["POST"]),
]
