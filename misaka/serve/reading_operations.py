"""Versioned grants, approval and durable per-call receipts for one scoped reading graph."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import closing
from types import SimpleNamespace

from starlette.exceptions import HTTPException

from misaka.core import graph
from misaka.core.platform import tasks
from misaka.core.research import desk_scope

from . import desk, desk_model, desk_runner, preferences, research_store, sources
from . import desk_store as store


def _schema(db):
    graph.init(db)
    db.execute("""CREATE TABLE IF NOT EXISTS desktop_readings (
        workspace TEXT, id TEXT, data TEXT NOT NULL, PRIMARY KEY(workspace,id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS desktop_reading_approvals (
        workspace TEXT, request TEXT, client TEXT, token TEXT, digest TEXT, expires INTEGER,
        PRIMARY KEY(workspace,request,client))""")


def _save(db, wid, data):
    db.execute(
        "INSERT OR REPLACE INTO desktop_readings VALUES (?,?,?)",
        (wid, data["id"], json.dumps(data, ensure_ascii=False)),
    )


def _load(db, wid, rid):
    row = db.execute(
        "SELECT data FROM desktop_readings WHERE workspace=? AND id=?", (wid, rid)
    ).fetchone()
    if not row:
        raise HTTPException(404, "本项目没有这份领读。")
    data = json.loads(row[0])
    if data["busy"] and not store.alive(data["_owner"]):
        _finish(data, "interrupted")
        _save(db, wid, data)
    return data


def _finish(data, status, detail=""):
    op = data["operations"][0]
    for call in op["receipts"]:
        if call["status"] == "reserved":
            call["status"] = "unknown"
    op.update(status=status, detail=detail)
    data.update(busy=False, _owner=None)


def _ids(data):
    return [m["sourceId"] for m in data["materials"]]


def _permissions(data, state):
    revisions = state.get("readingRevocations", {})
    return [revisions.get(sid, 0) for sid in _ids(data)]


def _blocked(data, state):
    return bool(set(_ids(data)).intersection(state.get("localOnly", ())))


def _public(db, state, data):
    bounded = sources.reader().bounded
    public = {k: v for k, v in data.items() if not k.startswith("_")}
    public["materials"] = [
        {k: m[k] for k in ("sourceId", "name", "ranges", "number", "sourceVersion")}
        for m in data["materials"]
    ]
    return {
        **public,
        "blocked": _blocked(data, state),
        **bounded.snapshot(bounded.get(db, data["id"])),
    }


def inspect(root, wid, rid, sid):
    with store.transaction(root, wid, board=True) as (db, state):
        _schema(db)
        if rid:
            return _public(db, state, _load(db, wid, rid))
        if not sid:
            raise HTTPException(400, "请指定材料或阅读编号。")
        rows = db.execute(
            "SELECT data FROM desktop_readings WHERE workspace=? ORDER BY rowid DESC",
            (wid,),
        )
        return {
            "readings": [
                {"id": d["id"], "question": d["question"], "revision": d["revision"]}
                for row in rows
                if sid in _ids(d := json.loads(row[0]))
            ]
        }


def _digest(cmd):
    data = cmd.model_dump()
    if "operation" in data and "focus" not in cmd.operation.model_fields_set:
        data["operation"].pop("focus", None)
    return store.request_digest(data)


def _record(db, wid, cmd):
    db.execute(
        "INSERT INTO desk_receipts VALUES(?,?,?,?)",
        (wid, "native-reading", cmd.requestId, _digest(cmd)),
    )


def _seen(db, wid, cmd):
    return store.check_receipt(db, wid, "native-reading", cmd.requestId, _digest(cmd))


def create(root, wid, cmd):
    reader = sources.reader().bounded
    with store.transaction(root, wid, board=True) as (db, state):
        _schema(db)
        if _seen(db, wid, cmd):
            return _public(db, state, _load(db, wid, cmd.requestId))
        first = cmd.materials[0]
        plan = SimpleNamespace(
            materials=cmd.materials,
            sourceId=first.sourceId,
            ranges=first.ranges,
            first=first.ranges[0].first,
            last=first.ranges[-1].last,
            practice=False,
        )
        grants = store.freeze_materials(root, wid, state, plan)
        records = [
            {
                "doc_id": f"D{g['number']}",
                "title": f"Material {g['number']}",
                "pages": len(g["layers"]),
                "outline": False,
            }
            for g in grants
        ]
        limit = min(
            desk_runner.budget(cmd.limit), preferences.effective(wid).limit or cmd.limit
        )
        # The graph lives only in the service board. A virtual material number never identifies
        # an unrestricted CLI corpus document, even for a corrected or unindexed edition.
        reader.create(
            db,
            cmd.requestId,
            question=cmd.question,
            intent="",
            workspace=wid,
            directory="",
            sources=records,
        )
        data = {
            "id": cmd.requestId,
            "question": cmd.question,
            "limit": limit,
            "used": 0,
            "materials": grants,
            "busy": False,
            "revision": 0,
            "operations": [],
            "_owner": None,
        }
        _record(db, wid, cmd)
        _save(db, wid, data)
        return _public(db, state, data)


def _policy(wid, cmd, data):
    bound = min(
        desk_runner.budget(data["limit"]),
        preferences.effective(wid).limit or data["limit"],
    )
    if data["used"] > bound:
        raise HTTPException(409, "当前调用上限已变更，不能继续。")
    settings = {
        "model": cmd.model,
        "members": [],
        "memberModels": {},
        "generationSettings": {},
        "stages": [],
        "workspaceId": wid,
        "limit": bound,
        "practice": False,
    }
    preferences.enforce_research(wid, settings)
    return settings


def _check_step(reader, graph_run, op):
    if op.method not in reader.ACTIONS:
        raise HTTPException(400, "请选择有效的阅读动作。")
    nodes = {node.id: node for node in graph_run.readings()}
    ids = [op.nodeId, *op.using]
    if len(set(ids)) != len(ids) or set(ids) - nodes.keys():
        raise HTTPException(409, "节点已变动或重复，请重新选择。")
    if op.lenses:
        if (
            len(set(op.lenses)) != len(op.lenses)
            or op.method in ("compare", "reread")
            or op.using
        ):
            raise HTTPException(400, "请选择不同的视角，每个视角独立研读。")
    elif op.using:
        if op.method not in ("compare", "reread") or not all(
            nodes[i].attrs["actions"] for i in ids
        ):
            raise HTTPException(409, "请从已有阅读记录的节点中选择对照或重读对象。")
    elif op.method == "reread":
        raise HTTPException(400, "重读需要带入新节点的理解。")
    elif op.method == "compare" and len(graph_run.sources()) < 2:
        raise HTTPException(400, "对照需要两份材料或两条已完成的分支。")


def _preview(db, state, wid, cmd, data, scope, config):
    reader = sources.reader().bounded
    if data["busy"] or cmd.revision != data["revision"]:
        raise HTTPException(409, "领读正在进行或已有新结果，请刷新阅读图。")
    store.require_shareable(state, _ids(data))
    _check_step(reader, reader.get(db, data["id"]), cmd.operation)
    calls = len(cmd.operation.lenses) or 1
    if data["used"] + calls > scope["limit"]:
        raise HTTPException(409, "剩余次数不足以完成本次阅读。可缩减分支或新建领读。")
    op = cmd.operation
    parents = [] if op.lenses else [op.nodeId, *op.using]
    prior = [
        n.id
        for n in reader.get(db, data["id"]).readings()
        if n.id in parents and n.attrs["actions"]
    ]
    info = {
        "model": cmd.model,
        "config": config,
        "calls": calls,
        "prior": prior,
        "remaining": scope["limit"] - data["used"],
        "operation": op.model_dump(),
        "revision": cmd.revision,
        "readingId": cmd.readingId,
        "permissions": _permissions(data, state),
    }
    digest = store.request_digest([info, data["materials"]])
    return info, digest


async def prepare(app, wid, cmd, client):
    root = app.state.root
    with store.transaction(root, wid, board=True) as (db, state):
        _schema(db)
        data = _load(db, wid, cmd.readingId)
        if cmd.action == "execute" and _seen(db, wid, cmd):
            return _public(db, state, data)
        store.require_shareable(state, _ids(data))
        scope = _policy(wid, cmd, data)
    config = await desk_runner.validate_plan(scope)
    if not config:
        raise HTTPException(409, "无法确认接收者与模型能力。请重新连接模型。")
    config = config["总管"]
    _, pages = await asyncio.to_thread(store.permitted, root, wid, data)
    originals = {
        desk_scope.address(k): text for k, text in pages.items() if text.strip()
    }
    if len(originals) != len(pages):
        raise HTTPException(409, "所选页缺少可读文字。请先校订，或调整范围。")
    if sum(len(text) for text in originals.values()) > min(
        500_000, 4 * config["contextWindow"]
    ):
        raise HTTPException(409, "这些原文超出阅读窗口，请缩小页段。")
    with store.transaction(root, wid, board=True) as (db, state):
        data = _load(db, wid, cmd.readingId)
        if cmd.action == "execute" and _seen(db, wid, cmd):
            return _public(db, state, data)
        scope = _policy(wid, cmd, data)
        info, digest = _preview(db, state, wid, cmd, data, scope, config)
        now = int(time.time())
        key = (wid, cmd.requestId, client)
        if cmd.action == "preview":
            token = store.token()
            db.execute("DELETE FROM desktop_reading_approvals WHERE expires<?", (now,))
            db.execute(
                "INSERT OR REPLACE INTO desktop_reading_approvals VALUES(?,?,?,?,?,?)",
                (*key, token, digest, now + 600),
            )
            return {**info, "approval": token}
        if not db.execute(
            """SELECT 1 FROM desktop_reading_approvals
             WHERE workspace=? AND request=? AND client=? AND token=? AND digest=? AND expires>=?""",
            (*key, cmd.approval, digest, now),
        ).fetchone():
            raise HTTPException(409, "授权已过期或内容有变化，请重新预览。")
        db.execute(
            "DELETE FROM desktop_reading_approvals WHERE workspace=? AND request=? AND client=?",
            key,
        )
        _record(db, wid, cmd)
        data["revision"] += 1
        data.update(busy=True, _owner=store.worker_identity())
        data["operations"].insert(
            0,
            {
                "requestId": cmd.requestId,
                "status": "running",
                "model": cmd.model,
                "method": cmd.operation.method,
                "calls": info["calls"],
                "receipts": [],
                "prior": info["prior"],
                "at": sources.reader().bounded.now(),
            },
        )
        _save(db, wid, data)
        result = _public(db, state, data)
    key = (wid, "reading:" + data["id"])
    jobs = desk.jobs(app)
    task = asyncio.create_task(_execute(app, wid, cmd, info, originals))
    jobs[key] = task

    def finished(done):
        if jobs.get(key) is done:
            jobs.pop(key, None)
        with store.transaction(root, wid, board=True) as (db, _):
            saved = _load(db, wid, cmd.readingId)
            if saved["busy"] and saved["operations"][0]["requestId"] == cmd.requestId:
                _finish(saved, "stopped" if done.cancelled() else "interrupted")
                _save(db, wid, saved)
        app.state.emit(wid, "reading", cmd.readingId)

    task.add_done_callback(finished)
    return result


def stop(app, wid, cmd):
    with store.transaction(app.state.root, wid, board=True) as (db, state):
        _schema(db)
        data = _load(db, wid, cmd.readingId)
        if _seen(db, wid, cmd):
            return _public(db, state, data)
        task = desk.jobs(app).get((wid, "reading:" + cmd.readingId))
        if (
            not data["busy"]
            or data["operations"][0]["requestId"] != cmd.target
            or task is None
        ):
            raise HTTPException(409, "只有当前仍在执行的动作可以停止。")
        _record(db, wid, cmd)
        task.cancel()
        return _public(db, state, data)


async def _execute(app, wid, cmd, info, originals):
    """One leased CLI graph operation, with a separate reservation per independent reader."""
    root = app.state.root
    reader = sources.reader().bounded
    with closing(research_store.connect(root / "workspaces.db")) as db:
        run = reader.get(db, cmd.readingId)

        def current():
            data = _load(db, wid, cmd.readingId)
            if (
                not data["busy"]
                or data["operations"][0]["requestId"] != cmd.requestId
                or data["revision"] != cmd.revision + 1
            ):
                raise HTTPException(409, "阅读已停止。")
            return data

        def check():
            data = current()
            state = store.snapshot(db, wid)
            if _permissions(data, state) != info["permissions"]:
                raise HTTPException(409, "材料授权已变更，请重新核对。")
            store.require_shareable(state, _ids(data))
            _policy(wid, cmd, data)
            store.permitted(root, wid, data)
            return data

        def settle(node, status, tokens=None, usage=None):
            with tasks.write_txn(db):
                data = current()
                row = next(
                    r for r in data["operations"][0]["receipts"] if r["node"] == node
                )
                row.update(status=status, tokens=tokens, usage=usage)
                if status == "unsent":
                    data["used"] -= 1
                _save(db, wid, data)

        async def ask(node, prompt):
            with tasks.write_txn(db):
                data = check()
                calls = data["operations"][0]["receipts"]
                if (
                    len(calls) >= info["calls"]
                    or data["used"] >= _policy(wid, cmd, data)["limit"]
                ):
                    raise HTTPException(409, "剩余阅读次数不足。")
                calls.append({"node": node, "status": "reserved"})
                data["used"] += 1
                _save(db, wid, data)
            try:
                answer = await desk_model.ask(cmd.model, prompt, check, info["config"])
            except desk_model.Unsent:
                settle(node, "unsent")
                raise
            except desk_model.Incomplete as exc:
                settle(node, "incomplete", exc.tokens)
                raise
            except BaseException:
                settle(node, "unknown")
                raise
            text, tokens, truncated, _, usage = answer
            settle(node, "incomplete" if truncated else "confirmed", tokens, usage)
            if truncated:
                raise HTTPException(409, "研读回复不完整，请调整输出上限。")
            return text

        def commit(graph_run, token, op, payload, apply):
            with tasks.write_txn(db):
                data = check()
                graph_run.commit(token, op, payload, apply)
                partial = op == "fork" and len(payload["targets"]) < info["calls"]
                _finish(data, "partial" if partial else "completed")
                _save(db, wid, data)

        try:
            adapter = reader.ScopedReader(cmd.model, originals, ask, commit)
            await adapter.perform(run, cmd.operation)
        except (asyncio.CancelledError, Exception) as exc:
            # A fork may have committed the successful branches before reporting another
            # reader's failure. Never discard these branches, or resend a missing one.
            with tasks.write_txn(db):
                data = _load(db, wid, cmd.readingId)
                if data["busy"] and data["operations"][0]["requestId"] == cmd.requestId:
                    detail = "动作没有写入新节点。请核对权限、用量回执与模型设置。"
                    if isinstance(exc, HTTPException):
                        detail = exc.detail
                    elif isinstance(exc, desk_model.Unsent):
                        detail = "请求未发出，请检查模型窗口和输出设置。"
                    _finish(
                        data,
                        "stopped"
                        if isinstance(exc, asyncio.CancelledError)
                        else "interrupted",
                        detail,
                    )
                    _save(db, wid, data)
            if isinstance(exc, asyncio.CancelledError):
                raise
