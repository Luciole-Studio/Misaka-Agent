"""Resume an older run interrupted after saving the final file and before marking the run done."""
import json
from contextlib import closing
from pathlib import Path

import pytest
import test_research_node_routine
from test_research_long_artifacts import _reviewed

from misaka.core.platform import tasks
from misaka.core.research import report, runs

lab = test_research_node_routine.lab


def _legacy(lab, **changes):
    con, run = lab.con, lab.run
    tid, redeclare = _reviewed(lab)
    draft = report._checkpoint(con, run, "draft")
    metadata = {"artifact": draft["id"], "sha256": draft["sha256"], "review_task_id": tid,
                "review_generation": 1, **changes}
    text = "Original adjudication of the independent review."
    runs.record_run_action(con, run, "final", {"markdown": text},
                           session_file=run["root_session"], tool_call_id="legacy")
    final = report._save(con, run, "final", text + "\n", **metadata)
    return tid, redeclare, final


def _resume(lab, tid):
    with closing(tasks.connect(str(lab.tmp / "board.db"))) as con:
        run = runs.get(con, lab.run["id"])
        assert run["status"] != "done"
        return report.finalize(con, run, {}, object(), review_task_id=tid)


def test_legacy_final_on_disk_survives_restart_without_rewriting_the_receipts(lab):
    tid, _, final = _legacy(lab)
    before = runs.action(lab.con, lab.run["id"], lab.root["id"], "final")
    result = _resume(lab, tid)
    assert result["artifact"] == final["id"]
    assert result["content"] == before["payload"]["markdown"] + "\n"
    assert dict(runs.artifact(lab.con, final["id"])) == dict(final)
    assert runs.action(lab.con, lab.run["id"], lab.root["id"], "final") == before
    assert "review_submission_id" not in json.loads(final["metadata_json"])


def test_a_second_submission_in_the_same_generation_makes_a_legacy_final_ambiguous(lab):
    tid, redeclare, final = _legacy(lab)
    redeclare()
    with pytest.raises(ValueError, match="different review"):
        _resume(lab, tid)
    assert dict(runs.artifact(lab.con, final["id"])) == dict(final)


@pytest.mark.parametrize("changes", [
    {"review_generation": 2}, {"review_task_id": "other"}, {"artifact": "other"},
    {"sha256": "other"}, {"review_submission_id": -1},
])
def test_a_unique_submission_does_not_override_a_recorded_mismatch(lab, changes):
    tid, _, _ = _legacy(lab, **changes)
    with pytest.raises(ValueError, match="different review"):
        _resume(lab, tid)


@pytest.mark.parametrize("kind", ["final", "critique", "settlement"])
def test_legacy_recovery_requires_intact_files_and_matching_settlement(lab, kind):
    tid, _, final = _legacy(lab)
    if kind == "settlement":
        tasks.add_event(lab.con, tid, "research_v2_settled", {"submitted_event": -1}, generation=1)
    else:
        path = Path(final["path"]) if kind == "final" else Path(tasks.get(lab.con, tid)["output_dir"], "critique.md")
        path.write_text("Changed after registration", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        _resume(lab, tid)
