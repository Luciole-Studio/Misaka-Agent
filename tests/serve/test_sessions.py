"""The service owns the command ledger. The native JSONL remains the only transcript."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.exceptions import HTTPException

from misaka.core.session_control import SessionControl
from misaka.core.session_manager import SessionManager
from misaka.core.session_write_lock import SessionWriteLock


@pytest.fixture
def service(tmp_path):
    from misaka.serve.sessions import Sessions

    folder = tmp_path / "project"
    folder.mkdir()
    return Sessions(tmp_path, lambda *_: None, lambda *_: folder,
                    lambda *_: "[1:12] 原文资料")


def command(view, request_id="test-command", **updates):
    return {"requestId": request_id, "revision": view["revision"], "ownerInstanceId": view["ownerInstanceId"],
            "action": "extract", "text": "原文？", "sourceIds": ["src-1"], **updates}


async def finish(service, request_id="test-command"):
    async with asyncio.timeout(10):
        while (result := service.receipt(request_id))["status"] == "accepted":
            await asyncio.sleep(.01)
        return result


async def test_stale_owner_refused(service):
    view = service.create("project", "讨论")
    result = await service.submit(view["id"], command(view, ownerInstanceId="previous"))
    assert result["status"] == "rejected"
    assert service.receipt("test-command") == result
    assert service.snapshot(view["id"])["messages"] == []
    assert (await service.submit(view["id"], command(view, "old", revision=0)))["status"] == "rejected"


async def test_lost_ack_sends_once(service):
    view = service.create("project", "讨论")
    sid = view["id"]
    body = command(view)
    first, second = await asyncio.gather(service.submit(sid, body), service.submit(sid, body))
    assert first["status"] in ("accepted", "completed")
    assert second["status"] in ("accepted", "completed")
    assert (await finish(service))["status"] == "completed"
    # A new window reopens the project, finds the old receipt, then retries the same packet.
    other = type(service)(service.root, lambda *_: None, service.workspace_path, service.context_for)
    assert (await other.submit(sid, body))["status"] == "completed"
    assert (await other.submit(sid, command(view, "old-window")))["status"] == "rejected"
    another = other.snapshot(sid)
    assert [m["text"] for m in another["messages"]] == ["原文？", "[1:12] 原文资料"]
    assert all(m["sourceIds"] == ["src-1"] for m in another["messages"])
    assert another["ownerInstanceId"] != view["ownerInstanceId"]
    with pytest.raises(HTTPException) as exc:
        await other.submit(sid, {**body, "text": "second payload"})
    assert exc.value.status_code == 409
    transcript = next((service.root / "transcripts").glob("*.jsonl"))
    # Explicitly local excerpts and their questions must stay out of future model context.
    assert SessionManager.open(str(transcript)).buildSessionContext().messages == []


async def test_unknown_after_crash_never_replays(service, monkeypatch):
    view = service.create("project", "讨论")
    body = command(view, action="input")
    async def crash_after_write(_turn, job):
        manager = SessionManager.openWritable(job["path"])
        try:
            manager.appendMessage({"role": "user", "content": job["text"], "timestamp": 1})
        finally:
            manager.closeWriter()
        raise ConnectionResetError("PRIVATE PATH")

    model = AsyncMock(side_effect=crash_after_write)
    monkeypatch.setattr(service, "_model_turn", model)
    assert (await service.submit(view["id"], body))["status"] == "accepted"
    result = await finish(service)
    assert result["status"] == "unknown"
    assert "PRIVATE PATH" not in str(service.snapshot(view["id"]))
    assert await service.submit(view["id"], body) == result
    reopened = type(service)(service.root, lambda *_: None, service.workspace_path, service.context_for)
    monkeypatch.setattr(reopened, "_model_turn", model)
    assert await reopened.submit(view["id"], body) == result
    assert [m["text"] for m in reopened.snapshot(view["id"])["messages"]] == ["原文？"]
    model.assert_awaited_once()


async def test_old_tui_writer_stays_read_only(service):
    view = service.create("project", "讨论")
    path = next((service.root / "transcripts").glob("*.jsonl"))
    with SessionWriteLock.acquire(str(path)):
        assert not service.snapshot(view["id"])["allowedActions"]
        receipt = await service.submit(view["id"], command(view))
        assert receipt["status"] == "rejected"
    assert "extract" in service.snapshot(view["id"])["allowedActions"]


async def test_pause_and_cancel_are_distinct_current_turn_operations():
    session = SimpleNamespace(abort=AsyncMock(), sessionId="s")
    catalog = SimpleNamespace(instance="owner", refresh=lambda: None, spec=None)
    control = SessionControl(session, catalog)
    assert "abort_current" not in (await control._execute({"operation": "probe"}))["capabilities"]
    control.current_turn_id = "turn-a"
    assert "abort_current" in (await control._execute({"operation": "probe"}))["capabilities"]
    await control._execute({"operation": "pause", "turnId": "turn-a"})
    assert control.paused
    with pytest.raises(ValueError):
        await control._execute({"operation": "abort_current", "turnId": "turn-b"})
    session.abort.assert_not_awaited()
    await control._execute({"operation": "resume", "turnId": "turn-a"})
    assert not control.paused
    await control._execute({"operation": "abort_current", "turnId": "turn-a"})
    session.abort.assert_awaited_once()


async def test_orphaned_admission_is_unknown_after_restart(service):
    from misaka.serve.receipts import SessionCommand

    view = service.create("project", "讨论")
    body = command(view)
    assert service.ledger.record(view["id"], SessionCommand.model_validate(body))
    other = type(service)(service.root, lambda *_: None, service.workspace_path, service.context_for)
    assert other.receipt(body["requestId"])["status"] == "unknown"
    assert (await other.submit(view["id"], body))["status"] == "unknown"
    assert other.snapshot(view["id"])["messages"] == []


async def test_stale_transcript_change_refused(service):
    view = service.create("project", "讨论")
    path = next(service.files.glob("*.jsonl"))
    manager = SessionManager.openWritable(str(path))
    try:
        manager.appendMessage({"role": "user", "content": "outside change", "timestamp": 1})
    finally:
        manager.closeWriter()
    assert (await service.submit(view["id"], command(view)))["status"] == "rejected"
    updated = service.snapshot(view["id"])
    assert updated["revision"] > view["revision"]
    assert updated["messages"][0]["text"] == "outside change"


async def test_wrong_session_target_refused(service):
    original = service.create("project", "讨论一")
    different = service.create("project", "讨论二")
    receipt = await service.submit(different["id"], command(original))
    assert receipt["status"] == "rejected"
    assert service.snapshot(different["id"])["messages"] == []


def test_http_local_extract_does_not_send_across_projects(tmp_path):
    import time

    from starlette.testclient import TestClient

    from misaka.serve.app import ServeConfig, create_app

    root = tmp_path / "服务 根目录"

    def connect(app):
        client = TestClient(app, base_url=app.state.origin, headers={"Origin": app.state.origin})
        code = app.state.auth.issue_code()
        token = client.post("/api/pair", json={"code": code}).json()["token"]
        client.headers["Authorization"] = "Bearer " + token
        return client

    def wait_for_receipt(client, request_id):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = client.get("/api/v1/receipts/" + request_id).json()
            if result["status"] != "accepted":
                return result
            time.sleep(.02)
        pytest.fail("Receipt did not settle")

    sessions = "/api/v1/sessions"
    workspaces = "/api/v1/workspaces"
    with connect(create_app(ServeConfig(port=8765, root=root))) as client:
        wid, other = [client.post(workspaces, json={"name": name}).json()["id"] for name in ["县志", "家谱"]]
        material = client.post(f"{workspaces}/{wid}/materials", params={"name": "甲.md"},
                               content="甲县有水灾记载。".encode()).json()
        desk_url = f"{workspaces}/{wid}/desk"
        version = client.get(desk_url).json()["revision"]
        assert client.post(desk_url, json={"action":"privacy", "requestId":"local-only", "revision":version,
                                          "sourceId":material["id"], "localOnly":True}).is_success
        view = client.post(sessions, json={"workspaceId": wid, "title": "文献"}).json()
        second = client.post(sessions, json={"workspaceId": other, "title": "资料"}).json()
        send = command(view, text="水灾", sourceIds=[material["id"]])
        path = sessions + "/" + view["id"]
        assert client.post(path + "/commands", json=send).json()["status"] == "accepted"
        assert wait_for_receipt(client, send["requestId"])["status"] == "completed"
        transcript = next((root / "transcripts").glob("*" + view["id"] + "*.jsonl"))
        assert SessionManager.open(str(transcript)).buildSessionContext().messages == []
        fresh = client.get(path).json()
        denied = command(fresh, "blocked-input", action="input", text="水灾", sourceIds=[material["id"]])
        client.post(path + "/commands", json=denied)
        assert wait_for_receipt(client, "blocked-input")["status"] == "rejected"
        other_path = sessions + "/" + second["id"]
        client.post(other_path + "/commands", json=command(second, "alien-source", sourceIds=[material["id"]]))
        assert wait_for_receipt(client, "alien-source")["status"] == "rejected"
        assert client.get(other_path).json()["messages"] == []
        assert client.post(path + "/commands", json={**send, "cwd": "/"}).status_code == 400
    with connect(create_app(ServeConfig(port=8765, root=root))) as client:
        result = client.get(path)
        assert result.is_success and str(root) not in result.text
        assert "[1:1]" in result.json()["messages"][1]["text"]
        assert "甲县" in result.json()["messages"][1]["text"]
        assert client.post(path + "/commands", json=send).json()["status"] == "completed"
        assert len(client.get(path).json()["messages"]) == 2


def test_snapshot_excludes_diagnostics_and_private_model_fields(service):
    view = service.create("project", "讨论")
    path = next(service.files.glob("*.jsonl"))
    manager = SessionManager.openWritable(str(path))
    try:
        manager.appendMessage({"role": "user", "content": "提问", "timestamp": 1})
        manager.appendMessage({"role": "assistant", "content": [
            {"type": "thinking", "thinking": "DO_NOT_SHOW"},
            {"type": "toolCall", "id": "call", "name": "test", "arguments": {"text": "DO_NOT_SHOW"}},
            {"type": "text", "text": "回答"},
        ], "timestamp": 2})
        manager.appendMessage({"role": "toolResult", "content": "DO_NOT_SHOW", "timestamp": 3})
        manager.appendMessage({"role": "assistant", "content": "DO_NOT_SHOW", "timestamp": 4,
                               "stopReason": "error", "errorMessage": "DO_NOT_SHOW"})
    finally:
        manager.closeWriter()
    result = service.snapshot(view["id"])
    assert [m["text"] for m in result["messages"]] == ["提问", "回答"]
    assert "DO_NOT_SHOW" not in str(result)


async def test_replaced_transcript_never_emits_unverified_history(service):
    view = service.create("project", "讨论")
    path = next(service.files.glob("*.jsonl"))
    another = path.with_suffix(".replaced")
    path.rename(another)
    path.symlink_to(another)
    with pytest.raises(HTTPException):
        service.snapshot(view["id"])
    with pytest.raises(HTTPException):
        await service.submit(view["id"], command(view))


async def test_stop_during_start_blocks_model_and_waits_for_exit(service, monkeypatch):
    entered = asyncio.Event()
    closed = asyncio.Event()

    async def starting(turn, _job):
        entered.set()
        while not turn.stopping:
            await asyncio.sleep(.01)
        try:
            await closed.wait()
        finally:
            assert turn.stopping
        return "rejected", "本次输入已取消。"

    monkeypatch.setattr(service, "_model_turn", starting)
    view = service.create("project", "讨论")
    await service.submit(view["id"], command(view, action="input"))
    await entered.wait()
    current = service.snapshot(view["id"])
    await service.submit(view["id"], command(current, "abort", action="abort", text="", sourceIds=[]))
    await asyncio.sleep(.02)
    try:
        assert service.snapshot(view["id"])["stopping"]
        assert service.receipt("abort")["status"] == "accepted"
    finally:
        closed.set()
        await service.stop_all()
    assert service.receipt("abort")["status"] == "completed"
    assert not service.turns


@pytest.mark.parametrize("desktop,flag", [("1", 0x08000000), ("0", 0)])
async def test_worker_window_flags_only_for_desktop(service, monkeypatch, desktop, flag):
    import subprocess

    monkeypatch.setenv("MISAKA_DESKTOP_SERVICE", desktop)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    spawn = AsyncMock(side_effect=OSError())
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(OSError):
        await service._model_turn(None, {})
    assert spawn.await_args.kwargs["creationflags"] == flag


def test_model_expectation_is_paired_and_old_receipts_keep_their_digest():
    import hashlib
    import json

    from pydantic import ValidationError

    from misaka.serve.receipts import SessionCommand

    body = command({"ownerInstanceId": "owner", "revision": 5}, action="input")
    old = json.dumps(["sid", body], sort_keys=True, separators=(",", ":"))
    digest = SessionCommand.model_validate(body).digest("sid")
    assert digest == hashlib.sha256(old.encode()).hexdigest()
    selection = {"expectedProvider": "provider", "expectedModel": "model"}
    for wrong in ({"expectedProvider": "provider"}, {"expectedModel": "model"}, {"action": "extract", **selection}):
        with pytest.raises(ValidationError):
            SessionCommand.model_validate({**body, **wrong})
    assert SessionCommand.model_validate({**body, **selection}).digest("sid") != digest


async def test_stream_previews_do_not_invalidate_pause_or_competing_command_guard(service, monkeypatch):
    import json
    from unittest.mock import Mock

    from misaka.core import session_catalog, session_control

    # Drive the real controller with a deterministic stream of worker events.
    view = service.create("project", "流式回答")
    sid = view["id"]
    pending = asyncio.Queue()
    changes = []
    service.emit = lambda *event: changes.append(event)
    proc = SimpleNamespace(stdout=SimpleNamespace(readline=pending.get), stdin=Mock(drain=AsyncMock()),
                           wait=AsyncMock(return_value=0), pid=567)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    await service.submit(sid, command(view, action="input"))
    task = service.turns[sid].task
    monkeypatch.setattr(session_catalog, "owner_record",
                        lambda *_a, **_kw: {"id": sid, "pid": 567, "instance": "worker"})
    native = AsyncMock(return_value={"capabilities": ["abort_current"]})
    monkeypatch.setattr(session_control, "request", native)

    async def feed(**fields):
        before = len(changes)
        pending.put_nowait(json.dumps(fields).encode())
        async with asyncio.timeout(2):
            while len(changes) == before:
                await asyncio.sleep(.001)
        assert changes[-1] == ("project", "session", sid)
        return service.snapshot(sid)

    try:
        start = await feed(event="ready", instance="worker")
        first = await feed(event="progress", preview="先")
        second = await feed(event="progress", preview="先看")
        assert first["revision"] == second["revision"] == start["revision"]
        assert first["preview"] == "先" and second["preview"] == "先看"
        assert first["streamRevision"] < second["streamRevision"]
        result = await service.submit(sid, command(start, "pause", action="pause", text="", sourceIds=[]))
        assert result["status"] == "accepted"
        await finish(service, "pause")
        assert service.snapshot(sid)["state"] == "paused"
        conflict = await service.submit(sid, command(start, "stale", action="abort", text="", sourceIds=[]))
        assert conflict["status"] == "rejected"
        cleared = await feed(event="progress", preview="")
        assert cleared["preview"] == "" and cleared["streamRevision"] > second["streamRevision"]
    finally:
        pending.put_nowait(b'{"event":"done","status":"completed","error":""}')
        await asyncio.wait_for(task, timeout=3)
