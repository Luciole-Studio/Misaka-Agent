"""Versioned decisions on a headless node's own control socket.

The owner rechecks the graph inside the writer transaction. It invokes the same
phase tools as the CLI. Approval tools are never exposed to a managed model.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

from misaka.core.research import planner, runs, views


def proposal(con, run, node, kind):
    """The current actionable proposal, including its exact tool call and payload."""
    rid, nid = run["id"], node["id"]
    if run["status"] != "active" or run["stop_requested"] or node["run_id"] != rid:
        return None
    if kind == "plan" and node["status"] == "awaiting_approval":
        number, plan = runs.current_plan(con, rid, nid)
        if runs.plan_pending_approval(con, rid, nid, current=(number, plan)):
            return number, plan
    if not runs.is_root(node):
        return None
    if kind == "reconcile":
        records = runs.reconcile_rounds(con, rid)
        if records and records[-1]["applied_at"] is None and not records[-1]["approved_call_id"]:
            return records[-1]["round"], records[-1]
    if kind == "consent" and not runs.action(con, rid, nid, runs.CONSENT_KEY):
        evidence = [{"nodeId": n["id"], "question": n["question"],
                     "artifactId": views.syntheses(con, run, n)[-1]["id"],
                     "grounds": views.dissolution(con, run, n)["grounds"]}
                    for n in views.dissolving_nodes(con, run)]
        if evidence:
            return 1, {"session_file": run["root_session"], "payload": {"grounds": evidence},
                       "tool_call_id": "consent-" + digest(evidence)}
    return None


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def pending_review(con, run, node, control):
    """An identity only. The service reads the proposal body from the same board."""
    if control.inputs or not control.session.isIdle:
        return None
    tools = {tool.name for tool in getattr(control, "review_tools", ())}
    if "misaka_research_assign" in tools and "misaka_research_start" in tools:
        kind = "plan"
    elif "misaka_research_reconcile" in tools and "misaka_research_start" in tools:
        kind = "reconcile"
    elif "misaka_research_consent" in tools:
        kind = "consent"
    else:
        return None
    current = runs.get(con, run["id"])
    owner = runs.node(con, node["id"])
    pending = proposal(con, current, owner, kind)
    if not pending:
        return None
    number, record = pending
    path = control.session.sessionManager.sessionFile
    if (not path or path != planner.lo_session_file(current, owner)
            or not record["tool_call_id"] or record["session_file"] != path):
        return None
    return {"kind": kind, "nodeId": owner["id"], "round": number, "toolCallId": record["tool_call_id"],
            "version": digest(record["payload"])}


async def decide(con, run, node, control, command, *, revise=None):
    """Accept a single decision. Nothing here interprets ordinary conversation."""
    with runs.owned_txn(con, run, node):
        pending = pending_review(con, run, node, control)
        if (pending is None or command.get("instance") != control.catalog.instance
                or command.get("runId") != run["id"] or command.get("review") != pending):
            raise ValueError("Research review was superseded.")
        action = command["action"]
        tools = {tool.name: tool for tool in control.review_tools}
        kind = pending["kind"]
        if action == "revise":
            text = str(command.get("text") or "").strip()
            if kind == "consent" or revise is None or not text:
                raise ValueError("This proposal cannot be revised.")
            tool = tools["misaka_research_assign" if kind == "plan" else "misaka_research_reconcile"]
            task = asyncio.create_task(revise(text, tool, pending))
            control.inputs.add(task)
            task.add_done_callback(control.inputs.discard)
            return {"status": "accepted"}
        if action not in {"approve", "reject"}:
            raise ValueError("Unknown research decision.")
        if kind == "consent":
            tool = tools["misaka_research_consent"]
            payload = {"agreed": action == "approve"}
        elif action == "reject":
            runs.request_stop(con, run["id"])
            return {"status": "accepted"}
        else:
            tool = tools["misaka_research_start"]
            payload = {"summary": "Approved in the research review."}
        # These native command handlers check ownership and write synchronously,
        # without suspending or running inference inside the transaction.
        await tool.execute("review-" + command["requestId"], payload, None, None, control.session)
        return {"status": "completed"}


def bind(control, bridge, con, run, node, cfg):
    """A revision has exactly one writable proposal tool on its own session."""
    describe = control.describe
    control.allow_input = False

    async def revise(text, tool, previous):
        try:
            _obj, _answer, error = await bridge._execute(
                f"Revise the current proposal using {tool.name}. It still requires explicit human approval. "
                f"The user's requested changes follow.\n{text}",
                {"session_dir": str(Path(bridge.session_file).parent), "extra_tools": [tool],
                 "usage_db": cfg["db"], "usage_task_id": run["id"], "usage_generation": 1},
            )
            current = proposal(con, runs.get(con, run["id"]), runs.node(con, node["id"]), previous["kind"])
            unchanged = current and current[1]["tool_call_id"] == previous["toolCallId"] and (
                digest(current[1]["payload"]) == previous["version"])
            control.error = error or ("Revision unconfirmed." if unchanged else "")
        except Exception:  # noqa: BLE001 - An uncertain model turn cannot be replayed.
            control.error = "Revision unconfirmed."

    async def handle(command):
        return await decide(con, run, node, control, command, revise=revise)

    control.on_research_decision = handle
    control.describe = lambda: {**describe(), "review": pending_review(con, run, node, control),
                                "revisionFailed": bool(control.error)}
