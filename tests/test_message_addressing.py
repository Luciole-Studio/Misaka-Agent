"""Every message has exactly one recipient, fixed when it is sent.

2026-09-29: a message to a bare name (`10036`) was a row every live session of that role could
claim, and one home held a test space's `10036`/`10037` windows beside a research run's
`10036`/`10037` cards -- whichever polled first read the mail. Now a card id reaches that card's
running attempt, a session id that conversation, and a name the one live session of that role in
the sender's panel space; with none there the role's contact session (`misaka dm`) gets it, with
several the message is refused and they are listed.

Nothing here is mocked but the process start of a wake-up: the catalog, the board, the mailbox and
the liveness check are the real ones, in the test's own home."""
import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from misaka.config import CFG, home
from misaka.core import session_catalog
from misaka.core.network import messages
from misaka.core.platform import cards, processes, tasks
from misaka.core.session_manager import SessionManager

BODY = "## deliverable\nnotes.md\n"
SPACE_T1 = "w1111aaaa"
SPACE_T2 = "w2222bbbb"
ME = os.getpid()
MY_IDENTITY = processes.identity(ME)


def _sid():
    return str(uuid.uuid4())


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Sisters, a board, a mailbox and a catalog index, all in this test's home."""
    for name in ("MISAKA_USAGE_DB", "MISAKA_SISTER_OWNER_DB", "MISAKA_NET_SPACE", "MISAKA_USAGE_GENERATION",
                 "MISAKA_SISTER_OWNER_GENERATION", "MISAKA_USAGE_CLAIM_LOCK", "MISAKA_SISTER_OWNER_CLAIM_LOCK",
                 "MISAKA_USAGE_TASK_ID"):
        monkeypatch.delenv(name, raising=False)
    for sister in ("10032", "10036", "10037", "10038"):
        os.makedirs(os.path.join(CFG["profiles_root"], sister), exist_ok=True)
    index = session_catalog._index_dir()
    index.mkdir(parents=True, exist_ok=True)
    board = tasks.connect(CFG["db"])
    mail = messages.connect()
    workspace = tmp_path / "project"
    workspace.mkdir()
    yield SimpleNamespace(board=board, mail=mail, index=index, workspace=str(workspace), tmp=tmp_path)
    board.close()
    mail.close()


def _running(world, assignee="10032", generation=1, title="T card"):
    task_id = cards.create(world.board, world.workspace, title, BODY, assignee)
    world.board.execute("UPDATE tasks SET status='running', generation=? WHERE id=?", (generation, task_id))
    world.board.commit()
    return task_id


def _live(world, session_id, *, role, space=None, task_id=None, kind=None, inbox="role", alive=True):
    """A catalog record, as CatalogPart writes it, for a session of this test process."""
    pid, identity = (ME, MY_IDENTITY) if alive else (_gone_pid(), "gone")
    value = {"id": session_id, "path": None, "pid": pid, "identity": identity, "role": role,
             "kind": kind or ("card" if task_id else "foreground"), "task_id": task_id,
             "workspace": world.workspace, "inbox": role if inbox == "role" else inbox,
             "space": space, "state": "working"}
    (world.index / f"{session_id}.json").write_text(json.dumps(value), encoding="utf-8")
    return session_id


def _gone_pid():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _resolve(addr, **kw):
    kw.setdefault("sender", "10032")
    return messages.resolve_address(addr, **kw)


def test_a_card_is_addressed_by_its_id(world):
    sibling = _running(world, generation=3, title="T sibling")
    _live(world, _sid(), role="10032", task_id=sibling)
    target = _resolve(sibling, sender_task="t_000000")
    assert target["to_addr"] == "10032" and target["to_task"] == sibling
    assert target["generation"] == 3 and target["to_session"] is None
    assert target["label"] == f"card {sibling} (10032, attempt 3: T sibling)"


def test_a_session_is_addressed_by_its_id(world):
    lo = _live(world, _sid(), role="last-order")
    target = _resolve(lo, sender_session=_sid())
    assert target == {"to_addr": "last-order", "to_task": None, "to_session": lo, "generation": None,
                      "after_turn": False, "label": f"session {lo} (last-order)"}


def test_your_own_card_and_session_are_refused(world):
    mine = _running(world)
    me = _live(world, _sid(), role="10032", task_id=mine)
    with pytest.raises(ValueError, match="this card"):
        _resolve(mine, sender_task=mine)
    with pytest.raises(ValueError, match="this session"):
        _resolve(me, sender_session=me)


def _finished(world, assignee="10032", generation=2, title="T finished"):
    task_id = cards.create(world.board, world.workspace, title, BODY, assignee)
    world.board.execute("UPDATE tasks SET status='done', generation=? WHERE id=?", (generation, task_id))
    world.board.commit()
    return task_id


def test_a_card_that_has_not_started_gets_its_mail_pinned_for_its_first_attempt(world):
    """2026-10-01: C1 wrote to C2 while C2 waited on C1; the note has to wait for C2, not go to a
    contact session outside the run (B16 is how the daemon mails a first attempt)."""
    unstarted = cards.create(world.board, world.workspace, "T unstarted", BODY, "10032")
    target = _resolve(unstarted, sender="10036")
    assert target["not_started"] and target["to_task"] == unstarted and not target.get("wake_card")


def test_a_running_card_whose_session_is_still_starting_gets_its_mail_pinned(world):
    running = _running(world, generation=4)
    target = _resolve(running)
    assert target["to_task"] == running and target["generation"] == 4 and target["starting"]


def test_a_finished_card_is_woken_whoever_writes(world):
    """2026-10-01: Last Order went back to a Sister after the red team's verdict, her window was
    closed, and the message had nowhere to go. CCB resumes a stopped agent with the message."""
    done = _finished(world)
    target = _resolve(done, sender="last-order")
    assert target["wake_card"] and target["to_task"] == done and target["generation"] == 2
    assert _resolve(done, sender="10036", sender_task="t_000000")["wake_card"]
    _live(world, _sid(), role="10032", task_id=done, alive=False)
    assert _resolve(done, sender="last-order")["wake_card"]


def test_a_closed_card_session_wakes_its_card(world):
    done = _finished(world)
    closed = _live(world, _sid(), role="10032", task_id=done, alive=False)
    target = _resolve(closed, sender="last-order", sender_session=_sid())
    assert target["wake_card"] and target["to_task"] == done


async def test_a_last_order_message_to_a_closed_card_continues_her_session(world, monkeypatch):
    from misaka.ui.panel import client as net
    calls = []
    monkeypatch.setattr(net, "request", lambda method, params=None, **kw: calls.append((method, params))
                        or {"pane_id": "p7", "run_id": "tr_0000000001"})
    monkeypatch.setattr(net, "ensure", lambda *a, **kw: None)
    monkeypatch.setenv("MISAKA_NET_PANE", "p1")
    done = _finished(world, generation=3)
    lo = _live(world, _sid(), role="last-order", space=SPACE_T1)
    out = await _part(lo, sender="last-order")._send(
        "fixture", {"to": done, "message": "dig into the 1803 budget", "summary": "more"},
        None, None, SimpleNamespace())
    assert calls == [("pane.consult_card", {"task_id": done,
                                            "say": "[Message from last-order · session " + lo + ". If it asks you something, answer with SendMessage; a note that asks nothing needs no reply. Your card stays finished: files you change and findings you note are declared again when this turn ends.]\ndig into the 1803 budget",
                                            "expected_generation": 3, "place": {"grid": "p1"},
                                            "asker": {"sender": "last-order", "sender_task": None,
                                                      "sender_session": lo}})]
    assert out["details"]["woken"] and out["details"]["pane_id"] == "p7"
    assert out["details"]["consultation"] == "tr_0000000001"
    assert "stays as it was" in out["content"][0]["text"]
    assert f"misaka_sister_output (task_id={done}, block=true)" in out["content"][0]["text"]
    assert messages.pending(world.mail, "10032", task_id=done) == []


def test_a_session_that_is_gone_or_reads_no_mail_is_refused(world):
    with pytest.raises(ValueError, match="not live"):
        _resolve(_sid())
    quiet = _live(world, _sid(), role="10038", inbox=None)
    with pytest.raises(ValueError, match="reads no mail"):
        _resolve(quiet)


def test_an_unknown_name_lists_what_can_be_reached(world):
    with pytest.raises(ValueError) as refusal:
        _resolve("nobody", space=SPACE_T1)
    text = str(refusal.value)
    assert "last-order" in text and "10038" in text and "card's id" in text and "session's id" in text


def test_a_name_reaches_the_one_window_of_that_role_in_the_space(world):
    window = _live(world, _sid(), role="10036", space=SPACE_T2)
    target = _resolve("10036", sender="10037", space=SPACE_T2, sender_session=_sid())
    assert target == {"to_addr": "10036", "to_task": None, "to_session": window, "generation": None,
                      "after_turn": False, "label": f"session {window} (10036)"}


def test_a_name_reaches_the_one_card_of_that_role_in_the_space(world):
    card = _running(world, assignee="10036", generation=4, title="T archives")
    _live(world, _sid(), role="10036", task_id=card, space=SPACE_T1)
    target = _resolve("10036", sender="10037", space=SPACE_T1)
    assert target["to_task"] == card and target["generation"] == 4 and target["to_session"] is None
    assert target["to_addr"] == "10036"


def test_the_same_role_in_another_space_is_not_a_candidate(world, monkeypatch):
    _live(world, _sid(), role="10036", space=SPACE_T1)
    target = _resolve("10036", sender="10037", space=SPACE_T2)
    assert target["to_task"] is None and target["to_session"] is None
    assert session_catalog.live_readers("10036", SPACE_T2) == []
    assert len(session_catalog.live_readers("10036", SPACE_T1)) == 1


async def test_no_candidate_leaves_the_contact_session_and_wakes_it(world, monkeypatch):
    spawned = []
    monkeypatch.setattr(messages.subprocess, "Popen",
                        lambda argv, **kw: spawned.append((argv, kw["env"])) or SimpleNamespace())
    monkeypatch.setenv("MISAKA_NET_SPACE", SPACE_T2)
    me = _live(world, _sid(), role="10037", space=SPACE_T2)
    out = await _part(me, sender="10037")._send("fixture", {"to": "10038", "message": "hello", "summary": "hi"},
                                               None, None, SimpleNamespace())
    assert out["details"]["contact"] is True
    assert out["details"]["to_task"] is None and out["details"]["to_session"] is None
    assert "the 10038 contact session" in out["content"][0]["text"]
    assert len(spawned) == 1
    argv, env = spawned[0]
    assert argv[-1] == "10038" and argv[argv.index("--wait-message") + 1] == str(out["details"]["message_id"])
    assert "MISAKA_NET_SPACE" not in env and "MISAKA_NET_PANE" not in env
    rows = messages.pending(world.mail, "10038", contact=True)
    assert [row["body"] for row in rows] == ["hello"]


def test_two_candidates_are_refused_with_their_ids_and_titles(world):
    first = _running(world, assignee="10036", generation=2, title="T periodicals")
    _live(world, _sid(), role="10036", task_id=first, space=SPACE_T1)
    window = _live(world, _sid(), role="10036", space=SPACE_T1)
    with pytest.raises(ValueError) as refusal:
        _resolve("10036", sender="10037", space=SPACE_T1)
    text = str(refusal.value)
    assert "2 live sessions in this space" in text
    assert f"card {first} (10036, attempt 2: T periodicals)" in text
    assert f"session {window} (10036)" in text
    assert "by its card id or session id" in text


def test_a_sender_without_a_space_has_no_neighbours(world):
    _live(world, _sid(), role="10036", space=SPACE_T1)
    _live(world, _sid(), role="10036", space=None)
    target = _resolve("10036", sender="10037", space=None)
    assert target["to_task"] is None and target["to_session"] is None
    assert target["label"] == "the 10036 contact session"


def test_your_own_role_with_nobody_else_of_it_here_is_refused(world):
    me = _live(world, _sid(), role="10032", space=SPACE_T1)
    with pytest.raises(ValueError, match="your own role"):
        _resolve("10032", space=SPACE_T1, sender_session=me)
    with pytest.raises(ValueError, match="your own role"):
        _resolve("10032", space=None)
    other = _live(world, _sid(), role="10032", space=SPACE_T1)
    assert _resolve("10032", space=SPACE_T1, sender_session=me)["to_session"] == other


def _send(world, to_addr, body, **kw):
    return messages.send(world.mail, to_addr, body, summary=body[:20], sender="10037", **kw)


def test_a_pinned_row_reaches_only_its_session_or_card_and_an_unpinned_one_only_the_contact(world):
    session_a, session_b = _sid(), _sid()
    _send(world, "10036", "for nobody")
    _send(world, "10036", "for card A", to_task="t_aaaaaa", generation=2)
    _send(world, "10036", "for session B", to_session=session_b)
    bodies = lambda **kw: [r["body"] for r in messages.pending(world.mail, "10036", **kw)]
    assert bodies(session_id=session_a, task_id="t_aaaaaa") == ["for card A"]
    assert bodies(session_id=session_b) == ["for session B"]
    assert bodies(session_id=session_a) == []
    assert bodies(session_id=_sid(), contact=True) == ["for nobody"]
    assert bodies() == []
    assert [r["body"] for r in messages.pending(world.mail, "10037", contact=True)] == []


def test_a_note_for_an_earlier_attempt_is_dropped_not_read(world):
    stale = _send(world, "10036", "for attempt 1", to_task="t_aaaaaa", generation=1)
    fresh = _send(world, "10036", "for attempt 2", to_task="t_aaaaaa", generation=2)
    rows = messages.pending(world.mail, "10036", task_id="t_aaaaaa")
    deliverable, discard = messages.delivery_plan(rows, task_generation=2)
    assert deliverable == {fresh} and discard == {stale}


def test_a_mailbox_shaped_by_another_build_is_refused_not_reshaped(tmp_path):
    """Pre-release data is not migrated: the queue stays exactly as that build left it."""
    import sqlite3
    path = tmp_path / "old.db"
    old = sqlite3.connect(str(path))
    old.executescript(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, to_addr TEXT NOT NULL, sender TEXT,"
        " body TEXT NOT NULL, summary TEXT, task_id TEXT, generation INTEGER, workspace TEXT,"
        " created_at INTEGER NOT NULL, delivered_at INTEGER, lease_expires INTEGER, lease_token TEXT);"
        "INSERT INTO messages (to_addr, body, created_at) VALUES ('10032', 'legacy', 1);")
    old.commit()
    old.close()
    with pytest.raises(RuntimeError, match="pre-release MISAKA"):
        messages.connect(str(path))
    old = sqlite3.connect(str(path))
    assert {row[1] for row in old.execute("PRAGMA table_info(messages)")} == {
        "id", "to_addr", "sender", "body", "summary", "task_id", "generation", "workspace",
        "created_at", "delivered_at", "lease_expires", "lease_token"}
    old.close()


def test_the_mailbox_carries_a_version_and_a_newer_one_asks_for_an_update(tmp_path):
    """0.18.0 compatibility: messages.db is stamped like the board, so a later build can migrate it,
    and an older build meeting a newer queue says to update instead of reshaping it."""
    import sqlite3
    path = tmp_path / "messages.db"
    messages.connect(str(path)).close()
    raw = sqlite3.connect(str(path))
    assert raw.execute("SELECT version FROM schema_migrations WHERE component='messages'").fetchone()[0] \
        == messages.MESSAGES_SCHEMA_VERSION
    raw.execute("UPDATE schema_migrations SET version=? WHERE component='messages'", (messages.MESSAGES_SCHEMA_VERSION + 1,))
    raw.commit()
    raw.close()
    with pytest.raises(RuntimeError, match="newer MISAKA.*misaka update"):
        messages.connect(str(path))


def test_the_queue_has_no_workspace_column():
    assert "workspace" not in messages.COLUMNS
    assert {"to_task", "to_session", "sender_task", "sender_session"} <= messages.COLUMNS


class _Manager:
    flushed = True

    def __init__(self, session_id):
        self._id = session_id

    def getSessionId(self):
        return self._id

    def getEntries(self):
        return []


def _part(session_id, *, sender, card_task=None, receive=False, contact=False, delivered=None):
    part = messages.MessagesPart(sender=sender, card_task=card_task, receive=receive, contact=contact)

    async def sendCustomMessage(message, options):
        if delivered is not None:
            delivered.append(message)
        options["_onPersist"]()

    part.attach(SimpleNamespace(sessionManager=_Manager(session_id), _customMessageReceipts={},
                                sendCustomMessage=sendCustomMessage))
    return part


async def _deliver(part, con):
    await part._deliver_once(con)


async def test_two_spaces_with_10036_and_10037_each_do_not_cross(world, monkeypatch):
    """The live run of 2026-09-29: a test space's windows and a research run's cards, one home."""
    monkeypatch.setattr(messages.subprocess, "Popen", lambda *a, **k: pytest.fail("nobody is woken"))
    card36 = _running(world, assignee="10036", generation=1, title="T1 archives")
    card37 = _running(world, assignee="10037", generation=1, title="T1 methods")
    t1_36 = _live(world, _sid(), role="10036", task_id=card36, space=SPACE_T1)
    t1_37 = _live(world, _sid(), role="10037", task_id=card37, space=SPACE_T1)
    t2_36 = _live(world, _sid(), role="10036", space=SPACE_T2)
    t2_37 = _live(world, _sid(), role="10037", space=SPACE_T2)

    from_t2 = await _part(t2_37, sender="10037")._send(
        "fixture", {"to": "10036", "message": "T2 window note", "summary": "t2"}, None, None, SimpleNamespace())
    from_t1 = await _part(t1_37, sender="10037", card_task=card37)._send(
        "fixture", {"to": "10036", "message": "T1 card note", "summary": "t1"}, None, None, SimpleNamespace())
    assert from_t2["details"]["to_session"] == t2_36 and from_t2["details"]["to_task"] is None
    assert from_t1["details"]["to_task"] == card36 and from_t1["details"]["to_session"] is None

    got = {}
    for name, session_id, card in (("t2_36", t2_36, None), ("t1_36", t1_36, card36)):
        delivered = []
        if card:
            monkeypatch.setenv("MISAKA_USAGE_GENERATION", "1")
        await _deliver(_part(session_id, sender="10036", card_task=card, receive=True, delivered=delivered),
                       world.mail)
        monkeypatch.delenv("MISAKA_USAGE_GENERATION", raising=False)
        got[name] = "\n".join(message["content"] for message in delivered)
    assert "T2 window note" in got["t2_36"] and "T1 card note" not in got["t2_36"]
    assert "T1 card note" in got["t1_36"] and "T2 window note" not in got["t1_36"]
    assert f"<from-card>{card37}</from-card>" in got["t1_36"]
    assert f"<from-session>{t2_37}</from-session>" in got["t2_36"]
    assert messages.pending(world.mail, "10036", contact=True) == []
    assert world.mail.execute("SELECT COUNT(*) FROM messages WHERE delivered_at IS NULL").fetchone()[0] == 0


async def test_a_help_request_goes_to_a_last_order_and_is_pinned(world, monkeypatch):
    monkeypatch.setattr(messages.subprocess, "Popen", lambda *a, **k: pytest.fail("nobody is woken"))
    card = _running(world, assignee="10032", generation=3)
    world.board.execute("UPDATE tasks SET claim_lock='lock-1', claim_expires=? WHERE id=?",
                        (int(time.time()) + 600, card))
    world.board.commit()
    monkeypatch.setenv("MISAKA_USAGE_GENERATION", "3")
    monkeypatch.setenv("MISAKA_USAGE_CLAIM_LOCK", "lock-1")
    me = _live(world, _sid(), role="10032", task_id=card, space=SPACE_T1)
    lo = _live(world, _sid(), role="last-order", space=SPACE_T1)
    part = _part(me, sender="10032", card_task=card)
    with pytest.raises(ValueError, match="must go to a Last Order"):
        await part._send("fixture", {"to": "10038", "message": "help", "summary": "help", "request_input": True},
                         None, None, SimpleNamespace())
    with pytest.raises(ValueError, match="is for a Sister task card"):
        await _part(lo, sender="last-order")._send(
            "fixture", {"to": "10032", "message": "x", "summary": "x", "request_input": True},
            None, None, SimpleNamespace())
    out = await part._send("fixture", {"to": "last-order", "message": "which archive?", "summary": "help",
                                       "request_input": True}, None, None, SimpleNamespace())
    assert out["details"]["to_session"] == lo and "parked" in out["content"][0]["text"]
    assert tasks.get(world.board, card)["status"] == "blocked"
    rows = messages.pending(world.mail, "last-order", session_id=lo)
    assert [(r["task_id"], r["generation"], r["to_session"]) for r in rows] == [(card, 3, lo)]
    assert messages.pending(world.mail, "last-order", contact=True) == []
    deliverable, discard = messages.delivery_plan(rows)
    assert deliverable == {rows[0]["id"]} and discard == set()


def test_catalog_records_its_space_from_the_environment_and_keeps_it(world, monkeypatch):
    from misaka.core.wiring import SessionSpec

    path = world.tmp / "s.jsonl"
    path.write_text(json.dumps({"type": "session", "id": "fixture", "cwd": world.workspace}) + "\n", encoding="utf-8")
    manager = SimpleNamespace(getSessionId=lambda: "fixture", getSessionFile=lambda: str(path),
                              isPersisted=lambda: True, flushed=True, getCwd=lambda: world.workspace)
    spec = SessionSpec(profile_dir=world.workspace, role="10036", workspace=world.workspace,
                       kind="foreground", receive_messages=True)
    monkeypatch.setenv("MISAKA_NET_SPACE", SPACE_T1)
    first = session_catalog.CatalogPart(spec)
    first._publish(SimpleNamespace(sessionManager=manager), "idle")
    assert session_catalog.find_session("fixture")["space"] == SPACE_T1
    first._retire()
    assert session_catalog.find_session("fixture")["state"] == "saved"
    monkeypatch.setenv("MISAKA_NET_SPACE", SPACE_T2)
    second = session_catalog.CatalogPart(spec)
    second._publish(SimpleNamespace(sessionManager=manager), "working")
    assert session_catalog.find_session("fixture")["space"] == SPACE_T1
    assert session_catalog.spaces_in_use() == {SPACE_T1}
    rows = {row["id"]: row for row in session_catalog.list_entries(None, extra_paths=[str(path)])}
    assert rows["fixture"]["space"] == SPACE_T1
    second._retire()
    contact = session_catalog.CatalogPart(SessionSpec(
        profile_dir=world.workspace, role="10036", workspace=world.workspace, kind="dm", receive_messages=True))
    dm_path = world.tmp / "dm.jsonl"
    dm_manager = SimpleNamespace(getSessionId=lambda: "dm-fixture", getSessionFile=lambda: str(dm_path),
                                 isPersisted=lambda: True, flushed=False, getCwd=lambda: world.workspace)
    contact._publish(SimpleNamespace(sessionManager=dm_manager), "idle")
    assert session_catalog.find_session("dm-fixture")["space"] is None
    assert session_catalog.live_contact("10036") and not session_catalog.live_contact("10037")
    contact._retire()


def test_spaces_in_use_counts_saved_sessions_too(world):
    _live(world, _sid(), role="10036", space=SPACE_T1)
    saved = _sid()
    _live(world, saved, role="10037", space=SPACE_T2)
    record = world.index / f"{saved}.json"
    value = json.loads(record.read_text(encoding="utf-8"))
    record.write_text(json.dumps({**value, "state": "saved"}), encoding="utf-8")
    _live(world, _sid(), role="10038", space=None)
    assert session_catalog.spaces_in_use() == {SPACE_T1, SPACE_T2}
    assert session_catalog.live_readers("10037", SPACE_T2) == []


def test_the_contact_wake_leaves_the_row_to_a_running_contact_turn(world, monkeypatch):
    from misaka.cli import dm

    monkeypatch.setattr(dm, "LIVE_POLL_SECONDS", 0.01)
    calls = []
    assert dm._left_to_contact("10036", lambda: calls.append(1)) is False and calls == []
    _live(world, _sid(), role="10037", kind="dm")
    _live(world, _sid(), role="10036", space=SPACE_T1)
    assert dm._left_to_contact("10036", lambda: True) is False
    _live(world, _sid(), role="10036", kind="dm")
    answers = iter([False, True])
    assert dm._left_to_contact("10036", lambda: next(answers)) is True


def test_the_contact_turn_reads_only_unpinned_rows(world):
    pinned = _send(world, "10036", "for a window", to_session=_sid())
    loose = _send(world, "10036", "for the contact")
    rows = messages.pending(world.mail, "10036", contact=True)
    assert [row["id"] for row in rows] == [loose] and pinned != loose


def test_an_ally_reaches_the_last_order_of_its_own_space(world, monkeypatch):
    """An ally's SendMessage (its MCP bridge calls ``send_as``) names its card and resolves in the
    space of the pane its card runs in, as a Sister's does."""
    monkeypatch.setattr(messages.subprocess, "Popen", lambda *a, **k: pytest.fail("nobody is woken"))
    _live(world, _sid(), role="last-order", space=SPACE_T1)
    lo_t2 = _live(world, _sid(), role="last-order", space=SPACE_T2)
    card = _running(world)
    messages.send_as("codex", "last-order", "done with the draft", "draft", card_task=card, space=SPACE_T2)
    by_session = {row["to_session"]: (row["sender"], row["body"])
                  for row in world.mail.execute("SELECT * FROM messages")}
    assert by_session == {lo_t2: ("codex", f"[card {card}]\ndone with the draft")}


def test_a_research_card_is_told_its_node_last_order_by_session_id(world):
    from misaka.core.research import planner

    lo_file = Path(home.path("sessions")) / "research" / "lo.jsonl"
    lo_file.parent.mkdir(parents=True, exist_ok=True)
    lo_id = _sid()
    lo_file.write_text(json.dumps({"type": "session", "version": 3, "id": lo_id, "cwd": world.workspace}) + "\n", encoding="utf-8")
    task = {"question": "Q", "rationale": "R", "deliverable": "notes.md"}
    body = planner.task_body(task, lo_session=home.stored(lo_file))
    assert f"Your node's Last Order is session `{lo_id}`" in body
    assert "Last Order is session" not in planner.task_body(task)


def test_card_and_session_ids_are_told_apart_from_names():
    session = _sid()
    assert messages.CARD_ID.match("t_1a2b3c") and not messages.CARD_ID.match("t_1a2b3c4")
    assert messages.SESSION_ID.match(session) and not messages.SESSION_ID.match("10032")
    assert not messages.CARD_ID.match("last-order") and not messages.SESSION_ID.match("last-order")


def test_the_catalog_finds_a_live_session_and_a_live_card(world):
    card_session, gone = _sid(), _sid()
    _live(world, card_session, role="10032", task_id="t_aaaaaa")
    _live(world, gone, role="last-order", alive=False)
    assert session_catalog.live_session(card_session)["task_id"] == "t_aaaaaa"
    assert session_catalog.live_session(gone) is None
    assert session_catalog.find_session(gone)["id"] == gone
    assert session_catalog.live_card_session("t_aaaaaa")["id"] == card_session
    assert session_catalog.live_card_session("t_zzzzzz") is None
    Path(world.index / f"{card_session}.json").unlink()
    assert session_catalog.live_session(card_session) is None


def test_the_pump_asks_as_contact_only_in_a_contact_session(world):
    _send(world, "10036", "loose")
    pinned_to = _sid()
    _send(world, "10036", "pinned", to_session=pinned_to)
    got = {}
    for name, part_id, contact in (("window", pinned_to, False), ("contact", _sid(), True)):
        delivered = []
        asyncio.run(_deliver(_part(part_id, sender="10036", receive=True, contact=contact, delivered=delivered),
                             world.mail))
        got[name] = "\n".join(message["content"] for message in delivered)
    assert "pinned" in got["window"] and "loose" not in got["window"]
    assert "loose" in got["contact"] and "pinned" not in got["contact"]


def test_a_contact_session_answers_the_window_that_wrote_to_it(world):
    """2026-10-01: Last Order's window greeted 10032; her contact session answered `last-order`,
    which woke the Last Order contact session instead, and the window never heard back."""
    window = _live(world, _sid(), role="last-order", space=SPACE_T1)
    messages.send(world.mail, "10032", "hello", summary="hi", sender="last-order", sender_session=window)
    target = _resolve("last-order", sender="10032", contact=True)
    assert target["to_session"] == window
    assert _resolve("last-order", sender="10032")["to_session"] is None


def test_a_contact_session_whose_writer_is_gone_wakes_the_contact_session(world):
    gone = _live(world, _sid(), role="last-order", space=SPACE_T1, alive=False)
    messages.send(world.mail, "10032", "hello", summary="hi", sender="last-order", sender_session=gone)
    target = _resolve("last-order", sender="10032", contact=True)
    assert target["to_session"] is None and target["to_task"] is None


def _replies(world, window):
    return [row["body"] for row in messages.pending(world.mail, "last-order", session_id=window)]


def test_a_contact_turn_answer_goes_back_to_the_window_that_wrote(world):
    """2026-10-01: 10032's contact session answered a greeting in plain text, no SendMessage;
    Hermes hands that answer back to the sender, MISAKA dropped it and the window waited."""
    window = _live(world, _sid(), role="last-order", space=SPACE_T1)
    rows = [{"sender_session": window}]
    messages.return_reply(world.mail, "10032", "standing by", rows, since=int(time.time()))
    assert _replies(world, window) == ["standing by"]


def test_a_contact_turn_that_already_answered_is_not_repeated(world):
    window = _live(world, _sid(), role="last-order", space=SPACE_T1)
    since = int(time.time())
    messages.send(world.mail, "last-order", "her own reply", summary="r", sender="10032", to_session=window)
    messages.return_reply(world.mail, "10032", "standing by", [{"sender_session": window}], since=since)
    assert _replies(world, window) == ["her own reply"]


def test_a_contact_turn_answers_no_contact_session_and_no_closed_window(world):
    contact = _live(world, _sid(), role="last-order", kind="dm")
    gone = _live(world, _sid(), role="last-order", space=SPACE_T1, alive=False)
    rows = [{"sender_session": contact}, {"sender_session": gone}, {"sender_session": None}]
    messages.return_reply(world.mail, "10032", "standing by", rows, since=int(time.time()))
    assert world.mail.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


def test_the_contact_delivery_hands_her_answer_back(world, monkeypatch):
    """The real `misaka dm` wake-up path, the model turn aside."""
    from misaka.cli import dm
    from misaka.core.platform import session as platform_session

    async def turn(flags, text, cwd, **kw):
        assert "hello there" in text
        return {"text": "10032 standing by", "error": None, "timed_out": False, "budget_usage": None}

    monkeypatch.setattr(platform_session, "run_session", turn)
    window = _live(world, _sid(), role="last-order", space=SPACE_T1)
    mid = messages.send(world.mail, "10032", "hello there", summary="hi", sender="last-order",
                        sender_session=window)
    assert dm.deliver("10032", sender="last-order", wait_message=mid) == 0
    assert _replies(world, window) == ["10032 standing by"]


def _contact_turns(monkeypatch, *results):
    """`misaka dm` with its model turns scripted: each call takes the next result, and records the
    keyword arguments it was given."""
    from misaka.core.platform import session as platform_session

    calls = []

    async def turn(flags, text, cwd, **kw):
        calls.append({"flags": flags, **kw})
        if "--session" in flags:
            path = flags[flags.index("--session") + 1]
        else:
            manager = SessionManager.create(cwd, flags[flags.index("--session-dir") + 1])
            manager.appendSessionInfo(flags[flags.index("--name") + 1])
            manager.appendMessage({"role": "user", "content": text, "timestamp": 0})
            path = manager.getSessionFile()
        error = results[len(calls) - 1]
        return {"text": None if error else "10032 standing by", "error": error, "timed_out": False,
                "session_file": path}

    monkeypatch.setattr(platform_session, "run_session", turn)
    return calls


def _delivered(world, mid):
    return world.mail.execute("SELECT delivered_at FROM messages WHERE id=?", (mid,)).fetchone()[0] is not None


def test_a_contact_turn_runs_under_hermes_inactivity_timeout_not_a_wall_clock(world, monkeypatch):
    """2026-10-24: 10032 reviewing a 36-card plan thought for eight minutes and was cut at the
    600 s wall clock twice, losing the review each time. Hermes runs a Bot Chat turn with no wall
    clock; its gateway stops a turn only after HERMES_AGENT_TIMEOUT (1800 s) without activity."""
    from misaka.cli import dm

    calls = _contact_turns(monkeypatch, None)
    window = _live(world, _sid(), role="last-order", space=SPACE_T1)
    mid = messages.send(world.mail, "10032", "review the plan", summary="r", sender="last-order",
                        sender_session=window)
    assert dm.deliver("10032", sender="last-order", wait_message=mid) == 0
    assert [(call["timeout"], call["idle_timeout"]) for call in calls] == [(None, 1800)]


def test_a_transient_contact_failure_is_retried_once_on_the_same_session(world, monkeypatch):
    """Hermes `_run_local_turn`: one policy-gated retry, which resumes the session; the old wake-up
    started up to five whole turns for any failure, a timeout included."""
    from misaka.cli import dm

    calls = _contact_turns(monkeypatch, "Error code: 529 overloaded_error", None)
    window = _live(world, _sid(), role="last-order", space=SPACE_T1)
    mid = messages.send(world.mail, "10032", "hello there", summary="hi", sender="last-order",
                        sender_session=window)
    assert dm.deliver("10032", sender="last-order", wait_message=mid) == 0
    first, retry = (call["flags"] for call in calls)
    assert first[first.index("--name") + 1] == "Bot Chat"
    assert retry[retry.index("--session") + 1] == dm.contact_session("10032")
    assert _replies(world, window) == ["10032 standing by"]


def test_a_failure_the_retry_cannot_fix_reaches_the_sender_and_settles(world, monkeypatch):
    """The old wake-up gave up in silence: the row stayed queued and the window that wrote was told
    she was "being woken". Hermes answers a failed delivery to its sender, with the reason."""
    from misaka.cli import dm

    for error, reason, turns in (("Error code: 401 authentication_error", "provider_auth_or_access", 1),
                                 ("Error code: 529 overloaded_error", "provider_server_error", 2)):
        calls = _contact_turns(monkeypatch, error, error)
        window = _live(world, _sid(), role="last-order", space=SPACE_T1)
        mid = messages.send(world.mail, "10032", "hello there", summary="hi", sender="last-order",
                            sender_session=window)
        assert dm.deliver("10032", sender="last-order", wait_message=mid) == 1
        assert len(calls) == turns
        assert _replies(world, window) == [f"Delivery to 10032 failed [reason: {reason}]: {error}"]
        assert _delivered(world, mid)


def test_a_failure_nobody_could_be_told_of_stays_queued(world, monkeypatch):
    """The window closed while the turn ran: a transient failure is not retried for nobody, and the
    report has nobody to reach."""
    from misaka.cli import dm
    from misaka.core.platform import session as platform_session

    window = _live(world, _sid(), role="last-order", space=SPACE_T1)
    calls = []

    async def turn(flags, text, cwd, **kw):
        calls.append(flags)
        _live(world, window, role="last-order", space=SPACE_T1, alive=False)
        return {"text": None, "error": "Error code: 529 overloaded_error", "timed_out": False}

    monkeypatch.setattr(platform_session, "run_session", turn)
    mid = messages.send(world.mail, "10032", "hello there", summary="hi", sender="last-order",
                        sender_session=window)
    assert dm.deliver("10032", sender="last-order", wait_message=mid) == 1
    assert len(calls) == 1 and not _delivered(world, mid)
    assert world.mail.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1


def test_a_contact_turn_stops_once_everyone_who_wrote_has_gone(world, monkeypatch):
    """2026-10-24: the panel closed (Last Order gone, the run stopped) and 10032's wake-up went on
    thinking for nobody. Hermes runs a delivery as a background process of the sender and kills
    it with her (process_registry.kill_all on agent_close, gateway shutdown, /stop)."""
    from misaka.cli import dm
    from misaka.core.platform import session as platform_session

    monkeypatch.setattr(messages, "DELIVERY_RENEW_SECONDS", 0.02)
    window = _live(world, _sid(), role="last-order", space=SPACE_T1)
    stopped = []

    async def turn(flags, text, cwd, **kw):
        _live(world, window, role="last-order", space=SPACE_T1, alive=False)
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            stopped.append(True)
            raise
        return {"text": "too late", "error": None, "timed_out": False}

    monkeypatch.setattr(platform_session, "run_session", turn)
    mid = messages.send(world.mail, "10032", "review the plan", summary="r", sender="last-order",
                        sender_session=window)
    started = time.monotonic()
    assert dm.deliver("10032", sender="last-order", wait_message=mid) == 1
    assert stopped and time.monotonic() - started < 10
    assert not _delivered(world, mid)
    row = world.mail.execute("SELECT lease_token FROM messages WHERE id=?", (mid,)).fetchone()
    assert row[0] is None


def test_no_contact_turn_starts_for_windows_already_gone(world, monkeypatch):
    from misaka.cli import dm

    calls = _contact_turns(monkeypatch, None)
    gone = _live(world, _sid(), role="last-order", space=SPACE_T1, alive=False)
    mid = messages.send(world.mail, "10032", "hello there", summary="hi", sender="last-order",
                        sender_session=gone)
    assert dm.deliver("10032", sender="last-order", wait_message=mid) == 1
    assert calls == [] and not _delivered(world, mid)


@pytest.mark.parametrize("writer", ["command line", "contact session", "a live window too"])
def test_a_contact_turn_with_someone_left_to_hear_it_runs(world, monkeypatch, writer):
    """A row from the command line has no session to die with; a contact session lasts one turn by
    design and is never answered, so its mail is not tied to it; one live window keeps the turn."""
    from misaka.cli import dm

    calls = _contact_turns(monkeypatch, None)
    gone = _live(world, _sid(), role="last-order", space=SPACE_T1, alive=False)
    first = messages.send(world.mail, "10032", "hello there", summary="hi", sender="last-order",
                          sender_session=gone)
    other = {"command line": None,
             "contact session": _live(world, _sid(), role="10036", kind="dm", alive=False),
             "a live window too": _live(world, _sid(), role="last-order", space=SPACE_T1)}[writer]
    messages.send(world.mail, "10032", "and this", summary="a", sender="10036" if other else "user",
                  sender_session=other)
    assert dm.deliver("10032", sender="last-order", wait_message=first) == 0
    assert len(calls) == 1 and _delivered(world, first)


def test_the_wake_up_does_not_hold_the_senders_terminal(monkeypatch):
    """2026-10-24: the panel closed while 10032's wake-up was retrying; its stdin was that window's
    terminal, and every turn after died at birth on a bad descriptor (`init_sys_streams`)."""
    spawned = []
    monkeypatch.setattr(messages.subprocess, "Popen", lambda argv, **kw: spawned.append(kw))
    messages.wake_contact("10032", 7, sender="last-order")
    assert spawned and spawned[0]["stdin"] is messages.subprocess.DEVNULL
    assert spawned[0]["start_new_session"] is True


def test_the_inactivity_timeout_counts_from_the_last_session_event(monkeypatch):
    """Hermes `_watch_gateway_turn_inactivity`: a turn that keeps producing events runs past the
    limit; one that goes quiet is stopped, in Hermes' words."""
    from misaka.core.platform import session as platform_session

    monkeypatch.setattr(platform_session, "IDLE_POLL_SECONDS", 0.01)

    async def busy(activity):
        for _ in range(20):
            await asyncio.sleep(0.01)
            activity[0] = time.monotonic()
        return "done"

    async def run():
        activity = [time.monotonic()]
        assert await platform_session._until_idle(busy(activity), activity, 0.05) == "done"
        with pytest.raises(TimeoutError, match=r"^Execution timed out \(inactivity\)$"):
            await platform_session._until_idle(asyncio.sleep(5), [time.monotonic()], 0.05)

    asyncio.run(run())


def test_a_long_contact_turn_keeps_its_rows_leased(world, monkeypatch):
    """With no wall clock a fixed lease would lapse under a long turn and hand its rows to another
    reader; the turn renews them as the inbox pump renews its own."""
    from misaka.cli import dm

    monkeypatch.setattr(messages, "DELIVERY_RENEW_SECONDS", 0.02)
    mid = messages.send(world.mail, "10032", "hello there", summary="hi", sender="last-order")
    token = messages.new_lease_token()
    assert messages.claim(world.mail, [mid], ttl_seconds=1, token=token) == {mid}

    def expires():
        return world.mail.execute("SELECT lease_expires FROM messages WHERE id=?", (mid,)).fetchone()[0]

    claimed = expires()

    async def turn():
        await asyncio.sleep(0.1)
        return "answered"

    assert asyncio.run(dm._leased(turn(), world.mail, [mid], token)) == "answered"
    assert expires() >= claimed + messages.DELIVERY_LEASE_SECONDS - 2


def _run(world, *, origin_session=None):
    from misaka.core.research import runs
    runs.init(world.board)
    run = runs.create(world.board, workspace=world.workspace, question="why is the sky blue", origin_session=origin_session)
    return run["id"]


def _link(world, run_id, task_id, branch="b_root"):
    world.board.execute(
        "INSERT INTO research_cards (task_id, run_id, branch_id, kind, created_at) VALUES (?,?,?,?,?)",
        (task_id, run_id, branch, "research", int(time.time())))
    world.board.commit()


def test_a_name_inside_a_research_run_means_that_role_s_card_in_the_run(world):
    """2026-10-01: C1 wrote `10036` to reach C2; it went to 10036's contact session, which could
    not see the run, did C2's job beside her, and answered C1 in her name."""
    run = _run(world)
    c1 = _finished(world, assignee="10037", title="T C1")
    c2 = cards.create(world.board, world.workspace, "T C2", BODY, "10036")
    _link(world, run, c1)
    _link(world, run, c2)
    target = _resolve("10036", sender="10037", sender_task=c1)
    assert target["to_task"] == c2 and target["not_started"]
    back = _resolve("10037", sender="10036", sender_task=c2)
    assert back["to_task"] == c1 and back["wake_card"]


def test_the_run_s_last_order_reaches_a_card_by_its_sister_s_name(world):
    lo = _sid()
    run = _run(world, origin_session=lo)
    c1 = _finished(world, assignee="10037", title="T C1")
    _link(world, run, c1)
    assert _resolve("10037", sender="last-order", sender_session=lo)["to_task"] == c1


def test_a_name_with_two_cards_in_the_run_is_refused_with_their_ids(world):
    run = _run(world)
    me = _running(world, assignee="10036", title="T me")
    first = _finished(world, assignee="10037", title="T first")
    second = _finished(world, assignee="10037", title="T second")
    for card in (me, first, second):
        _link(world, run, card)
    with pytest.raises(ValueError) as refusal:
        _resolve("10037", sender="10036", sender_task=me)
    assert first in str(refusal.value) and second in str(refusal.value)


def test_a_name_outside_any_run_keeps_the_contact_session(world):
    assert _resolve("10037", sender="10036", sender_task="t_000000")["label"] == "the 10037 contact session"


def test_a_research_card_is_told_which_siblings_wait_for_it():
    """2026-10-01: C1's contract called C2 'in parallel with yours' while C2 waited for C1."""
    from misaka.core.research import planner
    spec = {"local_id": "C1", "title": "data", "question": "q?", "rationale": "r", "deliverable": "d.md",
            "assignee": "10037"}
    after = {"local_id": "C2", "title": "model", "assignee": "10036", "dependencies": ["C1"]}
    beside = {"local_id": "C3", "title": "review", "assignee": "10038"}
    body = planner.task_body(spec, siblings=[spec, after, beside])
    assert "→ Sister 10036 (starts after yours is done)" in body
    assert "→ Sister 10038 (in parallel with yours)" in body
    assert "C2" not in body and "C3" not in body and "`SendMessage` her number" in body
    body = planner.task_body({**after, "question": "q?", "rationale": "r", "deliverable": "d.md"},
                             siblings=[spec, after])
    assert "→ Sister 10037 (yours starts after it is done)" in body


def test_a_name_means_the_card_in_the_sender_s_own_node_first(world):
    """A research graph puts the same Sister on several nodes, joins included: a name sent from one
    node means her card there, and only a Sister with no card there is looked for run-wide."""
    run = _run(world)
    here = _running(world, assignee="10036", title="T join card")
    mine_here = _finished(world, assignee="10037", title="T 10037 in the join")
    elsewhere = [_finished(world, assignee="10037", title=f"T 10037 in parent {n}") for n in (1, 2)]
    _link(world, run, here, branch="b_join")
    _link(world, run, mine_here, branch="b_join")
    for card, branch in zip(elsewhere, ("b_parent1", "b_parent2"), strict=True):
        _link(world, run, card, branch=branch)
    assert _resolve("10037", sender="10036", sender_task=here)["to_task"] == mine_here
    only_parents = _finished(world, assignee="10038", title="T 10038 in a parent")
    _link(world, run, only_parents, branch="b_parent1")
    assert _resolve("10038", sender="10036", sender_task=here)["to_task"] == only_parents


def test_a_finished_card_with_its_window_open_is_woken_all_the_same(world):
    """B121 (2026-10-01): after the red team, Last Order asked two finished cards whose windows
    were still open; the messages went into those sessions, `misaka_sister_output(block=true)`
    returned at once on the done cards, and she decided 40 s later without either answer. Her
    card id, her session id and her name all wake the card, so the answer is an attempt to wait
    for."""
    done = _finished(world)
    window = _live(world, _sid(), role="10032", task_id=done, space=SPACE_T1)
    for addr, kw in ((done, {}), (window, {"sender_session": _sid()}), ("10032", {"space": SPACE_T1})):
        target = _resolve(addr, sender="last-order", **kw)
        assert target["wake_card"] and target["to_task"] == done and target["generation"] == 2, addr


def test_a_parked_card_with_its_window_open_is_still_reached_in_that_session(world):
    """A card parked on a help request has not ended: the help protocol answers it, not a wake."""
    parked = _finished(world)
    world.board.execute("UPDATE tasks SET status='blocked', block_kind='needs_input' WHERE id=?", (parked,))
    world.board.commit()
    window = _live(world, _sid(), role="10032", task_id=parked)
    target = _resolve(parked, sender="last-order")
    assert target["to_session"] == window and not target.get("wake_card")


def _node(world, run_id, node_id, *, depth, session_id):
    now = int(time.time())
    world.board.execute(
        "INSERT INTO research_execution (id, run_id, status, session_file, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (node_id, run_id, "executing",
         f"state/sessions/research/{run_id}--node-{node_id}/2026-10-01T15-28-47-603Z_{session_id}.jsonl", now, now))
    world.board.commit()


def test_last_order_inside_a_run_means_the_last_order_of_the_sender_s_own_node(world):
    """B123 (2026-10-01): a depth-1 card wrote to its node's Last Order by the session id its
    contract gave, and was refused -- her window read no mail; `last-order` then reached the root's
    window, which ran a turn for a card that was not hers. Every node's Last Order is a
    `last-order` window in the one space: inside the run the name means the sender's own."""
    run = _run(world)
    root_lo, node_lo = _sid(), _sid()
    _node(world, run, "b_root", depth=0, session_id=root_lo)
    _node(world, run, "b_child", depth=1, session_id=node_lo)
    _live(world, root_lo, role="last-order", space=SPACE_T1)
    _live(world, node_lo, role="last-order", space=SPACE_T1)
    child_card = _running(world, assignee="10037", title="T child card")
    root_card = _running(world, assignee="10036", title="T root card")
    _link(world, run, child_card, branch="b_child")
    _link(world, run, root_card, branch="b_root")
    assert _resolve("last-order", sender="10037", sender_task=child_card, space=SPACE_T1)["to_session"] == node_lo
    assert _resolve("last-order", sender="10036", sender_task=root_card, space=SPACE_T1)["to_session"] == root_lo
    assert _resolve(node_lo, sender="10037", sender_task=child_card)["to_session"] == node_lo
    with pytest.raises(ValueError, match="2 live sessions"):
        _resolve("last-order", sender="10032", space=SPACE_T1, sender_session=_sid())


def test_a_node_s_window_reads_its_own_mail_and_leaves_the_card_notifications_to_the_root():
    """B123: the node window ran without a mailbox, so its Sisters could not reach her; reading
    the workspace's card notifications as well would take them from the root's window. A Last
    Order with no window is the same: without a mailbox, a card's message woke the contact
    session, which is outside the run, in the home folder (2026-11-07)."""
    import ast
    import inspect
    import textwrap

    from misaka.core.network.wiring import network
    from misaka.core.research import node, window
    from misaka.core.wiring import SessionSpec

    for adapter in (node.run_interactive, window.node_session.__wrapped__):
        tree = ast.parse(textwrap.dedent(inspect.getsource(adapter)))
        call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Name) and n.func.id == "role_session_setup")
        flags = {k.arg: k.value.value for k in call.keywords if isinstance(k.value, ast.Constant)}
        assert flags["receive_messages"] is True and flags["receive_notifications"] is False
        assert any(keyword.arg == "node" for keyword in call.keywords)
    spec = SessionSpec(profile_dir="/p", role="last_order", workspace="/w", kind="foreground",
                       sender="last-order", receive_messages=True, receive_notifications=False)
    assert network.part(spec).receive_notifications is False
    assert session_catalog._inbox(spec) == "last-order"
    root = SessionSpec(profile_dir="/p", role="last_order", workspace="/w", kind="foreground",
                       sender="last-order", receive_messages=True)
    assert network.part(root).receive_notifications is True

def test_contact_delivery_inherits_only_its_metered_sender(world, monkeypatch):
    """A child can ask for help without being authorized to speak as the parent card."""
    from misaka.cli import dm
    from misaka.core.platform import budget
    from misaka.core.platform import session as platform_session
    from misaka.core.research import runs

    tid = _running(world)
    run = runs.create(world.board, workspace=world.workspace, question="Check two materials.")
    runs.link_task(world.board,run["id"],tid,kind="research",node=runs.root(world.board,run["id"]),local_id="work")
    world.board.commit()
    assert budget.scope(world.board,tid) == {tid,run["id"]}
    window = _live(world,_sid(),role="last-order",space=SPACE_T1)
    private = messages.send(world.mail, "10032", "Personal question", sender="user")
    with budget.usage_context(CFG["db"], tid, 1, 10900):
        mid = messages.send(world.mail, "10032", "Work question", sender="general-purpose", sender_session=window)
    calls = []

    async def turn(flags, text, cwd, **kw):
        calls.append((text,kw["env"]))
        return {"text":"Noted", "error":None, "timed_out":False, "budget_usage":None}

    monkeypatch.setattr(platform_session,"run_session",turn)
    assert dm.deliver("10032",sender="general-purpose",wait_message=mid)==0
    assert calls[0][1]["MISAKA_USAGE_TASK_ID"]==tid
    assert calls[0][1]["MISAKA_USAGE_GENERATION"]=="1"
    assert calls[0][1]["MISAKA_USAGE_TOKEN_CAP"]=="10900"
    assert calls[0][1]["MISAKA_TRACE_RUN_ID"] == run["id"]
    assert calls[0][1]["MISAKA_TRACE_CARD_ID"] == tid
    assert "Work question" in calls[0][0] and "Personal question" not in calls[0][0]
    assert [m["id"] for m in messages.pending(world.mail,"10032",contact=True)]==[private]
    assert dm.deliver("10032",sender="user",wait_message=private)==0
    assert calls[1][1]["MISAKA_USAGE_TASK_ID"]=="dm:10032"
    assert "Personal question" in calls[1][0] and "Work question" not in calls[1][0]


def test_contact_batches_keep_distinct_workflows_separate(world):
    from misaka.core.platform import budget
    from misaka.core.research import runs

    ids = []
    for question in ["First", "Second"]:
        run = runs.create(world.board, workspace=world.workspace, question=question)
        world.board.commit()
        with budget.usage_context(CFG["db"],run["id"],1,1000):
            ids.append(messages.send(world.mail,"10032",question,sender="last-order"))
    rows=messages.pending(world.mail,"10032",contact=True)
    selected,charge=messages.contact_batch(world.mail,rows,preferred=ids[1])
    assert [m["id"] for m in selected]==[ids[1]] and charge[0]==run["id"]
    assert messages.contact_batch(world.mail,rows,preferred=ids[0])[0][0]["id"]==ids[0]
    assert messages.contact_batch(world.mail,rows,active=None)[0]==[]


def test_contact_default_cap_stays_live_and_histories_are_separate(world, monkeypatch):
    from misaka.cli import dm
    from misaka.core.platform import budget
    from misaka.core.research import runs

    calls = _contact_turns(monkeypatch, None, None, None)
    run = runs.create(world.board, workspace=world.workspace, question="Study alpha")
    world.board.commit()
    monkeypatch.setattr(budget, "default_cap", lambda: 10000)
    with budget.usage_context(CFG["db"], run["id"], 1):
        mid = messages.send(world.mail, "10032", "For research", sender="last-order")
    monkeypatch.setattr(budget, "default_cap", lambda: 20000)
    assert dm.deliver("10032", sender="last-order", wait_message=mid) == 0
    assert calls[0]["env"]["MISAKA_USAGE_TOKEN_CAP"] == ""
    flags = calls[0]["flags"]
    assert f"{run['id']}--contact-10032" in flags[flags.index("--session-dir") + 1]
    assert calls[0]["env"]["MISAKA_TRACE_RUN_ID"] == run["id"]
    assert dm.deliver("10032", message="Personal", sender="user") == 0
    assert "--session" not in calls[1]["flags"]
    with budget.usage_context(CFG["db"], run["id"], 1):
        again = messages.send(world.mail, "10032", "Same research", sender="last-order")
    assert dm.deliver("10032", sender="last-order", wait_message=again) == 0
    assert "--session" in calls[2]["flags"]
    assert dm.contact_session("10032") not in calls[2]["flags"]


def test_wake_targets_exact_message_past_backlog_and_cannot_take_wrong_lease(world, monkeypatch):
    from misaka.cli import dm
    from misaka.core.platform import budget
    from misaka.core.research import runs

    calls = _contact_turns(monkeypatch, None)
    monkeypatch.setattr(messages, "PENDING_BATCH", 2)
    for i in range(4):
        messages.send(world.mail, "10032", str(i), sender="user")
    run = runs.create(world.board, workspace=world.workspace, question="Study alpha")
    world.board.commit()
    with budget.usage_context(CFG["db"], run["id"], 1):
        mid = messages.send(world.mail, "10032", "Over the limit", sender="last-order")
    assert messages.claim(world.mail, [mid], token="other") == {mid}
    assert dm.deliver("10032", sender="last-order", wait_message=mid) == 1
    assert not calls
    messages.unclaim(world.mail, [mid], token="other")
    assert dm.deliver("10032", sender="last-order", wait_message=mid) == 0
    assert calls[0]["env"]["MISAKA_USAGE_TASK_ID"] == run["id"]
    assert _delivered(world, mid)


def test_contact_reply_uses_the_sender_of_this_research(world):
    from misaka.core.platform import budget
    from misaka.core.research import runs

    senders = []
    for name in ["alpha", "beta"]:
        run = runs.create(world.board, workspace=world.workspace, question=name)
        world.board.commit()
        writer = _live(world, _sid(), role="last-order", space=SPACE_T1)
        with budget.usage_context(CFG["db"], run["id"], 1):
            messages.send(world.mail, "10032", name, sender="last-order", sender_session=writer)
        senders.append((run["id"], writer))
    with budget.usage_context(CFG["db"], senders[0][0], 1):
        assert _resolve("last-order", sender="10032", contact=True)["to_session"] == senders[0][1]
    assert _resolve("last-order", sender="10032", contact=True)["to_session"] is None


def test_busy_contact_timeout_requires_real_delivery(world, monkeypatch):
    from misaka.cli import dm

    monkeypatch.setattr(dm, "LIVE_WAIT_SECONDS", 0)
    _live(world, _sid(), role="10036", kind="dm")
    assert dm._left_to_contact("10036", lambda: False) is False

def test_contact_replies_to_a_bot_use_the_recipient_queue(world):
    sender = _live(world, _sid(), role="last-order", kind="dm")
    messages.send(world.mail, "10032", "Hello", sender="last-order", sender_session=sender)
    for addr in [sender, "last-order"]:
        target = _resolve(addr, sender="10032", contact=True)
        assert target["to_addr"] == "last-order"
        assert target["to_session"] is None and target["to_task"] is None


def test_contact_wake_carries_the_current_trace_over_worker_environment(monkeypatch):
    from misaka.core.runtime_trace import trace_scope

    spawned = []
    monkeypatch.setenv("MISAKA_TRACE_RUN_ID", "other")
    monkeypatch.setenv("MISAKA_TRACE_CARD_ID", "other-card")
    monkeypatch.setattr(messages.subprocess, "Popen", lambda argv, **kw: spawned.append(kw))
    with trace_scope("current-run", False):
        messages.wake_contact("10032", 7, sender="last-order")
    env = spawned[0]["env"]
    assert env["MISAKA_TRACE_RUN_ID"] == "current-run"
    assert "MISAKA_TRACE_CARD_ID" not in env
