"""Drive all phases through a node's original AgentSession, in its owning event loop."""
from __future__ import annotations

import asyncio
import os
from contextlib import ExitStack, asynccontextmanager

from misaka.ai.utils._output_limit import output_limit_error
from misaka.config import home
from misaka.core.network import worker
from misaka.core.platform import budget
from misaka.core.research.report import DRAFT_CONTRACT, FINAL_CONTRACT
from misaka.core.session_control import for_session, wait_for_session
from misaka.utils.async_lifecycle import settle
from misaka.utils.values import read_field

LENGTH_CONTINUATION_OUTPUT_LIMIT = (
    "[System: Your previous response was truncated by the output length limit. Continue exactly "
    "where you left off. Do not restart or repeat prior text. Finish the answer directly.]"
)
LENGTH_CONTINUATION_LIMIT = 4
MIN_CONTINUATION_HEADROOM = 512


def join_truncated_parts(parts):
    """Hermes ``_join_truncated_parts`` for replies cut at the output cap: a newline goes between
    two pieces only where neither side already has whitespace. (Its overlap trimming is for
    streams cut by a network error, which never reach this path.)"""
    joined = ""
    for part in parts:
        if joined and not joined[-1].isspace() and part and not part[0].isspace():
            joined += "\n"
        joined += part
    return joined


def _prompt_filled_window(session, message):
    """``(prompt_tokens, context_window)`` when the cut reply's own prompt left less than
    ``MIN_CONTINUATION_HEADROOM`` in the window; None (keep continuing) when either is unknown."""
    window = read_field(getattr(session, "model", None), "contextWindow") or 0
    usage = read_field(message, "usage")
    prompt = sum(read_field(usage, name) or 0 for name in ("input", "cacheRead", "cacheWrite")) if usage else 0
    return (prompt, window) if window and prompt and window - prompt < MIN_CONTINUATION_HEADROOM else None


def node_description(con, node_id):
    """Keep run-wide progress distinct from the current node's lifecycle."""
    from misaka.core.research import runs

    node = runs.node(con, node_id)
    run = runs.get(con, node["run_id"])
    return {"run_id": run["id"], "node": node["id"], "depth": node["depth"],
            "run_phase": run["phase"], "run_status": run["status"], "node_phase": node["status"]}


def _listening(con, run, node):
    """The catalog record of the live session a node's Last Order is running in, or None."""
    from misaka.core import session_catalog
    from misaka.core.research import planner

    path = planner.lo_session_file(run, node)
    record = session_catalog.owner_record(path) if path else {}
    live = session_catalog.live_session(record.get("id")) if record.get("control") else None
    return live if live and live.get("control") else None


async def tell(con, run, text, *, node_id=None):
    """Say something to a node's Last Order while the run goes on -- the root's when no node is
    named -- as if it were typed in her window: through the input socket every live session opens
    (``misaka chat --attach``), a steer while she is mid-turn, a turn of its own while she waits on
    her cards. Returns the session file her answer is written to. Raises ValueError naming who can
    hear when the node named cannot."""
    from misaka.core.research import runs
    from misaka.core.session_control import request

    text = (text or "").strip()
    if not text:
        raise ValueError("Say what to tell the run.")
    every = runs.nodes(con, run["id"])
    node = next((row for row in every if (row["id"] == node_id if node_id else runs.is_root(row))), None)
    listening = [(row, _listening(con, run, row)) for row in every]
    listening = [(row, record) for row, record in listening if record]
    who = "; ".join(f"{row['id']} (depth {row['depth']}): {' '.join(row['question'].split())[:60]}"
                    for row, _record in listening) or "none"
    if node is None:
        raise ValueError(f"Research run {run['id']} has no node {node_id}. Listening now: {who}")
    record = next((record for row, record in listening if row["id"] == node["id"]), None)
    if record is None:
        raise ValueError(f"The Last Order of node {node['id']} is not running now ({node['status']}). "
                         f"Listening now: {who}")
    try:
        await request(record, "input", text=text)
    except (OSError, KeyError, TimeoutError) as error:
        raise ValueError(f"Delivery to node {node['id']} is unconfirmed: {error or 'no answer'}. "
                         "Not sent again automatically.") from error
    return record.get("path")


class WindowLO:
    """The synchronous planner calls back onto the window's own event loop and session.

    Root reuses its chat window or owns a headless session through final adjudication (and every
    reconciliation of the graph); every other node's Last Order owns a resident session in its
    isolated node process. Closing cancels pending callbacks too:
    cancelling asyncio.to_thread alone does not stop its thread.
    """

    def __init__(self, session, check_active, *, describe, headless=False):
        self.session = session
        self.session_file = session.sessionManager.sessionFile
        self.loop = asyncio.get_running_loop()
        self.check_active = check_active
        self.pending = set()
        self.closed = False
        self.turn_lock = asyncio.Lock()
        self.headless = headless
        from misaka.core.network.wiring.capabilities import SisterCapabilitiesPart

        self.publisher = next((part for part in session.moments.parts
                               if isinstance(part, SisterCapabilitiesPart)), None)
        if self.publisher is None:
            raise RuntimeError("Research requires the coordinator's system-prompt capability catalog.")
        self.mode = ExitStack()
        self.mode.enter_context(self.publisher.snapshot())
        control = for_session(session)
        if control is not None:
            previous = control.describe

            def restore_description():
                if control.describe is describe:
                    control.describe = previous

            self.mode.callback(restore_description)
            control.describe = describe

    def run_llm_json(self, _profile, prompt, _provider, _model, **options):
        return asyncio.run_coroutine_threadsafe(self._turn(prompt, options), self.loop).result()

    async def close(self):
        self.closed = True
        pending = list(self.pending)
        for task in pending:
            task.cancel()
        try:
            await asyncio.gather(*pending, return_exceptions=True)
        finally:
            self.mode.close()

    async def _turn(self, prompt, options):
        if self.closed:
            raise InterruptedError("Research window driver closed.")
        task = asyncio.create_task(self._execute(prompt, options))
        self.pending.add(task)
        try:
            while True:
                self.check_active()
                done, _ = await asyncio.wait({task}, timeout=0.2)
                if done:
                    return await task
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.pending.discard(task)

    async def _execute(self, prompt, options, *, preflight=None):
        if preflight is None:
            await wait_for_session(self.session)
        async with self.turn_lock:
            return await self._execute_turn(prompt, options, preflight=preflight)

    async def _execute_turn(self, prompt, options, *, preflight=None):
        session = self.session
        while not session.isIdle:
            await session.waitForIdle()
        self.check_active()
        if session.sessionManager.sessionFile != self.session_file:
            raise RuntimeError("Research window changed conversation; resume in the intended session.")
        if os.path.realpath(options["session_dir"]) != os.path.realpath(os.path.dirname(self.session_file)):
            raise RuntimeError("A research call was routed to a different node's session.")
        if worker.over_cap(options.get("usage_db"), options.get("usage_task_id"), options.get("usage_token_cap")):
            return None, "", f"{budget.EXHAUSTED_MESSAGE}: this research run stops here until the cap is raised."
        definitions = list(options.get("extra_tools", ()))
        scope = ExitStack()
        guard_hooks = None
        answer, error, final = None, None, None

        def observe(event):
            nonlocal answer, error, final
            if read_field(event, "type") != "message_end":
                return
            message = read_field(event, "message")
            if read_field(message, "role") != "assistant":
                return
            if answer is None:
                final = message
            stop = read_field(message, "stopReason")
            if stop in {"error", "aborted", "length"} and answer is None:
                from misaka.ai.utils.diagnostics import displayedRequestError

                error = (
                    displayedRequestError(message, f"request {stop}")
                    if stop == "error"
                    else read_field(message, "errorMessage") or (
                        output_limit_error(message) if stop == "length" else f"request {stop}"
                    )
                )
            elif stop == "stop" and answer is None:
                answer = "".join(read_field(part, "text", "") for part in read_field(message, "content", [])
                                 if read_field(part, "type") == "text")
                error = None

        unsubscribe = session.subscribe(observe)
        try:
            from misaka.core.research.planner import session_tools
            names = [*session_tools(self), *(tool.name for tool in definitions)]
            scope.enter_context(session.toolScope(names))
            scope.enter_context(self.publisher.snapshot(options.get("sister_catalog")))
            session.registerCustomTools(definitions)
            from misaka.core.research.planner import OPTIONAL_MATERIAL_TOOLS
            missing = set(names) - set(session.getActiveToolNames()) - set(OPTIONAL_MATERIAL_TOOLS)
            if missing:
                raise RuntimeError(f"The window is missing research tools: {', '.join(sorted(missing))}")
            if self.headless and not hasattr(session.agent, "_misaka_guards"):
                from misaka.agent.guards import install_guards
                from misaka.core.platform import metering
                from misaka.core.platform.vocabulary import NO_PROGRESS_VOCABULARY

                guard_hooks = (session.agent.finishTurn, session.agent.prepareNextTurnWithContext)
                install_guards(session, metering.allowance, no_progress_vocabulary=NO_PROGRESS_VOCABULARY)
            with budget.usage_context(options.get("usage_db"), options.get("usage_task_id"),
                                      options.get("usage_generation"), options.get("usage_token_cap")):
                from misaka.core.moments import TURN

                async def send(text):
                    await session.sendCustomMessage(
                        {"customType": "research-phase", "display": True, "content": text,
                         "details": {"run_id": options.get("usage_task_id"), TURN: True,
                                     "stage": "adjudication_draft" if text.startswith((DRAFT_CONTRACT, FINAL_CONTRACT)) else None}},
                        {"triggerTurn": True})

                if preflight is not None:
                    await session.prompt(prompt, {"streamingBehavior": "steer", "preflightResult": preflight})
                else:
                    await send(prompt)
                fragments = []
                while (options.get("continue_truncated") and answer is None and final is not None
                       and read_field(final, "stopReason") == "length"
                       and not any(read_field(part, "type") == "toolCall" for part in read_field(final, "content", []))):
                    text = "".join(read_field(part, "text", "") for part in read_field(final, "content", [])
                                   if read_field(part, "type") == "text")
                    if not text:
                        break
                    fragments.append(text)
                    if len(fragments) >= LENGTH_CONTINUATION_LIMIT:
                        error = (f"Response remained truncated after {LENGTH_CONTINUATION_LIMIT} continuation "
                                 f"attempts: {error}")
                        break
                    filled = _prompt_filled_window(session, final)
                    if filled is not None:
                        error = f"Prompt used {filled[0]} of {filled[1]} context tokens; no room to answer: {error}"
                        break
                    self.check_active()
                    error, final = None, None
                    await send(LENGTH_CONTINUATION_OUTPUT_LIMIT)
                if answer is not None and fragments:
                    answer = join_truncated_parts([*fragments, answer])
            self.check_active()
            return None, answer or "", error or (None if answer is not None else "no completed research response")
        finally:
            unsubscribe()
            if guard_hooks is not None:
                session.agent.finishTurn, session.agent.prepareNextTurnWithContext = guard_hooks
                del session.agent._misaka_guards
            try:
                session.unregisterCustomTools(definitions)
            finally:
                scope.close()


@asynccontextmanager
async def reserve_saved_root(con, run, path, session, *, resume, adopt_here):
    """Hold the original transcript before a Research driver can claim its lease."""
    from misaka.core.research import recovery, runs
    from misaka.core.session_manager import SessionManager
    from misaka.core.session_write_lock import (
        SessionWriteConflictError,
        SessionWriteLock,
    )

    if not path:
        yield None
        return

    manager = getattr(session, "sessionManager", None)
    here = getattr(manager, "sessionFile", None)
    same = bool(here and home.folded(path) == home.folded(here))
    context = f"Research run {run['id']}: original Last Order session {path}"
    if isinstance(manager, SessionManager):
        if not here or not manager.holdsWriter(here):
            raise RuntimeError(f"{context}. Open a writable Last Order window to resume.")
        if not same and not adopt_here:
            raise RuntimeError(f"{context}. Resume from the original window or explicitly adopt this one with --here.")

    with ExitStack() as locks:
        # The original window already owns this lock; every other contender reserves it.
        try:
            writer = None if same else locks.enter_context(SessionWriteLock.acquire(path))
        except (OSError, SessionWriteConflictError) as error:
            raise RuntimeError(f"{context}. Open the original window to resume or retry once it closes. {error}") from error
        state = await recovery.check_root_window(path, session if same else None)
        if state not in {"current", "missing"}:
            raise RuntimeError(f"{context} is {state}. Open the original window to resume or retry once it closes.")
        try:
            os.stat(path)
        except FileNotFoundError:
            written = False
        except OSError as error:
            raise RuntimeError(f"{context} could not be inspected. Check that it is accessible. {error}") from error
        else:
            written = True
        if session is None and resume:
            if written:
                try:
                    await asyncio.to_thread(SessionManager.open, path)
                except (OSError, ValueError) as error:
                    raise RuntimeError(f"{context} could not be read. Restore that transcript before resuming. {error}") from error
            elif run["origin_session"] or any(
                runs.current_plan(con, run["id"], node["id"])[1] for node in runs.nodes(con, run["id"])
            ):
                raise RuntimeError(f"{context} is missing. Restore that transcript before resuming.")
        # An early failed launch can leave a provisional filename with no saved turns or plans.
        yield writer if session is not None or written else None


@asynccontextmanager
async def node_session(con, cfg, run, node, *, writer_lock=None):
    """One headless runtime per node; the root also owns the run-level report and review."""
    from misaka.core.platform.session import _env_window, dispose, open_session
    from misaka.core.research import planner, runs

    directory = planner._lo_session(run, node)
    session_file = planner.lo_session_file(run, node)
    from misaka.core.wiring import role_session_setup

    flags, assembly, env = role_session_setup(
        os.path.join(cfg["roles_root"], "last_order"), run["workspace"],
        workflow_context=True, receive_messages=True, receive_notifications=False,
        overrides=runs.session_overrides(run), node=node["id"])
    flags += ["--session-dir", directory]
    if session_file and (writer_lock is not None or os.path.exists(session_file)):
        flags += ["--session", session_file]
    elif not session_file:
        flags.append("--continue")
    env.update(MISAKA_USAGE_DB=str(cfg["db"]), MISAKA_USAGE_TASK_ID=run["id"],
               MISAKA_USAGE_GENERATION="1", MISAKA_USAGE_TOKEN_CAP="")

    def check_active():
        runs.check_owner(con, run, node)

    async with _env_window():
        previous = {key: os.environ.get(key) for key in (*env, "MISAKA_NET_PANE", "MISAKA_RESEARCH_NODE")}
        os.environ.update(env)
        os.environ.pop("MISAKA_NET_PANE", None)
        os.environ.pop("MISAKA_RESEARCH_NODE", None)
        runtime = bridge = None
        try:
            check_active()
            writer_options = {"writer_lock": writer_lock} if writer_lock is not None else {}
            runtime, session, error = await open_session(flags, run["workspace"], assembly, **writer_options)
            if error:
                raise RuntimeError(error)
            bridge = WindowLO(session, check_active, describe=lambda: node_description(con, node["id"]), headless=True)
            with runs.owned_txn(con, run, node):
                runs.set_node(con, node["id"], session_file=bridge.session_file)
                if runs.is_root(node):
                    runs.set_state(con, run["id"], root_session=bridge.session_file, driver_lock=run["driver_lock"])
            control = for_session(session)
            control.check_active = check_active

            async def human_input(text, preflight):
                if session.isStreaming:
                    await session.prompt(text, {"streamingBehavior": "steer", "preflightResult": preflight})
                else:
                    _obj, _answer, error = await bridge._execute(text, {
                        "session_dir": directory,
                        "extra_tools": list(getattr(control, "review_tools", ()) or ()),
                        "usage_db": cfg["db"], "usage_task_id": run["id"], "usage_generation": 1,
                        "usage_token_cap": None,
                    }, preflight=preflight)
                    if error:
                        raise RuntimeError(error)

            control.on_input = human_input
            yield bridge
            control.accepting = False
            control.paused = False
            await asyncio.gather(*control.inputs)
            await session.waitForIdle()
        finally:
            async def cleanup():
                try:
                    if bridge is not None:
                        await bridge.close()
                finally:
                    await dispose(runtime)
            try:
                _result, cancelled = await settle(asyncio.create_task(cleanup()))
            finally:
                for key, value in previous.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
            if cancelled is not None:
                raise cancelled
