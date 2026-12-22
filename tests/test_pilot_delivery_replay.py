"""Opt-in replay. Use copies of the archived files only, never open a live study database.

Set MISAKA_PILOT_ONLINE to the V3 online directory and MISAKA_PILOT_TRIALS to
research-trials. Only the selected frozen inputs are copied. The two passes
use the same frozen candidates. The second adds independent row calculations for
older records that lack declarative sample rules. No trial code or providers are run.
"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory

import pytest

from misaka.core.platform import tasks
from misaka.core.research import (
    adjudication,
    bundle,
    drafts,
    report,
    runs,
    verification,
)

ONLINE = os.environ.get("MISAKA_PILOT_ONLINE")
TRIALS = os.environ.get("MISAKA_PILOT_TRIALS")
pytestmark = pytest.mark.skipif(not ONLINE or not TRIALS, reason="Requires the frozen V3 studies and trial files")
CASES = {
    "standard-07": "f0bac42b1738b824b82065d27855e83463d70e8b7b318f85bb2ac1933c7629c8",
    "standard-08": "ca26283a3a95507b138ea47824250490a4265dfa2a8f13f75746bc3974d66579",
    "deep-09": "e4b8e6074f8460769a60134dfdf43525ac7e1df5922bf70e9ba312963f740347",
}


def _load(path):
    return json.loads(path.read_text(encoding="utf8"))


@pytest.fixture
def study(case):
    trial = Path(TRIALS) / case
    with TemporaryDirectory(prefix="delivery-") as temp:
        folder = Path(temp)
        for name in ("candidate.md", "summary.json", "settlement.json", "requests.json", "verify.json"):
            shutil.copyfile(Path(ONLINE) / "studies" / case / name, folder / name)
        shutil.copyfile(trial / "sources.json", folder / "sources.json")
        for name in ("board.db", "board.db-wal"):
            original = trial / "home" / "state" / name
            if original.exists():
                shutil.copyfile(original, folder / name)
        for name in ("sources", "nodes", "cards", "final", ".pageindex"):
            shutil.copytree(trial / "project" / name, folder / "project" / name)
        yield folder


def _isolate(tmp_path):
    project = tmp_path / "project"
    db = sqlite3.connect(tmp_path / "board.db")
    db.row_factory = tasks.Row
    old = _load(tmp_path / "summary.json")["project"]
    for table, field in (("research_runs", "workspace"), ("tasks", "workspace"),
                         ("tasks", "output_dir"), ("research_artifacts", "path")):
        db.execute(f"UPDATE {table} SET {field}=replace({field}, ?, ?)", (old, str(project)))
    db.execute("UPDATE tasks SET session_file=NULL")
    db.execute("UPDATE task_runs SET session_file=NULL")
    db.execute("UPDATE research_runs SET root_session=NULL")
    db.commit()
    for path in (project / ".pageindex").glob("*/meta.json"):
        meta = _load(path)
        meta["orig_path"] = meta["orig_path"].replace(old, str(project))
        meta["paths"] = [p.replace(old, str(project)) for p in meta["paths"] if p.startswith(old)]
        path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf8")
    return db


def _census(body, read):
    files = [f"sources/07/census-{year}.txt" for year in (2010, 2020)]
    sources = {}
    old, new = (read(name, sources) for name in files)
    denoms = [int(re.search(r"现役军人的人口\[3\]共(\d+)人", old).group(1)),
              int(re.search(r"总 计 \| (\d+)", new).group(1))]
    lines = body.splitlines()
    assert "辽宁" in lines[5] and "广东" in lines[5]
    for index, age in enumerate((60, 65)):
        counts = [int(re.search(rf"{age}岁及以上人口为(\d+)人", text).group(1)) for text in (old, new)]
        a, b = [x / n for x, n in zip(counts, denoms, strict=True)]
        result = re.findall(r"复算为 (\+\d+\.\d+) 个百分点", lines[4])[index]
        sample = f"2010 年 {counts[0]}/{denoms[0]}，2020 年 {counts[1]}/{denoms[1]}，大陆 31 个省区市和现役军人"
        yield adjudication.Reproduction(drafts.digest(body), 5, result, (b - a) * 100,
                                        f"全国 {age} 岁及以上人口比重变化", "个百分点", sample, sources)
        rows = [next(s for s in new.splitlines() if re.match(name, s)) for name in (r"辽\s*宁", r"广\s*东")]
        ln, gd = [float(row.split("|")[3 + index]) for row in rows]
        printed = re.findall(r"\*\*(\d+\.\d+)\*\*", lines[5])[index]
        yield adjudication.Reproduction(drafts.digest(body), 6, printed, ln - gd,
                                        f"2020 年 {age} 岁及以上人口比重", "个百分点",
                                        f"表 5-2，辽宁 {ln}% 减广东 {gd}%，仅作当年比较", sources)


def _employment(body, read):
    sources = {}
    book = read("sources/08/codebook.txt", sources)
    data = read("sources/08/public.dat", sources if "sources/08/public.dat" in body else {})
    fields = {name: slice(int(a) - 1, int(b)) for name, a, b in
              re.findall(r"^([A-Z_0-9]+)\s+(\d+)\s+(\d+)\s+", book, re.MULTILINE)}
    assert "1 if NJ; 0 if Pa" in book

    def fte(line, wave):
        items = [line[fields[k + wave]].strip() for k in ("EMPFT", "NMGRS", "EMPPT")]
        if "." not in items and "" not in items:
            return float(items[0]) + float(items[1]) + float(items[2]) / 2
        return None

    rows = [(int(s[fields["STATE"]]), fte(s, ""), fte(s, "2")) for s in data.splitlines() if s.strip()]
    assert len(rows) == int(re.search(r"there are (\d+) observations", book).group(1))
    # deep-09 names the TSV. Check every field against its pinned fixed-width parent
    # before relying on the derived representation and keep the original's hash in the trial.
    table = read("sources/08/public-table.txt", sources).splitlines()
    columns = table[0].split("\t")
    assert len(columns) == len(fields)
    for raw, tab in zip(data.splitlines(), table[1:], strict=True):
        assert [raw[fields[name]].strip() for name in columns] == tab.split("\t")
    lines = body.splitlines()
    for paired in (False, True):
        changes, labels = [], []
        total = 0
        for state, name in enumerate(("PA", "NJ")):
            sample = [(a, b) for g, a, b in rows if g == state and (not paired or None not in (a, b))]
            before = [a for a, _ in sample if a is not None]
            after = [b for _, b in sample if b is not None]
            total += len(before)
            changes.append(fmean(after) - fmean(before))
            labels.append(f"{name} {len(before)} 家均值 {fmean(before):.4f} → {len(after)} 家均值 {fmean(after):.4f}")
        rule = f"两期均有效的 {total} 家配对门店" if paired else "两期各取可用样本"
        sample = "，".join([rule, *labels, "全职人数加经理人数加兼职人数的一半，缺项剔除，保留原始零值"])
        if "| 口径 | PA 平均变化" in body:
            n, row = next((i, s) for i, s in enumerate(lines, 1) if s.startswith(f"| 第 {4 if paired else 3} 行："))
            printed = re.search(r"\*\*([+−-]?\d+\.\d+)\*\* \|$", row).group(1)
        else:
            n, row = next((i, s) for i, s in enumerate(lines, 1) if s.startswith("表 3 给出就业变化"))
            pattern = r"行 4.*?复算 ([+−-]?\d+\.\d+)" if paired else r"差中差 ([+−-]?\d+\.\d+)"
            printed = re.search(pattern, row).group(1)
        yield adjudication.Reproduction(drafts.digest(body), n, printed, changes[1] - changes[0],
                                        "就业变化差分（NJ 减 PA）", "全时当量/店", sample, sources)


@pytest.mark.parametrize("case", CASES)
def test_replay_frozen_study(study, case, monkeypatch):
    source = study
    assert hashlib.sha256((source / "candidate.md").read_bytes()).hexdigest() == CASES[case]
    pins = {f["file"]: f["sha256"] for f in _load(source / "sources.json")}

    def read(name, sources):
        data = (study / "project" / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == pins[name]
        sources[name] = pins[name]
        return data.decode("utf-8-sig")

    def recheck(body, checks):
        return (_census if case == "standard-07" else _employment)(body, read)

    with closing(_isolate(study)) as con:
        run = runs.get(con, _load(source / "summary.json")["id"])
        previous = runs.artifacts(con, run["id"], kind="final")[-1]
        original = json.loads(previous["metadata_json"])
        assert original["candidate_sha256"] == CASES[case]
        assert original["quality"] == "limited" and not original["resolutions"]
        before = runs.artifact_text(previous)
        draft = runs.artifact(con, original["artifact"])
        review = report.review_receipt(con, run, draft, original["review_task_id"], restore=False)
        assert review["submission_id"] == original["review_submission_id"]
        assert review["submission_id"] == next(item for item in _load(source / "settlement.json")
                                               if item["role"] == "final_review")["settled"][-1]
        candidates = [json.loads(r[0]) for r in con.execute(
            "SELECT payload_json FROM graph_journal WHERE key='final' OR key LIKE 'repair:%' ORDER BY rowid")]
        assert len(candidates) == 3
        target = candidates[-1]["target"]
        assert all(c["target"] == target for c in candidates)
        assert target["review_submission_id"] == review["submission_id"]
        assert target["sha256"] == draft["sha256"]
        monkeypatch.setattr(report, "_candidate", lambda *args, attempt, **kwargs: candidates[attempt])
        monkeypatch.setattr(runs, "record_run_action", lambda *args, **kwargs: None)
        empty = verification.verify(con, run, "")
        assert "missing_answer" in {i["code"] for i in empty["issues"]}
        for rule in (None, recheck):
            result, _, meta = report._publishable(con, run, {}, None, draft, review, target, None, recheck=rule)
            assert meta["candidate_sha256"] == CASES[case]
            assert meta["quality"] == "limited" and meta["restricted"]
            assert meta["delivered_sha256"] == drafts.digest(result)
            runs.write_text(con, run["id"], "final", "Final", runs.run_path(run, "final.md"), result,
                            metadata={**target, **meta})
            bundle.final_bundle(con, run)
            current = runs.artifacts(con, run["id"], kind="final")[-1]
            assert runs.artifact_text(current) == result and current["sha256"] == meta["delivered_sha256"]
            checked = verification.verify(con, run)
            codes = {i["code"] for i in checked["issues"]}
            print(case, "recheck" if rule else "unaltered", run["id"], review["submission_id"],
                  meta["answer_status"], "valid", len(meta["resolutions"]), "pending", meta["pending_review"],
                  "empty upstream", sum(i["scope"] == "upstream" and i["severity"] == "error"
                                        for i in empty["issues"]), "delivery", current["sha256"],
                  "reproduced", len(meta["reproductions"]), "historical", checked["quality"], sorted(codes))
            assert not {"review_changed", "bundle_changed", "final_changed", "settled_artifact_changed"} & codes
            assert len(meta["resolutions"]) + len(meta["pending_review"]) == len(review["issues"])
            if rule and case == "standard-07":
                assert len(meta["reproductions"]) == 4
                assert all(x in result for x in ["+5.441055", "+4.633339", "+13.370000", "+8.840000"])
            elif rule:
                for x in ("+2.753606", "+2.750000", "384 家配对", "全时当量/店"):
                    assert x in result and x not in before
                assert "21.8%" not in result and "（28%）" not in result and "不能由本数据得到" not in result
