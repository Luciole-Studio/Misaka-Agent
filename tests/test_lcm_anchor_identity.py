"""LCM source identity is independent of the role required on the wire."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from misaka.core.platform.prompt_guard import untrusted
from misaka.core.session_manager import SessionManager
from misaka.extensions.misaka_lcm.host import context_engine as ce
from misaka.extensions.misaka_lcm.host import ingest

OBJECTIVE = "[Current user objective preserved from compacted history]\n"
NODE = SimpleNamespace(node_id=137, depth=0, summary="Observed 325 stores.", expand_hint="saved evidence")
FRAME = ce._node_text(NODE)


@pytest.fixture
def native(tmp_path, monkeypatch):
    from misaka.extensions.misaka_lcm.vendor.config import LCMConfig
    ctx = SimpleNamespace(cwd=str(tmp_path), sessionManager=SessionManager.inMemory(cwd=str(tmp_path)), model=None)
    cfg = LCMConfig(database_path=ce.config_bridge.database_path(ctx))
    monkeypatch.setattr(ce.config_bridge, "load_config", lambda **_: cfg)
    engine = ce.bound_engine(ctx)
    monkeypatch.setattr(engine, "_summary_frontier_nodes", lambda: [NODE])
    try:
        yield engine
    finally:
        ce.close_all()


@pytest.mark.parametrize("fenced", [False, True])
def test_fixed_frontier_is_stable_across_reassembly(native, fenced):
    prior = []
    views = []
    with patch.object(ce.fence, "is_tainted", return_value=fenced):
        for _ in range(5):
            native._pending_context_anchor_messages = prior
            [head] = native._assemble_context(None, [], assembly_cap_override=10000)
            head["content"] = ce._guarded_summary(native, head["content"])
            views.append(head["content"])
            prior = [head]
    assert [x.count(NODE.summary) for x in views] == [1] * 5
    assert len(set(views)) == 1
    assert not views[0].startswith(OBJECTIVE)


def test_origin_overrides_scaffold_like_text_and_supports_real_task(native):
    from misaka.core.moments import TURN
    work = {"role": "custom", "customType": "research-phase", "content": "new task",
            "details": {TURN: True}, "display": True, "timestamp": 1}
    rows = ingest.Replay([{"role": "user", "content": FRAME, "timestamp": 0}, work]).messages
    scope = ce._REPLAY_SCAFFOLDS.set(frozenset())
    try:
        assert not native._is_replayed_context_scaffold_message(rows[0])
        assert FRAME in native._latest_user_context_anchor(rows[:1], [])
        assert "new task" in native._latest_user_context_anchor(rows, [])
        assert native._latest_user_context_anchor(rows, rows[1:]) is None
    finally:
        ce._REPLAY_SCAFFOLDS.reset(scope)


def test_generated_user_never_becomes_a_new_task(native):
    generated = {"role": "user", "content": "generated context", ingest.SOURCE: 0}
    scope = ce._REPLAY_SCAFFOLDS.set(frozenset({0}))
    try:
        assert native._latest_user_context_anchor([generated], []) is None
        assert native._is_replayed_context_scaffold_message(generated)
    finally:
        ce._REPLAY_SCAFFOLDS.reset(scope)


@pytest.mark.parametrize("fenced", [False, True])
def test_checkpoint_repair_requires_the_whole_frame_and_preserves_history(fenced):
    from misaka.extensions.misaka_lcm.host import anchors
    short = untrusted("lcm:compaction:s1", FRAME) if fenced else FRAME
    long = OBJECTIVE + short + "\n\n---\n\n" + FRAME
    checkpoint = {"type": "compaction", "contextMessages": [{"role": "user", "content": long}],
                  "contextSummaries": [0], "details": {"lcm": {
                      "nodes": [{"frame": FRAME, "depth": 0}], "scaffolds": [0]}}}
    assert anchors.projection(checkpoint) == ({0}, {0: short})
    assert checkpoint["contextMessages"][0]["content"] == long
    checkpoint.pop("contextSummaries")
    checkpoint["details"]["lcm"].pop("scaffolds")
    assert anchors.projection(checkpoint) == ({0}, {0: short})
    checkpoint["contextMessages"][0]["content"] += " original evidence"
    assert anchors.projection(checkpoint) == (set(), {})
    checkpoint["contextSummaries"] = [0]
    checkpoint["details"]["lcm"]["scaffolds"] = [1]
    assert anchors.projection(checkpoint)[1] == {}


def test_newer_scaffold_blocks_stale_tasks_and_real_marker_text_is_still_a_task(native):
    real = {"role": "user", "content": OBJECTIVE + "a real question", ingest.SOURCE: 0}
    stale = {"role": "user", "content": "older question", ingest.SOURCE: 1}
    summary = {"role": "user", "content": FRAME, ingest.SOURCE: 2}
    scope = ce._REPLAY_SCAFFOLDS.set(frozenset({2}))
    try:
        assert native._latest_user_context_anchor([stale, summary], []) is None
        assert "a real question" in native._latest_user_context_anchor([summary, real], [])
    finally:
        ce._REPLAY_SCAFFOLDS.reset(scope)


def test_conflicting_and_ambiguous_sources_are_diagnosed_without_repair(monkeypatch):
    from misaka.extensions.misaka_lcm.host import anchors

    seen = []
    monkeypatch.setattr(anchors, "context_event", lambda event, **kwargs: seen.append(kwargs["reason"]))
    long = OBJECTIVE + FRAME + "\n\n---\n\n" + FRAME
    first = {"role": "user", "content": long, "timestamp": 0}
    second = {"role": "user", "content": FRAME, "timestamp": 1}
    source = {"contextMessages": [first, second],
              "details": {"lcm": {"nodes": [{"depth": 0, "frame": FRAME}]}}}
    assert anchors.projection(source) == (set(), {})
    assert seen == ["unverified_summary"]
    source["contextSummaries"] = []
    source["details"]["lcm"]["scaffolds"] = [0]
    assert not anchors.projection(source)[1]
    assert seen[-1] == "unverified_summary"


def test_a_misaligned_live_user_message_does_not_inherit_a_summary_label():
    from misaka.extensions.misaka_lcm.host import anchors

    first = {"role": "user", "content": FRAME, "timestamp": 0}
    source = {"contextMessages": [first], "contextSummaries": [0],
              "details": {"lcm": {"nodes": [{"depth": 0, "frame": FRAME}]}}}
    replay = ingest.Replay([{**first, "content": "my actual question"}])
    _, scaffold, repairs = anchors.map_positions(source, replay, [0])
    assert not scaffold and not repairs
