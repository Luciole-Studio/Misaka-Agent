from types import SimpleNamespace

import pytest

from misaka.core.research import navigation


def test_unicode_workspace_continuation_and_unchanged():
    header = "来源说明"
    text = "\n".join([header, "甲" * 30000, "last.md"])
    params = SimpleNamespace(
        cursor=None, version=None, node=None, card=None, query=None, detail=False
    )
    result = navigation.page("r_x", text, params)
    assert len(result["content"][0]["text"].encode()) < 9000
    assert result["details"]["next_cursor"]
    joined = ""
    while True:
        joined += result["content"][0]["text"]
        cursor = result["details"].get("next_cursor")
        if not cursor:
            break
        params.cursor = cursor
        result = navigation.page("r_x", text, params)
    assert "last.md" in joined and header in joined
    assert joined.count("甲") == 30000
    with pytest.raises(ValueError, match="changed"):
        navigation.page("r_x", text + "changed", params)
    params.cursor = None
    params.version = result["details"]["version"]
    unchanged = navigation.page("r_x", text, params)
    assert "unchanged" in unchanged["content"][0]["text"].lower()
    assert "甲" not in unchanged["content"][0]["text"]
    assert (
        "new.md"
        in navigation.page("r_x", text + "\nnew.md", params)["content"][0]["text"]
    )


def test_decision_delta_rejects_duplicates_and_ids_outside_contract():
    from misaka.core.research.commands import decision_coverage

    value = {
        "decisions": [{"options": [{"sources": ["a", "a", "outside"]}]}],
        "declined": [],
    }
    with pytest.raises(ValueError, match=r"missing.*b.*duplicate.*a.*unknown.*outside"):
        decision_coverage(value, {"a", "b"})


def test_active_material_projection_restores_lost_evidence():
    entries = [
        {"task_id": "t_a", "text": "first fact" * 45},
        {"task_id": "t_b", "text": "other fact" * 45},
    ]
    full = navigation.materials("research-material-map", entries, [])
    assert "first fact" in full
    ctx = [{"role": "custom", "customType": "research-phase", "content": full}]
    diff = navigation.materials(
        "research-material-map",
        [entries[0], {"task_id": "t_b", "text": "revised"}],
        ctx,
    )
    assert "revised" in diff and "first fact" not in diff and "t_a" in diff
    assert full == navigation.materials(
        "research-material-map", entries, [{"role": "assistant", "content": full}]
    )
    assert full == navigation.materials(
        "research-material-map", entries, [{**ctx[0], "content": "summary"}]
    )


def test_fifteen_proposals_can_be_filled_once_by_receipt(monkeypatch):
    from misaka.core.research import commands, runs

    saved = {}
    calls = []
    expected = {f"p_{i}" for i in range(16)}

    def validate(value):
        commands.decision_coverage(value, expected)
        return value

    def record(db, run, node, key, value, **kw):
        saved[key] = {"payload": value}
        calls.append(key)

    monkeypatch.setattr(runs, "record_action", record)
    monkeypatch.setattr(runs, "action", lambda db, rid, nid, key: saved.get(key))

    def payload(ids, **kwargs):
        return {
            "decisions": [],
            "declined": [{"issue_id": f"p_{i}"} for i in ids],
            **kwargs,
        }

    def send(value):
        return commands._decision_chunk(
            None, {"id": "r"}, {"id": "n"}, value, "path", "call", validate
        )

    with pytest.raises(ValueError) as info:
        send(payload([0]))
    assert all(f"'p_{i}'" in str(info.value) for i in range(1, 16))
    first = send(payload([0], partial=True))
    version = first["details"]["version"]
    assert len(calls) == 1 and calls[0].startswith("decide:part:")
    with pytest.raises(ValueError, match="duplicate"):
        send(payload([0], continue_from=version))
    last = payload(range(1, 16), continue_from=version)
    assert send(last) is None and len(last["declined"]) == 16
    assert len(calls) == 1


def test_double_encoded_branch_choices_explain_a_smaller_valid_call():
    from types import SimpleNamespace

    from misaka.ai.utils.validation import _validatePydanticToolArguments
    from misaka.core.research import commands

    tool = SimpleNamespace(parameters=commands.Decide)
    call = SimpleNamespace(name="misaka_research_decide", arguments={"decisions": '[{"options":"do not echo"}]]'})
    with pytest.raises(ValueError) as failure:
        _validatePydanticToolArguments(tool, call)
    text = str(failure.value)
    assert "array of objects" in text and "partial=true" in text and "continue_from" in text
    assert "do not echo" not in text
