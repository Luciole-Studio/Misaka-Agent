"""Offline unit tests for misaka.core.goal_research policy helpers."""

from __future__ import annotations

import pytest

from misaka.core import goal_research
from misaka.core.goal import GoalConflict
from misaka.core.research import desk as engine

SOURCE_ID = "register-1"
SOURCE_VERSION = "sha256:v1"
PAGES = {
    1: "名册登记在册一百户。",
    2: "领粮簿载其中九十户已领粮。",
}


@pytest.mark.parametrize("engine", [None, "native"])
def test_dispatch_rechecks_execution_record_even_after_planning(engine):
    item = _item(engine_name=engine, members=["甲"], budget_remaining=5)
    plan = goal_research.build_plan(item)
    run = {**plan, "driver": engine or "scoped", "workspaceId": item["workspaceId"], "used": 0,
           "materials": item["authScope"]["materials"]}
    goal_research.check_dispatch(run, item)
    for changes in (
        {"model": "other"},
        {"mode": "deep"},
        {"members": []},
        {"memberModels": {"甲": "other"}},
        {"driver": "scoped" if engine else "native"},
        {"allowSupplement": False},
        {"limit": 5},
        {"toolBindings": ["write"]},
        {"workspaceId": "unrelated"},
    ):
        with pytest.raises(GoalConflict):
            goal_research.check_dispatch({**run, **changes}, item)
    goal_research.check_dispatch({**run, "used": 1}, {**item, "budgetRemaining": 4})



def _item(
    *,
    engine_name=None,
    mode="standard",
    members=None,
    allow_supplement=True,
    budget_remaining=5,
    closeout_reserve=1,
    acceptance=None,
    required_answers=None,
    objective="哪些人没有登记？",
):
    scope = {
        "materials": [
            {"sourceId": SOURCE_ID, "sourceVersion": SOURCE_VERSION, "ranges": [{"first": 1, "last": 2}]}
        ],
        "tools": ["read"],
        "models": ["local/test"],
        "mode": mode,
        "allowSupplement": allow_supplement,
    }
    if members is not None:
        scope["members"] = members
    if engine_name == "native":
        scope["engine"] = "native"
    return {
        "id": "g_policy",
        "workspaceId": "ws_test",
        "objective": objective,
        "authScope": scope,
        "budgetRemaining": budget_remaining,
        "closeoutReserve": closeout_reserve,
        "acceptance": list(acceptance or []),
        "requiredAnswers": list(required_answers or []),
    }


def _version(body, *, checks=(), base=None):
    run = {
        "sourceId": SOURCE_ID,
        "sourceVersion": SOURCE_VERSION,
        "practice": False,
        "receipts": [],
        "issues": [],
        "chosen": [],
        "versions": [],
    }
    return engine.finalize(run, PAGES, "名册", body, complete=True, base=base, checks=list(checks))[
        "versions"
    ][0]


def _author_only_version():
    return _version("名册登记一百户 [1:1]。")


def _clean_version():
    base = _author_only_version()
    return _version(
        base["body"],
        base=base,
        checks=[
            {
                "paragraphId": base["paragraphs"][0]["id"],
                "page": 1,
                "quote": "在册一百户",
                "relation": "support",
                "reason": "原文明确记载在册户数。",
            }
        ],
    )


def _gap_version(with_second_page=False):
    text = (
        "名册登记一百户 [1:1]，领粮簿载九十户已领粮 [1:2]。另有十户待查。"
        if with_second_page
        else "名册登记一百户 [1:1]。另有十户待查。"
    )
    return _version(text)


def _run(version, *, run_id="r1", native=False, status="done", partial=False, revision=0, stages=1):
    row = {
        "id": run_id,
        "status": status,
        "partial": partial,
        "versions": [version],
        "stages": [{"kind": "final", "by": "总管"}] * stages,
        "_goalRevision": revision,
    }
    if native:
        row["driver"] = "native"
    return row


def test_build_plan_scoped_and_native_budgets():
    scoped = goal_research.build_plan(
        _item(
            mode="deep",
            members=["甲", "乙"],
            budget_remaining=7,
            acceptance=["限定口径"],
            required_answers=["在册数"],
        )
    )
    assert "engine" not in scoped and scoped["mode"] == "deep" and scoped["limit"] == 6
    assert scoped["memberModels"] == {"甲": "local/test", "乙": "local/test"}
    assert "需核对的内容：限定口径、在册数" in scoped["question"]

    native = goal_research.build_plan(_item(engine_name="native", members=["甲"], budget_remaining=10))
    assert native["engine"] == "native" and native["planApproval"] is False and native["limit"] == 9

    with pytest.raises(ValueError, match="closeout_reserve_reached"):
        goal_research.build_plan(_item(mode="standard", budget_remaining=1, closeout_reserve=1))
    with pytest.raises(ValueError, match="closeout_reserve_reached"):
        goal_research.build_plan(
            _item(engine_name="native", members=["甲"], budget_remaining=1, closeout_reserve=1)
        )


def test_revision_preserves_middle_counterevidence_and_only_replaces_its_paragraph():
    initial = _version("据原件为甲 [1:1]。\n\n另有十户 [1:2]。\n\n结论应当谨慎。")
    initial["pending"] = ["普通提示"] * 3 + ["第 2 段 · 关键反证在领粮簿。"] + ["普通提示"] * 3
    prev = _run(initial)
    assert goal_research.delivery_decision(_item(), [prev]) == "revise"
    plan = goal_research.build_plan(_item(), previous=prev)
    assert "关键反证" in plan["question"] and "另有十户" in plan["question"]
    assert "据原件为甲" not in plan["question"]
    body = goal_research.merge_revision(prev, "按领粮簿仍有争议 [1:2]。")
    assert body == initial["body"].replace("另有十户", "按领粮簿仍有争议")
    prev["versions"].append(_version("私有修订稿不应进入提示词 [1:1]。"))
    assert "私有修订稿" not in goal_research.build_plan(_item(), previous=prev)["question"]
    with pytest.raises(ValueError):
        goal_research.merge_revision(prev, "旧建议。")
    with pytest.raises(ValueError):
        goal_research.build_plan(_item(objective="核" * 4000), previous=prev)


def test_delivery_decision_revision_guards():
    gap1 = _gap_version()
    gap2 = _gap_version(with_second_page=True)
    assert goal_research.delivery_decision(_item(), [_run(gap1)]) == "bounded_closeout"
    for gap in (gap1, gap2):
        gap["pending"].append("核心数值错误")
    assert goal_research.delivery_decision(_item(), [_run(gap1)]) == "revise"
    assert goal_research.delivery_decision(
        _item(), [_run(gap2, revision=1), _run(gap1, run_id="r0")]
    ) == "revise"
    for item, rows in [
        (_item(), [_run(gap1, revision=1), _run(gap1, run_id="r0")]),
        (_item(), [_run(gap2, revision=2), _run(gap2, run_id="r1"), _run(gap1, run_id="r0")]),
        (_item(allow_supplement=False), [_run(gap1)]),
        (_item(), [_run(gap1, partial=True)]),
        (_item(budget_remaining=1), [_run(gap1)]),
        (_item(engine_name="native", members=["甲"]), [_run(gap1, native=True)]),
    ]:
        assert goal_research.delivery_decision(item, rows) == "bounded_closeout"


@pytest.mark.parametrize("engine_name", [None, "native"])
def test_shared_verification_handling_for_scoped_and_native(engine_name):
    native = engine_name == "native"
    members = ["甲"] if native else None
    assert (
        goal_research.delivery_decision(
            _item(engine_name=engine_name, members=members), [_run(_author_only_version(), native=native)]
        )
        == "bounded_closeout"
    )
    assert (
        goal_research.delivery_decision(
            _item(engine_name=engine_name, members=members, required_answers=["人数"]),
            [_run(_clean_version(), native=native)],
        )
        == "verify"
    )
    assert (
        goal_research.delivery_decision(
            _item(engine_name=engine_name, members=members, acceptance=["限定范围"]),
            [_run(_clean_version(), native=native)],
        )
        == "verify"
    )
    assert (
        goal_research.delivery_decision(
            _item(engine_name=engine_name, members=members), [_run(_clean_version(), native=native)]
        )
        == "achieved"
    )


def test_native_partial_or_limited_and_uncited_edges():
    item = _item(engine_name="native", members=["甲"])
    assert (
        goal_research.delivery_decision(item, [_run(_author_only_version(), native=True, partial=True)])
        == "bounded_closeout"
    )
    assert (
        goal_research.delivery_decision(item, [_run(_clean_version(), native=True, status="limited")])
        == "bounded_closeout"
    )
    uncited = {**_author_only_version(), "sources": []}
    assert goal_research.delivery_decision(_item(allow_supplement=False), [_run(uncited)]) == "bounded_closeout"
    assert (
        goal_research.delivery_decision(
            _item(allow_supplement=False), [_run(uncited, run_id="r2"), _run(_clean_version(), run_id="r1")]
        )
        == "bounded_closeout"
    )
