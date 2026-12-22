"""Frozen synthetic offline tests for conservative recovery of supported textual analysis."""
from contextlib import closing
from pathlib import Path

import pytest

from misaka.core.documents import index as corpus
from misaka.core.platform import cards, tasks
from misaka.core.research import adjudication, ledger, runs, verification


@pytest.fixture
def trial(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "project"
    root = workspace / "sources" / "archive"
    root.mkdir(parents=True)
    with closing(tasks.connect(str(tmp_path / "board.db"))) as con:
        run = runs.create(
            con,
            workspace=str(workspace),
            question="How did the 1920 decree reshape local tax administration?",
        )
        tid = cards.create(con, str(workspace), "Archive", "fixture body", "fixture")
        runs.link_task(con, run["id"], tid, kind="research", node=runs.root(con, run["id"]), local_id="archive")
        con.commit()
        yield con, run, tasks.get(con, tid), root


def declare(trial, items):
    con, run, task, _ = trial
    return ledger.ingest_report(con, run, task, {"findings": items})


def _kana_doc(workspace, monkeypatch, pages):
    digest = "a" * 12
    data = {
        "doc_id": digest,
        "sha256": "b" * 64,
        "path": str(Path(workspace) / "sources" / "archive" / "kana.pdf"),
        "pages": pages,
        "ocr": False,
        "ocr_pages": [],
    }
    from misaka.core.research import locators

    doc_path = Path(workspace) / "sources" / "archive" / "kana.pdf"
    doc_path.write_bytes(b"%PDF-1.4\n% synthetic fixture\n")
    actual_sha = corpus.sha256_file(str(doc_path))
    data["sha256"] = actual_sha
    data["path"] = str(doc_path)
    monkeypatch.setattr(corpus, "doc_row", lambda doc_id, workspace=None: {
        "doc_id": digest,
        "sha256": data["sha256"],
        "ocr": False,
        "ocr_pages": [],
    } if doc_id == digest else None)
    monkeypatch.setattr(corpus, "sha256_file", lambda _path: data["sha256"])

    def _resolve(name, root, allowed=None):
        if name.startswith(f"doc:{digest}"):
            return data["path"]
        return None

    monkeypatch.setattr(locators, "source_path", _resolve)
    monkeypatch.setattr(verification, "source_path", _resolve)

    def _locate(doc_id, quote, page=None, workspace=None, include_labels=False):
        if doc_id != digest or page is None or not (1 <= page <= len(pages)):
            return {"status": "not_found"}
        text = pages[page - 1]
        if quote in text:
            return {"status": "on_page", "page": page, "match": corpus.MATCH_LITERAL, "kana_folded": False}
        norm_q = corpus.normalize_for_quote_match(quote, False, fold_kana=True)
        norm_t = corpus.normalize_for_quote_match(text, False, fold_kana=True)
        if norm_q and norm_q in norm_t:
            return {
                "status": "on_page",
                "page": page,
                "match": corpus.MATCH_FOLDED,
                "kana_folded": True,
                "matched_text": text,
            }
        return {"status": "not_found"}

    monkeypatch.setattr(corpus, "locate_quote", _locate)
    return digest


def test_recovers_supported_fact_and_distinguishes_interpretation_from_verbatim_quote(trial):
    con, run, _, root = trial
    src = root / "edict.txt"
    src.write_text(
        "The decree centralized county tax receipts under the treasury.\n"
        "Local guilds retained supervision of market weights.\n",
        encoding="utf-8",
    )
    declare(trial, [
        {
            "text": "The decree centralized county tax receipts under the treasury.",
            "claim_type": "fact",
            "source_file": "sources/archive/edict.txt#L1",
            "quote": "The decree centralized county tax receipts under the treasury.",
        },
        {
            "text": "This arrangement reflects a compromise between fiscal centralization and local guild autonomy.",
            "claim_type": "interpretation",
            "source_file": "sources/archive/edict.txt#L2",
            "quote": "Local guilds retained supervision of market weights.",
        },
        {
            "text": "Magistrates therefore faced narrower discretionary leeway over market fees.",
            "claim_type": "inference",
            "source_file": "sources/archive/edict.txt#L1",
            "quote": "The decree centralized county tax receipts under the treasury.",
        },
    ])
    checks = verification.verify(con, run, "Candidate draft.")
    assert "supported_claims" in checks
    assert len(checks["supported_claims"]) == 3
    by_type = {item["claim_type"]: item for item in checks["supported_claims"]}
    assert by_type["fact"]["support_kind"] == "quoted_fact"
    assert by_type["interpretation"]["support_kind"] == "interpretation"
    assert by_type["inference"]["support_kind"] == "interpretation"

    report = adjudication.limited(checks, [{"message": "Review incomplete."}])
    # Verbatim quote section stays intact.
    assert "## 可直接查到的原文" in report
    # Supported facts and interpretations are kept in separate, clearly labeled sections.
    assert "## 已有原件引文支撑的陈述" in report
    assert "## 待核释义与推断（非逐字引文）" in report
    fact_sec, _, interp_sec = report.partition("## 待核释义与推断（非逐字引文）")
    assert "The decree centralized county tax receipts under the treasury." in fact_sec
    assert "compromise between fiscal centralization and local guild autonomy" in interp_sec
    assert "Magistrates therefore faced narrower discretionary leeway" in interp_sec
    assert "compromise between fiscal centralization" not in fact_sec
    # Fallback "no reliable answer" message must not appear when supported analysis is preserved.
    assert "主问题尚缺可靠答复。现有记录不足以确认计算或论证" not in report
    # Does not fabricate a calculation section.
    assert "## 仍可复算的结果" not in report


def test_excludes_normative_author_reported_unquoted_and_risk_flagged_findings(trial):
    con, run, _, root = trial
    src = root / "chronicle.txt"
    src.write_text("The council suspended the levy after the drought.\n", encoding="utf-8")
    declare(trial, [
        {
            "text": "The council acted justly in suspending the levy.",
            "claim_type": "normative",
            "source_file": "sources/archive/chronicle.txt#L1",
            "quote": "The council suspended the levy after the drought.",
        },
        {
            "text": "The chronicle asserts the suspension happened after the drought.",
            "claim_type": "fact",
            "author_reported": True,
            "source_file": "sources/archive/chronicle.txt#L1",
            "quote": "The council suspended the levy after the drought.",
        },
        {
            "text": "A line reference without a verbatim quote.",
            "claim_type": "fact",
            "source_file": "sources/archive/chronicle.txt#L1",
            "quote": "",
        },
        {
            "text": "Contested reading with explicit risk flag.",
            "claim_type": "interpretation",
            "source_file": "sources/archive/chronicle.txt#L1",
            "quote": "The council suspended the levy after the drought.",
            "risks": ["ocr"],
        },
    ])
    checks = verification.verify(con, run, "Candidate draft.")
    assert checks["supported_claims"] == []
    report = adjudication.limited(checks, [{"message": "Review incomplete."}])
    assert "## 已有原件引文支撑的陈述" not in report
    assert "## 待核释义与推断（非逐字引文）" not in report


def test_excludes_withdrawn_changed_mismatched_and_partial_evidence_findings(trial):
    con, run, _, root = trial
    intact = root / "intact.txt"
    intact.write_text("The charter names three wardens.\n", encoding="utf-8")
    mutated = root / "mutated.txt"
    mutated.write_text("Original clause about grain tolls.\n", encoding="utf-8")
    declare(trial, [
        {
            "text": "Old withdrawn reading of the charter.",
            "claim_type": "fact",
            "source_file": "sources/archive/intact.txt#L1",
            "quote": "The charter names three wardens.",
        },
    ])
    old_id = ledger.findings(con, run["id"])[0]["id"]
    declare(trial, [
        {
            "text": "The charter names three wardens.",
            "claim_type": "fact",
            "source_file": "sources/archive/intact.txt#L1",
            "quote": "The charter names three wardens.",
            "supersedes": old_id,
            "correction_reason": "aligned text with exact wording",
        },
        {
            "text": "Reading resting on a later-changed file.",
            "claim_type": "fact",
            "source_file": "sources/archive/mutated.txt#L1",
            "quote": "Original clause about grain tolls.",
        },
        {
            "text": "Reading with a mismatched quotation.",
            "claim_type": "fact",
            "source_file": "sources/archive/intact.txt#L1",
            "quote": "The charter names five wardens.",
        },
    ])
    # Mutate the source after ingestion.
    mutated.write_text("Revised clause after editing.\n", encoding="utf-8")
    checks = verification.verify(con, run, "Candidate draft.")
    texts = [item["text"] for item in checks["supported_claims"]]
    assert texts == ["The charter names three wardens."]
    report = adjudication.limited(checks, [{"message": "Other error."}])
    assert "The charter names three wardens." in report
    assert "Old withdrawn reading" not in report
    assert "later-changed file" not in report
    assert "mismatched quotation" not in report


def test_excludes_unquoted_numbers_and_preserves_numerical_safety(trial):
    con, run, _, root = trial
    src = root / "memo.txt"
    src.write_text("The ministry reorganized regional tax bureaus in 1920.\n", encoding="utf-8")
    declare(trial, [
        {
            "text": "The ministry reorganized regional tax bureaus in 1920.",
            "claim_type": "fact",
            "source_file": "sources/archive/memo.txt#L1",
            "quote": "The ministry reorganized regional tax bureaus in 1920.",
        },
        {
            "text": "The ministry reorganized 42 regional tax bureaus in 1920.",
            "claim_type": "fact",
            "source_file": "sources/archive/memo.txt#L1",
            "quote": "The ministry reorganized regional tax bureaus in 1920.",
        },
        {
            "text": "Rates changed by 5% after reorganization.",
            "claim_type": "interpretation",
            "source_file": "sources/archive/memo.txt#L1",
            "quote": "The ministry reorganized regional tax bureaus in 1920.",
        },
        {
            "text": "Arithmetic claim stays in calculation pipeline.",
            "claim_type": "calculation",
            "source_file": "sources/archive/memo.txt#L1",
            "quote": "The ministry reorganized regional tax bureaus in 1920.",
            "calculation": {"op": "sum", "values": [10, 20], "expected": 30},
        },
    ])
    checks = verification.verify(con, run, "Candidate draft.")
    texts = [item["text"] for item in checks["supported_claims"]]
    assert texts == ["The ministry reorganized regional tax bureaus in 1920."]
    report = adjudication.limited(checks, [{"message": "Other error."}])
    assert "42 regional tax bureaus" not in report
    assert "Rates changed by 5%" not in report


def test_excludes_kana_folded_claims_and_preserves_kana_separation(trial, monkeypatch):
    con, run, _, _ = trial
    doc = _kana_doc(run["workspace"], monkeypatch, [
        "古都のヒラガナ研究は、史料となる。",
        "二頁目のひらがな研究は、別の記述。",
    ])
    declare(trial, [
        {
            "text": "Folded kana claim must not enter supported textual analysis.",
            "claim_type": "fact",
            "source_file": f"doc:{doc}#p1",
            "quote": "ひらがな研究",
        },
        {
            "text": "ひらがな研究は、別の記述",
            "claim_type": "fact",
            "source_file": f"doc:{doc}#p2",
            "quote": "ひらがな研究は、別の記述",
        },
    ])
    checks = verification.verify(con, run, "Candidate draft.")
    assert [item["text"] for item in checks["supported_claims"]] == [
        "ひらがな研究は、別の記述"
    ]
    report = adjudication.limited(checks, [{"message": "Review incomplete."}])
    assert "## 仅假名折叠命中" in report
    assert "Folded kana claim" not in report
    assert "ひらがな研究は、別の記述" in report


@pytest.mark.parametrize("error", [
    {"code": "source_changed", "scope": "integrity", "message": "Source changed."},
    {"code": "missing_answer", "scope": "answer", "message": "Missing answer."},
    {"code": "late_counterevidence_uncorrected", "scope": "answer", "message": "Late objection uncorrected."},
    {"code": "member_objection_unresolved", "scope": "answer", "message": "Member objection unresolved."},
    {"code": "demonstrated_error_declined", "scope": "answer", "message": "Demonstrated error declined."},
    {"code": "member_objection_check_missing", "scope": "answer", "message": "Follow-up card missing."},
])
def test_gates_suppress_recovered_textual_analysis(trial, error):
    con, run, _, root = trial
    src = root / "letter.txt"
    src.write_text("The envoy requested a delay in ratification.\n", encoding="utf-8")
    declare(trial, [
        {
            "text": "The envoy requested a delay in ratification.",
            "claim_type": "fact",
            "source_file": "sources/archive/letter.txt#L1",
            "quote": "The envoy requested a delay in ratification.",
        },
    ])
    checks = verification.verify(con, run, "Candidate draft.")
    assert len(checks["supported_claims"]) == 1
    report = adjudication.limited(checks, [error])
    assert "## 已有原件引文支撑的陈述" not in report
    assert "## 待核释义与推断（非逐字引文）" not in report
    if error.get("scope") == "integrity" or error["code"] == "missing_answer":
        assert "The envoy requested a delay in ratification." not in report


def test_limited_rechecks_finding_errors_and_mutated_sources_defensively(trial):
    con, run, _, root = trial
    src = root / "note.txt"
    src.write_text("The draft treaty omitted border clauses.\n", encoding="utf-8")
    declare(trial, [
        {
            "text": "The draft treaty omitted border clauses.",
            "claim_type": "fact",
            "source_file": "sources/archive/note.txt#L1",
            "quote": "The draft treaty omitted border clauses.",
        },
    ])
    checks = verification.verify(con, run, "Candidate draft.")
    fid = checks["supported_claims"][0]["finding_id"]
    # An error attached specifically to this finding blocks it in limited().
    report_err = adjudication.limited(checks, [{"code": "disputed", "severity": "error", "finding_id": fid, "message": "Disputed."}])
    assert "## 已有原件引文支撑的陈述" not in report_err
    # A source later marked changed in checks["sources"] blocks it in limited().
    mutated_checks = {
        **checks,
        "sources": [{**s, "status": "changed"} for s in checks["sources"]],
    }
    report_chg = adjudication.limited(mutated_checks, [{"message": "Other."}])
    assert "## 已有原件引文支撑的陈述" not in report_chg
    # A withdrawn text recorded in checks["corrections"] blocks it in limited().
    withdrawn_checks = {
        **checks,
        "corrections": [{"finding_id": "f_new", "supersedes": fid, "previous": "The draft treaty omitted border clauses."}],
    }
    report_w = adjudication.limited(withdrawn_checks, [{"message": "Other."}])
    assert "## 已有原件引文支撑的陈述" not in report_w


def test_limited_delivery_keeps_localized_reading_without_its_contradiction(trial, monkeypatch):
    from misaka.core.research import report

    con, run, _, root = trial
    quote = "旧约仍由地方行会保管。"
    (root / "charter.txt").write_text(quote, encoding="utf-8")
    declare(trial, [
        {"text": "旧约已交官府保管。", "claim_type": "fact",
         "source_file": "sources/archive/charter.txt#L1", "quote": quote},
        {"text": "行会仍保留档案管理职能。", "claim_type": "interpretation",
         "source_file": "sources/archive/charter.txt#L1", "quote": quote},
        {"text": "另有一部档案尚待核对。", "claim_type": "fact",
         "source_file": "sources/archive/charter.txt#L1", "quote": "此处引文无法定位。"},
    ])
    monkeypatch.setattr(report, "review_risks", lambda *_: [])
    monkeypatch.setattr(runs, "artifact_text", lambda _: "旧约已交官府保管。\n")
    result, _, info = report._publishable(con, run, {}, None, {}, None, {}, None)
    assert info["quality"] == "limited" and info["answer_status"] == "partial"
    assert info["repairs"] == 0 and info["restricted"]
    assert "行会仍保留档案管理职能" in result and quote in result
    assert "旧约已交官府保管" not in result and "此处引文无法定位" not in result
