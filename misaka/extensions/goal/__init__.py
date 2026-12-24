"""Bundled ``/goal`` extension for Last Order interactive sessions.

Owns the interactive ``/goal`` slash command, CLI footer status synchronization,
and the stable ``pi-goal`` tools (``get_goal``, ``propose_goal_update``) plus
tool-activity observation hook. Delegates persistent state, round fences, and
scoped auto-approval to ``misaka.core.goal`` / ``misaka.core.goal_extension``
and ``misaka.cli.goal_local`` so ``misaka.core`` never imports ``misaka.extensions``.

Can be disabled via ``"extensions": ["-builtin:goal"]`` in settings.
"""
from __future__ import annotations

import inspect
import json
import logging
import os
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from misaka.cli import goal as goal_cli
from misaka.cli import goal_local
from misaka.core import goal as goal_core
from misaka.core.extensions.types import ToolDefinition
from misaka.core.goal_extension import is_substantive_tool_event, read_scoped_goal

_LOG = logging.getLogger(__name__)

EXTENSION_NAME = "goal"
BUILTIN = True
ROLES = {"last_order"}
SESSION_KINDS = {"foreground", "dm"}


def _workspace_root(ctx: Any, fallback: str | None = None) -> Path:
    cwd = getattr(ctx, "cwd", None)
    if cwd:
        return Path(os.path.realpath(cwd))
    sm = getattr(ctx, "sessionManager", None)
    get_cwd = getattr(sm, "getCwd", None)
    if callable(get_cwd) and (val := get_cwd()):
        return Path(os.path.realpath(val))
    if fallback:
        return Path(os.path.realpath(fallback))
    return Path(os.path.realpath(os.getcwd()))


def _text_result(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "details": payload,
    }


def sync_goal_footer(ctx: Any, target: Mapping[str, Any] | None) -> None:
    set_status = getattr(getattr(ctx, "ui", None), "setStatus", None)
    if not callable(set_status):
        return
    if not target or target.get("status") not in {"running", "paused", "waiting_decision", "blocked"}:
        set_status("goal", None)
        return
    obj = str(target.get("objective") or "").strip().replace("\n", " ")
    title = obj[:26] + ("…" if len(obj) > 26 else "")
    badge = {"running": "●", "paused": "⏸", "waiting_decision": "?", "blocked": "!"}.get(
        str(target["status"]), "●"
    )
    set_status("goal", f"{badge} 目标: {title} ({target.get('budgetSpent', 0)}/{target.get('budgetCap', 0)})")


async def _call_research(ctx: Any, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Invoke ResearchPart's structured request_handler through ExtensionContext.submitCoreCommand."""
    submit = getattr(ctx, "submitCoreCommand", None)
    if not callable(submit):
        return None
    result = submit("research", payload)
    if inspect.isawaitable(result):
        result = await result
    return result if isinstance(result, dict) else None


def _current_local_goal(root: Path) -> dict[str, Any] | None:
    if not (root / ".misaka" / "goals.db").exists():
        return None
    con = goal_local.connect(root)
    try:
        current = goal_core.current_goal(con, goal_local._workspace_id(root), root=root)
        if current is None:
            return None
        return read_scoped_goal(con, current["id"]) or current
    finally:
        con.close()


def activate(spec: Any):
    from misaka.core.research.wiring.node import node_identity

    if getattr(spec, "workflow_context", False) or getattr(spec, "node", None) or node_identity():
        return None
    default_workspace = getattr(spec, "workspace", None)

    def register(api: Any) -> None:
        tools_used = 0
        proposals: list[dict[str, Any]] = []

        async def on_session_start(_event: Any, ctx: Any) -> None:
            try:
                root = _workspace_root(ctx, default_workspace)
                sync_goal_footer(ctx, _current_local_goal(root))
            except (OSError, sqlite3.Error, ValueError, TypeError):
                _LOG.debug("Goal footer sync skipped on session_start", exc_info=True)

        def on_agent_start(_event: Any, _ctx: Any) -> None:
            nonlocal tools_used
            tools_used = 0

        def on_tool_execution_end(event: Any, _ctx: Any) -> None:
            nonlocal tools_used
            if isinstance(event, Mapping) and is_substantive_tool_event(event):
                tools_used += 1

        def on_agent_before_settle(event: Any, ctx: Any) -> None:
            nonlocal tools_used
            used, tools_used = tools_used, 0
            if not used or not isinstance(event, Mapping) or event.get("outcome") != "completed":
                return
            try:
                root = _workspace_root(ctx, default_workspace)
                current = _current_local_goal(root)
                if current is not None:
                    sync_goal_footer(ctx, current)
            except (OSError, sqlite3.Error, ValueError, TypeError):
                _LOG.debug("Goal footer sync skipped on agent_before_settle", exc_info=True)

        async def exec_get_goal(
            _tool_call_id: str,
            params: Mapping[str, Any] | None,
            _signal: Any,
            _on_update: Any,
            ctx: Any,
        ) -> dict[str, Any]:
            root = _workspace_root(ctx, default_workspace)
            current = _current_local_goal(root)
            if current is None:
                return _text_result({"active": False})
            requested_id = params.get("goal_id") if isinstance(params, Mapping) else None
            if requested_id is not None and str(requested_id).strip() != current["id"]:
                return _text_result({"error": "goal_out_of_scope", "scopedGoalId": current["id"]})
            return _text_result({"active": True, **current})

        async def exec_propose_goal_update(
            _tool_call_id: str,
            params: Mapping[str, Any] | None,
            _signal: Any,
            _on_update: Any,
            ctx: Any,
        ) -> dict[str, Any]:
            data = params if isinstance(params, Mapping) else {}
            root = _workspace_root(ctx, default_workspace)
            current = _current_local_goal(root)
            if current is None:
                return _text_result({"error": "goal_not_found", "applied": False})
            requested_id = data.get("goal_id")
            if requested_id is not None and str(requested_id).strip() != current["id"]:
                return _text_result({"error": "goal_out_of_scope", "scopedGoalId": current["id"], "applied": False})
            summary = str(data.get("summary") or "").strip()
            if not summary:
                return _text_result({"error": "summary_required", "scopedGoalId": current["id"], "applied": False})
            raw_refs = data.get("evidenceRefs")
            evidence_refs = (
                [str(item).strip() for item in raw_refs if str(item).strip()]
                if isinstance(raw_refs, list)
                else []
            )
            proposal = {
                "goalId": current["id"],
                "summary": summary,
                "reason": str(data.get("reason") or "").strip(),
                "proposedStatus": str(data.get("proposedStatus") or "").strip() or None,
                "evidenceRefs": evidence_refs,
                "applied": False,
                "requiresConfirmation": True,
                "createdAt": int(time.time()),
            }
            proposals.append(proposal)
            notify = getattr(getattr(ctx, "ui", None), "notify", None)
            if callable(notify):
                notify(f"目标更新建议（未自动改写授权）：{summary}", "info")
            return _text_result({"accepted": True, "applied": False, "proposal": proposal})

        async def local_goal_handler(raw: str, ctx: Any) -> None:
            root = _workspace_root(ctx, default_workspace)
            workspace = str(root)
            text = str(raw or "").strip()
            parts = text.split()
            wid = goal_local._workspace_id(root)
            gcon = goal_local.connect(root)
            try:
                if not parts or parts[0] == "list":
                    summary = goal_local._describe_local(goal_core.list_goals(gcon, wid, root=root))
                    ctx.ui.notify(summary, "info")
                    return
                cmd = parts[0]
                if cmd in {"show", "status"}:
                    gid = parts[1] if len(parts) > 1 else None
                    target = goal_local._resolve_target(gcon, root, wid, gid)
                    sync_goal_footer(ctx, target)
                    lines = [goal_local._describe_local(target)]
                    run_ids = target.get("runIds") or []
                    if run_ids:
                        res = await _call_research(ctx, {"action": "goal_status", "run_id": run_ids[-1], "workspace": workspace})
                        if res and res.get("status"):
                            lines.append(str(res["status"]))
                    ctx.ui.notify("\n".join(lines), "info")
                    return
                if cmd in {"pause", "stop"}:
                    gid = parts[1] if len(parts) > 1 else None
                    target = goal_local._resolve_target(gcon, root, wid, gid)
                    updated = (
                        goal_core.pause_goal(gcon, target["id"], root=root, reason="user_paused")
                        if cmd == "pause"
                        else goal_core.stop_goal(gcon, target["id"], root=root, reason="user_stopped")
                    )
                    sync_goal_footer(ctx, updated)
                    run_ids = updated.get("runIds") or []
                    if run_ids:
                        await _call_research(ctx, {"action": "goal_stop", "run_id": run_ids[-1], "workspace": workspace})
                    ctx.ui.notify(goal_local._describe_local(updated), "info")
                    return
                if cmd == "resume":
                    gid = parts[1] if len(parts) > 1 else None
                    target = goal_local._resolve_target(gcon, root, wid, gid)
                    run_ids = target.get("runIds") or []
                    resumed_info = None
                    if run_ids:
                        # Validate and hand off to ResearchPart before marking local goal running.
                        resumed_info = await _call_research(ctx, {"action": "goal_resume", "run_id": run_ids[-1]})
                    updated = goal_core.resume_goal(gcon, target["id"], root=root)
                    sync_goal_footer(ctx, updated)
                    if resumed_info is not None:
                        rid = resumed_info.get("run_id") or run_ids[-1]
                        if resumed_info.get("already_running"):
                            ctx.ui.notify(f"持续目标 {updated['id']}（研究 {rid}）已在当前会话运行中。", "info")
                        else:
                            ctx.ui.notify(f"已恢复持续目标 {updated['id']}，正在继续推进研究 {rid}。", "info")
                        return
                    ctx.ui.notify(goal_local._describe_local(updated), "info")
                    return

                is_idle = getattr(ctx, "isIdle", None)
                if callable(is_idle) and not is_idle():
                    ctx.ui.notify("当前对话仍在输出，请等待本轮结束后再输入 /goal。", "error")
                    return
                active_check = await _call_research(ctx, {"action": "goal_is_active"})
                if active_check and active_check.get("active"):
                    ctx.ui.notify("当前窗口已有进行中的研究，请先用 /goal pause 或 /goal stop 暂停/停止。", "info")
                    return

                confirmed = goal_local.create_and_confirm_local_goal(
                    gcon,
                    root,
                    text,
                    mode="standard",
                    budget_cap=goal_local.DEFAULT_BUDGET,
                    closeout_reserve=goal_local.DEFAULT_RESERVE,
                )
                try:
                    started = await _call_research(
                        ctx,
                        {
                            "action": "goal_start",
                            "goal_id": confirmed["id"],
                            "objective": text,
                            "workspace": workspace,
                            "budget_cap": goal_local.DEFAULT_BUDGET,
                        },
                    )
                except Exception:
                    try:
                        goal_core.pause_goal(gcon, confirmed["id"], root=root, reason="startup_failed")
                    except (ValueError, goal_core.GoalConflict):
                        pass
                    raise
                if started and started.get("run_id"):
                    run_id = str(started["run_id"])
                    confirmed = goal_local._bind_run_safely(gcon, confirmed["id"], run_id, root, confirmed)
                    sync_goal_footer(ctx, confirmed)
                    ctx.ui.notify(
                        f"已启动持续目标 {confirmed['id']}（研究 {run_id}）· 范围内自动执行。"
                        "随时可用 /goal status 查看进度，/goal pause 暂停，/goal stop 停止。",
                        "info",
                    )
                    return

                sync_goal_footer(ctx, confirmed)
                ctx.ui.notify(goal_local._describe_local(confirmed), "info")
            finally:
                gcon.close()

        api.on("session_start", on_session_start)
        api.on("agent_start", on_agent_start)
        api.on("tool_execution_end", on_tool_execution_end)
        api.on("agent_before_settle", on_agent_before_settle)

        # Register tools stably at session init to keep prompt-cache prefixes intact.
        api.registerTool(
            ToolDefinition(
                name="get_goal",
                label="Get Scoped Goal",
                description="Read-only lookup of the active persistent goal bound to this workspace.",
                parameters={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
                execute=exec_get_goal,
            )
        )
        api.registerTool(
            ToolDefinition(
                name="propose_goal_update",
                label="Propose Goal Update",
                description=(
                    "Record a non-binding progress or status suggestion for the bound goal. "
                    "Never changes authorization, version, or completion status."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "summary": {"type": "string", "description": "Suggested update summary."},
                        "reason": {"type": "string", "description": "Why the update is proposed."},
                        "proposedStatus": {"type": "string", "description": "Optional suggested status."},
                        "evidenceRefs": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional evidence references supporting the suggestion.",
                        },
                    },
                    "required": ["summary"],
                    "additionalProperties": False,
                },
                execute=exec_propose_goal_update,
            )
        )
        api.registerCommand(
            "goal",
            {
                "description": (
                    "Start or manage a persistent local research goal: "
                    "/goal <objective> | status | pause | resume | stop | connect."
                ),
                "handler": goal_cli.slash(local_handler=local_goal_handler),
            },
        )

    return register


__all__ = ["BUILTIN", "EXTENSION_NAME", "ROLES", "SESSION_KINDS", "activate", "sync_goal_footer"]
