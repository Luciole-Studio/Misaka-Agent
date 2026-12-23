"""Attach a terminal to the owning AgentSession, never a second session writer.

The catalog locates this local socket. Commands are fenced by the session and
runtime instance; disconnecting a client does not cancel an accepted input.
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path
from weakref import WeakValueDictionary

from misaka.utils import local_socket
from misaka.utils.values import read_field

# A reopening window can ask its own controller for a read-only view, including
# on Windows hosts where it cannot open a second handle to its own named pipe.
_LOCAL_CONTROLS = WeakValueDictionary()


def for_session(session):
    return next((part.control for part in session.moments.parts
                 if getattr(part, "control", None) is not None), None)


async def wait_for_session(session):
    control = for_session(session) if session is not None else None
    if control is not None:
        await control.wait()


async def request(record, operation, **arguments):
    """One command/ack, without retries: an uncertain write must not be sent twice."""
    async with asyncio.timeout(10):
        command = {"session": record["id"], "instance": record["instance"], "operation": operation, **arguments}
        if operation in {"probe", "snapshot"} and record.get("pid", os.getpid()) == os.getpid():
            owner = _LOCAL_CONTROLS.get((os.getpid(), asyncio.get_running_loop(), record["control"]))
            if owner is not None and owner.catalog is not None:
                return await owner._local_read(record, command)
        reader, writer = await local_socket.open_connection(record["control"], limit=1024 * 1024)
        try:
            writer.write((json.dumps(command) + "\n").encode())
            await writer.drain()
            line = await reader.read()
            if not line:
                raise ConnectionError("The original session disconnected; delivery is unconfirmed. Do not resend automatically.")
            reply = json.loads(line)
            if not reply["ok"]:
                raise ValueError(reply["error"])
            return reply["result"]
        finally:
            writer.close()
            await writer.wait_closed()


class SessionControl:
    def __init__(self, session, catalog):
        self.session, self.catalog = session, catalog
        self.server = self.directory = None
        self.path = None
        self._local_key = self._control_marker = None
        self.accepting = True
        self.paused = False
        self.error = ""
        self.inputs = set()
        self.connections = set()
        self.ingress = asyncio.Lock()
        self.on_input = None
        self.on_research_decision = None
        # A host may fence controls to one running turn and reserve its input
        # channel for commands checked against a separate durable ledger.
        self.current_turn_id = None
        self.abort_requested = asyncio.Event()
        self.allow_input = True
        self.describe = dict
        self.check_active = lambda: None
        self._stream_revision = 0
        self._unsubscribe_stream = None

    def _stream_event(self, event):
        if read_field(event, "type") in {"message_start", "message_update", "message_end", "agent_end"}:
            self._stream_revision += 1

    async def start(self):
        if self.server is not None:
            return
        self.accepting, self.paused = True, False
        from misaka.core.session_catalog import _CONTROL_PARENT

        self.directory = tempfile.TemporaryDirectory(prefix="misaka-session-", dir=_CONTROL_PARENT)
        self.path = str(Path(self.directory.name) / "control.sock")
        self.server = await local_socket.start_server(self._serve, self.path, limit=1024 * 1024)
        os.chmod(self.path, 0o600)
        self._unsubscribe_stream = self.session.subscribe(self._stream_event)
        self._control_marker = local_socket.identity(self.path)
        self._local_key = (os.getpid(), asyncio.get_running_loop(), self.path)
        _LOCAL_CONTROLS[self._local_key] = self

    def close(self):
        self.accepting = False
        if self._local_key is not None:
            _LOCAL_CONTROLS.pop(self._local_key, None)
            self._local_key = self._control_marker = None
        if self._unsubscribe_stream is not None:
            self._unsubscribe_stream()
            self._unsubscribe_stream = None
        if self.server is not None:
            self.server.close()
            self.server = None
        for task in (*self.connections, *self.inputs):
            task.cancel()
        if self.directory is not None:
            self.directory.cleanup()
            self.directory = None

    async def wait(self):
        """Pause at a request/tool/workflow boundary, not halfway through a write.

        An in-flight request/tool may finish. Abort and shutdown still release
        the boundary; pausing never holds a database transaction or freezes a PID.
        """
        while self.paused and self.accepting:
            self.check_active()
            signal = self.session.agent.signal
            if signal is not None and signal.aborted:
                return
            await asyncio.sleep(.1)

    def _owns(self, command):
        from misaka.core.session_catalog import _object

        record = _object(self.catalog.record or "")
        return (command.get("session") == self.session.sessionId
                and command.get("instance") == self.catalog.instance
                and record.get("instance") == self.catalog.instance
                and record.get("id") == self.session.sessionId)

    def _check_input_owner(self):
        self.check_active()
        if self.catalog.spec is not None and self.catalog.spec.task_id:
            from misaka.core.network.todo import TodoPart

            card = next((part for part in self.session.moments.parts if isinstance(part, TodoPart)
                         and part.task_id == self.catalog.spec.task_id), None)
            if card is None or card._owned_row() is None:
                raise ValueError("This card execution no longer holds its original claim; open the current owner from Sessions.")

    async def _local_read(self, record, command):
        from misaka.core.session_manager import _dump_json

        if (self.server is None or command["operation"] not in {"probe", "snapshot"}
                or record.get("pid") != getattr(self.catalog, "pid", None)
                or record.get("identity") != getattr(self.catalog, "identity", None)
                or local_socket.identity(self.path) != self._control_marker):
            raise ValueError("The active control owner changed. Refresh the session.")
        # Serialize both sides as in _serve so previews never alias live branch data.
        try:
            result = await self._dispatch(json.loads(json.dumps(command)))
            return json.loads(_dump_json(result))
        except Exception as error:
            raise ValueError(str(error) or "The session owner could not be verified.") from error

    async def _dispatch(self, command):
        if not isinstance(command, dict) or not self._owns(command):
            raise ValueError("The original session changed owners or ended; reopen it from Sessions.")
        self.check_active()
        return await self._execute(command)

    async def _serve(self, reader, writer):
        from misaka.core.session_manager import _dump_json

        task = asyncio.current_task()
        self.connections.add(task)
        try:
            try:
                async with asyncio.timeout(10):
                    command = json.loads(await reader.readline())
                    result = await self._dispatch(command)
                reply = {"ok": True, "result": result}
            except Exception as error:  # noqa: BLE001 - send a command error, not a silent dropped input
                reply = {"ok": False, "error": str(error) or "Delivery unconfirmed: owner timed out; do not resend automatically."}
            writer.write((_dump_json(reply) + "\n").encode())
            await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            self.connections.discard(task)
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    async def _execute(self, command):
        operation = command.get("operation")
        if operation == "probe":
            # _dispatch already fenced this request by session, catalog instance and active workflow owner.
            capabilities = ["snapshot", "pause", "resume"]
            if self.allow_input:
                capabilities.append("input")
            if self.current_turn_id:
                capabilities.append("abort_current")
            if self.on_research_decision is not None:
                capabilities.append("research_decision")
            return {"id": self.session.sessionId, "instance": self.catalog.instance, "accepting": self.accepting,
                    "capabilities": capabilities,
                    "workflow": self.describe()}
        if operation == "snapshot":
            manager = self.session.sessionManager
            cursor = [manager.getLeafId(), len(manager.getEntries())]
            streaming = self.session.state.streamingMessage
            if read_field(streaming, "role") != "assistant":
                streaming = None
            stream_cursor = [self.session.sessionId, *cursor, self._stream_revision, streaming is not None]
            return {"id": self.session.sessionId, "cwd": manager.getCwd(),
                    "state": "idle" if self.session.isIdle else "working", "paused": self.paused,
                    "error": self.error, "workflow": self.describe(), "cursor": cursor,
                    "steering": self.session.getSteeringMessages(), "follow_up": self.session.getFollowUpMessages(),
                    "stream_cursor": stream_cursor,
                    "streaming": streaming if command.get("stream_cursor") != stream_cursor else None,
                    "entries": (getattr(manager, "buildDisplayEntries", manager.buildContextEntries)()
                                if command.get("cursor") != cursor else None)}
        if not self.accepting:
            raise ValueError("The original owner is finishing; no further input is accepted.")
        self._check_input_owner()
        if operation == "research_decision" and self.on_research_decision is not None:
            async with self.ingress:
                if not self.accepting or not self._owns(command):
                    raise ValueError("Research session owner changed.")
                self._check_input_owner()
                return await self.on_research_decision(command)
        if (operation in {"pause", "resume", "abort_current"} and self.current_turn_id is not None
                and command.get("turnId") != self.current_turn_id):
            raise ValueError("The current turn changed. Refresh the session.")
        if operation == "abort_current":
            if not self.current_turn_id:
                raise ValueError("No cancellable turn is running.")
            self.paused = False
            self.abort_requested.set()
            await self.session.abort()
            return "The current turn stopped."
        if operation == "input" and not self.allow_input:
            raise ValueError("This session accepts input only through its owning service.")
        if operation in {"pause", "resume"}:
            self.paused = operation == "pause"
            self.catalog.refresh()
            return "Pause requested: current request/tool may finish; new work waits." if self.paused else "Resumed."
        if operation != "input":
            raise ValueError(f"Unknown session operation: {operation}")
        text = command.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Enter a message for this session.")
        async with self.ingress:
            if not self.accepting or not self._owns(command):
                raise ValueError("The original session ended before accepting this input.")
            self._check_input_owner()
            accepted = asyncio.get_running_loop().create_future()
            accepted.add_done_callback(lambda result: result.exception() if not result.cancelled() else None)

            def preflight(disposition):
                if not accepted.done():
                    accepted.set_result(bool(disposition))

            async def deliver():
                try:
                    if self.on_input is not None:
                        await self.on_input(text, preflight)
                    else:
                        await self.session.prompt(text, {"streamingBehavior": "steer", "preflightResult": preflight})
                except Exception as error:  # noqa: BLE001 - failed background turns must remain visible
                    self.error = str(error)
                    if not accepted.done():
                        accepted.set_exception(error)
                finally:
                    preflight(False)

            self.error = ""
            task = asyncio.create_task(deliver())
            self.inputs.add(task)
            task.add_done_callback(self.inputs.discard)
            if not await asyncio.shield(accepted):
                raise ValueError(self.error or "The session did not accept the input.")
        return "Delivered to the original session; its reply appears below once its turn runs."
