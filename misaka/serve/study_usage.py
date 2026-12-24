"""Read-only usage projections. Accounting limits remain in the budget ledger."""
from __future__ import annotations

from misaka.core.request_usage import REQUEST_EVENTS, summarize_requests
from misaka.core.runtime_trace import read_trace, valid_id


def _prefix_attribution(rows):
    """Build a lightweight A4 prefix-diff summary using hashes/counts/kinds only (never prompt text)."""
    diffs = [r for r in rows if r.get("event") == "context_prefix_diff"]
    if not diffs:
        return None
    append_only = sum(1 for r in diffs if r.get("status") == "append_only")
    changed = sum(1 for r in diffs if r.get("status") not in ("first_request", "append_only"))
    recent = []
    for ev in diffs[-5:]:
        counts = ev.get("counts") if isinstance(ev.get("counts"), dict) else {}
        idx = counts.get("first_changed_index")
        preserved = counts.get("preserved_prefix_messages")
        total_msgs = counts.get("total_messages")
        recent.append({
            "kind": str(ev.get("status") or "unknown"),
            "section": str(ev.get("reason") or "none"),
            "index": idx if type(idx) is int else None,
            "preserved": preserved if type(preserved) is int else 0,
            "total": total_msgs if type(total_msgs) is int else 0,
        })
    return {
        "total": len(diffs),
        "appendOnly": append_only,
        "changed": changed,
        "recent": recent,
    }


def native_usage(run_id, budget):
    """Count provider receipts once. A conservative reservation is never a receipt."""
    if not valid_id(run_id):
        return None
    rows, incomplete = read_trace(
        run_id,
        kinds=REQUEST_EVENTS | {"budget_admitted", "budget_unconfirmed", "context_prefix_diff"},
    )
    calls = budget.get("calls") or {}
    if not rows and not calls:
        return None
    confirmed = summarize_requests(rows, include_details=True)["provider_confirmed"]
    requests = confirmed["requests"]
    inflight = calls.get("inFlight", 0)
    unknown = max(calls.get("unknown", 0), confirmed["missing"] + confirmed["partial"]
                  + confirmed["conflicting"] - inflight, calls.get("confirmed", 0) - requests + calls.get("unknown", 0))
    missing = {r["request_id"] for r in confirmed["receipts"]
               if r["status"] in ("missing", "partial", "conflicting")}
    holds = {r["request_id"]: r["budget_held"] for r in rows if r["event"] == "budget_unconfirmed"
             and r.get("request_id") in missing and type(r.get("budget_held")) is int}
    held = sum(holds.values()) if len(holds) == unknown else None
    # Early traces recorded admissions only. Infer the hold solely when the
    # missing requests, granted amounts and final ledger reconcile exactly.
    if held is None and not inflight and not incomplete and len(missing) == unknown == calls.get("unknown"):
        grants = {r["request_id"]: r["budget_granted"] for r in rows if r["event"] == "budget_admitted"
                  and r.get("request_id") in missing and type(r.get("budget_granted")) is int}
        if len(grants) == unknown and sum(grants.values()) + confirmed["tokens"] == budget.get("used"):
            held = sum(grants.values())
    total = confirmed["tokens"] if requests else None
    result = {
        "confirmed": requests, "total": total, "input": confirmed["sent_input"] if requests else None,
        "output": total - confirmed["sent_input"] if requests else None,
        "cacheRead": confirmed["sent_input"] - confirmed["cache_miss"] if requests else None,
        "reasoning": confirmed["reasoning"] if requests and not confirmed["reasoning_missing"] else None,
        "estimatedCostUsd": confirmed["estimated_cost_usd"] if not confirmed["unpriced_requests"] else None,
        "unknown": unknown, "held": held, "inFlight": inflight,
        "incomplete": incomplete or calls.get("confirmed", 0) > requests,
    }
    prefix = _prefix_attribution(rows)
    if prefix is not None:
        result["prefixAttribution"] = prefix
    return result


def desk_usage(receipts):
    """Old receipts with totals alone must not suggest zero reasoning or cache hits."""
    completed = [r for r in receipts if r.get("status") == "completed"]
    reported = []
    for receipt in completed:
        usage = receipt.get("contextUsage") or {}
        total = usage.get("reportedTotal", receipt.get("tokens"))
        if type(total) is int and total > 0 and receipt.get("tokens") in (None, total):
            reported.append({**usage, "reportedTotal": total})

    def count(field):
        values = [row.get(field) for row in reported]
        if values and all(type(v) in (int, float) and v >= 0 for v in values):
            return sum(values)
        return None

    return {
        "confirmed": len(reported), "total": count("reportedTotal"), "input": count("sentInput"),
        "output": count("reportedOutput"), "cacheRead": count("reportedCacheRead"),
        "reasoning": count("reportedReasoning"), "estimatedCostUsd": count("estimatedCostUsd"),
        "unknown": sum(r.get("status") == "unknown" for r in receipts) + len(completed) - len(reported),
        "inFlight": sum(r.get("status") == "reserved" for r in receipts), "held": None,
        "incomplete": False,
    }
