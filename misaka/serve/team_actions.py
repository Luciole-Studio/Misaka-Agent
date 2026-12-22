"""Project cards and member contact sessions with explicit one-turn authorization.

These native cards live on the desktop board, never in the terminal daemon queue.
The only transport is the existing bounded desk adapter. No implicit agent wakeups,
document tools or account-wide contact history are available in this scope.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.core.platform import cards, processes, tasks
from misaka.core.session_manager import SessionManager
from misaka.core.session_write_lock import SessionWriteLock

from . import (
    desk,
    desk_model,
    desk_runner,
    generation,
    preferences,
    sources,
    worker,
    workspaces,
)
from . import desk_store as store
from .contracts import Identifier
from .generation import Settings

AUTHOR = "desk-author"


class Command(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    requestId: Identifier


class Create(Command):
    action: Literal["create"]
    member: Identifier
    title: str = Field(min_length=1, max_length=180, pattern=r"^[^\r\n]+$")
    body: str = Field(default="", max_length=8000)
    needs: list[Identifier] = Field(default_factory=list, max_length=30)
    model: str | None = Field(default=None, min_length=1, max_length=650)
    generationSettings: Settings | None = None


class Review(Command):
    action: Literal["review"]
    taskId: Identifier
    version: int = Field(ge=1)
    feedback: str = Field(default="", max_length=4000)


class Send(Command):
    action: Literal["preview", "execute"]
    member: Identifier
    text: str = Field(default="", max_length=8000)
    taskId: Identifier | None = None
    carry: bool = False
    approval: str = Field(default="", max_length=128)
    model: str | None = Field(default=None, min_length=1, max_length=650)
    generationSettings: Settings | None = None


class Stop(Command):
    action: Literal["stop"]
    target: Identifier


parse = TypeAdapter(
    Annotated[Create | Review | Send | Stop, Field(discriminator="action")]
)


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS desktop_team_cards (
        workspace TEXT, task TEXT PRIMARY KEY, instructions TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS desktop_team_turns (
        workspace TEXT, id TEXT, member TEXT, task TEXT, status TEXT, data TEXT NOT NULL, PRIMARY KEY(workspace,id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS desktop_team_threads (
        workspace TEXT, member TEXT, sid TEXT, file TEXT, PRIMARY KEY(workspace,member))""")
    db.execute("""CREATE TABLE IF NOT EXISTS desktop_team_card_settings (
        workspace TEXT, task TEXT, model TEXT, settings TEXT NOT NULL, PRIMARY KEY(workspace,task))""")


def _directory(root, wid):
    workspaces.workspace_path(root, wid)
    base = sources.checked_child(root / "team")
    folder = sources.checked_child(base / store.request_digest(wid))
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    sources.checked_child(folder / "cards")
    return folder


def _card(db, wid, tid):
    pinned = db.execute(
        "SELECT instructions FROM desktop_team_cards WHERE workspace=? AND task=?",
        (wid, tid),
    ).fetchone()
    if pinned is None:
        raise HTTPException(400, "本项目找不到这张任务卡。")
    row = tasks.get(db, tid)
    if not row:
        raise HTTPException(409, "任务卡已变更，请刷新。")
    # The native card file acquires a run log as work proceeds. It is never
    # an approved input, even when the user asks for revisions of this card.
    return {**dict(row), "body": pinned[0]}


def _save_card_settings(db, wid, cmd, tid):
    if not {"model", "generationSettings"}.intersection(cmd.model_fields_set):
        return
    settings = (
        cmd.generationSettings.model_dump(exclude_unset=True)
        if cmd.generationSettings is not None else {}
    )
    db.execute(
        "INSERT OR REPLACE INTO desktop_team_card_settings VALUES(?,?,?,?)",
        (wid, tid, cmd.model, json.dumps(settings, ensure_ascii=False)),
    )


def _card_settings(db, wid, tid):
    row = db.execute(
        "SELECT model,settings FROM desktop_team_card_settings WHERE workspace=? AND task=?",
        (wid, tid),
    ).fetchone()
    if not row:
        return None
    try:
        settings = Settings.model_validate(json.loads(row[1]))
    except (ValueError, TypeError):
        raise HTTPException(409, "任务卡的模型设置已变化，请重新创建。") from None
    return {"model": row[0], "settings": settings}


def _save(db, wid, item):
    db.execute(
        "UPDATE desktop_team_turns SET status=?, data=? WHERE workspace=? AND id=?",
        (item["status"], json.dumps(item, ensure_ascii=False), wid, item["id"]),
    )


def _recover(db, wid):
    for (data,) in db.execute(
        "SELECT data FROM desktop_team_turns WHERE workspace=? AND status='running'",
        (wid,),
    ):
        item = json.loads(data)
        if not store.alive(item.get("_owner")):
            _settle(db, wid, item, "unknown")


def _snapshot(db, wid):
    turns = []
    for (raw,) in db.execute(
        "SELECT data FROM desktop_team_turns WHERE workspace=? ORDER BY rowid DESC",
        (wid,),
    ):
        turns.append(
            {k: v for k, v in json.loads(raw).items() if not k.startswith("_")}
        )
    result = []
    for (tid,) in db.execute(
        "SELECT task FROM desktop_team_cards WHERE workspace=? ORDER BY rowid DESC",
        (wid,),
    ):
        row = _card(db, wid, tid)
        dep, parents = tasks.dependency_state(db, tid)
        result.append(
            {
                "id": tid,
                "member": row["assignee"],
                "model": row["model"],
                "title": row["title"],
                "body": row["body"],
                "status": row["status"],
                "needs": parents,
                "dependency": dep,
                "feedback": row["review_feedback"],
                "version": sum(
                    1
                    for t in turns
                    if t["taskId"] == tid and t["status"] == "completed"
                ),
            }
        )
    return {
        "tasks": result,
        "turns": turns,
        "busy": any(t["status"] == "running" for t in turns),
    }


async def _recipient(wid, member, *, local=False, model=None, settings=None):
    with preferences.research_scope(wid):
        status = await desk_model.inspect_setup()
    if member not in status.sisters or member == AUTHOR:
        raise HTTPException(409, "该成员不可用，请先添加或重新选择成员。")
    selected = model or status.sisterModels.get(member)
    if local and model is None and settings is None:
        # Card creation historically did not require a configured provider. Keep
        # that path unchanged unless the caller explicitly chooses controls.
        return selected, None
    if not status.configured or not selected or selected not in status.modelCapabilities:
        raise HTTPException(409, "请先连接该成员使用的模型。")
    prefs = preferences.effective(wid)
    cap = status.modelCapabilities[selected]
    if prefs.allowedLocalModel and (selected != prefs.allowedLocalModel or not cap.get("isLocal")):
        raise HTTPException(403, "请核对项目指定的本机模型。")
    if local:
        preferences.enforce_research(
            wid, {"model": selected, "limit": 1, "generationSettings": {}}
        )
    else:
        _permitted(wid, selected)
    config = generation.resolve(
        cap,
        generation.options(prefs, member, settings, {}),
        research=True,
    )
    return selected, config


def _permitted(wid, model):
    preferences.enforce_research(
        wid, {"model": model, "limit": 1, "generationSettings": {}}
    )
    if desk_runner.budget(1) < 1:
        raise HTTPException(409, "调用额度不足。")


def _create(db, root, wid, cmd, model):
    for tid in cmd.needs:
        _card(db, wid, tid)
    folder = _directory(root, wid)
    tid = cards.create(
        db,
        str(folder),
        cmd.title,
        cmd.body,
        cmd.member,
        reviewer=AUTHOR,
        model=model,
        needs=cmd.needs,
    )
    db.execute("INSERT INTO desktop_team_cards VALUES(?,?,?)", (wid, tid, cmd.body))
    _save_card_settings(db, wid, cmd, tid)
    if cmd.needs:
        tasks.promote_task(db, tid)


def _review(db, wid, cmd):
    row = _card(db, wid, cmd.taskId)
    version = db.execute(
        "SELECT count(*) FROM desktop_team_turns WHERE workspace=? AND task=? AND status='completed'",
        (wid, cmd.taskId),
    ).fetchone()[0]
    lock = store.token()
    if (
        version != cmd.version
        or row["status"] != "review"
        or not tasks.claim_review(
            db, cmd.taskId, AUTHOR, lock, generation=row["generation"]
        )
    ):
        raise HTTPException(409, "当前交付已变更，请检查最新版本。")
    if cmd.feedback:
        ok = tasks.request_review_changes(
            db, cmd.taskId, lock, cmd.feedback, generation=row["generation"]
        )
    else:
        ok = tasks.approve_review(db, cmd.taskId, lock, generation=row["generation"])
    if not ok:
        raise HTTPException(409, "审阅状态已变化，请刷新。")


def _message(db, wid, cmd, model, config):
    previous = []
    if db.execute(
        "SELECT 1 FROM desktop_team_turns WHERE workspace=? AND member=? AND status='running'",
        (wid, cmd.member),
    ).fetchone():
        raise HTTPException(409, "该成员正在处理上一条指示。")
    if cmd.taskId:
        row = _card(db, wid, cmd.taskId)
        if (
            cmd.text
            or cmd.carry
            or row["assignee"] != cmd.member
            or row["status"] not in ("ready", "stopped")
            or tasks.dependency_state(db, cmd.taskId)[0] != "ready"
        ):
            raise HTTPException(409, "请先核对指派对象、前置任务与当前状态。")
        text = "\n".join(
            filter(None, [row["title"], row["body"], row["review_feedback"]])
        )
        if row["review_feedback"]:
            prev = db.execute(
                "SELECT data FROM desktop_team_turns WHERE workspace=? AND task=? AND status='completed' ORDER BY rowid DESC LIMIT 1",
                (wid, cmd.taskId),
            ).fetchone()
            if prev:
                entry = json.loads(prev[0])
                previous = [entry["reply"]]
    else:
        if not cmd.text:
            raise HTTPException(400, "请填写给该成员的消息。")
        text = cmd.text
        if cmd.carry:
            for (data,) in db.execute(
                """SELECT data FROM desktop_team_turns WHERE workspace=? AND member=?
                  AND task IS NULL AND status='completed' ORDER BY rowid DESC LIMIT 4""",
                (wid, cmd.member),
            ):
                turn = json.loads(data)
                if (
                    turn["model"] != model
                    or turn["_fingerprint"] != config["fingerprint"]
                ):
                    break
                previous.insert(0, {"question": turn["text"], "answer": turn["reply"]})
    header = f"你是本项目的独立成员 {cmd.member}。本次只依据以下明确交接的文字作答，无法核实的判断请保留限制。"
    prompt = (
        header
        + "\n"
        + json.dumps({"previous": previous, "message": text}, ensure_ascii=False)
    )
    return {
        "member": cmd.member,
        "model": model,
        "config": config,
        "calls": 1,
        "text": text,
        "previous": previous,
        "prompt": prompt,
    }


def _digest(cmd):
    excluded = {
        name for name in ("model", "generationSettings")
        if hasattr(cmd, name) and name not in cmd.model_fields_set
    }
    return store.request_digest(cmd.model_dump(exclude=excluded))


def _approval(app, client, wid, cmd, info, expires):
    if not hasattr(app.state, "team_secret"):
        app.state.team_secret = secrets.token_bytes(32)
    payload = [
        client,
        wid,
        cmd.model_dump(exclude={"action", "approval"}),
        info,
        expires,
    ]
    return (
        str(expires)
        + "."
        + hmac.digest(
            app.state.team_secret, store.request_digest(payload).encode(), "sha256"
        ).hex()
    )


def _reserve(app, db, wid, client, cmd, info):
    try:
        expires = int(cmd.approval.partition(".")[0])
    except ValueError:
        raise HTTPException(409, "请重新预览本次投递。") from None
    if (
        not cmd.approval.isascii()
        or expires < time.time()
        or not hmac.compare_digest(
            cmd.approval, _approval(app, client, wid, cmd, info, expires)
        )
    ):
        raise HTTPException(409, "本次消息、目标或上下文已改变，请重新预览。")
    item = {
        "id": cmd.requestId,
        "member": cmd.member,
        "model": info["model"],
        "taskId": cmd.taskId,
        "text": info["text"],
        "status": "running",
        "_owner": store.worker_identity(),
        "_lock": store.token(),
        "_fingerprint": info["config"]["fingerprint"],
        "started": int(time.time()),
        "tokens": None,
    }
    if cmd.taskId:
        row = _card(db, wid, cmd.taskId)
        if row["status"] == "stopped":
            tasks.reopen_task(
                db,
                cmd.taskId,
                target_status="ready",
                expected_generation=row["generation"],
            )
        item["_generation"] = tasks.get(db, cmd.taskId)["generation"]
        if not tasks.claim(
            db,
            cmd.taskId,
            item["_lock"],
            generation=item["_generation"],
            pid=os.getpid(),
            worker_identity=processes.identity(os.getpid()),
        ):
            raise HTTPException(409, "任务执行权已变化。")
    db.execute(
        "INSERT INTO desktop_team_turns VALUES(?,?,?,?,?,?)",
        (
            wid,
            item["id"],
            item["member"],
            item["taskId"],
            item["status"],
            json.dumps(item),
        ),
    )
    return item


def _thread(db, root, wid, item):
    """The contact session is per member and project. Never open ambient CLI bot chats."""
    folder = _directory(root, wid)
    workspace = workspaces.workspace_path(root, wid)
    sessions = sources.checked_child(folder / "sessions")
    sessions.mkdir(exist_ok=True, mode=0o700)
    row = db.execute(
        "SELECT sid,file FROM desktop_team_threads WHERE workspace=? AND member=?",
        (wid, item["member"]),
    ).fetchone()
    if not row:
        thread = SessionManager.create(str(workspace), str(sessions))
        thread.appendSessionInfo(item["member"])
        thread.rewrite_file()
        path = Path(thread.getSessionFile())
        sid = thread.getSessionId()
        db.execute(
            "INSERT INTO desktop_team_threads VALUES(?,?,?,?)",
            (wid, item["member"], sid, path.name),
        )
    else:
        sid, name = row
        path = sessions / name
        if path.parent != sessions:
            raise HTTPException(409, "会话位置已变化。")
    with SessionWriteLock.acquire(str(path)) as lock:
        worker.check_file(path, sid, workspace)
        thread = SessionManager.openWritable(str(path), writer_lock=lock)
        thread.appendCustomEntry(
            "desktop.member",
            {k: item[k] for k in ("id", "member", "text", "reply", "model", "tokens")},
        )
        thread.rewrite_file()
    return sid


def _settle(db, wid, item, status):
    if item["taskId"]:
        tid = item["taskId"]
        lock = {"generation": item["_generation"], "claim_lock": item["_lock"]}
        if status == "completed":
            if not tasks.submit_task(db, tid, **lock):
                raise HTTPException(409, "该任务不再由此次请求执行。")
        else:
            tasks.mark_stopped(db, tid, **lock)
    item["status"] = status
    _save(db, wid, item)


async def _run(app, wid, item, info):
    root = app.state.root

    def check():
        _permitted(wid, item["model"])
        with store.transaction(root, wid, board=True) as (db, _):
            if not db.execute(
                "SELECT 1 FROM desktop_team_turns WHERE workspace=? AND id=? AND status='running'",
                (wid, item["id"]),
            ).fetchone():
                raise HTTPException(409, "本次消息已停止。")
            if item["taskId"]:
                row = _card(db, wid, item["taskId"])
                if row["status"] != "running" or row["claim_lock"] != item["_lock"]:
                    raise HTTPException(409, "任务执行权已变化。")

    try:
        result = await desk_model.ask(
            item["model"], info["prompt"], check, info["config"]
        )
        text, tokens, cut, _, usage = result
        item.update(tokens=tokens, usage=usage)
        if cut:
            raise desk_model.Incomplete(tokens, "Incomplete")
        check()
        with store.transaction(root, wid, board=True) as (db, _):
            item["reply"] = text
            if not item["taskId"]:
                item["sessionId"] = _thread(db, root, wid, item)
            _settle(db, wid, item, "completed")
    except (asyncio.CancelledError, Exception) as exc:
        item.pop("reply", None)
        if isinstance(exc, desk_model.Incomplete):
            item["tokens"] = exc.tokens
        status = (
            "unsent"
            if isinstance(exc, desk_model.Unsent)
            else "incomplete"
            if isinstance(exc, desk_model.Incomplete)
            else "unknown"
        )
        with store.transaction(root, wid, board=True) as (db, _):
            _settle(db, wid, item, status)
        if isinstance(exc, asyncio.CancelledError):
            raise


def _launch(app, wid, item, info):
    jobs = desk.jobs(app)
    key = (wid, "team:" + item["id"])
    task = jobs[key] = asyncio.create_task(_run(app, wid, item, info))

    def finish(done):
        jobs.pop(key, None)
        with store.transaction(app.state.root, wid, board=True) as (db, _):
            if db.execute(
                "SELECT 1 FROM desktop_team_turns WHERE workspace=? AND id=? AND status='running'",
                (wid, item["id"]),
            ).fetchone():
                _settle(db, wid, item, "unknown")
        app.state.emit(wid, "team", item["id"])

    task.add_done_callback(finish)


async def dispatch(request):
    app = request.app
    wid, root, client = (
        request.path_params["id"],
        app.state.root,
        request.state.client_id,
    )
    cmd = (
        parse.validate_python(await request.json())
        if request.method == "POST"
        else None
    )
    digest = _digest(cmd) if cmd else ""
    bound = None
    with store.transaction(root, wid, board=True) as (db, _):
        _schema(db)
        _recover(db, wid)
        if not cmd or store.check_receipt(db, wid, "team", cmd.requestId, digest):
            return JSONResponse(_snapshot(db, wid))
        if isinstance(cmd, Send) and cmd.taskId:
            _card(db, wid, cmd.taskId)
            bound = _card_settings(db, wid, cmd.taskId)
    if isinstance(cmd, (Create, Send)):
        selected = cmd.model
        if selected is None and bound:
            selected = bound["model"]
        if "generationSettings" in cmd.model_fields_set:
            settings = cmd.generationSettings
        else:
            settings = bound["settings"] if bound else None
        model, config = await _recipient(
            wid, cmd.member, local=isinstance(cmd, Create),
            model=selected, settings=settings,
        )
    job = None
    with store.transaction(root, wid, board=True) as (db, _):
        _recover(db, wid)
        if store.check_receipt(db, wid, "team", cmd.requestId, digest):
            return JSONResponse(_snapshot(db, wid))
        if isinstance(cmd, Create):
            _create(db, root, wid, cmd, model)
        elif isinstance(cmd, Review):
            _review(db, wid, cmd)
        elif isinstance(cmd, Stop):
            task = desk.jobs(app).get((wid, "team:" + cmd.target))
            if not task:
                raise HTTPException(409, "任务已结束或由其他进程执行。")
            task.cancel()
        elif isinstance(cmd, Send):
            info = _message(db, wid, cmd, model, config)
            if cmd.action == "preview":
                return JSONResponse(
                    {
                        **info,
                        "approval": _approval(
                            app, client, wid, cmd, info, int(time.time()) + 600
                        ),
                    }
                )
            item = _reserve(app, db, wid, client, cmd, info)
            job = (item, info)
        db.execute(
            "INSERT INTO desk_receipts VALUES(?,?,?,?)",
            (wid, "team", cmd.requestId, digest),
        )
        result = _snapshot(db, wid)
    if job:
        _launch(app, wid, *job)
    app.state.emit(wid, "team", cmd.requestId)
    return JSONResponse(result)


routes = [Route("/api/v1/workspaces/{id}/team", dispatch, methods=["GET", "POST"])]
