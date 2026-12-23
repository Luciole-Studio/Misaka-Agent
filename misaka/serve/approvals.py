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


def _format_proposal_summary(kind: str, payload: dict) -> str:
    direct = payload.get("plan_markdown") or payload.get("summary")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    parts: list[str] = []
    if kind == "consent":
        parts.append("部分结论认为原问题的前提不成立，需要确认是否允许最终报告据此作答。")
    else:
        parts.append("请核对本轮研究方案后决定是否继续。")
    for key, label in (
        ("question", "研究问题"),
        ("reason", "原因说明"),
        ("proposed_action", "拟执行动作"),
        ("action", "拟执行动作"),
    ):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(f"- {label}：{val.strip()}")
    cards = payload.get("cards")
    if isinstance(cards, list) and cards:
        parts.append(f"- 任务卡数量：{len(cards)} 项")
    budget = payload.get("max_calls") or payload.get("budget")
    if isinstance(budget, (int, float)) and not isinstance(budget, bool):
        parts.append(f"- 预算上限：{budget}")
    return "\n".join(parts)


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
        summary = _format_proposal_summary(identity["kind"], payload)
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
