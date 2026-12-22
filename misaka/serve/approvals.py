"""Discover actionable proposals through the original node's private session control."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

from starlette.exceptions import HTTPException

from misaka.core import session_control
from misaka.core.platform import processes
from misaka.core.research import planner, recovery, review, runs
from misaka.serve.exports import public_text

CONFLICT = "审批对象或版本已变化，请刷新后核对。"


@dataclass(frozen=True)
class ReviewDecision:
    record: dict
    identity: dict
    public: dict
    revision_failed: bool


async def _inspect(con, run, node):
    path = planner.lo_session_file(run, node)
    if not path:
        return None
    try:
        record = await recovery._owner_record(path)
        sid = await recovery._session_identity(path, record)

        async def liveness(pid, identity):
            return await asyncio.to_thread(processes.observe_liveness, pid, identity)

        state, reply = await recovery._probe_control(node, path, sid, record, liveness)
        if (state != "live" or "research_decision" not in reply.get("capabilities", ())
                or recovery._verify_node_workflow(run["id"], node["id"], reply, empty="unknown",
                                                  unknown="unknown") != "live"):
            return None
        workflow = reply["workflow"]
        identity = workflow.get("review")
        if not identity or identity["nodeId"] != node["id"]:
            return None
        pending = review.proposal(con, run, node, identity["kind"])
        if not pending:
            return None
        number, row = pending
        payload = row["payload"]
        if (row["tool_call_id"] != identity["toolCallId"] or number != identity["round"]
                or review.digest(payload) != identity["version"] or row["session_file"] != path):
            return None
        summary = payload.get("plan_markdown") or payload.get("summary") or (
            "部分结论认为原问题的前提不成立。是否允许最终报告据此作答？"
            if identity["kind"] == "consent" else "请核对以下汇总方案。")
        details = json.dumps(payload, ensure_ascii=False, indent=2)
        public = {**identity, "summary": public_text(summary), "details": public_text(details)}
        return ReviewDecision(record, identity, public, bool(workflow.get("revisionFailed")))
    except (KeyError, OSError, ValueError, TypeError):
        # An unverified or legacy session is read-only.
        return None


async def proposals(con, run):
    if run["status"] != "active" or not run["driver_lock"]:
        return []
    targets = [node for node in runs.nodes(con, run["id"])
               if runs.is_root(node) or node["status"] == "awaiting_approval"]
    results = await asyncio.gather(*(_inspect(con, run, node) for node in targets))
    return [item for item in results if item]


async def decide(target: ReviewDecision, run_id: str, command):
    try:
        result = await session_control.request(
            target.record, "research_decision", runId=run_id, requestId=command.requestId,
            review=target.identity, action=command.action, text=command.text,
        )
    except ValueError:
        raise HTTPException(409, CONFLICT) from None
    except (OSError, TimeoutError, KeyError):
        return {"requestId": command.requestId, "status": "unknown"}
    return {"requestId": command.requestId, "status": result["status"]}
