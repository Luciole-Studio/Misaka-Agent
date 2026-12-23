"""A research node's routine inside its own interactive window.

``node.run_interactive`` opens a node's Last Order conversation as a full chat in a pane of
the panel and names the node in ``MISAKA_RESEARCH_NODE``; this part, present only then, runs
the node's routine (``workflow.expand_node``) on that very session -- the way the root's
``/research`` driver runs the root's routine on the user's window. Her phase turns and the
user's own turns share one conversation, so the wait for a plan's go-ahead and every later
word need no relay. When the routine ends the node row is released to the parent driver and
the window stays open for the user; a window closed before that ends the node, and the parent
reports it.
"""
from __future__ import annotations

import asyncio
import os

from misaka.config import CFG, current_config
from misaka.core.platform import tasks as task_store
from misaka.core.research import runs
from misaka.utils.values import read_field

SESSION_KINDS = {"foreground"}
ROLES = {"last_order"}


def node_identity():
    """``(run_id, node_id, runner_key)`` from ``MISAKA_RESEARCH_NODE``; None outside a node's window."""
    parts = os.environ.get("MISAKA_RESEARCH_NODE", "").split()
    return tuple(parts) if len(parts) == 3 else None


def _handoff_waiting_window(ctx, control):
    """Release an idle clarification pane through its ordinary shutdown and writer drain."""
    editor = getattr(getattr(ctx, "ui", None), "getEditorText", None)
    if (callable(editor) and not editor() and ctx.isIdle() and not ctx.hasPendingMessages()
            and not (control and (control.inputs or control.paused))):
        ctx.shutdown()


class NodePart:
    """Drives one node's routine on the window's own session, once, from session start."""

    def __init__(self, run_id, node_id, runner_key):
        self.run_id, self.node_id, self.runner_key = run_id, node_id, runner_key
        self.tools = []
        self.commands = []
        self.session = None
        self.routine = None

    def attach(self, session):
        self.session = session

    async def session_start(self, _event, _ctx):
        if self.routine is None:
            self.routine = asyncio.create_task(self.run(_ctx))

    async def session_shutdown(self, _event, _ctx):
        if self.routine is not None and not self.routine.done():
            self.routine.cancel()
            await asyncio.gather(self.routine, return_exceptions=True)

    async def context(self, event, _ctx):
        """What this node's model sees of the run, as the root window's does (``ResearchPart.context``):
        status ticks, and completion notices of cards whose results the node's phases read while its
        routine runs, are left out -- three in four of a node window's research notes were ticks --
        and so are notes announcing work its next phase hands its Last Order (``workflow.ANNOUNCES_PHASE``,
        R60). They all still show; the transcript is untouched."""
        from misaka.core.research import workflow
        from misaka.core.research.wiring.research import _feed_noise

        driven = {self.run_id} if self.routine is not None and not self.routine.done() else set()
        messages = event["messages"]
        kept = [message for message in messages
                if not (read_field(message, "role") == "custom"
                        and _feed_noise(read_field(message, "customType"), read_field(message, "details") or {}, driven))
                and not workflow.announces_phase_of(message, {self.node_id})]
        return {"messages": kept} if len(kept) != len(messages) else None

    def show(self, content, details=None):
        self.session.moments.send_message(
            {"customType": "research-progress", "display": True, "content": content,
             "details": {"run_id": self.run_id, **(details or {})}},
            {"deliverAs": "followUp", "triggerTurn": False})

    async def run(self, ctx=None):
        """The node's routine, then release: the window outlives it, the runner does not."""
        from misaka.core.platform import notifications
        from misaka.core.research import workflow
        from misaka.core.research.node import PaneRunner
        from misaka.core.research.window import WindowLO, node_description
        from misaka.core.session_control import for_session
        con = task_store.connect(os.path.expanduser(CFG["db"]))
        runs.init(con)
        cfg = current_config()
        run = runs.get(con, self.run_id)
        branch = {"id": self.node_id, "runner_key": self.runner_key}
        label = f"node {self.node_id}"

        def check_active():
            try:
                runs.check_owner(con, run, branch)
            except ValueError as error:
                raise RuntimeError("Research node or driver changed owners.") from error

        def progress(event):
            branch = runs.node(con, self.node_id)
            payload = {**event, "node_id": branch["id"], "depth": branch["depth"]}
            notifications.publish(con, "research", self.run_id, "progress", payload)
            content = f"Research `{self.run_id}` | {event['message']}"
            for item in event.get("tasks") or []:
                content += f"\n- {item['title']} → Sister {item['assignee']}"
            self.show(content, payload)

        def failed(text):
            return runs.record_runner_failure(con, run, self.node_id, self.runner_key, text)

        window = None
        control = None
        waiting = False
        try:
            check_active()
            window = WindowLO(self.session, check_active, describe=lambda: node_description(con, self.node_id))
            runs.set_node(con, self.node_id, session_file=window.session_file, owner=(run, branch))
            control = for_session(self.session)
            if control is not None:
                previous_check = control.check_active
                control.check_active = check_active
            runner = PaneRunner(con, cfg, label, os.environ.get("MISAKA_NET_PANE"))
            result = await workflow.expand_node(con, cfg, runner, window, run_id=self.run_id, node_id=self.node_id,
                                                progress=progress, session=self.session, owner=(run, branch))
            if isinstance(result, dict):
                questions = "; ".join(result.get("questions") or [])
                waiting = result.get("reason") == "waiting_input"
                self.show(f"{label} needs input: {questions}. If this child stays open, close it before "
                          f"answering with `/research resume {self.run_id} YOUR_ANSWER` in the root window.")
            else:
                self.show(f"{label}: {result}. This window stays open; ask its Last Order about what she found.")
        except asyncio.CancelledError:
            if runs.node(con, self.node_id)["status"] not in runs.NODE_TERMINAL:
                failed("the node's window was closed before its routine finished")
            raise
        except Exception as error:  # noqa: BLE001 - the persisted attempt names the actual cause
            text = f"{type(error).__name__}: {error}"
            if failed(text):
                self.show(f"{label} failed: {text}. Resume the run to retry it.")
        finally:
            try:
                if window is not None:
                    await window.close()
            finally:
                if control is not None and control.check_active is check_active:
                    control.check_active = previous_check
                try:
                    runs.release_runner(con, "research_execution", self.node_id, self.runner_key)
                finally:
                    con.close()
        if waiting and ctx is not None:
            _handoff_waiting_window(ctx, control)


def part(_spec):
    named = node_identity()
    return NodePart(*named) if named else None
