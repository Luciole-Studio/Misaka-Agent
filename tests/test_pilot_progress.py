"""A draft counts completed observations within one reader and one source revision."""

from types import SimpleNamespace

import pytest

from misaka.core.research.progress import DraftReads, Progress


def _turn(i, text, *, name="read", args=None, version=None):
    call = {"type": "toolCall", "id": str(i), "name": name, "arguments": args or {"path": "source.md"}}
    result = {
        "toolName": name,
        "toolCallId": str(i),
        "content": [{"type": "text", "text": text}],
        "details": {"version": version},
    }
    return SimpleNamespace(
        message={"requestId": str(i), "content": [call]},
        toolResults=[result],
        toolBatchTerminated=False,
    )


def _rows(start=0):
    return "\n".join(f"Verbatim evidence for observation {n}" for n in range(start, start + 50))


def test_pagination_alone_is_not_fresh_evidence():
    guard = DraftReads()
    actions = []
    for i in range(21):
        text = _rows() + f"\n\n[{100 - i} more lines in file. Use offset={i + 51} to continue.]"
        action = guard.observe(_turn(i, text, args={"path": "source.md", "offset": i + 1, "limit": 50}))
        if action:
            actions.append((i, action))
    assert actions == [(6, "save"), (12, "change"), (20, "pause")]


@pytest.mark.parametrize("name", ["read", "doc_read"])
def test_different_versions_of_one_source_have_independent_evidence(name):
    guard = DraftReads()
    card = Progress()
    args = {"path": "source.md"} if name == "read" else {"doc_id": "source", "pages": "5"}
    for i in range(30):
        guard.recoveries += 1
        turn = _turn(i, _rows(), args=args, version=i, name=name)
        assert guard.observe(turn) is None
        assert card.record(turn) != "pause"
        assert card.stalled == 0


@pytest.mark.parametrize("reader", [DraftReads, Progress])
def test_late_duplicate_callbacks_do_not_advance_a_read_loop(reader):
    tracker = reader()
    observe = tracker.observe if isinstance(tracker, DraftReads) else tracker.record
    turns = [_turn(i, _rows()) for i in range(2)]
    assert all(observe(t) is None for t in turns * 16)
    assert observe(_turn(2, "−0.3")) is None


def test_only_complete_matched_tool_batches_count_towards_a_pause():
    guard = DraftReads()
    for i in range(20):
        guard.observe(_turn(i, _rows()))
    unfinished = _turn(20, _rows())
    other = _turn("other", "−0.3")
    unfinished.message["content"].extend(other.message["content"])
    assert guard.observe(unfinished) is None
    unfinished.toolResults.extend(other.toolResults)
    assert guard.observe(unfinished) is None
    assert guard.progress.stalled == 0


def test_a_short_signed_change_prevents_a_pause_and_each_reader_can_recheck():
    guard = DraftReads()
    other = DraftReads()
    for i in range(20):
        guard.recoveries += 1
        assert guard.observe(_turn(i, _rows() + "\n0.3")) != "pause"
    assert guard.observe(_turn(20, _rows() + "\n−0.3")) is None
    assert guard.replayed == guard.recoveries == 0
    check = _turn(21, "−0.3", name="doc_read", args={"doc_id": "source", "pages": "5", "repeat": True})
    assert guard.observe(check) is None
    assert other.observe(check) is None
    assert other.progress.stalled == 0


def test_partial_overlap_with_new_rows_is_never_a_completed_replay():
    guard = DraftReads()
    for i in range(50):
        guard.recoveries += 1
        assert guard.observe(_turn(i, _rows(i), args={"path": "source.md", "offset": i + 1})) != "pause"
        assert guard.replayed == guard.progress.stalled == 0


def test_a_successful_section_resets_the_loop_even_after_a_reminder():
    guard = DraftReads()
    for i in range(20):
        assert guard.observe(_turn(i, _rows())) != "pause"
    save = _turn(20, "Saved", name="misaka_research_report",
                 args={"markdown": "A checked passage.", "base_version": 0, "final": False}, version=1)
    assert guard.observe(save) is None
    assert guard.observe(_turn(21, _rows())) is None
    assert guard.progress.stalled == guard.repeated_reads == guard.replayed == 0


def test_reading_a_saved_section_is_not_a_write():
    guard = DraftReads()
    actions = [guard.observe(_turn(i, "Version 3", name="misaka_research_report",
                                   args={"read_version": 1}, version=3)) for i in range(21)]
    assert [a for a in actions if a] == ["save", "change", "pause"]


def test_new_rows_defeat_compaction_pause_and_verified_pressure_protects_cost():
    entries = {}
    manager = SimpleNamespace(leaf="initial", getEntry=entries.get)
    manager.getLeafId = lambda: manager.leaf
    guard = DraftReads(manager)

    def read(i, text):
        entries[str(i)] = {"type": "compaction", "parentId": manager.leaf,
                           "details": {"contextChange": "overflow_recovery"}}
        manager.leaf = str(i)
        return guard.observe(_turn(i, text))

    assert read(0, _rows()) is None
    assert [read(i, _rows()) for i in range(1, 6)] == [None, None, "save", None, None]
    assert read(6, _rows() + "\n−0.3") != "pause"
    assert guard.replayed == guard.recoveries == 0
    warnings = [read(i, _rows() + "\n−0.3") for i in range(7, 13)]
    assert "save" in warnings[:-1]
    assert warnings[-1] == "pause"
    assert guard.observe(_turn(13, "保存第 1 节", name="misaka_research_report",
                               args={"markdown": "已复算的节。", "base_version": 0, "final": False})) is None
    assert guard.replayed == guard.recoveries == 0


@pytest.mark.parametrize("tool, source, locator", [
    ("read", {"path": "table.xlsx"}, "cell_range"),
    ("doc_read", {"doc_id": "source"}, "pages"),
])
def test_new_locations_with_identical_tables_are_not_replays(tool, source, locator):
    guard = DraftReads()
    for i in range(1, 26):
        guard.recoveries += 1
        location = f"Sheet1!A{i}:Z{i}" if tool == "read" else str(i)
        assert guard.observe(_turn(i, _rows(), name=tool, args={**source, locator: location})) is None
