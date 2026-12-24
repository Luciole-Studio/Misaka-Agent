from misaka.cli.goal import Client, describe
from misaka.serve import study_usage


def test_native_unknown_reservation_never_counts_as_a_receipt(monkeypatch):
    rows = [
        {"event": "provider_usage", "request_id": "a", "status": "reported", "normalized": {
            "input": 7, "output": 8, "cache_read": 10, "cache_write": 1, "total": 26, "reasoning": 5,
        }},
        {"event": "budget_admitted", "request_id": "b", "budget_granted": 55},
        {"event": "provider_usage", "request_id": "b", "status": "missing"},
    ]
    monkeypatch.setattr(study_usage, "read_trace", lambda *args, **kwargs: (rows, False))
    budget = {"used": 81, "calls": {"confirmed": 1, "unknown": 1, "inFlight": 0}}
    for _ in range(2):
        result = study_usage.native_usage("r_abc", budget)
        assert result["total"] == 26 and result["held"] == 55 and result["unknown"] == 1
        assert result["input"] == 18 and result["output"] == 8 and result["cacheRead"] == 10
        assert result["reasoning"] == 5 and result["estimatedCostUsd"] is None
        rows.append({"event": "budget_unconfirmed", "request_id": "b", "budget_held": 55})
    assert budget["used"] == 81
    text = describe({"manuscript": {"usage": result, "body": "研究正文", "number": 1}})
    assert "已确认 26" in text and "暂留额度 55" in text and "81" not in text


def test_legacy_partial_cost_and_missing_detail():
    result = study_usage.desk_usage([
        {"status": "completed", "tokens": 12},
        {"status": "completed", "tokens": 3, "contextUsage": {
            "reportedTotal": 3, "sentInput": 2, "reportedOutput": 1, "estimatedCostUsd": .05,
        }},
        {"status": "unknown"}, {"status": "reserved"}, {"status": "unsent"},
    ])
    assert result["total"] == 15 and result["confirmed"] == 2
    assert result["unknown"] == result["inFlight"] == 1
    assert result["input"] is result["estimatedCostUsd"] is result["reasoning"] is None


def test_cli_reads_authorized_preview_and_keeps_author_choice_distinct():
    client = Client.__new__(Client)
    client.workspace = "w"
    run = {"id": "r", "goalId": "g", "status": "running", "workingText": "总管草稿",
           "receipts": [{"kind": "final", "partialText": "未经复查的旧片段"}]}
    client.request = lambda _path: {"runs": [run]}
    item = {"id": "g"}
    assert client.manuscript(item, "r")["manuscript"]["body"] == "总管草稿"
    run.pop("workingText")
    assert client.manuscript(item, "r")["manuscript"]["body"] == ""
    run.update(status="limited", adopted=1, versions=[
        {"body": "作者采用", "number": 1, "pending": ["待核"]},
        {"body": "新版本", "number": 2, "pending": []},
    ])
    assert client.manuscript(item, "r")["manuscript"]["body"] == "作者采用"
    assert client.manuscript(item, "r", edition=2)["manuscript"]["body"] == "新版本"


def test_native_usage_projects_prefix_attribution_without_plaintext(monkeypatch):
    rows = [
        {"event": "provider_usage", "request_id": "r1", "status": "reported", "normalized": {
            "input": 100, "output": 20, "cache_read": 80, "cache_write": 0, "total": 120, "reasoning": 0,
        }},
        {"event": "context_prefix_diff", "status": "first_request", "reason": "none",
         "counts": {"preserved_prefix_messages": 0, "total_messages": 2}},
        {"event": "context_prefix_diff", "status": "append_only", "reason": "none",
         "counts": {"preserved_prefix_messages": 2, "total_messages": 4}},
        {"event": "context_prefix_diff", "status": "system_changed", "reason": "system",
         "counts": {"preserved_prefix_messages": 0, "total_messages": 5, "first_changed_index": 0},
         "secret_prompt": "SHOULD_NOT_LEAK"},
    ]
    monkeypatch.setattr(study_usage, "read_trace", lambda *args, **kwargs: (rows, False))
    result = study_usage.native_usage("r_prefix", {"used": 120, "calls": {"confirmed": 1, "unknown": 0, "inFlight": 0}})
    prefix = result["prefixAttribution"]
    assert prefix["total"] == 3
    assert prefix["appendOnly"] == 1
    assert prefix["changed"] == 1
    assert len(prefix["recent"]) == 3
    assert prefix["recent"][-1] == {
        "kind": "system_changed",
        "section": "system",
        "index": 0,
        "preserved": 0,
        "total": 5,
    }
    assert "SHOULD_NOT_LEAK" not in str(prefix)
