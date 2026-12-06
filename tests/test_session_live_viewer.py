"""The real Sessions follow loop renders owner snapshots without driving an agent."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from misaka.cli.chat import follow_session
from misaka.core import session_catalog, session_control
from misaka.core.session_manager import SessionManager
from misaka.core.settings_manager import SettingsManager
from misaka.modes.interactive.components.assistant_message import (
    AssistantMessageComponent,
)
from misaka.modes.interactive.conversation import Conversation
from misaka.ui.tui import Container
from misaka.utils.ansi import stripAnsi


class ViewerUI(Container):
    """No terminal, render thread, input source, socket, or session owner."""

    def __init__(self):
        super().__init__()
        self.terminal = SimpleNamespace(rows=40, columns=120)
        self.listener = None
        self.started = self.stopped = False

    def requestRender(self, *_args):
        pass

    def setFocus(self, component):
        component.focused = True

    def addInputListener(self, listener):
        self.listener = listener

        def unsubscribe():
            self.listener = None

        return unsubscribe

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


@pytest.fixture
def viewer(monkeypatch, tmp_path):
    ui = ViewerUI()
    screen = Conversation(ui, SettingsManager.inMemory({"hideThinkingBlock": False}), str(tmp_path))
    owner = {"id": "viewer-session", "instance": "original", "role": "LO",
             "state": "running", "control": str(tmp_path / "owner.sock")}
    monkeypatch.setattr(session_catalog, "owner_record", lambda _path: owner)

    async def next_poll(awaitable, *, timeout):
        awaitable.close()
        await asyncio.sleep(0)
        raise TimeoutError

    monkeypatch.setattr(asyncio, "wait_for", next_poll)
    return screen, tmp_path / "session.jsonl"


def message(text, thinking=""):
    content = ([{"type": "thinking", "thinking": thinking}] if thinking else [])
    content.append({"type": "text", "text": text})
    return {"role": "assistant", "content": content, "timestamp": 0}


def entry(identifier, value):
    return {"type": "message", "id": identifier, "parentId": None, "message": value}


def snapshot(cursor, stream_cursor, entries=None, streaming=None, workflow=None):
    return {
        "id": "viewer-session", "cursor": cursor, "entries": entries,
        "stream_cursor": stream_cursor, "streaming": streaming,
        "workflow": workflow, "state": "running", "paused": False,
        "cwd": "/fixture", "steering": [], "follow_up": [], "error": "",
    }


def assistants(screen):
    return [child for child in screen.chatContainer.children if isinstance(child, AssistantMessageComponent)]


def rendered(screen):
    return stripAnsi("\n".join(screen.chatContainer.render(120)))


def test_partial_tool_call_displays_the_terminal_failure_in_history(viewer):
    screen, _ = viewer
    failed = message("")
    failed.update(stopReason="error", errorMessage="", diagnostics=[
        {"type": "provider_transport_failure", "error": {"name": "ConnectError"}},
        {"type": "provider_request_failure", "error": {"name": "ReadError"}}],
        content=[{"type": "toolCall", "id": "t", "name": "read", "arguments": {"path": "sample.txt"}}])
    screen.updateEntries([entry("a", failed)])
    assert "ReadError" in rendered(screen)
    assert "ConnectError" not in rendered(screen)


@pytest.mark.parametrize("later_message", [None, "user", "assistant"])
async def test_read_only_history_displays_the_last_failure_even_after_compaction(viewer, monkeypatch, later_message):
    screen, path = viewer
    failure = {**message(""), "stopReason": "error", "errorMessage": "You have hit your ChatGPT usage limit."}
    user_turn = {"role": "user", "content": "question", "timestamp": 0}
    records = [
        {"type": "session", "id": "viewer-session", "cwd": str(path.parent)},
        entry("u", user_turn),
        {**entry("failed", failure), "parentId": "u"},
        {"type": "compaction", "id": "compact", "parentId": "failed", "summary": "LCM",
         "firstKeptEntryId": "failed", "tokensBefore": 25000, "contextMessages": [user_turn]},
    ]
    if later_message:
        current = {**message("new turn"), "role": later_message}
        records.append({**entry("current", current), "parentId": "compact"})
    original = "".join(json.dumps(record) + "\n" for record in records)
    path.write_text(original, encoding="utf-8")

    async def close_after_render(waiter, *, timeout):
        waiter.close()
        screen.ui.listener("\x04")

    monkeypatch.setattr(asyncio, "wait_for", close_after_render)
    assert await follow_session(screen, path) == 0
    text = rendered(screen)
    assert ("ChatGPT usage limit" in text) == (later_message is None)
    if later_message is None:
        assert text.index("question") < text.index("ChatGPT usage limit")
    assert path.read_text(encoding="utf-8") == original


async def test_read_only_history_does_not_duplicate_failure_already_kept_in_compaction(viewer, monkeypatch):
    screen, path = viewer
    failure = {
        **message(""),
        "api": "openai-codex-responses",
        "provider": "openai-codex",
        "model": "gpt-5.4",
        "usage": {
            "input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0,
            "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0},
        },
        "stopReason": "error",
        "errorMessage": "You have hit your ChatGPT usage limit.",
    }
    user_turn = {"role": "user", "content": "question", "timestamp": 0}
    records = [
        {"type": "session", "id": "viewer-session", "cwd": str(path.parent)},
        entry("u", user_turn),
        {**entry("failed", failure), "parentId": "u"},
        {"type": "compaction", "id": "compact", "parentId": "failed", "summary": "LCM",
         "firstKeptEntryId": "failed", "tokensBefore": 25000, "contextMessages": [user_turn, failure]},
    ]
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")

    async def close_after_render(waiter, *, timeout):
        waiter.close()
        screen.ui.listener("\x04")

    monkeypatch.setattr(asyncio, "wait_for", close_after_render)
    assert await follow_session(screen, path) == 0
    text = rendered(screen)
    assert text.count("ChatGPT usage limit") == 1
    assert text.index("question") < text.index("ChatGPT usage limit")


def test_session_manager_display_entries_restores_error_without_altering_model_context(tmp_path):
    path = tmp_path / "compacted.jsonl"
    failure = {**message(""), "stopReason": "error", "errorMessage": "You have hit your ChatGPT usage limit."}
    user_turn = {"role": "user", "content": "question", "timestamp": 0}
    records = [
        {"type": "session", "version": 3, "id": "viewer-session", "cwd": str(tmp_path)},
        entry("u", user_turn),
        {**entry("failed", failure), "parentId": "u"},
        {"type": "compaction", "id": "compact", "parentId": "failed", "summary": "LCM",
         "firstKeptEntryId": "failed", "tokensBefore": 25000, "contextMessages": [user_turn]},
    ]
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    manager = SessionManager.open(str(path))
    assert [e["id"] for e in manager.buildContextEntries()] == ["compact"]
    assert [e["id"] for e in manager.buildDisplayEntries()] == ["compact", "failed"]


def test_display_entries_deduplicates_pydantic_message_against_dumped_compaction_dict(tmp_path):
    from misaka.ai.types import AssistantMessage, Usage, UsageCost
    from misaka.ai.utils.diagnostics import (
        AssistantMessageDiagnostic,
        DiagnosticErrorInfo,
    )

    manager = SessionManager.inMemory(str(tmp_path))
    user_turn = {"role": "user", "content": "question", "timestamp": 1}
    manager.appendMessage(user_turn)
    live_failure = AssistantMessage(
        content=[],
        api="openai-codex-responses",
        provider="openai-codex",
        model="gpt-5.4",
        usage=Usage(input=0, output=0, cacheRead=0, cacheWrite=0, totalTokens=0,
                    cost=UsageCost(input=0, output=0, cacheRead=0, cacheWrite=0, total=0)),
        stopReason="error",
        errorMessage="",
        diagnostics=[AssistantMessageDiagnostic(
            type="provider_request_failure", timestamp=2, error=DiagnosticErrorInfo(name="ReadError", message=""),
        )],
        timestamp=2,
    )
    failed_id = manager.appendMessage(live_failure)
    manager.appendCompaction(
        "LCM", failed_id, 25000,
        contextMessages=[user_turn, live_failure.model_dump(mode="json")],
    )
    assert [e["type"] for e in manager.buildDisplayEntries()] == ["compaction"]


async def test_follow_live_thinking_text_commit_and_sanitize(viewer, monkeypatch):
    screen, path = viewer
    history = [entry("u", {"role": "user", "content": "question", "timestamp": 0})]
    final = message("FINAL_ANSWER", "VISIBLE_THOUGHT expanded")
    workflow = {
        "run_id": "run", "node": "root", "depth": 0,
        "run_phase": "final_report", "run_status": "running", "node_phase": "completed",
    }
    calls, live = [], []

    async def request(_owner, operation, **arguments):
        calls.append((operation, arguments))
        assert operation == "snapshot"
        poll = len(calls)
        if poll == 1:
            assert arguments.get("stream_cursor") is None
            return snapshot("history-1", "stream-1", history,
                            message("FIRST_TEXT", "\x1b[31mVISIBLE_THOUGHT\x1b[0m\x00"), workflow)
        if poll == 2:
            assert arguments == {"cursor": "history-1", "stream_cursor": "stream-1"}
            assert screen.entries == history
            live.extend(assistants(screen))
            assert len(live) == 1 and live[0].isStreaming
            assert live[0].lastMessage["content"][0]["thinking"] == "VISIBLE_THOUGHT"
            assert "VISIBLE_THOUGHT" in rendered(screen) and "FIRST_TEXT" in rendered(screen)
            assert "final_report" in screen.headerContainer.children[0].text
            assert "completed" in screen.headerContainer.children[0].text
            return snapshot("history-1", "stream-2", streaming=final, workflow=workflow)
        if poll == 3:
            assert assistants(screen) == live
            assert "FINAL_ANSWER" in rendered(screen) and "expanded" in rendered(screen)
            assert screen.entries == history
            return snapshot("history-1", "stream-2", workflow=workflow)
        if poll == 4:
            assert assistants(screen) == live
            return snapshot("history-2", "stream-3", [*history, entry("a", final)], workflow=workflow)
        assert poll == 5
        committed = assistants(screen)
        assert len(committed) == 1 and committed[0] is not live[0]
        assert not committed[0].isStreaming
        assert rendered(screen).count("FINAL_ANSWER") == 1
        assert screen._liveComponent is None
        screen.ui.listener("\x03")
        return snapshot("history-2", "stream-3", workflow=workflow)

    monkeypatch.setattr(session_control, "request", request)
    assert await follow_session(screen, path, attach=True) == 0
    assert len(calls) == 5 and screen.ui.started and screen.ui.stopped
    assert screen.ui.listener is None and screen._liveComponent is None


async def test_follow_disconnect_clears_live_and_reconnects_without_replaying_input(viewer, monkeypatch):
    screen, path = viewer
    calls = []

    async def request(_owner, operation, **arguments):
        calls.append((operation, arguments))
        assert operation == "snapshot"
        poll = len(calls)
        if poll == 1:
            return snapshot("same-history", "same-stream", [], message("IN_PROGRESS"))
        if poll == 2:
            assert "IN_PROGRESS" in rendered(screen)
            screen.editor.setText("LOCAL_DRAFT")
            raise OSError("fixture disconnect")
        if poll == 3:
            assert arguments["stream_cursor"] is None
            assert screen._liveComponent is None and not assistants(screen)
            assert screen.editor.getText() == "LOCAL_DRAFT"
            return snapshot("same-history", "same-stream", streaming=message("RECONNECTED"))
        assert poll == 4
        assert arguments["stream_cursor"] == "same-stream"
        assert "RECONNECTED" in rendered(screen)
        assert screen.editor.getText() == "LOCAL_DRAFT"
        screen.ui.listener("\x04")
        return snapshot("same-history", "same-stream")

    monkeypatch.setattr(session_control, "request", request)
    assert await follow_session(screen, path, attach=True) == 0
    assert len(calls) == 4
    assert screen._liveComponent is None and not assistants(screen)
    assert screen.ui.stopped and screen.ui.listener is None


@pytest.mark.parametrize("catalog", [False, True])
async def test_replaced_owner_is_verified_before_input_and_keeps_the_draft(viewer, monkeypatch, catalog):
    from misaka.core.research import recovery

    screen, path = viewer
    original = {"id": "viewer-session", "instance": "first", "control": "first.sock", "state": "idle",
                "path": str(path)}
    replacement = {**original, "instance": "second", "control": "second.sock"}
    current = original
    monkeypatch.setattr(session_catalog, "_object" if catalog else "owner_record", lambda _: current)
    polls, inputs = [], []
    history = [entry("new", message("Replacement history"))]

    async def disconnected_notice(saved_path):
        assert str(saved_path) == str(path)
        return "Check the original node window."

    monkeypatch.setattr(recovery, "for_session_file", disconnected_notice)

    async def request(owner, operation, **arguments):
        nonlocal current
        if operation == "input":
            inputs.append((owner["instance"], arguments["text"]))
            if owner == original:
                raise ConnectionError("lost receipt")
            return "Delivered"
        assert operation == "snapshot"
        polls.append(owner["instance"])
        if len(polls) == 1:
            return snapshot("old-cursor", "old-stream", [])
        if len(polls) == 2:
            screen.editor.setText("a separate draft")
            screen.editor.onSubmit("send once")
            await asyncio.sleep(0)
            current = replacement
            raise ValueError("the original owner ended")
        assert owner == replacement
        if len(polls) == 3:
            assert arguments == {"cursor": None, "stream_cursor": None}
            assert inputs == [("first", "send once")]
            assert "lost receipt" in screen.statusContainer.children[0].text
            assert "Check the original node window." in screen.statusContainer.children[0].text
            return snapshot("new-cursor", "new-stream", history)
        assert len(polls) == 4 and screen.entries == history
        assert screen.editor.getText() == "a separate draft"
        assert "lost receipt" in screen.statusContainer.children[0].text
        assert "Check the original node window." not in screen.statusContainer.children[0].text
        screen.editor.onSubmit("send once")
        await asyncio.sleep(0)
        screen.ui.listener("\x04")
        return snapshot("new-cursor", "new-stream")

    monkeypatch.setattr(session_control, "request", request)
    assert await follow_session(screen, path, attach=True, catalog=catalog) == 0
    assert inputs == [("first", "send once"), ("second", "send once")]


async def test_overlapping_inputs_keep_each_unconfirmed_receipt_and_the_draft(viewer, monkeypatch):
    screen, path = viewer
    record = {"id": "viewer-session", "instance": "owner", "control": "pipe", "state": "idle"}
    monkeypatch.setattr(session_catalog, "owner_record", lambda _: record)
    inputs = []
    polls = 0

    async def request(owner, operation, **arguments):
        nonlocal polls
        if operation == "input":
            text = arguments["text"]
            inputs.append(text)
            if text in {"first", "second"} and inputs.count(text) == 1:
                raise ConnectionError("acknowledgement lost")
            return "Delivered"
        polls += 1
        if polls == 2:
            for text in ("first", "second", "third"):
                screen.editor.onSubmit(text)
            screen.editor.setText("unfinished draft")
            await asyncio.sleep(0)
            notice = screen.statusContainer.children[0]
            assert "Input: first" in notice.text and "Input: second" in notice.text
            screen.editor.onSubmit("first")
            await asyncio.sleep(0)
            assert "Input: second" in notice.text and "Input: first" not in notice.text
            assert screen.editor.getText() == "unfinished draft"
            screen.ui.listener("\x04")
        return snapshot("saved", "stream")

    monkeypatch.setattr(session_control, "request", request)
    assert await follow_session(screen, path, attach=True) == 0
    assert inputs == ["first", "second", "third", "first"]


@pytest.mark.parametrize("foreign_id_in", ["record", "snapshot"])
async def test_attach_cannot_send_to_an_unverified_replacement(viewer, monkeypatch, foreign_id_in):
    screen, path = viewer
    original = {"id": "viewer-session", "instance": "first", "control": "first.sock", "state": "idle"}
    current = original
    inputs, replacement_reads = [], []
    monkeypatch.setattr(session_catalog, "owner_record", lambda _: current)

    async def request(owner, operation, **_arguments):
        if operation == "input":
            inputs.append(owner["instance"])
            return "Delivered"
        if owner == original and current != original:
            raise ValueError("the original owner ended")
        if owner != original:
            replacement_reads.append(owner["instance"])
            return {**snapshot(2, 2, [entry("other", message("Other session"))]), "id": "other"}
        return snapshot(1, 1, [])

    polls = 0

    async def next_poll(waiter, *, timeout):
        nonlocal current, polls
        waiter.close()
        polls += 1
        if polls == 1:
            current = {**original, "instance": "second", "control": "second.sock",
                       "id": "other" if foreign_id_in == "record" else original["id"]}
        if polls == 3:
            screen.editor.onSubmit("keep as draft")
            await asyncio.sleep(0)
            screen.ui.listener("\x04")
        raise TimeoutError

    monkeypatch.setattr(session_control, "request", request)
    monkeypatch.setattr(asyncio, "wait_for", next_poll)
    assert await follow_session(screen, path, attach=True) == 0
    assert replacement_reads == ([] if foreign_id_in == "record" else ["second"])
    assert inputs == [] and screen.editor.getText() == "keep as draft"
    assert "Other session" not in rendered(screen)


async def test_attach_rejects_a_record_for_another_saved_transcript(viewer, monkeypatch):
    screen, path = viewer
    path.write_text(json.dumps({"type": "session", "id": "another-session", "cwd": str(path.parent)}) + "\n",
                    encoding="utf-8")

    async def unexpected_request(*_args, **_kwargs):
        pytest.fail("sent a request to the owner of a different saved session")

    monkeypatch.setattr(session_control, "request", unexpected_request)
    with pytest.raises(ValueError, match="original session"):
        await follow_session(screen, path, attach=True)


async def test_panel_selection_is_pinned_even_before_first_snapshot(viewer):
    from misaka.cli import app

    screen, path = viewer
    args = app._parser().parse_args(["chat", "--attach", "--session", str(path), "--expect-session-id", "old-id"])
    with pytest.raises(ValueError, match="original session"):
        await follow_session(screen, path, attach=True, expect_session_id=args.expect_session_id)


async def test_saved_node_shows_recovery_next_to_its_history_without_rechecking_every_poll(viewer, monkeypatch):
    from misaka.core.research import recovery

    screen, path = viewer
    records = [{"type": "session", "id": "saved-node", "cwd": str(path.parent)},
               entry("a", message("The saved plan"))]
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    reads, polls = [], 0
    hint = "Return to the root conversation. Run /research resume r_example"

    async def recovery_for_session(transcript):
        reads.append(transcript)
        return hint, True

    async def next_poll(waiter, *, timeout):
        nonlocal polls
        waiter.close()
        polls += 1
        if polls == 2:
            assert "The saved plan" in rendered(screen)
            assert hint in stripAnsi("\n".join(screen.statusContainer.render(150)))
            assert not screen.editorContainer.children
            screen.ui.listener("\x04")
        raise TimeoutError

    monkeypatch.setattr(recovery, "observe_session_file", recovery_for_session)
    monkeypatch.setattr(asyncio, "wait_for", next_poll)
    assert await follow_session(screen, path) == 0
    assert reads == [path]


@pytest.mark.parametrize("append_history", [False, True])
async def test_saved_node_withdraws_its_hint_after_recovery(viewer, monkeypatch, append_history):
    from misaka.cli import chat
    from misaka.core.research import recovery

    screen, path = viewer
    records = [{"type": "session", "id": "saved-node", "cwd": str(path.parent)},
               entry("a", message("Saved plan"))]
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    now, polls = 30.0, 0
    pending = True
    reads = []

    async def recovery_for_session(transcript):
        reads.append(transcript)
        return ("Run /research resume r_example" if pending else None), True

    async def next_poll(waiter, *, timeout):
        nonlocal now, pending, polls
        waiter.close()
        polls += 1
        visible = stripAnsi("\n".join(screen.statusContainer.render(150)))
        if polls == 1:
            assert "/research resume" in visible
            pending = False
            if append_history:
                with path.open("a", encoding="utf-8") as saved:
                    saved.write(json.dumps({**entry("b", message("Recovered conversation")), "parentId": "a"}) + "\n")
        elif polls == 2:
            now += 30
        elif polls == 3:
            assert "/research resume" not in visible
            assert "Saved plan" in rendered(screen)
            assert not screen.editorContainer.children
            screen.ui.listener("\x04")
        raise TimeoutError

    monkeypatch.setattr(chat, "monotonic", lambda: now, raising=False)
    monkeypatch.setattr(recovery, "observe_session_file", recovery_for_session)
    monkeypatch.setattr(asyncio, "wait_for", next_poll)
    assert await follow_session(screen, path) == 0
    assert len(reads) == 2


async def test_input_with_a_lost_receipt_is_delivered_once_across_real_owner_replacement(tmp_path, monkeypatch):
    manager = SessionManager.inMemory(cwd=str(tmp_path))
    catalog_file = tmp_path / "catalog.json"
    screen = Conversation(ViewerUI(), SettingsManager.inMemory({}), str(tmp_path))
    deliveries, controls = [], []

    async def start_owner(instance):
        session = SimpleNamespace(sessionManager=manager, sessionId=manager.sessionId, isIdle=True,
                                  getSteeringMessages=list, getFollowUpMessages=list,
                                  state=SimpleNamespace(streamingMessage=None),
                                  subscribe=lambda _callback: lambda: None)
        catalog = SimpleNamespace(record=catalog_file, instance=instance, spec=None)
        control = session_control.SessionControl(session, catalog)
        controls.append(control)
        await control.start()

        async def accept(text, preflight):
            deliveries.append((instance, text))
            preflight("accepted")

        control.on_input = accept
        session_catalog._write(catalog_file, {"id": manager.sessionId, "instance": instance, "role": instance,
                                              "control": control.path, "state": "idle"})
        return control

    transport = session_control.request

    async def lose_first_receipt(record, operation, **arguments):
        result = await transport(record, operation, **arguments)
        if record["instance"] == "first" and operation == "input":
            raise ConnectionError("receipt lost after acceptance")
        return result

    monkeypatch.setattr(session_control, "request", lose_first_receipt)
    await start_owner("first")
    task = asyncio.create_task(follow_session(screen, catalog_file, catalog=True, attach=True))

    async def until(predicate):
        async with asyncio.timeout(10):
            while not predicate():
                if task.done():
                    await task
                await asyncio.sleep(.01)

    try:
        await until(lambda: screen.ui.started)
        screen.editor.onSubmit("first message")
        await until(lambda: "receipt lost after acceptance" in screen.statusContainer.children[0].text)
        assert screen.editor.getText() == "first message"
        controls[0].close()
        await start_owner("second")
        await until(lambda: "second · session idle" in screen.headerContainer.children[0].text)
        assert screen.editor.getText() == "first message"
        assert deliveries == [("first", "first message")]
        screen.editor.onSubmit("explicit next message")
        await until(lambda: ("second", "explicit next message") in deliveries)
        assert deliveries == [("first", "first message"), ("second", "explicit next message")]
        screen.ui.listener("\x04")
        assert await task == 0
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        for control in controls:
            control.close()


async def test_read_only_node_viewer_discovers_recovery_hint_after_late_crash(tmp_path, monkeypatch):
    from misaka.cli import chat
    from misaka.core.research import recovery

    node_dir = tmp_path / "r_1234abcd--node-b_5678ef01"
    node_dir.mkdir()
    path = node_dir / "node.jsonl"
    records = [{"type": "session", "id": "live-then-crashed", "cwd": str(tmp_path)},
               entry("a", message("Pending plan"))]
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    screen = Conversation(ViewerUI(), SettingsManager.inMemory({}), str(tmp_path))
    now, polls = 10.0, 0
    crashed = False

    async def recovery_for_session(_transcript):
        return ("Run /research resume r_1234abcd" if crashed else None), True

    async def next_poll(waiter, *, timeout):
        nonlocal now, crashed, polls
        waiter.close()
        polls += 1
        visible = stripAnsi("\n".join(screen.statusContainer.render(150)))
        if polls == 1:
            assert "/research resume" not in visible
            crashed = True
            now += 10.0
        elif polls == 2:
            assert "/research resume r_1234abcd" in visible
            screen.ui.listener("\x04")
        raise TimeoutError

    monkeypatch.setattr(chat, "monotonic", lambda: now, raising=False)
    monkeypatch.setattr(recovery, "observe_session_file", recovery_for_session)
    monkeypatch.setattr(asyncio, "wait_for", next_poll)
    assert await follow_session(screen, path) == 0


async def test_attach_viewer_discovers_delayed_recovery_hint_and_clears_old_success_receipt(tmp_path, monkeypatch):
    from misaka.cli import chat
    from misaka.core.research import recovery

    manager = SessionManager.inMemory(cwd=str(tmp_path))
    transcript = tmp_path / "node.jsonl"
    transcript.write_text(json.dumps({"type": "session", "id": manager.sessionId, "cwd": str(tmp_path)}) + "\n",
                          encoding="utf-8")
    catalog_file = tmp_path / "catalog.json"
    screen = Conversation(ViewerUI(), SettingsManager.inMemory({}), str(tmp_path))
    controls = []
    now = 100.0
    driver_dead = False

    async def start_owner(instance):
        session = SimpleNamespace(sessionManager=manager, sessionId=manager.sessionId, isIdle=True,
                                  getSteeringMessages=list, getFollowUpMessages=list,
                                  state=SimpleNamespace(streamingMessage=None),
                                  subscribe=lambda _callback: lambda: None)
        catalog = SimpleNamespace(record=catalog_file, instance=instance, spec=None)
        control = session_control.SessionControl(session, catalog)
        controls.append(control)
        await control.start()

        async def accept(_text, preflight):
            preflight("accepted")

        control.on_input = accept
        session_catalog._write(catalog_file, {"id": manager.sessionId, "instance": instance, "role": instance,
                                              "path": str(transcript), "control": control.path, "state": "idle"})
        return control

    async def recovery_for_session(_path):
        return "Run /research resume r_delayed" if driver_dead else None

    monkeypatch.setattr(chat, "monotonic", lambda: now, raising=False)
    monkeypatch.setattr(recovery, "for_session_file", recovery_for_session)
    await start_owner("first")
    task = asyncio.create_task(follow_session(screen, catalog_file, catalog=True, attach=True))

    async def until(predicate):
        async with asyncio.timeout(10):
            while not predicate():
                if task.done():
                    await task
                await asyncio.sleep(.01)

    try:
        await until(lambda: screen.ui.started)
        screen.editor.onSubmit("hello")
        await until(lambda: "Delivered to the original session" in screen.statusContainer.children[0].text)
        controls[0].close()
        await until(lambda: "Session unavailable" in screen.statusContainer.children[0].text)
        assert "Delivered to the original session" not in screen.statusContainer.children[0].text
        driver_dead = True
        now += 10.0
        await until(lambda: "/research resume r_delayed" in screen.statusContainer.children[0].text)
        await start_owner("second")
        await until(lambda: "second · session idle" in screen.headerContainer.children[0].text)
        assert "Delivered to the original session" not in screen.statusContainer.children[0].text
        assert "/research resume r_delayed" not in screen.statusContainer.children[0].text
        screen.ui.listener("\x04")
        assert await task == 0
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        for control in controls:
            control.close()


async def test_disconnected_attach_does_not_reread_unchanged_transcript(viewer, monkeypatch):
    from misaka.cli import chat
    from misaka.core.research import recovery

    screen, path = viewer
    records = [{"type": "session", "id": "viewer-session", "cwd": str(path.parent)},
               entry("a", message("Saved reply"))]
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    owner = {"id": "viewer-session", "instance": "inst-1", "control": "dead.sock", "state": "idle", "path": str(path)}
    monkeypatch.setattr(session_catalog, "owner_record", lambda _p: owner)

    async def fail_request(_owner, _op, **_kwargs):
        raise ConnectionRefusedError("owner gone")

    async def no_hint(_path):
        return None

    reads = 0
    real_read = chat.read_session_snapshot

    def counted_read(p):
        nonlocal reads
        reads += 1
        return real_read(p)

    polls = 0

    async def next_poll(waiter, *, timeout):
        nonlocal polls
        waiter.close()
        polls += 1
        if polls >= 4:
            screen.ui.listener("\x04")
        raise TimeoutError

    monkeypatch.setattr(session_control, "request", fail_request)
    monkeypatch.setattr(recovery, "for_session_file", no_hint)
    monkeypatch.setattr(chat, "read_session_snapshot", counted_read)
    monkeypatch.setattr(asyncio, "wait_for", next_poll)

    assert await follow_session(screen, path, attach=True) == 0
    assert polls == 4
    assert reads == 1


async def test_attach_rejects_owner_record_without_instance(tmp_path, monkeypatch):
    path = tmp_path / "node.jsonl"
    path.write_text(json.dumps({"type": "session", "id": "s1", "cwd": str(tmp_path)}) + "\n", encoding="utf-8")
    screen = Conversation(ViewerUI(), SettingsManager.inMemory({}), str(tmp_path))
    monkeypatch.setattr(
        session_catalog, "owner_record",
        lambda _p: {"id": "s1", "control": "live.sock", "state": "idle"},
    )
    with pytest.raises(ValueError, match="no live input endpoint"):
        await follow_session(screen, path, attach=True)
    assert getattr(screen, "editor", None) is None
