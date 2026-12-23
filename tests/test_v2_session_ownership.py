"""Session ownership and JSONL boundaries at the public SDK hand-off."""
import json

import pytest

from misaka.core.session_manager import SessionManager, loadEntriesFromFile
from misaka.core.session_write_lock import SessionWriteConflictError


def saved(tmp_path):
    mgr = SessionManager.create(str(tmp_path), str(tmp_path))
    first = mgr.appendMessage({"role": "user", "content": "one", "timestamp": 1})
    second = mgr.appendMessage({"role": "user", "content": "two", "timestamp": 2})
    return next(tmp_path.glob("*.jsonl")), first, second


@pytest.mark.parametrize("root", [False, True])
def test_attach_preserves_explicit_navigation(tmp_path, root):
    path, first, second = saved(tmp_path)
    manager = SessionManager.open(str(path))
    if root:
        manager.resetLeaf()
    else:
        manager.branch(first)
    manager.attachWriter()
    try:
        assert manager.getLeafId() == (None if root else first)
        key = manager.appendCustomEntry("selection", {"test": True})
        assert manager.getEntry(key)["parentId"] == (None if root else first)
        assert manager.getEntry(second)["parentId"] == first
    finally:
        manager.closeWriter()


@pytest.mark.parametrize("change", ["session", "lost_entry"])
def test_attach_rejects_replacement_without_mutating_selected_view(tmp_path, change):
    path, first, _ = saved(tmp_path)
    manager = SessionManager.open(str(path))
    manager.branch(first)
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    if change == "session":
        lines[0]["id"] = "other-session"
    else:
        lines = lines[:1]
    data = "".join(json.dumps(x) + "\n" for x in lines)
    path.write_bytes(data.encode())
    with pytest.raises(SessionWriteConflictError):
        manager.attachWriter()
    assert manager.getLeafId() == first
    assert path.read_bytes() == data.encode()
    other = SessionManager.openWritable(str(path))
    other.closeWriter()


def test_standalone_append_to_unterminated_record(tmp_path):
    path, _, second = saved(tmp_path)
    original = path.read_bytes().rstrip(b"\r\n")
    path.write_bytes(original)
    manager = SessionManager(str(tmp_path), str(tmp_path), str(path))
    stale = SessionManager(str(tmp_path), str(tmp_path), str(path))
    assert path.read_bytes() == original
    manager.appendCustomEntry("verified", {})
    assert loadEntriesFromFile(str(path), strict=True)[-1]["parentId"] == second
    with pytest.raises(SessionWriteConflictError):
        stale.appendCustomEntry("stale", {})


def test_new_path_must_still_be_available_after_acquiring_lock(tmp_path, monkeypatch):
    from misaka.core.session_write_lock import SessionWriteLock

    path, _, second = saved(tmp_path)
    mgr = SessionManager.openWritable(str(path))
    target = tmp_path / "other.jsonl"
    acquire = SessionWriteLock.acquire

    def race(path):
        target.write_bytes(b'{"other":true}\n')
        return acquire(path)

    monkeypatch.setattr(SessionWriteLock, "acquire", race)
    try:
        with pytest.raises(SessionWriteConflictError):
            mgr.setSessionFile(str(target))
        assert mgr.holdsWriter(str(path)) and mgr.getLeafId() == second
        assert target.read_bytes() == b'{"other":true}\n'
    finally:
        mgr.closeWriter()


def test_standalone_read_cannot_adopt_a_later_writer_stamp(tmp_path, monkeypatch):
    from misaka.core import session_manager as storage
    path, _, _ = saved(tmp_path)
    def raced(*args, **kwargs):
        entries = loadEntriesFromFile(*args, **kwargs)
        monkeypatch.setattr(storage, "loadEntriesFromFile", loadEntriesFromFile)
        writer = SessionManager.openWritable(str(path))
        try:
            writer.appendCustomEntry("concurrent", {"saved": True})
        finally:
            writer.closeWriter()
        return entries
    monkeypatch.setattr(storage, "loadEntriesFromFile", raced)
    with pytest.raises(SessionWriteConflictError):
        stale = SessionManager(str(tmp_path), str(tmp_path), str(path))
        stale.rewrite_file()
    assert loadEntriesFromFile(str(path), strict=True)[-1]["customType"] == "concurrent"


def test_stale_preloaded_standalone_entries_cannot_erase_a_new_append(tmp_path):
    path, _, _ = saved(tmp_path)
    entries = loadEntriesFromFile(str(path), strict=True)
    writer = SessionManager.openWritable(str(path))
    try:
        writer.appendCustomEntry("concurrent", {"saved": True})
    finally:
        writer.closeWriter()
    with pytest.raises(SessionWriteConflictError):
        stale = SessionManager(str(tmp_path), str(tmp_path), str(path), preloadedFileEntries=entries)
        stale.rewrite_file()
    assert loadEntriesFromFile(str(path), strict=True)[-1]["customType"] == "concurrent"
