"""Regression pairs for the public evidence grammar and report checks."""

import pytest
import test_research_verification

from misaka.core.documents.line_ranges import split_lines
from misaka.core.research import adjudication, drafts, recompute, verification

trial = test_research_verification.trial


def test_disjoint_line_locator_cannot_quote_through_a_gap(tmp_path):
    path = tmp_path / "source.txt"
    path.write_text("first\nprivate line\nthird\nfourth\n", encoding="utf8")
    locator = "source.txt#L1,L3-L4"
    assert split_lines(locator)[0] == "source.txt"
    assert verification._text_location(path, locator, "third") == "located"
    assert (
        verification._text_location(path, locator, "private line") == "quote_mismatch"
    )
    assert verification._text_location(path, locator, "first third") == "quote_mismatch"
    assert verification._text_location(path, locator + ",L7", "") == "invalid_lines"


def test_percentage_point_scale_is_explicit():
    for unit, values in [("fraction", [0.187, 0.1326]), ("percent", [18.7, 13.26])]:
        result = recompute.calculate(
            {"op": "percentage_points", "values": values, "input_unit": unit}
        )
        assert result["value"] == pytest.approx(5.44)
    with pytest.raises(ValueError, match="input_unit"):
        recompute.parse({"op": "percentage_points", "values": [18.7, 13.26]})


def test_line_edit_uses_original_line_under_the_correct_hash_only():
    source = "同文\r\n中间\r\n同文\r\n"
    request = adjudication.CandidateText(
        base_sha256=drafts.digest(source), edits=[{"line": 3, "after": "改文"}]
    )
    assert adjudication.amend(source, request) == "同文\r\n中间\r\n改文\r\n"
    with pytest.raises(ValueError, match="draft changed"):
        adjudication.amend("新版本\n" + source, request)
    with pytest.raises(ValueError, match="draft changed"):
        adjudication.amend(source, request.model_copy(update={"base_sha256": None}))


@pytest.mark.parametrize("edits", [
    [{"line": 9, "after": "Z"}], [{"after": "Z"}],
    [{"line": 1, "before": None, "after": "Z"}],
    [{"line": 1, "before": "B", "after": "Z"}],
    [{"line": 1, "after": "Z"}, {"before": "A", "after": "ZZ"}],
])
def test_line_edit_rejects_bad_targets(edits):
    source = "A\nB\n"
    with pytest.raises(ValueError):
        request = adjudication.CandidateText(base_sha256=drafts.digest(source), edits=edits)
        adjudication.amend(source, request)


def test_draft_can_patch_one_of_two_equal_lines():
    source = "A\r\nB\r\nA\r\n"
    request = adjudication.CandidateText.model_validate(
        {
            "base_sha256": drafts.digest(source),
            "edits": [{"line": 3, "before": "A", "after": "Z"}],
        }
    )
    assert adjudication.amend(source, request) == "A\r\nB\r\nZ\r\n"
    with pytest.raises(ValueError, match="line"):
        adjudication.amend(
            source,
            request.model_copy(
                update={"edits": [request.edits[0].model_copy(update={"line": 2})]}
            ),
        )


@pytest.mark.parametrize(
    ("body", "bad"),
    [
        ("5.9% − 6.2% = +0.3 个百分点", True),
        ("5.9% − 6.2% = −0.3 个百分点", False),
        ("6.8% - 3% = +3.8 个百分点", False),
        ("5.9% 到 6.2%，增加 0.3 个百分点", False),
        ("两者逐位一致，均值 −0.238（刊出 −0.237）。", True),
        ("均值 −0.238（刊出 −0.237），末位不一致。", False),
        ("均值 −0.238（刊出 −0.237），标准误与刊出值逐位吻合。", False),
        ("The two rates differ. 6% - 8% = 2 percentage points.", True),
    ],
)
def test_candidate_sign_and_precision(body, bad):
    from misaka.core.research.fact_checks import contradictions

    assert bool(list(contradictions(body))) == bad


def test_corrected_and_superseded_statements_may_be_shown_together():
    checks = {"corrections": [{"previous": "sample 1", "text": "sample 2"}]}
    assert not adjudication.problems(
        "sample 1 corrected to sample 2",
        "sample 1 corrected to sample 2",
        None,
        [],
        checks,
    )


def test_wrong_artifact_change_reference_and_swapped_variable():
    before = "| 州际系数 | 2.33 |\n| 工资单周期 | 0.76 |"
    after = "| 州际系数 | 0.76 |\n| 工资单周期 | 2.33 |"
    record = {
        "locator": "sources/table.txt",
        "path": "sources/table.txt",
        "status": "located",
    }
    changes = [{"passage": after, "locator": record["locator"], "reason": "layout"}]
    problems = adjudication.problems(
        before, after, None, [], {"sources": [record]}, changes
    )
    assert any(item["code"] == "table_binding" for item in problems)
    assert not adjudication.problems(
        before, "\n".join(reversed(before.splitlines())), None, [], {}
    )


def test_uploaded_file_cannot_change_between_submit_and_settle(trial):
    from misaka.core.network import dispatch, worker
    from misaka.core.platform import tasks
    from misaka.core.research import ledger

    con, run, task, root = trial
    source = root / "file.txt"
    source.write_text("old edition", encoding="utf8")
    import hashlib

    old = hashlib.sha256(source.read_bytes()).hexdigest()
    declaration = {"text": "A finding", "source_file": "sources/册/file.txt#L1"}
    tasks.add_event(
        con,
        task["id"],
        "card_evidence",
        {"findings": [declaration]},
        generation=task["generation"],
    )
    worker.record_output_baseline(con, task)
    submission = worker.build_submission(con, task, "Evidence.")
    report = dispatch.prepare_submission(task, submission).payload
    source.write_text("new edition", encoding="utf8")
    ledger.ingest_report(con, run, task, report)
    finding = ledger.findings(con, run["id"])[0]
    assert ledger.claims(con, finding["id"])[0]["evidence_sha"] == old
    assert verification.verify(con, run, "Result.")["quality"] == "needs_revision"


def test_history_rechecks_sources_cited_only_in_final(trial):
    from misaka.core.research import runs

    con, run, _, root = trial
    source = root / "report.txt"
    source.write_text("old edition", encoding="utf8")
    text = "Cited here. `sources/册/report.txt`\n"
    checks = verification.verify(con, run, text)
    assert checks["quality"] == "verified"
    runs.write_text(
        con,
        run["id"],
        "final",
        "Report",
        runs.run_path(run, "final.md"),
        text,
        metadata={"quality": "verified", "checks": checks},
    )
    source.write_text("another edition", encoding="utf8")
    assert verification.verify(con, run)["quality"] == "needs_revision"


def test_percentage_point_scale_from_file(tmp_path):
    data = tmp_path / "p.csv"
    data.write_text("x\n18.7\n13.26\n", encoding="utf8")
    with pytest.raises(ValueError, match="input_unit"):
        recompute.calculate({"op": "percentage_points", "field": "x"}, data)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("A 样本 n=357，B 样本 n=351", "A 样本 n=351，B 样本 n=357"),
        ("州际系数 2.33，工资单周期 0.76", "州际系数 0.76，工资单周期 2.33"),
        ("Coefficient `-0.76`", "Coefficient `+0.76`"),
    ],
)
def test_changed_inline_facts_need_support(a, b):
    assert adjudication.problems(a, b, None, [], {})


def test_revision_separates_citation_addresses_and_repeated_dates_from_figures():
    old = "1926年接办，该校早于1926，见[材料丙:3]。"
    new = ("1926年接办[材料丙:3, sources.md#L8-L8]。该校早于1926已存在。"
           "初创不能认定为1926年，接办在1926年。换匾亦见于1926。[材料丁:4][1:2]")
    assert not adjudication.problems(old, new, None, [], {})
    error = {"code": "invalid_lines", "severity": "error"}
    assert adjudication.problems(old, new, None, [], {"issues": [error]}) == [error]


@pytest.mark.parametrize("claim", [
    "改名于1927年。", "另有1926名学生。", "人数高于1926人。", "另有3人。", "另一班也有20人。",
    "实收比例为[比例:56]。", "计[材料甲:4人]。",
])
def test_revision_new_claim_stays_visible_even_if_number_already_in_a_locator_or_date(claim):
    old = "1926年接办[材料丙:3]。甲班有20人。"
    assert any(e["code"] == "numeric_change" for e in adjudication.problems(old, old + claim, None, [], {}))


def test_quantity_cannot_borrow_a_removed_date_or_citation():
    errors = adjudication.problems("1926年接办[材料甲:3]。", "共1926人，另3人。", None, [], {})
    assert any(e["code"] == "numeric_change" and "1926, 3" in e["message"] for e in errors)


def test_partial_report_edits_can_be_explicitly_final():
    original = "Original line"
    request = adjudication.CandidateText(
        base_sha256=drafts.digest(original), edits=[], final=True
    )
    assert adjudication.amend(original, request) == original


def test_candidate_rechecks_the_actual_declared_result(trial):
    con, run, task, root = trial
    from misaka.core.research import ledger

    (root / "nums.csv").write_text("x\n5\n7\n99\n", encoding="utf8")
    item = {
        "text": "Mean.",
        "claim_type": "calculation",
        "source_file": "sources/册/nums.csv",
        "calculation": '{"op":"mean","field":"x","expected":37}',
    }
    ledger.ingest_report(con, run, task, {"findings": [item]})
    assert (
        verification.verify(con, run, "均值 999，n=88。")["quality"] == "needs_revision"
    )
    assert verification.verify(con, run, "均值 37，n=3。")["quality"] == "verified"


def test_row_selection_never_silently_recomputes_the_entire_file(trial):
    con, run, task, root = trial
    from misaka.core.research import ledger

    (root / "nums.csv").write_text("x\n5\n7\n99\n", encoding="utf8")
    item = {
        "text": "Mean.",
        "claim_type": "calculation",
        "source_file": "sources/册/nums.csv#L2-L3",
        "calculation": '{"op":"mean","field":"x","expected":37}',
    }
    ledger.ingest_report(con, run, task, {"findings": [item]})
    assert (
        verification.verify(con, run, "Mean")["calculations"][0]["status"]
        == "insufficient"
    )


def test_snapshot_has_citations_even_without_any_findings(trial):
    from misaka.core.research import runs

    con, run, _task, root = trial
    source = root / "body.txt"
    source.write_text("Old", encoding="utf8")
    runs.write_text(
        con,
        run["id"],
        "synthesis",
        "Answer",
        "version.md",
        "sources/册/body.txt#L1\n",
        branch_id=runs.root(con, run["id"])["id"],
    )
    snapshot = verification.evidence_snapshot(con, run)
    source.write_text("New", encoding="utf8")
    assert snapshot and verification.evidence_snapshot(con, run) != snapshot


def test_reading_distinct_pages_is_progress():
    from misaka.core.research.progress import Progress

    p = Progress()
    for i in range(25):
        p.receipt("read", {"path": str(i)}, "same type", False)
        assert p.next_round(i) is None
    for i in range(7):
        p.receipt("doc_list", {}, "unchanged", False)
        action = p.next_round(i + 30)
    assert action == "hint"


def test_output_limit_preserves_the_native_lease_and_alias():
    from misaka.extensions.misaka_lcm.host.summary_budget import (
        output_cap,
        preserve_cap,
    )

    for overrides in (
        {"max_tokens": 99999},
        {"max_completion_tokens": 99999},
        {"max_output_tokens": 321},
    ):
        payload = {"max_tokens": 1194}
        native = output_cap(payload)
        payload.update(overrides)
        preserve_cap(payload, native, 12000)
        assert payload == {"max_tokens": min(1194, *overrides.values())}


@pytest.mark.parametrize(
    "flag,args",
    [
        ("--choice", ["finish", "deep"]),
        ("--mode", ["standard", "deep"]),
        ("--request-id", ["u_1", "u_2"]),
    ],
)
def test_research_duplicate_flags_cannot_select_a_different_mode(flag, args):
    from misaka.cli.app import _parser

    with pytest.raises(SystemExit):
        _parser().parse_args(["research", flag, args[0], flag, args[1]])


def test_report_review_response_also_has_to_add_up():
    issue = {"issue": 1, "decision": "accept", "reason": "5.9% − 6.2% = +0.3 个百分点"}
    errors = adjudication.problems("A", "A", {"issues": [{}]}, [issue], {})
    assert any(e["code"] == "percentage_sign" for e in errors)


def test_invalid_saved_policy_never_silently_becomes_deep():
    from misaka.core.research import runs

    with pytest.raises(ValueError, match="Saved Research"):
        runs.limits(
            {
                "limits_json": '{"mode":"standard","plan_approval":true,"max_output_tokens":-1}'
            }
        )


def test_correction_locator_must_match_the_new_reference_and_its_lines(trial):
    con, run, _, root = trial
    (root / "facts.txt").write_text("first\n42 cases\n", encoding="utf8")
    old = "n=41"
    new = "n=42"

    def check(number):
        changes = [
            {
                "locator": f"sources/册/facts.txt#L{number}",
                "passage": "n=42",
                "reason": "Updated source.",
            }
        ]
        checked = new + adjudication.change_notes(changes)
        evidence = verification.verify(con, run, checked)
        return adjudication.problems(old, new, None, [], evidence, changes)

    assert not check(2)
    assert any(row["code"] == "change_source" for row in check(3))


def test_candidate_cannot_inherit_another_editions_publication_pages():
    original = "Paper 720–765 sources/a.pdf\nReply 766–780 sources/b.pdf"
    bad = original.replace("766–780", "720–765")
    assert any(
        row["code"] == "citation_binding"
        for row in adjudication.problems(original, bad, None, [], {})
    )


def test_settled_card_text_drift_blocks_an_unrelated_candidate(trial):
    from misaka.core.research import runs

    con, run, task, root = trial
    runs.write_text(
        con,
        run["id"],
        "task_output",
        "Accepted",
        "evidence.md",
        "First version",
        branch_id=runs.root(con, run["id"])["id"],
        task_id=task["id"],
    )
    (root.parent.parent / "evidence.md").write_text("Changed", encoding="utf8")
    result = verification.verify(con, run, "Answer.")
    assert result["quality"] == "needs_revision"
    assert "settled_artifact_changed" in {i["code"] for i in result["issues"]}


@pytest.mark.parametrize("tool", ["bash", "read"])
def test_overlapping_material_gets_a_hint_without_blocking_new_ranges(tool):
    from misaka.core.research.progress import Progress

    p = Progress()
    actions = []
    for offset in range(12):
        text = "\n".join(f"Unique line {i} of a long interview." for i in range(offset, offset + 48))
        p.receipt(tool, {"offset": offset + 1}, text, False)
        actions.append(p.next_round(offset))
    assert actions.count("overlap") == 1
    assert p.stalled == 0 and p.last_overlap == 47
    assert "long interview" not in repr(p)
    for offset in range(12, 40):
        text = "\n".join(f"New evidence in other region {i}" for i in range(offset*100, offset*100+48))
        p.receipt(tool, {"offset": offset*100}, text, False)
        assert p.next_round(offset) is None
