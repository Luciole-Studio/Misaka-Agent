"""Read-only, content-free request attribution from validated trace and Board evidence."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing

from misaka.config import home


def _mapping(run_id):
    if not run_id.startswith("r_"):
        return None, {}
    try:
        with closing(
            sqlite3.connect(home.path("db").as_uri() + "?mode=ro", uri=True, timeout=1)
        ) as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT limits_json FROM research_runs WHERE id=?", (run_id,)
            ).fetchone()
            if not row:
                return None, {}
            mode = json.loads(row[0]).get("mode")
            cards = {
                t: (n, kind)
                for t, n, kind in db.execute(
                    "SELECT task_id,branch_id,kind FROM research_cards WHERE run_id=?",
                    (run_id,),
                )
            }
            return mode, cards
    except (OSError, sqlite3.Error, AttributeError, ValueError, TypeError):
        return None, {}


def _exclusive(span, children):
    """Subtract the union of the portions of child intervals inside a parent."""
    if not span:
        return None
    start, stop = span
    covered = 0
    cursor = start
    for left, right in sorted(children):
        end = min(right, stop)
        covered += max(0, end - max(cursor, left))
        cursor = max(cursor, end)
    return round((stop - start - covered) / 1e6, 3)


def _group(rows):
    counts = Counter()
    for row in rows:
        counts["requests"] += 1
        counts[row["status"]] += 1
        if row["tokens"]:
            counts.update(row["tokens"])
        if row["reasoning"] is not None:
            counts["reasoning"] += row["reasoning"]
            counts["reasoning_observed"] += 1
        for key in ("sent_input", "cache_miss", "retrieval_hits", "retrieval_misses",
                    "citations", "compression_source_tokens", "estimated_cost_usd"):
            if row.get(key) is not None:
                counts[key] = counts.get(key, 0) + row[key]
                counts[key + "_observed"] = counts.get(key + "_observed", 0) + 1
        if row["exclusive_ms"] is not None:
            counts["exclusive_ms"] += row["exclusive_ms"]
            counts["timed_requests"] += 1
        counts.update(row["activity"])
    return dict(counts)


def analyze(data, by="context"):
    mode, cards = _mapping(data["run_id"])
    requests = data["usage"]["provider_confirmed"]["receipts"]
    contexts = {x["request_id"]: x for x in data["context_requests"]}
    details = defaultdict(dict)
    spans, activity = {}, defaultdict(Counter)
    children = defaultdict(list)
    for event in data["events"]:
        key = event.get("request_id")
        if not key:
            continue
        kind = event["event"]
        if kind in (
            "model_started",
            "context_publication",
            "provider_usage",
            "model_finished",
        ):
            details[key][kind] = event
        if kind == "model_finished" and event.get("duration_ms") is not None:
            end = event["at_ns"]
            spans[key] = (end - event["duration_ms"] * 1_000_000, end)
        if kind == "model_finished" and event.get("status") in (
            "length",
            "aborted",
            "error",
            "timeout",
        ):
            activity[key][event["status"]] += 1
        if kind in (
            "tool_rejected",
            "auto_retry_start",
            "provider_retry",
            "model_timeout",
            "tool_timeout",
        ):
            activity[key][kind] += 1
        if kind.startswith("context_") and kind.endswith(("_result", "_attempt")) and (
                "target_tokens" in event.get("counts", {}) or "total_timeout_ms" in event.get("counts", {})):
            details[key].setdefault("summaries", []).append(
                {
                    tag: event[tag]
                    for tag in ("status", "reason", "counts", "duration_ms")
                    if tag in event
                }
            )
        if kind == "context_progress":
            activity[key].update(event.get("counts", {}))
        if kind in ("tool_returned", "tool_failed"):
            if event.get("status") != "ok":
                activity[key]["tool_errors"] += 1
            else:
                activity[key]["successful_tools"] += 1
                label = {
                    "misaka_card_note": "notes",
                    "misaka_research_report": "report_calls",
                    "misaka_research_dispose": "dispositions",
                    "write": "writes",
                    "edit": "edits",
                    "doc_find": "lookups",
                    "doc_read": "readings",
                    "doc_verify": "quotation_checks",
                    "misaka_card_complete": "completion_calls",
                }.get(event.get("tool"))
                if label:
                    activity[key][label] += 1
    for item in requests:
        if item.get("parent_request_id") and item["request_id"] in spans:
            children[item["parent_request_id"]].append(spans[item["request_id"]])
    rows = []
    groups = defaultdict(list)
    for item in requests:
        key = item["request_id"]
        start = details[key].get("model_started", {})
        receipt = details[key].get("provider_usage", {})
        publication = details[key].get("context_publication", {})
        context = contexts.get(key, {})
        sdk = context.get("sdk_params", {})
        counts = sdk.get("counts", {})
        tokens = item.get("tokens")
        reasoning = (receipt.get("normalized") or {}).get("reasoning")
        if (
            not tokens
            or type(reasoning) is not int
            or not 0 <= reasoning <= tokens["output"]
        ):
            reasoning = None
        retrieval = item.get("retrieval") or {}
        citations = item.get("citations") or {}
        compression = item.get("compression") or {}
        card = item.get("card_id")
        node, role = cards.get(card, (None, None))
        row = {
            "request_id": key,
            "parent_request_id": item.get("parent_request_id"),
            "purpose": item["purpose"],
            "status": item["status"],
            "tokens": tokens,
            "reasoning": reasoning,
            "sent_input": item.get("sent_input"),
            "cache_miss": item.get("cache_miss"),
            "retrieval_hits": retrieval.get("hits"),
            "retrieval_misses": retrieval.get("misses"),
            "citations": citations.get("citations"),
            "compression_source_tokens": compression.get("source_tokens"),
            "estimated_cost_usd": item.get("estimated_cost_usd"),
            "mode": start.get("research_mode", mode),
            "card": card,
            "node": start.get("node_id") or node,
            "generation": start.get("generation"),
            "role": role,
            "phase": start.get("phase") or role,
            "context": sdk.get("status"),
            "first_change": counts.get("messages_first_change"),
            "changes": context.get("changes", []),
            "http_attempts": item.get("network_attempt_count", context.get("http_attempts")),
            "publication": {
                k: publication[k]
                for k in ("reason", "counts", "entry_id")
                if k in publication
            },
            "estimated_input": {
                k[4:]: v for k, v in counts.items() if k.startswith("est_")
            }
            or None,
            "thinking_control": counts.get("thinking_control"),
            "wire_reasoning_none": counts.get("wire_reasoning_none"),
            "summaries": details[key].get("summaries", []),
            "activity": dict(activity[key]),
            "inclusive_ms": details[key].get("model_finished", {}).get("duration_ms"),
            "exclusive_ms": _exclusive(spans.get(key), children[key]),
        }
        rows.append(row)
        groups[row[by] or "unknown"].append(row)
    return {
        "run_id": data["run_id"],
        "recording": data["recording"],
        "by": by,
        "totals": _group(rows),
        "groups": {k: _group(v) for k, v in sorted(groups.items())},
        "requests": rows,
        "budget": data["budget"],
        "board_incomplete": data["board_incomplete"],
    }


def write_csv(result, stream):
    """Share the JSON ledger's deduplication and unknown values. No prompts or tool arguments."""
    import csv

    fields = ("request_id", "purpose", "phase", "status", "sent_input", "cache_miss", "cache_read",
              "cache_write", "output", "reasoning", "estimated_cost_usd", "http_attempts", "inclusive_ms",
              "context", "first_change", "changes", "est_system", "est_tools", "est_user",
              "est_recent", "est_material", "est_research_task", "est_tool_results", "est_summary")
    writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    for request in result["requests"]:
        row = {key: request.get(key) for key in fields}
        row["changes"] = "|".join(request["changes"])
        for key in ("cache_read", "cache_write", "output"):
            row[key] = (request["tokens"] or {}).get(key)
        for name, value in (request["estimated_input"] or {}).items():
            if "est_" + name in fields:
                row["est_" + name] = value
        for key, value in row.items():
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                row[key] = "'" + value
        writer.writerow(row)


def render(result):
    lines = [
        f"Trace {result['run_id']} by {result['by']} ({result['recording']})",
        "Group                  Requests   Confirmed     Uncached       Cached       Output   Reasoning*      Sent In    Cache Miss   Retrieval   Citations   Compression       Cost     Missing",
    ]
    for label, stats in [*result["groups"].items(), ("Total", result["totals"])]:
        fields = (
            "requests", "total", "input", "cache_read", "output", "reasoning",
            "sent_input", "cache_miss", "retrieval_hits", "citations",
            "compression_source_tokens", "estimated_cost_usd", "missing",
        )
        values = []
        for field in fields:
            value = stats.get(field)
            if field == "estimated_cost_usd" and value is not None:
                values.append(f"${value:.6f}")
            else:
                values.append(str(value) if value is not None else "-")
        lines.append(f"{label:<22}" + "".join(v.rjust(12) for v in values))
    lines.append(
        "* Observed reasoning is included in output. Sent input includes cache reads/writes; unknown cost stays '-'. Use --json for individual receipts and estimates."
    )
    return "\n".join(lines)
