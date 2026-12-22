"""Regression cases for checking the delivered report, including a restricted one."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
import test_research_long_artifacts as artifacts
import test_research_verification as evidence

from misaka.core.research import (
    adjudication,
    bundle,
    drafts,
    report,
    runs,
    verification,
)

lab = artifacts.lab
trial = evidence.trial
declare = evidence.declare
BASE = "Initial article reviewing the evidence."


def review(lab, monkeypatch, count):
    tid, _ = artifacts._reviewed(lab)
    original = report.review_receipt

    def receipt(*args, **kwargs):
        row = original(*args, **kwargs)
        row["issues"] = [{"question": f"Check item [{i}]", "material": True}
                         for i in range(1, count + 1)]
        return row

    monkeypatch.setattr(report, "review_receipt", receipt)
    return tid


def answers(numbers):
    return [{"issue": i, "decision": "accept", "reason": f"Checked original section {i}."} for i in numbers]


@pytest.mark.parametrize("text", ["", "  ", "# Sources\n- \x60sources/册/input.txt\x60\n", "doc:abcdef012345#p3"])
def test_no_answer_can_be_verified_by_a_ledger(trial, text):
    con, run, _, root = trial
    (root / "input.txt").write_text("The value was 5.", encoding="utf8")
    declare(trial, [{"text": "Wrong quote", "source_file": "sources/册/input.txt", "quote": "A different text"}])
    result = verification.verify(con, run, text)
    scopes = {x["code"]: x["scope"] for x in result["issues"]}
    assert scopes["missing_answer"] == "answer" and scopes["quote_mismatch"] == "upstream"
    assert result["quality"] == "needs_revision"


def test_only_missing_review_replies_are_requested(lab, monkeypatch):
    tid = review(lab, monkeypatch, 11)
    calls = []

    def write(prompt, send):
        if not calls:
            replies = answers(i for i in range(1, 12) if i not in {4, 8})
        else:
            assert "Check item [4]" in prompt and "Check item [8]" in prompt
            assert "Check item [1]" not in prompt and "Checked original section 1." not in prompt
            replies = answers([4, 8])
        calls.append(prompt)
        send("candidate", markdown=BASE, resolutions=replies)
        return None, "done", None

    final = artifacts._adjudicate(lab, tid, write)
    meta = json.loads(runs.artifact(lab.con, final["artifact"])["metadata_json"])
    assert len(calls) == 2
    assert sorted(item["issue"] for item in meta["resolutions"]) == list(range(1, 12))
    assert meta["review_history"][0]["pending"] == [4, 8]
    assert meta["review_history"][1]["pending"] == []


def test_long_candidate_reply_repair_uses_index_and_exact_base(lab, monkeypatch):
    tid = review(lab, monkeypatch, 2)
    text = ["The evidence remains inconclusive."] * 1000
    text[327] = "A different interpretation must be considered."
    original = "## Findings\n" + "\n".join(text) + "\n"
    prompts = []

    def write(prompt, send):
        prompts.append(prompt)
        if len(prompts) == 1:
            send("candidate", markdown=original, resolutions=answers([1]))
        else:
            assert "Check item [2]" in prompt and "Check item [1]" not in prompt
            assert "read_base_line" in prompt and "Findings" in prompt and len(prompt) < len(original) / 2
            assert text[327] not in prompt
            viewed = send("verify", read_base_line=329)
            assert text[327] in viewed["content"][0]["text"]
            with pytest.raises(ValueError):
                send("unsafe", markdown="Only a fragment.\n")
            send("reply", base_sha256=drafts.digest(original), edits=[], resolutions=answers([2]))
        return None, "done", None

    result = artifacts._adjudicate(lab, tid, write)
    assert len(prompts) == 2 and result["content"].startswith(original)


def test_limited_delivery_checks_output_and_keeps_receipts_without_claims(lab, monkeypatch):
    tid = review(lab, monkeypatch, 3)
    bad = "5.9% − 6.2% = +0.3 个百分点"
    body = bad + "\nUnverified causes. \x60sources/candidate-only.txt\x60"
    calls = []

    def write(prompt, send):
        calls.append(prompt)
        replies = answers([1]) + [{"issue": 2, "decision": "accept", "reason": bad}]
        send("candidate", markdown=body, resolutions=replies)
        return None, "done", None

    final = artifacts._adjudicate(lab, tid, write)
    meta = json.loads(runs.artifact(lab.con, final["artifact"])["metadata_json"])
    assert len(calls) == 3
    assert final["quality"] == "limited" and bad not in final["content"]
    assert "Unverified causes" not in final["content"]
    assert meta["candidate_sha256"] == drafts.digest(body + "\n")
    assert meta["delivered_sha256"] == drafts.digest(final["content"])
    assert [r["issue"] for r in meta["resolutions"]] == [1]
    assert meta["pending_review"] == [2, 3]
    assert meta["resolutions"][0]["submission_id"] == meta["review_submission_id"]
    assert "评审意见与处置" in final["content"]
    assert "percentage_sign" in {i["code"] for i in meta["errors"]}
    assert "percentage_sign" not in {i["code"] for i in meta["checks"]["issues"]}
    assert not any(s["locator"] == "sources/candidate-only.txt" for s in meta["checks"]["sources"])
    bundle.final_bundle(lab.con, lab.run)
    assert "review_changed" not in {i["code"] for i in verification.verify(lab.con, lab.run)["issues"]}
    assert artifacts._adjudicate(lab, tid, None)["artifact"] == final["artifact"]


def test_zero_replies_are_not_repaired_by_an_unrelated_file_change(lab, monkeypatch):
    tid = review(lab, monkeypatch, 1)
    source = Path(lab.run["workspace"], "sources", "input.txt")
    source.parent.mkdir(exist_ok=True)
    source.write_text("Pinned source", encoding="utf8")

    def write(prompt, send):
        send("candidate", markdown=BASE + " \x60sources/input.txt\x60", resolutions=[])
        return None, "done", None

    final = artifacts._adjudicate(lab, tid, write)
    meta = json.loads(runs.artifact(lab.con, final["artifact"])["metadata_json"])
    assert meta["pending_review"] == [1]
    manifest = Path(bundle.final_bundle(lab.con, lab.run))
    assert meta["delivered_sha256"] in manifest.read_text(encoding="utf8")
    check = lambda: {i["code"] for i in verification.verify(lab.con, lab.run)["issues"]}
    assert "bundle_changed" not in check()
    manifest.write_text("# Missing all receipts\n", encoding="utf8")
    assert "bundle_changed" in check()


def test_changed_version_does_not_auto_inherit_or_keep_conflicting_receipts():
    target = {"review_submission_id": 55}
    old = {"markdown": "one", "target": target, "resolutions": answers([1, 2])}
    revision = {"markdown": "two", "target": target, "resolutions": answers([3])}
    assert adjudication.inherit(old, revision)["resolutions"] == answers([3])
    revision["markdown"] = "one"
    assert adjudication.inherit(old, revision)["resolutions"] == answers([1, 2, 3])
    assert adjudication.inherit(old, dict(revision, resolutions=[]))["resolutions"] == []
    assert adjudication.inherit(old, dict(revision, target={"review_submission_id": 56}))["resolutions"] == answers([3])


def test_independent_rows_survive_an_unrelated_upstream_failure(trial, monkeypatch):
    con, run, _, root = trial
    (root / "jobs.csv").write_bytes(b"employment\n2\n4\n")
    declare(trial, [{"text": "Sample mean", "claim_type": "calculation", "source_file": "sources/册/jobs.csv",
                     "unit": "FTE", "calculation": {"op": "mean", "field": "employment", "expected": 3}},
                    {"text": "Unrelated quotation", "source_file": "sources/册/jobs.csv", "quote": "Wrong"}])
    monkeypatch.setattr(report, "review_risks", lambda *_: [])
    monkeypatch.setattr(report, "_candidate", lambda *args, **kwargs: pytest.fail("Upstream work cannot edit prose"))
    monkeypatch.setattr(runs, "artifact_text", lambda _: "Sample mean is 3 FTE.\n")
    result, _, info = report._publishable(con, run, {}, None, {}, None, {}, None)
    assert info["repairs"] == 0 and info["answer_status"] == "partial"
    assert "3 FTE" in result and "入样 2 条" in result and "employment" in result
    assert "交资料负责人复核" in result and "Wrong" not in result
    (root / "jobs.csv").write_bytes(b"employment\n1\n5\n")
    result, _, info = report._publishable(con, run, {}, None, {}, None, {}, None)
    assert "3 FTE" not in result and info["answer_status"] == "missing"


def test_computation_requires_signed_number_correct_edition_and_candidate():
    text = "Result for paired respondents: +3.00 FTE.\n"
    source = "sources/survey.csv"
    checks = {"sources": [{"status": "located", "path": source, "sha256": "a" * 64}]}
    value = adjudication.Reproduction(drafts.digest(text), 1, "+3.00", 3.0,
                                      "Change", "FTE", "Paired respondents", {source: "a" * 64})
    assert value.supported(text, checks)
    assert not value.supported(text + "Revision", checks)
    assert not replace(value, printed="3.00").supported(text, checks)
    assert not replace(value, value=-3).supported(text, checks)
    assert not replace(value, line=2).supported(text, checks)
    assert not replace(value, sources={source: "b" * 64}).supported(text, checks)
    assert not replace(value, sample="").supported(text, checks)
    assert not replace(value, unit="").supported(text, checks)


def test_bundle_cannot_substitute_a_different_source_after_delivery(trial):
    con, run, _, root = trial
    path = root / "data.txt"
    path.write_bytes(b"first edition")
    locator = "sources/册/data.txt"
    report_text = f"Evidence in `{locator}`.\n"
    metadata = {"quality": "verified", "checks": verification.verify(con, run, report_text),
                "delivered_sha256": drafts.digest(report_text),
                "delivery_sources": {locator: drafts.digest("first edition")}}
    runs.write_text(con, run["id"], "final", "Final", runs.run_path(run, "final.md"), report_text,
                    metadata=metadata)
    manifest = Path(bundle.final_bundle(con, run))
    assert verification.verify(con, run)["quality"] == "verified"
    text = manifest.read_text(encoding="utf8")
    manifest.write_text(text.replace(drafts.digest("first edition"), "0" * 64), encoding="utf8")
    assert "bundle_changed" in {i["code"] for i in verification.verify(con, run)["issues"]}
    path.write_bytes(b"second edition")
    bundle.final_bundle(con, run)
    assert "← `sources/册/data.txt`" not in manifest.read_text(encoding="utf8")
    assert "bundle_changed" in {i["code"] for i in verification.verify(con, run)["issues"]}


@pytest.mark.parametrize("tamper", ["stripped", "submission", "appendix"])
def test_stripped_or_forged_review_receipt_cannot_pass_delivery_verification(lab, monkeypatch, tamper):
    tid = review(lab, monkeypatch, 2)

    def write(prompt, send):
        send("candidate", markdown=BASE, resolutions=answers([1, 2]))
        return None, "done", None

    final = artifacts._adjudicate(lab, tid, write)
    meta = json.loads(runs.artifact(lab.con, final["artifact"])["metadata_json"])
    assert final["content"].count("评审原意见") == 0 and "## 评审意见与处置" in final["content"]
    bundle.final_bundle(lab.con, lab.run)
    assert "review_changed" not in {i["code"] for i in verification.verify(lab.con, lab.run)["issues"]}
    content = final["content"]
    changed = dict(meta)
    if tamper == "stripped":
        content = BASE + "\n"
        changed.update(resolutions=[], pending_review=[])
    elif tamper == "submission":
        changed.update(review_submission_id=(meta["review_submission_id"] or 0) + 1)
    else:
        content = content.replace("Checked original section 1.", "Checked original section 99.")
    changed["delivered_sha256"] = drafts.digest(content)
    runs.write_text(lab.con, lab.run["id"], "final", "Final", runs.run_path(lab.run, "final.md"),
                    content, metadata=changed)
    bundle.final_bundle(lab.con, lab.run)
    checked = verification.verify(lab.con, lab.run)
    assert "review_changed" in {i["code"] for i in checked["issues"]}
    assert checked["quality"] == "needs_revision"


def test_stale_review_replies_do_not_attach_to_a_newer_candidate(lab, monkeypatch):
    tid = review(lab, monkeypatch, 1)
    draft = report._checkpoint(lab.con, lab.run, "draft")
    receipt = report.review_receipt(lab.con, lab.run, draft, tid)
    newer = report._save(lab.con, lab.run, "draft", "Revised draft after the review.\n")
    assert newer["sha256"] != draft["sha256"]
    with pytest.raises(ValueError, match="target"):
        report.review_receipt(lab.con, lab.run, newer, tid)
    with pytest.raises(ValueError, match="target"):
        report.finalize(lab.con, lab.run, {}, object(), review_task_id=tid)
    old = {"target": {"review_submission_id": receipt["submission_id"], "sha256": draft["sha256"]},
           "markdown": BASE, "resolutions": answers([1])}
    new_target = {"review_submission_id": receipt["submission_id"] + 1, "sha256": newer["sha256"]}
    stale = {"target": new_target, "markdown": BASE, "retain_resolutions": True}
    assert adjudication.inherit(old, stale).get("resolutions", []) == []
    assert len(adjudication.inherit({**old, "target": new_target}, stale)["resolutions"]) == 1
