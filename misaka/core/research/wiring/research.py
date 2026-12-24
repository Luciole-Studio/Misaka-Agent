"""The ``/research`` slash command: the human-only entry point to the persistent Research Workflow."""
from __future__ import annotations

import asyncio
import os
import re
import shlex
import sqlite3
import time

from misaka.config import CFG, current_config, home
from misaka.core import session_overrides
from misaka.core.moments import CoreCommand
from misaka.core.platform import budget
from misaka.core.platform import tasks as task_store
from misaka.core.research import (
    modes,
    planner,
    recovery,
    reopen,
    runs,
    usage,
    window,
    workflow,
)
from misaka.core.research import node as research_node
from misaka.modes.interactive.components.ask_user_question import (
    AskUserQuestionComponent,
)
from misaka.utils.values import read_field

_CON = None
_MODE_QUESTION = "Which research mode should this run use?"
_DEPTH_QUESTION = "How deep should this research run go?"
_PARALLEL_QUESTION = "How many Last Order nodes may run at once?"
_SISTER_PARALLEL_QUESTION = "How many Sister cards may be active per Last Order node?"
_ROUNDS_QUESTION = "After its first cards are back, how many more times may a node send its Sisters out before it concludes?"
_REVISIONS_QUESTION = "How many times may a node revise its conclusion after the red team's review?"
_NODES_QUESTION = "How many nodes may the research graph hold in all?"
_APPROVAL_QUESTION = "Should each research plan wait for your approval?"
_THRESHOLD_QUESTION = "At what share of the context window should this run's sessions compact their context?"
_OUTPUT_QUESTION = "How long may each reply in this run be, at most?"
_GLOBAL_THRESHOLD = "Global setting"
_MODEL_OUTPUT = "Model default"


def _parse_threshold(answer):
    """``None`` for the global setting, else a fraction: ``0.6``, ``60%`` and ``60`` all mean 0.6."""
    text = str(answer or "").strip()
    if not text or text.startswith(_GLOBAL_THRESHOLD):
        return None
    try:
        value = float(text.rstrip("%").strip())
    except ValueError:
        raise ValueError(f"Compaction threshold must be a fraction such as 0.6 or a percentage such as 60%, not {text!r}.") from None
    if text.endswith("%") or value >= 1:
        value /= 100
    if not runs.MIN_CONTEXT_THRESHOLD <= value <= runs.MAX_CONTEXT_THRESHOLD:
        raise ValueError(f"Compaction threshold must be between {runs.MIN_CONTEXT_THRESHOLD:g} and "
                         f"{runs.MAX_CONTEXT_THRESHOLD:g} (10% to 95%), not {text!r}.")
    return round(value, 4)


def _parse_output(answer):
    """``None`` for each model's own limit, else tokens: ``64k``, ``64000`` and ``64 k`` all mean 64000."""
    text = str(answer or "").strip()
    if not text or text.startswith(_MODEL_OUTPUT):
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kK])?", text.replace(",", ""))
    if match is None:
        raise ValueError(f"Output limit must be a number of tokens such as 64000 or 64k, not {text!r}.")
    tokens = int(float(match.group(1)) * (1000 if match.group(2) else 1))
    if tokens < 1024:
        raise ValueError(f"Output limit must be at least 1024 tokens, not {text!r}.")
    return tokens


def _session_limits_text(limits):
    """The run's own session settings, for the status and start notices; empty when it has none."""
    parts = []
    if limits.get("context_threshold") is not None:
        parts.append(f"compaction at {limits['context_threshold']:g} of the window")
    if limits.get("max_output_tokens") is not None:
        parts.append(f"output limit {limits['max_output_tokens']:,} tokens")
    return "".join(f" | {part}" for part in parts)
USAGE = (
    "Usage: /research [--mode standard|deep] [--diagnostics] [--depth N] [--parallel N] [--sister-parallel N] [--followups N] [--revisions N] [--max-nodes N] [QUESTION]\n"
    "       Standard research uses one node, 1–3 cards and a risk-based final review.\n"
    "       /research --from-run RUN_ID [QUESTION]   new deep research linked to a finished report\n"
    "       /research choose RUN_ID REQUEST_ID deep|finish   answer a pending branch decision\n"
    f"       Deep research and explicit graph options (depth defaults to {runs.DEFAULT_LIMITS['max_depth']}, LO parallelism to "
    f"{runs.DEFAULT_LIMITS['parallel']}, Sister cards per LO to {runs.DEFAULT_LIMITS['sister_parallel']}, follow-up rounds per node to "
    f"{runs.DEFAULT_LIMITS['max_followups']}, revisions per node to {runs.DEFAULT_LIMITS['max_revisions']}, nodes to "
    f"{runs.DEFAULT_LIMITS['max_nodes']}).\n"
    "       Bare /research lets you pick these and plan approval; your next message is the question.\n"
    "       Require approval: each plan (root, node, follow-up) and each reconciliation of the graph waits for your go-ahead.\n"
    "       Automatic: accepted plans proceed without that extra wait; genuine clarification, and a plan that\n"
    "       reframes the question, still wait for you.\n"
    "       The choice is saved for this run, including resume. The default comes from settings.json research.plan_approval (true).\n"
    "       Options precede QUESTION. A question may start with a number: a bare leading number is the depth\n"
    "       only when nothing but options follows it (/research 3, /research 3 --parallel 2 QUESTION).\n"
    "       --parallel limits LO nodes.\n"
    "       --diagnostics records a detailed trace for a new run, including its continuations.\n"
    "       --sister-parallel N limits active Sister cards per LO; global/per-Sister admission limits still apply.\n"
    "       --followups N: after its first cards are back, how many more times a node may send its Sisters out\n"
    "       (0-6), over its whole life. Talking a plan over with you is never counted.\n"
    "       --revisions N: how many times a node may revise its conclusion after the red team's review (0-6).\n"
    f"       --max-nodes N: how many nodes the research graph may hold, the root included (1-{runs.MAX_NODES_CEILING}).\n"
    "       /research status [RUN_ID]          show the latest run of this folder, or the run you name\n"
    "       /research stop [RUN_ID]            ask the latest active run (or RUN_ID) to stop\n"
    "       /research close [RUN_ID]           take this conversation's stopped or failed runs (or RUN_ID) out of\n"
    "                                          it: their rules no longer apply here; /research resume takes one up again\n"
    "       /research tell [RUN_ID] [--to NODE_ID] MESSAGE  say MESSAGE to a running node's Last Order (the root's\n"
    "                                          when no node is named), as if typed in her window\n"
    "       /research limits [RUN_ID] --sister-parallel N ...  change a running run's limits (the options above);\n"
    "                                          Sister parallelism at once, LO parallelism from the next level,\n"
    "                                          depth and nodes at the next reconciliation, follow-ups and revisions\n"
    "                                          at each node's next decision\n"
    "       /research resume [RUN_ID] [ANSWER] resume a paused run, optionally answering its clarification questions\n"
    "       /research resume RUN_ID --here     adopt this window as the run's Last Order (it will not remember earlier turns)\n"
    "       /research start QUESTION           start research on a question that begins with one of these words\n"
    "                                          (\"/research start tell me why the Song dynasty fell\")"
)


def _con():
    global _CON
    if _CON is None:
        _CON = task_store.connect(CFG["db"])
        runs.init(_CON)
    return _CON


def _cfg():
    """Small seam for tests and alternate frontends; production returns the live config."""
    return current_config()


_OPTIONS = {"--depth": "max_depth", "--parallel": "parallel", "--sister-parallel": "sister_parallel",
            "--followups": "max_followups", "--revisions": "max_revisions", "--max-nodes": "max_nodes"}


def _limits_text(limits):
    """The run's scheduling limits, for the status and start notices."""
    return (f"mode {limits.get('mode', 'deep')} | maximum depth {limits['max_depth']} | LO parallelism {limits['parallel']} | "
            f"Sister cards per LO {limits['sister_parallel']} | follow-ups per node {limits['max_followups']} | "
            f"revisions per node {limits['max_revisions']} | at most {limits['max_nodes']} nodes")


def _positional_depth(words):
    """Whether a leading integer is the depth: only when nothing follows it, or an option does.
    Otherwise it opens the question ("1968 student movements", "3 main causes of ...")."""
    try:
        int(words[0])
    except ValueError:
        return False
    return len(words) == 1 or words[1].startswith("--")


def parse_command(raw):
    line = (raw or "").strip()
    head = line.split(None, 1)[0] if line else ""
    tokens: list[str] = []
    if head == "choose" and (line == "choose" or line.split()[1].startswith("r_")):
        parts = line.split()
        if len(parts) != 4 or not parts[2].startswith("u_") or parts[3] not in ("deep", "finish"):
            raise ValueError("Usage: /research choose RUN_ID REQUEST_ID deep|finish")
        return {"action": "choose", "run_id": parts[1], "request_id": parts[2], "choice": parts[3]}
    if head == "resume":
        words = line.split(None, 2)
        run_id = words[1] if len(words) > 1 and words[1].startswith("r_") else None
        rest = ((words[2] if len(words) > 2 else "") if run_id else line[len("resume"):]).strip()
        here = rest == "--here" or rest.startswith("--here ")
        if here:
            rest = rest[len("--here"):].strip()
        return {"action": "resume", "run_id": run_id, "clarification": rest, "here": here}
    if head == "tell":
        return _parse_tell(line[len("tell"):].strip())
    if head in {"help", "-h", "--help", "status", "stop", "close", "limits"}:
        try:
            tokens = shlex.split(line)
        except ValueError:
            tokens = []
        if not _fits_subcommand(tokens):
            tokens = []
    if tokens and tokens[0] in {"help", "-h", "--help"}:
        return {"action": "help"}
    if tokens and tokens[0] == "status":
        if len(tokens) > 2:
            raise ValueError(USAGE)
        return {"action": "status", "target": tokens[1] if len(tokens) == 2 else None}
    if tokens and tokens[0] == "stop":
        if len(tokens) > 2:
            raise ValueError(USAGE)
        return {"action": "stop", "run_id": tokens[1] if len(tokens) == 2 else None}
    if tokens and tokens[0] == "close":
        if len(tokens) > 2:
            raise ValueError(USAGE)
        return {"action": "close", "run_id": tokens[1] if len(tokens) == 2 else None}
    if tokens and tokens[0] == "limits":
        return _parse_limits(tokens[1:])
    line = (raw or "").strip()
    words = line.split(None, 1)
    if words and words[0] == "start":
        line = words[1].strip() if len(words) > 1 else ""
        words = line.split(None, 1)
    explicit = bool(words)
    selected = {}
    while words:
        option, separator, value = words[0].partition("=")
        if option == "--diagnostics":
            if separator or "diagnostics" in selected:
                raise ValueError("--diagnostics is a flag and may be supplied once.")
            selected["diagnostics"] = True
        elif option in ("--mode", "--from-run"):
            key = "mode" if option == "--mode" else "from_run"
            if key in selected:
                raise ValueError(f"{option} was supplied more than once.")
            if not separator:
                words = words[1].split(None, 1) if len(words) > 1 else []
                value = words[0] if words else ""
            selected[key] = value
        elif option in _OPTIONS:
            key = _OPTIONS[option]
            if key in selected:
                raise ValueError(f"{option} was supplied more than once.")
            if not separator:
                words = words[1].split(None, 1) if len(words) > 1 else []
                value = words[0] if words else ""
            if not value:
                raise ValueError(f"{option} requires an integer.\n{USAGE}")
            selected[key] = value
        elif "max_depth" not in selected and _positional_depth(words):
            selected["max_depth"] = int(words[0])
        else:
            break
        line = words[1].strip() if len(words) > 1 else ""
        words = line.split(None, 1)
    from_run = selected.pop("from_run", None)
    limits = modes.for_start(selected, _cfg(), from_run=from_run)
    return {"action": "activate", "limits": limits,
            "explicit": explicit, "question": line, **({"from_run": from_run} if from_run else {})}


def _parse_tell(rest):
    """`tell [RUN_ID] [--to NODE_ID] MESSAGE`: the message is free text, taken from the raw line."""
    run_id = node_id = None
    words = rest.split(None, 1)
    if words and words[0].startswith("r_"):
        run_id, rest = words[0], (words[1] if len(words) > 1 else "")
        words = rest.split(None, 1)
    if words and words[0] == "--to":
        words = (words[1] if len(words) > 1 else "").split(None, 1)
        if not words:
            raise ValueError(f"--to requires a node id.\n{USAGE}")
        node_id, rest = words[0], (words[1] if len(words) > 1 else "")
    if not rest.strip():
        raise ValueError(f"Say what to tell the run.\n{USAGE}")
    return {"action": "tell", "run_id": run_id, "node_id": node_id, "text": rest.strip()}


def _fits_subcommand(tokens):
    """Whether these words are the subcommand their first word names, not a question that starts
    with it: help alone; status, stop, close and limits alone or naming a run (a run id is ``r_...``;
    words after it are a mistake USAGE answers); limits with its options. 0.18.7 took
    "/research limits of state capacity in Qing China" for a limits change and refused it."""
    if not tokens:
        return False
    head, rest = tokens[0], tokens[1:]
    if head in {"help", "-h", "--help"}:
        return not rest
    if head in {"status", "stop", "close"}:
        return not rest or rest[0].startswith("r_")
    return not rest or rest[0].startswith(("r_", "--"))


def _parse_limits(tokens):
    """`limits [RUN_ID] --opt N ...`: the limits to change on a run that is running."""
    run_id = tokens.pop(0) if tokens and not tokens[0].startswith("--") else None
    changes = {}
    while tokens:
        option, separator, value = tokens.pop(0).partition("=")
        if option not in _OPTIONS:
            raise ValueError(f"Unknown option {option}.\n{USAGE}")
        if not separator:
            value = tokens.pop(0) if tokens else ""
        if _OPTIONS[option] in changes:
            raise ValueError(f"{option} was supplied more than once.")
        changes[_OPTIONS[option]] = value
    if not changes:
        raise ValueError(f"Name at least one limit to change.\n{USAGE}")
    return {"action": "limits", "run_id": run_id, "changes": changes}


def mode_questions(mode, token_cap):
    mode_options = [
        {"label": "Standard", "description": "精简研究 · 1–3 cards and independent review on material risk."},
        {"label": "Deep", "description": "深度研究 · multiple branches and full review, higher token use."},
    ]
    if mode == "deep":
        mode_options.reverse()
    cap = int(token_cap or 0)
    cap_text = f"Token cap {cap:,}" if cap else "No token cap configured"
    return [{"header": cap_text, "question": _MODE_QUESTION, "options": mode_options, "multiSelect": False}]


def option_questions(chosen_mode, plan_approval):
    approval_options = [
        {"label": "Require approval", "description": "Each plan and each reconciliation of the graph waits for your go-ahead before execution."},
        {"label": "Automatic", "description": "Accepted plans proceed without an extra approval wait; genuine clarification and a reframed question still need your input."},
    ]
    if not plan_approval:
        approval_options.reverse()
    questions = [{
                "header": "Research depth",
                "question": _DEPTH_QUESTION,
                "multiSelect": False,
                "options": [
                    {"label": "3", "description": "Default for deep research. Open up to 3 levels of branches."},
                    {"label": "5", "description": "Explore up to 5 levels of branches."},
                    {"label": "10", "description": "Exhaustive: branches go at most 10 levels deep. Slow and costly."},
                ],
            }, {
                "header": "LO parallelism",
                "question": _PARALLEL_QUESTION,
                "multiSelect": False,
                "options": [
                    {"label": "4", "description": "Default: up to 4 LO nodes at once; independent of Sister cards per LO."},
                    {"label": "1", "description": "One LO node at a time; lowest concurrent resource use."},
                    {"label": "8", "description": "Up to 8 LO nodes at once; more simultaneous sessions and requests."},
                ],
            }, {
                "header": "Sister cards per LO",
                "question": _SISTER_PARALLEL_QUESTION,
                "multiSelect": False,
                "options": [
                    {"label": "4", "description": "Default: up to 4 active Sister cards per LO; global admission limits still apply."},
                    {"label": "1", "description": "One active Sister card per LO at a time."},
                    {"label": "8", "description": "Up to 8 active Sister cards per LO, including multiple sessions of the same Sister."},
                ],
            }, {
                "header": "Follow-ups",
                "question": _ROUNDS_QUESTION,
                "multiSelect": False,
                "options": [
                    {"label": "2", "description": "Default: up to two more rounds of cards after the first, per node."},
                    {"label": "0", "description": "None: every node concludes from its first cards."},
                    {"label": "4", "description": "Up to four more rounds per node; thorough and slow, with more plans to review if approval is required."},
                ],
            }, {
                "header": "Revisions",
                "question": _REVISIONS_QUESTION,
                "multiSelect": False,
                "options": [
                    {"label": "2", "description": "Default: a node may rework its conclusion twice; each version is reviewed again."},
                    {"label": "0", "description": "None: every issue is answered by rebuttal, concession, another node, or left open."},
                    {"label": "4", "description": "Up to four reworks per node; thorough and slow."},
                ],
            }, {
                "header": "Nodes",
                "question": _NODES_QUESTION,
                "multiSelect": False,
                "options": [
                    {"label": "30", "description": "Default: up to 30 nodes in the research graph, the root included."},
                    {"label": "12", "description": "A small graph: a few alternatives explored in depth."},
                    {"label": "80", "description": "A large graph for questions with many genuine alternatives; slow and costly."},
                ],
            }, {
                "header": "Plan approval",
                "question": _APPROVAL_QUESTION,
                "multiSelect": False,
                "options": approval_options,
            }, {
                "header": "Compaction",
                "question": _THRESHOLD_QUESTION,
                "multiSelect": False,
                "options": [
                    {"label": _GLOBAL_THRESHOLD,
                     "description": "Default: the global setting every other session uses."},
                    {"label": "0.5", "description": "Compact at half the window: smaller requests, earlier summaries."},
                    {"label": "0.85", "description": "Compact late: more of the conversation stays verbatim; larger, costlier requests."},
                ],
            }, {
                "header": "Output limit",
                "question": _OUTPUT_QUESTION,
                "multiSelect": False,
                "options": [
                    {"label": _MODEL_OUTPUT,
                     "description": "Default: each model's own maximum (models.json or the built-in catalog)."},
                    {"label": "64k", "description": "At most 64,000 tokens per reply, or the model's own maximum if lower."},
                    {"label": "32k", "description": "At most 32,000 tokens per reply, or the model's own maximum if lower."},
                ],
            }]
    if chosen_mode == "standard":
        questions = [q for q in questions if q["question"] in (
            _APPROVAL_QUESTION, _THRESHOLD_QUESTION, _OUTPUT_QUESTION)]
    return questions


def _workspace(ctx):
    return task_store.canonical_workspace(getattr(ctx, "cwd", None) or os.getcwd())


def _find_run(con, target, workspace, *, active=False):
    if target:
        return runs.get(con, target)
    return runs.latest(con, workspace=workspace, active_only=active)


def _status(con, target, workspace, *, run=None):
    run = run or _find_run(con, target, workspace)
    if not run:
        return "No matching research run was found."
    value = runs.summary(con, run["id"])
    reading = budget.status(con, _cfg().get("token_cap"), task_id=run["id"])
    spent = usage.run_usage(con, run)
    token_text = (f" | tokens used by this run {reading['used']:,}"
                  + (f" of its cap {reading['cap']:,}" if reading["cap"] else "")
                  + f" | spent {usage.money(spent['total'])}{usage.panel_usage_note(spent)} (misaka usage --run {run['id']})")
    return (
        f"{value['id']} | project {runs.project_name(run)!r} ({value['workspace']}) | "
        f"{value['status']}/{value['phase']} | mode {value['mode']} | quality {value['quality']} | depth {value['wave']}/{value['limits']['max_depth']} | "
        f"LO parallelism {value['limits']['parallel']} | Sister cards per LO {value['limits']['sister_parallel']} | "
        f"follow-ups per node {value['limits']['max_followups']} | revisions per node {value['limits']['max_revisions']} | "
        f"plan approval {'required' if planner.plan_waits_for_user(_cfg(), run) else 'automatic'}"
        f"{_session_limits_text(value['limits'])} | "
        f"tasks {value['tasks']} | nodes {value['nodes']}/{value['limits']['max_nodes']} | "
        f"undisposed issues {value['undisposed_issues']} | pending options {value['pending_options']}"
        + token_text
        + (f" | linked to {value['from_run']}" if value.get("from_run") else "")
        + ("\n" + modes.describe(request) if (request := modes.pending(con, run)) else "")
        + (f" | error {value['last_error']}" if value["last_error"] else "")
    )


class ResearchPart:
    """Last Order's human-only ``/research`` command and run drivers."""

    def __init__(self):
        drivers = {}
        con = _con()
        spawner = research_node.PaneSpawner() if os.environ.get("MISAKA_NET_PANE") else research_node.ProcessSpawner()
        self.tools = []
        self.commands = []
        self.session = None

        def send_progress(content, *, run_id=None, details=None):
            from misaka.core.moments import MEMORY, TURN

            payload = dict(details or {})
            if run_id:
                payload["run_id"] = run_id
            if payload.get("stage") in TICK_STAGES:
                payload[MEMORY] = False
            failed = payload.get("stage") == "node_failed"
            if failed:
                payload[TURN] = True
            self.session.moments.send_message(
                {"customType": "research-progress", "display": True,
                 "content": content, "details": payload},
                {"deliverAs": "followUp", "triggerTurn": failed},
            )

        async def drive(run_id, ctx, *, resume=False, clarification="", settling=False, handoff=None, mode_choice=None):
            release = None
            try:
                release = session_overrides.apply(self.session, runs.session_overrides(runs.get(con, run_id)))
                def progress(event):
                    content = f"Research `{run_id}` | {event['message']}"
                    if event.get("tasks"):
                        content += "\n" + "\n".join(
                            f"- {item['title']} → Sister {item['assignee']}"
                            for item in event["tasks"])
                    send_progress(content, run_id=run_id, details=event)

                result = await workflow.run(
                    con, dict(_cfg()), spawner, run_id=run_id, progress=progress, resume=resume, clarification=clarification,
                    origin_session=getattr(getattr(ctx, "sessionManager", None), "sessionId", None),
                    session=self.session, handoff=handoff, **({"mode_choice": mode_choice} if mode_choice else {}))
                if result.get("upgrade"):
                    from misaka.core.moments import MEMORY

                    self.session.moments.send_message(
                        {"customType": "research-mode-choice", "display": True,
                         "content": modes.describe(result["upgrade"]),
                         "details": {"run_id": run_id, MEMORY: False}},
                        {"deliverAs": "followUp", "triggerTurn": False})
                elif result["reason"] == "waiting_input":
                    questions = "\n".join(f"- {q}" for q in result.get("questions") or [])
                    content = (f"""Research run `{run_id}` needs clarification:
    {questions}

    If a child still has a writable window, close it first. Continue in the root with `/research resume {run_id} YOUR_ANSWER`.""")
                    kind = "research-clarification"
                    self.session.moments.send_message(
                        {"customType": kind, "display": True, "content": content,
                         "details": {"run_id": run_id, "result": result.get("run")}},
                        {"deliverAs": "followUp", "triggerTurn": False},
                    )
                else:
                    final = result.get("final") or {}
                    content = final.get("content") or f"Research run `{run_id}` finished: {result['reason']}."
                    final_artifact = final.get("artifact") if result["reason"] == "done" else None
                    if not final_artifact and final.get("path"):
                        value = result.get("run") or {}
                        content = (f"Research run `{run_id}` {result['reason']}: {final.get('reason')}\n"
                                   f"Its incomplete report is `{final['path']}` "
                                   f"({len(final.get('content') or ''):,} characters): each node's conclusion "
                                   "as that node wrote it, the issues left unsettled and the saved artifacts, "
                                   "with no final adjudication. Read it from that file; it is not repeated here.\n"
                                   f"Nodes {value.get('nodes')} | tasks {value.get('tasks')} | "
                                   f"undisposed issues {value.get('undisposed_issues')}")
                    if final_artifact:
                        content = (f"# Delivered final report — `{run_id}`\n\n"
                                   f"Research quality: {final.get('quality', 'unchecked')}. "
                                   "This version supersedes the working drafts.\n"
                                   f"Report: `{final['path']}`\n\n---\n\n" + content)
                    if final.get("survey_path"):
                        content += f"\n\n---\nSurvey by node: `{final['survey_path']}`"
                    self.session.moments.send_message(
                        {"customType": "research-final", "display": True,
                         "content": content,
                         "details": {"run_id": run_id, "result": result.get("run"), "final_artifact": final_artifact}},
                        {"deliverAs": "followUp", "triggerTurn": False,
                         **({"_deliveryId": f"research-final:{run_id}:{final_artifact}"} if final_artifact else {})},
                    )
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - infrastructure failures stay visible, and the run stays resumable
                if settling and not runs.driverless(runs.get(con, run_id)):
                    return
                self.session.moments.send_message(
                    {"customType": "research-error", "display": True,
                     "content": f"Research run `{run_id}` paused: {type(error).__name__}: {error}\n"
                                f"Continue with `/research resume {run_id}` after fixing the problem.",
                     "details": {"run_id": run_id}},
                    {"deliverAs": "followUp", "triggerTurn": False},
                )
            finally:
                try:
                    if release is not None:
                        release()
                finally:
                    drivers.pop(run_id, None)

        def launch(run_id, ctx, *, resume=False, clarification="", settling=False, handoff=None, mode_choice=None):
            existing = drivers.get(run_id)
            if existing and not existing.done():
                return None
            task = asyncio.create_task(drive(run_id, ctx, resume=resume, clarification=clarification,
                                             settling=settling, handoff=handoff, mode_choice=mode_choice))
            drivers[run_id] = task
            return task

        def resume_driver(spec, ctx, *, acknowledge):
            is_idle = getattr(ctx, "isIdle", None)
            if callable(is_idle) and not is_idle():
                raise ValueError("The current turn is still running. Resume Research after it finishes.")
            run = _find_run(con, spec["run_id"], _workspace(ctx))
            if not run:
                raise ValueError("No research run to resume.")
            if run["status"] == "done":
                raise ValueError(f"Research run {run['id']} is done. For a linked study, use /research --from-run {run['id']}.")
            if not os.path.isdir(run["workspace"]):
                raise ValueError(f"The project folder for research run {run['id']} is unavailable.")
            saved = run["root_session"]
            here = getattr(getattr(ctx, "sessionManager", None), "sessionFile", None)
            if saved and not spec.get("here") and (not here or home.folded(saved) != home.folded(here)):
                raise ValueError(
                    f"Research run {run['id']} belongs to the Last Order conversation {saved}; open that "
                    f"session and resume there. `/research resume {run['id']} --here` adopts this window "
                    "instead, and its Last Order will not remember the run's earlier turns.")
            rid = run["id"]
            if starts or any(key != rid and not task.done() for key, task in drivers.items()):
                raise ValueError("A different research run is already active in this window.")
            handoff = workflow.ResumeHandoff(saved, lambda: acknowledge(rid), adopt_here=spec.get("here") is True,
                                             selection=spec.get("selection"))
            mode_choice = None
            request = modes.pending(con, run)
            if spec.get("action") == "choose":
                if not request or request["request_id"] != spec["request_id"]:
                    raise ValueError("The Research choice is stale. Check /research status in the original session.")
                mode_choice = (spec["request_id"], spec["choice"])
            elif request:
                raise ValueError(modes.describe(request))
            task = launch(rid, ctx, resume=True, clarification=spec.get("clarification", ""), handoff=handoff,
                          mode_choice=mode_choice)
            return rid, task

        async def resume_request(spec, ctx):
            rid = spec.get("run_id")
            if not isinstance(rid, str) or not rid.startswith("r_") or spec.get("user_confirmed") is not True:
                raise ValueError("A structured Research resume requires a run ID and explicit user confirmation.")
            selection = spec.get("selection")
            if not isinstance(selection, recovery.ResumeSelection):
                raise TypeError("A structured Research resume needs the original selection.")
            selection.check(con, rid)
            if modes.pending(con, runs.get(con, rid)):
                raise ValueError(f"Only the user can answer this decision. Open /research status {rid} in the original session.")
            receipt = asyncio.get_running_loop().create_future()

            def acknowledge(rid):
                waiting = sum(node["status"] == "awaiting_approval" for node in runs.nodes(con, rid))
                if not receipt.done():
                    receipt.set_result({"resumed": True, "run_id": rid, "awaiting_approval_count": waiting})

            _, task = resume_driver(
                {"run_id": rid, "here": spec.get("adopt_here") is True, "selection": selection,
                 "clarification": str(spec.get("clarification") or "")}, ctx, acknowledge=acknowledge,
            )
            if task is None:
                raise RuntimeError(f"Research run {rid} is already running in this session.")
            try:
                done, _pending = await asyncio.wait((task, receipt), timeout=10, return_when=asyncio.FIRST_COMPLETED)
            except asyncio.CancelledError:
                if not receipt.done():
                    receipt.cancel()
                    task.cancel()
                raise
            if not done:
                receipt.cancel()
                task.cancel()
                raise RuntimeError(f"Research run {rid} did not confirm takeover in time. Check the original window and retry.")
            if receipt.done():
                return receipt.result()
            if not task.cancelled() and (error := task.exception()) is not None:
                raise error
            raise RuntimeError(f"Research run {rid} did not confirm that its saved state was resumed.")

        def settle_orphans(ctx):
            """Finish the stop of this conversation's runs whose driver died stopping them. Closing a
            window gives its process two seconds and a large run's settle takes forty; a killed or
            crashed one gets none. The run stayed ``stopping`` under a dead holder's lease, and the
            workflow's rules stood in this conversation from then on (2026-10-26/27, R61)."""
            session_id = getattr(getattr(ctx, "sessionManager", None), "sessionId", None)
            root_file = getattr(getattr(ctx, "sessionManager", None), "sessionFile", None)
            pending = []
            for row in runs.for_session(con, session_id):
                if row["status"] == "stopping" and runs.driverless(runs.get(con, row["id"])):
                    launch(row["id"], ctx, settling=True)
                elif (row["status"] in {"active", "stopped", "waiting_input"} and root_file and row.get("root_session")
                      and home.folded(row["root_session"]) == home.folded(root_file)
                      and runs.driverless(runs.get(con, row["id"]))):
                    pending.append(row["id"])
            return pending

        self._settle_orphans = settle_orphans

        pending = {"choice": None}
        starts = set()

        async def begin(question, choice, ctx):
            from misaka.core.research.actions import ResearchSpec, start_research

            run = await start_research(ResearchSpec(
                con=con, workspace=choice["workspace"], question=question,
                limits={**choice["limits"], "plan_approval": choice["plan_approval"], **(choice["session"] or {})},
                origin_session=getattr(getattr(ctx, "sessionManager", None), "sessionId", None),
                from_run=choice.get("from_run"),
            ))
            self.session.moments.send_message(
                {"customType": "research-discipline", "display": True,
                 "content": f"Research mode is on for run {run['id']}: the research workflow's "
                            "rules apply to this conversation for as long as the run is open.",
                 "details": {"run_id": run["id"]}},
                {"deliverAs": "followUp", "triggerTurn": False},
            )
            launch(run["id"], ctx)
            ctx.ui.notify(
                f"Research run started: {run['id']} | project {runs.project_name(run)!r} | "
                f"{_limits_text(runs.limits(run))} | plan approval {'required' if choice['plan_approval'] else 'automatic'}"
                f"{_session_limits_text(runs.limits(run))}. Use /research status to check progress.",
                "info",
            )

        async def begin_safely(question, choice, ctx):
            try:
                await begin(question, choice, ctx)
            except Exception as error:  # noqa: BLE001 - the failure is shown and the question is kept for a retry
                pending["choice"] = choice
                send_progress(
                    f"Research startup failed: {type(error).__name__}: {error}\n"
                    "Research mode is still waiting for a question: send it again, or enter /research to leave research mode.",
                    details={"stage": "startup_error", **choice["limits"], "plan_approval": choice["plan_approval"]},
                )

        def start_question(question, choice, ctx):
            """Persist the question, then let this window plan it as the run's root LO."""
            self.session.moments.send_message(
                {"customType": "research-question", "display": True,
                 "content": f"Research question | {question}",
                 "details": {"question": question, **choice["limits"], "workspace": choice["workspace"],
                             "plan_approval": choice["plan_approval"], "session": choice["session"] or {}}},
                {"deliverAs": "followUp", "triggerTurn": False},
            )
            task = asyncio.create_task(begin_safely(question, choice, ctx))
            starts.add(task)
            task.add_done_callback(starts.discard)

        async def capture_question(event, ctx):
            if pending["choice"] is None or event.get("source") == "extension":
                return {"action": "continue"}
            question = str(event.get("text") or "").strip()
            if not question:
                return {"action": "handled"}
            choice, pending["choice"] = pending["choice"], None
            start_question(question, choice, ctx)
            return {"action": "handled"}

        self._capture_question = capture_question

        async def command(raw, ctx):
            try:
                spec = parse_command(raw)
                if spec["action"] == "help":
                    ctx.ui.notify(USAGE, "info")
                    return
                if spec["action"] == "status":
                    if starts and not spec["target"]:
                        ctx.ui.notify("Research startup in progress. This window will plan the root node.", "info")
                    elif pending["choice"] is not None and not spec["target"]:
                        choice = pending["choice"]
                        ctx.ui.notify(f"Research mode is waiting for a question | {_limits_text(choice['limits'])} | "
                                      f"plan approval {'required' if choice['plan_approval'] else 'automatic'}.", "info")
                    else:
                        workspace = _workspace(ctx)
                        run = await asyncio.to_thread(_find_run, con, spec["target"], workspace)
                        status = await asyncio.to_thread(_status, con, spec["target"], workspace, run=run)
                        hint = await recovery.for_run(con, run["id"]) if run else None
                        ctx.ui.notify(f"{status}\n{hint}" if hint else status, "info")
                    return
                if spec["action"] == "stop":
                    run = _find_run(con, spec["run_id"], _workspace(ctx), active=True)
                    if not run:
                        if pending["choice"] is not None:
                            pending["choice"] = None
                            ctx.ui.notify("Research mode closed.", "info")
                            return
                        ctx.ui.notify("No active research run.", "info")
                        return
                    if run["status"] not in runs.ACTIVE:
                        ctx.ui.notify(f"Research run {run['id']} is already {run['status']}; there is nothing to stop.",
                                      "info")
                        return
                    runs.request_stop(con, run["id"])
                    if runs.driverless(run):
                        launch(run["id"], ctx, settling=True)
                    ctx.ui.notify(
                        f"Stop request recorded for {run['id']}. Running tasks will stop or drain.",
                        "info",
                    )
                    return
                if spec["action"] == "close":
                    session_id = getattr(getattr(ctx, "sessionManager", None), "sessionId", None)
                    mine = [row for row in runs.for_session(con, session_id)
                            if spec["run_id"] in (None, row["id"])]
                    still_open = [row for row in mine if row["status"] in runs.ACTIVE]
                    if still_open:
                        ctx.ui.notify(f"Research run {still_open[0]['id']} is {still_open[0]['status']}; "
                                      "stop it first (/research stop), then close it.", "error")
                        return
                    closed = [row["id"] for row in mine
                              if row["status"] in PAUSED_STATUSES and runs.close(con, row["id"], session_id)]
                    had_choice, pending["choice"] = pending["choice"] is not None, None
                    if closed:
                        ctx.ui.notify(f"Research mode closed: run {', '.join(closed)} no longer belongs to this "
                                      "conversation, and its rules no longer apply here. "
                                      "`/research resume RUN_ID` takes a run up again.", "info")
                    elif had_choice:
                        ctx.ui.notify("Research mode closed.", "info")
                    else:
                        ctx.ui.notify(f"Research run {spec['run_id']} is not a stopped or failed run of this "
                                      "conversation." if spec["run_id"] else
                                      "No stopped or failed research run of this conversation to close.", "info")
                    return
                if spec["action"] == "tell":
                    run = _find_run(con, spec["run_id"], _workspace(ctx), active=True)
                    if not run:
                        raise ValueError("No active research run.")
                    here = getattr(getattr(ctx, "sessionManager", None), "sessionFile", None)
                    root = runs.root(con, run["id"])
                    if (not spec["node_id"] or spec["node_id"] == root["id"]) and here and run["root_session"] \
                            and home.folded(here) == home.folded(run["root_session"]):
                        ctx.ui.notify("This window is the root's Last Order: say it here.", "info")
                        return
                    await window.tell(con, run, spec["text"], node_id=spec["node_id"])
                    ctx.ui.notify(f"Told the Last Order of {spec['node_id'] or 'the root'} ({run['id']}); "
                                  "her answer is in her window.", "info")
                    return
                if spec["action"] == "limits":
                    run = _find_run(con, spec["run_id"], _workspace(ctx), active=True)
                    if not run:
                        raise ValueError("No active research run.")
                    before, after = runs.update_limits(con, run["id"], spec["changes"])
                    ctx.ui.notify(f"Research run {run['id']}: {runs.limits_changed(before, after)}", "info")
                    return
                if spec["action"] in ("resume", "choose"):
                    rid, task = resume_driver(spec, ctx, acknowledge=lambda rid: ctx.ui.notify(f"已接管研究 {rid}。", "info"))
                    if task is None:
                        ctx.ui.notify(f"Research run {rid} is already running in this session.", "info")
                    else:
                        ctx.ui.notify(f"正在恢复研究 {rid}。", "info")
                    return

                if not ctx.isIdle():
                    ctx.ui.notify("The current turn is still running. Enter /research after it finishes.", "error")
                    return
                if starts or drivers:
                    ctx.ui.notify("A research run is already active in this window; stop it before starting another.", "info")
                    return
                if pending["choice"] is not None and not spec["explicit"]:
                    pending["choice"] = None
                    ctx.ui.notify("Research mode closed.", "info")
                    return
                choice = {"limits": spec["limits"], "plan_approval": planner.plan_waits_for_user(_cfg()),
                          "session": {}, "workspace": _workspace(ctx)}
                if spec.get("from_run"):
                    previous, _ = await asyncio.to_thread(
                        modes.prior_report, con, spec["from_run"], choice["workspace"])
                    choice["from_run"] = previous["id"]
                    spec["question"] = spec["question"] or previous["question"]
                if spec.get("question"):
                    pending["choice"] = None
                    start_question(spec["question"], choice, ctx)
                    return
                if not spec["explicit"]:
                    selected = await ctx.ui.custom(
                        lambda tui, _theme, keybindings, done: AskUserQuestionComponent(
                            mode_questions(choice["limits"]["mode"], _cfg().get("token_cap")),
                            done, tui=tui, keybindings=keybindings))
                    if not isinstance(selected, dict) or selected.get("action") == "cancel":
                        return
                    if selected.get("action") == "clarify":
                        self.session.moments.send_user_message(
                            "Explain standard and deep research modes, their costs and review policy. Do not start research.",
                            {"deliverAs": "followUp"})
                        return
                    chosen_mode = str((selected.get("answers") or {}).get(
                        _MODE_QUESTION, choice["limits"]["mode"])).lower()
                    if chosen_mode not in ("standard", "deep"):
                        raise ValueError("Research mode must be Standard or Deep.")
                    questions = option_questions(chosen_mode, choice["plan_approval"])
                    result = await ctx.ui.custom(
                        lambda tui, _theme, keybindings, done: AskUserQuestionComponent(
                            questions,
                            done,
                            tui=tui,
                            keybindings=keybindings,
                        )
                    )
                    if not isinstance(result, dict) or result.get("action") == "cancel":
                        return
                    if result.get("action") == "clarify":
                        self.session.moments.send_user_message(
                            "I chose \"Chat about this\" in the research-options picker. Ask me what I want "
                            "to clarify and talk through depth, LO parallelism, Sister cards per LO, follow-up rounds, revisions, "
                            "the node limit, plan approval, the compaction threshold and the output limit; do not start "
                            "research yet.",
                            {"deliverAs": "followUp"},
                        )
                        return
                    answers = result.get("answers") or {}
                    approval = answers.get(_APPROVAL_QUESTION)
                    if approval is not None:
                        options = {"require approval": True, "automatic": False}
                        picked_approval = str(approval).strip().lower()
                        if picked_approval not in options:
                            raise ValueError("Plan approval must be Require approval or Automatic.")
                        choice["plan_approval"] = options[picked_approval]
                    picked = {"max_depth": answers.get(_DEPTH_QUESTION), "parallel": answers.get(_PARALLEL_QUESTION),
                              "sister_parallel": answers.get(_SISTER_PARALLEL_QUESTION),
                              "max_followups": answers.get(_ROUNDS_QUESTION),
                              "max_revisions": answers.get(_REVISIONS_QUESTION),
                              "max_nodes": answers.get(_NODES_QUESTION)}
                    picked.update(context_threshold=_parse_threshold(answers.get(_THRESHOLD_QUESTION)),
                                  max_output_tokens=_parse_output(answers.get(_OUTPUT_QUESTION)))
                    limits = modes.for_start({"mode": chosen_mode, **{k: v for k, v in picked.items() if v is not None}}, _cfg())
                    choice.update(limits={key: limits[key] for key in (*_OPTIONS.values(), "mode")},
                                  session=session_overrides.clean(limits))
                pending["choice"] = choice
                ctx.ui.notify(
                    f"Research mode enabled | {_limits_text(choice['limits'])} | "
                    f"plan approval {'required' if choice['plan_approval'] else 'automatic'}"
                    f"{_session_limits_text(choice['session'])} | "
                    f"workspace {choice['workspace']}. Your next regular message becomes the "
                    "research question; this Last Order writes the brief and root plan together.",
                    "info",
                )
            except (ValueError, RuntimeError) as error:
                ctx.ui.notify(str(error), "error")

        def _sync_goal_footer(ctx, target):
            set_status = getattr(getattr(ctx, "ui", None), "setStatus", None)
            if not callable(set_status):
                return
            if not target or target.get("status") not in {"running", "paused", "waiting_decision", "blocked"}:
                set_status("goal", None)
                return
            obj = str(target.get("objective") or "").strip().replace("\n", " ")
            title = obj[:26] + ("…" if len(obj) > 26 else "")
            badge = {"running": "●", "paused": "⏸", "waiting_decision": "?", "blocked": "!"}.get(target["status"], "●")
            set_status("goal", f"{badge} 目标: {title} ({target.get('budgetSpent', 0)}/{target.get('budgetCap', 0)})")

        async def local_goal_handler(raw, ctx):
            from pathlib import Path
            from misaka.cli import goal_local
            from misaka.core import goal as goal_core
            from misaka.core.research.actions import ResearchSpec, start_research

            workspace = _workspace(ctx)
            root = Path(workspace).resolve()
            text = str(raw or "").strip()
            parts = text.split()
            wid = goal_local._workspace_id(root)
            gcon = goal_local.connect(root)
            try:
                if not parts or parts[0] == "list":
                    summary = goal_local._describe_local(goal_core.list_goals(gcon, wid, root=root))
                    ctx.ui.notify(summary, "info")
                    return
                cmd = parts[0]
                if cmd in {"show", "status"}:
                    gid = parts[1] if len(parts) > 1 else None
                    target = goal_local._resolve_target(gcon, root, wid, gid)
                    _sync_goal_footer(ctx, target)
                    lines = [goal_local._describe_local(target)]
                    run_ids = target.get("runIds") or []
                    if run_ids:
                        run_status = await asyncio.to_thread(_status, con, run_ids[-1], workspace)
                        if run_status:
                            lines.append(run_status)
                    ctx.ui.notify("\n".join(lines), "info")
                    return
                if cmd in {"pause", "stop"}:
                    gid = parts[1] if len(parts) > 1 else None
                    target = goal_local._resolve_target(gcon, root, wid, gid)
                    updated = (
                        goal_core.pause_goal(gcon, target["id"], root=root, reason="user_paused")
                        if cmd == "pause"
                        else goal_core.stop_goal(gcon, target["id"], root=root, reason="user_stopped")
                    )
                    _sync_goal_footer(ctx, updated)
                    run_ids = updated.get("runIds") or []
                    if run_ids:
                        active_run = _find_run(con, run_ids[-1], workspace, active=True)
                        if active_run and active_run["status"] in runs.ACTIVE:
                            runs.request_stop(con, active_run["id"])
                            if runs.driverless(active_run):
                                launch(active_run["id"], ctx, settling=True)
                    ctx.ui.notify(goal_local._describe_local(updated), "info")
                    return
                if cmd == "resume":
                    gid = parts[1] if len(parts) > 1 else None
                    target = goal_local._resolve_target(gcon, root, wid, gid)
                    updated = goal_core.resume_goal(gcon, target["id"], root=root)
                    _sync_goal_footer(ctx, updated)
                    run_ids = updated.get("runIds") or []
                    if run_ids:
                        rid, task = resume_driver(
                            {"action": "resume", "run_id": run_ids[-1]},
                            ctx,
                            acknowledge=lambda r: ctx.ui.notify(f"已接管持续目标研究 {r}。", "info"),
                        )
                        if task is None:
                            ctx.ui.notify(f"持续目标 {updated['id']}（研究 {rid}）已在当前会话运行中。", "info")
                        else:
                            ctx.ui.notify(f"已恢复持续目标 {updated['id']}，正在继续推进研究 {rid}。", "info")
                        return
                    ctx.ui.notify(goal_local._describe_local(updated), "info")
                    return

                if not ctx.isIdle():
                    ctx.ui.notify("当前对话仍在输出，请等待本轮结束后再输入 /goal。", "error")
                    return
                if starts or drivers:
                    ctx.ui.notify("当前窗口已有进行中的研究，请先用 /goal pause 或 /goal stop 暂停/停止。", "info")
                    return

                confirmed = goal_local.create_and_confirm_local_goal(
                    gcon,
                    root,
                    text,
                    mode="standard",
                    budget_cap=goal_local.DEFAULT_BUDGET,
                    closeout_reserve=goal_local.DEFAULT_RESERVE,
                )
                cfg = _cfg()
                limits = modes.for_start(
                    {"mode": "standard", "plan_approval": False, "max_calls": goal_local.DEFAULT_BUDGET},
                    cfg,
                )
                run = await start_research(ResearchSpec(
                    con=con,
                    workspace=workspace,
                    question=text,
                    limits={**limits, "plan_approval": False},
                    origin_session=getattr(getattr(ctx, "sessionManager", None), "sessionId", None),
                ))
                goal_local._bind_run_safely(gcon, confirmed["id"], str(run["id"]), root, confirmed)
                _sync_goal_footer(ctx, confirmed)
                self.session.moments.send_message(
                    {"customType": "research-discipline", "display": True,
                     "content": f"持续目标 {confirmed['id']} 已启动（研究 {run['id']}），当前按范围内自动执行推进。",
                     "details": {"run_id": run["id"], "goal_id": confirmed["id"]}},
                    {"deliverAs": "followUp", "triggerTurn": False},
                )
                launch(run["id"], ctx)
                ctx.ui.notify(
                    f"已启动持续目标 {confirmed['id']}（研究 {run['id']}）· 范围内自动执行。"
                    "随时可用 /goal status 查看进度，/goal pause 暂停，/goal stop 停止。",
                    "info",
                )
            finally:
                gcon.close()

        self.commands.append(CoreCommand(
            "research", "Start a persistent Research Workflow run, or check, stop, close, or resume one.", command,
            request_handler=resume_request,
        ))
        from misaka.cli.goal import slash
        self.commands.append(CoreCommand(
            "goal",
            "Start or manage a persistent local research goal: /goal <objective> | status | pause | resume | stop | connect.",
            slash(local_handler=local_goal_handler),
        ))

        async def cleanup(_event, _ctx):
            startup_tasks = list(starts)
            for task in startup_tasks:
                task.cancel()
            live = list(drivers.items())
            for _run_id, task in live:
                if not task.done():
                    task.cancel()
            if live:
                await asyncio.gather(*(task for _run_id, task in live), return_exceptions=True)
            if startup_tasks:
                await asyncio.gather(*startup_tasks, return_exceptions=True)
            for run_id, _task in live:
                current = runs.get(con, run_id)
                if current and current["status"] == "stopping" and not current["driver_lock"]:
                    saved = current["root_session"]
                    here = getattr(getattr(self.session, "sessionManager", None), "sessionFile", None)
                    owner = self.session if not saved or (here and home.folded(saved) == home.folded(here)) else None
                    await workflow.run(con, dict(_cfg()), spawner, run_id=run_id, session=owner)

        self._cleanup = cleanup
        self.panel_reopen = None
        self._launch = launch
        self._sync_goal_footer = _sync_goal_footer

    def attach(self, session):
        self.session = session

    async def session_start(self, event, ctx):
        try:
            from pathlib import Path
            from misaka.cli import goal_local
            from misaka.core import goal as goal_core

            root = Path(_workspace(ctx)).resolve()
            if (root / ".misaka" / "goals.db").exists():
                gcon = goal_local.connect(root)
                try:
                    current = goal_core.current_goal(gcon, goal_local._workspace_id(root), root=root)
                    self._sync_goal_footer(ctx, current)
                finally:
                    gcon.close()
        except Exception:  # noqa: BLE001
            pass
        pending = self._settle_orphans(ctx)
        ticket, self.panel_reopen = self.panel_reopen, None
        if ticket:
            notify = getattr(getattr(ctx, "ui", None), "notify", None)
            try:
                grant, notice = await reopen.consume(_con(), ticket, self.session)
            except (OSError, RuntimeError, ValueError, TypeError, sqlite3.Error):
                grant, notice = None, "无法核实自动接续条件。请用 /research status 检查研究状态。"
            if notice and callable(notify):
                notify(notice, "info")
            if grant:
                rid = grant.run_id

                def acknowledge():
                    if callable(notify):
                        notify(f"研究 {rid} 已从上次中断处接续。", "info")

                manager = self.session.sessionManager
                handoff = workflow.ResumeHandoff(manager.getSessionFile(), acknowledge, automatic=grant)
                self._launch(rid, ctx, handoff=handoff)
            # An uncapped run owns its once-per-interruption notice, even on a later click.
            pending = [item for item in pending if item != ticket[0]]
        manager = getattr(self.session, "sessionManager", None)
        if manager is not None:
            manager.researchRecoveryPending = list(pending)
        if not pending:
            return
        get_tool = getattr(getattr(self.session, "extensionRunner", None), "getToolDefinition", None)
        if callable(get_tool) and get_tool("misaka_research_resume_assistant") is not None:
            # The extension owns the prompt. Hand it the runs instead of assuming it prompted:
            # a refresh that fails there must not leave the user without any hint.
            return
        notify = getattr(getattr(ctx, "ui", None), "notify", None)
        if callable(notify):
            for run_id in pending:
                hint = await recovery.for_run(_con(), run_id)
                if not hint and (current := runs.get(_con(), run_id)):
                    request = modes.pending(_con(), current)
                    hint = modes.describe(request) if request else recovery.manual_action(run_id, current["status"])
                if hint:
                    notify(hint, "info")

    async def input(self, event, ctx):
        return await self._capture_question(event, ctx)

    async def context(self, event, ctx):
        """What the model sees of the run, without editing the transcript or tool pairs: the
        status ticks of every node and card (still displayed) and the completion notices of
        research cards the phases already consumed are left out -- a run of a dozen nodes puts
        hundreds of them in the root window, and they were the bulk of what compaction ate --
        and so are the notes announcing work the root node's next phase hands this Last Order
        (``workflow.ANNOUNCES_PHASE``; another node's stay, they are news here), a delivered
        final report archives its superseded drafts, and while a run of this
        conversation is open its rules stand at the head of the request, rebuilt each time from
        the board rather than remembered from the transcript."""
        messages = event["messages"]
        session_id = getattr(getattr(ctx, "sessionManager", None), "sessionId", None)
        try:
            con = _con()
            own_runs = runs.for_session(con, session_id)
            own_roots = {root["id"] for run in own_runs if run["status"] in runs.ACTIVE
                         and (root := runs.root(con, run["id"])) is not None}
        except Exception:  # noqa: BLE001 - the board is not this hook's to fail the request over
            own_runs, own_roots = [], set()
        notice = mode_notice(own_runs)
        active = {run["id"] for run in own_runs if run["status"] in runs.ACTIVE}
        delivered = {read_field(message, "details", {}).get("run_id") for message in messages
                     if read_field(message, "customType") == "research-final"
                     and (read_field(message, "details") or {}).get("final_artifact")}
        out, drafting, changed = [], False, bool(notice)
        if notice:
            out.append({"role": "custom", "customType": "research-mode", "display": False,
                        "content": notice, "timestamp": int(time.time() * 1000)})
        for message in messages:
            role, kind = read_field(message, "role"), read_field(message, "customType")
            if role == "custom" and (_feed_noise(kind, read_field(message, "details") or {}, active)
                                     or workflow.announces_phase_of(message, own_roots)):
                changed = True
                continue
            if kind == "research-draft-reminder":
                if (read_field(message, "details") or {}).get("run_id") in delivered:
                    changed = True
                    continue
            elif kind == "research-phase" and delivered:
                details = read_field(message, "details") or {}
                drafting = details.get("stage") == "adjudication_draft" and details.get("run_id") in delivered
                if drafting:
                    changed = True
                    out.append({"role": "custom", "customType": kind, "display": False, "details": details,
                                "timestamp": read_field(message, "timestamp"),
                                "content": f"Archived adjudication drafting phase for {details['run_id']}. "
                                           "Use its delivered final report, not its superseded working drafts."})
                    continue
            elif role == "user" or (role == "custom" and kind not in {"research-progress", "sister-notification"}):
                drafting = False
            elif (role == "assistant" and drafting and read_field(message, "stopReason") == "stop"
                  and not any(read_field(part, "type") == "toolCall" for part in read_field(message, "content", []))):
                drafting = False
                changed = True
                continue
            out.append(message)
        return {"messages": out} if changed else None

    async def session_shutdown(self, event, ctx):
        await self._cleanup(event, ctx)


TICK_STAGES = {"tasks", "node", "assigned", "red_team", "divergence", "planning", "deciding", "reconciling", "level"}


def _feed_noise(kind, details, active_runs=frozenset()):
    """A custom message of the run's feed that the model has no use for: a status tick, or the
    completion notice of a research card whose result the phase turn already read -- which is
    only ever true while that run's driver is running; a card finishing under a paused run is
    news for Last Order (2026-09-18, B26)."""
    if kind == "research-mode-choice":
        return True
    if kind == "research-progress":
        return details.get("stage") in TICK_STAGES
    if kind == "sister-notification":
        research = details.get("research") or {}
        return (bool(research) and research.get("run_id") in active_runs
                and details.get("boardStatus", details.get("status")) == "done")
    return False


PAUSED_STATUSES = {"failed", "stopped"}


def mode_notice(own_runs):
    """The standing notice for the runs a conversation started: the workflow discipline while
    any of them is being driven, the paused notice while none is and some are not finished,
    nothing once they are all done (or there never were any)."""
    active = [run for run in own_runs if run["status"] in runs.ACTIVE]
    if active:
        ids = ", ".join(run["id"] for run in active)
        standard = [r["id"] for r in active if "limits_json" in r and modes.is_standard(r)]
        discipline = workflow.STANDARD_DISCIPLINE if len(standard) == len(active) else workflow.RESEARCH_DISCIPLINE
        if standard and len(standard) != len(active):
            discipline += f"\nFor {', '.join(standard)} use the standard workflow only.\n" + workflow.STANDARD_DISCIPLINE
        return f"{discipline.rstrip()}\nActive research run(s) of this conversation: {ids}."
    paused = [run for run in own_runs if run["status"] in PAUSED_STATUSES]
    if paused:
        return workflow.RESEARCH_PAUSED.format(
            run_ids=", ".join(run["id"] for run in paused),
            statuses=", ".join(sorted({run["status"] for run in paused})))
    return None


SESSION_KINDS = {"foreground", "dm"}
ROLES = {"last_order"}


def part(spec):
    from misaka.core.research.wiring.node import node_identity
    if spec.workflow_context or getattr(spec, "node", None) or node_identity():
        return None
    return ResearchPart()
