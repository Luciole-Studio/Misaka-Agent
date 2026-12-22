"""Synthetic, isolated data for the real-service LCM browser acceptance test."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from misaka.ai.runtime_observation import observation_sink
from misaka.config import home
from misaka.config import sessions as session_config
from misaka.core.runtime_trace import Scope, SessionTrace
from misaka.core.session_manager import SessionManager
from misaka.extensions.misaka_lcm.host import context_engine as ce
from misaka.extensions.misaka_lcm.host import storage
from misaka.serve import sessions, worker, workspaces

PRIVATE_MARKER = "LCM_PRIVATE_SYNTHETIC_7F31"
USAGE = {
    "input": 4,
    "output": 5,
    "cacheRead": 6,
    "cacheWrite": 2,
    "totalTokens": 17,
    "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0.001},
}


def seed_lcm() -> dict:
    configured = Path(os.environ["MISAKA_HOME"]).resolve()
    root = home.path("desktop")
    assert root.resolve().is_relative_to(configured), "LCM fixture must stay inside MISAKA_HOME"
    os.environ["LCM_FRESH_TAIL_COUNT"] = "3"

    project = workspaces._create(root, "LCM 验收项目", None)
    wid = project["id"]
    cwd = workspaces.workspace_path(root, wid)
    api = sessions.Sessions(root, lambda *_args: None, workspaces.workspace_path, workspaces.context_for)
    snapshot = api.create(wid, "LCM 合成会话")
    sid = snapshot["id"]
    _row, path, _cwd = api._lookup(sid)
    native = SessionManager.openWritable(str(path))
    try:
        native.appendCustomEntry("lcm-project", {"workspace": str(cwd)})
        for index in range(10):
            native.appendMessage({
                "role": "user",
                "content": f"{PRIVATE_MARKER}-message-{index}",
                "timestamp": 1789460410000 + index,
            })
        native.appendMessage({
            "role": "assistant",
            "content": [{"type": "text", "text": "合成答案 [1:2]"}],
            "api": "anthropic-messages",
            "provider": "fixture",
            "model": "fixture-model",
            "requestId": "main",
            "stopReason": "stop",
            "timestamp": 1789460420000,
            "usage": USAGE,
        })
        native.appendCustomEntry(worker.USAGE, {
            "requests": [{"purpose": "chat", "estimatedInput": 12}],
            "trace": {"requests": 2},
        })
        native.rewrite_file()
    finally:
        native.closeWriter()
    api.ledger.advance(sid, stamp=worker.stamp(path))

    native = SessionManager.open(str(path))
    ctx = storage.context(SimpleNamespace(
        cwd=str(cwd), sessionManager=native, model=None, modelRegistry=None,
    ), cwd, "misaka")
    try:
        ce.sync(ctx)
        engine = ce.engine(ctx)
        database = Path(engine._store.db_path)
    finally:
        ce.close(ctx)
        ce.release_project(ctx)

    legacy = SessionManager.create(str(cwd), str(Path(session_config.sessions_root()) / "last-order"))
    legacy.appendCustomEntry("lcm-project", {"workspace": str(cwd)})
    frame = "[Recent Summary (d0, node 1)]\nlegacy summary\n[Expand for details: original]"
    legacy.appendCompaction(
        "legacy summary", None, 10,
        details={"lcm": {"nodes": [{"frame": frame}]}},
        contextMessages=[{"role": "user", "content": frame, "timestamp": 1789460410000}],
    )
    legacy.rewrite_file()

    trace = SessionTrace(sid, scope=Scope(sid, True))
    with observation_sink(trace.observe):
        trace.observe("model_started", {"request_id": "main", "purpose": "main"})
        trace.observe("request_payload", {"request_id": "main", "counts": {"estimated_input": 12}})
        trace.observe("http_attempt", {"request_id": "main", "attempt": 1, "status_code": 200})
        trace.observe("provider_usage", {
            "request_id": "main", "purpose": "main", "status": "reported",
            "normalized": {"input": 4, "output": 5, "cache_read": 6, "cache_write": 2,
                           "total": 17, "reasoning": 3},
            "estimated_cost_usd": 0.001,
        })
        trace.observe("model_finished", {"request_id": "main", "status": "stop"})
        trace.observe("context_sdk_params", {"request_id": "main", "status": "append", "counts": {}})
        trace.observe("context_retrieval", {
            "request_id": "main", "counts": {"hits": 2, "misses": 1, "errors": 0},
        })
        trace.observe("context_citations", {
            "request_id": "main", "counts": {"citations": 4, "lcm_citations": 1, "page_citations": 3},
        })
        trace.observe("context_lcm_result", {"request_id": "main", "counts": {"source_tokens": 20}})
        trace.observe("model_started", {"request_id": "aux", "purpose": "auxiliary", "auxiliary": True})
        trace.observe("request_payload", {"request_id": "aux", "counts": {"estimated_input": 2}})
        trace.observe("http_attempt", {"request_id": "aux", "attempt": 1, "status_code": 200})
        trace.observe("provider_usage", {
            "request_id": "aux", "purpose": "auxiliary", "status": "reported",
            "normalized": {"input": 2, "output": 1, "cache_read": 0, "cache_write": 0, "total": 3},
            "estimated_cost_usd": None,
        })
        trace.observe("context_sdk_params", {"request_id": "aux", "status": "append", "counts": {}})
        trace.observe("model_finished", {"request_id": "aux", "status": "stop", "auxiliary": True})

    ce.close_all()
    return {
        "home": str(home.home()),
        "root": str(root),
        "workspaceId": wid,
        "sessionId": sid,
        "databasePath": str(database),
        "sessionFile": str(path),
        "legacyFile": str(Path(legacy.getSessionFile())),
        "privateMarker": PRIVATE_MARKER,
    }
