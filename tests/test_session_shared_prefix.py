"""Physical sharing, isolation and portable exports of research node history."""
from pathlib import Path

import pytest
from test_research_fork_receipts import _reply

from misaka.core.research import planner, usage
from misaka.core.session_manager import SessionManager


def branches(tmp_path):
    research = tmp_path / "research"
    run = "r_abcd012345"
    parent = SessionManager.create(str(tmp_path), str(research / (run + "--root-lo")))
    parent.appendMessage({"role":"user", "content":"材料一\u2028" * 17000, "timestamp":1})
    parent.appendMessage(_reply("original"))
    source = parent.getSessionFile()
    paths = [Path(planner.fork_session(source, str(research / (run+"--node-"+str(i))))[0]) for i in range(3)]
    return parent, paths


def test_large_forks_share_one_immutable_prefix_and_can_export(tmp_path):
    from misaka.core.session_history import export_jsonl
    parent, forks = branches(tmp_path)
    source = Path(parent.getSessionFile())
    from misaka.cli.chat import read_session_snapshot
    _, display = read_session_snapshot(forks[0])
    assert "材料一" in str(display)
    assert max(f.stat().st_size for f in forks) < source.stat().st_size // 8
    blobs = list(tmp_path.rglob("*.prefix"))
    assert blobs and sum(f.stat().st_size for f in blobs) < source.stat().st_size * 1.1
    original = [f.read_bytes() for f in blobs]
    manager = SessionManager.openWritable(str(forks[0]))
    try:
        manager.appendMessage(_reply("new"))
    finally:
        manager.closeWriter()
    assert original == [f.read_bytes() for f in blobs]
    assert usage.session_usage([str(source), *map(str, forks)])["tokens"] == 200
    assert SessionManager.open(str(forks[1])).getEntries() == parent.getEntries()
    destination = tmp_path / "portable.jsonl"
    export_jsonl(forks[0], destination)
    assert b"shared_prefix" not in destination.read_bytes()
    assert SessionManager.open(str(destination)).getEntries() == manager.getEntries()
    with pytest.raises(FileExistsError):
        export_jsonl(forks[0], destination)
    copied = tmp_path / "research" / "r_7777777777--node-1" / "copy.jsonl"
    copied.parent.mkdir()
    copied.write_bytes(forks[0].read_bytes())
    with pytest.raises((OSError,ValueError)):
        SessionManager.open(str(copied))
    blobs[0].write_bytes(b'{}\n')
    with pytest.raises((OSError,ValueError)):
        SessionManager.open(str(forks[0]))
    assert SessionManager.open(str(destination)).getEntries() == manager.getEntries()


def test_untrusted_prefix_cannot_name_a_file(tmp_path):
    _, forks = branches(tmp_path)
    first = forks[0]
    header = first.read_bytes().split(b"\n",1)[0]
    first.write_bytes(header + b'\n{"type":"shared_prefix","chunks":["../other"]}\n')
    with pytest.raises((OSError,ValueError)):
        SessionManager.open(str(first))


async def test_import_materializes_history_before_moving_to_new_project(tmp_path):
    from misaka.core.agent_session_runtime import AgentSessionRuntime
    parent, forks = branches(tmp_path)
    target = tmp_path / "import-session.jsonl"
    imported = await AgentSessionRuntime._importCopy(None, str(forks[0]), str(target), str(tmp_path), None)
    try:
        assert imported.getEntries() == parent.getEntries()
        assert b"shared_prefix" not in target.read_bytes()
    finally:
        imported.closeWriter()
