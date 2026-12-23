"""Bounded, local assignments using the native research graph and card protocol.

The service owns a board in its catalog, isolated from the general-purpose
CLI dispatcher. A restricted member gets only the material read for its
specific card. The vault, other members' first drafts and the board itself
are not model tools. All functions participate in the caller's write_txn.
"""
from __future__ import annotations

import json
import os
import secrets
from types import SimpleNamespace

from starlette.exceptions import HTTPException

from misaka.core.platform import cards, processes, tasks
from misaka.core.research import desk_scope, runs
from misaka.core.research.scope import MARKER, effective_call_cap
from misaka.serve import research_store, workspaces


def _lost():
    return HTTPException(409, "研究执行权或调用记录已变化，请刷新后核对。")


def check_recovery(db, root, wid, record):
    """Cross-check the native ledger too. A stale desk snapshot cannot grant a second lease."""
    rid = record["id"]
    binding, run = research_store.lookup(db, root, rid)
    if (binding["workspace_id"] != wid or run["status"] != "stopped" or run.get("driver_lock")
            or binding["call_cap"] != record["limit"] or binding["question"] != record["question"]
            or json.loads(binding["sources"]) != [m["sourceId"] for m in desk_scope.materials(record)]
            or json.loads(binding["models"]) != {"model": record["model"], "sisterModels": record["memberModels"]}):
        raise _lost()
    calls = db.execute("SELECT task_id, model, status FROM desktop_research_calls "
                       "WHERE run_id=? ORDER BY number", (rid,))
    if [tuple(row) for row in calls] != [(r["taskId"], r["model"], "confirmed") for r in record["receipts"]
                                        if r["status"] != "unsent"]:
        raise _lost()


def activate(db, root, wid, record):
    rid = record["id"]
    if not record.get("nativeRunId"):
        home = workspaces.checked_child(root / "studies")
        home.mkdir(parents=True, exist_ok=True)
        area = home / secrets.token_hex(12)
        area.mkdir(mode=0o700)
        (area / MARKER).touch(mode=0o600)
        run = runs.create(db, workspace=area, question=record["question"],
                          limits=record["limits"], reserved_id=rid)
        research_store.bind(
            db, root, run,
            SimpleNamespace(workspaceId=wid, sourceIds=[g["sourceId"] for g in desk_scope.materials(record)],
                            question=record["question"]),
            {"model": record["model"], "sisterModels": record["memberModels"]}, record["limit"],
        )
        record["nativeRunId"] = rid
        record["_rootNode"] = runs.root(db, rid)["id"]
        record["_branches"] = {}
    else:
        binding, run = research_store.lookup(db, root, rid)
        if binding["workspace_id"] != wid or run["status"] != "stopped":
            raise _lost()
    lock = record["_attempt"]
    if not runs.acquire_driver(db, rid, lock, ttl_seconds=600, expected_lock=None):
        raise _lost()
    record["_lease"] = lock
    runs.set_state(db, rid, status="active", phase="research", driver_lock=lock)
    runs.set_node(db, record["_rootNode"], status="running")


def verify(db, record):
    lock = record.get("_lease")
    if lock != record["_attempt"] or not lock or not runs.holds_driver(db, record["id"], lock):
        raise _lost()


def reserve(db, root, wid, record, receipt, stage):
    rid, lock = record["id"], record["_lease"]
    verify(db, record)
    binding, run = research_store.lookup(db, root, rid)
    models = json.loads(binding["models"])
    target = models["sisterModels"].get(receipt["by"], models["model"])
    number = db.execute("SELECT count(*) + 1 FROM desktop_research_calls WHERE run_id=?", (rid,)).fetchone()[0]
    if (run["status"] != "active" or run["stop_requested"] or binding["workspace_id"] != wid
            or target != receipt["model"] or number != record["used"]
            or number > effective_call_cap(binding["call_cap"])):
        raise _lost()
    runs.heartbeat_driver(db, rid, lock, ttl_seconds=600)
    node_id = record["_rootNode"]
    kind = stage["kind"]
    # A member's independent line and the alternative interpretation are
    # explicit approved branches. A correction never creates a new branch.
    if record["mode"] == "deep" and kind in ("cold", "select", "counter", "evidence"):
        key = "alternative" if kind == "counter" else "reader:" + stage["by"]
        if key not in record["_branches"]:
            question = record["topic"] if kind in ("select", "cold") else stage["label"] + " · " + record["question"]
            branch = runs.create_node(db, rid, question=question, parents=[node_id])
            record["_branches"][key] = branch["id"]
        node_id = record["_branches"][key]
        runs.set_node(db, node_id, status="running")
    node = runs.node(db, node_id)
    group = "review" if kind == "review" else "research"

    def attach(task_id):
        # Unsent attempts release their budget slot but retain their audit card.
        # A resumed attempt needs its own ID, even when reusing the same slot.
        runs.link_task(db, rid, task_id, kind=group, node=node, local_id=receipt["id"])

    tid = cards.create(
        db, run["workspace"], stage["label"], "工作台授权任务，按本次批准的材料、对象及页段执行。",
        stage["by"], model=target, after_row=attach,
    )
    pid = os.getpid()
    identity = processes.identity(pid)
    if not tasks.claim(db, tid, lock, generation=1, pid=pid, worker_identity=identity):
        raise _lost()
    db.execute("INSERT INTO desktop_research_calls VALUES (?,?,?,?,?,?,'inFlight')",
               (rid, number, tid, target, pid, identity))
    receipt.update(taskId=tid, nodeId=node_id, sequence=number)
    runs.set_state(db, rid, phase=kind, driver_lock=lock)


def settle(db, record, receipt, *, interrupted=False):
    rid = record["id"]
    tid = receipt["taskId"]
    state = "unknown" if interrupted else "confirmed"
    result = db.execute("UPDATE desktop_research_calls SET status=? WHERE run_id=? AND task_id=? AND status='inFlight'",
                        (state, rid, tid))
    if result.rowcount != 1:
        raise _lost()
    # Unknown answers remain billed even if a process disappears.
    if interrupted:
        if not tasks.mark_stopped(db, tid, generation=1):
            raise _lost()
    else:
        verify(db, record)
        if not tasks.submit_task(db, tid, generation=1, claim_lock=record["_lease"]):
            raise _lost()
        if receipt["nodeId"] != record["_rootNode"] and receipt["kind"] != "select":
            runs.set_node(db, receipt["nodeId"], status="done")
    tasks.add_event(db, tid, "desk_call", {k: receipt.get(k) for k in
                    ("id", "kind", "model", "pages", "locations", "sourceVersion", "tokens", "inputChars", "status")})


def finish(db, record):
    verify(db, record)
    rid, lock = record["id"], record["_lease"]
    run = runs.get(db, rid)
    artifact = None
    if record["versions"]:
        artifact, _ = runs.write_text(
            db, rid, "desk_report", "工作台候选稿", runs.run_path(run, "desk-report.md"),
            record["versions"][0]["body"], metadata={"status": record["status"], "version": 1},
        )
    runs.set_node(db, record["_rootNode"], status="done")
    runs.set_state(db, rid, phase="delivered", status="done", final_artifact=artifact, driver_lock=lock)
    runs.release_driver(db, rid, lock)
    record.pop("_lease")


def stop(db, record):
    rid, lock = record["id"], record.get("_lease")
    if not lock:
        return
    if not runs.holds_driver(db, rid, lock):
        raise _lost()
    if record["receipts"]:
        last = record["receipts"][-1]
        if last.get("status") == "unknown":
            # A resumed driver can stop before its first reservation. In that
            # case the last receipt belongs to a previously stopped card.
            call = db.execute(
                "SELECT c.status, t.status, t.claim_lock FROM desktop_research_calls c "
                "JOIN tasks t ON t.id=c.task_id WHERE c.run_id=? AND c.number=? AND c.task_id=?",
                (rid, last["sequence"], last["taskId"]),
            ).fetchone()
            if call is None:
                raise _lost()
            if tuple(call) == ("inFlight", "running", lock):
                settle(db, record, last, interrupted=True)
            elif tuple(call) != ("unknown", "stopped", None):
                raise _lost()
    runs.set_state(db, rid, status="stopped", phase=record["status"], driver_lock=lock)
    runs.release_driver(db, rid, lock)
    record.pop("_lease")


def release_unsent(db, record):
    """An explicit local refusal before the provider could receive payloads."""
    verify(db, record)
    last = record["receipts"][-1]
    if last["status"] != "reserved":
        raise _lost()
    tid = last["taskId"]
    changed = db.execute("DELETE FROM desktop_research_calls WHERE run_id=? AND number=? AND task_id=? "
                         "AND status='inFlight'", (record["id"], last["sequence"], tid))
    if changed.rowcount != 1:
        raise _lost()
    tasks.mark_stopped(db, tid, generation=1)
    tasks.add_event(db, tid, "desk_unsent", {"id": last["id"]})
    last["status"] = "unsent"
    record["used"] -= 1


def withdraw(db, root, record):
    """Retire the managed candidate, leaving any author-owned export alone."""
    rid = record["id"]
    _, run = research_store.lookup(db, root, rid)
    for artifact in runs.artifacts(db, rid, kind="desk_report"):
        try:
            runs.artifact_text(artifact)
        except (OSError, ValueError):
            # Do not replace a locally modified file. Flag it for manual review.
            record["withdrawalWarning"] = "本机研究副本缺失或已由外部修改，请核对。"
            continue
        runs.write_text(db, rid, "withdrawn", "撤销记录", runs.run_path(run, "desk-report.md"),
                        "已撤销此候选稿的访问授权。")
    runs.set_state(db, rid, phase="withdrawn", status="revoked", final_artifact="")
    record["_withdrawn"] = True


def partial(db, record):
    """Closing an interrupted study is an explicit, terminal limited handoff."""
    rid = record["id"]
    run = runs.get(db, rid)
    if run["status"] != "stopped" or not record["versions"]:
        return
    artifact, _ = runs.write_text(db, rid, "desk_report", "工作台阶段稿", runs.run_path(run, "desk-report.md"),
                                  record["versions"][0]["body"], metadata={"status": "limited"})
    runs.set_state(db, rid, phase="partial", status="done", final_artifact=artifact)
