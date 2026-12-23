"""G3 scoped member objection contracts using desk_tools, desk, and desk_evidence."""
from __future__ import annotations

import json

from misaka.core.research import desk as engine
from misaka.core.research import desk_evidence, desk_tools


def _run(materials=None, **extra):
    base = {
        "id": "run-1",
        "topic": "赈粮名册核查",
        "question": "全县是否九成灾户领粮？",
        "sourceId": "doc-a",
        "sourceVersion": "v1",
        "practice": False,
        "chosen": [],
        "receipts": [],
        "issues": [],
        "versions": [],
        "_sealed": [],
    }
    if materials is not None:
        base["materials"] = materials
    base.update(extra)
    return base


def _multi_materials():
    return [
        {"sourceId": "doc-a", "sourceVersion": "v1", "name": "甲卷"},
        {"sourceId": "doc-b", "sourceVersion": "v2", "name": "乙卷"},
    ]


def _challenge_line(**fields):
    return "成员工作记录正文。\n" + desk_tools.CHOICE + " " + json.dumps(fields, ensure_ascii=False)


def test_challenge_provenance_quote_and_condition_single_source():
    run = _run()
    pages = {1: "九月造本地赈粮名册，在册一百户。", 5: "外来流民不入领粮名册。"}
    valid = _challenge_line(
        question="名册是否排除外来流民？",
        page=5,
        quote="外来流民不入领粮名册。",
        impact="分母仅限在册户，不能外推至全县。",
        check="核对流民是否另有领粮簿。",
        condition="若另有流民发放簿且在册外补足，则结论需重算。",
    )
    body, item = desk_tools.challenge(valid, pages, "甲", run)
    assert body == "成员工作记录正文。"
    assert item == {
        "question": "名册是否排除外来流民？",
        "impact": "分母仅限在册户，不能外推至全县。",
        "check": "核对流民是否另有领粮簿。",
        "quote": "外来流民不入领粮名册。",
        "condition": "若另有流民发放簿且在册外补足，则结论需重算。",
        "sourceId": "doc-a",
        "sourceNumber": 1,
        "page": 5,
        "by": "甲",
    }

    # Unsent page is rejected.
    unsent = _challenge_line(
        question="未发页异议？",
        page=6,
        impact="影响分母。",
        check="查看第 6 页。",
    )
    assert desk_tools.challenge(unsent, pages, "甲", run) == (unsent, None)

    # Quote not present on the sent page is rejected when page mapping is supplied.
    bad_quote = _challenge_line(
        question="引句不在该页？",
        page=5,
        quote="别处已全部发给。",
        impact="影响分母。",
        check="回查原文。",
    )
    assert desk_tools.challenge(bad_quote, pages, "甲", run) == (bad_quote, None)

    # Empty optional condition or quote is rejected.
    empty_cond = _challenge_line(
        question="空条件？",
        page=5,
        impact="影响分母。",
        check="回查原文。",
        condition="   ",
    )
    assert desk_tools.challenge(empty_cond, pages, "甲", run) == (empty_cond, None)

    # Legacy list of sent keys still works and accepts existing minimal shape.
    minimal = _challenge_line(
        question="分母是否完整？",
        page=5,
        impact="口径不明。",
        check="核对名册。",
    )
    body2, item2 = desk_tools.challenge(minimal, [1, 5], "甲", run)
    assert body2 == "成员工作记录正文。"
    assert item2 is not None and "quote" not in item2 and "condition" not in item2


def test_challenge_multi_source_requires_explicit_source_and_sent_key():
    run = _run(materials=_multi_materials())
    sent = ["1:1", "2:3"]
    no_source = _challenge_line(
        question="缺少材料编号？",
        page=3,
        impact="无法定位版本。",
        check="补材料编号。",
    )
    assert desk_tools.challenge(no_source, sent, "甲", run) == (no_source, None)

    wrong_source = _challenge_line(
        question="跨材料未授权页？",
        source=1,
        page=3,
        impact="错引材料。",
        check="核对编号。",
    )
    assert desk_tools.challenge(wrong_source, sent, "甲", run) == (wrong_source, None)

    ok = _challenge_line(
        question="乙卷口径不同？",
        source=2,
        page=3,
        quote="乙卷只计常住户。",
        impact="两卷分母不可直接合并。",
        check="逐卷比对入册标准。",
        condition="若两卷统计口径一致，则可合并。",
    )
    body, item = desk_tools.challenge(ok, {"1:1": "甲卷首页。", "2:3": "乙卷只计常住户。"}, "乙", run)
    assert body == "成员工作记录正文。"
    assert item["sourceId"] == "doc-b" and item["sourceNumber"] == 2 and item["page"] == 3
    assert item["quote"] == "乙卷只计常住户。"


def test_handoff_preserves_cold_seal_and_carries_objections_to_lead():
    obj = {
        "question": "乙卷未计流动人口？",
        "impact": "分母偏窄。",
        "check": "查乙卷附注。",
        "quote": "乙卷附注：流民不计。",
        "condition": "若另册记录流民，则需调整。",
        "sourceId": "doc-b",
        "sourceNumber": 2,
        "page": 2,
        "by": "甲",
    }
    run = _run(
        materials=_multi_materials(),
        _sealed=[
            {"kind": "cold", "by": "甲", "text": "独立初读发现附注 [2:2]。", "challenge": obj},
        ],
    )
    pages = {"1:1": "甲卷在册一百户。", "2:2": "乙卷附注：流民不计。"}

    cold_prompt, _ = desk_tools.handoff(run, {"kind": "cold", "by": "乙"}, pages, run["_sealed"])
    assert "乙卷未计流动人口？" not in cold_prompt
    assert cold_prompt.count("乙卷附注：流民不计。") == 1  # The authorized page remains visible.
    assert "若另册记录流民，则需调整。" not in cold_prompt
    assert "独立初读发现附注" not in cold_prompt

    select_prompt, _ = desk_tools.handoff(run, {"kind": "select", "by": "乙"}, pages, run["_sealed"])
    assert "乙卷未计流动人口？" not in select_prompt

    for kind in ("draft", "review", "final"):
        prompt, _ = desk_tools.handoff(run, {"kind": kind, "by": "总管"}, pages, run["_sealed"])
        assert "乙卷未计流动人口？" in prompt
        assert "乙卷附注：流民不计。" in prompt
        assert "若另册记录流民，则需调整。" in prompt
        assert "doc-b" not in prompt
        if kind == "final":
            assert "MISAKA_DECISIONS" in prompt


def test_disposition_distinguishes_delivery_answer_adoption_and_manuscript_action():
    pages = {1: "在册一百户。", 2: "领粮九十户。", 5: "外来流民不入领粮名册。"}
    objections = [
        {"question": "异议A", "impact": "分母偏窄", "check": "核对第5页", "quote": "外来流民不入领粮名册。",
         "sourceId": "doc-a", "sourceNumber": 1, "page": 5, "by": "甲"},
        {"question": "异议B", "impact": "口径需保留", "check": "核对第1页",
         "sourceId": "doc-a", "sourceNumber": 1, "page": 1, "by": "甲"},
        {"question": "异议C", "impact": "外延问题", "check": "另查他册",
         "sourceId": "doc-a", "sourceNumber": 1, "page": 2, "by": "乙"},
        {"question": "异议D", "impact": "待确认", "check": "复核附注",
         "sourceId": "doc-a", "sourceNumber": 1, "page": 5, "by": "乙"},
        {"question": "异议E", "impact": "无答复", "check": "补写理由",
         "sourceId": "doc-a", "sourceNumber": 1, "page": 1, "by": "乙"},
    ]
    run = _run(memberQuestions=objections)
    raw = (
        "在册一百户中九十户领粮 [1:1] [1:2]，不含外来流民 [1:5]。\nMISAKA_DECISIONS "
        + json.dumps([
            {"index": 1, "decision": "修订", "reason": "按附注限定分母为在册户 [1:5]。"},
            {"index": 2, "decision": "保留", "reason": "第 1 页明载在册百户 [1:1]。"},
            {"index": 3, "decision": "暂不采纳", "reason": "现有材料无他处发放数 [1:2]。"},
            {"index": 4, "decision": "待核", "reason": "流民去向仍缺他册佐证 [1:5]。"},
            {"index": 5, "decision": "修订", "reason": "已处理"},
        ], ensure_ascii=False)
    )
    body, decisions = engine.split_decisions(run, raw)
    assert "MISAKA_DECISIONS" not in body
    issues = engine.disposition(run, pages, decisions)
    assert [(i["delivered"], i["answered"], i["adopted"], i["manuscriptAction"]) for i in issues] == [
        (True, True, True, "pending"),
        (True, True, False, "retained"),
        (True, True, False, "none"),
        (True, True, None, "pending"),
        (True, False, None, "pending"),
    ]
    assert issues[4]["decision"] == "待核"


def test_general_review_cannot_auto_settle_member_objection():
    pages = {5: "外来流民不入领粮名册。"}
    obj = {"question": "流民未计入？", "impact": "影响分母", "check": "核对附注",
           "sourceId": "doc-a", "sourceNumber": 1, "page": 5, "by": "甲"}
    run = _run(memberQuestions=[obj])
    v1 = engine.finalize(run, pages, "甲卷", "只计在册户 [1:5]。", complete=True)["versions"][0]
    assert v1["issues"][0]["decision"] == "待核"
    assert v1["issues"][0]["answered"] is False

    still = engine.finalize(
        run, pages, "甲卷", "只计在册户 [1:5]。", complete=True,
        base=v1, author_review="已看过所有意见，按正文处理 [1:5]。",
    )
    assert still["status"] == "limited"
    assert still["issues"][0]["decision"] == "待核"
    assert still["issues"][0]["answered"] is False

    settled = engine.finalize(
        run, pages, "甲卷", "只计在册户 [1:5]。", complete=True,
        base=v1, issue_checks=[{"index": 1, "decision": "修订", "reason": "正文已限定为在册户 [1:5]。"}],
    )
    assert settled["issues"][0]["decision"] == "修订"
    assert settled["issues"][0]["answered"] is True
    assert settled["issues"][0]["adopted"] is True
    assert settled["issues"][0]["manuscriptAction"] == "pending"
    assert settled["issues"][0]["manuscriptParagraphIds"] == []
    assert any("正文与依据仍需核对" in p for p in settled["pending"])


def test_missing_evidence_reopens_objection_without_expanding_scope():
    pages = {5: "本页只载他事。"}
    obj = {
        "question": "附注排除流民？",
        "impact": "影响分母",
        "check": "回查第 5 页原文",
        "quote": "外来流民不入领粮名册。",
        "sourceId": "doc-a",
        "sourceNumber": 1,
        "page": 5,
        "by": "甲",
    }
    run = _run(memberQuestions=[obj])
    result = engine.finalize(
        run, pages, "甲卷", "在册户口径 [1:5]。", complete=True,
        decisions={1: {"decision": "修订", "reason": "已按第 5 页修订 [1:5]。"}},
    )
    assert result["status"] == "limited"
    issue = result["issues"][0]
    assert issue["decision"] == "待核"
    assert issue["missingEvidence"] is True
    assert issue["answered"] is False and issue["adopted"] is None and issue["manuscriptAction"] == "pending"
    assert any("附注排除流民？" in p for p in result["pending"])
    assert "materials" not in run


def test_rejecting_inquiry_and_late_counterevidence_reopen_objection_and_limit_delivery():
    pages = {5: "在册九十户领粮。外来流民不入领粮名册。"}
    obj = {
        "question": "是否排除流民？",
        "impact": "分母覆盖范围",
        "check": "对照第 5 页附注",
        "quote": "外来流民不入领粮名册。",
        "sourceId": "doc-a",
        "sourceNumber": 1,
        "page": 5,
        "by": "甲",
    }
    run = _run(memberQuestions=[obj])
    v1 = engine.finalize(
        run, pages, "甲卷", "在册九十户领粮 [1:5]。", complete=True,
        decisions={1: {"decision": "暂不采纳", "reason": "不追加别册查证 [1:5]。"}},
    )["versions"][0]
    assert v1["issues"][0]["decision"] == "暂不采纳"
    assert v1["issues"][0]["manuscriptAction"] == "none"

    pid = v1["paragraphs"][0]["id"]
    before_digest = v1["deliveryDigest"]
    late = engine.finalize(
        run, pages, "甲卷", "在册九十户领粮 [1:5]。", complete=True,
        base=v1,
        checks=[{
            "paragraphId": pid,
            "page": 5,
            "quote": "外来流民不入领粮名册。",
            "relation": "contradict",
            "reason": "附注与全县口径冲突。",
        }],
    )
    assert late["status"] == "limited"
    assert v1["issues"][0]["decision"] == "暂不采纳"
    assert late["issues"][0]["decision"] == "待核"
    assert late["issues"][0]["answered"] is False
    assert late["issues"][0]["adopted"] is None
    assert late["issues"][0]["manuscriptAction"] == "pending"
    assert any("是否排除流民？" in p for p in late["pending"])
    assert late["versions"][0]["deliveryDigest"] != before_digest


def test_revisit_resets_objection_disposition_state_on_text_edit():
    pages = {5: "外来流民不入领粮名册。"}
    obj = {
        "question": "是否排除流民？",
        "impact": "分母覆盖范围",
        "check": "对照第 5 页附注",
        "sourceId": "doc-a",
        "sourceNumber": 1,
        "page": 5,
        "by": "甲",
    }
    run = _run(memberQuestions=[obj])
    v1 = engine.finalize(
        run, pages, "甲卷", "在册口径 [1:5]。", complete=True,
        decisions={1: {"decision": "修订", "reason": "已限定在册户 [1:5]。"}},
    )["versions"][0]
    edited = desk_evidence.revisit(v1["issues"], v1, "全县口径 [1:5]。")
    assert edited[0]["decision"] == "待核"
    assert edited[0]["delivered"] is True
    assert edited[0]["answered"] is False
    assert edited[0]["adopted"] is None
    assert edited[0]["manuscriptAction"] == "pending"


def test_formal_objection_quote_must_be_in_actual_sent_slice():
    run = _run()
    pages = {3: "一二三四未送达的内容甲乙丙"}
    line = _challenge_line(question="依据？", page=3, quote="未送达的内容", impact="改变范围", check="核对原文")
    coverage = [{"sourceId": "doc-a", "page": 3, "ranges": [[0, 4], [10, 13]]}]
    assert desk_tools.challenge(line, [3], "甲", run, pages=pages, coverage=coverage)[1] is None
    valid = line.replace("未送达的内容", "一二三")
    item = desk_tools.challenge(valid, [3], "甲", run, pages=pages, coverage=coverage)[1]
    assert item["quote"] == "一二三"


def test_reading_selections_stay_out_of_cold_prompts_and_local_ids_remain_local():
    run = _run(readingSelections=[{"readingId": "local_secret", "nodeId": "N33", "revision": 5,
                                   "sectionIndex": 3, "value": "只看名册会漏掉哪些人？", "originNumbers": [2, 1]}],
               materials=_multi_materials())
    pages = {"1:1": "在册一百户。", "2:2": "流民不计。"}
    for kind in ("select", "cold", "draft", "review", "final"):
        prompt, _ = desk_tools.handoff(run, {"kind": kind, "by": "甲"}, pages, [])
        assert "local_secret" not in prompt and "N33" not in prompt
        assert ("只看名册会漏掉哪些人？" in prompt) == (kind not in {"cold", "select"})
        assert ("[2, 1]" in prompt) == (kind not in {"cold", "select"})
