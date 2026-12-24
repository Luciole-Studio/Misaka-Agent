"""Single-writer desktop sessions, command receipts and transient stream previews."""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.config import home
from misaka.core import session_catalog, session_control
from misaka.core.platform import processes
from misaka.core.session_manager import SessionManager
from misaka.core.session_write_lock import SessionWriteConflictError, SessionWriteLock
from misaka.serve import worker
from misaka.serve.contracts import Identifier
from misaka.serve.interactions import Inbox
from misaka.serve.receipts import UNCONFIRMED, Ledger, SessionCommand


class NewSession(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    workspaceId: Identifier
    title: str = Field(default="新对话", max_length=160)


def _is_worker_process(proc, record):
    """The native writer must be the spawned interpreter or its Windows venv child."""
    pid = record.get("pid")
    if type(pid) is not int or pid <= 0 or getattr(proc, "returncode", None) is not None:
        return False
    if pid == proc.pid:
        return not record.get("identity") or processes.same_identity(record["identity"], processes.identity(pid))
    if sys.platform != "win32":
        return False
    # The venv redirector keeps the original PID while a separate interpreter owns
    # the session. Validate both executables and the exact parent before probing it.
    import psutil

    try:
        child = psutil.Process(pid)
        launcher = child.parent()
        return (launcher is not None and launcher.pid == proc.pid
                and os.path.samefile(launcher.exe(), sys.executable)
                and os.path.samefile(child.exe(), psutil.Process().exe())
                and processes.same_identity(record.get("identity"), processes.identity(pid)))
    except (OSError, psutil.Error):
        return False


@dataclass
class Turn:
    sid: str
    wid: str
    command: SessionCommand
    guard: SessionWriteLock
    selection: tuple[str, str] | None = None
    task: asyncio.Task | None = None
    owner: dict | None = None
    control: asyncio.Task | None = None
    preview: str = ""
    stream_revision: int = 0
    paused: bool = False
    stopping: bool = False
    abort_id: str | None = None

    def actions(self):
        if self.stopping or self.control or self.command.action == "extract":
            return []
        if self.owner is None:
            return ["abort"]
        if self.paused:
            return ["abort", "resume"]
        return ["abort", "pause", "steer"]


class Sessions:
    """One manager per event loop. Admission never yields between validation and recording.

    A second OS lock covers the gap before the isolated native writer has started.
    A dead service leaves a ledger entry to reconcile, never an input queue.
    """

    def __init__(self, root, emit, workspace_path, context_for, *, local_context_for=None):
        self.root = root.resolve()
        self.files = self.root / "transcripts"
        if self.files.resolve() != self.files:
            raise HTTPException(403, "会话目录不可用。")
        self.files.mkdir(mode=0o700, exist_ok=True)
        self.ledger = Ledger(self.root)
        self.emit = emit
        self.workspace_path = workspace_path
        self.context_for = context_for
        self.local_context_for = local_context_for or context_for
        self.inbox = Inbox(emit)
        self.instance = secrets.token_bytes(32)
        self.pid = os.getpid()
        self.identity = processes.identity(self.pid)
        self.turns: dict[str, Turn] = {}

    def _owner(self, sid):
        return hmac.digest(self.instance, sid.encode(), "sha256").hex()[:32]

    def create(self, workspace_id, title):
        workspace = self.workspace_path(self.root, workspace_id)
        manager = SessionManager.create(str(workspace), str(self.files))
        manager.appendSessionInfo(title.strip() or "新对话")
        manager.rewrite_file()
        path = Path(manager.getSessionFile())
        sid = manager.getSessionId()
        self.ledger.add(sid, workspace_id, manager.getSessionName(), path.name, worker.stamp(path))
        self.emit(workspace_id, "session", sid)
        return self.snapshot(sid)

    def _lookup(self, sid):
        row = self.ledger.row(sid)
        cwd = self.workspace_path(self.root, row["workspaceId"])
        path = self.files / row["filename"]
        if path.parent != self.files:
            raise HTTPException(403, "会话文件位置无效。")
        try:
            worker.check_file(path, sid, cwd)
        except (OSError, ValueError):
            raise HTTPException(409, "会话记录已移动或损坏，无法核对归属。") from None
        return row, path, cwd

    def _reserve(self, sid, path):
        """Read-only if another service, legacy TUI or unverified owner is present."""
        guard = SessionWriteLock.acquire(str(path) + ".desktop")
        try:
            with SessionWriteLock.acquire(str(path)):
                existing = session_catalog.owner_record(str(path), strict=True)
                if existing and existing.get("state") != "saved":
                    observed = processes.observe_liveness(existing.get("pid"), existing.get("identity"))
                    if not observed.exit_kind:
                        raise SessionWriteConflictError(str(path))
                self.ledger.recover(sid)
                stamp = worker.stamp(path)
                if stamp != self.ledger.row(sid)["stamp"]:
                    self.ledger.advance(sid, stamp=stamp)
            return guard
        except BaseException:
            guard.close()
            raise

    def snapshot(self, sid):
        row, path, _ = self._lookup(sid)
        turn = self.turns.get(sid)
        busy = False
        if not turn:
            try:
                self._reserve(sid, path).close()
                row = self.ledger.row(sid)
            except (SessionWriteConflictError, OSError, ValueError):
                busy = True
        error = worker.BUSY if busy else row["error"]
        state = ("paused" if turn and turn.paused else "working" if turn else
                 "error" if error else "idle")
        try:
            history = worker.messages(path)
        except (ValueError, OSError):
            raise HTTPException(409, "暂时无法核对会话记录，请稍后刷新。") from None
        return {**{key: row[key] for key in ("id", "workspaceId", "title", "revision", "updatedAt")},
                "ownerInstanceId": self._owner(sid), "state": state, "messages": history,
                "error": error, "preview": turn.preview if turn else "", "stopping": bool(turn and turn.stopping),
                "streamRevision": turn.stream_revision if turn else 0,
                "allowedActions": turn.actions() if turn else [] if busy else ["input", "extract"]}

    def receipt(self, request_id):
        result = self.ledger.receipt(request_id)
        if result and result["status"] == "accepted" and result["sessionId"] not in self.turns:
            sid = result["sessionId"]
            _, path, _ = self._lookup(sid)
            try:
                self._reserve(sid, path).close()
            except (SessionWriteConflictError, OSError, ValueError):
                return {**result, "status": "unknown", "error": UNCONFIRMED}
            return self.ledger.receipt(request_id)
        return result

    async def submit(self, sid, body):
        command = SessionCommand.model_validate(body)
        digest = command.digest(sid)
        if self.ledger.receipt(command.requestId, digest):
            return self.receipt(command.requestId)
        row, path, cwd = self._lookup(sid)
        turn = self.turns.get(sid)
        guard = None
        refusal = ""
        try:
            if turn is None:
                try:
                    guard = self._reserve(sid, path)
                    row = self.ledger.row(sid)
                except (SessionWriteConflictError, OSError, ValueError):
                    refusal = worker.BUSY
            actions = turn.actions() if turn else ["input", "extract"]
            if (command.ownerInstanceId != self._owner(sid) or command.revision != row["revision"]
                    or command.action not in actions):
                refusal = "会话状态已变化，请核对最新消息后再操作。"
            selection = None
            if not refusal and command.action == "input":
                if command.methods:
                    from .market import chat_instructions
                    chat_instructions(self.root, row["workspaceId"], command.methods, command.text)
                selection = worker.configured_model(row["workspaceId"])
                if not selection[0]:
                    refusal = "项目限制为仅本机阅读，可改用本地检索。"
                elif (command.expectedProvider is not None
                        and (command.expectedProvider, command.expectedModel) != selection):
                    refusal = worker.MODEL_CHANGED
            if self.ledger.record(sid, command, refusal) and not refusal:
                if turn is None:
                    turn = Turn(sid, row["workspaceId"], command, guard, selection)
                    guard = None  # The running turn owns the reservation now.
                    self.turns[sid] = turn
                    turn.task = asyncio.create_task(self._run(turn, row, path, cwd))
                else:
                    turn.control = asyncio.create_task(self._control(turn, command))
                self.emit(row["workspaceId"], "session", sid)
            return self.ledger.receipt(command.requestId, digest)
        finally:
            if guard:
                guard.close()

    def _changed(self, turn):
        self.ledger.advance(turn.sid)
        self.emit(turn.wid, "session", turn.sid)

    async def _run(self, turn, row, path, cwd):
        cmd = turn.command
        status, error = "unknown", UNCONFIRMED
        try:
            projection = self.local_context_for if cmd.action == "extract" else self.context_for
            context = (await asyncio.to_thread(projection, self.root, turn.wid, cmd.sourceIds, cmd.text)
                       if cmd.sourceIds else "")
            if turn.stopping:
                status, error = "rejected", "本次输入已取消。"
            elif cmd.action == "extract":
                await asyncio.to_thread(worker.extract, path, turn.sid, cwd, row["stamp"],
                                        cmd.text, cmd.sourceIds, context)
                status, error = "completed", ""
            else:
                info = self.workspace_path(self.root, turn.wid).stat()
                status, error = await self._model_turn(turn, {
                    "servicePid": self.pid, "serviceIdentity": self.identity, "workspaceId": turn.wid,
                    "expectedProvider": turn.selection[0], "expectedModel": turn.selection[1],
                    "expectedFingerprint": cmd.expectedFingerprint,
                    "expectedSummaryFingerprint": cmd.expectedSummaryFingerprint,
                    "generationSettings": (cmd.generationSettings.model_dump(exclude_unset=True)
                                           if cmd.generationSettings is not None else None),
                    "identity": [info.st_dev, info.st_ino],
                    "methods": cmd.methods,
                    "turnId": cmd.requestId, "text": cmd.text, "context": context, "sourceIds": cmd.sourceIds,
                    "path": str(path), "id": turn.sid, "cwd": str(cwd), "stamp": row["stamp"],
                })
        except HTTPException:
            status, error = "rejected", "请选择当前项目中有效、可读取的资料。"
        except SessionWriteConflictError:
            status, error = "rejected", worker.BUSY
        except Exception:  # noqa: BLE001 - ambiguous delivery, do not replay
            # No exception text from materials, subprocesses or providers crosses the API.
            status, error = "unknown", UNCONFIRMED
        finally:
            self.inbox.cancel(turn.sid)
            try:
                if turn.control:
                    await asyncio.shield(turn.control)
                if turn.abort_id:
                    stopped = status != "unknown"
                    self.ledger.finish(turn.sid, turn.abort_id, "completed" if stopped else "unknown",
                                       "" if stopped else UNCONFIRMED)
                self.ledger.finish(turn.sid, cmd.requestId, status, error,
                                   stamp=worker.stamp(path) if path.is_file() else None)
            finally:
                self.turns.pop(turn.sid, None)
                turn.guard.close()
                self.emit(turn.wid, "session", turn.sid)

    async def _model_turn(self, turn, job):
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "misaka.serve.worker",
            creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0)
                           if os.environ.get("MISAKA_DESKTOP_SERVICE") == "1" else 0),
            env={**os.environ, home.ENV_HOME: str(home.home()), "PYTHONUTF8": "1"},
            cwd=str(Path(__file__).resolve().parents[2]), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=1024 * 1024)

        async def send(data):
            proc.stdin.write((json.dumps(data, ensure_ascii=False) + "\n").encode())
            await proc.stdin.drain()

        try:
            await send(job)
            while line := await proc.stdout.readline():
                packet = json.loads(line)
                event = packet["event"]
                if event == "ready":
                    record = session_catalog.owner_record(job["path"], strict=True)
                    if (record.get("id") != turn.sid or record.get("instance") != packet["instance"]
                            or not _is_worker_process(proc, record)):
                        raise ValueError("Owner mismatch")
                    probe = await session_control.request(record, "probe")
                    if "abort_current" not in probe.get("capabilities", []):
                        raise ValueError("Incompatible session worker")
                    turn.owner = record
                    await send({"proceed": not turn.stopping})
                    self._changed(turn)
                elif event == "ask":
                    answer = ({"action": "cancel"} if turn.stopping else
                              await self.inbox.ask(turn.wid, turn.sid, self._owner(turn.sid),
                                                   packet["kind"], packet["questions"]))
                    await send({**answer, "stopping": turn.stopping})
                elif event == "progress":
                    # Tokens change the view, never the identity of the turn a user
                    # is trying to stop. A separate cursor orders concurrent reads.
                    turn.preview = packet["preview"]
                    turn.stream_revision += 1
                    self.emit(turn.wid, "session", turn.sid)
                elif event == "done":
                    return packet["status"], packet["error"]
            return "unknown", UNCONFIRMED
        finally:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except TimeoutError:
                proc.kill()
                await proc.wait()

    async def _control(self, turn, command):
        status, error = "unknown", UNCONFIRMED
        try:
            aborting = command.action == "abort"
            if aborting:
                turn.stopping = True
                turn.paused = False
                self.inbox.cancel(turn.sid)
                self._changed(turn)
            if turn.owner:
                if command.action == "steer":
                    await session_control.request(
                        turn.owner, "input", turnId=turn.command.requestId, text=command.text
                    )
                else:
                    operation = "abort_current" if aborting else command.action
                    await session_control.request(turn.owner, operation, turnId=turn.command.requestId)
            if aborting:
                # The receipt stays accepted until the running worker has exited,
                # including cancellation while it is still preparing the session.
                turn.abort_id = command.requestId
            elif command.action in {"pause", "resume"}:
                turn.paused = command.action == "pause"
            status, error = "completed", ""
        except (ValueError, OSError, TimeoutError, KeyError):
            turn.stopping = False
        finally:
            turn.control = None
            if turn.abort_id != command.requestId:
                self.ledger.finish(turn.sid, command.requestId, status, error)
            self.emit(turn.wid, "session", turn.sid)

    async def stop_all(self):
        async def stop(turn):
            if turn.control:
                await asyncio.shield(turn.control)
            if self.turns.get(turn.sid) is turn and "abort" in turn.actions():
                row = self.ledger.row(turn.sid)
                await self.submit(turn.sid, {"action": "abort", "requestId": secrets.token_hex(16),
                                              "ownerInstanceId": self._owner(turn.sid), "revision": row["revision"]})
            await asyncio.shield(turn.task)

        await asyncio.gather(*(stop(turn) for turn in list(self.turns.values())))


def _manager(app):
    state = app.state
    if not hasattr(state, "sessions"):
        from misaka.serve.reading import local_context_for
        state.sessions = Sessions(state.root, state.emit, state.workspaces.workspace_path,
                                  state.workspaces.context_for, local_context_for=local_context_for)
    return state.sessions


def active_count(app):
    return len(app.state.sessions.turns) if hasattr(app.state, "sessions") else 0


async def stop_all(app):
    if active_count(app):
        await _manager(app).stop_all()


async def close(app):
    await stop_all(app)


async def _sessions(request):
    manager = _manager(request.app)
    if request.method == "POST":
        data = NewSession.model_validate(await request.json())
        return JSONResponse(manager.create(data.workspaceId, data.title))
    wid = request.query_params.get("workspaceId")
    manager.workspace_path(manager.root, wid)
    return JSONResponse({"sessions": manager.ledger.listing(wid)})


async def _snapshot(request):
    return JSONResponse(_manager(request.app).snapshot(request.path_params["id"]))


async def _submit(request):
    return JSONResponse(await _manager(request.app).submit(request.path_params["id"], await request.json()))


async def _receipt(request):
    result = _manager(request.app).receipt(request.path_params["requestId"])
    if not result:
        for module in request.app.state.modules:
            if hasattr(module, "get_research_receipt"):
                result = await module.get_research_receipt(request)
                break
    if result and result.get("actionReceipt"):
        result = {key: value for key, value in result.items() if key != "actionReceipt"}
    return JSONResponse(result or {"requestId": request.path_params["requestId"], "status": "unknown"})


async def _interactions(request):
    manager = _manager(request.app)
    wid = request.query_params.get("workspaceId")
    manager.workspace_path(manager.root, wid)
    return JSONResponse({"interactions": manager.inbox.pending(wid)})


async def _answer(request):
    _manager(request.app).inbox.answer(request.path_params["id"], await request.json())
    return JSONResponse({"status": "completed"})


routes = [
    Route("/api/v1/sessions", _sessions, methods=["GET", "POST"]),
    Route("/api/v1/sessions/{id}", _snapshot),
    Route("/api/v1/sessions/{id}/commands", _submit, methods=["POST"]),
    Route("/api/v1/receipts/{requestId}", _receipt),
    Route("/api/v1/interactions", _interactions),
    Route("/api/v1/interactions/{id}/answer", _answer, methods=["POST"]),
]
