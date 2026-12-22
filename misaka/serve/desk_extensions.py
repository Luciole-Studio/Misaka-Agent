"""Versioned additions to a running study, limited to its authorized readers and pages."""

from __future__ import annotations

from starlette.exceptions import HTTPException

from misaka.core.research import desk_scope
from misaka.core.research.scope import effective_call_cap
from misaka.serve import desk_board, market, preferences
from misaka.serve import desk_store as store


def park(db, wid, state, run):
    if not run.get("extension"):
        return False
    run.update(status="stopped", phase="待决定是否补充研究")
    desk_board.stop(db, run)
    run.update(_owner=None, _attempt=None)
    store.save(db, wid, state)
    return True


def amend(db, root, wid, state, data):
    run = store.find(state["runs"], data.runId)
    if (
        run["practice"]
        or run.get("_goalId")
        or run.get("driver") == "native"
        or not run.get("nativeRunId")
        or run["status"] not in ("running", "stopped", "interrupted")
        or run.get("toolRequest")
        or run["planVersion"] != data.planVersion
    ):
        raise HTTPException(409, "当前研究状态已变化，或有工具请求待处理。")
    pending = run.get("extension")
    if data.action == "proposeExtension":
        if pending or not data.question.strip() or len(run.get("extensions", [])) >= 12:
            raise HTTPException(409, "请先完成现有补充研究或核对问题。")
        if data.by not in {
            s["by"] for s in run["stages"] if s["kind"] in ("evidence", "final")
        }:
            raise HTTPException(403, "只可指派给总管或本计划已有的普通取证成员。")
        if (
            run["status"] == "running"
            and run["receipts"]
            and run["receipts"][-1]["status"] == "reserved"
            and run["receipts"][-1]["kind"] == "final"
        ):
            raise HTTPException(409, "交稿已发出，不能追加工作。")
        source = next(
            (m for m in desk_scope.materials(run) if m["sourceId"] == data.sourceId),
            None,
        )
        if not source or data.page not in store.page_numbers(source):
            raise HTTPException(403, "补充取证必须在已有授权页段内。")
        new = max(
            run["limit"], run["used"] + len(run["stages"]) - len(run["_sealed"]) + 1
        )
        if (
            run["receipts"]
            and run["receipts"][-1]["status"] == "reserved"
            and new > run["limit"]
        ):
            new -= 1
        if new > 5000 or effective_call_cap(new) < new:
            raise HTTPException(409, "超过研究上限。")
        preferences.enforce_research(wid, {**run, "limit": new})
        run["extension"] = {
            "id": store.token(),
            "by": data.by,
            "model": run["memberModels"].get(data.by, run["model"]),
            "sourceId": data.sourceId,
            "number": source.get("number", 1),
            "page": data.page,
            "question": data.question,
            "limit": new,
            "before": run["limit"],
            "version": run["planVersion"],
        }
        return
    if not pending or pending["id"] != data.proposalId or run["status"] == "running":
        raise HTTPException(409, "补充要求已更新，或还在等待当前请求结束。")
    if data.accept:
        store.validate_origins(state, run)
        store.permitted(root, wid, run)
        market.validate(root, wid, run)
        start = len(run["_sealed"])
        if (
            not run.get("_approvedVersion")
            or pending["version"] != run["_approvedVersion"]
        ):
            raise HTTPException(409, "原计划缺少有效批准。")
        if (
            pending["limit"] - run["used"] < len(run["stages"]) - start + 1
            or effective_call_cap(pending["limit"]) < pending["limit"]
        ):
            raise HTTPException(409, "额度已变化，请拒绝本次新增要求并重新核对。")
        preferences.enforce_research(wid, {**run, "limit": pending["limit"]})
        changed = db.execute(
            "UPDATE desktop_studies SET call_cap=? WHERE run_id=? AND workspace_id=? AND call_cap=?",
            (pending["limit"], run["id"], wid, run["limit"]),
        ).rowcount
        if changed != 1:
            raise HTTPException(409, "原研究额度或归属已变化。")
        while start < len(run["stages"]) and run["stages"][start]["kind"] in (
            "select",
            "cold",
        ):
            start += 1
        # Completed tool receipts belong to the original step, including when
        # a newly approved card must run before that step resumes.
        for name in ("_toolResults", "toolHistory"):
            for result in run.get(name, []):
                if result["index"] >= start:
                    result["index"] += 1
        for receipt in run["receipts"]:
            if receipt.get("stageIndex", -1) >= start:
                receipt["stageIndex"] += 1
        run["stages"].insert(
            start,
            {
                "by": pending["by"],
                "kind": "evidence",
                "label": "补充取证",
                "extra": pending,
            },
        )
        run["planVersion"] += 1
        run["_approvedVersion"] = run["planVersion"]
        run["limit"] = pending["limit"]
    run.pop("extension")
    run.setdefault("extensions", []).append({**pending, "approved": data.accept})
    run["phase"] = (
        "已批准补充工作，等待继续" if data.accept else "已保留原计划，等待继续"
    )
