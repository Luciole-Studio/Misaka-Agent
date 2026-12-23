import json

import pytest

from misaka.core.research import planner


def example():
    return {
        "id": "issue-a",
        "evidence": "“异文首见于旧档。” [2:3]",
        "impact": "需要修正年份",
        "minimal_check": "重读旧档",
        "change_condition": "卷次有误时撤回",
        "correction": "保留两个年代。",
        "answer": "补查旧卷。",
        "rationale": "Evidence: “异文首见于旧档。” [2:3]\nImpact: 需要修正年份\n"
                     "Minimal check: 重读旧档\nChange condition: 卷次有误时撤回",
    }


def test_remove_only_losslessly_reconstructible_member_reasons():
    original = example()
    payload = planner.member_handoff([original])
    [sent] = json.loads(payload)
    assert sent == {k: v for k, v in original.items() if k != "rationale"}
    assert planner.member_rationale(sent) == original["rationale"]
    assert original == example()
    assert payload.count(original["evidence"]) == 1


@pytest.mark.parametrize("field", ["evidence", "impact", "minimal_check", "change_condition"])
def test_missing_or_changed_member_fields_do_not_hide_the_rationale(field):
    original = example()
    partial = original.copy()
    del partial[field]
    changed = {**original, field: "补查后的不同说法"}
    manual = {**original, "rationale": original["rationale"] + "\n注意另一本异本。"}
    rows = [partial, changed, manual]
    assert json.loads(planner.member_handoff(rows)) == rows
