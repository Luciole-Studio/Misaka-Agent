"""Pane selection for a conversation in the Sessions sidebar."""
import hashlib
import json
import os
from itertools import permutations

import pytest

from misaka.core import session_catalog
from misaka.core.platform import processes
from misaka.ui.panel import panel
from misaka.utils import local_socket


def session_row(path, kind="node"):
    return {"kind": "item", "session_kind": kind, "id": "session-A", "path": str(path),
            "action": ("sess-open", str(path)), "state": "saved", "role": "last-order",
            "node_id": "node-A", "workspace": str(path.parent), "cwd": str(path.parent)}


def pane(row, name, *flags, alive=True):
    return {"id": name, "argv": ["misaka", "chat", *flags, "--session", row["path"]],
            "alive": alive}


def test_sidebar_chooses_the_writer_then_an_attached_viewer_in_any_order(tmp_path):
    row = session_row(tmp_path / "plan.jsonl")
    row.update(state="idle", control="live-endpoint")
    history = pane(row, "history", "--read-only")
    attach = pane(row, "attached", "--attach")
    writer = {**pane(row, "writer"), "reported": {"state": "working", "session": row["path"]}}
    for group, expected in (((history, attach), attach), ((history, attach, writer), writer)):
        for listing in permutations(group):
            marked, = panel.mark_open_sessions([row], listing, focused=expected["id"])
            assert marked["pane"] == expected["id"]
            assert marked["active"]
            assert marked["state"] == ("working" if expected is writer else "idle")


def test_matching_a_card_writer_never_reuses_another_nodes_viewer(tmp_path):
    row = session_row(tmp_path / "a.jsonl", "card")
    other = session_row(tmp_path / "b.jsonl", "node")
    other["id"] = "session-B"
    row["live_key"] = ("card", "card-A")
    history = pane(row, "history", "--read-only")
    other_attach = pane(other, "other", "--attach")
    writer = {"id": "card-writer", "alive": True, "card": "card-A"}
    closed = pane(row, "closed", alive=False)
    marked = panel.mark_open_sessions([row, other], [history, other_attach, writer, closed], "card-writer")
    assert [item["pane"] for item in marked] == ["card-writer", "other"]
    assert not panel.mark_open_sessions([row], [other_attach, closed], "other")[0].get("pane")


def test_stale_history_discovers_new_control_and_reuses_the_attached_viewer(tmp_path, monkeypatch):
    path = tmp_path / "plan.jsonl"
    path.touch()
    row = session_row(path)
    owner = {"id": row["id"], "state": "idle", "control": "new-control", "instance": "new-instance",
             "pid": os.getpid(), "identity": processes.identity(os.getpid())}
    monkeypatch.setattr(session_catalog, "owner_record", lambda path, **kwargs: owner)
    monkeypatch.setattr(session_catalog, "control_endpoint_state", lambda endpoint:
                        "listening" if endpoint == "new-control" else "absent")

    assert panel._session_open_mode(row, pane(row, "history", "--read-only")) == "attach"
    assert panel._session_open_mode(row, pane(row, "attached", "--attach")) == "focus"

    owner.update(state="saved")
    row.update(control="ended-control", state="working")
    assert panel._session_open_mode(row, None) == "history"
    assert panel._session_open_mode(row, pane(row, "history", "--read-only")) == "focus"


@pytest.mark.parametrize(("change", "mode"), [
    ({"id": "different-session"}, "changed"),
    ({"identity": "other-process"}, "history"),
    ({"control": "dead-endpoint"}, "history"),
    ({"control": None}, "history"),
    ({"instance": None}, "history"),
])
def test_a_saved_foreground_row_never_restarts_an_unverified_owner(tmp_path, monkeypatch, change, mode):
    path = tmp_path / "last-order.jsonl"
    path.touch()
    row = session_row(path, "foreground")
    owner = {"id": row["id"], "state": "working", "pid": os.getpid(), "identity": "this-process",
             "control": "live-endpoint", "instance": "instance", **change}
    monkeypatch.setattr(session_catalog, "owner_record", lambda path, **kwargs: owner)

    def liveness(pid, identity):
        if pid == os.getpid() and identity == "this-process":
            return processes.ProcessLiveness(True, "alive")
        return processes.ProcessLiveness(False, "identity mismatch")

    monkeypatch.setattr(processes, "observe_liveness", liveness)
    monkeypatch.setattr(session_catalog, "control_endpoint_state", lambda endpoint:
                        "listening" if endpoint == "live-endpoint" else "absent")
    assert panel._session_open_mode(row, None) == mode


@pytest.mark.parametrize(("kind", "expected"), [
    ("foreground", "resume"), ("node", "history"), ("dm", "history"), ("child", "history"), ("card", "history"),
])
def test_only_a_saved_foreground_conversation_resumes_a_new_runtime(tmp_path, kind, expected):
    path = tmp_path / "saved.jsonl"
    path.touch()
    assert panel._session_open_mode(session_row(path, kind), None) == expected


def test_ephemeral_session_rereads_its_catalog_file(tmp_path, monkeypatch):
    record = tmp_path / "catalog.json"
    row = {**session_row(tmp_path / "unused"), "path": None, "catalog_file": str(record)}
    owner = {"id": row["id"], "state": "working", "pid": os.getpid(), "identity": processes.identity(os.getpid()),
             "instance": "instance", "control": "live-endpoint"}
    session_catalog._write(record, owner)
    monkeypatch.setattr(session_catalog, "control_endpoint_state", lambda endpoint: "listening")
    assert panel._session_open_mode(row, None) == "attach"


def test_disconnected_attach_yields_to_a_single_history_window(tmp_path, monkeypatch):
    path = tmp_path / "plan.jsonl"
    path.touch()
    row = session_row(path)
    row.update(state="idle", control="old-endpoint")
    attach = pane(row, "disconnected", "--attach")
    history = pane(row, "history", "--read-only")
    monkeypatch.setattr(session_catalog, "owner_record", lambda path, **kwargs: {"id": row["id"], "state": "saved"})

    assert panel._session_open_mode(row, attach) == "history"
    for listing in permutations((attach, history)):
        assert panel._session_open_target(row["action"], row, listing) == ("focus", history)
        refreshed_row = {**row, "state": "saved", "control": None}
        marked, = panel.mark_open_sessions([refreshed_row], listing, focused="history")
        assert marked["pane"] == "history" and marked["active"]


def test_confirmed_gone_foreground_owner_can_resume_but_a_listening_endpoint_blocks_it(tmp_path, monkeypatch):
    path = tmp_path / "foreground.jsonl"
    path.touch()
    row = session_row(path, "foreground")
    owner = {"id": row["id"], "state": "idle", "pid": 1357, "identity": "exited-owner",
             "instance": "retired", "control": "old-endpoint"}
    monkeypatch.setattr(session_catalog, "owner_record", lambda path, **kwargs: owner)
    monkeypatch.setattr(processes, "observe_liveness", lambda *args: processes.ProcessLiveness(False, "pid gone", "gone"))
    monkeypatch.setattr(session_catalog, "control_endpoint_state", lambda endpoint: "absent")
    assert panel._session_open_mode(row, None) == "resume"

    monkeypatch.setattr(session_catalog, "control_endpoint_state", lambda endpoint: "listening")
    assert panel._session_open_mode(row, None) == "history"
    assert panel._session_open_mode(row, pane(row, "attached", "--attach")) == "focus"


@pytest.mark.parametrize(("endpoint_error", "expected"), [
    (FileNotFoundError, "resume"), (ConnectionRefusedError, "resume"),
    (PermissionError, "focus"), (TimeoutError, "focus"),
])
def test_sidebar_reopens_original_root_after_pid_reuse_only_with_an_absent_endpoint(
    tmp_path, monkeypatch, endpoint_error, expected
):
    path = tmp_path / "last-order.jsonl"
    row = session_row(path, "foreground")
    path.write_text(json.dumps({"type": "session", "id": row["id"], "cwd": str(tmp_path)}) + "\n", encoding="utf-8")
    pid = os.getpid()
    host_pid, started = processes.identity(pid).rsplit(":", 1)
    owner = {"id": row["id"], "path": str(path), "pid": pid, "identity": f"{host_pid}:{float(started) - 86400}",
             "state": "idle", "instance": "old-instance", "control": "old-endpoint"}
    monkeypatch.setattr(session_catalog, "owner_record", lambda *args, **kwargs: owner)

    def connect(endpoint, timeout):
        assert endpoint == "old-endpoint"
        raise endpoint_error

    monkeypatch.setattr(local_socket, "connect", connect)
    history = pane(row, "old-history", "--read-only")
    assert panel._session_open_target(row["action"], row, [history])[0] == expected


def test_corrupt_catalog_cannot_resume_a_saved_foreground_row(tmp_path, monkeypatch):
    path = tmp_path / "foreground.jsonl"
    path.touch()
    row = session_row(path, "foreground")
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    monkeypatch.setattr(session_catalog, "_index_dir", lambda: catalog)
    key = hashlib.sha256(os.path.realpath(path).encode()).hexdigest()
    (catalog / f"{key}.json").write_text("{", encoding="utf-8")
    assert panel._session_open_mode(row, None) == "history"


@pytest.mark.parametrize("replacement", ["header", "catalog"])
def test_writer_at_replaced_path_does_not_steal_a_stale_row(tmp_path, monkeypatch, replacement):
    path = tmp_path / "plan.jsonl"
    row = session_row(path)
    header_id = "session-B" if replacement == "header" else row["id"]
    path.write_text(json.dumps({"type": "session", "id": header_id, "cwd": str(tmp_path)}) + "\n", encoding="utf-8")
    owner = {"id": "session-B"} if replacement == "catalog" else {}
    monkeypatch.setattr(session_catalog, "owner_record", lambda path, **kwargs: owner)
    assert panel._session_open_mode(row, pane(row, "writer")) == "changed"


def test_vanished_session_cannot_reuse_a_disconnected_attach(tmp_path):
    row = session_row(tmp_path / "deleted.jsonl")
    assert panel._session_open_mode(row, pane(row, "stale", "--attach")) == "gone"


def test_node_click_uses_current_writer_and_preserves_unbound_old_viewer(tmp_path, monkeypatch):
    path = tmp_path / "node.jsonl"
    path.touch()
    row = session_row(path)
    pid = os.getpid()
    owner = {"id": row["id"], "pid": pid, "identity": processes.identity(pid),
             "instance": "current", "control": "current.sock", "state": "idle"}
    monkeypatch.setattr(session_catalog, "owner_record", lambda *args, **kw: owner)
    monkeypatch.setattr(session_catalog, "control_endpoint_state", lambda _: "listening")
    old = {**pane(row, "p1"), "pid": -1}
    current = {**pane(row, "p9"), "pid": pid}
    legacy = pane(row, "p2", "--attach")
    guarded = pane(row, "p3", "--attach", "--expect-session-id", row["id"])
    for panes in permutations([old, current, legacy, guarded]):
        assert panel._session_open_target(row["action"], row, panes) == ("focus", current)
    assert panel._session_open_target(row["action"], row, [old, legacy])[0] == "attach"
    assert panel._session_open_target(row["action"], row, [old, guarded]) == ("focus", guarded)


def test_saved_foreground_resumes_instead_of_focusing_read_only_history(tmp_path, monkeypatch):
    path = tmp_path / "last-order.jsonl"
    path.touch()
    row = session_row(path, "foreground")
    monkeypatch.setattr(session_catalog, "owner_record", lambda *args, **kw: {"id": row["id"], "state": "saved"})
    history = pane(row, "history", "--read-only")
    stale_attach = pane(row, "attached", "--attach")

    assert panel._session_open_mode(row, history) == "resume"
    assert panel._session_open_target(row["action"], row, [history])[0] == "resume"
    for listing in permutations((stale_attach, history)):
        assert panel._session_open_target(row["action"], row, listing)[0] == "resume"


def test_retired_but_alive_node_writer_is_ignored_while_fresh_unreported_writer_is_kept(tmp_path, monkeypatch):
    path = tmp_path / "node.jsonl"
    path.touch()
    row = session_row(path)
    pid = os.getpid()
    retired_owner = {"id": row["id"], "pid": pid, "identity": processes.identity(pid), "state": "saved"}
    monkeypatch.setattr(session_catalog, "owner_record", lambda *args, **kw: retired_owner)
    monkeypatch.setattr(session_catalog, "control_endpoint_state", lambda _: "absent")

    retired_pane = {**pane(row, "p1"), "pid": pid}
    assert panel._session_open_target(row["action"], row, [retired_pane])[0] == "history"

    fresh_pane = {**pane(row, "p9"), "pid": -1}
    assert panel._session_open_target(row["action"], row, [fresh_pane]) == ("focus", fresh_pane)


def test_sidebar_mark_open_sessions_matches_current_node_writer(tmp_path, monkeypatch):
    path = tmp_path / "node.jsonl"
    path.touch()
    row = session_row(path)
    pid = os.getpid()
    owner = {"id": row["id"], "pid": pid, "identity": processes.identity(pid),
             "instance": "current", "control": "current.sock", "state": "idle"}
    monkeypatch.setattr(session_catalog, "owner_record", lambda *args, **kw: owner)

    old = {**pane(row, "p1"), "pid": -1, "reported": {"state": "idle", "session": row["path"]}}
    current = {**pane(row, "p9"), "pid": pid, "reported": {"state": "working", "session": row["path"]}}
    for listing in permutations((old, current)):
        marked, = panel.mark_open_sessions([row], listing, focused="p9")
        assert marked["pane"] == "p9"
        assert marked["active"]
        assert marked["state"] == "working"


@pytest.mark.parametrize("corrupt_owner", [
    {"id": "session-A", "pid": "1234", "identity": "host:1234:1", "state": "idle"},
    {"id": "session-A", "pid": True, "identity": "host:1:1", "state": "idle"},
    {"id": "session-A", "pid": [1234], "identity": "host:1234:1", "state": "idle"},
    {"id": "session-A", "pid": os.getpid(), "identity": 999, "state": "idle"},
])
def test_corrupt_catalog_pid_or_identity_never_crashes_sidebar_or_click(tmp_path, monkeypatch, corrupt_owner):
    path = tmp_path / "node.jsonl"
    path.touch()
    row = session_row(path)
    monkeypatch.setattr(session_catalog, "owner_record", lambda *args, **kw: corrupt_owner)
    writer = {**pane(row, "p1"), "pid": os.getpid()}
    marked, = panel.mark_open_sessions([row], [writer], focused="p1")
    assert marked.get("pane") is None
    assert panel._session_open_target(row["action"], row, [writer])[0] == "history"


def test_sidebar_ignores_attach_bound_to_a_different_session_id(tmp_path, monkeypatch):
    path = tmp_path / "node.jsonl"
    path.touch()
    row = session_row(path)
    monkeypatch.setattr(session_catalog, "owner_record", lambda *args, **kw: {})
    wrong_attach = pane(row, "p2", "--attach", "--expect-session-id", "other-session")
    marked, = panel.mark_open_sessions([row], [wrong_attach], focused="p2")
    assert marked.get("pane") is None


def test_process_ancestry_keeps_launcher_parent_when_upper_ancestor_denies_access(monkeypatch):
    import psutil

    class StubParent:
        pid = 2222

        def parent(self):
            raise psutil.AccessDenied(pid=1)

    class ChildProc:
        def __init__(self, pid):
            self.pid = pid

        def parent(self):
            return StubParent()

    monkeypatch.setattr(processes, "identity_is_alive", lambda pid, identity: True)
    monkeypatch.setattr(psutil, "Process", ChildProc)
    assert panel._process_ancestry(3333, "host:3333:1") == {3333, 2222}


@pytest.mark.parametrize("kind", ["node", "foreground"])
def test_mark_open_sessions_indexes_live_panes_once_across_multiple_rows(tmp_path, monkeypatch, kind):
    from misaka.config import home

    rows = []
    for idx in range(5):
        p = tmp_path / f"node-{idx}.jsonl"
        p.touch()
        row = session_row(p, kind)
        row["id"] = f"session-{idx}"
        rows.append(row)
    unrelated = [
        {"id": f"u{i}", "alive": True, "argv": ["misaka", "chat", "--session", str(tmp_path / f"other-{i}.jsonl")]}
        for i in range(6)
    ]
    calls = 0
    real_folded = home.folded

    def counted_folded(value):
        nonlocal calls
        calls += 1
        return real_folded(value)

    monkeypatch.setattr(home, "folded", counted_folded)
    panel.mark_open_sessions(rows, unrelated, focused="u0")
    # 6 live panes indexed once + 5 node row keys looked up = 11 (not 5 * (6 + 1) = 35).
    assert calls <= 12


def test_repainting_the_sidebar_snapshot_does_not_recheck_node_owners(tmp_path, monkeypatch):
    rows, panes = [], []
    for i in range(4):
        row = session_row(tmp_path / f"node-{i}.jsonl")
        row["id"] = f"session-{i}"
        rows.append(row)
        panes.append({**pane(row, f"p{i}"), "pid": i + 1})

    owner_reads, ancestry_reads = [], []

    def owner(path, *, strict):
        owner_reads.append(path)
        i = next(i for i, row in enumerate(rows) if row["path"] == path)
        return {"id": rows[i]["id"], "pid": i + 1, "identity": f"owner-{i}", "state": "idle"}

    def ancestry(pid, identity):
        ancestry_reads.append(pid)
        return {pid}

    monkeypatch.setattr(session_catalog, "owner_record", owner)
    monkeypatch.setattr(panel, "_process_ancestry", ancestry)
    snapshot = panel.mark_open_sessions(rows, panes)
    assert owner_reads == [row["path"] for row in rows] and ancestry_reads == [1, 2, 3, 4]
    owner_reads.clear()
    ancestry_reads.clear()
    for i in range(35):
        marked = panel._focus_session_rows(snapshot, f"p{i % 4}")
        assert [row["pane"] for row in marked if row["active"]] == [f"p{i % 4}"]
    assert owner_reads == [] and ancestry_reads == []
