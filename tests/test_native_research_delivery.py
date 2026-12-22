"""Run the same publication checks on new data, including errors unrelated to the answer."""
import errno
import json

import pytest
import test_pilot_progress as readers
import test_research_verification as evidence

from misaka.core.research import (
    adjudication,
    bundle,
    ledger,
    planner,
    report,
    runs,
    verification,
)
from misaka.core.research.progress import DraftReads

trial = evidence.trial
declare = evidence.declare


def test_windows_refused_link_is_copied_without_replacing_existing_file(tmp_path, monkeypatch):
    def refused(*args):
        exc = PermissionError(errno.EACCES, "links disabled")
        exc.winerror = 5
        raise exc

    source = tmp_path / "a"
    copy = tmp_path / "b"
    source.write_bytes(b"old")
    monkeypatch.setattr(bundle.os, "link", refused)
    assert bundle.place(source, copy)
    source.write_bytes(b"new")
    with pytest.raises(FileExistsError):
        bundle.place(source, copy)
    assert copy.read_bytes() == b"old"


@pytest.mark.parametrize("body", [
    "来源，仅供核查。\n- `sources/册/调查.txt`",
    "## 附录\n1. [原始数据](sources/册/调查.txt)\n2. [表](sources/册/调查2.txt)",
    "## 参考资料\n- https://example.org/reports/1。\n- `sources/册/input.txt`，第 5 页。",
    "## 评审意见与处置\n1. 据原件保留旧结论。",
])
def test_materials_and_receipts_are_not_an_answer(body):
    assert not verification.has_answer(body)


def _finish(trial, monkeypatch, body):
    con, run, _, _ = trial
    with monkeypatch.context() as patches:
        patches.setattr(report, "review_risks", lambda *_: [])
        patches.setattr(runs, "artifact_text", lambda _: body)
        patches.setattr(report, "_candidate", lambda *a, **kw: {"markdown": body})
        patches.setattr(runs, "record_run_action", lambda *a, **kw: None)
        result, _, info = report._publishable(con, run, {}, None, {}, None, {}, None)
    runs.write_text(con, run["id"], "final", "Final", runs.run_path(run, "final.md"), result, metadata=info)
    bundle.final_bundle(con, run)
    historical = verification.verify(con, run)
    assert not {"bundle_changed", "final_changed", "review_changed"} & {x["code"] for x in historical["issues"]}
    return result, info, historical


def test_no_candidate_no_accidental_promotion_of_upstream_numbers(trial, monkeypatch):
    _, _, _, root = trial
    (root / "raw.csv").write_text("amount\n4\n6\n")
    declare(trial, [{"text": "Mean amount", "claim_type": "calculation", "source_file": "sources/册/raw.csv",
                     "unit": "元", "calculation": {"op": "mean", "field": "amount", "expected": 5}}])
    for body in ("", "`sources/册/raw.csv`"):
        result, info, actual = _finish(trial, monkeypatch, body)
        assert info["answer_status"] == "missing"
        assert "5 元" not in result
        assert "missing_answer" in {i["code"] for i in actual["issues"]}


def test_review_starts_with_bounded_catalog_and_late_counterevidence(trial):
    con, run, _, root = trial
    (root / "raw.txt").write_text("counterexample\n")
    declare(trial, [{"text": f"Candidate {i} " + "x" * 800, "source_file": "sources/册/raw.txt",
                     "quote": "counterexample"} for i in range(90)] + [
        {"text": "Scope excludes one group", "source_file": "sources/册/raw.txt#L1",
         "risks": ["Missing unregistered readers"]}])
    fid = ledger.findings(con, run["id"])[-1]["id"]
    text = planner.evidence_block(con, run, runs.root(con, run["id"]))
    assert len(text) < 5000 and "evidence-ledger" not in text
    assert "Missing unregistered readers" in text and fid in text
    assert "misaka_research_view" in text and "finding_id" in text and "offset" in text
    assert verification.finding_detail(con, run, fid)["claims"][0]["check"] == "lines_exist"


@pytest.mark.parametrize("name,args", [
    ("misaka_research_report", {"read_base_line": 2}),
    ("misaka_research_report", {"read_base_line": 2, "markdown": None, "edits": None, "final": False}),
    ("misaka_research_view", {"view": "findings", "finding_id": "f_a"}),
    ("doc_find", {"query": "denominator"}),
])
def test_repeated_readonly_lookups_eventually_pause(name, args):
    guard = DraftReads()
    actions = []
    for i in range(21):
        if step := guard.observe(readers._turn(i, "Same result.", name=name, args=args)):
            actions.append(step)
    assert actions == ["save", "change", "pause"]


def test_repeated_reads_do_not_hide_a_fresh_result():
    guard = DraftReads()
    for i in range(20):
        assert guard.observe(readers._turn(i, "Repeated passage.", name="doc_find", args={"query": "balance"})) != "pause"
    assert guard.observe(readers._turn(20, "New result −4", name="doc_find", args={"query": "balance"})) is None
    assert guard.progress.stalled == 0


def _pin_inputs(trial, files):
    _, _, _, root = trial
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf8")
        declare(trial, [{"text": f"Declared {name}", "source_file": f"sources/册/{name}"}])
    declare(trial, [{"text": "Another card's bad citation", "source_file": "sources/册/" + next(iter(files)),
                     "quote": "This quote is absent from the original."}])
    return "\n".join(f"`sources/册/{name}`" for name in files) + "\n"


def test_recover_published_rates_but_never_relabel_or_substitute_a_denominator(trial, monkeypatch):
    body = _pin_inputs(trial, {
        "first.txt": "2001 年\n登记户共2500户。\n借阅户为1250户，占50.00%。\n",
        "second.txt": "2003 年\n登记户共4000户。\n借阅户为1200户，占30.00%。\n"
                      "单位：%\n地区 | 借阅户 | 退订户\n甲区 | 30.00 | 1.80\n乙区 | 38.00 | 2.40\n",
    }) + (
        "| 年份 | 指标 | 分子 | 分母 | 比重（%） | 复算百分点差 |\n"
        "|---|---|---|---|---|---|\n"
        '| 2001 | 借阅户 | 1250 | 2500；"登记户" | 50.00 | 基期 |\n'
        "| 2003 | 借阅户 | 1200 | 4000 | 30.00 | −20.00 |\n"
        "甲区减乙区：借阅户 30.00−38.00＝−8.00 个百分点。\n"
    )
    result, info, _ = _finish(trial, monkeypatch, body)
    assert "−20.00" not in result and "-20.000000 个百分点" in result and "-8.000000 个百分点" in result
    assert "2001" in result and "2003" in result and "登记户" in result
    assert info["answer_status"] == "partial"
    for bad in (body.replace("4000", "4040"), body.replace("−20.00", "+20.00"),
                body.replace("借阅户", "另一个指标")):
        result, _, _ = _finish(trial, monkeypatch, bad)
        assert "-20.000000" not in result
    result, _, _ = _finish(trial, monkeypatch, body.replace("甲区减乙区", "乙区减甲区"))
    assert "-8.000000" not in result


def test_recover_reported_panel_by_explicit_formula_and_distinct_samples(trial, monkeypatch):
    body = _pin_inputs(trial, {
        "study.txt": "GROUP 1 1 1.0  1 if UP; 0 if DN\nA 3 3\nB 5 5\nA2 7 7\nB2 9 9\n",
        "study.tsv": "GROUP\tA\tB\tA2\tB2\n0\t2\t4\t2\t4\n0\t1\t0\t1\t0\n1\t3\t4\t2\t4\n"
                     "1\t7\t4\t5\t4\n1\t9\t0\t.\t0\n",
    }) + (
        "Score = A + 0.25 × B\n"
        "| 口径 | DN 平均变化 | N | UP 平均变化 | N | 差分 UP−DN |\n"
        "|---|---|---|---|---|---|\n"
        "| 各期全部可用观测 | 0.00 | 2/2 | −2.50 | 3/2 | −2.500 |\n"
        "| 两期均有效 | 0.00 | 2 | −1.50 | 2 | −1.500 |\n"
    )
    result, info, _ = _finish(trial, monkeypatch, body)
    assert "-2.500000 Score" in result and "-1.500000 Score" in result
    assert len(info["reproductions"]) == 2
    assert "UP" in result and "DN" in result and "0.25" in result
    assert "GROUP=1" in result and "GROUP=0" in result
    for bad in (body.replace("UP−DN", "DN−UP"), body.replace("A + 0.25 × B", "unknown()"),
                body.replace("GROUP", "else").replace("−2.500", "+2.500").replace("−1.500", "+1.500")):
        result, info, _ = _finish(trial, monkeypatch, bad)
        assert not info["reproductions"]
    result, info, _ = _finish(trial, monkeypatch, body.replace("3/2", "2/3"))
    assert len(info["reproductions"]) == 1 and "-2.500000" not in result
    # Never quietly downgrade a report that cites a missing fixed-width parent.
    result, info, _ = _finish(trial, monkeypatch, body + "\n`sources/册/missing.dat`\n")
    assert not info["reproductions"]
    (trial[3] / "study.tsv").write_text("changed")
    result, info, _ = _finish(trial, monkeypatch, body)
    assert not info["reproductions"]


def test_decimal_tolerance_is_inclusive_without_extra_epsilon(trial):
    con, run, _, _ = trial
    declare(trial, [{"text": f"Comparison at tolerance {tol}",
                     "calculation": {"op": "difference", "values": [11.4, 14.3],
                                     "expected": -2.89, "tolerance": tol}}
                    for tol in (0.01, 0.009999999)])
    values = verification.verify(con, run, "Pending.")["calculations"]
    assert [r["status"] for r in values] == ["matched", "mismatch"]


def test_synthesis_and_repairs_reopen_large_records_by_number(trial):
    con, run, task, root = trial
    (root / "jobs.csv").write_text("hours\n2\n6\n")
    declare(trial, [{"text": f"Result {i} " + "very long " * 80,
                     "source_file": "sources/册/jobs.csv", "unit": "小时",
                     "calculation": {"op": "mean", "field": "hours", "expected": 4},
                     "risks": ["Missing weekend hours"] if i == 42 else []} for i in range(60)])
    record, = planner.task_sources(con, run, [task])
    assert "Missing weekend hours" in str(record)
    assert len(str(record)) < 6000 and "finding_id" in str(record)
    checks = verification.verify(con, run, "Mean 4 小时.")
    assert len(str(report._context(checks))) < 5000


def test_dropping_a_checked_figure_or_its_unit_reopens_only_that_item(trial):
    con, run, _, root = trial
    (root / "jobs.csv").write_text("hours\n2\n6\n")
    declare(trial, [{"text": "Hours worked", "source_file": "sources/册/jobs.csv", "unit": "小时",
                     "calculation": {"op": "mean", "field": "hours", "expected": 4}}])
    first = "两次记录，均值为 4 小时。"
    for later in ("两次记录。", "两次记录，均值为 4 人。", "两次记录，均值为 −4 小时。"):
        errors = adjudication.problems(first, later, None, [], verification.verify(con, run, later))
        gap, = [e for e in errors if e["code"] == "missing_result"]
        assert gap["owner"] == "coordinator" and gap["finding_id"]
    assert not adjudication.problems(first, "两次记录的平均时间是 4 小时。", None, [],
                                     verification.verify(con, run, first))


@pytest.mark.parametrize("unit,mean,limit,reworded", [
    ("小时", "两次记录的均值为 4 小时。", "另行规定的上限是 4 小时。", "平均时长为 **4 小时**。"),
    ("hours", "Mean time was 4 hours, ", "the upper limit was 4 hours.", "On average it took 4 hours."),
])
def test_same_value_in_a_limit_does_not_preserve_the_mean(trial, unit, mean, limit, reworded):
    con, run, _, root = trial
    (root / "jobs.csv").write_text("hours\n2\n6\n")
    declare(trial, [{"text": "Hours worked", "source_file": "sources/册/jobs.csv", "unit": unit,
                     "calculation": {"op": "mean", "field": "hours", "expected": 4}}])
    original = mean + limit
    checks = verification.verify(con, run, limit)
    gap, = adjudication.problems(original, limit, None, [], checks)
    assert gap["code"] == "missing_result" and gap["finding_id"] == checks["calculations"][0]["finding_id"]
    for supported in (mean, reworded, limit + "\n" + reworded):
        assert not adjudication.problems(original, supported, None, [], verification.verify(con, run, supported))


def test_failed_upstream_arithmetic_and_sources_go_to_their_cards(trial, monkeypatch):
    _, _, task, root = trial
    (root / "jobs.csv").write_text("hours\n2\n6\n")
    declare(trial, [{"text": "Hours worked", "source_file": "sources/册/jobs.csv", "unit": "小时",
                     "calculation": {"op": "mean", "field": "hours", "expected": 19}},
                    {"text": "Missing record", "source_file": "sources/册/jobs.csv", "quote": "not there"}])
    result, info, _ = _finish(trial, monkeypatch, "Hours unknown.")
    assert info["repairs"] == 0
    assert {(e["owner"], e["task_id"]) for e in info["errors"]} == {
        ("calculator", task["id"]), ("source", task["id"])}
    assert "交原任务卡复算" in result and "交资料负责人复核" in result
    assert "19 小时" not in result


def test_reverify_refuses_an_altered_reproduction_receipt(trial, monkeypatch):
    con, run, _, _ = trial
    body = _pin_inputs(trial, {
        "groups.txt": "单位：%\n地区 | 退订\n东区 | 11.02\n西区 | 22.12\n",
    }) + "东区减西区：退订 11.02−22.12＝−11.10 个百分点。\n"
    result, info, _ = _finish(trial, monkeypatch, body)
    assert "-11.100000 个百分点" in result
    current = runs.artifacts(con, run["id"], kind="final")[-1]
    for change in ({"value": -1.1}, {"candidate_sha256": "a" * 64}, {"sources": {}}, {"printed": "-1.10"}):
        changed = {**info, "reproductions": [{**info["reproductions"][0], **change}]}
        con.execute("UPDATE research_artifacts SET metadata_json=? WHERE id=?",
                    (json.dumps(changed), current["id"]))
        issues = verification.verify(con, run)["issues"]
        assert "reproduction_changed" in {i["code"] for i in issues}


def test_restricted_delivery_keeps_late_sourced_counterevidence(trial, monkeypatch):
    _, _, _, root = trial
    text = [f"Result {index} appears in the survey." for index in range(16)]
    text.append("Residents without an address were excluded.")
    (root / "survey.txt").write_text("\n".join(text), encoding="utf8")
    declare(trial, [{"text": quote, "source_file": "sources/册/survey.txt", "quote": quote,
                     "risks": ["selection"] if index == 16 else []} for index, quote in enumerate(text)])
    declare(trial, [{"text": "Unsupported", "source_file": "sources/册/survey.txt", "quote": "absent"}])
    result, _, _ = _finish(trial, monkeypatch, "Survey results require care.")
    assert text[-1] in result
    assert result.count("> Result ") <= 11
