"""Read one native ledger into its approved Desk record. Never start a driver on refresh."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from starlette.exceptions import HTTPException

from misaka.config import CFG
from misaka.core.platform import processes
from misaka.core.research import desk, drafts, modes, runs
from misaka.serve import desk_store, exports, research_store


def _receipts(board, rid):
    entries = board.execute("""
        SELECT c.*, t.assignee, r.kind, r.branch_id
        FROM desktop_research_calls c
        LEFT JOIN tasks t ON t.id=c.task_id
        LEFT JOIN research_cards r ON r.task_id=c.task_id AND r.run_id=c.run_id
        WHERE c.run_id=? ORDER BY c.number
    """, (rid,))
    result = []
    for call in entries:
        status = {"confirmed": "completed", "inFlight": "reserved"}.get(call["status"], "unknown")
        if status == "reserved" and processes.observe_liveness(call["pid"], call["identity"]).exit_kind:
            status = "unknown"
        # The ledger records model and task, not which pages that particular request read.
        result.append({"id": f"{rid}-{call['number']}", "sequence": call["number"],
                       "by": call["assignee"] or "总管", "kind": call["kind"] or "native",
                       "nodeId": call["branch_id"], "taskId": call["task_id"], "model": call["model"],
                       "status": status, "pages": []})
    return result


def _refresh(board, root, wid, record):
    row, run = research_store.lookup(board, root, record["id"])
    if row["workspace_id"] != wid or row["desk_digest"] is None:
        raise HTTPException(409, "研究登记与已批准的材料或接收者不一致，请核对研究图。")
    receipts = _receipts(board, run["id"])
    record.update(used=len(receipts), receipts=receipts)
    stale = record.get("_staleNative")
    if run["status"] == "active" and stale == {"driverLock": run["driver_lock"], "updatedAt": run["updated_at"]}:
        return
    if stale is not None:
        record.pop("_staleNative", None)
    record["error"] = ""
    if run["status"] == "done":
        body = exports.report_text(board, run)
        source, pages = desk_store.permitted(root, wid, record)
        record["nativeQuality"] = modes.quality(board, run)
        artifact = runs.artifact(board, run["final_artifact"])
        metadata = json.loads(artifact["metadata_json"] or "{}")
        record["_nativeNotes"] = list(dict.fromkeys(metadata.get("limitations", ())))
        delivery = desk.deliver(record, pages, source.name, body)
        if not delivery["versions"]:
            raise HTTPException(409, "原生研究没有可编辑的正文，请核对研究图。")
        record.update(**delivery, _owner=None, _attempt=None)
        return
    if run["status"] == "revoked":
        from misaka.serve.desk_actions import control
        control(root, wid, record, "revoke")
        return
    status, phase = {
        "waiting_input": ("running", "请在研究图中补充说明"),
        "stopping": ("running", "正在停止原生研究"),
        "stopped": ("stopped", "已停止，进度保存在研究图中"),
        "failed": ("interrupted", "原生研究中断，请在研究图中核对"),
    }.get(run["status"], ("running", "原生研究进行中"))
    if run["phase"] == "launch_failed":
        status, phase = "interrupted", "原生研究启动失败"
    elif run["status"] == "active" and runs.root(board, run["id"])["status"] == "awaiting_approval":
        phase = "请在研究图中审核计划"
    record.update(status=status, phase=phase)
    if status == "stopped" and len(receipts) >= row["call_cap"] - 1 and not record.get("versions"):
        record["error"] = "剩余额度不足以继续派工并交稿。请核对调用账本与已有成果。"
    record["waitingReason"] = ("plan_approval" if phase == "请在研究图中审核计划" else
                               "clarification" if run["status"] == "waiting_input" else None)


def sync(db, root, wid, state):
    pending = [r for r in state["runs"] if r.get("driver") == "native" and r.get("nativeRunId")
               and r["status"] in ("running", "stopped", "interrupted")]
    if not pending:
        return
    # Ledger admissions take a board write lock before checking Desk grants.
    # Read a WAL snapshot here without taking a second writer lock in reverse order.
    uri = Path(CFG["db"]).expanduser().resolve().as_uri() + "?mode=ro"
    changed = False
    previews = []
    with closing(sqlite3.connect(uri, uri=True)) as board:
        board.row_factory = sqlite3.Row
        board.execute("BEGIN")
        for record in pending:
            record.pop("workingText", None)
            previous = record.copy()
            try:
                _refresh(board, root, wid, record)
                if record["status"] in ("running", "stopped", "interrupted"):
                    node = runs.root(board, record["id"])
                    if (node is not None and (text := drafts.working_text(board, record["id"], node["id"]))
                            and desk_store.preview_permitted(root, wid, state, record)):
                        previews.append((record, exports.public_text(text)))
            except HTTPException as exc:
                record.update(status="interrupted", phase="原生研究暂时无法同步", error=exc.detail)
            changed |= record != previous
    if changed:
        desk_store.save(db, wid, state)
    # Project the live manuscript only in the response. It has no adopted/verified status.
    for record, text in previews:
        record["workingText"] = text
