"""Offline tests for immutable truncation receipts across author revisions."""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from misaka.core.research import desk as research
from misaka.serve import desk_manuscript
from misaka.serve.desk_commands import Revision

SOURCE_ID = "register-1"
SOURCE_VERSION = "sha256:v1"
SOURCE = SimpleNamespace(id=SOURCE_ID, name="名册", digest=SOURCE_VERSION)
PAGES = {
    1: "名册登记在册一百户。",
    2: "领粮簿载其中九十户已领粮。",
}
BODY = "名册登记在册一百户 [1:1]。\n\n领粮簿载其中九十户已领粮 [1:2]。"


def _run(driver: str, receipts: list[dict]) -> dict:
    run = {
        "id": "run",
        "workspaceId": "ws_test",
        "driver": driver,
        "sourceId": SOURCE_ID,
        "sourceVersion": SOURCE_VERSION,
        "materials": [{
            "sourceId": SOURCE_ID,
            "sourceVersion": SOURCE_VERSION,
            "name": "名册",
            "ranges": [{"first": 1, "last": 2}],
            "printedPages": {},
        }],
        "practice": False,
        "partial": True,
        "question": "哪些人没有登记？",
        "chosen": [],
        "issues": [],
        "versions": [],
        "receipts": receipts,
        "members": [],
        "proposals": [],
    }
    if driver == "native":
        run["nativeQuality"] = "verified"
    return run


@pytest.mark.parametrize("driver", ["scoped", "native"])
def test_truncated_receipts_stay_immutable_and_clear_partial_after_both_pages_reviewed(driver):
    receipts = [
        {"kind": "draft", "status": "completed", "truncated": True,
         "locations": [{"sourceId": SOURCE_ID, "sourceNumber": 1, "page": 1}]},
        {"kind": "final", "status": "completed", "truncated": True,
         "locations": [{"sourceId": SOURCE_ID, "sourceNumber": 1, "page": 2}]},
    ]
    run = _run(driver, receipts)
    original_receipts = copy.deepcopy(run["receipts"])

    delivered = research.deliver(run, PAGES, SOURCE.name, BODY)
    run.update(delivered)
    assert run["status"] == "limited" and run["pending"] and run["partial"] is True
    assert run["versions"][0]["unresolvedReceipts"] == ["1", "2"]
    p1, p2 = [p["id"] for p in run["versions"][0]["paragraphs"]]

    first = Revision(
        action="revise", runId="run", requestId="req", revision=1, version=1,
        body=BODY, review="已对照第 1 页核实。",
        checks=[{"paragraphId": p1, "page": 1, "quote": "在册一百户",
                 "relation": "support", "reason": "原文明确记载在册一百户。"}],
    )
    desk_manuscript.edit(run, run["versions"][-1], SOURCE, PAGES, first)
    assert run["receipts"] == original_receipts
    assert run["status"] == "limited" and run["pending"] and run["partial"] is True
    assert run["versions"][-1]["unresolvedReceipts"] == ["2"]

    second = Revision(
        action="revise", runId="run", requestId="req2", revision=2, version=2,
        body=BODY, review="已补核第 2 页并保留第 1 页核对结论。",
        checks=[{"paragraphId": p2, "page": 2, "quote": "九十户已领粮",
                 "relation": "support", "reason": "原文明确记载领粮九十户。"}],
    )
    desk_manuscript.edit(run, run["versions"][-1], SOURCE, PAGES, second)
    assert run["receipts"] == original_receipts
    assert run["status"] == "done" and not run["pending"]
    assert not run.get("partial")
    assert run["versions"][0]["unresolvedReceipts"] == ["1", "2"]


def test_legacy_truncated_receipt_with_pages_clears_after_review():
    run = _run("scoped", [{"kind": "final", "status": "completed", "truncated": True, "pages": [1]}])
    original_receipts = copy.deepcopy(run["receipts"])

    delivered = research.deliver(run, PAGES, SOURCE.name, BODY)
    run.update(delivered)
    assert run["status"] == "limited" and run["pending"] and run["partial"] is True
    p1, p2 = [p["id"] for p in run["versions"][0]["paragraphs"]]

    req = Revision(
        action="revise", runId="run", requestId="req", revision=1, version=1,
        body=BODY, review="已对照第 1、2 页原句完成复核。",
        checks=[
            {"paragraphId": p1, "page": 1, "quote": "在册一百户",
             "relation": "support", "reason": "第 1 页原文记载在册一百户。"},
            {"paragraphId": p2, "page": 2, "quote": "九十户已领粮",
             "relation": "support", "reason": "第 2 页原文记载领粮九十户。"},
        ],
    )
    desk_manuscript.edit(run, run["versions"][-1], SOURCE, PAGES, req)
    assert run["receipts"] == original_receipts
    assert run["status"] == "done" and not run["pending"]
    assert not run.get("partial")


@pytest.mark.parametrize("driver", ["native", "scoped"])
def test_later_normal_result_does_not_discharge_an_earlier_shortfall(driver):
    run = _run(driver, [
        {"id": "short", "kind": "draft", "status": "completed", "truncated": True, "pages": [2]},
        {"id": "later", "kind": "final", "status": "completed", "pages": [1, 2]},
    ])
    run.update(research.deliver(run, PAGES, SOURCE.name, BODY))
    assert run["versions"][0]["unresolvedReceipts"] == ["short"]
    request = Revision(action="revise", runId="run", requestId="req", revision=1, version=1,
                       body=BODY, review="无需进一步调查")
    desk_manuscript.edit(run, run["versions"][0], SOURCE, PAGES, request)
    assert run["versions"][-1]["unresolvedReceipts"] == ["short"]
    assert run["partial"] and run["status"] == "limited"


@pytest.mark.parametrize("receipt", [
    {"id": "missing", "kind": "final", "status": "unknown", "pages": [1]},
    {"id": "missing", "kind": "draft", "status": "completed", "truncated": True, "pages": [2]},
])
def test_unrelated_or_unknown_receipt_survives_author_check(receipt):
    run = _run("scoped", [receipt])
    text = BODY.splitlines()[0]
    run.update(research.deliver(run, PAGES, SOURCE.name, text))
    para = run["versions"][0]["paragraphs"][0]["id"]
    request = Revision(action="revise", runId="run", requestId="req", revision=1, version=1,
                       body=text, review="对照第 1 页。",
                       checks=[{"paragraphId": para, "page": 1, "quote": "在册一百户",
                                "relation": "support", "reason": "第 1 页只记录在册人数。"}])
    desk_manuscript.edit(run, run["versions"][0], SOURCE, PAGES, request)
    assert run["versions"][-1]["unresolvedReceipts"] == ["missing"]
    assert run["partial"] and run["status"] == "limited"


def test_legacy_receipt_without_location_requires_evidence_and_explicit_review():
    run = _run("scoped", [{"id": "archived", "truncated": True}])
    text = BODY.splitlines()[0]
    run.update(research.deliver(run, PAGES, SOURCE.name, text))
    para = run["versions"][0]["paragraphs"][0]["id"]
    request = Revision(action="revise", runId="run", requestId="req", revision=1, version=1,
                       body=text, checks=[{"paragraphId": para, "page": 1, "quote": "在册一百户",
                                           "relation": "support", "reason": "仅为在册人数。"}])
    desk_manuscript.edit(run, run["versions"][0], SOURCE, PAGES, request)
    assert run["versions"][-1]["unresolvedReceipts"] == ["archived"]
    request = Revision(action="revise", runId="run", requestId="req2", revision=2, version=2,
                       body=text, review="已逐项检查留存内容，结论限于登记人数。")
    desk_manuscript.edit(run, run["versions"][-1], SOURCE, PAGES, request)
    assert run["status"] == "done" and not run["partial"]
    assert run["receipts"][0]["truncated"] and run["versions"][0]["pending"]
