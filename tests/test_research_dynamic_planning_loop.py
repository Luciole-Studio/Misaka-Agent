"""Offline tests for the closed dynamic planning loop under misaka/core/research."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from test_research_node_routine import (  # noqa: F401 - shared fixture
    RED,
    RESEARCHER,
    lab,
)

from misaka.core.network import dispatch
from misaka.core.platform import cards, tasks
from misaka.core.research import (
    commands,
    ledger,
    modes,
    owner,
    planner,
    report,
    runs,
    workflow,
)


def _link_card(lab, title, *, assignee=RESEARCHER, round=1, local_id=None, dependencies=()):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    lid = local_id or title.lower().replace(" ", "-")
    tid = cards.create(con, str(lab.tmp), title, "## deliverable\nx.md\n", assignee)
    runs.link_task(con, run["id"], tid, kind="research", node=root, round=round,
                   local_id=lid, dependencies=list(dependencies))
    con.commit()
    return tid


def _deliver(lab, tid, *, findings=(), objections=None):  # noqa: F811
    con = lab.con
    row = tasks.get(con, tid)
    out = Path(row["output_dir"])
    out.mkdir(parents=True, exist_ok=True)
    deliverable = out / "x.md"
    deliverable.write_text("deliverable evidence\n", encoding="utf-8")
    rel = str(deliverable.relative_to(Path(row["workspace"])))
    assert tasks.claim(con, tid, "lock:1", generation=int(row["generation"]))
    row = tasks.get(con, tid)
    if objections is not None:
        res_owner = owner.ResearchOwner()
        context = res_owner.card(con, tid)
        models = [commands.MemberObjection.model_validate(item) for item in objections]

        def record(kind, payload):
            return tasks.add_event(
                con, tid, kind, {**payload, "claim_lock": "lock:1"},
                generation=int(row["generation"]), claim_lock="lock:1",
            )

        res_owner.note(con, tid, context, {"objections": models}, record)
    norm_findings = [
        {"source_file": rel, **item} if isinstance(item, dict) else {"text": str(item), "claim_type": "fact", "source_file": rel}
        for item in findings
    ]
    submission = {
        "summary": "done",
        "artifacts": [rel],
        "notes": "",
        "uncertain": [],
        "findings": norm_findings,
    }
    if objections is not None:
        submission["objections"] = list(objections)
    assert dispatch.accept_state(con, row, submission, generation=row["generation"], claim_lock="lock:1")
    workflow.settle_done_tasks(con, run_id=lab.run["id"])
    return rel


def _objection(**overrides):
    data = {
        "kind": "counterevidence",
        "claim": "Sample window omits 2023 restructuring events.",
        "evidence": "sources/ledger.csv#L10-L15",
        "impact": "Reverses the trend estimate for affected units.",
        "minimal_check": "Extract 2023 rows and rerun the comparison.",
        "change_condition": "Withdraw if 2023 rows show identical rates.",
    }
    data.update(overrides)
    return data


def _spec(local_id, *, assignee=RESEARCHER, dependencies=()):
    return {
        "local_id": local_id,
        "title": local_id,
        "question": f"Investigate {local_id}",
        "rationale": "Follow-up check requested by member objection disposition.",
        "deliverable": "x.md",
        "assignee": assignee,
        "assignee_reason": "fits",
        "dependencies": list(dependencies),
    }


def test_reassignment_requires_an_eligible_authorized_replacement():
    items = [{"id":"a","task_id":"t1"}, {"id":"b","task_id":"t2"}]
    rows = [{"issue_id": item["id"], "disposition": "reassign", "plan_ref": ref, "answer": "需盲核", "reason": "避免偏差"}
            for item,ref in zip(items, ["audit","r2/audit"])]
    def check(n, roster):
        return planner.validate_objection_dispositions(
            items[:n], {"dispositions":rows[:n]}, standard=True,
            assignees={"t1":"甲","t2":"乙"}, roster=roster)
    with pytest.raises(ValueError, match="eligible replacement"):
        check(1, {"甲"})
    with pytest.raises(ValueError, match="eligible replacement"):
        check(2, {"甲","乙"})
    assert check(2, {"甲","乙","丙"})["dispositions"] == rows


def test_zero_findings_and_no_objections_produce_no_plan_change(lab):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    tid = _link_card(lab, "Quiet Card")
    _deliver(lab, tid, findings=[], objections=None)

    assert ledger.findings(con, run["id"]) == []
    assert runs.member_objections(con, run["id"]) == []
    assert runs.dynamic_plan_trace(con, run["id"]) == []
    assert runs.member_objection_blockers(con, run["id"]) == []
    assert "member_objections" not in report._record(con, run)
    runs.set_node(con, root["id"], status="closed")
    assert workflow._unfinished_reason(con, run["id"]) is None


def test_same_round_card_rejected_and_real_round2_dependency_release_traced(lab):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    tid = _link_card(lab, "Primary Card", local_id="primary")
    claim_text = "Sample window omits 2023 restructuring events."
    _deliver(
        lab, tid,
        findings=[{"text": claim_text, "claim_type": "fact"}],
        objections=[_objection(claim=claim_text)],
    )
    fid = ledger.findings(con, run["id"], task_id=tid)[0]["id"]
    objs = runs.member_objections(con, run["id"], node_id=root["id"])
    assert len(objs) == 1
    assert objs[0]["finding_id"] == fid

    # Manager requests supplemental evidence using bare local_id (must match exact round 2 only).
    dispositions = planner.validate_objection_dispositions(objs, {
        "dispositions": [{
            "issue_id": objs[0]["id"],
            "answer": "Scheduling a targeted 2023 check and dependent verification.",
            "disposition": "supplement_evidence",
            "correction": "",
            "reason": "Counterevidence directly affects the main trend estimate.",
            "plan_ref": "check-2023",
        }],
    })
    with runs.owned_txn(con, run, root):
        workflow._record_objection_dispositions(con, run, root, dispositions["dispositions"], round=1)

    # An unrelated same-round card with the same local_id must NOT clear the blocker.
    same_round_id = _link_card(lab, "Unrelated same round", round=1, local_id="check-2023")
    _deliver(lab, same_round_id, findings=[{"text": "Unrelated same-round output.", "claim_type": "fact"}])
    assert runs.member_objection_blockers(con, run["id"])[0]["code"] == "member_objection_check_missing"

    # Real workflow._submit_tasks round 2 path with dependency edge.
    local_to_task = asyncio.run(workflow._submit_tasks(
        con, run, root,
        [
            _spec("check-2023"),
            _spec("verify-trend", assignee=RED, dependencies=["check-2023"]),
        ],
        kind="research", round=2,
    ))
    follow_id = local_to_task["r2/check-2023"]
    dep_id = local_to_task["r2/verify-trend"]
    assert tasks.get(con, follow_id)["status"] == "ready"
    assert tasks.get(con, dep_id)["status"] == "todo"
    assert set(tasks.parent_ids(con, dep_id)) == {follow_id}

    # Completing check-2023 clears the objection blocker and releases verify-trend,
    # but unfinished verify-trend must NOT appear in executed_cards yet.
    _deliver(lab, follow_id, findings=[{"text": "2023 rows confirm reversal.", "claim_type": "fact"}])
    assert tasks.get(con, dep_id)["status"] == "ready"
    assert runs.member_objection_blockers(con, run["id"]) == []
    partial_trace = runs.dynamic_plan_trace(con, run["id"])[0]
    assert [item["task_id"] for item in partial_trace["executed_cards"]] == [follow_id]

    # Once the dependent card finishes, both appear as executed in report._record().
    _deliver(lab, dep_id, findings=[{"text": "Updated trend reflects 2023 data.", "claim_type": "inference"}])
    trace = report._record(con, run)["member_objections"][0]
    assert trace["finding_id"] == fid
    assert {item["task_id"] for item in trace["executed_cards"]} == {follow_id, dep_id}
    dep_entry = next(item for item in trace["executed_cards"] if item["task_id"] == dep_id)
    assert dep_entry["dependencies"] == ["r2/check-2023"]


def test_bare_ref_rejects_round3_while_prefixed_ref_matches(lab):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    tid = _link_card(lab, "Primary", local_id="primary")
    _deliver(lab, tid, objections=[_objection()])
    obj = runs.member_objections(con, run["id"], node_id=root["id"])[0]

    r3_id = _link_card(lab, "Late check", round=3, local_id="r3/late-check")
    _deliver(lab, r3_id)
    r3_card = next(c for c in runs.tasks(con, run["id"], kind="research") if c["id"] == r3_id)

    assert runs._matches_objection_card(r3_card, "late-check", 1, tid) is False
    assert runs._matches_objection_card(r3_card, "r3/late-check", 1, tid) is True
    assert obj["round"] == 1


def test_branch_disposition_is_idempotent_and_blocked_in_standard_mode(lab):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    tid = _link_card(lab, "Divergent Card", local_id="div-card")
    _deliver(
        lab, tid,
        findings=[{"text": "Two competing causal mechanisms fit the archive.", "claim_type": "interpretation"}],
        objections=[_objection(
            kind="alternative_framework",
            claim="Two competing causal mechanisms fit the archive.",
        )],
    )
    fid = ledger.findings(con, run["id"], task_id=tid)[0]["id"]
    objs = runs.member_objections(con, run["id"], node_id=root["id"])

    branch_payload = {
        "question": "Which causal mechanism governs the 2023 shift?",
        "stakes": "Changes policy conclusion and downstream recommendations.",
        "options": [
            {"label": "Credit tightening", "premise": "Liquidity shock drove exits.", "own": True},
            {"label": "Regulatory reclassification", "premise": "Reporting rules shifted counts.", "own": False},
        ],
    }

    # At max_depth (forks=False), branching must be rejected.
    with pytest.raises(ValueError, match="max_depth"):
        planner.validate_objection_dispositions(objs, {
            "dispositions": [{
                "issue_id": objs[0]["id"],
                "answer": "Open a fork.",
                "disposition": "branch",
                "correction": "",
                "reason": "Genuinely competing mechanisms.",
                "branch_decision": branch_payload,
            }],
        }, forks=False)

    # Below max_depth, replaying _record_objection_dispositions twice is idempotent (one decision).
    valid = planner.validate_objection_dispositions(objs, {
        "dispositions": [{
            "issue_id": objs[0]["id"],
            "answer": "Opening a genuine branch to test both mechanisms.",
            "disposition": "branch",
            "correction": "",
            "reason": "Archive evidence cannot rule out either mechanism in one line.",
            "branch_decision": branch_payload,
        }],
    }, forks=True)
    with runs.owned_txn(con, run, root):
        workflow._record_objection_dispositions(con, run, root, valid["dispositions"], round=1)
        workflow._record_objection_dispositions(con, run, root, valid["dispositions"], round=1)

    decs = runs.decisions(con, run["id"], node_id=root["id"])
    assert len(decs) == 1
    assert decs[0]["origin"] == "objection"
    assert runs.member_objection_blockers(con, run["id"]) == []

    trace = report._record(con, run)["member_objections"][0]
    assert trace["finding_id"] == fid
    assert trace["disposition"] == "branch"
    assert trace["decision_id"] == decs[0]["id"]
    assert len(trace["branch_nodes"]) == 2

    # Standard mode refuses branch creation even on replay.
    with runs.owned_txn(con, run, root):
        limits = {**modes.STANDARD, "mode": "standard"}
        con.execute("UPDATE research_runs SET limits_json=? WHERE id=?",
                    (json.dumps(limits), run["id"]))
        with pytest.raises(ValueError, match="cannot open a branch"):
            workflow._record_objection_dispositions(con, runs.get(con, run["id"]), root, valid["dispositions"], round=1)


def test_task_body_documents_optional_objection_reporting():
    body = planner.task_body(_spec("lead-card"))
    assert "misaka_card_note(objections=[...])" in body
    assert "finding_id" in body
    assert "Zero findings or no objections" in body


def test_reframed_question_requires_human_approval_even_when_auto_plan(lab):  # noqa: F811
    cfg = {"research_plan_approval": False}
    normal_plan = {"status": "ready", "reframed_question": ""}
    reframed_plan = {"status": "ready", "reframed_question": "What caused the 2023 reclassification?"}

    assert planner.plan_needs_user(cfg, lab.run, normal_plan) is False
    assert planner.plan_needs_user(cfg, lab.run, reframed_plan) is True


def test_legacy_objection_and_disposition_payloads_remain_compatible():
    legacy_obj = commands.MemberObjection.model_validate(_objection())
    assert legacy_obj.finding_id == ""

    legacy_disp = commands.ObjectionDisposition.model_validate({
        "issue_id": "i_123",
        "answer": "Verified against source.",
        "disposition": "correct",
        "correction": "Updated value.",
        "reason": "Arithmetic error.",
    })
    assert legacy_disp.branch_decision is None
    assert legacy_disp.plan_ref == ""


def test_followup_tool_and_plan_change_enforce_reassign_target_and_changed_assignee(lab, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    con, run, root = lab.con, lab.run, lab.root
    session_file = str(Path(run["workspace"]) / "session.jsonl")
    Path(session_file).write_text("", encoding="utf-8")
    runs.set_node(con, root["id"], status="synthesizing", session_file=session_file)
    runs.set_state(con, run["id"], root_session=session_file)
    run, root = runs.get(con, run["id"]), runs.node(con, root["id"])
    roster = [{"id": RESEARCHER, "description": "orig"}, {"id": RED, "description": "alt"}]
    monkeypatch.setattr(planner, "_roster", lambda _cfg: roster)

    tid = _link_card(lab, "Original Card", assignee=RESEARCHER, local_id="orig")
    _deliver(lab, tid, objections=[_objection(claim="Reassign verification needed.")])
    obj = runs.member_objections(con, run["id"], node_id=root["id"])[0]
    with runs.owned_txn(con, run, root):
        workflow._record_objection_dispositions(con, run, root, [{
            "issue_id": obj["id"],
            "answer": "Reassigning check to a different researcher.",
            "disposition": "reassign",
            "correction": "",
            "reason": "Independent check needed.",
            "plan_ref": "check-x",
        }], round=1)

    tool = workflow._followup_tool(con, {"workspace": run["workspace"]}, run, root, 1)
    ctx = SimpleNamespace(sessionManager=SimpleNamespace(sessionFile=session_file))

    def call(call_id, tasks_payload):
        return asyncio.run(tool.execute(call_id, {
            "status": "ready",
            "plan_markdown": "round 2 plan",
            "tasks": tasks_payload,
        }, None, None, ctx))

    # Wrong target Y rejected.
    with pytest.raises(ValueError, match="omits committed reassign target 'check-x'"):
        call("c1", [_spec("other-y", assignee=RED)])

    # Right target X assigned to original researcher rejected.
    with pytest.raises(ValueError, match="different researcher"):
        call("c2", [_spec("check-x", assignee=RESEARCHER)])

    # Valid target X assigned to a different researcher accepted.
    call("c3", [_spec("check-x", assignee=RED)])
    recorded = runs.action(con, run["id"], root["id"], runs.plan_key(2))
    assert recorded is not None and recorded["payload"]["tasks"][0]["local_id"] == "check-x"

    # Dispatch check also accepts the valid plan and rejects a plan change that cancels or reverts assignee.
    local_to_task = asyncio.run(workflow._submit_tasks(
        con, run, root, recorded["payload"]["tasks"], kind="research", round=2))
    r2_tid = local_to_task["r2/check-x"]
    with pytest.raises(ValueError, match="omits committed reassign target"):
        workflow._check_plan_change(con, run, root, 2, roster, {
            "reason": "drop", "add": [], "reassign": [],
            "cancel": [{"card": r2_tid, "reason": "not needed"}],
        })
    with pytest.raises(ValueError, match="different researcher"):
        workflow._check_plan_change(con, run, root, 2, roster, {
            "reason": "revert", "add": [], "cancel": [],
            "reassign": [{"card": r2_tid, "assignee": RESEARCHER, "assignee_reason": "back"}],
        })


def test_synthesis_bounded_repair_prevents_closing_without_promised_plan(lab, monkeypatch):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    limits = {**runs.limits(run), "max_followups": 1}
    con.execute("UPDATE research_runs SET limits_json=? WHERE id=?", (json.dumps(limits), run["id"]))
    session_file = str(Path(run["workspace"]) / "session.jsonl")
    Path(session_file).write_text("", encoding="utf-8")
    runs.set_node(con, root["id"], status="synthesizing", session_file=session_file)
    runs.set_state(con, run["id"], root_session=session_file)
    run, root = runs.get(con, run["id"]), runs.node(con, root["id"])

    tid = _link_card(lab, "Lead Card", assignee=RESEARCHER, local_id="lead")
    _deliver(lab, tid, objections=[_objection(claim="Needs round 2 verification.")])
    obj = runs.member_objections(con, run["id"], node_id=root["id"])[0]
    with runs.owned_txn(con, run, root):
        workflow._record_objection_dispositions(con, run, root, [{
            "issue_id": obj["id"],
            "answer": "Will schedule follow-up check.",
            "disposition": "supplement_evidence",
            "correction": "",
            "reason": "Missing primary table.",
            "plan_ref": "verify-table",
        }], round=1)

    calls = []

    def fake_synthesize(*_args, followup=None, **_kwargs):
        calls.append(followup is not None)
        return "Premature conclusion without scheduling follow-up.\n"

    monkeypatch.setattr(planner, "synthesize", fake_synthesize)
    monkeypatch.setattr(planner, "_roster", lambda _cfg: [{"id": RESEARCHER}, {"id": RED}])

    with pytest.raises(RuntimeError, match="without scheduling committed objection follow-up plan"):
        asyncio.run(workflow._expand_owned(
            con, {"workspace": run["workspace"]}, None, None, run, root,
            context=None, tool_call_id="t", poll_seconds=0.01, progress=None,
        ))
    assert len(calls) == 3  # initial attempt + 2 bounded repairs
    assert runs.node(con, root["id"])["status"] == "synthesizing"
    assert not list(Path(run["workspace"]).rglob("synthesis*.md"))


def test_objection_branch_decision_consumed_by_reconciliation_opens_child_node(lab):  # noqa: F811
    from misaka.core.research import views

    con, run, root = lab.con, lab.run, lab.root
    tid = _link_card(lab, "Branch Card", local_id="branch-card")
    _deliver(lab, tid, objections=[_objection(kind="alternative_framework", claim="Competing mechanisms.")])
    obj = runs.member_objections(con, run["id"], node_id=root["id"])[0]
    with runs.owned_txn(con, run, root):
        workflow._record_objection_dispositions(con, run, root, [{
            "issue_id": obj["id"],
            "answer": "Opening a real branch.",
            "disposition": "branch",
            "correction": "",
            "reason": "Two frameworks diverge on the archive.",
            "branch_decision": {
                "question": "Which framework accounts for the archive?",
                "stakes": "Changes causal recommendation.",
                "options": [
                    {"label": "Credit channel", "premise": "Tightening drove exits.", "own": True},
                    {"label": "Rule change", "premise": "Reclassification drove counts.", "own": False},
                ],
            },
        }], round=1)
    runs.set_node(con, root["id"], status="closed")

    # Real snapshot and reconciliation material BEFORE apply_reconcile must not crash
    # and must map the member branch issue to its options' takes_up without a phantom proposal.
    snap_before = views.snapshot(con, run)
    root_entries = [e for group in snap_before["paths"] if group["node"] == root["id"] for e in group["entries"]]
    assert not any(e["what"] == "proposal" and e["id"] == obj["id"] for e in root_entries)
    option_entries = [e for e in root_entries if e["what"] == "option"]
    assert len(option_entries) == 2
    assert all(any(t["issue"] == obj["id"] for t in e["takes_up"]) for e in option_entries)
    assert not any(r["record"] == obj["id"] for r in snap_before["destinations"]["undecided"])

    material = workflow._reconcile_material(con, run)
    assert len(material["pending_options"]) == 1
    assert material["pending_options"][0]["decided_in"] == "objection"

    pending = runs.pending_options(con, run["id"])
    assert len(pending) == 1 and pending[0]["label"] == "Rule change"
    session_file = str(Path(run["workspace"]) / "session.jsonl")
    Path(session_file).write_text("", encoding="utf-8")
    payload = {
        "nodes": [{
            "question": "Test whether reclassification explains the count shift.",
            "options": [pending[0]["id"]],
            "rationale": "Opened from member objection branch decision.",
        }],
        "joins": [], "not_pursued": [], "relations": [], "coverage": [],
        "summary": "Open child node for objection branch.",
    }
    resolved = views.resolve_reconcile(con, run, payload)
    runs.record_reconcile(con, run, 1, payload, session_file=session_file, tool_call_id="rec1")
    receipt = runs.apply_reconcile(con, run, 1, resolved, considered=[root["id"]])
    assert len(receipt["nodes"]) == 1
    opened_id = receipt["nodes"][0]
    assert runs.node(con, opened_id)["depth"] == 1
    snap_after = views.snapshot(con, run)
    assert any(g["node"] == opened_id for g in snap_after["destinations"]["nodes"])
    trace = report._record(con, run)["member_objections"][0]
    assert any(opt["node_id"] == opened_id for opt in trace["branch_nodes"])


def test_coordinator_plan_ref_validation_and_standard_single_card_limit(lab):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    tid = _link_card(lab, "Two Objections", local_id="two-obj")
    _deliver(lab, tid, objections=[
        _objection(claim="First objection."),
        _objection(claim="Second objection.", evidence="sources/other.csv#L1-L3"),
    ])
    objs = runs.member_objections(con, run["id"], node_id=root["id"])
    assert len(objs) == 2

    # Invalid plan_ref with wrong round prefix is rejected.
    with pytest.raises(ValueError, match="r2/<local_id>"):
        planner.validate_objection_dispositions(objs, {
            "dispositions": [
                {"issue_id": objs[0]["id"], "answer": "Check", "disposition": "supplement_evidence",
                 "correction": "", "reason": "Need source", "plan_ref": "r3/check-a"},
                {"issue_id": objs[1]["id"], "answer": "Decline", "disposition": "decline_investigation",
                 "correction": "", "reason": "Out of scope", "plan_ref": ""},
            ],
        }, round=1)

    # Standard mode rejects multiple distinct committed local_ids at disposition time.
    with pytest.raises(ValueError, match="Standard mode allows at most one follow-up card"):
        planner.validate_objection_dispositions(objs, {
            "dispositions": [
                {"issue_id": objs[0]["id"], "answer": "Check A", "disposition": "supplement_evidence",
                 "correction": "", "reason": "Need A", "plan_ref": "check-a"},
                {"issue_id": objs[1]["id"], "answer": "Check B", "disposition": "supplement_evidence",
                 "correction": "", "reason": "Need B", "plan_ref": "check-b"},
            ],
        }, round=1, standard=True)


def test_submit_tasks_rejects_missing_commitment_before_creating_cards(lab):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    tid = _link_card(lab, "Lead", assignee=RESEARCHER, local_id="lead")
    _deliver(lab, tid, objections=[_objection(claim="Must schedule check-x.")])
    obj = runs.member_objections(con, run["id"], node_id=root["id"])[0]
    with runs.owned_txn(con, run, root):
        workflow._record_objection_dispositions(con, run, root, [{
            "issue_id": obj["id"],
            "answer": "Will schedule check-x.",
            "disposition": "supplement_evidence",
            "correction": "",
            "reason": "Missing evidence.",
            "plan_ref": "check-x",
        }], round=1)
    before = {r["id"] for r in runs.tasks(con, run["id"], kind="research")}
    with pytest.raises(ValueError, match="omits committed supplement_evidence target 'check-x'"):
        asyncio.run(workflow._submit_tasks(
            con, run, root, [_spec("wrong-y", assignee=RED)], kind="research", round=2))
    after = {r["id"] for r in runs.tasks(con, run["id"], kind="research")}
    assert after == before
