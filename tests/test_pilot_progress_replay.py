"""Opt in with MISAKA_PILOT_ONLINE pointing at V3's online directory.

Run python -m pytest -qs tests/test_pilot_progress_replay.py. Only read private
evidence from temporary copies. No captured command, code or model is executed.
"""

import hashlib
import json
import os
import shutil
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

from misaka.core.research.progress import DraftReads, Progress

_ONLINE = os.environ.get("MISAKA_PILOT_ONLINE")
_RUN = "r_e2f27ef649"
_ANALYSIS = "deep-09/analysis-1797116755598850700"
_SESSION = (
    "deep-09/home/state/sessions/research/r_e2f27ef649--root-lo/"
    "2026-12-12T16-34-18-569Z_01a26b1a-f549-77d4-9722-013942e41a38.jsonl"
)
_HASHES = {
    _ANALYSIS: "3af8c0dcb9a91d16f882d5fe9f126d4ac093a2fa5fc293c6ff8fb11636dcdca6",
    _SESSION: "eebd53ba6823a1a411dc88da993aa9b8f605e06b7a08c14ff5369abc003113cc",
    "draft-stalled.json": "3cf1c8345acfe066884793e5bc7b305e35e600659685d6b3976d58426dd3d5df",
    "draft-replay.json": "13745d98bb9ef934773acbbe7909959d090c7a69a9f1461c4ae35931cb702285",
}


def _copy_sources(folder):
    online = Path(_ONLINE)
    trial = Path((online / "trial-root.txt").read_text("utf8").strip())
    copies = {}
    for name, digest in _HASHES.items():
        root = trial if name.startswith("deep-09/") else online / "recovery-deep"
        path = folder / Path(name).name
        shutil.copyfile(root / name, path)
        with path.open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == digest, name
        copies[name] = path
    return copies


def _receipts(path, wanted, last_checkpoint):
    # Keep only parent pointers and checkpoint types for the production guard.
    entries, pending, turns, sections = {}, {}, {}, []
    resumed = False
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            item = json.loads(line)
            msg = item.get("message") or {}
            leaf = item.get("id")
            if leaf:
                entries[leaf] = {k: item.get(k) for k in ("parentId", "type", "customType")}
                entries[leaf]["message"] = {"role": msg.get("role")}
                entries[leaf]["details"] = {"contextChange": (item.get("details") or {}).get("contextChange")}
            if leaf == last_checkpoint:
                resumed = True
            key = msg.get("requestId")
            if msg.get("role") == "assistant" and (key in wanted or resumed):
                if key in wanted:
                    assert key not in turns and msg["stopReason"] == "toolUse"
                    turns[key] = SimpleNamespace(message=msg, toolResults=[], toolBatchTerminated=False)
                for call in msg.get("content", []):
                    if call["type"] == "toolCall" and (key in wanted or call["name"] == "misaka_research_report"):
                        assert call["id"] not in pending
                        pending[call["id"]] = key, call
            if msg.get("role") != "toolResult" or msg.get("toolCallId") not in pending:
                continue
            key, call = pending.pop(msg["toolCallId"])
            assert msg["toolName"] == call["name"]
            if key in wanted:
                assert call["name"] != "misaka_research_report"
                turns[key].toolResults.append(msg)
                turns[key].leaf = leaf
            elif not msg.get("isError"):
                args, details = call["arguments"], msg["details"]
                if "markdown" not in args:
                    assert details["version"] == len(sections)
                    continue
                assert args["base_version"] == len(sections)
                assert details["version"] == len(sections) + 1
                assert details["final"] == args["final"]
                sections.append(args)
                if details["final"]:
                    break
    assert not pending
    assert list(turns) == list(wanted)[:-1]  # The last request has a usage receipt only.
    assert all(t.toolResults for t in turns.values())
    return entries, list(turns.values()), sections


def _verify_sections(folder, sections):
    from misaka.core.platform import tasks
    from misaka.core.research import drafts, runs

    assert len(sections) == 6
    assert sum(len(part["markdown"]) for part in sections) == 26056
    database = str(folder / "board.db")
    with closing(tasks.connect(database)) as con:
        run = runs.create(con, workspace=str(folder), question="Offline section replay")
        node = runs.root(con, run["id"])["id"]
    for index, part in enumerate(sections):
        with closing(tasks.connect(database)) as con, tasks.write_txn(con):
            draft = drafts.Draft(con, run["id"], node, "draft")
            assert len(draft.entries()) == index
            request = drafts.ReportText.model_validate(part)
            receipt, complete = draft.apply(request, proposer="offline")
            assert receipt["details"] == {"version": index + 1, "final": index == 5}
            assert (complete is not None) == (index == 5)
    with closing(tasks.connect(database)) as con:
        draft = drafts.Draft(con, run["id"], node, "draft")
        expected = "".join(part["markdown"] for part in sections)
        assert drafts.digest(draft.text(draft.entries())) == drafts.digest(expected)


@pytest.mark.skipif(not _ONLINE, reason="J11 requires the private V3 archive (MISAKA_PILOT_ONLINE)")
def test_frozen_draft_stall_and_reopened_sections(tmp_path, monkeypatch):
    from misaka.core.platform import repo

    monkeypatch.setattr(repo, "enabled", lambda *a: False)
    with TemporaryDirectory(dir=tmp_path) as local:
        folder = Path(local)
        monkeypatch.setenv("MISAKA_HOME", str(folder / "home"))
        copies = _copy_sources(folder)
        original = json.loads(copies["draft-stalled.json"].read_text("utf8"))
        reference = json.loads(copies["draft-replay.json"].read_text("utf8"))
        analysis = json.loads(copies[_ANALYSIS].read_text("utf8"))
        assert analysis["run_id"] == original["id"] == _RUN
        assert not any(key.startswith("sections:draft:") for key in original["partial"])
        rows = [r for r in analysis["requests"] if r["phase"] == "draft" and r["purpose"] == "main"]
        ids = {r["request_id"]: r for r in rows}
        assert len(ids) == len(rows) == reference["requests"] == 218
        assert all(r["status"] == "reported" and r["tokens"] for r in rows)
        assert sum(r["tokens"]["total"] for r in rows) == reference["total"] == 19039024
        entries, turns, sections = _receipts(copies[_SESSION], ids, rows[-1]["publication"]["entry_id"])
        checkpoints = [r["publication"]["entry_id"] for r in rows
                       if r["publication"].get("reason") == "overflow_recovery"]
        assert len(set(checkpoints)) == len(checkpoints) == 84
        assert all(entries[k]["type"] == "compaction" and
                   entries[k]["details"]["contextChange"] == "overflow_recovery" for k in checkpoints)
        assert len(turns) == reference["receipts"] == 217
        assert sum(len(t.toolResults) for t in turns) == 218

        manager = SimpleNamespace(leaf=turns[0].leaf, getEntry=entries.get)
        manager.getLeafId = lambda: manager.leaf
        tracker, guard = Progress(), DraftReads(manager)
        actions = []
        total_lines = repeated = 0
        for index, turn in enumerate(turns, 1):
            tracker.record(turn)
            total_lines += tracker.last_lines
            repeated += tracker.last_overlap
            if actions and actions[-1][1] == "pause":
                continue  # Continue offline measurement only, never issue another request.
            manager.leaf = turn.leaf
            if action := guard.observe(turn):
                actions.append([index, action])
        assert (total_lines, repeated) == (reference["lines"], reference["repeated"]) == (14908, 13139)
        # Keep the old cost boundary as a control. The new guard can stop early
        # only after publication of multiple overflow recovery checkpoints.
        assert reference["proposed_actions"][-1] == [194, "pause"]
        assert sum(r["tokens"]["total"] for r in rows[:194]) == reference["through_pause"] == 16984287
        assert actions == [[19, "save"], [38, "save"], [43, "save"], [57, "save"],
                           [92, "save"], [95, "pause"]]
        pause = actions[-1][0]
        assert (pause, guard.replayed, guard.recoveries) == (95, 6, 3)
        assert sum(r["tokens"]["total"] for r in rows[:pause]) == 8310799
        _verify_sections(folder, sections)
        print(f"J11 offline: {len(ids)} requests, {len(turns)} completed turns, {len(checkpoints)} recoveries, "
              f"{repeated}/{total_lines} long rows repeated, first save hint {actions[0][0]}, pause {pause}, "
              f"{len(sections)} recovered sections verified on reopen.")
