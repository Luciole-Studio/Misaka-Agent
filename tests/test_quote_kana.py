"""Hiragana and katakana name the same words, so a quotation may be matched in either script.

The fold is one character for one character and runs after NFKC: offsets still point at the raw
page, stored quotations and claim hashes stay as written, and nothing fuzzes or stems."""
from __future__ import annotations

import pytest

from misaka.core.documents import index as corpus

PAGES = [
    "古都のヒラガナ研究は、ｶﾀｶﾅ表記と併記される。",
    "二頁目のコーヒーと・区切り、そしてヷ行の記述がある。",
]
QUOTE = "ひらがな研究"


def _indexed(tmp_path, monkeypatch, pages=PAGES):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "kana.pdf").write_bytes(b"%PDF-1.4\n% stand-in\n")
    monkeypatch.setattr(corpus, "extract_pages", lambda p, meta=None: list(pages))
    monkeypatch.setattr(corpus, "_pdf_page_labels", lambda p: None)
    doc_id, _ = corpus.ingest(str(workspace / "kana.pdf"), workspace=str(workspace), with_tree=False)
    return doc_id, str(workspace)


@pytest.mark.parametrize(
    "a,b",
    [
        ("ひらがな", "ヒラガナ"),
        ("ひらがな", "ﾋﾗｶﾞﾅ"),
        ("がっこう", "ガッコウ"),
        ("がっこう", "ｶﾞｯｺｳ"),
        ("ゔぁいおりん", "ヴァイオリン"),
        ("ゐゑ", "ヰヱ"),
        ("ゕゖ", "ヵヶ"),
        ("ゝゞ", "ヽヾ"),
        ("わをん", "ワヲン"),
    ],
)
def test_hiragana_and_katakana_fold_to_one_form(a, b):
    assert corpus.normalize_for_quote_match(a) == corpus.normalize_for_quote_match(b)


def test_folding_is_one_character_for_one_character():
    for code in range(0x30A1, 0x30F7):
        ch = chr(code)
        folded = corpus.normalize_for_quote_match(ch)
        assert len(folded) == 1
        assert 0x3041 <= ord(folded) <= 0x3096
        assert corpus.normalize_for_quote_match(folded) == folded
    assert corpus._fold_kana("ヒラガナ") == "ひらがな"
    assert corpus._fold_kana("ガギグゲゴ") == "がぎぐげご"
    # NFKC first: half-width voiced forms compose to one katakana, then fold to one hiragana.
    assert corpus._fold_kana(corpus._nfkc_keep_notation("ｶﾞ")) == "が"


@pytest.mark.parametrize("mark", ["・", "ー"])
def test_marks_shared_by_both_scripts_stay_as_written(mark):
    assert corpus.normalize_for_quote_match(mark) == mark
    assert corpus.normalize_for_quote_match(f"コーヒー{mark}のむ") == corpus.normalize_for_quote_match(
        f"こーひー{mark}のむ"
    )


def test_unpaired_katakana_letters_stay_as_written():
    """ヷ-ヺ have no single hiragana code point; expanding them would break the one-for-one
    offset guarantee, so they must be reproduced as printed."""
    for ch in "ヷヸヹヺ":
        assert corpus.normalize_for_quote_match(ch) == ch
    assert corpus.normalize_for_quote_match("ヷ") != corpus.normalize_for_quote_match("わ")
    assert corpus.normalize_for_quote_match("ヷ") != corpus.normalize_for_quote_match("わ゙")


def test_notation_and_whitespace_rules_keep_their_order():
    assert corpus.normalize_for_quote_match("①") == "①"
    assert corpus.normalize_for_quote_match("¹") == "¹"
    assert corpus.normalize_for_quote_match("ヒ ラ\n①ガナ") == "ひら①がな"
    assert corpus.normalize_for_quote_match("Ａ３とﬁ") == "A3とfi"
    assert corpus.normalize_for_quote_match("ｶﾞｯｺｳ ①") == "がっこう①"


def test_folded_spans_agree_with_normalize_and_keep_raw_offsets():
    text = "前文 ヒ ラ①ガナ と ｶﾀｶﾅ ー ・ ヷ 後文"
    folded, spans = corpus._folded_spans(text)
    assert folded == corpus.normalize_for_quote_match(text)
    assert len(folded) == len(spans)
    needle = corpus.normalize_for_quote_match("ひら①がな")
    pos = folded.find(needle)
    assert pos >= 0
    start, end = spans[pos][0], spans[pos + len(needle) - 1][1]
    assert text[start:end] == "ヒ ラ①ガナ"
    assert corpus._locate(text, needle) == (start, end)
    # Every span slice is a slice of the raw text, in increasing order.
    assert all(text[a:b] for a, b in spans)
    assert all(a <= spans[i + 1][0] for i, (a, _) in enumerate(spans[:-1]))


@pytest.mark.parametrize("text", ["ヒラ-\\nガナ", "exam-\\nple ﾋﾗｶﾞﾅ", "a­b カタカナ", "①ﾜﾞ・ー"])
def test_folded_spans_agree_on_every_reading(text):
    for keep in (False, True):
        folded, spans = corpus._folded_spans(text.replace("\\n", "\n"), keep_break_hyphens=keep)
        assert folded == corpus.normalize_for_quote_match(text.replace("\\n", "\n"), keep_break_hyphens=keep)
        assert len(folded) == len(spans)


def test_break_hyphen_and_soft_hyphen_readings_do_not_regress():
    assert corpus.normalize_for_quote_match("exam-\nple") == "example"
    assert corpus.normalize_for_quote_match("exam-\nple", keep_break_hyphens=True) == "exam-ple"
    assert corpus.normalize_for_quote_match("hi­ra") == "hira"
    assert corpus.normalize_for_quote_match("ヒラ-\nガナ") == "ひらがな"
    assert corpus.normalize_for_quote_match("ヒラ-\nガナ", keep_break_hyphens=True) == "ひら-がな"


def test_verify_quote_finds_the_other_script_at_the_raw_offset_and_hashes_the_raw_quote(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch)
    found = corpus.verify_quote(doc_id, QUOTE, 1, workspace=workspace)
    assert found is not None
    assert found["page"] == 1
    assert found["offset"] == PAGES[0].index("ヒラガナ")
    assert PAGES[0][found["offset"]:found["offset"] + len("ヒラガナ")] == "ヒラガナ"
    assert found["claim_hash"] == corpus.claim_hash(doc_id, 1, found["offset"], QUOTE)
    assert found["claim_hash"] != corpus.claim_hash(doc_id, 1, found["offset"], "ヒラガナ")
    # The hash is computed on the raw quote; normalization never touches it.
    assert corpus.claim_hash(doc_id, 1, 0, "ヒラガナ") == corpus.claim_hash(doc_id, 1, 0, "ヒラガナ")
    assert corpus.claim_hash(doc_id, 1, 0, "ヒラガナ") != corpus.claim_hash(doc_id, 1, 0, "ひらがな")
    # Half-width and full-width katakana quotes locate the same raw span.
    for quote in ("ヒラガナ研究", "ﾋﾗｶﾞﾅ研究", "ひらがな研究"):
        hit = corpus.verify_quote(doc_id, quote, 1, workspace=workspace)
        assert hit and hit["offset"] == found["offset"] and hit["page"] == 1


def test_search_literal_finds_other_script_and_cuts_the_snippet_from_raw_text(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch)
    hits = corpus.search_literal(QUOTE, doc_id=doc_id, workspace=workspace)
    assert [(h["page"]) for h in hits] == [1]
    assert "<<ヒラガナ研究>>" in hits[0]["s"]
    assert "古都の" in hits[0]["s"] and "は、" in hits[0]["s"]
    # Searching in full-width katakana matches the half-width passage; the snippet is cut from
    # the raw page, so it still shows the half-width form the page carries.
    raw_hits = corpus.search_literal("カタカナ表記", doc_id=doc_id, workspace=workspace)
    assert len(raw_hits) == 1 and "<<ｶﾀｶﾅ表記>>" in raw_hits[0]["s"]
    # The shared marks match across scripts and keep their raw form in the snippet.
    coffee = corpus.search_literal("こーひー", doc_id=doc_id, workspace=workspace)
    assert len(coffee) == 1 and "<<コーヒー>>" in coffee[0]["s"]


def test_locate_quote_agrees_on_page_and_across_a_page_break(tmp_path, monkeypatch):
    doc_id, workspace = _indexed(tmp_path, monkeypatch)
    located = corpus.locate_quote(doc_id, QUOTE, 1, workspace=workspace)
    assert located["status"] == "on_page" and located["page"] == 1
    assert located["offset"] == PAGES[0].index("ヒラガナ")
    assert corpus.locate_quote(doc_id, QUOTE, 2, workspace=workspace)["status"] == "elsewhere"
    assert corpus.locate_quote(doc_id, "ヵ", 2, workspace=workspace)["status"] == "not_found"

    split = tmp_path / "split-ws"
    split.mkdir()
    (split / "split.pdf").write_bytes(b"%PDF-1.4\n% stand-in\n")
    pages = [
        "第一篇はヒラ",
        "ガナの記述から始まる。この頁には十分な長さの本文があり、以後の記述も続く。",
        "終わり。",
    ]
    monkeypatch.setattr(corpus, "extract_pages", lambda p, meta=None: list(pages))
    split_doc, _ = corpus.ingest(str(split / "split.pdf"), workspace=str(split), with_tree=False)
    cross = corpus.locate_quote(split_doc, "ひらがなの記述", 1, workspace=str(split))
    assert cross["status"] == "on_page" and cross["page"] == 1 and cross["continues_on"] == 2
    assert cross["offset"] == pages[0].index("ヒラ")
    assert cross["claim_hash"] == corpus.claim_hash(split_doc, 1, cross["offset"], "ひらがなの記述")
