"""User-selected research contracts. A model may describe a conflict but cannot deepen a run."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from misaka.core import graph
from misaka.core.platform import budget
from misaka.core.research import runs

STANDARD = {
    "max_depth": 0,
    "parallel": 1,
    "sister_parallel": 3,
    "max_followups": 1,
    "max_revisions": 0,
    "max_nodes": 1,
}
GRAPH_OPTIONS = {"max_depth", "max_nodes", "max_followups", "max_revisions", "parallel"}
_REQUEST = "mode:request"
_DECISION = "mode:decision"


def for_start(options, cfg, *, from_run=None):
    """Resolve defaults once at user ingress. Explicit legacy graph controls select full research."""
    spec = dict(options)
    if from_run is not None:
        if not from_run.startswith("r_") or len(from_run) <= 2:
            raise ValueError("--from-run requires the ID of a finished research run.")
        if spec.setdefault("mode", "deep") != "deep":
            raise ValueError("A linked research run requires deep mode.")
    if "mode" not in spec:
        spec["mode"] = "deep" if GRAPH_OPTIONS.intersection(spec) else cfg.get("research_mode", "standard")
    return runs.normalize_limits(spec)


def prior_report(con, run_id, workspace):
    """Only a sealed original inside this project can be a starting point for a new run."""
    from misaka.core.research.locators import captured_digest

    parent = runs.get(con, run_id)
    if not parent or Path(parent["workspace"]).resolve() != Path(workspace).resolve():
        raise ValueError("Choose a finished research run from this project.")
    source = runs.artifact(con, parent["final_artifact"])
    if (
        parent["status"] != "done"
        or not source
        or source["run_id"] != run_id
        or source["kind"] != "final"
        or source["branch_id"]
        or source["task_id"]
        or not source["sha256"]
    ):
        raise ValueError("Research must have a sealed final report before it can be linked.")
    if captured_digest(source["path"], workspace) != source["sha256"]:
        raise ValueError(
            "The original report changed or is inaccessible. Check the saved version before continuing."
        )
    return parent, source


def previous_id(con, run):
    links = runs.artifacts(con, run["id"], kind="prior_report", run_level=True)
    return json.loads(links[0]["metadata_json"])["from_run"] if links else None


def linked_prompt(con, run):
    """Pass just the original's locator. Its evidence, approvals and scope require a new assessment."""
    from misaka.core.platform import prompt_guard

    # Only a newly created deep run can link to a sealed study.
    if runs.limits(run).get("mode") != "deep":
        return ""
    refs = runs.artifacts(con, run["id"], kind="prior_report", run_level=True)
    if not refs:
        return ""
    (ref,) = refs
    metadata = json.loads(ref["metadata_json"])
    prior, original = prior_report(con, metadata["from_run"], run["workspace"])
    if (
        original["id"] != metadata["original_artifact"]
        or original["sha256"] != ref["sha256"]
        or original["path"] != ref["path"]
    ):
        raise ValueError("This continuation refers to another version of the original report.")
    data = {
        "run_id": prior["id"],
        "quality": quality(con, prior),
        "sha256": original["sha256"],
        "report": Path(ref["path"]).relative_to(Path(run["workspace"])).as_posix(),
    }
    return (
        "\n# Previous report\nUse the previous report only as a lead. Inspect the original sources. "
        "Do not change the sealed report. This new plan follows its own approval policy.\n"
        + prompt_guard.untrusted("prior-report", json.dumps(data, ensure_ascii=False))
    )


def mode(run):
    # The old layout sometimes had a single node. Its red team and final review must still run.
    if not run or "limits_json" not in run.keys():  # noqa: SIM118 - sqlite3.Row membership tests values
        return "deep"
    return runs.limits(run).get("mode", "deep")


def is_standard(run):
    return mode(run) == "standard"


def quality(con, run):
    if run["final_artifact"]:
        item = runs.artifact(con, run["final_artifact"])
        if item and item["run_id"] == run["id"] and item["kind"] == "final":
            try:
                value = json.loads(item["metadata_json"] or "{}").get("quality")
            except (AttributeError, ValueError, TypeError):
                return "unchecked"
            return value if value in ("verified", "limited", "needs_revision") else "unchecked"
    if run["status"] != "done" and _record(con, run, "quality:pending"):
        return "needs_revision"
    return "unchecked"


def check_scope(run, tasks, *, round):
    if not is_standard(run):
        return
    if round > 2 or len(tasks) > (3 if round == 1 else 1):
        raise ValueError(
            "Standard research supports 1–3 initial cards and one focused follow-up card. "
            "Combine related evidence checks or use deep research."
        )


class Dispute(BaseModel):
    """A risk alone never opens a branch or pauses the user."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    conflict: str = Field(min_length=1, max_length=500)
    impact: str = Field(min_length=1, max_length=500, description="How the core answer could change.")
    checked: str = Field(
        min_length=1, max_length=500, description="Which source checks and recalculations failed to resolve it."
    )
    requires_branch: str = Field(
        min_length=1, max_length=500, description="Why an independent line of work is essential."
    )
    source_count: int | None = Field(
        None, gt=0, strict=True, description="Distinct original sources still to check, only when known."
    )
    paths: list[str] = Field(
        min_length=1, max_length=3, description="One distinct, actionable research question per new branch."
    )


class Assessment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    risks: list[
        Literal[
            "conflict",
            "statistical",
            "calculation",
            "ocr",
            "versions",
            "causal",
            "counterevidence",
            "inconsistent",
        ]
    ] = Field(default_factory=list)
    dispute: Dispute | None = None


def assessment_key(round):
    return f"mode:assessment:{round}"


def _record(con, run, key):
    root = runs.root(con, run["id"])
    row = runs.action(con, run["id"], root["id"], key) if root else None
    return row["payload"] if row else None


def assessment(con, run):
    root = runs.root(con, run["id"])
    turn = runs.plan_round(con, run["id"], root["id"])
    return _record(con, run, assessment_key(turn)) or {}


_RISK_PATTERNS = {
    "conflict": r"(?:关键事实|核心证据|来源|证据).{0,18}(?:相互矛盾|冲突|相反)|conflicting (?:evidence|sources|accounts)",
    "statistical": r"多(?:元|变量)回归|回归系数|双重差分|多种样本口径|跨页表格|multiple regression|"
    r"difference[- ]in[- ]differences|\bOLS\b|adjusted (?:coefficient|regression)",
    "calculation": r"(?:复算|重算|核算).{0,40}(?:不一致|不符|超出|差异)|recomput\w*.{0,40}(?:disagree|mismatch|differs)",
    "ocr": r"(?:OCR|扫描|识别).{0,40}(?:识别不清|疑义|不清|漏印|误识|误读|负号|辨认|存疑|unclear|uncertain|sign|ambiguous)",
    "versions": r"(?:版本|文献|工作论文).{0,28}(?:混用|混淆|无法区分|不一致)|version (?:mismatch|conflict)",
    "causal": r"因果(?:推断|识别|效应|关系)|平行趋势|反事实假设|causal (?:effect|inference|identification)|parallel trends",
    "counterevidence": r"反方证据|相反证据|反例推翻|重要反证|counter[- ]?evidence|evidence against",
    "inconsistent": r"自相矛盾|正文.{0,16}(?:矛盾|不一致)|internal (?:contradiction|inconsistency)",
}


# Ignore narrowly phrased negative findings. A second clause or structured warning still counts.
_NEGATED_RISK = re.compile(
    r"\b(?:no|without) (?:conflicting (?:evidence|sources|accounts)|causal inference|counter[- ]?evidence)\b"
    r"|(?:没有|未发现|不存在|未见|并无)(?:关键|显著|实质性)?(?:冲突|差异|反方证据|相反证据|重要反证|自相矛盾)",
    re.IGNORECASE,
)


def review_risks(con, run, text):
    """One risk list for the independent reviewer. Assessments are additive, never a veto."""
    declared = assessment(con, run)
    reasons = set(declared.get("risks", []))
    if declared.get("dispute"):
        reasons.add("conflict")
    text = _NEGATED_RISK.sub("\n", text)
    for code, pattern in _RISK_PATTERNS.items():
        if re.search(pattern, text, re.IGNORECASE):
            reasons.add(code)
    return sorted(reasons)


def defers_choice(text):
    """Only an explicit invitation merits a second look. Disagreement alone is insufficient."""
    return bool(re.search(
        r"(?:是否|要不要|需不需要).{0,120}(?:深入|另开|增设|分支|继续研究).{0,80}"
        r"(?:由[你您]|请[你您]|请决定|选择|确认|[？?])"
        r"|(?:由[你您]|请[你您]).{0,35}(?:决定|选择|确认).{0,60}(?:深入|另开|分支|继续研究)"
        r"|(?:would you like|do you want|your (?:choice|decision)).{0,80}"
        r"(?:investigate further|continue the research|go deeper|open a branch)",
        text, re.IGNORECASE))


def assess_tool(con, run, node, turn, session_dir, session_file, *, after_save=False):
    from misaka.core.research import commands

    def validate(value):
        if value.get("dispute"):
            paths = [" ".join(x.split()) for x in value["dispute"]["paths"]]
            if any(not x or len(x) > 500 for x in paths) or len(set(paths)) != len(paths):
                raise ValueError("Each proposed branch must be a distinct question of 1–500 characters.")
            value["dispute"]["paths"] = paths
        return value

    return commands.tool(
        con,
        run,
        node,
        key=assessment_key(turn),
        name="misaka_research_assess",
        description="Flag material risks before saving the report. Include a dispute only for a core conflict "
        "that survived source checks and recalculation and requires an independent branch. "
        "This tool cannot authorize a branch. Still deliver a report of the supported findings.",
        model=Assessment,
        validate=validate,
        session_dir=session_dir,
        session_file=session_file,
        reply=lambda _: ("Assessment recorded. End this turn." if after_save else
                         "Risks recorded. Deliver the supported findings and their limits in this same turn."),
    )


def decision(con, run):
    return _record(con, run, _DECISION)


def pending(con, run):
    if not is_standard(run) or decision(con, run):
        return None
    return _record(con, run, _REQUEST)


def renew_pending(con, run, reason):
    """Within the stop or close transaction, retire every ticket already shown in a window."""
    request = pending(con, run)
    if request:
        graph.propose(
            con,
            run["id"],
            "action",
            {**request, "request_id": "u_" + secrets.token_hex(8)},
            key=_REQUEST,
            scope=runs.root(con, run["id"])["id"],
            supersede=True,
            proposer={**runs._proposer(run["root_session"], None), "reason": reason},
        )


def _snapshot(con, run):
    """Bind both handles and bytes. Do not trust a stale in-memory version of an edited report."""
    rid = run["id"]
    root = runs.root(con, rid)
    turn, plan = runs.current_plan(con, rid, root["id"])
    files = []
    project = Path(run["workspace"]).resolve()
    for row in runs.artifacts(con, rid):
        if row["kind"] not in ("synthesis", "task_output", "plan", "plan_json"):
            continue
        path = Path(runs.artifact_path(row)).resolve()
        if not path.is_relative_to(project) or not path.is_file():
            raise ValueError("A research file is missing or outside the project. Check it before choosing.")
        with path.open("rb") as handle:
            sha = hashlib.file_digest(handle, "sha256").hexdigest()
        if sha != row["sha256"]:
            raise ValueError("Research evidence changed after submission. Check it before choosing.")
        files.append((row["id"], sha))
    submissions = []
    for row in runs.tasks(con, rid):
        latest = con.execute(
            "SELECT max(id) FROM events WHERE kind='submitted' AND task_id=? AND generation=?",
            (row["id"], row["generation"]),
        ).fetchone()[0]
        submissions.append((row["id"], row["generation"], row["status"], latest))
    if runs.plan_requires_approval(run, (turn, plan)) and runs.plan_pending_approval(
        con, rid, root["id"], current=(turn, plan)
    ):
        raise ValueError("The current plan has not been approved.")
    findings = [
        dict(row) for row in con.execute("SELECT * FROM research_findings WHERE run_id=? ORDER BY id", (rid,))
    ]
    from misaka.core.research.verification import evidence_snapshot

    evidence = evidence_snapshot(con, run)
    snapshot = [
        rid,
        run["question"],
        run["root_session"],
        root["id"],
        turn,
        plan,
        runs.limits(run),
        runs.plan_changes(con, rid, root["id"], turn),
        runs.action(con, rid, root["id"], runs.start_key(turn)),
        assessment(con, run),
        findings,
        evidence,
        sorted(submissions),
        sorted(files),
    ]
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


def card_estimate(con, run, kind, *, include_sources=False):
    """Compare only completed cards in this research stage. Estimates never override a cap."""
    rows = [
        r
        for r in runs.tasks(con, run["id"], kind=kind)
        if r["status"] == "done" and r["completed_at"] and r["started_at"]
    ]
    paid = budget.spent_by_task(con, task_ids=[row["id"] for row in rows]) if rows else {}
    samples = [
        (paid[row["id"]], max(1, row["completed_at"] - row["started_at"]))
        for row in rows
        if paid.get(row["id"], 0) > 0
    ]
    out = {"sample_count": len(samples)}
    if len(samples) >= 2:
        out["tokens"] = [min(t for t, _ in samples), max(t for t, _ in samples)]
        out["seconds"] = [min(s for _, s in samples), max(s for _, s in samples)]
        if include_sources:
            counts = [
                n
                for tid, n in con.execute(
                    "SELECT f.task_id, count(DISTINCT c.evidence_sha) FROM research_findings f "
                    "JOIN research_claims c ON c.finding_id=f.id WHERE f.run_id=? AND c.evidence_sha!='' "
                    "GROUP BY f.task_id",
                    (run["id"],),
                )
                if paid.get(tid, 0) > 0
            ]
            if len(counts) == len(samples):
                out["measured_sources"] = sum(counts)
    return out


def phase_budget(con, run):
    """Compare estimates at dispatch with all charges, including retries and expired reservations."""
    rows = runs.tasks(con, run["id"])
    paid = budget.spent_by_task(con, task_ids=[run["id"], *(r["id"] for r in rows)])
    estimates = {}
    for tid, payload in con.execute(
        "SELECT e.task_id,e.payload FROM events e JOIN research_cards c ON e.task_id=c.task_id "
        "WHERE c.run_id=? AND e.kind='research_task_budget' ORDER BY e.id",
        (run["id"],),
    ):
        try:
            pair = json.loads(payload)["tokens"]
            if isinstance(pair, list) and len(pair) == 2 and all(type(x) is int and x > 0 for x in pair):
                estimates.setdefault(tid, pair)
        except (ValueError, TypeError, KeyError):
            continue
    phases = {}
    for row in rows:
        phases.setdefault(row["research_kind"], []).append(row)
    summaries = [
        {
            "phase": "coordinator",
            "tasks": 0,
            "done": 0,
            "remaining": 0,
            "observed_tokens": paid.get(run["id"]),
            "estimated_tasks": 0,
            "estimated_tokens": None,
            "outstanding_tokens": None,
            "comparable_tokens": None,
        }
    ]
    for phase, entries in phases.items():
        ids = {t["id"] for t in entries}
        done = {t["id"] for t in entries if t["status"] == "done"}
        pending = {t["id"] for t in entries if t["status"] in ("todo", "ready", "running", "review")}
        pairs = ids.intersection(estimates)
        summaries.append(
            {
                "phase": phase,
                "tasks": len(ids),
                "done": len(done),
                "remaining": len(pending),
                "estimated_tasks": len(pairs),
                "estimated_tokens": [sum(estimates[i][k] for i in pairs) for k in (0, 1)] if pairs else None,
                "observed_tokens": sum(paid.get(i, 0) for i in ids) if ids.intersection(paid) else None,
                "comparable_tokens": sum(paid[i] for i in pairs) if pairs and pairs.issubset(paid) else None,
                "outstanding_tokens": [
                    sum(max(0, estimates[i][k] - paid.get(i, 0)) for i in pending) for k in (0, 1)
                ]
                if pending and pending.issubset(pairs)
                else None,
            }
        )
    return summaries


def describe_budget(con, run):
    def number(value):
        return f"{value:,}" if value is not None else "unknown"

    def interval(pair):
        return f"{pair[0]:,}–{pair[1]:,}" if pair else "unknown"

    lines = ["Card estimates · token ledger includes retries and expired reservations"]
    for entry in phase_budget(con, run):
        line = f"  {entry['phase']}  ledger {number(entry['observed_tokens'])}"
        if entry["tasks"]:
            line += (
                f"  done {entry['done']}/{entry['tasks']}"
                f"  estimate for {entry['estimated_tasks']} cards {interval(entry['estimated_tokens'])}"
                f"  same cards charged {number(entry['comparable_tokens'])}"
            )
            if entry["remaining"]:
                line += f"  remaining on {entry['remaining']} active cards {interval(entry['outstanding_tokens'])}"
        lines.append(line)
    return "\n".join(lines)


def _estimate(con, run, count, cap, *, source_count=None):
    reading = budget.status(con, cap, task_id=run["id"])
    out = card_estimate(con, run, "research", include_sources=bool(source_count))
    out.update(
        used=reading["used"],
        reserved=reading["reserved"],
        cap=reading["cap"],
        available=max(0, reading["cap"] - reading["used"] - reading["reserved"]) if reading["cap"] else None,
    )
    if source_count:
        out["source_count"] = source_count
    if "tokens" in out:
        # Start with one card per branch. Widen the range for more work per branch than
        # was observed. Multiple line locators in one original count only once per card.
        upper = count
        if out.get("measured_sources"):
            n = out["measured_sources"]
            upper = max(count, (source_count * out["sample_count"] + n - 1) // n)
        out["tokens"] = [out["tokens"][0] * count, out["tokens"][1] * upper]
        out["seconds"][1] *= upper
    return out


def describe(request):
    estimate = request["estimate"]
    available = estimate["available"]
    cap = "无上限" if available is None else f"余额 {available:,} token"
    expected = "暂时无法可靠估计新增用量和用时。"
    if "tokens" in estimate:
        low, high = estimate["tokens"]
        lo, hi = estimate["seconds"]
        expected = (
            f"按已完成研究卡的实际消耗估计，每个方向先派一张卡，合计约 {low:,}–{high:,} token，"
            f"预计 {lo:,}–{hi:,} 秒。综合、评审和可能的补查另计。"
        )
    if estimate.get("source_count"):
        expected += f"预计另查 {estimate['source_count']} 份原件。"
        if estimate.get("measured_sources"):
            expected += "上限估计参考了已完成卡片平均核查的原件数。"
    rid, key = request["run_id"], request["request_id"]
    lines = [
        f"研究 {rid} 存在可能改变核心结论的分歧。",
        request["conflict"],
        request["impact"],
        f"已核查：{request['checked']}",
        request["requires_branch"],
        *[f"• {path}" for path in request["paths"]],
        "自动分派的首批分支限于上述方向。后续子问题、评审和补查沿用深度研究规则及预算。",
        expected,
        f"提出分歧时已用 {estimate['used']:,} token，在途 {estimate['reserved']:,} token，{cap}。",
        f"继续深入研究  /research choose {rid} {key} deep",
        f"保留分歧并完成报告  /research choose {rid} {key} finish",
        f"命令行  misaka research --resume {rid} --request-id {key} --choice deep（或 finish）",
    ]
    return "\n".join(lines)


def waiting(con, run, request):
    return {
        "reason": "waiting_input",
        "questions": [describe(request)],
        "upgrade": request,
        "run": runs.summary(con, run["id"]),
    }


def ask_if_needed(con, run, node, cap):
    if not is_standard(run) or decision(con, run):
        return None
    dispute = assessment(con, run).get("dispute")
    if not dispute:
        return None
    with runs.owned_txn(con, run, node):
        current = runs.get(con, run["id"])
        request = pending(con, current)
        if not request:
            request = {
                **dispute,
                "run_id": run["id"],
                "request_id": "u_" + secrets.token_hex(8),
                "version": _snapshot(con, current),
                "estimate": _estimate(
                    con, run, len(dispute["paths"]), cap, source_count=dispute.get("source_count")
                ),
            }
            runs.record_run_action(
                con, run, _REQUEST, request, session_file=current["root_session"], tool_call_id=None
            )
        runs.set_state(
            con, run["id"], status="waiting_input", phase="waiting_input", driver_lock=run["driver_lock"]
        )
        return waiting(con, run, request)


def choose(con, run, request_id, choice, *, reviewer=None):
    """One native user answer, fenced by the same driver and transaction that resume the run."""
    if choice not in ("deep", "finish"):
        raise ValueError("Choose deep or finish.")
    rid = run["id"]
    with runs.owned_txn(con, run, allow_stop=True):
        current = runs.get(con, rid)
        request = pending(con, current)
        if (
            not current["driver_lock"]
            or not runs.holds_driver(con, rid, current["driver_lock"])
            or current["status"] not in ("waiting_input", "stopped")
            or not request
            or (current["stop_requested"] and current["status"] != "stopped")
            or request_id != request["request_id"]
            or request["version"] != _snapshot(con, current)
        ):
            raise ValueError("The Research choice is stale. Check the original request, plan and source versions.")
        if any(tasks_busy(con, row) for row in runs.tasks(con, rid)):
            raise ValueError("Wait for the active writer before choosing a mode.")
        root = runs.root(con, rid)
        if current["status"] == "stopped":
            # Only the human's bound choice can restart a deliberately stopped decision.
            con.execute("UPDATE research_runs SET stop_requested=0 WHERE id=? AND status='stopped'", (rid,))
        if choice == "deep":
            spec = runs.limits(current)
            spec.update({key: runs.DEFAULT_LIMITS[key] for key in GRAPH_OPTIONS}, mode="deep")
            con.execute("UPDATE research_runs SET limits_json=? WHERE id=?", (json.dumps(spec), rid))
            graph.commit(con, rid, "schema", runs.graph_schema(spec), token=current["driver_lock"])
            runs.add_decision(
                con,
                rid,
                node=root,
                round=1,
                origin="upgrade",
                index=0,
                question=request["conflict"],
                stakes=request["impact"],
                options=[
                    {"label": "Current evidence", "premise": request["checked"], "own": True},
                    *[{"label": text, "premise": text} for text in request["paths"]],
                ],
            )
        runs.set_state(con, rid, status="active", phase="active", driver_lock=current["driver_lock"])
        runs.record_run_action(
            con,
            current,
            _DECISION,
            {**request, "choice": choice, "reviewer": reviewer},
            session_file=current["root_session"],
            tool_call_id=None,
        )


def tasks_busy(con, row):
    from misaka.core.platform import tasks

    return row["status"] in ("running", "review") or tasks.live_consultation(con, row["id"]) is not None
