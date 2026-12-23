"""Drive an approved goal through the existing Desk scheduler and its durable call ledger.

The core chooses the next action. This adapter fences execution ownership,
validates project material, dispatches jobs and waits for their receipts.
"""
from __future__ import annotations

import asyncio
import json
import logging

from starlette.exceptions import HTTPException

from misaka.core import goal, goal_research, goal_rounds
from misaka.core.platform import tasks
from misaka.core.research import runs
from misaka.serve import desk, desk_native, goals, recovery, research
from misaka.serve import desk_store as store

routes = []
log = logging.getLogger(__name__)
_POLL_INTERVAL = 0.5


def _jobs(app):
    if not hasattr(app.state, "goal_jobs"):
        app.state.goal_jobs = {}
    return app.state.goal_jobs


def active_count(app):
    return len(_jobs(app))


def _owner(app):
    pid, started = store.worker_identity()
    return f"{pid}:{started}:{app.state.server_instance_id}"


def check_grant(db, run, *, receiver=None):
    row = db.execute(
        "SELECT status,authorization_active,auth_version,version,auth_scope_json FROM goal_runs WHERE id=? AND workspace_id=?",
        (run["_goalId"], run["workspaceId"]),
    ).fetchone()
    active = goal_rounds.active(db, run["_goalId"])
    if (not row or tuple(row[:4]) != ("running", 1, run["_goalAuthVersion"], run["_goalVersion"])
            or not active or active["token"] != run["_goalRound"] or active["phase"] != "admitted"
            or bool(active.get("closeout")) != bool(run.get("_goalCloseout"))):
        raise HTTPException(409, "目标已暂停或授权已变化，停止派工。")
    if receiver is not None:
        scope = json.loads(row[4])
        if "modelFingerprints" in scope:
            from misaka.core.model_controls import capability
            try:
                goal_research.check_receiver(scope, f"{receiver.provider}/{receiver.id}",
                                             capability(receiver)["fingerprint"])
            except goal.GoalConflict as exc:
                raise HTTPException(409, str(exc)) from None


def _ledger(con, item):
    return goal_research.reconcile_ledger(con, item, store.snapshot(con, item["workspaceId"])["runs"])


async def _start(app, con, item, action, token):
    previous, existing, closeout = action.previous, action.existing, action.closeout
    gid, wid = item["id"], item["workspaceId"]
    owner = _owner(app)
    client = "goal:" + gid

    def guard(db, state):
        live = db.execute("SELECT status,version,auth_version,authorization_active FROM goal_runs WHERE id=?",
                          (gid,)).fetchone()
        if not live or tuple(live) != ("running", item["version"], item["authVersion"], 1):
            raise goal.GoalConflict("目标或授权已变化。")
        active = goal_rounds.active(db, gid)
        if (not active or active["token"] != token or active["owner_id"] != owner
                or bool(active.get("closeout")) != closeout):
            raise goal.GoalConflict("目标执行权已变化。")
        if closeout:
            parent = store.find(state["runs"], previous["id"])
            if not goal_research.cut_final(parent) or parent["versions"] != previous["versions"]:
                raise goal.GoalConflict("原稿已变化，停止自动统稿。")

    def bind(db, state):
        run = state["runs"][0]
        if first := item["authScope"].get("memberFirstSourceIds"):
            if run.get("driver") != "native":
                raise goal.GoalConflict("当前研究方式不支持成员先行查阅。")
            run["_memberFirstSourceIds"] = first
        goal_research.check_dispatch(run, item, closeout=closeout)
        if closeout:
            from misaka.serve import generation

            final = run["stages"][0]
            if generation.config_for(previous, final) != generation.config_for(run, final):
                raise goal.GoalConflict("模型接收地址或生成设置变化，请重新确认。")
            run.update(_goalCloseout=True, _goalCutReceipt=previous["receipts"][-1]["id"])
        elif previous and any(previous.get(k, {}) != run.get(k, {})
                            for k in ("generationResolved", "generationByStage")):
            raise goal.GoalConflict("模型接收地址或生成设置变化，请重新确认。")
        if previous:
            run["_goalParent"] = previous["id"]
        run.update(_goalId=gid, _goalAuthVersion=item["authVersion"], _goalVersion=item["version"],
                   _goalRound=token, _goalRevision=previous.get("_goalRevision", 0) + 1 if previous else 0)
        ids = item["runIds"] + [run["id"]]
        step = "续写稿件" if closeout else ("复核并修订" if previous else "调查原文")
        db.execute("UPDATE goal_runs SET run_ids_json=?,owner_instance_id=?,next_step=? WHERE id=?",
                   (json.dumps(ids),owner,step,gid))

    if existing is None or closeout:
        plan = goal_research.authorized_plan(con, app.state.root, item, previous, token, closeout=closeout)
    if existing is None:
        plan.update(requestId=token, revision=store.snapshot(con, wid)["revision"])
        state = await desk.submit(app, wid, client, client, plan, guard=guard, on_commit=bind)
        run = state["runs"][0]
    else:
        run = existing
        goal_research.check_dispatch(run, item, closeout=closeout)
        state = store.snapshot(con, wid)
    rid = run["id"]

    def admit(db, state):
        current = store.find(state["runs"], rid)
        goal_research.check_dispatch(current, item, closeout=closeout)
        if closeout:
            goal_research.check_closeout_parent(current, store.find(state["runs"], previous["id"]))
        if current.get("_goalId") != gid or current.get("_goalAuthVersion") != item["authVersion"]:
            raise goal.GoalConflict("研究已脱离目标。")
        if not goal_rounds.admit(db, token, owner_id=owner, closeout=closeout):
            raise goal.GoalConflict("目标轮次已过期。")
        current.pop("_pausedByGoal", None)
        current.pop("_staleNative", None)
        current.update(_goalVersion=item["version"], _goalRound=token)

    if desk_native.is_native(run) and run.get("waitingReason") == "clarification":
        # Restore the authorization fence only. The original question still awaits a human answer.
        with tasks.write_txn(con):
            state = store.snapshot(con, wid)
            guard(con, state)
            if store.find(state["runs"], rid).get("waitingReason") != "clarification":
                raise goal.GoalConflict("研究的澄清请求已变化。")
            admit(con, state)
            store.save(con, wid, state)
        return rid
    action = "approve" if run["status"] == "planned" else "resume"
    if action == "resume" and run.get("_lostOwner"):
        action = "resumeOnOpen"
    await desk.submit(app, wid, client, client, {"action": action, "revision": state["revision"],
                      "requestId": token+"-run","runId": rid,"planVersion": run["planVersion"]},
                      guard=guard, on_commit=admit)
    if not desk_native.is_native(run):
        job = desk.jobs(app).get((wid, rid))
        if job:
            await job
    return rid


def _next(con, root, item, records):
    from misaka.serve import desk_manuscript

    def validate_edition(run, version):
        source, pages = store.permitted(root, item["workspaceId"], run)
        desk_manuscript.checked_sources(run, version, source, pages)

    return goal_research.next_round(con, root, item, records, can_reopen=store.can_reopen,
                                    validate_edition=validate_edition)


async def _check_native_owner(app, con, item, state):
    """A missing local process alone does not establish that a study is abandoned."""
    wid, gid = item["workspaceId"], item["id"]
    current = next((r for r in state["runs"] if r.get("_goalId") == gid
                    and r.get("_goalAuthVersion") == item["authVersion"]), None)
    if (not desk_native.is_native(current) or current["status"] != "running"
            or current.get("waitingReason") == "clarification" or not current.get("nativeRunId")):
        return
    rid = current["id"]
    manager = research._manager(app)
    if rid in manager.jobs:
        return
    native = runs.get(manager.con, rid)
    if not native or native["status"] != "active" or not await recovery.recoverable(manager.con, native):
        return

    # Check both boards again after probing the driver, worker and transcript locks.
    # A fresh lease or new manual decision during this await wins.
    with tasks.write_txn(con):
        live = goal.get_goal(con, gid, root=app.state.root)
        active = goal_rounds.active(con, gid)
        if (not live or live["status"] != "running" or live["version"] != item["version"]
                or not live["authorizationActive"] or (active and active["owner_id"] != _owner(app))):
            return
        fresh = runs.get(manager.con, rid)
        if (not fresh or rid in manager.jobs
                or any(fresh[k] != native[k] for k in ("status", "driver_lock", "updated_at", "root_session"))):
            return
        state = store.snapshot(con, wid)
        target = store.find(state["runs"], rid)
        if target["status"] != "running" or target.get("_goalRound") != current.get("_goalRound"):
            return
        target.update(status="interrupted", phase="原生研究执行者已退出",
                      error="原生研究执行者已退出，请核对后恢复。", _owner=None, _attempt=None,
                      _staleNative={"driverLock": fresh["driver_lock"], "updatedAt": fresh["updated_at"]})
        store.save(con, wid, state)


async def _drive(app, gid):
    root, con, owner = app.state.root, goals._con(app), _owner(app)
    while True:
        item = goal.get_goal(con,gid,root=root)
        if not item or item["status"] != "running" or not item["authorizationActive"]:
            return
        wid = item["workspaceId"]
        native_goal = item["authScope"].get("engine") == "native"
        try:
            if native_goal:
                state = await asyncio.to_thread(store.read, root, wid)
                await _check_native_owner(app, con, item, state)
            token = None
            with tasks.write_txn(con):
                records = _ledger(con,item)
                item = goal.get_goal(con,gid,root=root)
                if not item or item["status"] != "running" or not item["authorizationActive"]:
                    return
                active = goal_rounds.active(con,gid)
                if active:
                    if not native_goal or active["owner_id"] != owner or active["phase"] != "admitted":
                        return
                    current = next((r for r in records if r.get("_goalRound") == active["token"]
                                    and desk_native.is_native(r)), None)
                    # A resume worker can still be taking over a stopped board.
                    starting = current and current["id"] in research._manager(app).jobs
                    if current and (current["status"] == "running" or starting):
                        step = current.get("phase") or "原生研究进行中"
                        if item["nextStep"] != step:
                            con.execute("UPDATE goal_runs SET next_step=? WHERE id=?", (step, gid))
                    else:
                        unknown = any(v["status"] in ("unknown", "reserved") for r in records for v in r["receipts"])
                        goal_rounds.finish(con, active["token"], owner_id=owner, unknown=unknown)
                        # Commit the final receipts even when manuscript validation fails next.
                        continue
                else:
                    action = _next(con,root,item,records)
                    if action is None:
                        return
                    token = goal_rounds.reserve(con, gid, expected_version=item["version"], owner_id=owner,
                                                closeout=action.closeout)
                    if not token:
                        raise ValueError("无法预留目标轮次，请检查剩余额度。")
            if active:
                await asyncio.sleep(_POLL_INTERVAL)
                continue
            keep_round = False
            try:
                await _start(app, con, item, action, token)
                keep_round = native_goal
            finally:
                if not keep_round:
                    with tasks.write_txn(con):
                        rows = _ledger(con,item)
                        unknown = any(v["status"] in ("unknown","reserved") for r in rows for v in r["receipts"])
                        goal_rounds.finish(con,token,owner_id=owner,unknown=unknown)
        except (ValueError, HTTPException, OSError) as exc:
            goal_research.block(con,item,getattr(exc,"detail",None) or str(exc))
            return
        except Exception:
            log.exception("Goal driver failed for %s",gid)
            goal_research.block(con,item,"执行异常，已暂停并保留原记录。")
            return
        finally:
            app.state.emit(wid,"goal",gid)


async def changed(app, item, action):
    gid = item["id"]
    jobs = _jobs(app)
    if action in ("confirm","resume"):
        if gid not in jobs or jobs[gid].done():
            work = jobs[gid] = asyncio.create_task(_drive(app,gid))
            def finished(task):
                if jobs.get(gid) is task:
                    jobs.pop(gid,None)
            work.add_done_callback(finished)
    elif action in ("pause","revoke","stop","edit"):
        job = jobs.get(gid)
        if job:
            # The command already fenced new admissions. Let a native launch
            # finish linking its board before stopping or withdrawing it.
            if item["authScope"].get("engine") != "native":
                job.cancel()
            await asyncio.gather(job,return_exceptions=True)
        wid = item["workspaceId"]
        con = goals._con(app)
        if action == "pause" and item["authScope"].get("engine") == "native":
            await asyncio.to_thread(store.read, app.state.root, wid)
        native_runs = [r for r in store.snapshot(con, wid)["runs"]
                       if r.get("_goalId") == gid and desk_native.is_native(r)]
        if native_runs:
            if action in ("pause", "stop", "edit"):
                for run in native_runs:
                    if action == "pause" and run.get("waitingReason") == "clarification":
                        continue
                    if run["status"] == "running":
                        await desk_native.stop(app, app.state.root, wid, run["id"])
                await asyncio.to_thread(store.read, app.state.root, wid)
            elif action == "revoke":
                for run in native_runs:
                    if run["status"] != "revoked":
                        await desk_native.revoke(app, app.state.root, wid, run["id"])
                # Capture charges posted since the last poll before Desk scrubs the grant.
                await asyncio.to_thread(store.read, app.state.root, wid)
                with store.transaction(app.state.root, wid, board=True) as (db, state):
                    changed_state = False
                    for run in state["runs"]:
                        if run.get("_goalId") == gid and desk_native.is_native(run) and run["status"] != "revoked":
                            from misaka.serve import desk_actions
                            desk_actions.control(app.state.root, wid, run, "revoke")
                            changed_state = True
                    if changed_state:
                        store.save(db, wid, state)
            with tasks.write_txn(con):
                records = _ledger(con, item)
                active = goal_rounds.active(con, gid)
                if active and active["owner_id"] == _owner(app):
                    # Native in-flight receipts can still settle after a pause.
                    # Resume refreshes the ledger and rejects outstanding calls.
                    unknown = any(v["status"] == "unknown" for r in records for v in r["receipts"])
                    goal_rounds.finish(con, active["token"], owner_id=active["owner_id"], unknown=unknown)
        if action == "pause":
            with store.transaction(app.state.root, wid) as (db, state):
                for run in state["runs"]:
                    if (not desk_native.is_native(run) and run.get("_goalId") == gid
                            and run.get("_goalAuthVersion") == item["authVersion"]
                            and run["status"] == "interrupted" and not run.get("_attempt")
                            and not run.get("_lease") and run["used"] < run["limit"]
                            and all(r["status"] in ("completed","unsent") and not r.get("invalid")
                                    for r in run["receipts"])):
                        run.update(status="stopped", _pausedByGoal=True, phase="目标已暂停")
                        store.save(db,wid,state)
                        break


async def recover(app):
    root = app.state.root
    if not (root / "workspaces.db").is_file():
        return
    con = goals._con(app)
    for item in goal.list_goals(con,root=root)["goals"]:
        gid = item["id"]
        active = goal_rounds.active(con,gid)
        if active:
            try:
                pid,born,_ = active["owner_id"].split(":",2)
                if store.alive([int(pid),float(born)]):
                    continue
            except (TypeError,ValueError):
                goal_research.block(con,item,"无法确认原执行者。")
                continue
            store.read(root,item["workspaceId"])
            with tasks.write_txn(con):
                records = _ledger(con,item)
                unknown = any(r["status"] in ("unknown","reserved") for run in records for r in run["receipts"])
                goal_rounds.finish(con,active["token"],owner_id=active["owner_id"],unknown=unknown)
                if unknown or active["phase"]=="unknown":
                    goal_research.block(con,item,"uncertain_in_flight")
                    continue
        if item["status"] == "running":
            await changed(app,item,"resume")


async def stop_all(app):
    con = goals._con(app)
    for gid in list(_jobs(app)):
        item = goal.get_goal(con,gid,root=app.state.root)
        if item and item["status"]=="running":
            await changed(app,goal.stop_goal(con,gid,root=app.state.root),"stop")


async def close(app):
    pending = dict(_jobs(app))
    for task in pending.values():
        task.cancel()
    if pending:
        await asyncio.gather(*pending.values(),return_exceptions=True)
    for gid in pending:
        item = goal.get_goal(goals._con(app), gid, root=app.state.root)
        if not item or item["status"] != "running" or item["ownerInstanceId"] != _owner(app):
            continue
        wid = item["workspaceId"]
        with store.transaction(app.state.root, wid, board=True) as (db, state):
            run = next((r for r in state["runs"] if r.get("_goalId") == gid), None)
            if (run and run["status"] == "interrupted" and run.get("_goalAuthVersion") == item["authVersion"]
                    and not run.get("_attempt") and not run.get("_lease")
                    and store.can_reopen({**run, "_lostOwner":True}, "goal:" + gid)):
                run["_lostOwner"] = True
                store.save(db,wid,state)
