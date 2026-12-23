"""Literal matches win over kana-folded ones, and a folded match is never passed off as verbatim.

Hiragana and katakana still name the same words, so a quotation in the other script is found --
but only after the page's own kana script has been checked, and a match that needed the fold is
labelled ``match: "folded"`` / ``kana_folded: true`` everywhere it is reported: the quote APIs,
``search_literal``, the evidence ledger, verification, the ``SOURCES.md`` bundle, the document
tools and the command line. Offsets, ``matched_text`` and ``claim_hash`` stay on raw text.
"""
from __future__ import annotations

import hashlib
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from misaka.cli import app
from misaka.core.documents import index as corpus
from misaka.core.documents.wiring import documents
from misaka.core.network.card_contract import Finding
from misaka.core.platform import cards, tasks
from misaka.core.research import (
    adjudication,
    bundle,
    ledger,
    planner,
    runs,
    verification,
)
from misaka.core.wiring import ToolCollector

QUOTE = "かな研究"
FOLDED = "ひらがな研究"


def _indexed(tmp_path, monkeypatch, pages, name="kana.pdf"):
    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True)
    (workspace / name).write_bytes(b"%PDF-1.4\n% stand-in\n")
    monkeypatch.setattr(corpus, "extract_pages", lambda p, meta=None: list(pages))
    monkeypatch.setattr(corpus, "_pdf_page_labels", lambda p: None)
    monkeypatch.setattr(corpus, "_has_text_layer", lambda pages: True)
    doc_id, _ = corpus.ingest(str(workspace / name), workspace=str(workspace), with_tree=False)
    return doc_id, str(workspace)


def _raw(doc_id, page, workspace):
    return corpus.read_page(doc_id, page, workspace=workspace)


# --------------------------------------------------------------------------------------
# verify_quote / locate_quote: same page, literal first


def test_verify_quote_prefers_the_literal_hit_on_a_page_with_both_scripts(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["カナ研究。かな研究。"])
    raw = _raw(doc_id, 1, workspace)
    for lookup in (corpus.verify_quote, corpus.locate_quote):
        found = lookup(doc_id, QUOTE, workspace=workspace)
        assert (found["page"], found["offset"]) == (1, 5)
        assert found["matched_text"] == "かな研究"
        assert raw[found["offset"]:found["offset"] + len("かな研究")] == "かな研究"
        assert found["match"] == "literal" and found["kana_folded"] is False
        assert found["claim_hash"] == hashlib.sha256(f"{doc_id}:1:5:{QUOTE}".encode()).hexdigest()


def test_a_folded_only_hit_is_labelled_and_keeps_raw_offsets_and_the_original_quote_hash(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["古都のヒラガナ研究は、史料となる。"])
    raw = _raw(doc_id, 1, workspace)
    offset = raw.index("ヒラガナ研究")
    for lookup in (corpus.verify_quote, corpus.locate_quote):
        found = lookup(doc_id, FOLDED, workspace=workspace)
        assert (found["page"], found["offset"]) == (1, offset)
        assert found["matched_text"] == "ヒラガナ研究"
        assert raw[found["offset"]:found["offset"] + len("ヒラガナ研究")] == "ヒラガナ研究"
        assert found["match"] == "folded" and found["kana_folded"] is True
        # The hash binds the caller's quote, never the folded or the page's own form.
        assert found["claim_hash"] == corpus.claim_hash(doc_id, 1, offset, FOLDED)
        assert found["claim_hash"] != corpus.claim_hash(doc_id, 1, offset, "ヒラガナ研究")
    # A query already written in the page's script is literal on the same page.
    literal = corpus.verify_quote(doc_id, "ヒラガナ研究", workspace=workspace)
    assert literal["match"] == "literal" and literal["kana_folded"] is False
    assert literal["claim_hash"] == corpus.claim_hash(doc_id, 1, offset, "ヒラガナ研究")


def test_a_katakana_query_into_a_hiragana_page_is_folded_not_literal(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["古都のかな研究は、史料となる。"])
    found = corpus.verify_quote(doc_id, "カナ研究", workspace=workspace)
    assert found["match"] == "folded" and found["kana_folded"] is True
    assert found["matched_text"] == "かな研究"


def test_historical_claim_hash_binds_raw_quote_and_offset(tmp_path, monkeypatch):
    """claim_hash stays sha256("doc:page:offset:quote") on the caller's raw quote and raw offset."""
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["古都のヒラガナ研究は、史料となる。"])
    found = corpus.verify_quote(doc_id, FOLDED, 1, workspace=workspace)
    assert found["claim_hash"] == hashlib.sha256(f"{doc_id}:1:{found['offset']}:{FOLDED}".encode()).hexdigest()
    assert len(found["claim_hash"]) == 64


@pytest.mark.parametrize("pages, expected", [
    (["カナ研究。かな研究"], (1, 5)),
    (["カナ研究", "かな研究"], (2, 0)),
    (["かな研究。カナ研究"], (1, 0)),
])
def test_manager_regression_cases_keep_literal_first(tmp_path, monkeypatch, pages, expected):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, [p + "。史料と出典の調査記録。" * 8 for p in pages])
    for lookup in (corpus.verify_quote, corpus.locate_quote):
        found = lookup(doc_id, QUOTE, workspace=workspace)
        assert (found["page"], found["offset"], found["match"]) == (*expected, "literal")


# --------------------------------------------------------------------------------------
# verify_quote / locate_quote: across pages, and cited pages


def test_without_a_page_the_second_pages_literal_hit_beats_the_first_pages_folded_hit(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["カナ研究の記述。", "かな研究の記述。"])
    found = corpus.verify_quote(doc_id, QUOTE, workspace=workspace)
    assert (found["page"], found["offset"], found["match"]) == (2, 0, "literal")
    assert found["matched_text"] == "かな研究"
    located = corpus.locate_quote(doc_id, QUOTE, workspace=workspace)
    assert (located["status"], located["page"], located["offset"], located["match"]) == (
        "on_page", 2, 0, "literal")


def test_without_a_page_a_literal_hit_on_a_later_part_wins_over_an_earlier_folded_one(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["カナ研究は別の表記。", "余白。", "ここにかな研究がある。"])
    found = corpus.verify_quote(doc_id, QUOTE, workspace=workspace)
    assert (found["page"], found["offset"], found["match"]) == (3, 3, "literal")


def test_a_cited_page_with_only_a_folded_hit_stays_on_that_page_and_does_not_jump(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["カナ研究の記述。", "かな研究の記述。"])
    found = corpus.locate_quote(doc_id, QUOTE, 1, workspace=workspace)
    assert (found["status"], found["page"], found["offset"], found["match"]) == ("on_page", 1, 0, "folded")
    assert found["matched_text"] == "カナ研究"
    assert found["kana_folded"] is True
    # Cited page 2 is the literal one.
    literal = corpus.locate_quote(doc_id, QUOTE, 2, workspace=workspace)
    assert (literal["status"], literal["page"], literal["offset"], literal["match"]) == ("on_page", 2, 0, "literal")


def test_elsewhere_carries_the_match_kind_when_only_folding_finds_the_quote(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["カナ研究の記述。", "終わりの頁。"])
    found = corpus.locate_quote(doc_id, QUOTE, 2, workspace=workspace)
    assert (found["status"], found["page"], found["cited_page"]) == ("elsewhere", 1, 2)
    assert found["match"] == "folded" and found["kana_folded"] is True
    assert found["matched_text"] == "カナ研究"


def test_a_cited_page_with_no_hit_anywhere_is_not_found(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["カナ研究の記述。", "終わりの頁。"])
    found = corpus.locate_quote(doc_id, "存在しない語", 2, workspace=workspace)
    assert found == {"status": "not_found", "cited_page": 2}


# --------------------------------------------------------------------------------------
# _across_page_break: literal continuation first


def test_a_folded_continuation_across_a_page_break_is_labelled(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["第一篇はヒラ", "ガナの記述から始まる。終わり。"])
    found = corpus.locate_quote(doc_id, "ひらがなの記述", 1, workspace=workspace)
    assert (found["status"], found["page"], found["continues_on"]) == ("on_page", 1, 2)
    assert found["match"] == "folded" and found["kana_folded"] is True
    raw = _raw(doc_id, 1, workspace)
    assert found["offset"] == raw.index("ヒラ")
    assert found["matched_text"] == "ヒラ\nガナの記述"


def test_a_listed_verbatim_continuation_is_literal(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["第一篇はひら", "がなの記述から始まる。終わり。"])
    found = corpus.locate_quote(doc_id, "ひらがなの記述", 1, workspace=workspace)
    assert (found["status"], found["page"], found["continues_on"]) == ("on_page", 1, 2)
    assert found["match"] == "literal" and found["kana_folded"] is False
    assert found["matched_text"] == "ひら\nがなの記述"
    assert found["offset"] == _raw(doc_id, 1, workspace).index("ひら")


def test_a_folded_continuation_yields_to_a_verbatim_hit_elsewhere(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, [
        "第一篇はヒラ",
        "ガナの記述から始まる。この頁には十分な長さの本文があり、以後の記述も続く。",
        "別頁にひらがなの記述がある。",
    ])
    found = corpus.locate_quote(doc_id, "ひらがなの記述", 1, workspace=workspace)
    assert (found["status"], found["page"], found["match"]) == ("elsewhere", 3, "literal")
    assert found["offset"] == _raw(doc_id, 3, workspace).index("ひらがなの記述")
    assert "continues_on" not in found


# --------------------------------------------------------------------------------------
# search_literal


def test_search_literal_prefers_the_literal_hit_within_a_page_and_cuts_from_raw(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["カナ研究。かな研究。"])
    hits = corpus.search_literal(QUOTE, doc_id=doc_id, workspace=workspace)
    assert len(hits) == 1
    assert (hits[0]["page"], hits[0]["match"], hits[0]["kana_folded"]) == (1, "literal", False)
    assert "<<かな研究>>" in hits[0]["s"] and "<<カナ研究>>" not in hits[0]["s"]
    # The raw page carries both; the snippet shows the literal one chosen.
    assert hits[0]["s"].count("かな研究") == 1


def test_search_literal_marks_folded_pages_and_cuts_the_pages_own_kana(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["カナ研究の記述。", "かな研究の記述。"])
    hits = corpus.search_literal(QUOTE, doc_id=doc_id, workspace=workspace)
    assert [(h["page"], h["match"], h["kana_folded"]) for h in hits] == [
        (1, "folded", True), (2, "literal", False)]
    assert "<<カナ研究>>" in hits[0]["s"] and "<<かな研究>>" in hits[1]["s"]


def test_search_literal_on_one_page_with_both_scripts_reports_only_the_literal_match(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["カナ研究とかな研究が同じ頁にある。"])
    hits = corpus.search_literal(QUOTE, doc_id=doc_id, workspace=workspace)
    assert len(hits) == 1
    assert hits[0]["match"] == "literal"
    assert hits[0]["s"] == "カナ研究と<<かな研究>>が同じ頁にある。"


# --------------------------------------------------------------------------------------
# Normalisation artefacts and marks do not regress


def test_break_hyphen_and_soft_hyphen_stay_extraction_artefacts(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["第一篇はヒラ-\nガナ研究の記述。", "注意­書きの頁。"])
    broken = corpus.verify_quote(doc_id, FOLDED, 1, workspace=workspace)
    assert broken is not None and broken["match"] == "folded"
    raw = _raw(doc_id, 1, workspace)
    assert raw[broken["offset"]:broken["offset"] + len("ヒラ-\nガナ研究")] == "ヒラ-\nガナ研究"
    assert broken["matched_text"] == "ヒラ-\nガナ研究"
    soft = corpus.verify_quote(doc_id, "注意書き", 2, workspace=workspace)
    assert soft is not None and soft["match"] == "literal"
    assert soft["matched_text"] == "注意­書き"
    assert corpus.normalize_for_quote_match("exam-\nple") == "example"
    assert corpus.normalize_for_quote_match("exam-\nple", keep_break_hyphens=True) == "exam-ple"


def test_shared_marks_and_unpaired_katakana_keep_their_rules(tmp_path, monkeypatch):
    pages = ["コーヒーと・くぎりの表記。", "ヷ行の記述がある。"]
    doc_id, workspace = _indexed(tmp_path, monkeypatch, pages)
    coffee = corpus.verify_quote(doc_id, "こーひー", 1, workspace=workspace)
    assert coffee["match"] == "folded" and coffee["matched_text"] == "コーヒー"
    dot = corpus.verify_quote(doc_id, "こーひーと・くぎり", 1, workspace=workspace)
    assert dot["match"] == "folded" and dot["matched_text"] == "コーヒーと・くぎり"
    # ヷ has no single hiragana code point: it must be reproduced as written.
    assert corpus.verify_quote(doc_id, "わ行", 2, workspace=workspace) is None
    assert corpus.verify_quote(doc_id, "ヷ行", 2, workspace=workspace)["match"] == "literal"
    assert corpus.normalize_for_quote_match("①") == "①"
    assert corpus._locate(pages[0], corpus.normalize_for_quote_match("こーひーと・くぎり")) == (0, len("コーヒーと・くぎり"))


def test_locate_direct_contract_returns_raw_span_tuple(tmp_path):
    text = "前文 ヒ ラ①ガナ と ｶﾀｶﾅ 後文"
    needle = corpus.normalize_for_quote_match("ひら①がな")
    span = corpus._locate(text, needle)
    assert isinstance(span, tuple) and len(span) == 2
    start, end = span
    assert text[start:end] == "ヒ ラ①ガナ"
    assert span == corpus._locate_match(text, needle)[:2]
    assert corpus._locate_match(text, needle)[2] == "folded"


# --------------------------------------------------------------------------------------
# Evidence ledger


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


def _kana_doc(project, monkeypatch, pages):
    monkeypatch.setattr(corpus, "extract_pages", lambda p, meta=None: list(pages))
    monkeypatch.setattr(corpus, "_pdf_page_labels", lambda p: None)
    monkeypatch.setattr(corpus, "_has_text_layer", lambda pages: True)
    path = Path(project) / "sources" / "册" / "kana.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4\n% stand-in\n")
    doc_id, _ = corpus.ingest(str(path), workspace=str(project), with_tree=False)
    return doc_id


def test_ledger_locate_keeps_verbatim_text_and_marks_kana_folded_matches(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["カナ研究の記述。", "終わりの頁。"])
    literal_doc, literal_ws = _indexed(tmp_path / "lit", monkeypatch, ["かな研究の記述。"])
    right = {"source_file": f"doc:{doc_id}#p1", "quote": "カナ研究"}
    assert ledger.locate(right, workspace) == "located on p1"
    folded = {"source_file": f"doc:{doc_id}#p1", "quote": QUOTE}
    text = ledger.locate(folded, workspace)
    assert text.startswith("located on p1 [kana-folded match")
    assert "not verbatim" in text and "カナ研究" in text
    away = ledger.locate({"source_file": f"doc:{doc_id}#p2", "quote": QUOTE}, workspace)
    assert away.startswith("NOT on the cited p2: the quotation is on p1")
    assert "[kana-folded match" in away and "カナ研究" in away
    assert ledger.locate({"source_file": f"doc:{doc_id}#p2", "quote": "無い語"}, workspace).startswith("NOT FOUND")
    literal = {"source_file": f"doc:{literal_doc}#p1", "quote": QUOTE}
    assert ledger.locate(literal, literal_ws) == "located on p1"
    # planner._located carries the same annotated line.
    run = {"workspace": workspace}
    assert planner._located(folded, run)["located"] == text


# --------------------------------------------------------------------------------------
# verification: _text_location, doc: locator, located_quotes / folded_quotes / limited


def test_text_location_distinguishes_literal_from_kana_folded(tmp_path):
    literal = tmp_path / "literal.txt"
    literal.write_text("古都のひらがな研究は、史料となる。\n", encoding="utf-8")
    folded = tmp_path / "folded.txt"
    folded.write_text("古都のヒラガナ研究は、史料となる。\n", encoding="utf-8")
    mixed = tmp_path / "mixed.txt"
    mixed.write_text("カナ研究\nかな研究\n", encoding="utf-8")
    assert verification._text_location(literal, "literal.txt", FOLDED) == "located"
    assert verification._text_location(folded, "folded.txt", FOLDED) == "located_kana_folded"
    # A folded page falls back to folding; citing the literal line is literal.
    assert verification._text_location(mixed, "mixed.txt", QUOTE) == "located"
    assert verification._text_location(mixed, "mixed.txt#L2", QUOTE) == "located"
    assert verification._text_location(mixed, "mixed.txt#L1", QUOTE) == "located_kana_folded"
    folded_only = tmp_path / "folded_only.txt"
    folded_only.write_text("カナ研究\n", encoding="utf-8")
    assert verification._text_location(folded_only, "folded_only.txt", QUOTE) == "located_kana_folded"
    # Existing states and meanings are unchanged.
    assert verification._text_location(mixed, "mixed.txt", "not there") == "quote_mismatch"
    assert verification._text_location(mixed, "mixed.txt#L2", "") == "lines_exist"
    assert verification._text_location(mixed, "mixed.txt#L9", "x") == "invalid_lines"


def test_verification_marks_folded_doc_sources_as_warnings_not_errors(trial, monkeypatch):
    con, run = trial[0], trial[1]
    workspace = run["workspace"]
    doc = _kana_doc(workspace, monkeypatch, [
        "古都のヒラガナ研究は、史料となる。",
        "二頁目のひらがな研究は、別の記述。",
        "終わりの頁。",
    ])
    declare(trial, [
        {"text": "folded only", "source_file": f"doc:{doc}#p1", "quote": FOLDED},
        {"text": "verbatim on p2", "source_file": f"doc:{doc}#p2", "quote": "ひらがな研究は、別の記述"},
    ])
    result = verification.verify(con, run, "Two statements.")
    by_locator = {s["locator"]: s for s in result["sources"]}
    folded = by_locator[f"doc:{doc}#p1"]
    literal = by_locator[f"doc:{doc}#p2"]
    assert folded["status"] == "located" and folded["check"] == "located_kana_folded"
    assert folded["match"] == "folded" and folded["kana_folded"] is True
    assert folded["location"]["match"] == "folded"
    assert folded["location"]["matched_text"] == "ヒラガナ研究"
    assert folded["location"]["offset"] == 3
    assert literal["status"] == "located" and literal["check"] == "located"
    assert literal["match"] == "literal" and literal["kana_folded"] is False
    # A folded match is a warning with a risk, never needs_revision.
    assert result["quality"] == "limited" and "kana_folded" in result["risks"]
    issues = [i for i in result["issues"] if i["code"] == "quote_kana_folded"]
    assert len(issues) == 1 and issues[0]["severity"] == "warning"
    assert "ヒラガナ研究" in issues[0]["message"]
    assert not any(i["severity"] == "error" for i in result["issues"])
    # Only the verbatim quotation is a located_quotes original excerpt.
    assert [q["quote"] for q in result["located_quotes"]] == ["ひらがな研究は、別の記述"]
    assert result["located_quotes"][0]["match"] == "literal"
    assert [q["quote"] for q in result["folded_quotes"]] == [FOLDED]
    assert result["folded_quotes"][0]["matched_text"] == "ヒラガナ研究"
    assert result["folded_quotes"][0]["kana_folded"] is True
    assert result["counts"]["folded"] == 1
    # _original excludes folded matches from verbatim reproduction; _basis still locates them.
    detail = verification.finding_detail(con, run, ledger.findings(con, run["id"])[0]["id"])
    ref = detail["claims"][0]
    assert ref["check"] == "located_kana_folded" and ref["evidence_sha"]
    assert not verification._original(ref)
    assert detail["verification_status"] == "located"


def test_plain_file_folded_quote_is_located_kana_folded_without_needs_revision(trial):
    con, run, _, root = trial
    (root / "source.txt").write_text("古都のヒラガナ研究は、史料となる。\n", encoding="utf-8")
    declare(trial, [{"text": "folded plain", "source_file": "sources/册/source.txt", "quote": FOLDED}])
    result = verification.verify(con, run, "A statement.")
    ref = result["sources"][0]
    assert ref["status"] == "located" and ref["check"] == "located_kana_folded"
    assert ref["match"] == "folded" and ref["kana_folded"] is True
    assert result["quality"] == "limited" and "kana_folded" in result["risks"]
    assert result["located_quotes"] == []
    assert result["folded_quotes"][0]["quote"] == FOLDED
    fid = ledger.findings(con, run["id"])[0]["id"]
    assert verification.finding_detail(con, run, fid)["verification_status"] == "located"
    assert "quote_kana_folded" in {i["code"] for i in result["issues"]}


def test_limited_report_lists_folded_matches_apart_from_verbatim_excerpts(trial, monkeypatch):
    con, run = trial[0], trial[1]
    workspace = run["workspace"]
    doc = _kana_doc(workspace, monkeypatch, [
        "古都のヒラガナ研究は、史料となる。",
        "二頁目のひらがな研究は、別の記述。",
    ])
    declare(trial, [
        {"text": "folded only", "source_file": f"doc:{doc}#p1", "quote": FOLDED},
        {"text": "verbatim on p2", "source_file": f"doc:{doc}#p2", "quote": "ひらがな研究は、別の記述"},
    ])
    check = verification.verify(con, run, "Two statements.")
    report = adjudication.limited(check, [{"message": "Review incomplete."}])
    verbatim, _, folded = report.partition("## 仅假名折叠命中")
    assert "## 可直接查到的原文" in verbatim
    assert f"`doc:{doc}#p2`" in verbatim and "> ひらがな研究は、別の記述" in verbatim
    assert f"`doc:{doc}#p1`" not in verbatim
    assert folded and f"`doc:{doc}#p1`" in folded
    assert "页面原文：ヒラガナ研究" in folded and "查询：" + FOLDED in folded


def test_limited_report_has_no_folded_section_for_verbatim_excerpts_only(trial):
    con, run, _, root = trial
    (root / "plain.txt").write_text("古都のひらがな研究は、史料となる。\n", encoding="utf-8")
    declare(trial, [{"text": "plain literal", "source_file": "sources/册/plain.txt", "quote": FOLDED}])
    clean = verification.verify(con, run, "A statement.")
    assert clean["folded_quotes"] == []
    report = adjudication.limited(clean, [{"message": "Other."}])
    assert "## 可直接查到的原文" in report and "> ひらがな研究" in report
    assert "## 仅假名折叠命中" not in report


# --------------------------------------------------------------------------------------
# bundle SOURCES.md


def test_bundle_marks_kana_folded_matches_and_keeps_the_unlocated_heading(trial, monkeypatch):
    con, run, task, _ = trial
    workspace = run["workspace"]
    doc = _kana_doc(workspace, monkeypatch, ["カナ研究の記述。", "終わりの頁。"])
    declare(trial, [
        {"text": "same page folded", "source_file": f"doc:{doc}#p1", "quote": QUOTE},
        {"text": "cited another page", "source_file": f"doc:{doc}#p2", "quote": QUOTE},
    ])
    output_dir = Path(workspace) / "cards" / task["id"]
    output_dir.mkdir(parents=True)
    con.execute("UPDATE tasks SET output_dir=?, status='done' WHERE id=?", (str(output_dir), task["id"]))
    con.commit()
    runs.write_text(con, run["id"], "task_output", "Card", str(output_dir / "result.md"),
                    "Final text.\n", task_id=task["id"])
    manifest = bundle.card_bundle(con, run, tasks.get(con, task["id"]))
    text = Path(manifest).read_text(encoding="utf-8")
    assert "## Quotations not where they are cited" in text
    assert "## Kana-folded matches (not verbatim quotations)" in text
    unlocated = text.split("## Quotations not where they are cited", 1)[1].split("## Kana-folded", 1)[0]
    assert f"`doc:{doc}#p2`" in unlocated and "NOT on the cited p2" in unlocated
    assert "[kana-folded match" in unlocated and "カナ研究" in unlocated
    folded = text.split("## Kana-folded matches", 1)[1]
    assert f"`doc:{doc}#p1`" in folded and "[kana-folded match" in folded
    assert "カナ研究" in folded and "not verbatim" in folded


# --------------------------------------------------------------------------------------
# doc_find / doc_verify tools and CLI


async def _call(workspace, name, **params):
    collector = ToolCollector()
    documents.register(collector)
    tool = next(t for t in collector.tools if t.name == name)
    ctx = NS(cwd=workspace, model=None, modelRegistry=None, signal=None)
    result = await tool.execute("call", params, None, None, ctx)
    return result["content"][0]["text"]


async def test_doc_verify_tool_labels_a_folded_match_and_keeps_literal_format(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["古都のヒラガナ研究は、史料となる。"])
    text = await _call(workspace, "doc_verify", doc_id=doc_id, quote=FOLDED, page=1)
    assert "kana-folded match" in text and "not verbatim" in text
    assert "ヒラガナ研究" in text and "END-UNTRUSTED-DATA" in text
    assert "claim_hash " in text and f"Cite as: [{doc_id} p1]" in text
    assert "✅ Page 1" not in text
    # A literal quote in the same document keeps the existing success format.
    literal = await _call(workspace, "doc_verify", doc_id=doc_id, quote="ヒラガナ研究", page=1)
    assert literal.startswith("✅ Page 1, character 3")
    assert "kana-folded" not in literal
    assert "⚠ Page 1" in text and "Quote the page's wording verbatim" in text


async def test_doc_verify_tool_elsewhere_and_literal_outputs_do_not_regress(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, [
        "The opening page says nothing in particular about the campaign at all.",
        "The bridge at the Berezina was built by the pontonniers of General Eblé.",
        "A third page closes the chapter with the retreat towards Vilna in December.",
    ])
    quote = "built by the pontonniers of General Eblé"
    wrong = await _call(workspace, "doc_verify", doc_id=doc_id, quote=quote, page=3)
    assert "Not on page 3: the quotation is on page 2" in wrong
    assert f"Cite as: [{doc_id} p2]" in wrong
    right = await _call(workspace, "doc_verify", doc_id=doc_id, quote=quote, page=2)
    assert right.startswith("✅ Page 2")


async def test_doc_verify_tool_marks_elsewhere_folded_hit(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["古都のヒラガナ研究は、史料となる。", "終わりの頁。"])
    text = await _call(workspace, "doc_verify", doc_id=doc_id, quote=FOLDED, page=2)
    assert "kana-folded match" in text and "Not on page 2" in text
    assert "ヒラガナ研究" in text and "claim_hash " in text


async def test_doc_find_tool_marks_folded_pages_and_keeps_literal_lines(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["カナ研究の記述。", "かな研究の記述。"])
    text = await _call(workspace, "doc_find", query=QUOTE, doc_id=doc_id)
    lines = [line for line in text.splitlines() if line.startswith(f"{doc_id} p")]
    folded = next(line for line in lines if "p1 " in line)
    literal = next(line for line in lines if "p2 " in line)
    assert "[kana-folded match, not verbatim]" in folded and "<<カナ研究>>" in folded
    assert "kana-folded" not in literal and "<<かな研究>>" in literal


def _cli_doc(tmp_path, monkeypatch, capsys, *argv):
    monkeypatch.chdir(tmp_path)
    app._cmd_doc(app._parser().parse_args(["doc", *argv]))
    return capsys.readouterr().out


def test_cli_verify_and_find_mark_folded_matches(tmp_path, monkeypatch, capsys):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["古都のヒラガナ研究は、史料となる。"])
    monkeypatch.chdir(workspace)
    out = _cli_doc(workspace, monkeypatch, capsys, "verify", FOLDED, "--doc", doc_id)
    assert "kana-folded match" in out and "ヒラガナ研究" in out and "offset 3" in out
    assert "claim_hash " in out and "✅" not in out
    literal = _cli_doc(workspace, monkeypatch, capsys, "verify", "ヒラガナ研究", "--doc", doc_id)
    assert "✅ p1 offset 3" in literal and "claim_hash " in literal
    found = _cli_doc(workspace, monkeypatch, capsys, "find", FOLDED, "--doc", doc_id)
    assert "[kana-folded match, not verbatim]" in found and "p1" in found


def test_cli_verify_elsewhere_folded_hit(tmp_path, monkeypatch, capsys):
    doc_id, workspace = _indexed(tmp_path, monkeypatch, ["古都のヒラガナ研究は、史料となる。", "終わりの頁。"])
    out = _cli_doc(workspace, monkeypatch, capsys, "verify", FOLDED, "--doc", doc_id, "--page", "2")
    assert "Not on page 2" in out and "kana-folded match" in out and "ヒラガナ研究" in out


def test_finding_contract_keeps_document_fields():
    """The history is not migrated: a doc finding still carries only its raw quote and page."""
    finding = Finding(text="q", doc_id="0" * 12, page=1, quote=QUOTE)
    assert finding.quote == QUOTE and finding.doc_id == "0" * 12 and finding.page == 1
