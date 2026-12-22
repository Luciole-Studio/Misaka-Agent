"""Cross-module checks for batched retrieval, progress, and review provenance."""

from types import SimpleNamespace

import pytest

from misaka.core.documents.wiring import documents
from misaka.core.research import drafts


def registered():
    seen = []
    documents.register(SimpleNamespace(registerTool=seen.append))
    return {x.name: x.execute for x in seen}


async def test_doc_batches_use_same_readers_and_preserve_source(tmp_path, monkeypatch):
    f = tmp_path / "source.txt"
    f.write_text("alpha one" + "x" * 100 + " beta two", encoding="utf-8")
    doc, _ = documents.corpus.ingest(str(f), workspace=str(tmp_path))
    ctx = SimpleNamespace(cwd=str(tmp_path), model=None)
    tools = registered()
    row = await tools["doc_find"](
        "a", {"queries": ["alpha", "beta"], "doc_id": doc}, None, None, ctx
    )
    assert "alpha" in row["content"][0]["text"] and "beta" in row["content"][0]["text"]
    seen = []

    def read(*args, **kwargs):
        seen.append(args[1:3])
        return f"page {args[1]}"

    monkeypatch.setattr(documents.corpus, "read_pages", read)
    monkeypatch.setattr(documents.corpus, "pages_have_text", lambda *a, **kw: True)
    row = await tools["doc_read"](
        "b", {"doc_id": doc, "ranges": ["1", "3-4"]}, None, None, ctx
    )
    assert seen == [(1, 1), (3, 4)]
    assert all(v in row["content"][0]["text"] for v in ("page 1", "page 3"))
    with pytest.raises(ValueError):
        await tools["doc_read"](
            "c", {"doc_id": doc, "ranges": ["3-1"]}, None, None, ctx
        )


def test_stalls_count_rounds_not_new_material_or_independent_checks():
    from misaka.core.research.progress import Progress

    p = Progress()

    def run(k, text):
        p.receipt("read", {"path": "source.txt"}, text, False)
        p.receipt("read", {"path": "source.txt"}, text, False)
        return p.next_round(k)

    for i in range(23):
        assert run(i, str(i)) is None
    assert [run(i + 30, "22") for i in range(20) if i in range(20)] == [None] * 5 + [
        "hint"
    ] + [None] * 5 + ["change"] + [None] * 7 + ["pause"]
    assert run(61, "new evidence") is None and p.stalled == 0
    assert p.next_round(61) is None


def test_local_changes_are_bound_to_original_and_must_be_unique():
    from misaka.core.research.adjudication import CandidateText, amend

    text = "Same\n\nA = 5\n\nSame\n"

    def edit(old):
        return CandidateText(
            edits=[{"before": old, "after": "A = 6"}], base_sha256=drafts.digest(text)
        )

    assert amend(text, edit("A = 5")) == "Same\n\nA = 6\n\nSame\n"
    with pytest.raises(ValueError, match="unique"):
        amend(text, edit("Same"))
    with pytest.raises(ValueError, match="changed"):
        amend(text + "updated", edit("A = 5"))


def test_review_ids_and_numerical_drift_are_checked():
    from misaka.core.research.adjudication import problems

    review = {
        "task_id": "t_1",
        "generation": 1,
        "submission_id": 9,
        "issues": [{"material": True, "question": "Original sample?"}],
    }
    result = problems("Survey: 357 cases", "Survey: 351 cases", review, [], {})
    assert {r["code"] for r in result} >= {"unanswered_review", "numeric_change"}
    invalid = [{"issue": 2, "decision": "accept", "reason": "wrong attribution"}]
    assert "unknown_review" in {
        v["code"] for v in problems("text", "text", review, invalid, {})
    }
    assert "withdrawn" in {
        v["code"]
        for v in problems(
            "old finding",
            "old finding",
            None,
            [],
            {"corrections": [{"previous": "old finding", "text": "new finding"}]},
        )
    }


def test_only_a_recent_identical_material_on_the_same_projection_is_reused():
    material = "Exact source " * 180
    visible = [
        {
            "role": "toolResult",
            "toolName": "doc_read",
            "toolCallId": "read_1",
            "content": [{"type": "text", "text": material}],
        }
    ]
    ctx = SimpleNamespace(
        sessionManager=SimpleNamespace(
            buildSessionProjection=lambda: SimpleNamespace(messages=visible)
        )
    )

    def show(text, repeat=False):
        return documents._material_result(ctx, "doc_read", text, repeat)["content"][0][
            "text"
        ]

    assert "read_1" in show(material) and "repeat=true" in show(material)
    assert show(material, repeat=True) == material
    assert show(material + "x") == material + "x"
    visible.clear()
    assert show(material) == material
