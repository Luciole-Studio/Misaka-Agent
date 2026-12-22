import csv
import io

import pytest

from misaka.cli import trace
from misaka.core.research.commands import Plan
from misaka.core.runtime_trace import Scope, SessionTrace


def test_simple_assignment_needs_no_database_key():
    task = {"title": "Read", "question": "Why?", "rationale": "context", "deliverable": "notes.md",
                "assignee": "reader", "assignee_reason": "primary text"}
    plan = Plan(status="ready", tasks=[task, {**task, "local_id": "task-1"}])
    assert plan.tasks[0].local_id == "task-2"
    assert plan.tasks[1].local_id == "task-1"
    assert Plan.model_validate(plan.model_dump()) == plan
    assert Plan(status="ready", tasks=[{k:v for k,v in task.items() if k != "title"}]).tasks[0].title == "Why?"
    with pytest.raises(ValueError, match="local_id"):
        Plan(status="ready", tasks=[task], append=True)
    with pytest.raises(ValueError, match="local_id"):
        Plan(status="ready", tasks=[task, {**task, "local_id": "b", "dependencies": ["task-1"]}])


def test_basic_research_trace_without_verbose_logging(monkeypatch):
    log = []
    monkeypatch.setattr(SessionTrace, "write", lambda _, kind, **kw: log.append(kind))
    recorder = SessionTrace("s", scope=Scope("r_" + "a"*32, False))
    assert recorder.track_context
    assert SessionTrace(None, scope=Scope("r_01234abcde", False)).track_context
    assert SessionTrace(None, scope=Scope("r_" + "d"*16, False)).track_context
    recorder.observe("context_sdk_params", {"request_id": "r", "status": "append"})
    recorder.observe("context_cleaning", {"request_id": "r", "reason": "orphan"})
    recorder.observe("context_prepare", {"request_id": "r", "status": "ready"})
    assert log == ["run_started", "context_sdk_params", "context_cleaning"]
    assert not SessionTrace("s", scope=Scope("s", False)).track_context


def test_csv_export_uses_confirmed_unique_usage(tmp_path, monkeypatch, capsys):
    from misaka.cli import trace_analysis
    monkeypatch.setattr(trace_analysis, "_mapping", lambda _: (None, {}))
    def event(kind, **kw):
        return dict(event=kind, request_id="q", at_ns=123456789, **kw)
    usage = {"input": 10, "cache_read": 8, "cache_write": 2, "output": 5, "total": 25}
    events = [event("model_started", phase="plan"), event("context_sdk_params", status="append",
              counts={"est_material": 3}), event("provider_usage", status="reported", normalized=usage,
              issues=[]), event("model_finished", status="ok", duration_ms=7, http_attempts=1)]
    monkeypatch.setattr(trace, "read_trace", lambda _: (events+events, False))
    monkeypatch.setattr(trace, "_read_board", lambda _: (None, [], False))
    assert trace.run(["analyze", "fixture", "--csv"]) == 0
    [row] = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
    assert (row["sent_input"], row["cache_miss"], row["cache_read"], row["output"]) == ("20", "12", "8", "5")
    assert row["context"] == "append" and row["est_material"] == "3"
    assert row["reasoning"] == ""


def test_local_reserve_refusal_is_not_a_lost_provider_receipt(monkeypatch):
    from misaka.core.request_usage import summarize_requests
    events = []
    monkeypatch.setattr(SessionTrace, "write", lambda _, kind, **kw: events.append({"event":kind, **kw}))
    recorder = SessionTrace("s", scope=Scope("r_01234abcde", False))
    recorder.observe("model_started", {"request_id":"one"})
    recorder.observe("budget_admitted", {"request_id":"one", "status":"granted"})
    recorder.observe("study_call", {"request_id":"one", "status":"refused", "reason":"closeout_reserved"})
    recorder.observe("model_finished", {"request_id":"one", "status":"error"})
    report = summarize_requests(events, include_details=True)
    assert report["budget_refused"] == 1 and report["provider_confirmed"]["missing"] == 0
    assert report["provider_confirmed"]["receipts"][0]["status"] == "budget_refused"


def test_repeated_phase_requires_visible_same_run_and_identical_handoff():
    from misaka.core.messages import CustomMessage
    from misaka.core.platform.prompt_guard import untrusted
    from misaka.core.research import navigation, planner

    def phase(run, evidence):
        return CustomMessage(customType="research-phase", display=True, timestamp=0, details={"run_id":run},
                             content=planner.STANDARD_SYNTHESIS + untrusted("research-material-map", evidence))

    evidence = "previous evidence " * 120
    first = phase("r", evidence)
    second = phase("r", evidence)
    other = phase("s", evidence)
    changed = phase("r", evidence + " correction")
    out = navigation.compact_phases([first, second, other, changed])
    assert out[0] == first and out[2] == other and "correction" in out[3].content
    assert "Unchanged" in out[1].content and evidence not in out[1].content
    assert evidence in second.content and navigation.compact_phases([second])[0] == second
    assert navigation.compact_phases([first, second]) == out[:2]


def test_same_schema_has_same_serialization_on_provider():
    import json

    from misaka.ai.api.openai_completions import _convertTools
    from tests.test_transcript_prefix import tool
    compat = {"supportsOpenAIGrammarTools": False, "supportsStrictMode": False}
    a = tool("lookup", {"type":"object", "properties":{"x":{"type":"string", "enum":["one","two"]}}})
    b = tool("lookup", {"properties":{"x":{"enum":["one","two"], "type":"string"}}, "type":"object"})
    assert json.dumps(_convertTools([a], compat)) == json.dumps(_convertTools([b], compat))
    assert list(a.parameters) == ["type","properties"]
