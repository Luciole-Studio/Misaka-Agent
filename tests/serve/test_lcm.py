"""Desktop LCM contracts: read-only defaults, confirmed changes and honest usage."""
from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator
from starlette.testclient import TestClient

from misaka.core.session_manager import SessionManager
from misaka.extensions.misaka_lcm.host import context_engine as ce
from misaka.extensions.misaka_lcm.host import repair, settings, storage
from misaka.serve.app import ServeConfig, create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    ce.close_all()
    app = create_app(ServeConfig(port=8791, root=tmp_path / "service"))
    with TestClient(app, base_url=app.state.origin, headers={"Origin": app.state.origin}) as http:
        token = http.post("/api/pair", json={"code": app.state.auth.issue_code(desktop=True)}).json()["token"]
        http.headers["Authorization"] = "Bearer " + token
        yield http
    ce.close_all()


def workspace(client, name="LCM 项目"):
    response = client.post("/api/v1/workspaces", json={"name": name})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def command(wid, operation, *, request_id=None, session_id=None, parameters=None, confirmation=None):
    body = {
        "requestId": request_id or uuid4().hex,
        "workspaceId": wid,
        "operation": operation,
        "parameters": parameters or {},
    }
    if session_id:
        body["sessionId"] = session_id
    if confirmation is not None:
        body["confirmation"] = confirmation
    return body


def make_database(client, wid, *, probe=False):
    from misaka.serve import workspaces

    path = workspaces.workspace_path(client.app.state.root, wid)
    ctx = storage.context(SimpleNamespace(cwd=str(path), sessionManager=None, model=None,
                                          modelRegistry=None), path, "misaka")
    engine = ce.engine(ctx)
    database = Path(engine._store.db_path)
    if probe:
        engine._store._conn.execute("CREATE TABLE service_probe(value TEXT)")
        engine._store._conn.execute("INSERT INTO service_probe VALUES('synthetic')")
        engine._store._conn.commit()
    ce.close(ctx)
    ce.release_project(ctx)
    assert database.is_file()
    return path, database


def make_session(client, wid, *, messages=10):
    from misaka.serve import sessions, worker

    created = client.post("/api/v1/sessions", json={"workspaceId": wid, "title": "合成 LCM 会话"})
    assert created.status_code == 200, created.text
    sid = created.json()["id"]
    manager = sessions._manager(client.app)
    _row, path, cwd = manager._lookup(sid)
    native = SessionManager.openWritable(str(path))
    try:
        native.appendCustomEntry("lcm-project", {"workspace": str(cwd)})
        for index in range(messages):
            native.appendMessage({
                "role": "user",
                "content": f"synthetic-lcm-message-{index}",
                "timestamp": 1789460410000 + index,
            })
        native.rewrite_file()
    finally:
        native.closeWriter()
    manager.ledger.advance(sid, stamp=worker.stamp(path))
    native = SessionManager.open(str(path))
    ctx = storage.context(SimpleNamespace(cwd=str(cwd), sessionManager=native, model=None,
                                          modelRegistry=None), cwd, "misaka")
    try:
        ce.sync(ctx)
    finally:
        ce.close(ctx)
        ce.release_project(ctx)
    return sid, path, cwd


def test_operation_catalog_has_typed_permissions(client):
    wid = workspace(client)
    response = client.get("/api/v1/lcm/operations", params={"workspaceId": wid})
    assert response.status_code == 200, response.text
    operations = {item["id"]: item for item in response.json()["operations"]}
    assert {
        "lcm.doctor", "lcm.doctor.repair", "lcm.doctor.source", "lcm.rollups.status",
        "lcm.rollups.rebuild", "lcm.assertions.rebuild", "lcm.preset.show", "lcm.preset.suggest",
        "lcm.embed.warmup", "lcm.embed.backfill", "lcm.recall.get", "lcm.recall.configure",
        "lcm.backup", "lcm.repair", "lcm.rotate",
    } <= operations.keys()
    for item in operations.values():
        Draft202012Validator.check_schema(item["parameters"])
        assert item["permission"] and item["backup"] and item["restore"]
        assert item["requiresConfirmation"] is (item["effect"] == "write")
    assert operations["lcm.doctor"]["modelCalls"] == "none"
    assert operations["lcm.embed.backfill"]["modelCalls"] == "on-execute"


def test_read_only_operations_never_call_a_model_or_create_a_database(client, monkeypatch):
    from misaka.extensions.misaka_lcm.host import llm
    from misaka.extensions.misaka_lcm.vendor import embedding_provider

    def forbidden(*_args, **_kwargs):
        raise AssertionError("read-only LCM operation called a provider")

    monkeypatch.setattr(llm, "_complete", forbidden)
    monkeypatch.setattr(embedding_provider, "resolve_provider", forbidden)
    wid = workspace(client)
    for operation in ("lcm.doctor", "lcm.doctor.repair", "lcm.doctor.source",
                      "lcm.rollups.status", "lcm.preset.suggest", "lcm.recall.get"):
        response = client.post("/api/v1/lcm/preview", json=command(wid, operation))
        assert response.status_code == 200, (operation, response.text)
        plan = response.json()
        assert plan["readOnly"] is True and plan["calls"] == 0
        assert plan["data"]["databaseExists"] is False if operation.startswith("lcm.doctor") else True
    from misaka.extensions.misaka_lcm.host import config_bridge
    ctx = SimpleNamespace(cwd=str(client.app.state.root))
    assert not Path(config_bridge.database_path(ctx)).exists()
    response = client.get("/api/v1/lcm/settings", params={"workspaceId": wid})
    assert response.status_code == 200, response.text
    assert "saved" in response.json() and "effective" in response.json()


def test_read_only_session_operations_never_call_a_model(client, monkeypatch):
    from misaka.extensions.misaka_lcm.host import llm
    from misaka.extensions.misaka_lcm.vendor import embedding_provider

    def forbidden(*_args, **_kwargs):
        raise AssertionError("read-only LCM operation called a provider")

    monkeypatch.setattr(llm, "_complete", forbidden)
    monkeypatch.setattr(embedding_provider, "resolve_provider", forbidden)
    wid = workspace(client)
    sid, _path, _cwd = make_session(client, wid)
    for operation in ("lcm.doctor", "lcm.rollups.status"):
        response = client.post("/api/v1/lcm/preview", json=command(
            wid, operation, session_id=sid,
        ))
        assert response.status_code == 200, (operation, response.text)
        plan = response.json()
        assert plan["readOnly"] is True and plan["calls"] == 0


def test_recall_change_requires_confirmation_and_is_idempotent(client):
    wid = workspace(client)
    body = command(wid, "lcm.recall.configure", parameters={"enabled": False})
    preview = client.post("/api/v1/lcm/preview", json=body)
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["calls"] == 0 and plan["data"]["saved_after"]["proactive_recall_enabled"] is False
    assert not settings.path().exists()
    assert client.post("/api/v1/lcm/execute", json=body).status_code == 409
    assert not settings.path().exists()
    confirmed = body | {"confirmation": plan["confirmation"]}
    first = client.post("/api/v1/lcm/execute", json=confirmed)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "completed" and settings.path().is_file()
    assert client.post("/api/v1/lcm/execute", json=confirmed).json() == first.json()
    assert client.post("/api/v1/lcm/execute", json=body | {
        "parameters": {"enabled": True}, "confirmation": plan["confirmation"]
    }).status_code == 409
    receipt = client.get("/api/v1/lcm/receipts/" + body["requestId"], params={"workspaceId": wid})
    assert receipt.json() == first.json()


def test_backup_preview_execute_duplicate_and_stale_confirmation(client, monkeypatch):
    from misaka.serve import lcm

    wid = workspace(client)
    _path, database = make_database(client, wid)
    calls = []
    original = lcm.backup_database

    def counted(engine):
        calls.append(engine)
        return original(engine)

    monkeypatch.setattr(lcm, "backup_database", counted)
    body = command(wid, "lcm.backup")
    preview = client.post("/api/v1/lcm/preview", json=body).json()
    assert preview["executable"] is True and calls == []
    assert client.post("/api/v1/lcm/execute", json=body).status_code == 409
    confirmed = body | {"confirmation": preview["confirmation"]}
    first = client.post("/api/v1/lcm/execute", json=confirmed)
    assert first.status_code == 200, first.text
    assert len(calls) == 1 and Path(first.json()["backupPath"]).is_file()
    assert client.post("/api/v1/lcm/execute", json=confirmed).json() == first.json()
    assert len(calls) == 1
    assert client.post("/api/v1/lcm/execute", json=command(
        wid, "lcm.backup", request_id=body["requestId"], parameters={"unexpected": True}
    )).status_code == 409

    stale = command(wid, "lcm.backup")
    old = client.post("/api/v1/lcm/preview", json=stale).json()
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE service_stale_probe(value INTEGER)")
    assert client.post("/api/v1/lcm/execute", json=stale | {
        "confirmation": old["confirmation"]
    }).status_code == 409


def test_backup_artifact_restores_a_consistent_snapshot(client, tmp_path):
    wid = workspace(client)
    _path, database = make_database(client, wid, probe=True)
    body = command(wid, "lcm.backup")
    plan = client.post("/api/v1/lcm/preview", json=body).json()
    receipt = client.post("/api/v1/lcm/execute", json=body | {"confirmation": plan["confirmation"]})
    assert receipt.status_code == 200, receipt.text
    backup = Path(receipt.json()["backupPath"])
    restored = tmp_path / "restored.sqlite3"
    shutil.copy2(backup, restored)
    with sqlite3.connect(restored) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute("SELECT value FROM service_probe").fetchone()[0] == "synthetic"
        connection.execute("UPDATE service_probe SET value='after-restore'")
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT value FROM service_probe").fetchone()[0] == "synthetic"


def test_backup_failure_is_rejected_and_leaves_the_database_unchanged(client, monkeypatch):
    from misaka.serve import lcm

    wid = workspace(client)
    _path, database = make_database(client, wid, probe=True)
    before = database.read_bytes()
    monkeypatch.setattr(lcm, "backup_database", lambda _engine: {
        "ok": False, "db_path": database, "error": "synthetic backup failure",
    })
    body = command(wid, "lcm.backup")
    plan = client.post("/api/v1/lcm/preview", json=body).json()
    response = client.post("/api/v1/lcm/execute", json=body | {"confirmation": plan["confirmation"]})
    assert response.status_code == 409, response.text
    receipt = client.get("/api/v1/lcm/receipts/" + body["requestId"], params={"workspaceId": wid})
    assert receipt.status_code == 200, receipt.text
    assert receipt.json()["status"] == "rejected"
    assert receipt.json()["data"]["error"] == "synthetic backup failure"
    assert database.read_bytes() == before


def test_unknown_backup_result_is_durable_and_never_replayed(client, monkeypatch):
    from misaka.serve import lcm

    wid = workspace(client)
    _path, database = make_database(client, wid)
    before = database.read_bytes()
    calls = []

    def interrupted(_engine):
        calls.append(1)
        raise OSError("synthetic interrupted backup")

    monkeypatch.setattr(lcm, "backup_database", interrupted)
    body = command(wid, "lcm.backup")
    plan = client.post("/api/v1/lcm/preview", json=body).json()
    confirmed = body | {"confirmation": plan["confirmation"]}
    first = client.post("/api/v1/lcm/execute", json=confirmed)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "unknown"
    assert client.post("/api/v1/lcm/execute", json=confirmed).json() == first.json()
    receipt = client.get("/api/v1/lcm/receipts/" + body["requestId"], params={"workspaceId": wid})
    assert receipt.json() == first.json()
    assert calls == [1]
    assert database.read_bytes() == before


def test_rotate_receipt_exposes_the_rolling_backup_and_preserves_raw_rows(client, monkeypatch):
    monkeypatch.setenv("LCM_FRESH_TAIL_COUNT", "3")
    wid = workspace(client)
    sid, _path, _cwd = make_session(client, wid)
    body = command(wid, "lcm.rotate", session_id=sid)
    preview = client.post("/api/v1/lcm/preview", json=body)
    assert preview.status_code == 200, preview.text
    assert preview.json()["data"]["fields"]["status"] == "preview", preview.text
    response = client.post("/api/v1/lcm/execute", json=body | {
        "confirmation": preview.json()["confirmation"],
    })
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt["status"] == "completed"
    assert receipt["data"]["fields"]["status"] == "ok"
    assert receipt["backupPath"]
    backup = Path(receipt["backupPath"])
    assert backup.is_file()
    with sqlite3.connect(backup) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert client.get("/api/v1/lcm/receipts/" + body["requestId"], params={"workspaceId": wid}).json() == receipt


def test_rotate_backup_failure_is_rejected_before_frontier_mutation(client, monkeypatch):
    from misaka.serve import lcm

    monkeypatch.setenv("LCM_FRESH_TAIL_COUNT", "3")
    wid = workspace(client)
    sid, _path, cwd = make_session(client, wid)
    database = Path(storage.directory(cwd)) / "lcm.db"
    with sqlite3.connect(database) as connection:
        before = connection.execute(
            "SELECT current_frontier_store_id FROM lcm_lifecycle_state WHERE current_session_id=?",
            (sid,),
        ).fetchone()[0]
    monkeypatch.setattr(lcm.lcm_command, "rotate_backup_database", lambda _engine: {
        "ok": False, "db_path": database, "error": "synthetic rotate backup failure",
    })
    body = command(wid, "lcm.rotate", session_id=sid)
    plan = client.post("/api/v1/lcm/preview", json=body).json()
    response = client.post("/api/v1/lcm/execute", json=body | {"confirmation": plan["confirmation"]})
    assert response.status_code == 409, response.text
    receipt = client.get("/api/v1/lcm/receipts/" + body["requestId"], params={"workspaceId": wid}).json()
    assert receipt["status"] == "rejected"
    assert "synthetic rotate backup failure" in receipt["data"]["error"]
    with sqlite3.connect(database) as connection:
        after = connection.execute(
            "SELECT current_frontier_store_id FROM lcm_lifecycle_state WHERE current_session_id=?",
            (sid,),
        ).fetchone()[0]
    assert after == before
    assert not (database.parent / "backups" / "lcm" / "lcm-rotate-latest.sqlite3").exists()


def test_receipt_lookup_rejects_a_different_workspace(client):
    wid = workspace(client)
    other = workspace(client, "另一个 LCM 项目")
    _path, _database = make_database(client, wid)
    body = command(wid, "lcm.backup")
    plan = client.post("/api/v1/lcm/preview", json=body).json()
    assert client.post("/api/v1/lcm/execute", json=body | {"confirmation": plan["confirmation"]}).status_code == 200
    response = client.get("/api/v1/lcm/receipts/" + body["requestId"], params={"workspaceId": other})
    assert response.status_code == 403, response.text


def test_manager_role_cannot_use_lcm_routes(client):
    wid = workspace(client)
    token = client.app.state.auth.issue_manager()
    response = client.get("/api/v1/lcm/operations", params={"workspaceId": wid}, headers={
        "Authorization": "Bearer " + token,
    })
    assert response.status_code == 403, response.text


def test_execute_revalidates_workspace_permission_after_preview(client, tmp_path):

    wid = workspace(client)
    path, _database = make_database(client, wid)
    body = command(wid, "lcm.backup")
    plan = client.post("/api/v1/lcm/preview", json=body).json()
    moved = tmp_path / "moved-workspace"
    path.rename(moved)
    path.mkdir()
    response = client.post("/api/v1/lcm/execute", json=body | {"confirmation": plan["confirmation"]})
    assert response.status_code == 403


def test_workspace_session_repair_is_previewed_backed_up_and_idempotent(client):
    from misaka.config import sessions

    wid = workspace(client)
    from misaka.serve import workspaces
    path = workspaces.workspace_path(client.app.state.root, wid)
    manager = SessionManager.create(str(path), str(Path(sessions.sessions_root()) / "last-order"))
    manager.appendCustomEntry("lcm-project", {"workspace": str(path.resolve())})
    frame = "[Recent Summary (d0, node 1)]\nlegacy summary\n[Expand for details: original]"
    manager.appendCompaction("legacy summary", None, 10, details={"lcm": {"nodes": [{"frame": frame}]}},
                             contextMessages=[{"role": "user", "content": frame, "timestamp": 1789460410000}])
    manager.rewrite_file()
    source = Path(manager.getSessionFile())
    before = source.read_bytes()
    body = command(wid, "lcm.repair")
    preview = client.post("/api/v1/lcm/preview", json=body)
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["data"]["changed_files"] == 1 and source.read_bytes() == before
    assert client.post("/api/v1/lcm/execute", json=body).status_code == 409
    confirmed = body | {"confirmation": plan["confirmation"]}
    first = client.post("/api/v1/lcm/execute", json=confirmed)
    assert first.status_code == 200, first.text
    assert source.read_bytes() != before
    assert Path(first.json()["backupPath"]).is_dir()
    assert client.post("/api/v1/lcm/execute", json=confirmed).json() == first.json()


def test_repair_plan_skips_malformed_files_and_filters_workspace(tmp_path, monkeypatch):
    from misaka.config import sessions

    monkeypatch.setattr(sessions, "sessions_root", lambda: str(tmp_path / "sessions"))
    root = tmp_path / "sessions"
    root.mkdir()
    (root / "broken.jsonl").write_bytes(b'{"type":"compaction",')
    other = root / "other.jsonl"
    other.write_text(json.dumps({"type": "session", "id": "other", "cwd": str(tmp_path / "other")}) + "\n",
                     encoding="utf-8")
    plan = repair.plan(root=root, workspace=tmp_path / "project")
    assert plan.changed == 0 and plan.invalid == 1


def test_usage_and_trace_api_expose_confirmed_and_unknown_measurements(client, monkeypatch):
    from misaka.ai.runtime_observation import observation_sink
    from misaka.core.runtime_trace import SessionTrace
    from misaka.extensions.misaka_lcm.host import llm
    from misaka.extensions.misaka_lcm.vendor import embedding_provider
    from misaka.serve import sessions, worker

    def forbidden(*_args, **_kwargs):
        raise AssertionError("usage or trace read called a provider")

    monkeypatch.setattr(llm, "_complete", forbidden)
    monkeypatch.setattr(embedding_provider, "resolve_provider", forbidden)

    wid = workspace(client)
    created = client.post("/api/v1/sessions", json={"workspaceId": wid, "title": "用量"})
    assert created.status_code == 200, created.text
    sid = created.json()["id"]
    manager = sessions._manager(client.app)
    _row, path, _cwd = manager._lookup(sid)
    native = SessionManager.openWritable(str(path))
    try:
        native.appendMessage({
            "role": "assistant", "content": [{"type": "text", "text": "答案 [1:2]"}],
            "api": "anthropic-messages", "provider": "fixture", "model": "fixture-model",
            "requestId": "main", "stopReason": "stop", "timestamp": 1789460410000,
            "usage": {"input": 4, "output": 2, "cacheRead": 6, "cacheWrite": 0,
                      "totalTokens": 12, "cost": {"input": 0, "output": 0, "cacheRead": 0,
                                                    "cacheWrite": 0, "total": 0}},
        })
        native.appendCustomEntry(worker.USAGE, {"requests": [{"purpose": "chat", "estimatedInput": 10}],
                                                "trace": {"requests": 1}})
    finally:
        native.closeWriter()
    trace = SessionTrace(sid)
    with observation_sink(trace.observe):
        trace.observe("model_started", {"request_id": "main", "purpose": "main"})
        trace.observe("request_payload", {"request_id": "main", "counts": {"estimated_input": 10}})
        trace.observe("provider_usage", {"request_id": "main", "purpose": "main", "status": "reported",
                                          "normalized": {"input": 4, "output": 2, "cache_read": 6,
                                                         "cache_write": 0, "total": 12}})
        trace.observe("model_finished", {"request_id": "main", "status": "stop", "http_attempts": 1})
    usage = client.get("/api/v1/lcm/usage", params={"workspaceId": wid, "sessionId": sid})
    assert usage.status_code == 200, usage.text
    payload = usage.json()
    assert payload["usage"]["sent_input_tokens"] == 10
    assert payload["usage"]["cache_miss_tokens"] == 4
    assert payload["usage"]["provider_confirmed"]["estimated_cost_usd"] is None
    assert payload["contextUsage"][0]["estimatedInput"] == 10
    assert payload["usageTrace"] == {"requests": 1}
    detail = client.get("/api/v1/lcm/trace", params={"workspaceId": wid, "sessionId": sid})
    assert detail.status_code == 200, detail.text
    assert any(row["event"] == "request_payload" for row in detail.json()["events"])
    assert "答案" not in detail.text


def test_settings_preview_detaches_environment_conflict(client, monkeypatch):
    wid = workspace(client)
    monkeypatch.setenv("LCM_PROACTIVE_RECALL_ENABLED", "true")
    response = client.post("/api/v1/lcm/preview", json=command(
        wid, "lcm.recall.configure", parameters={"enabled": False}
    ))
    assert response.status_code == 409
    assert not settings.path().exists()


def test_recall_settings_preview_preserves_current_values(client, monkeypatch):
    for spec in settings._FIELDS.values():
        monkeypatch.delenv(spec.env_key, raising=False)
    old = {"proactive_recall_enabled": False, "embeddings_enabled": False,
           "embedding_provider": "fastembed", "embedding_model": "old-model"}
    target = settings.path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(old), encoding="utf8")
    body = command(workspace(client), "lcm.recall.configure",
                   parameters={"enabled": True, "provider": "fastembed", "model": "new-model"})
    response = client.post("/api/v1/lcm/preview", json=body)
    assert response.status_code == 200, response.text
    preview = response.json()["data"]
    assert preview["current"] == preview["saved_before"] == old
    assert preview["effective"] == preview["saved_after"] == {
        **old, "proactive_recall_enabled": True, "embeddings_enabled": True, "embedding_model": "new-model"}
    assert settings.read() == old
