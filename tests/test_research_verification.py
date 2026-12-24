"""Evidence checks apply independently of Research mode and of the model's conclusion."""
import hashlib
import json
from contextlib import closing
from pathlib import Path

import pytest

from misaka.core.documents import index as corpus
from misaka.core.network.card_contract import Finding
from misaka.core.platform import cards, tasks
from misaka.core.research import bundle, ledger, runs


@pytest.fixture
def trial(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "project"
    root = workspace / "sources" / "册"
    root.mkdir(parents=True)
    with closing(tasks.connect(str(tmp_path / "board.db"))) as con:
        run = runs.create(con, workspace=str(workspace), question="Compare estimates.")
        tid = cards.create(con, str(workspace), "Compare", "fixture body", "fixture")
        runs.link_task(con, run["id"], tid, kind="research", node=runs.root(con, run["id"]), local_id="compare")
        con.commit()
        yield con, run, tasks.get(con, tid), root


def declare(trial, items):
    con, run, task, _ = trial
    return ledger.ingest_report(con, run, task, {"findings": items})


def test_sources_in_project_are_preserved_and_deduplicated(trial):
    con, run, _, root = trial
    body = "## Sources\n"
    for i in range(10):
        src = root / f"edition-{i}.txt"
        src.write_text(f"entry {i}", encoding="utf-8")
        body += f"sources/册/edition-{i}.txt\n"
    body += "See \u0060sources/册/edition-2.txt#L1\u0060 and [one](sources/册/edition-1.txt).\n"
    runs.write_text(con, run["id"], "final", "Final", runs.run_path(run, "final.md"), body)
    manifest = Path(bundle.final_bundle(con, run)).read_text(encoding="utf-8")
    assert manifest.count("← \u0060sources/册/edition-") == 10
    assert manifest.count("sha256 ") == 10
    assert sorted(x.read_text(encoding="utf-8") for x in root.iterdir()) == [f"entry {i}" for i in range(10)]


def test_claim_pins_original_file_and_cli_rechecks_drift(trial, monkeypatch, capsys):
    con, run, _, root = trial
    file = root / "data.txt"
    file.write_text("A\nMessage from B.\n", encoding="utf-8")
    item = {"text": "B spoke", "source_file": "sources/册/data.txt#L2", "quote": "Message from B."}
    assert declare(trial, [item]) == {"findings": 1, "claims": 1}
    assert declare(trial, [item]) == {"findings": 0, "claims": 0}
    fid = ledger.findings(con, run["id"])[0]["id"]
    sha = ledger.claims(con, fid)[0]["evidence_sha"]
    assert sha == hashlib.sha256(file.read_bytes()).hexdigest()
    from misaka.config import CFG
    from misaka.core.research import verification

    runs.write_text(con, run["id"], "final", "Report", runs.run_path(run, "final.md"),
                    "B spoke. sources/册/data.txt#L2\n", metadata={"quality": "verified"})
    con.commit()
    monkeypatch.setitem(CFG, "db", con.execute("PRAGMA database_list").fetchone()[2])
    assert verification.verify_cli(run["id"], json_output=True) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["sources"][0]["sha256"] == sha
    before = con.total_changes
    file.write_text("A\nB did not speak.\n", encoding="utf-8")
    assert verification.verify_cli(run["id"], json_output=True) != 0
    changed = json.loads(capsys.readouterr().out)
    assert changed["quality"] == "needs_revision"
    assert any(x["status"] == "changed" for x in changed["sources"])
    assert con.total_changes == before


def test_locator_and_corrected_finding_are_scoped_to_run(trial):
    from misaka.core.research import verification

    con, run, _, root = trial
    (root / "table.txt").write_text("2019\nchange: -4%\n", encoding="utf-8")
    declare(trial, [{"text": "increased", "source_file": "sources/册/table.txt#L1", "quote": "-4%"}])
    old_id = ledger.findings(con, run["id"])[0]["id"]
    prior = verification.verify(con, run, "increased")
    assert any(x["code"] == "quote_mismatch" for x in prior["issues"])
    declare(trial, [{"text": "decreased", "source_file": "sources/册/table.txt#L2", "quote": "-4%",
                     "table": "2", "row": "employment", "column": "difference", "unit": "percent",
                     "sample": "matched", "version": "2019", "supersedes": old_id, "correction_reason": "sign checked"}])
    new_id = ledger.findings(con, run["id"])[1]["id"]
    detail = verification.finding_detail(con, run, old_id)
    assert detail["superseded_by"] == [new_id]
    assert verification.finding_detail(con, run, new_id)["table"] == "2"
    assert verification.finding_detail(con, {**run, "id": "other"}, old_id) is None
    fixed = verification.verify(con, run, "decreased")
    assert not any(x["code"] == "quote_mismatch" for x in fixed["issues"])
    assert fixed["corrections"][0]["supersedes"] == old_id
    assert any(x["code"] == "withdrawn_claim" for x in
               verification.verify(con, run, "increased")["issues"])


def test_doc_id_cannot_be_a_path_and_page_is_not_a_line():
    with pytest.raises(ValueError, match="source_file"):
        Finding(text="reading", doc_id="sources/x.txt", page=44)
    with pytest.raises(ValueError, match="correction_reason"):
        Finding(text="changed", supersedes="f_123456")


def test_derived_ocr_pages_require_versioned_explicit_mapping(trial, monkeypatch):
    _, run, _, root = trial
    workspace = run["workspace"]
    text = root / "article.txt"
    pdf = root / "article.pdf"
    text.write_text("OCR word", encoding="utf-8")
    pdf.write_bytes(b"%PDF-1.4\nfixture")
    monkeypatch.setattr(corpus, "extract_pages", lambda p, meta=None: ["Original page " * 4] * 3
                        if p.endswith(".pdf") else ["OCR excerpt " * 4])
    tid, _ = corpus.ingest(str(text), workspace=workspace, with_tree=False)
    pid, _ = corpus.ingest(str(pdf), workspace=workspace, with_tree=False)
    assert corpus.original_page(tid, 1, workspace=workspace) is None
    with pytest.raises(ValueError):
        corpus.associate_original(tid, pid, {1: 4}, workspace=workspace)
    corpus.associate_original(tid, pid, {1: 3}, workspace=workspace, version="first")
    got = corpus.original_page(tid, 1, workspace=workspace)
    assert got["page"] == 3 and got["doc_id"] == pid and Path(got["path"]) == pdf
    assert got["sha256"] == hashlib.sha256(pdf.read_bytes()).hexdigest()
    assert corpus.original_info(tid, workspace=workspace)["version"] == "first"
    assert corpus.original_page(tid, 2, workspace=workspace) is None
    pdf.write_bytes(b"new edition")
    assert corpus.original_page(tid, 1, workspace=workspace) is None


def test_arithmetic_with_wrong_sign_cannot_verify(trial):
    from misaka.core.research import verification

    con, run, _, root = trial
    (root / "table.csv").write_text("rate\n5.9\n6.2\n", encoding="utf-8")
    declare(trial, [{"text": "+0.3 percentage points", "source_file": "sources/册/table.csv",
                     "calculation": {"op": "difference", "field": "rate", "expected": 0.3, "tolerance": .01}}])
    report = verification.verify(con, run, "Reported +0.3 percentage points")
    assert report["quality"] == "needs_revision"
    assert "calculation_mismatch" in report["risks"]
    assert report["calculations"][0]["result"]["value"] == pytest.approx(-.3)


def test_no_project_escape_or_execution_from_declarations(trial):
    from misaka.core.research import verification

    con, run, _, root = trial
    (root.parents[2] / "secret.txt").write_text("not material", encoding="utf-8")
    declare(trial, [{"text": "A", "source_file": "../secret.txt"}])
    report = verification.verify(con, run, "A")
    assert report["quality"] != "verified"
    assert all(not x["sha256"] for x in report["sources"])
    assert "not material" not in json.dumps(report)
    with pytest.raises(ValueError):
        Finding(text="command", calculation='{"op":"exec","command":"run me"}')


def test_reader_scope_and_bounded_line_citations(trial):
    from misaka.core.network import worker
    from misaka.core.research import verification

    con, run, other, root = trial
    allowed = "sources/册/authority.txt"
    secret = "sources/册/private.txt"
    (root / "authority.txt").write_text("first line\nsecond line\n", encoding="utf-8")
    (root / "private.txt").write_text("not declared", encoding="utf-8")
    tid = cards.create(con, run["workspace"], "Restricted", "## Deliverable\nreply.md\n\nUse declared inputs.",
                       "10032", local_work={"input_paths": [allowed], "tools": ["read", "write"]})
    runs.link_task(con, run["id"], tid, kind="research", node=runs.root(con, run["id"]), local_id="restricted")
    t = tasks.get(con, tid)
    ok = {"text": "found", "source_file": allowed + "#L2", "quote": "second line"}
    assert worker.scoped_findings(con, t, [ok])[0]["source_file"] == allowed + "#L2"
    with pytest.raises(worker.InvalidLocalWork):
        worker.scoped_findings(con, t, [{**ok, "source_file": secret + "#L1"}])
    ledger.ingest_report(con, run, t, {"findings": [ok]})
    declare(trial, [{"text":"other", "source_file": secret}])
    a, b = [r["id"] for r in ledger.findings(con, run["id"])]
    assert verification.finding_detail(con, run, a, reader_task_id=tid)["claims"][0]["check"] == "located"
    assert verification.finding_detail(con, run, b, reader_task_id=tid) is None
    assert verification.finding_detail(con, run, a, reader_task_id=other["id"]) is None
    assert verification.finding_detail(con, run, b, reader_task_id="not-in-this-run") is None


def test_verification_does_not_create_a_pdf_label_cache(trial, monkeypatch):
    from misaka.core.research import verification

    con, run, _, root = trial
    src = root / "book.pdf"
    src.write_bytes(b"%PDF-1.4\nfake")
    monkeypatch.setattr(corpus, "extract_pages", lambda p, meta=None: ["Our data were collected in 1998."])
    monkeypatch.setattr(corpus, "_pdf_page_labels", lambda p: ["x"])
    doc, _ = corpus.ingest(str(src), workspace=run["workspace"], with_tree=False)
    declare(trial, [{"text":"dated", "doc_id":doc, "page":1, "quote":"collected in 1998."}])
    labels = Path(corpus.resolve_doc(doc, workspace=run["workspace"])) / "labels.json"
    assert not labels.exists()
    assert verification.verify(con, run, "dated")["quality"] == "verified"
    assert not labels.exists()


def test_plain_project_file_does_not_inherit_a_reviewer_digest(trial):
    con, run, _, root = trial
    source = root / "input.txt"
    source.write_text("at capture", encoding="utf-8")
    declare(trial, [{"text": "from the paper", "source_file": "sources/册/input.txt"}])
    runs.write_text(con, run["id"], "final", "Final", runs.run_path(run, "final.md"), "from the paper")
    output = Path(bundle.final_bundle(con, run))
    assert "← \u0060sources/册/input.txt\u0060" in output.read_text(encoding="utf-8")
    source.write_text("a different version", encoding="utf-8")
    manifest = Path(bundle.final_bundle(con, run)).read_text(encoding="utf-8")
    assert "source changed" in manifest and "← \u0060sources/册/input.txt\u0060" not in manifest


def test_no_fabricated_verification_of_legacy_source_or_unknown_run(trial, monkeypatch, capsys):
    from misaka.config import CFG
    from misaka.core.research import verification

    con, run, _, root = trial
    (root / "paper.txt").write_text("Declaration only", encoding="utf-8")
    runs.write_text(con, run["id"], "final", "Final", runs.run_path(run, "final.md"),
                    "Statement from sources/册/paper.txt")
    con.commit()
    monkeypatch.setitem(CFG, "db", con.execute("PRAGMA database_list").fetchone()[2])
    assert verification.verify_cli(run["id"], json_output=True) == 0
    assert json.loads(capsys.readouterr().out)["quality"] == "unchecked"
    assert verification.verify_cli("unknown", json_output=True) == 2
    assert json.loads(capsys.readouterr().out)["run_id"] == "unknown"


def test_operations_cannot_mark_unknown_operands_as_independent_source_data(trial):
    from misaka.core.research import verification

    con, run, _, _ = trial
    declare(trial, [{"text":"computed values", "calculation":{"op":"sum","values":[1,2],"expected":3}}])
    report = verification.verify(con, run, "computed values")
    assert report["calculations"][0]["basis"] == "declared_operands"
    assert report["quality"] == "limited"


def test_malformed_and_superseded_sources_never_erase_live_findings(trial):
    from misaka.core.research import verification

    con, run, _, root = trial
    (root / "report.txt").write_text("report text", encoding="utf-8")
    declare(trial, [{"text":"claim","source_file":"sources/册/report.txt","quote":"not given"}])
    old = ledger.findings(con, run["id"])[0]["id"]
    declare(trial, [{"text":"override","source_file":"sources/册/missing.txt",
                     "supersedes":old,"correction_reason":"disputed"}])
    checked = verification.verify(con, run, "claim")
    assert not checked["corrections"]
    assert {i["code"] for i in checked["issues"]} >= {"invalid_correction","quote_mismatch"}


def test_bad_field_name_is_not_a_zero_outcome(trial):
    from misaka.core.research import verification

    con, run, _, root = trial
    (root / "data.csv").write_text("count\n5\n2\n", encoding="utf-8")
    declare(trial, [{"text":"difference", "source_file":"sources/册/data.csv",
                     "calculation":{"op":"difference", "field":"other", "expected":3}}])
    result = verification.verify(con, run, "difference")
    assert result["quality"] == "limited" and "source_conflict" in result["risks"]
    assert not result["calculations"][0]["result"]


def test_captured_sample_and_evidence_snapshot_invalidate_on_change(trial):
    from misaka.core.research import verification

    con, run, _, root = trial
    src = root / "earnings.csv"
    src.write_text("monthly\n10\n20", encoding="utf8")
    item = {"text":"Our mean is 15", "claim_type":"calculation", "source_file":"sources/册/earnings.csv",
            "calculation":{"op":"mean","field":"monthly","expected":15}}
    declare(trial, [item])
    initial = verification.evidence_snapshot(con, run)
    assert len(initial) == 1 and initial[0][2] and initial[0][2] == initial[0][3]
    finding = verification.finding_detail(con, run, initial[0][0])
    assert finding["verification_status"] == "reproduced"
    assert finding["calculation"]["result"]["value"] == 15
    src.write_text("monthly\n20\n10", encoding="utf8")
    changed = verification.evidence_snapshot(con, run)
    assert initial[0][:3] == changed[0][:3] and changed[0][2] != changed[0][3]
    after = verification.finding_detail(con, run, initial[0][0])
    assert after["verification_status"] == "disputed"
    assert after["calculation"]["status"] == "insufficient"


def test_unavailable_data_are_cited_without_claim_of_reproduction(trial):
    from misaka.core.research import verification

    con, run, _, root = trial
    (root / "report.txt").write_text("They report 12 jobs.\n", encoding="utf-8")
    declare(trial, [{"text":"The authors report 12.", "source_file":"sources/册/report.txt",
                     "author_reported": True, "quote": "They report 12 jobs."}])
    fid = ledger.findings(con, run["id"])[0]["id"]
    item = verification.finding_detail(con, run, fid)
    assert item["verification_status"] == "author_reported"
    assert item["calculation"] is None


def test_invalid_correction_never_activates_or_disables_an_existing_statement(trial):
    from misaka.core.research import verification

    con, run, _, root = trial
    (root / "evidence.txt").write_text("prices increased", encoding="utf-8")
    declare(trial,[{"text":"prices increased", "source_file":"sources/册/evidence.txt"}])
    fid = ledger.findings(con, run["id"])[0]["id"]
    declare(trial,[{"text":"prices fell","supersedes":fid,"correction_reason":"an unproven claim",
                    "quote":"prices fell", "source_file":"sources/册/evidence.txt"}])
    assert verification.finding_detail(con, run, fid)["superseded_by"] == []
    assert verification.verify(con, run, "prices increased")["quality"] == "needs_revision"


def test_limited_preserves_only_located_operands_and_original_excerpts(trial):
    from misaka.core.research import adjudication, verification

    con, run, _, root = trial
    file = root / "data.txt"
    file.write_text("2020: 18.7%\n2010: 13.3%\n", encoding="utf-8")
    def data(values, expected):
        return {"text": "Compare rates", "source_file": "sources/册/data.txt#L1-L2",
                "quote": "2020: 18.7%\n2010: 13.3%", "claim_type": "calculation",
                "calculation": {"op": "percentage_points", "values":values,
                                "input_unit":"percent", "expected":expected, "tolerance":1e-6}}

    declare(trial, [data([18.7, 13.3],5.4), data([18.7, 13.2599],5.4401),
                    {"text":"a withdrawn count", "calculation":{"op":"sum","values":[38,38],"expected":76}}])
    check = verification.verify(con, run, "Candidate")
    report = adjudication.limited(check, [{"message":"Review incomplete."}])
    assert "18.7" in report and "5.4 个百分点" in report
    assert "5.4401" not in report and "得 76" not in report
    assert any(i["code"] == "operands_unsourced" for i in check["issues"])
    file.write_text("Changed", encoding="utf-8")
    check = verification.verify(con, run, "Candidate")
    assert "5.4 个百分点" not in adjudication.limited(check, [{"message":"Review incomplete."}])


def test_limited_never_repeats_a_mistaken_intermediate_artifact_as_source(trial):
    from misaka.core.research import adjudication, verification

    con, run, _, root = trial
    (root.parent.parent / "notes.md").write_text("Reference says 76 rows.", encoding="utf8")
    declare(trial, [{"text":"Rows", "source_file":"notes.md","quote":"Reference says 76 rows."}])
    result = adjudication.limited(verification.verify(con, run, "Candidate"), [{"message":"Wrong count."}])
    assert "Reference says 76 rows." not in result


@pytest.mark.parametrize(("source", "quote", "spec"), [
    ("Change: -4% vs 2%", "4% vs 2%", {"op":"percentage_points", "input_unit":"percent",
                                      "values":[4,2], "expected":2}),
    ("0.5 % vs 0.4 %", "0.5 % vs 0.4 %", {"op":"percentage_points", "input_unit":"fraction",
                                             "values":[0.5,0.4], "expected":10, "tolerance":1e-6}),
    ("Count: 1,238 jobs", "1,238 jobs", {"op":"sum", "values":[1,238], "expected":239}),
    ("Rate: 20.4%", "20.4", {"op":"sum","values":[20.4],"expected":20.4}),
])
def test_literal_operands_require_full_numbers_and_the_original_units(trial, source, quote, spec):
    from misaka.core.research import adjudication, verification

    con, run, _, root = trial
    (root / "data.txt").write_text(source, encoding="utf-8")
    declare(trial, [{"text":"Count", "source_file":"sources/册/data.txt#L1",
                     "calculation":spec, "quote":quote}])
    check = verification.verify(con, run, "New answer")
    result = adjudication.limited(check, [{"message":"Other problem."}])
    assert "仍可复算的结果" not in result
    if quote == "4% vs 2%":
        assert "4% vs 2%" not in result


def test_unverifiable_number_is_blocked_when_the_answer_repeats_it(trial):
    from misaka.core.research import verification

    con, run, _, _ = trial
    declare(trial, [{"text":"There are 76 cases.", "calculation":{"op":"sum","values":[38,38],"expected":76}}])
    assert verification.verify(con, run, "There are 76 cases.")["quality"] == "needs_revision"
    assert verification.verify(con, run, "The count remains unknown.")["quality"] == "limited"


def test_two_percentages_can_be_bound_to_distinct_original_excerpts(trial):
    from misaka.core.research import adjudication, verification

    con, run, _, root = trial
    refs = []
    for name, value in (("late", "16.91%"), ("early", "14.28%")):
        (root / (name + ".txt")).write_text("Share " + value, encoding="utf8")
        refs.append(f"sources/册/{name}.txt#L1")
        declare(trial, [{"text":name, "source_file":refs[-1], "quote":"Share " + value}])
    declare(trial, [{"text":"Increase of 2.63 pp.", "claim_type":"calculation",
                     "calculation":{"op":"percentage_points", "input_unit":"percent",
                                    "values":[16.91,14.28], "operand_sources":refs,
                                    "expected":2.63, "tolerance":0.001}}])
    checked = verification.verify(con, run, "Increase of 2.63 pp.")
    assert checked["quality"] == "verified"
    assert checked["calculations"][0]["operand_locators"] == refs
    assert "2.63 个百分点" in adjudication.limited(checked, [{"message":"Other error."}])
    (root / "early.txt").write_text("Share 12.28%", encoding="utf8")
    changed = verification.verify(con, run, "Increase of 2.63 pp.")
    assert changed["quality"] == "needs_revision"
    assert not changed["calculations"][0].get("operand_locators")
    assert "2.63 个百分点" not in adjudication.limited(changed, [{"message":"Other error."}])


def test_mistyped_excerpt_range_suggests_unique_line_without_accepting_it(tmp_path):
    from misaka.core.research import scope, verification
    path = tmp_path / "sources.md"
    path.write_text("[1:1]\n旧校\n\n[2:1]\n交由董事续办\n", encoding="utf8")
    assert "[2:1] sources.md#L5-L5" in scope._page_lines(tmp_path)
    note = {"source_file": "sources.md#L6-L7", "quote": "董事续办", "text": "系接办"}
    with pytest.raises(ValueError, match="sources.md#L5-L5"):
        verification.check_note(str(tmp_path), [note], None)
    assert note["source_file"] == "sources.md#L6-L7"
    verification.check_note(str(tmp_path), [dict(note, source_file="sources.md#L5-L5")], None)
    path.write_text("[1:1]\n交由董事续办\n\n[2:1]\n交由董事续办\n", encoding="utf8")
    with pytest.raises(ValueError, match="No unique"):
        verification.check_note(str(tmp_path), [note], None)


def test_multiple_file_names_require_distinct_evidence(trial):
    from misaka.core.research import verification

    _, run, _, _ = trial
    with pytest.raises(ValueError, match="operand_sources"):
        verification.check_note(run["workspace"],
            [{"source_file":"sources/before.txt#L3、sources/variant.txt#L3", "text":"value"}], None)


@pytest.mark.parametrize("valid", [True, False])
def test_multiple_source_corrections_require_every_operand_before_superseding(trial, valid):
    from misaka.core.research import verification

    con, run, _, root = trial
    refs = ["sources/册/late.txt#L1", "sources/册/early.txt#L1"]
    early = "14.28%" if valid else "12.28%"
    (root / "late.txt").write_text("Share 16.91%", encoding="utf8")
    (root / "early.txt").write_text("Share " + early, encoding="utf8")
    declare(trial, [{"text":"Previous report", "source_file":refs[0], "quote":"Share 16.91%"}])
    old = ledger.findings(con, run["id"])[0]["id"]
    declare(trial, [{"text":"Current", "source_file":refs[0], "quote":"Share 16.91%"},
                    {"text":"Earlier", "source_file":refs[1], "quote":"Share " + early}])
    update = {"text":"Increase of 2.63 pp.", "claim_type":"calculation", "supersedes":old,
              "correction_reason":"Use the same age groups.",
              "calculation":{"op":"percentage_points", "input_unit":"percent", "values":[16.91,14.28],
                             "operand_sources":refs, "expected":2.63, "tolerance":0.001}}
    if not valid:
        update.update(source_file=refs[0], quote="Share 16.91%")
    declare(trial, [update])
    result = verification.verify(con, run, update["text"])
    assert bool(result["corrections"]) == valid
    assert bool(verification.finding_detail(con, run, old)["superseded_by"]) == valid
    assert result["quality"] == ("verified" if valid else "needs_revision")


@pytest.mark.parametrize("minus", ["－","–","—","−","-"])
def test_printed_sign_cannot_be_lost_in_an_operand(trial, minus):
    from misaka.core.research import verification

    con, run, _, root = trial
    quote = f"Change: {minus}4% vs 2%"
    f = root / "sample.txt"
    f.write_text(quote, encoding="utf8")
    source = "sources/册/sample.txt"
    assert verification._text_location(f, source, "4% vs 2%") != "located"
    declare(trial, [{"text":"Change", "source_file":source, "quote":quote, "calculation":{
        "op":"percentage_points","input_unit":"percent","values":[4,2],"expected":2}}])
    report = verification.verify(con, run, "Change")
    assert not report["calculations"][0]["operand_locators"]


def test_literal_windows_percent_lines_do_not_require_a_range(tmp_path):
    from misaka.core.research import verification

    p = tmp_path / "data.txt"
    p.write_bytes(b"Share 16.91%\r\nEarly 14.28%\r\n")
    for locator in ("data.txt","data.txt#L1-L2"):
        for quote in ("Share 16.91%\nEarly 14.28%", "Share 16.91%\r\nEarly 14.28%"):
            assert verification._text_location(p, locator, quote) == "located"


def test_unsigned_quote_cannot_support_an_asserted_result_in_a_limited_report(trial):
    from misaka.core.research import verification

    con, run, _, root = trial
    (root / "sample.txt").write_text("Change: -4% vs 2%", encoding="utf8")
    text = "The corrected result is 2 pp."
    declare(trial, [{"text":text, "source_file":"sources/册/sample.txt", "quote":"4% vs 2%",
                     "calculation":{"op":"percentage_points", "input_unit":"percent",
                                    "values":[4,2], "expected":2}}])
    result = verification.verify(con, run, text)
    assert result["quality"] == "needs_revision"
    assert any(x["code"]=="operands_unsourced" and x["severity"]=="error" for x in result["issues"])

    from contextlib import nullcontext
    from unittest.mock import patch

    from misaka.core.research import report

    # Exercise both replacement attempts and the actual publication choice.
    with (patch.object(report, "_candidate", return_value={"markdown":text}),
          patch.object(report, "review_risks", return_value=[]),
          patch.object(runs, "owned_txn", return_value=nullcontext()),
          patch.object(runs, "record_run_action"),
          patch.object(runs, "artifact_text", return_value=text)):
        delivered, _, info = report._publishable(con, run, {}, None, {}, None, {}, None)
    assert text not in delivered and info["quality"] == "limited" and info["repairs"] == 2


@pytest.mark.parametrize(("second_locator","unit","accepted"), [
    ("#L3", "percentage_points", True),
    ("#L2", "percentage_points", False),
    ("#L2-L4", "percentage_points", False),
    ("#L3", "people", False),
])
def test_signed_percentage_point_difference_requires_the_precise_input_lines(trial, second_locator, unit, accepted):
    from misaka.core.research import adjudication, verification

    con, run, _, root = trial
    for source, value in (("a", "0.88 %"), ("b", "0.61 %")):
        path = root / f"{source}.txt"
        path.write_bytes(f"Residents\r\nCohort\r\nRate {value}\r\nOther\r\n".encode())
        declare(trial, [{"text":source, "source_file":f"sources/册/{source}.txt#L1-L3", "quote":f"Rate {value}",
                         "unit":"percent"}])
    declare(trial, [{"text":"Decline", "claim_type":"calculation", "unit":unit,
                     "calculation":{"op":"difference","values":[0.61,0.88],"expected":-0.27,"tolerance":0.005,
                                    "operand_sources":["sources/册/b.txt#L3","sources/册/a.txt"+second_locator]}}])
    verified = verification.verify(con, run, "Decline")
    assert bool(verified["calculations"][0].get("operand_locators")) == accepted
    assert ("-0.27 个百分点" in adjudication.limited(verified,[{"message":"Open issue."}])) == accepted


def test_final_bundle_keeps_material_cited_only_in_an_accepted_card(trial):
    con, run, task, root = trial
    (root / "rows.dat").write_text("input", encoding="utf8")
    (root / "unused.dat").write_text("unrelated", encoding="utf8")
    (Path(run["workspace"]) / "private.txt").write_text("not material", encoding="utf8")
    con.execute("UPDATE tasks SET status='done' WHERE id=?", (task["id"],))
    con.commit()
    runs.write_text(con, run["id"], "task_output", "Card", "cards/data/result.md",
                    "Recomputed from `sources/册/rows.dat`. Ignore `sources/../private.txt`.",
                    task_id=task["id"])
    runs.write_text(con, run["id"], "final", "Final", runs.run_path(run, "final.md"), "Limited.")
    manifest = Path(bundle.final_bundle(con, run)).read_text(encoding="utf8")
    assert manifest.count("← `sources/册/rows.dat`") == 1
    assert "unused.dat" not in manifest and "private.txt" not in manifest
    assert hashlib.sha256(b"input").hexdigest() in manifest


def test_card_relative_citations_require_a_matching_registered_output(trial):
    from misaka.core.research import verification

    con, run, task, _ = trial
    base = Path(run["workspace"]) / "cards" / task["id"]
    con.execute("UPDATE tasks SET output_dir=? WHERE id=?", (str(base), task["id"]))
    con.commit()
    name = "reports/sample.txt"
    runs.write_text(con, run["id"], "task_output", "Table", str(base / name), "A\nValue 18.\n", task_id=task["id"])
    (base / "other.txt").write_text("unregistered", encoding="utf8")
    for ref in (name + "#L2", name + "#§3", "other.txt", "../private.txt"):
        declare(trial, [{"text": "Check " + ref, "source_file": ref}])
    records = [verification.finding_detail(con, run, x["id"])["claims"][0]
               for x in ledger.findings(con, run["id"])]
    by_name = {row.get("declared_locator", row["locator"]): row for row in records}
    line = by_name[name + "#L2"]
    assert line["status"] == "located" and line["check"] == "lines_exist"
    assert line["path"] == f"cards/{task['id']}/{name}"
    assert not line["evidence_sha"]
    assert by_name[name + "#§3"]["check"] == "unavailable"
    assert by_name["other.txt"]["status"] == by_name["../private.txt"]["status"] == "missing"
    (base / name).write_text("edited", encoding="utf8")
    assert any(r["code"] == "settled_artifact_changed" for r in verification.verify(con, run, "")["issues"])


def test_reindexing_a_changed_submission_cannot_introduce_a_new_source(trial):
    con, run, task, root = trial
    (root / "uncited.dat").write_text("unused", encoding="utf8")
    con.execute("UPDATE tasks SET status='done' WHERE id=?", (task["id"],))
    con.commit()
    _, path = runs.write_text(con, run["id"], "task_output", "Card", "cards/data/result.md",
                              "Originally delivered.", task_id=task["id"])
    path = Path(path)
    path.write_text("Edited to include `sources/册/uncited.dat`.", encoding="utf8")
    index = bundle.project_index(run["workspace"])
    index.digests[str(path.resolve())] = hashlib.sha256(path.read_bytes()).hexdigest()
    collector = bundle._Collector(con, run, index)
    collector.declared_materials(tasks.get(con, task["id"]))
    assert not collector.sources
    assert any("source changed" in reason for _, reason, _ in collector.unresolved)
