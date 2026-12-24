"""Offline tests for native Research member objections and coordinator dispositions (B3)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_research_node_routine import RESEARCHER, lab  # noqa: F401 - shared fixture

from misaka.core.network import dispatch
from misaka.core.platform import cards, tasks
from misaka.core.research import commands, owner, planner, report, runs, workflow


def _link_research_card(lab, title="Evidence card"):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    tid = cards.create(con, str(lab.tmp), title, "## deliverable\nx.md\n", RESEARCHER)
    runs.link_task(con, run["id"], tid, kind="research", node=root, local_id=title.lower().replace(" ", "-"))
    con.commit()
    return tid


def _sample_objection(**overrides):
    data = {
        "kind": "counterevidence",
        "claim": "Table 2 mixes 2021 and 2022 denominators.",
        "evidence": "sources/report.csv#L14-L18",
        "impact": "Overstates the growth rate by 4.2 percentage points.",
        "minimal_check": "Recompute the ratio using 2022 denominator only.",
        "change_condition": "If raw 2022 table uses the same base, withdraw this objection.",
    }
    data.update(overrides)
    return data


def _deliver_card(lab, tid, *, objections=None, text="Finding one"):  # noqa: F811
    con = lab.con
    row = tasks.get(con, tid)
    out = Path(row["output_dir"])
    out.mkdir(parents=True, exist_ok=True)
    (out / "x.md").write_text("the deliverable\n", encoding="utf-8")
    rel = str((out / "x.md").relative_to(Path(row["workspace"])))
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
    submission = {
        "summary": "done",
        "artifacts": [rel],
        "notes": "",
        "uncertain": [],
        "findings": [{"text": text, "claim_type": "fact", "source_file": rel}],
    }
    if objections is not None:
        submission["objections"] = list(objections)
    assert dispatch.accept_state(con, row, submission, generation=row["generation"], claim_lock="lock:1")
    workflow.settle_done_tasks(con, run_id=lab.run["id"])
    return rel


def test_member_objection_schema_requires_substantive_fields():
    valid = commands.MemberObjection.model_validate(_sample_objection())
    assert valid.claim == "Table 2 mixes 2021 and 2022 denominators."
    assert valid.evidence == "sources/report.csv#L14-L18"
    assert valid.impact
    assert valid.minimal_check
    assert valid.change_condition
    assert valid.demonstrated_error is False

    for missing in ("claim", "evidence", "impact", "minimal_check", "change_condition"):
        bad = _sample_objection()
        bad[missing] = "   "
        with pytest.raises(ValidationError):
            commands.MemberObjection.model_validate(bad)

    with pytest.raises(ValidationError):
        commands.MemberObjection.model_validate(_sample_objection(extra_field="nope"))


def test_owner_note_accepts_objections_only_on_assigned_research_cards(lab):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    res_owner = owner.ResearchOwner()
    assert "objections" in res_owner.note_fields()

    # Ordinary research card: allowed and accumulated across multiple calls
    tid = _link_research_card(lab, "Research A")
    assert tasks.claim(con, tid, "lock:1", generation=1)
    ctx = res_owner.card(con, tid)

    def record(kind, payload):
        return tasks.add_event(con, tid, kind, {**payload, "claim_lock": "lock:1"}, generation=1, claim_lock="lock:1")

    res_owner.note(con, tid, ctx, {"objections": [commands.MemberObjection.model_validate(_sample_objection())]}, record)
    res_owner.note(con, tid, ctx, {"objections": [commands.MemberObjection.model_validate(
        _sample_objection(claim="Second distinct objection on scope.", evidence="sources/notes.md#L3")
    )]}, record)

    sub = {"summary": "done", "artifacts": [], "notes": "", "uncertain": []}
    res_owner.submission(con, tasks.get(con, tid), ctx, sub, lambda kind: json.loads(
        tasks.latest_payload(con, tid, kind, generation=1) or "null"
    ) if tasks.latest_payload(con, tid, kind, generation=1) else None)
    assert len(sub["objections"]) == 2
    assert sub["objections"][0]["claim"].startswith("Table 2")
    assert sub["objections"][1]["claim"].startswith("Second distinct")

    # Independent/hidden review phases must refuse member objections
    for hidden_kind in ("red_team", "divergence", "final_review"):
        hid = cards.create(con, str(lab.tmp), f"Hidden {hidden_kind}", "## deliverable\ncritique.md\n", RESEARCHER)
        runs.link_task(con, run["id"], hid, kind=hidden_kind, node=root, local_id=f"@{hidden_kind}")
        con.commit()
        hctx = res_owner.card(con, hid)
        with pytest.raises(ValueError, match="ordinary assigned research card|research card"):
            res_owner.note(con, hid, hctx, {
                "objections": [commands.MemberObjection.model_validate(_sample_objection())]
            }, lambda *_a, **_k: True)


def test_empty_opt_in_path_is_backward_compatible(lab):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    tid = _link_research_card(lab, "Plain Card")
    _deliver_card(lab, tid, objections=None)

    assert runs.member_objections(con, run["id"]) == []
    assert runs.member_objection_blockers(con, run["id"]) == []
    assert tasks.latest_payload(con, tid, "research_objection", generation=1) is None
    assert "member_objections" not in report._record(con, run)
    runs.set_node(con, root["id"], status="closed")
    assert workflow._unfinished_reason(con, run["id"]) is None


def test_settle_ingests_objections_and_blocks_delivery_until_disposed(lab):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    tid = _link_research_card(lab, "Objection Card")
    _deliver_card(lab, tid, objections=[_sample_objection()])

    objs = runs.member_objections(con, run["id"], node_id=root["id"])
    assert len(objs) == 1
    obj = objs[0]
    assert obj["origin"] == "member_objection"
    assert obj["task_id"] == tid
    assert obj["evidence"] == "sources/report.csv#L14-L18"
    assert obj["impact"] == "Overstates the growth rate by 4.2 percentage points."
    assert obj["minimal_check"] == "Recompute the ratio using 2022 denominator only."
    assert obj["change_condition"] == "If raw 2022 table uses the same base, withdraw this objection."
    assert obj["late"] is False

    # Close node artificially to verify final adjudication blocker catches unresolved objections
    runs.set_node(con, root["id"], status="closed")
    blockers = runs.member_objection_blockers(con, run["id"])
    assert len(blockers) == 1
    assert blockers[0]["code"] == "member_objection_unresolved"
    assert workflow._unfinished_reason(con, run["id"]) is not None

    # Valid coordinator disposition clears blocker and keeps answer/disposition/correction distinct
    runs.dispose(
        con,
        obj["id"],
        "correct",
        answer="Confirmed the denominator mismatch in rows 14-18.",
        correction="Recomputed using 2022 base only: growth rate is 3.1%, not 7.3%.",
        reason="Empirical error verified against sources/report.csv#L14-L18.",
    )
    updated = runs.issue(con, obj["id"])
    assert updated["disposition"] == "correct"
    assert updated["answer"] == "Confirmed the denominator mismatch in rows 14-18."
    assert updated["correction"] == "Recomputed using 2022 base only: growth rate is 3.1%, not 7.3%."
    assert runs.member_objection_blockers(con, run["id"]) == []
    assert workflow._unfinished_reason(con, run["id"]) is None


def test_coordinator_disposition_validation_rules(lab):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    tid = _link_research_card(lab, "Rule Card")
    _deliver_card(lab, tid, objections=[
        _sample_objection(claim="Demonstrated arithmetic error.", demonstrated_error=True),
        _sample_objection(claim="Secondary scope question.", evidence="sources/scope.md#L2"),
    ])
    objs = runs.member_objections(con, run["id"], node_id=root["id"])
    err_obj = next(o for o in objs if o["demonstrated_error"])
    other_obj = next(o for o in objs if not o["demonstrated_error"])

    # Missing disposition for one objection is rejected
    with pytest.raises(ValueError, match="exactly one"):
        planner.validate_objection_dispositions(objs, {
            "dispositions": [{
                "issue_id": err_obj["id"],
                "answer": "Verified error.",
                "disposition": "correct",
                "correction": "Fixed value from 7.3% to 3.1%.",
                "reason": "Direct calculation error.",
            }]
        })

    # Declining investigation cannot excuse an already demonstrated error
    with pytest.raises(ValueError, match="demonstrated error"):
        planner.validate_objection_dispositions(objs, {
            "dispositions": [
                {
                    "issue_id": err_obj["id"],
                    "answer": "Seen the calculation.",
                    "disposition": "decline_investigation",
                    "correction": "",
                    "reason": "Out of scope for budget.",
                },
                {
                    "issue_id": other_obj["id"],
                    "answer": "Noted scope concern.",
                    "disposition": "decline_investigation",
                    "correction": "",
                    "reason": "Question explicitly excludes sub-national units.",
                },
            ]
        })

    # Correct requires non-empty correction text
    with pytest.raises(ValueError, match="correction"):
        planner.validate_objection_dispositions(objs, {
            "dispositions": [
                {
                    "issue_id": err_obj["id"],
                    "answer": "Confirmed error.",
                    "disposition": "correct",
                    "correction": "",
                    "reason": "Needs update.",
                },
                {
                    "issue_id": other_obj["id"],
                    "answer": "Escalate scope trade-off.",
                    "disposition": "escalate_author",
                    "correction": "",
                    "reason": "Requires user decision on boundary.",
                },
            ]
        })

    # Valid mixed dispositions: correct + supplement_evidence / reassign / escalate_author
    valid = planner.validate_objection_dispositions(objs, {
        "dispositions": [
            {
                "issue_id": err_obj["id"],
                "answer": "Confirmed arithmetic error.",
                "disposition": "correct",
                "correction": "Corrected growth rate from 7.3% to 3.1%.",
                "reason": "Verified against sources/report.csv#L14-L18.",
                "plan_ref": "",
            },
            {
                "issue_id": other_obj["id"],
                "answer": "Assigning targeted follow-up check via plan control.",
                "disposition": "supplement_evidence",
                "correction": "",
                "reason": "Need primary source for sub-national comparison.",
                "plan_ref": "r2/scope-check",
            },
        ]
    })
    assert len(valid["dispositions"]) == 2


def test_late_counterevidence_via_consultation_requires_correction_before_delivery(lab):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    tid = _link_research_card(lab, "Late Card")
    _deliver_card(lab, tid, objections=None)

    # Simulate synthesis already written before late counterevidence arrives
    runs.write_text(
        con, run["id"], "synthesis", "Conclusion",
        runs.generated_path("synthesis.md", node_id=root["id"]),
        "# Draft conclusion\nInitial claim.\n", branch_id=root["id"], metadata={"version": 1},
    )
    con.commit()

    # Late objection filed during consultation on the finished card
    consultation = tasks.start_consultation(con, tid, generation=1, lock="consult:late")
    res_owner = owner.ResearchOwner()
    ctx = res_owner.card(con, tid)
    late_obj = commands.MemberObjection.model_validate(
        _sample_objection(claim="Late counterevidence invalidates the initial claim.")
    )

    def record_late(kind, payload):
        return tasks.add_event(
            con, tid, kind, {**payload, "claim_lock": None},
            generation=1, claim_lock=None,
        )

    res_owner.note(con, tid, ctx, {"objections": [late_obj]}, record_late)
    tasks.end_consultation(con, consultation["id"], "consult:late", "done")

    workflow.settle_done_tasks(con, run_id=run["id"])

    objs = runs.member_objections(con, run["id"], node_id=root["id"])
    assert len(objs) == 1
    obj = objs[0]
    assert obj["late"] is True

    # Declining or merely escalating late counterevidence cannot pass final delivery
    with pytest.raises(ValueError, match="late"):
        planner.validate_objection_dispositions([obj], {
            "dispositions": [{
                "issue_id": obj["id"],
                "answer": "Read late note.",
                "disposition": "decline_investigation",
                "correction": "",
                "reason": "Too late in the run.",
            }]
        })

    runs.set_node(con, root["id"], status="closed")
    runs.dispose(
        con, obj["id"], "escalate_author",
        answer="Acknowledged late counterevidence.",
        correction="",
        reason="Deferred without correcting.",
    )
    blockers = runs.member_objection_blockers(con, run["id"])
    assert len(blockers) == 1
    assert blockers[0]["code"] == "late_counterevidence_uncorrected"
    assert workflow._unfinished_reason(con, run["id"]) is not None

    # Applying an explicit correction unblocks delivery
    runs.dispose(
        con, obj["id"], "correct",
        answer="Confirmed late counterevidence.",
        correction="Revised initial claim to reflect corrected 2022 denominator (3.1%).",
        reason="Late counterevidence invalidates previous figure.",
    )
    assert runs.member_objection_blockers(con, run["id"]) == []
    assert workflow._unfinished_reason(con, run["id"]) is None


def test_declined_demonstrated_error_still_blocked_at_final_gate(lab):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    tid = _link_research_card(lab, "Bypass Card")
    _deliver_card(lab, tid, objections=[
        _sample_objection(claim="Already demonstrated formula bug.", demonstrated_error=True)
    ])
    obj = runs.member_objections(con, run["id"], node_id=root["id"])[0]
    runs.set_node(con, root["id"], status="closed")
    # Even if written directly without going through validator, final gate rejects it
    runs.dispose(
        con, obj["id"], "decline_investigation",
        answer="Saw it.",
        reason="Skip.",
    )
    blockers = runs.member_objection_blockers(con, run["id"])
    assert len(blockers) == 1
    assert blockers[0]["code"] == "demonstrated_error_declined"
    assert workflow._unfinished_reason(con, run["id"]) is not None


def test_followup_requires_matching_finished_card(lab):  # noqa: F811
    con, run, root = lab.con, lab.run, lab.root
    tid = _link_research_card(lab)
    _deliver_card(lab, tid, objections=[_sample_objection()])
    item, = runs.member_objections(con, run["id"])
    runs.dispose(con, item["id"], "reassign", answer="委托另一位成员复核原件",
                 reason="首读分母有歧义", plan_ref="check")
    assert runs.member_objection_blockers(con, run["id"])[0]["code"] == "member_objection_check_missing"
    assert len(runs.tasks(con, run["id"])) == 1
    second = cards.create(con, str(lab.tmp), "补证", "## deliverable\nx.md\n", "10033")
    runs.link_task(con, run["id"], second, kind="research", node=root, round=2, local_id="check")
    assert runs.member_objection_blockers(con, run["id"])
    _deliver_card(lab, second)
    assert not runs.member_objection_blockers(con, run["id"])


def test_unchanged_wrong_manuscript_is_withdrawn_after_two_repairs(lab, monkeypatch):  # noqa: F811
    con, run = lab.con, lab.run
    tid = _link_research_card(lab)
    _deliver_card(lab, tid, objections=[_sample_objection(claim="水灾发生在七月", demonstrated_error=True)])
    item, = runs.member_objections(con, run["id"])
    runs.dispose(con, item["id"], "correct", answer="已查原文", correction="水灾发生在八月。",
                 reason="原文月份为八月")
    bad = "据现存档案，水灾发生在七月。\n"
    monkeypatch.setattr(runs, "artifact_text", lambda _: bad)
    monkeypatch.setattr(report, "review_risks", lambda *_: [])
    repairs = []

    def repeat(*args, **kwargs):
        repairs.append(kwargs["attempt"])
        return {"markdown": bad}

    monkeypatch.setattr(report, "_candidate", repeat)
    result, _, details = report._publishable(con, run, {}, None, {}, None, {}, None)
    assert repairs == [1, 2]
    assert "水灾发生在七月" not in result and details["restricted"]
    assert "member_correction_missing" in {item["code"] for item in details["errors"]}


def test_same_claim_new_evidence_reopens_new_batch(lab, monkeypatch):  # noqa: F811
    con, run, node = lab.con, lab.run, lab.root
    tid = _link_research_card(lab)
    _deliver_card(lab, tid, objections=[_sample_objection()])
    first, = runs.member_objections(con, run["id"])
    runs.dispose(con, first["id"], "decline_investigation", answer="已核对", reason="材料不足")
    updated = _sample_objection(evidence="updated transcript [1:5]", demonstrated_error=True)
    tasks.add_event(con, tid, "research_objection", {"objections": [updated]}, generation=1)
    workflow._receive_objections(con, run, node, tasks.get(con, tid), consulted=True)
    second, = runs.member_objections(con, run["id"], unresolved_only=True)
    assert second["late"] and second["id"] != first["id"]
    calls = []

    def command(*args, **kwargs):
        calls.append(kwargs["key"])
        return {"payload": {"dispositions": []}}, ""

    monkeypatch.setattr(planner, "_command", command)
    for entry in (first, second):
        planner.dispose_objections(con, run, {}, None, node, [entry], round=1)
    assert len(set(calls)) == 2
