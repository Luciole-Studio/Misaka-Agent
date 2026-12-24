"""Optional native extension factory for scoped goal observation and continuation.

The tool-activity check follows PurpleMyst/pi-goal (ISC). Only the service
may schedule work. A session can suggest an update or signal readiness.
No extension is registered implicitly on import.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from typing import Any

from misaka.core import goal_rounds
from misaka.core.extensions.types import ToolDefinition


def read_scoped_goal(con, goal_id: str) -> dict[str, Any] | None:
    row = con.execute(
        """SELECT id, workspace_id, objective, status, version,
                  authorization_active, budget_cap, budget_spent,
                  closeout_reserve, unknown_receipts
           FROM goal_runs
           WHERE id=?""",
        (goal_id,),
    ).fetchone()
    if row is None:
        return None
    budget_cap = int(row["budget_cap"] or 0)
    budget_spent = int(row["budget_spent"] or 0)
    closeout_reserve = int(row["closeout_reserve"] or 0)
    return {
        "id": row["id"],
        "workspaceId": row["workspace_id"],
        "objective": row["objective"],
        "status": row["status"],
        "version": int(row["version"]),
        "authorizationActive": bool(row["authorization_active"]),
        "budgetCap": budget_cap,
        "budgetSpent": budget_spent,
        "closeoutReserve": closeout_reserve,
        "budgetRemaining": max(0, budget_cap - budget_spent),
        "unknownReceipts": int(row["unknown_receipts"] or 0),
    }


_read_scoped_goal = read_scoped_goal


def is_substantive_tool_event(event: Mapping[str, Any]) -> bool:
    """Pi pi-goal rule: count only non-error top-level non-meta tool executions."""
    return (
        event.get("toolName") not in {"get_goal", "propose_goal_update"}
        and not event.get("isError")
        and not event.get("parentToolCallId")
    )


def _text_result(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "details": payload,
    }


def create_goal_extension(
    *,
    con: Any,
    goal_id: str,
    owner_id: str,
    round_token: str | None = None,
    on_ready: Callable[[str, int], None] | None = None,
    on_proposal: Callable[[dict[str, Any]], None] | None = None,
) -> Callable[[Any], None]:
    """Create a scoped native extension factory for one goal.

    The caller owns the connection and supplies callbacks for this binding.
    Proposals never mutate the grant. Readiness needs a live admitted round.
    """
    scoped_goal_id = str(goal_id or "").strip()
    scoped_owner_id = str(owner_id or "").strip()
    if not scoped_goal_id:
        raise ValueError("goal_id must be a non-empty string")
    if not scoped_owner_id:
        raise ValueError("owner_id must be a non-empty string")

    def extension(api: Any) -> None:
        tools_used = 0
        signalled = False

        def on_agent_start(_event: Any, _ctx: Any) -> None:
            nonlocal tools_used
            tools_used = 0

        def on_tool_execution_end(event, _ctx):
            nonlocal tools_used
            if is_substantive_tool_event(event):
                tools_used += 1

        def on_agent_before_settle(event, _ctx):
            nonlocal tools_used, signalled
            used, tools_used = tools_used, 0
            if (not used or signalled or not on_ready or not round_token or event.get("outcome") != "completed"
                    or event.get("continue") or event.get("context", {}).get("pendingMessages")):
                return
            active = goal_rounds.active(con, scoped_goal_id)
            if (not active or active["phase"] != "admitted" or active["owner_id"] != scoped_owner_id
                    or active["token"] != round_token):
                return
            view = _read_scoped_goal(con, scoped_goal_id)
            if (view and view["version"] == active["expected_version"] and view["status"] == "running"
                    and view["authorizationActive"] and not view["unknownReceipts"]
                    and view["budgetRemaining"] > view["closeoutReserve"]):
                signalled = True
                on_ready(scoped_goal_id, view["version"])

        async def exec_get_goal(
            _tool_call_id: str,
            params: Mapping[str, Any] | None,
            _signal: Any,
            _on_update: Any,
            _ctx: Any,
        ) -> dict[str, Any]:
            requested_id = params.get("goal_id") if isinstance(params, Mapping) else None
            if requested_id is not None and str(requested_id).strip() != scoped_goal_id:
                return _text_result({"error": "goal_out_of_scope", "scopedGoalId": scoped_goal_id})
            view = _read_scoped_goal(con, scoped_goal_id)
            if view is None:
                return _text_result({"error": "goal_not_found", "scopedGoalId": scoped_goal_id})
            return _text_result(view)

        async def exec_propose_goal_update(
            _tool_call_id: str,
            params: Mapping[str, Any] | None,
            _signal: Any,
            _on_update: Any,
            _ctx: Any,
        ) -> dict[str, Any]:
            data = params if isinstance(params, Mapping) else {}
            requested_id = data.get("goal_id")
            if requested_id is not None and str(requested_id).strip() != scoped_goal_id:
                return _text_result({"error": "goal_out_of_scope", "scopedGoalId": scoped_goal_id})
            summary = str(data.get("summary") or "").strip()
            if not summary:
                return _text_result({"error": "summary_required", "scopedGoalId": scoped_goal_id})
            raw_refs = data.get("evidenceRefs")
            evidence_refs = (
                [str(item).strip() for item in raw_refs if str(item).strip()]
                if isinstance(raw_refs, list)
                else []
            )
            proposal = {
                "goalId": scoped_goal_id,
                "summary": summary,
                "reason": str(data.get("reason") or "").strip(),
                "proposedStatus": str(data.get("proposedStatus") or "").strip() or None,
                "evidenceRefs": evidence_refs,
                "applied": False,
                "requiresConfirmation": True,
                "createdAt": int(time.time()),
            }
            if on_proposal is None:
                return _text_result({"error": "no_proposal_recipient", "applied": False})
            on_proposal(dict(proposal))
            return _text_result({"accepted": True, "applied": False, "proposal": proposal})

        api.on("agent_start", on_agent_start)
        api.on("tool_execution_end", on_tool_execution_end)
        api.on("agent_before_settle", on_agent_before_settle)

        api.registerTool(
            ToolDefinition(
                name="get_goal",
                label="Get Scoped Goal",
                description="Read-only lookup of the single goal bound to this session.",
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
                    "Record a non-binding suggestion for the bound goal. "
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

    return extension
