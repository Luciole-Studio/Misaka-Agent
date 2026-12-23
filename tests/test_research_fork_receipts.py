"""A native research branch keeps a portable transcript without billing the seed twice."""

import json
from pathlib import Path

import pytest
from test_research_usage import _call

from misaka.core.research import planner, usage
from misaka.core.runtime_trace import read_trace, trace_scope
from misaka.core.session_manager import SessionManager


def _reply(request):
    message = _call("test", 100, 1.0, 2000)["message"]
    if request:
        message["requestId"] = request
    return message


@pytest.mark.parametrize("request_id", ["original", None])
def test_native_research_fork_counts_only_fresh_work(tmp_path, request_id):
    parent = SessionManager.create(str(tmp_path), str(tmp_path / "root"))
    parent.appendMessage({"role": "user", "content": "private question", "timestamp": 1})
    original = parent.appendMessage(_reply(request_id))
    parent.appendLabelChange(original, "private label")
    source = parent.getSessionFile()
    before = Path(source).read_bytes()
    with trace_scope("r_native_fork", False):
        file, entry = planner.fork_session(source, str(tmp_path / "node"))
    child = SessionManager.openWritable(file)
    assert entry == original
    try:
        child.appendMessage(_reply("new" if request_id else None))
    finally:
        child.closeWriter()
    assert Path(source).read_bytes() == before
    for files in ([source, file], [file, source]):
        spent = usage.session_usage(files)
        assert (spent["calls"], spent["tokens"], spent["cost"]) == (2, 200, 2.0)
    events, gap = read_trace("r_native_fork", kinds={"research_fork"})
    assert not gap
    event, = events
    assert event["session_id"] == child.getSessionId()
    assert event["counts"] == {"inherited_entries": 2, "inherited_messages": 2}
    assert "private" not in json.dumps(event)
    assert tmp_path.name not in json.dumps(event)


def test_restored_research_fork_is_self_contained_without_original_parent(tmp_path):
    parent = SessionManager.create(str(tmp_path), str(tmp_path / "root"))
    parent.appendMessage(_reply("original"))
    file, _ = planner.fork_session(parent.getSessionFile(), str(tmp_path / "node"))
    raw = Path(file).read_bytes()
    header, body = raw.split(b"\n", 1)
    # Simulate an archive imported without its former project or absolute paths.
    restored = tmp_path / "restored.jsonl"
    old = {**json.loads(header), "parentSession": str(tmp_path / "missing" / "root.jsonl")}
    restored.write_bytes(json.dumps(old).encode() + b"\n" + body)
    branch = SessionManager.openWritable(str(restored))
    try:
        assert branch.getEntries() == parent.getEntries()
        branch.appendMessage(_reply("new"))
    finally:
        branch.closeWriter()
    assert len(SessionManager.open(str(restored)).getEntries()) == 2
    assert usage.session_usage([str(restored), parent.getSessionFile()])["tokens"] == 200
    assert not (tmp_path / "missing").exists()
