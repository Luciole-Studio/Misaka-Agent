"""Research as the owner of its cards, answering what the board asks of a workflow (``platform.owners``).

Everything the board used to know about research lives here: a card's run and node, the run's own
session settings, the red-team and divergence-review fields of a card note and the checks on their
submission, the guard that keeps ordinary board tools off a driven card, the run's token cap, who a
message sent from inside a run means, and the run's chat. A card's scope is its run, its unit the node.
"""

from __future__ import annotations

import json
import sqlite3
from asyncio import CancelledError
from contextlib import contextmanager, nullcontext
from pathlib import Path

from pydantic import Field

from misaka.core.platform import owners
from misaka.core.platform import tasks as task_store
from misaka.core.research import runs


def _has_runs(con):
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_runs'").fetchone())


class CardCutRecovery:
    """A truncated argument never changes a draft. Ask for a smaller unit once."""

    def __init__(self):
        self.previous = frozenset()

    def __call__(self, names):
        repeated = bool(self.previous & names)
        self.previous = names
        if repeated:
            return "Repeated truncation without progress. No part of either operation was executed.", True
        hint = "Send a much smaller complete call. Do not repeat the full payload."
        if "misaka_card_complete" in names:
            hint += (" Save just the next short section (about 500 words) with more=true. "
                     "Use its returned base_version for the next piece. Omit more on the last piece.")
        return hint, False


@contextmanager
def _trace_card(run_id, diagnostics, card_id, generation, attempt, **stage):
    from misaka.ai.runtime_observation import observation_context
    from misaka.core.runtime_trace import scope_event, trace_scope

    with (trace_scope(run_id, diagnostics, card_id=card_id, generation=generation, attempt=attempt),
          observation_context(**stage)):
        import os

        from misaka.agent.agent_loop import truncated_tool_recovery
        from misaka.core.research.scope import RUN_ENV

        token = (truncated_tool_recovery.set(CardCutRecovery())
                 if os.environ.get(RUN_ENV) == run_id else None)
        scope_event("card_started", status="started")
        state = "failed"
        try:
            yield
            state = "finished"
        except (CancelledError, KeyboardInterrupt):
            state = "cancelled"
            raise
        finally:
            if token is not None:
                truncated_tool_recovery.reset(token)
            scope_event("card_finished", status=state)


TOOL_DESCRIPTIONS = {
    "misaka_research_assign": ("Submit or revise this phase's research plan -- its cards and, in a node's first plan, "
                               "its forks; recording it is not a launch receipt."),
    "misaka_research_start": ("Record the user's explicit go-ahead for the pending research plan or reconciliation "
                              "through its owning session."),
    "misaka_research_dispose": ("Answer every material red-team issue of this node: revise, rebut, concede, covered, "
                                "park or branch; corrections stay in the node."),
    "misaka_research_dispose_objections": ("Answer every substantive member objection on this node, distinguishing "
                                           "answer, disposition, and correction."),
    "misaka_research_decide": "Record the forks this node opens and why the alternatives not taken are not opened.",
    "misaka_research_reconcile": ("Reconcile the research graph at a level: open options as nodes, join finished "
                                  "nodes, review coverage claims across lines, record options not pursued and "
                                  "relations between nodes."),
    "misaka_research_dissolve": ("Record that a conclusion dissolves a question rather than answering it; dissolving "
                                 "the research question waits for the user's consent."),
    "misaka_research_consent": ("Record the user's decision on dissolving the research question, once they have "
                                "decided in conversation."),
    "misaka_research_relate": "Record connections between research nodes that the survey brings to light.",
    "misaka_research_withdraw": "Withdraw the pending research round when the user chooses to conclude without it.",
    "misaka_research_skip": "Skip the current research node only when the user chooses that outcome.",
    "misaka_research_retry": "Run a failed research node again without waiting for the level to end.",
}


GITIGNORE = """# research source bundles: rebuilt at every settle, hard links of files kept elsewhere
nodes/**/SOURCES.md
nodes/**/sources/
nodes/**/.SOURCES-*.part
final/*-SOURCES.md
final/*-sources/
final/.SOURCES-*.part
"""


class ResearchOwner(owners.CardOwner):
    name = "research"
    scope_label = "research run"
    token_cap_setting = "research.token_cap"
    resume_command = "/research resume"
    rate_limit_max_attempts = 5
    consultation_events = frozenset({"research_objection"})

    def inline_submission(self, context):
        return context.get("kind") == "research"

    def request_guard(self):
        import os

        from misaka.core.research.scope import SCOPE_ENV, StudyCall

        return StudyCall if os.environ.get(SCOPE_ENV) else None

    def card(self, con, task_id):
        context = runs.task_context(con, task_id)
        if not context:
            return None
        run = runs.get(con, context["run_id"])
        return {**context, "scope": context["run_id"], "mode": runs.limits(run).get("mode", "deep")}

    def session_overrides(self, con, context):
        return runs.session_overrides(runs.get(con, context["run_id"]))

    @staticmethod
    def _review_request(con, task, context):
        red = context["kind"] == "red_team"
        event = "research_review" if red else "divergence_review"
        version = int(context.get("round") or 1) if red else 1
        for row in con.execute("SELECT payload FROM events WHERE task_id=? AND kind=? ORDER BY id DESC",
                               (task["id"], event)):
            request = json.loads(row[0] or "{}")
            if int(task["generation"]) > int(request.get("from_generation", 0)):
                return int(request.get("round") or version), request
        return version, {}

    def resumed_contract(self, con, task, context):
        """A fresh process has no continuation message. Derive the same review from the Board."""
        if context["kind"] not in {"red_team", "divergence"} or not task.get("output_dir"):
            return None
        number, request = self._review_request(con, task, context)
        if number <= 1 or not request.get("from_generation"):
            return None
        from misaka.core.platform import prompt_guard
        from misaka.core.research import views, workflow

        red = context["kind"] == "red_team"
        version = number if red else int(request["version"])
        run = runs.get(con, context["run_id"])
        node = runs.node(con, context["node_id"])
        name = runs.versioned("critique.md" if red else "divergence.md", number)
        target = Path(task["output_dir"]) / name
        reviews = views.syntheses(con, run, node)
        if not 1 <= version <= len(reviews):
            return (f"## deliverable\n{name}\nThe requested synthesis version {version} is unavailable. "
                    "Ask the coordinator for the exact version before proceeding. Preserve earlier reviews.")
        heading = (f"## deliverable\n{name}\n\n## Current assignment\n"
                   f"Review round {number} concerns synthesis version {version} at "
                   f"`{runs.artifact_path(reviews[version-1])}`. Leave all previously submitted files unchanged. "
                   f"Save this review only at `{target}`. ")
        if not target.is_file():
            if red:
                brief = workflow._red_team_brief(con, run, node, version, task["assignee"], save_deliberation=False)
            else:
                brief = workflow._divergence_brief(con, run, node, version, round=number)
            return heading + "\n" + brief
        event, field = ("research_critique", "issues") if red else ("research_divergence", "alternatives")
        raw = task_store.latest_payload(con, task["id"], event, generation=task["generation"])
        note = json.loads(raw or "{}").get(field)
        summary = (heading + "The current file already exists. Read it first, compare it with this exact "
                   "synthesis and finish only the missing checks. Reuse the saved work. Check the complete "
                   f"list of {field} and explicitly record it under {field} with misaka_card_note in this "
                   "attempt. Then submit with misaka_card_complete. Prior notes have no submission authority.")
        if int(task["generation"]) > int(request["from_generation"]) + 1:
            summary += (" This file may predate your current generation. Explicitly save the checked "
                        "review with write or edit before submitting, even if the conclusions still hold. "
                        "Do not edit earlier versions.")
        if isinstance(note, list):
            summary += "\n" + prompt_guard.untrusted("prior-review-notes", json.dumps(note, ensure_ascii=False))
        return summary

    def card_tracker(self):
        from misaka.core.research.progress import Progress

        return Progress()

    async def check_findings(self, con, row, findings):
        import asyncio

        import os

        from misaka.core.research import locators, scope, verification

        pending = [] if os.environ.get(scope.SCOPE_ENV) == str(row["workspace"]) else None
        await asyncio.to_thread(verification.check_note, row["workspace"], findings, locators.scope_paths(con, row),
                                unresolved=pending)
        return pending

    def configure_card_session(self, flags, assembly, task):
        from misaka.core.research.scope import restrict_session

        restrict_session(flags, assembly, output=task.get("output_dir"))

    def card_trace(self, con, context, *, card_id, generation, attempt_id):
        run = runs.get(con, context["run_id"])
        if run is None:
            return nullcontext()
        attempt = task_store.get_run(con, attempt_id) if attempt_id else None
        return _trace_card(run["id"], runs.diagnostics_enabled(run), card_id, generation,
                           attempt["attempt"] if attempt is not None else None,
                           node_id=context.get("node_id"), phase=context.get("kind"),
                           research_mode=runs.limits(run).get("mode", "deep"))

    def card_output_limit(self, con, row, context, session, message):
        from misaka.core.research import card_drafts

        return card_drafts.checkpoint_cut(con, row, context, session, message)

    def submit_text(self, con, row, call_id, text, *, base=0, more=False):
        from misaka.core.research import card_drafts

        return card_drafts.submit_text(con, row, call_id, text, base=base, more=more)

    def card_deleted(self, con, task_id):
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_cards'").fetchone():
            con.execute("DELETE FROM research_cards WHERE task_id=?", (task_id,))

    def note_fields(self):
        from misaka.core.research.commands import Alternative, Issue, MemberObjection

        return {
            "issues": (list[Issue] | None, Field(
                None, description="Red-team cards: complete issue list for your node Last Order; [] means no issues.")),
            "alternatives": (list[Alternative] | None, Field(
                None, description="Divergence-review cards: the complete list of alternatives; [] means none.")),
            "objections": (list[MemberObjection] | None, Field(
                None, description=("Assigned research cards (opt-in): substantive objections tied to this card, "
                                   "with evidence, impact, minimal_check, change_condition, and optional finding_id."))),
        }

    def note(self, con, task_id, context, values, record):
        recorded = []
        if values.get("issues") is not None:
            if not context or context["kind"] not in runs.CRITIQUE_KINDS:
                raise ValueError("Only this node's red-team card may record critique issues.")
            if not record("research_critique", {"issues": [item.model_dump() for item in values["issues"]]}):
                raise ValueError("Card ownership changed before its review was recorded.")
            recorded.append(f"{len(values['issues'])} issue(s)")
        if values.get("alternatives") is not None:
            if not context or context["kind"] != "divergence":
                raise ValueError("Only this node's divergence-review card may record alternatives.")
            if not record("research_divergence", {"alternatives": [item.model_dump() for item in values["alternatives"]]}):
                raise ValueError("Card ownership changed before its alternatives were recorded.")
            recorded.append(f"{len(values['alternatives'])} alternative(s)")
        if values.get("objections") is not None:
            if not context or context["kind"] != "research":
                raise ValueError("Only an ordinary assigned research card may file member objections.")
            incoming = [item.model_dump() for item in values["objections"]]
            if incoming:
                row = task_store.get(con, task_id)
                generation = int(row["generation"]) if row is not None else None
                raw_prev = (task_store.latest_payload(con, task_id, "research_objection", generation=generation)
                            if generation is not None else None)
                previous = (json.loads(raw_prev or "{}").get("objections") or []) if raw_prev else []
                merged = [*previous, *(item for item in incoming if item not in previous)]
                if not record("research_objection", {"objections": merged, "card_id": task_id,
                                                     "round": int(context.get("round") or 1)}):
                    raise ValueError("Card ownership changed before its objections were recorded.")
                recorded.append(f"{len(incoming)} objection(s)")
        return recorded

    def submission(self, con, task, context, submission, attempt_payload):
        from misaka.core.network.worker import IncompleteSubmission
        from misaka.core.research import card_drafts

        if submission.get("findings"):
            from misaka.core.research.locators import captured_digest, scope_paths
            allowed = scope_paths(con, task)
            pinned = {}
            for item in submission["findings"]:
                sources = [item.get("source_file")]
                if doc := item.get("doc_id"):
                    sources.append(f"doc:{doc}" + (f"#p{item['page']}" if item.get("page") else ""))
                for source in sources:
                    if source and source not in pinned:
                        pinned[source] = captured_digest(source, task["workspace"], allowed=allowed)
            submission["evidence_digests"] = pinned
        if expected := card_drafts.check_submission(con, task, context):
            submission["expected_artifact_digests"] = expected
            # Index the sealed text only. A label is a candidate for inspection,
            # never proof that the member read it or verified the interpretation.
            for path in expected:
                text = Path(task["workspace"], path).read_text(encoding="utf-8")
                if candidates := card_drafts.candidate_index(text):
                    submission["candidate_passages"] = candidates
        critique = attempt_payload("research_critique")
        if critique is not None:
            submission["issues"] = critique["issues"]
        divergence = attempt_payload("research_divergence")
        if divergence is not None:
            submission["alternatives"] = divergence["alternatives"]
        objections = attempt_payload("research_objection")
        if objections is not None and objections.get("objections"):
            submission["objections"] = objections["objections"]
        if context["kind"] in runs.CRITIQUE_KINDS and "issues" not in submission:
            raise IncompleteSubmission(
                "Record the red-team issues with misaka_card_note before completing the card "
                "(issues=[] if none)."
            )
        if context["kind"] == "divergence" and "alternatives" not in submission:
            raise IncompleteSubmission(
                "Record the alternatives with misaka_card_note before completing the card "
                "(alternatives=[] if none)."
            )
        if context["kind"] in {"red_team", "divergence"}:
            # Re-reviews reuse the card. The generation can also change on a retry,
            # so only the recorded review request identifies the conclusion version.
            red = context["kind"] == "red_team"
            version, _request = self._review_request(con, task, context)
            if version > 1:
                primary = "critique.md" if red else "divergence.md"
                kind = "critique" if red else "divergence"
                for item in runs.artifacts(con, context["run_id"], task_id=task["id"], kind=kind):
                    prior = runs.version_of(item["path"], primary)
                    if prior is not None and prior < version:
                        try:
                            runs.artifact_text(item)
                            rel = Path(item["path"]).relative_to(Path(task["workspace"]).resolve()).as_posix()
                            if rel in submission.get("artifacts", ()):
                                submission.setdefault("expected_artifact_digests", {})[rel] = item["sha256"]
                        except (ValueError, OSError) as exc:
                            raise IncompleteSubmission(
                                f"The prior review {Path(item['path']).name} changed. "
                                "Restore the accepted version before submitting this round."
                            ) from exc
            from misaka.core.network.worker import contract_deliverable

            declared = contract_deliverable(task) if version == 1 else None
            name = declared or runs.versioned("critique.md" if red else "divergence.md", version)
            workspace = Path(task["workspace"]).resolve()
            target = Path(task["output_dir"]) / name
            relative = target.relative_to(workspace).as_posix()
            if (target.resolve() != target or not target.is_file() or not target.stat().st_size
                    or relative not in submission.get("artifacts", ())):
                raise IncompleteSubmission(
                    f"Save or copy your review to the card's own file {relative} in this attempt, "
                    "then complete this card again.")

    def guard(self, con, task_id, context):
        raise ValueError(
            f"Card {task_id} belongs to research run {context['run_id']}; its driver owns "
            "assignment, dependencies and review. Use the current research phase tools, "
            f"or ask the user to run /research resume {context['run_id']} for a paused run."
        )

    def requires_card_file(self, context):
        return context["kind"] == "research"

    def reads_results(self, con, context):
        try:
            return runs.is_active(con, context["run_id"])
        except Exception:  # noqa: BLE001 - a broken board must not silence the notification; wake LO
            return False

    def budget_scope(self, con, task_id):
        """The run a card (or the run itself) is capped with, and every card of that run."""
        if not task_id or not _has_runs(con):
            return None
        run = con.execute("SELECT id FROM research_runs WHERE id=?", (str(task_id),)).fetchone()
        if run is None:
            run = con.execute("SELECT run_id FROM research_cards WHERE task_id=?", (str(task_id),)).fetchone()
        if run is None:
            return None
        run_id = run[0]
        return {run_id, *(row[0] for row in con.execute(
            "SELECT task_id FROM research_cards WHERE run_id=?", (run_id,)))}

    def sender_scope(self, con, task_id, session_id):
        """The run and node the sender works on: her card's node, or the node whose Last Order
        conversation she is; a run's window outside its nodes has no node."""
        try:
            if task_id:
                row = con.execute("SELECT run_id, branch_id FROM research_cards WHERE task_id=?", (task_id,)).fetchone()
                if row:
                    return row["run_id"], row["branch_id"]
            if session_id:
                tail = f"%{session_id}.jsonl"
                row = con.execute("SELECT run_id, id FROM research_execution WHERE session_file LIKE ?",
                                  (tail,)).fetchone()
                if row:
                    return row["run_id"], row["id"]
                row = con.execute("SELECT id FROM research_runs WHERE origin_session=? OR root_session LIKE ?",
                                  (session_id, tail)).fetchone()
                if row:
                    return row["id"], None
        except sqlite3.OperationalError:
            pass
        return None, None

    def unit_session_file(self, con, unit):
        row = con.execute("SELECT session_file FROM research_execution WHERE id=?", (unit,)).fetchone()
        return row["session_file"] if row else None

    def scope_cards(self, con, scope):
        return [(row["task_id"], row["branch_id"]) for row in con.execute(
            "SELECT task_id, branch_id FROM research_cards WHERE run_id=?", (scope,))]

    def chat_scopes(self, con, session_id):
        if not _has_runs(con):
            return []
        return [row["id"] for row in con.execute("SELECT id FROM research_runs WHERE origin_session=?", (session_id,))]

    def owns_chat(self, con, scope, session_id):
        return bool(con.execute("SELECT 1 FROM research_runs WHERE id=? AND origin_session=?",
                                (scope, session_id)).fetchone())

    def progress(self, scope, payload):
        content = f"Research `{scope}` | depth {payload['depth']} | node {payload['node_id']} | {payload['message']}"
        if payload.get("plan"):
            content += "\n```json\n" + json.dumps(payload["plan"], ensure_ascii=False, indent=2) + "\n```"
        for item in ([] if payload.get("plan") else payload.get("tasks") or []):
            content += f"\n- {item['title']} → Sister {item['assignee']}"
            if item.get("dependencies"):
                content += f" (depends on {', '.join(item['dependencies'])})"
        if payload.get("red_team") and not payload.get("plan"):
            content += "\nRed team: " + json.dumps(payload["red_team"], ensure_ascii=False)
        return "research-progress", content

    def system_context(self, session, tool_names, system_prompt, sister_id):
        from misaka.core.research.prompting import system_context

        return system_context(session, tool_names, system_prompt, sister_id=sister_id) or ""

    def tool_descriptions(self):
        return dict(TOOL_DESCRIPTIONS)

    def coordination_note(self, tool_names):
        if any(name in TOOL_DESCRIPTIONS for name in tool_names):
            return ("In Research, the driver creates and launches the planned cards after the applicable phase gate. "
                    "Do not duplicate those assignments through ordinary board tools or messages.")
        return ""

    def card_discipline(self, context):
        from misaka.core.research.planner import RESEARCH_SISTER_DISCIPLINE

        if context and context.get("mode") == "standard":
            return RESEARCH_SISTER_DISCIPLINE + (
                "\nThis is a focused study. Use the smallest deliverable that answers the assigned question, "
                "typically one table or a few sentences for routine facts. Include exact locators and limitations. "
                "Submit once with misaka_card_complete. Do not reprint the material or write a second report.\n")
        return RESEARCH_SISTER_DISCIPLINE

    def borrowed_tools(self, collector):
        from misaka.core.research import tools as research_tools

        research_tools.register(collector)

    def owns_window(self):
        from misaka.core.research.wiring.node import node_identity

        return node_identity() is not None

    def catalog(self, con):
        if not _has_runs(con):
            return {}, {}, {}
        scopes = {row["id"]: row for row in runs.listing(con)}
        units = {row["id"]: row for run_id in scopes for row in runs.nodes(con, run_id)}
        cards = {row["task_id"]: dict(row) for row in con.execute("SELECT * FROM research_cards")}
        return scopes, units, cards

    def session_dirs(self):
        return frozenset({"research"})

    def session_place(self, parts, units):
        """A run's Last Order conversations live under ``research/<run>--root-lo`` and
        ``research/<run>--node-<node>`` (``runs.session_dir``)."""
        if len(parts) < 3 or parts[0] != "research":
            return None
        run_parts = parts[1].split("--", 3)
        if len(run_parts) < 2:
            return None
        run, scope = run_parts[0], run_parts[1]
        if scope == "root-lo":
            root = next((unit for unit in units.values() if unit["run_id"] == run and unit["depth"] == 0), None)
            return run, root["id"] if root else None, True
        if scope.startswith("node-"):
            return run, scope[5:], True
        return run, None, False

    def token_cap(self):
        """settings.json ``research.token_cap``: what one run may spend (0 = none)."""
        from misaka.config.product import setting

        return max(0, setting("research", "token_cap", 0, int))

    def beast_at(self):
        """settings.json ``research.beast_at``: the share of the cap where cards switch to beast mode."""
        from misaka.config.product import setting

        return setting("research", "beast_at", 0.85, float)

    def read_only_tools(self):
        return frozenset({"misaka_research_view"})

    def owns_card_process(self, argv):
        module = next((argv[i + 1] for i in range(len(argv) - 1) if argv[i] == "-m"), None)
        return module == "misaka.cli.research_node" and "--run-card" in argv

    def gitignore(self):
        return GITIGNORE

    def frozen_refusal(self, target):
        return runs.frozen_refusal(target)


def install():
    """Make research the owner of its cards in this process (``misaka.cli.bootstrap``)."""
    owners.register(ResearchOwner())
