"""Offline regression tests for desk.reading_input request reuse and isolation."""
from __future__ import annotations

import pytest

from misaka.core.research import desk


def _run(
    *,
    question: str = "名册是否涵盖全部流民？",
    topic: str = "地方赈粮登记范围",
    multi: bool = False,
    chosen: list[dict] | None = None,
    reading_selections: list[dict] | None = None,
    output_language: str | None = None,
    page_budget: int | None = None,
    mode: str = "standard",
) -> dict:
    materials = [
        {"sourceId": "book-a", "sourceVersion": "v1", "ranges": [{"first": 1, "last": 2}]},
    ]
    if multi:
        materials.append({"sourceId": "book-b", "sourceVersion": "v1", "ranges": [{"first": 1, "last": 1}]})
    run = {
        "sourceId": "book-a",
        "sourceVersion": "v1",
        "materials": materials,
        "question": question,
        "topic": topic,
        "mode": mode,
        "chosen": list(chosen or []),
        "stages": [],
        "_pageCoverage": [],
    }
    if reading_selections is not None:
        run["readingSelections"] = reading_selections
    if output_language is not None:
        run["outputLanguage"] = output_language
    if page_budget is not None:
        run["_pageBudget"] = page_budget
    return run


@pytest.mark.parametrize("mode,multi,lang", [
    ("standard", False, None),
    ("deep", False, "en"),
    ("deep", True, "ja"),
])
def test_final_stage_includes_question_and_prior_draft_once(mode, multi, lang):
    draft_marker = "CANDIDATE_DRAFT_UNIQUE_MARKER_7391"
    question = (
        "请核对赈粮名册的统计口径。\n"
        "候选稿\n"
        f"{draft_marker}：名册载一百户 [1:1]，另有反证见附注 [1:2]。"
    )
    run = _run(
        question=question,
        multi=multi,
        mode=mode,
        output_language=lang,
        chosen=[{"sourceNumber": 1, "page": 1, "part": "question", "value": "是否漏记流民？"}],
    )
    pages = (
        {"1:1": "在册一百户。", "1:2": "附注：外来流民不入册。", "2:1": "异本载一百户。"}
        if multi
        else {1: "在册一百户。", 2: "附注：外来流民不入册。"}
    )
    prompt, used = desk.reading_input(run, {"kind": "final", "by": "总管"}, pages, [])

    assert prompt.count(question) == 1
    assert prompt.count(draft_marker) == 1
    assert prompt.index("附注：外来流民不入册。") < prompt.index(draft_marker)
    assert used == list(pages.keys())
    assert "以上为材料" in prompt
    assert "先指出最可能改变结论的限定、附注或反例" in prompt
    assert "资料未记载的事实请写未知。" in prompt
    assert "MISAKA_DECISIONS" in prompt
    if lang is None:
        assert "提交可编辑的中文正文。" in prompt
    elif lang == "en":
        assert "提交可编辑的正文。" in prompt and "English" in prompt
    else:
        assert "提交可编辑的正文。" in prompt and "日本語" in prompt


def test_source_coverage_preserves_short_counterevidence_and_records_ranges():
    long_page = "甲" * 120 + "中段" * 40 + "乙" * 120
    counter = "反证：外来流民未入名册。"
    run = _run(multi=True, page_budget=180)
    pages = {"1:1": long_page, "1:2": "   ", "2:1": counter}

    prompt, used = desk.reading_input(run, {"kind": "final", "by": "总管"}, pages, [])

    assert used == ["1:1", "2:1"]
    assert "[2:1] " + counter in prompt
    assert "〔本页部分略，须回查〕" in prompt
    assert len(run["_pageCoverage"]) == 2
    first, second = run["_pageCoverage"]
    assert first["sourceId"] == "book-a" and first["sourceNumber"] == 1 and first["page"] == 1
    assert first["length"] == len(long_page) and sum(b - a for a, b in first["ranges"]) < len(long_page)
    assert second["sourceId"] == "book-b" and second["sourceNumber"] == 2 and second["page"] == 1
    assert second["ranges"] == [(0, len(counter))]


def test_distinct_authors_and_work_record_truncation_unchanged():
    shared = "在册一百户，领粮九十户 [1:1]。"
    dissent = "反证：流民未入册，不能外推全县 [1:2]。"
    long_note = "前" * 2650 + "中" * 300 + "尾" * 260
    previous = [
        {"kind": "evidence", "by": "甲", "text": shared},
        {"kind": "evidence", "by": "乙", "text": shared},
        {"kind": "review", "by": "丙", "text": dissent},
        {"kind": "draft", "by": "总管", "text": long_note},
    ]
    run = _run()
    prompt, _ = desk.reading_input(run, {"kind": "final", "by": "总管"}, {1: "在册一百户。", 2: "流民不入册。"}, previous)

    assert "evidence · 甲、evidence · 乙 的工作记录（待核）\n" + shared in prompt
    assert "review · 丙 的工作记录（待核）\n" + dissent in prompt
    assert "〔工作记录中段略，须对照原文〕" in prompt
    assert "前" * 20 in prompt and "尾" * 20 in prompt
    assert prompt.count(run["question"]) == 1


def test_cold_independent_read_stays_confidential():
    secret_q = "PRIVATE_QUESTION_TOKEN_8842"
    secret_clue = "PRIVATE_CLUE_TOKEN_9913"
    secret_note = "PRIVATE_NOTE_TOKEN_4421"
    secret_prior = "PRIVATE_PRIOR_TOKEN_5507"
    run = _run(
        question=secret_q,
        topic="中立主题：名册构成",
        chosen=[{"sourceNumber": 1, "page": 1, "part": "question", "value": secret_clue}],
        reading_selections=[{"value": secret_note, "originNumbers": [1]}],
    )
    prompt, used = desk.reading_input(
        run,
        {"kind": "cold", "by": "甲"},
        {1: "在册一百户。", 2: "流民不入册。"},
        [{"kind": "evidence", "by": "乙", "text": secret_prior}],
    )

    assert used == [1, 2]
    assert "主题 中立主题：名册构成" in prompt
    assert "授权页的可读原文" in prompt
    for secret in (secret_q, secret_clue, secret_note, secret_prior):
        assert secret not in prompt
    assert "先指出最可能改变结论的限定、附注或反例" not in prompt


def test_long_page_non_budget_truncation_stays_exact():
    head = "开头原文"
    tail = "结尾原文"
    body = head + "字" * (desk.MAX_PAGE + 200) + tail
    run = _run()
    prompt, used = desk.reading_input(run, {"kind": "final", "by": "总管"}, {1: body}, [])

    assert used == [1]
    assert "〔本页中段略〕" in prompt
    assert "[1:1] " + head in prompt
    assert prompt.count(tail) == 1
    assert run["_pageCoverage"] == []


@pytest.mark.parametrize("kind", ["review", "final"])
def test_source_records_precede_the_draft_and_review(kind):
    question = "依据原件核对先前说法。\n原稿：仅见甲说"
    previous = [{"kind": "draft", "by": "总管", "text": "阶段稿中的旧判断"}]
    prompt, used = desk.reading_input(
        _run(mode="deep", question=question), {"kind": kind, "by": "乙"}, {1: "乙说证据"}, previous)
    assert used == [1]
    assert prompt.count(question) == 1
    assert prompt.index("乙说证据") < prompt.index(question)
    assert prompt.index("乙说证据") < prompt.index("阶段稿中的旧判断")
