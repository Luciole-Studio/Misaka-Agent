import json
import sqlite3
from types import SimpleNamespace

from misaka.extensions.misaka_lcm.host import request_pages
from misaka.extensions.misaka_lcm.vendor.tools import lcm_expand


def test_pages_are_recoverable_and_bound_to_the_exact_session_result():
    raw = "evidence " * 5000
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE messages(store_id INTEGER, session_id TEXT, tool_call_id TEXT, role TEXT, content TEXT, pinned INTEGER DEFAULT 0)")
    db.executemany("INSERT INTO messages VALUES(?,?,?,?,?,0)", [(5,"other","abc","tool",raw), (6,"session","abc","tool",raw)])
    class Store:
        _conn = db
        def get(self, key):
            row = self._conn.execute("SELECT * FROM messages WHERE store_id=?", (key,)).fetchone()
            return dict(zip(("store_id","session_id","tool_call_id","role","content"),row))
    engine = SimpleNamespace(_store=Store(), current_session_id="session", _config=SimpleNamespace(fresh_tail_count=2))
    result = {"role":"toolResult", "toolCallId":"abc", "toolName":"read", "content":[{"type":"text","text":raw}]}
    messages = [result, {"role":"user","content":"new"}, {"role":"assistant","content":[]}]
    assert not request_pages.collect(engine, messages, [])
    tools = [{"name":"lcm_expand"}]
    assert not request_pages.collect(engine, messages[:2], tools)
    pages = request_pages.collect(engine, messages, tools)
    view = request_pages.project(messages, pages)
    assert "lcm_expand(store_id=6" in str(view[0]) and len(str(view[0])) < 500
    assert messages[0] == result and raw in str(messages[0])
    assert view[1:] == messages[1:]
    opened = json.loads(lcm_expand({"store_id":6, "max_tokens":20000}, engine=engine))
    assert opened["content"] == raw
    changed = [{**result, "content":[{"type":"text","text":"alternate"}]}, *messages[1:]]
    assert request_pages.project(changed, pages) == changed
    for field, value in [("toolName","lcm_expand"), ("isError",True), ("content", [{"type":"image"}])]:
        assert not request_pages.collect(engine, [{**result,field:value}, *messages[1:]], tools)
    db.execute("DELETE FROM messages WHERE session_id='session'")
    assert not request_pages.collect(engine, messages, tools)
    db.close()


def test_cooldown_yields_to_capacity_and_expires():
    marker = {"type":"compaction", "details":{"lcm":{"nodes":[{}]}}}
    branch = [marker, {"type":"message","message":{"role":"assistant"}}]
    assert request_pages.cooling(branch, 5200, 10000)
    assert not request_pages.cooling(branch, 9500, 10000)
    assert not request_pages.cooling(branch[1:], 5200, 10000)
    assert not request_pages.cooling([marker]+branch[1:]*8, 5200, 10000)


def test_preflight_pages_large_result_and_reopens_it_with_real_engine(tmp_path, monkeypatch):
    import re

    from misaka.core.session_manager import SessionManager
    from misaka.extensions.misaka_lcm.host import context_engine as ce
    from tests.test_lcm_closed_tool_batches import assistant_calls, batch_model, receipt

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MISAKA_OFFLINE", "1")
    monkeypatch.setenv("LCM_FRESH_TAIL_COUNT", "4")
    monkeypatch.setenv("LCM_CONTEXT_THRESHOLD", "0.10")
    manager = SessionManager.create(str(tmp_path), str(tmp_path / "sessions"))
    manager.appendMessage({"role":"user", "content":"Look up text", "timestamp":10})
    manager.appendMessage(assistant_calls(["A"]))
    text = "humanities " * 6000
    manager.appendMessage({**receipt("A"), "content":[{"type":"text", "text":text}]})
    for i in range(8):
        manager.appendMessage({"role":"user", "content":"follow-up", "timestamp":100+i})
    manager.rewrite_file()
    ctx = SimpleNamespace(sessionManager=manager, model=batch_model(), cwd=str(tmp_path))
    try:
        ce.sync(ctx)
        engine = ce.engine(ctx)
        event = {"preflight":True, "reason":"threshold", "allowCompression":True,
                 "tools":[{"name":"lcm_expand", "description":"expand", "parameters":{"type":"object"}}]}
        views = []
        prepared = ce.prepare(event,ctx,request_views=views)
        messages = manager.buildSessionProjection().messages
        assert views and prepared is None, (engine.threshold_tokens, engine._config.fresh_tail_count,
                list(engine._store._conn.execute("SELECT role,tool_call_id,length(content), pinned FROM messages"))[:4])
        view = views[0](messages)
        key = int(re.search(r"lcm_expand\(store_id=(\d+)", str(view[2])).group(1))
        opened = json.loads(lcm_expand({"store_id":key, "max_tokens":30000}, engine=engine))
        assert json.loads(opened["content"])[0]["text"] == text
        assert text in str(manager.buildSessionProjection().messages[2])
        assert len(str(view[2])) < 650
        assert views[0](messages) == view
    finally:
        ce.close_all()
