"""Working copies follow the same material grants as a completed edition."""
import sqlite3
from contextlib import closing, contextmanager

import pytest
from starlette.exceptions import HTTPException

from misaka.serve import desk_native_sync, desk_runner, desk_store


def _deny(*args):
    raise HTTPException(409, "原文已换版")


def _run():
    return {"id": "run", "status": "running", "driver": "scoped", "_attempt": "mine",
            "receipts": [{"status": "reserved", "kind": "final", "by": "总管"}],
            "_sealed": [{"kind": "draft", "by": "总管", "text": "阶段稿，尚待复核 [1:2]。"}],
            "stages": [{"kind": "draft", "by": "总管"}]}


@pytest.mark.parametrize("changed", ["validate_origins", "permitted"])
def test_review_and_live_previews_require_current_grants(monkeypatch, changed):
    run = _run()
    state = {"runs": [run]}
    monkeypatch.setattr(desk_store, "permitted", lambda *_: None)
    monkeypatch.setattr(desk_store, "validate_origins", lambda *_: None)
    desk_store.filter_previews(None, "wid", state)
    assert run["workingText"] == run["_sealed"][0]["text"]
    run["receipts"][0]["partialText"] = "正在写作"
    desk_store.filter_previews(None, "wid", state)
    assert run["workingText"] == "正在写作"

    @contextmanager
    def snapshot(*args):
        yield None, state

    monkeypatch.setattr(desk_store, "transaction", snapshot)
    monkeypatch.setattr(desk_store, changed, _deny)
    desk_runner._save_fragment(None, "wid", "run", "mine", 0, "不可写入的后续正文")
    desk_store.filter_previews(None, "wid", state)
    assert "workingText" not in run and "partialText" not in run["receipts"][0]


@pytest.mark.parametrize("changed", ["validate_origins", "permitted"])
def test_native_preview_cannot_bypass_grant_after_refresh(tmp_path, monkeypatch, changed):
    run = dict(_run(), driver="native", nativeRunId="run")
    state = {"runs": [run]}
    path = tmp_path / "board.db"
    with closing(sqlite3.connect(path)):
        pass
    monkeypatch.setattr(desk_native_sync, "CFG", {"db": str(path)})
    monkeypatch.setattr(desk_native_sync, "_refresh", lambda *_: None)
    monkeypatch.setattr(desk_native_sync.runs, "root", lambda *_: {"id": "node"})
    monkeypatch.setattr(desk_native_sync.drafts, "working_text", lambda *_: "断点正文")
    monkeypatch.setattr(desk_store, "permitted", lambda *_: None)
    monkeypatch.setattr(desk_store, "validate_origins", lambda *_: None)
    desk_native_sync.sync(None, tmp_path, "wid", state)
    assert run["workingText"] == "断点正文"
    monkeypatch.setattr(desk_store, changed, _deny)
    desk_native_sync.sync(None, tmp_path, "wid", state)
    assert "workingText" not in run
