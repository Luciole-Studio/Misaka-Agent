"""Authenticated local reading, research and revision operations."""
from __future__ import annotations

import asyncio
import base64

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.serve import desk_actions as actions
from misaka.serve import desk_board, desk_native, market, preferences
from misaka.serve import desk_runner as runner
from misaka.serve import desk_store as store
from misaka.serve.desk_commands import (
    Control,
    DecideExtension,
    Decline,
    Export,
    Inquiry,
    Note,
    Plan,
    Privacy,
    ProposeExtension,
    Revision,
    Sample,
    parse,
)

BASE = "/api/v1/workspaces/{id}/desk"


def _write(root, wid, client, data, digest, entry=None, guard=None, on_commit=None):
    with store.transaction(root, wid, board=isinstance(data, (Control, Privacy))) as (db, state):
        if guard is not None:
            guard(db, state)
        if store.check_receipt(db, wid, client, data.requestId, digest):
            return state, None, []
        if isinstance(data, Control) and data.action == "stop":
            active = store.find(state["runs"], data.runId)
            if not active.get("_startedAt", state["revision"]) <= data.revision <= state["revision"]:
                raise HTTPException(409, "研究已由新的执行接手，请核对后再停止。")
        elif not isinstance(data, Control) or data.action != "revoke":
            store.require_version(state, data.revision)
        job = None
        native_actions = []
        if isinstance(data, (Inquiry, Decline)) and store.find(state["runs"], data.runId).get("_goalId"):
            raise HTTPException(409, "请在持续目标中调整研究要求和补证授权。")
        prior_revoked = {r["id"] for r in state["runs"] if r["status"] == "revoked"}
        if isinstance(data, Sample):
            store.sample(db, state, root, wid)
        elif isinstance(data, Privacy):
            actions.privacy(root, wid, state, data)
        elif isinstance(data, Note):
            actions.save_note(root, wid, state, data)
        elif isinstance(data, Plan):
            actions.plan_run(root, wid, state, data, db=db)
        elif isinstance(data, (ProposeExtension,DecideExtension)):
            from misaka.serve.desk_extensions import amend
            amend(db,root,wid,state,data)
        elif isinstance(data, Decline):
            run = store.find(state["runs"], data.runId)
            if desk_native.is_native(run):
                raise HTTPException(409, "原生研究不支持调整补证权限。")
            if run["status"] not in ("running", "stopped", "interrupted") or run["practice"]:
                raise HTTPException(409, "当前无法调整补证权限。")
            if any(s.get("readPages") for s in run["stages"]):
                raise HTTPException(409, "定向补证已派出，请核对当前进度。")
            run["allowSupplement"] = False
        elif isinstance(data, Inquiry):
            actions.inquire(state, data)
        elif isinstance(data, Revision):
            actions.revision(root, wid, state, store.find(state["runs"], data.runId), data)
        elif isinstance(data, Control):
            run = store.find(state["runs"], data.runId)
            if run.get("_goalId") and data.action in ("approve", "resume", "resumeOnOpen") and (
                    not guard or client != "goal:" + run["_goalId"]):
                raise HTTPException(409, "请通过所属目标控制此研究。")
            if data.planVersion is not None and data.planVersion != run.get("planVersion"):
                raise HTTPException(409, "计划版次已变化，请重新核对。")
            if data.action == "revoke":
                actions.revoke_chain(root, wid, state, run["id"])
            else:
                if data.action == "resumeOnOpen":
                    if desk_native.is_native(run) or not store.can_reopen(run, entry):
                        raise HTTPException(409, "请核对执行者、剩余额度与在途请求，再决定是否继续。")
                    desk_board.check_recovery(db, root, wid, run)
                actions.control(root, wid, run, data.action)
                if data.action in ("approve", "resume", "resumeOnOpen"):
                    store.validate_origins(state, run)
                    store.validate_reading_origins(db, wid, state, run)
                    preferences.enforce_research(wid, run)
                    if not desk_native.is_native(run):
                        market.validate(root, wid, run)
                    if data.action == "approve":
                        run.update(_approvedEntry=entry, _approvedVersion=run.get("planVersion"))
                    run.pop("_lostOwner", None)
                    run["_startedAt"] = state["revision"] + 1
                    if run.get("driver") == "scoped":
                        desk_board.activate(db, root, wid, run)
            if desk_native.is_native(run):
                if data.action in ("approve", "resume", "stop"):
                    native_actions.append((data.action, run["id"], data.requestId))
            else:
                job = (data.runId, run["_attempt"])
        if isinstance(data, (Control, Privacy)):
            for candidate in state["runs"]:
                if (candidate.get("_goalId") and candidate["status"] == "revoked"
                        and candidate["id"] not in prior_revoked):
                    from misaka.core import goal
                    item = goal.get_goal(db, candidate["_goalId"], root=root)
                    if (item and item["workspaceId"] == wid and item["authorizationActive"]
                            and candidate["_goalAuthVersion"] == item["authVersion"]):
                        goal.revoke_authorization(db, item["id"], root=root, reason="材料授权已撤销")
                if desk_native.is_native(candidate):
                    if candidate["status"] == "revoked" and candidate["id"] not in prior_revoked:
                        native_actions.append(("revoke", candidate["id"], data.requestId))
                    continue
                if not candidate.get("nativeRunId"):
                    continue
                if candidate.get("_lease") and candidate["status"] != "running":
                    desk_board.stop(db, candidate)
                if candidate["status"] == "revoked" and not candidate.get("_withdrawn"):
                    desk_board.withdraw(db, root, candidate)
                if candidate["status"] == "limited" and candidate.get("partial"):
                    desk_board.partial(db, candidate)
        db.execute("INSERT INTO desk_receipts VALUES(?,?,?,?)", (wid, client, data.requestId, digest))
        if on_commit is not None:
            on_commit(db, state)
        store.save(db, wid, state)
        return state, job, native_actions


def jobs(app):
    if not hasattr(app.state, "desk_jobs"):
        app.state.desk_jobs = {}
    return app.state.desk_jobs


def _check_recovery(root, wid, state, run):
    store.validate_origins(state, run)
    preferences.enforce_research(wid, run)
    market.validate(root, wid, run)
    with store.workspaces.catalog(root) as db:
        desk_board.check_recovery(db, root, wid, run)
    store.permitted(root, wid, run)


async def dispatch(request):
    app = request.app
    root = app.state.root
    wid, client = request.path_params["id"], request.state.client_id
    # The installed app has one trusted desktop per profile. Browser pairing
    # identities expire, and a later pairing must not take over implicitly.
    entry = "desktop" if request.state.is_desktop else "browser/" + client
    if request.method == "GET":
        state = await asyncio.to_thread(store.read, root, wid)
        safe = store.public(state, entry)
        for run, item in zip(state["runs"], safe["runs"], strict=True):
            if item["canResumeOnOpen"]:
                try:
                    await asyncio.to_thread(_check_recovery, root, wid, state, run)
                    await runner.validate_plan(run)
                except (HTTPException, OSError, RuntimeError, ValueError):
                    item["canResumeOnOpen"] = False
        return JSONResponse(safe)
    state = await submit(app, wid, client, entry, await request.json())
    store.filter_previews(app.state.root, wid, state)
    return JSONResponse(store.public(state))


async def submit(app, wid, client, entry, body, *, guard=None, on_commit=None):
    """Use the same native command, receipt, runner and lease for every approved client."""
    root = app.state.root
    data = parse.validate_python(body)
    digest = store.request_digest(body)
    # Authorizing a plan may need local model discovery. Never hold a write
    # transaction over that await, and compare the revision again before commit.
    if isinstance(data, Plan) or data.action in ("approve", "resume", "resumeOnOpen"):
        with store.transaction(root, wid) as (db, state):
            if guard is not None:
                guard(db, state)
            if store.check_receipt(db, wid, client, data.requestId, digest):
                return state
            store.require_version(state, data.revision)
        if isinstance(data, Plan):
            run = await asyncio.to_thread(actions.plan_run, root, wid, state, data)
        else:
            run = store.find(state["runs"], data.runId)
        if desk_native.is_native(run):
            verified = await desk_native.verify_models(wid, run)
            if isinstance(data, Plan):
                data._verifiedModels = verified
        else:
            resolved = await runner.validate_plan(run)
            if isinstance(data, Plan) and resolved:
                data._resolved = resolved
                data._by_stage = run.get("generationByStage", {})
    state, job, native_actions = await asyncio.to_thread(
        _write, root, wid, client, data, digest, entry, guard, on_commit
    )
    if data.action == "revoke" or (isinstance(data, Privacy) and data.localOnly):
        for run in state["runs"]:
            task = jobs(app).get((wid, run["id"]))
            if task and run["status"] == "revoked":
                task.cancel()
    for action_kind, rid, req_id in native_actions:
        if action_kind == "approve":
            run_snapshot = store.find(state["runs"], rid)
            state = await desk_native.approve_and_launch(app, root, wid, run_snapshot, req_id)
        elif action_kind == "resume":
            run_snapshot = store.find(state["runs"], rid)
            await desk_native.resume(app, root, wid, run_snapshot, req_id)
        elif action_kind == "stop":
            await desk_native.stop(app, root, wid, rid)
        elif action_kind == "revoke":
            await desk_native.revoke(app, root, wid, rid)
    if job:
        rid, attempt = job
        key = (wid, rid)
        active = jobs(app)
        if attempt:
            task = asyncio.create_task(runner.execute(root, wid, rid, attempt))
            active[key] = task

            def finished(done):
                if active.get(key) is done:
                    active.pop(key, None)

            task.add_done_callback(finished)
        elif key in active:
            active[key].cancel()
    if isinstance(data, Sample):
        app.state.emit(wid, "materials", state["sampleId"])
    return state


def _source_pack(doc, snapshot, run, edition):
    import hashlib
    import io
    import json
    import zipfile

    def encode(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2).encode()

    files = {"manuscript.docx": doc, "manuscript.md": snapshot["body"].encode(),
             "sources.json": encode({"runId": run["id"], "planVersion": run.get("planVersion"),
                                     "digest": edition.get("deliveryDigest"), "edition": snapshot})}
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, data in {**files, "hashes.json": encode(hashes)}.items():
            archive.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(stream) as saved:
        if json.loads(saved.read("hashes.json")) != hashes or any(saved.read(k) != v for k,v in files.items()):
            raise ValueError("来源包回读不符")
    return stream.getvalue()


def _export(root, wid, data):
    from misaka.core.research.desk_evidence import manuscript
    from misaka.serve.desk_manuscript import checked_sources
    from misaka.serve.wordcopy import render_docx, verify_docx

    state = store.read(root, wid)
    store.require_version(state, data.revision)
    run = store.find(state["runs"], data.runId)
    if run["status"] not in ("done", "limited"):
        raise HTTPException(409, "无法导出未交付或已撤权的稿件。")
    source, pages = store.permitted(root, wid, run)
    version = actions.version_of(run, data.version)
    if not manuscript(version["body"]):
        raise HTTPException(409, "所选版本没有可导出的正文。")
    pending = list(version["pending"])
    if not version.get("paragraphs"):
        pending.append("旧稿未保存分段核对记录，请重新核对引文。")
    snapshot = {"title": run["question"], "body": version["body"], "pending": pending,
                "sources": checked_sources(run, version, source, pages), "issues": version.get("issues", []),
                "review": version.get("review", ""), "adopted": run["adopted"] == data.version, "version": data.version}
    try:
        content = render_docx(**snapshot)
        verify_docx(content, **snapshot)
        if data.sourcePack:
            content = _source_pack(content, snapshot, run, version)
    except (OSError, ValueError) as error:
        raise HTTPException(409, "Word 副本未通过写入与回读核对，所选版本未改变。") from error
    store.require_version(store.read(root, wid), data.revision)
    extension = "zip" if data.sourcePack else "docx"
    return {"filename": f"Misaka-{data.runId[:8]}-v{data.version}-{store.token()[:6]}.{extension}",
            "content": base64.b64encode(content).decode("ascii")}


def _candidates(root, wid, query):
    from misaka.core.research import desk_evidence, desk_scope
    from misaka.serve.desk_manuscript import checked_sources

    try:
        rid, pid = query["runId"], query["paragraphId"]
        version, source_no, page_no, offset = (int(query[k]) for k in ("version", "sourceNumber", "page", "offset"))
    except (KeyError, ValueError):
        raise HTTPException(400, "请指定版本、段落、材料、页码与起点。") from None
    if min(version, source_no, page_no) < 1 or offset < 0:
        raise HTTPException(400, "页码或起点无效。")
    state = store.read(root, wid)
    run = store.find(state["runs"], rid)
    if run["status"] not in ("done", "limited"):
        raise HTTPException(409, "本稿件不可查阅。")
    edition = actions.version_of(run, version)
    source, pages = store.permitted(root, wid, run)
    refs = checked_sources(run, edition, source, pages)
    if not any(r.get("paragraphId") == pid and r.get("index", 1) == source_no and r["page"] == page_no
               for r in refs):
        raise HTTPException(404, "找不到本段的原文引用。")
    part = store.find(edition["paragraphs"], pid)
    key = desk_scope.key(run, source_no, page_no)
    claim = "".join(c["text"] for c in part.get("claims", []) if key in c["pages"])
    result = desk_evidence.candidate_page(pages[key], claim or part["text"], offset)
    store.require_version(store.read(root, wid), state["revision"])
    return result


async def candidates(request):
    return JSONResponse(await asyncio.to_thread(
        _candidates, request.app.state.root, request.path_params["id"], request.query_params))


async def export(request):
    data = Export.model_validate(await request.json())
    return JSONResponse(await asyncio.to_thread(_export, request.app.state.root, request.path_params["id"], data))


def active_count(app):
    return len(jobs(app))


async def stop_all(app):
    pending = list(jobs(app).values())
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


async def close(app):
    await stop_all(app)


routes = [
    Route(BASE, dispatch, methods=["GET", "POST"]),
    Route(BASE + "/candidates", candidates, methods=["GET"]),
    Route(BASE + "/export", export, methods=["POST"]),
]
