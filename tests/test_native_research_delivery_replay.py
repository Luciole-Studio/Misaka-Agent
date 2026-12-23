"""Offline end-to-end replay. Only the disposable V3 copy returns to the pre-publication state."""
import hashlib
import json
from contextlib import closing
from pathlib import Path

import pytest
import test_pilot_delivery_replay as archive

from misaka.core.documents.office import docx as reader
from misaka.core.research import bundle, drafts, report, runs, verification
from misaka.serve.wordcopy import render_docx

study = archive.study
pytestmark = pytest.mark.skipif(not archive.ONLINE or not archive.TRIALS, reason="Requires frozen V3 trial copies")


@pytest.mark.parametrize("case", archive.CASES)
def test_publish_sealed_commands_without_supplementary_calculations(study, case, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(study / "home"))
    with closing(archive._isolate(study)) as con:
        rid = archive._load(study / "summary.json")["id"]
        original = runs.artifacts(con, rid, kind="final")[-1]
        target = json.loads(original["metadata_json"])
        assert target["candidate_sha256"] == archive.CASES[case]
        # Restore only the last transition. No edits to the sealed commands, review, sources or cards.
        con.execute("UPDATE research_artifacts SET kind='prior_report' WHERE id=?", (original["id"],))
        con.execute("UPDATE research_runs SET final_artifact=NULL,status='active' WHERE id=?", (rid,))
        con.commit()
        run = runs.get(con, rid)
        assert "missing_answer" in {e["code"] for e in verification.verify(con, run, "")["issues"]}
        final = report.finalize(con, run, {}, None, review_task_id=target["review_task_id"])
        current = runs.artifact(con, final["artifact"])
        info = json.loads(current["metadata_json"])
        manifest = Path(bundle.final_bundle(con, run))
        result = runs.artifact_text(current)
        assert info["candidate_sha256"] == archive.CASES[case]
        assert info["delivered_sha256"] == current["sha256"] == drafts.digest(result)
        assert info["review_submission_id"] == target["review_submission_id"]
        assert info["quality"] == "limited" and info["restricted"]
        assert bundle.matches_delivery(run, current, info)
        checks = verification.verify(con, run)
        codes = {i["code"] for i in checks["issues"]}
        assert not {"review_changed", "bundle_changed", "final_changed", "settled_artifact_changed",
                    "reproduction_changed"} & codes
        print(case, "delivery", current["sha256"], "answer", info["answer_status"],
              "rechecked", len(info["reproductions"]), "pending", info["pending_review"],
              "quality", checks["quality"], "errors", sorted(codes))
        assert info["answer_status"] == "partial"
        pins = {f["file"]: f["sha256"] for f in archive._load(study / "sources.json")}
        for row in info["reproductions"]:
            assert row["candidate_sha256"] == archive.CASES[case]
            assert row["sources"].items() <= pins.items()
            for name, digest in row["sources"].items():
                assert hashlib.sha256((study / "project" / name).read_bytes()).hexdigest() == digest
                assert digest in manifest.read_text(encoding="utf8")
        doc = study / "report.docx"
        doc.write_bytes(render_docx(title="证据受限", body=result, sources=[], adopted=False,
                                    pending=info["limitations"], version=1))
        proof = reader.render(doc)
        expected = (["+5.441055", "+4.633339", "+13.370000", "+8.840000", "个百分点",
                     "1339724852", "1411778724", "辽宁", "广东", "现役军人"]
                    if case == "standard-07" else
                    ["+2.753606", "+2.750000", "384 家配对", "全时当量/店", "321", "319", "PA", "NJ", "77"])
        for text in (result, proof):
            assert all(value in text for value in expected)
            assert all(value not in text for value in ("21.8%", "（28%）", "不能由本数据得到"))
        assert "作者尚未采用" in proof and "待核" in proof
        if info["pending_review"]:
            assert "仍需总管裁决的意见" in proof
        print(case, "candidate", info["candidate_sha256"], "resolution_count", len(info["resolutions"]),
              "verified_values", [f"{r['value']:+.6f} {r['unit']}" for r in info["reproductions"]],
              "Word=readable", "bundle=matched", "blank=rejected", "independent_review=bound")
