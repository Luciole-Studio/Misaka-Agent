"""Read-only view of local runtime trace segments."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from contextlib import closing

from misaka.config import home
from misaka.core.request_usage import summarize_requests as _usage
from misaka.core.runtime_trace import (
    BUDGET_TOKEN_FIELDS,
    read_trace,
    trace_children,
    trace_folders,
    trace_row,
    within_trace_dir,
)

_SHA256 = re.compile(r"[a-fA-F0-9]{64}\Z")


def parser_options(parser):
    commands = parser.add_subparsers(dest="op", required=True)
    show = commands.add_parser("show", help="Show one recorded run or session")
    show.add_argument("run_id")
    show.add_argument("--json", action="store_true")
    show.add_argument("--prefix", action="store_true", help="Show per-request prefix diff attribution summary")
    analysis = commands.add_parser("analyze", help="Group confirmed usage and request changes")
    analysis.add_argument("run_id")
    analysis.add_argument("--by", choices=("card", "phase", "context"), default="context")
    output = analysis.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--csv", action="store_true", help="Export one metadata row per logical request")
    last = commands.add_parser("last", help="Show the most recently updated trace")
    last.add_argument("--prefix", action="store_true", help="Show per-request prefix diff attribution summary")


def _folder_matches_trace(folder, run_id):
    names = trace_folders(run_id)
    if folder.name in names:
        return True
    if os.name == "nt":
        for name in names:
            if folder.name.lower() == name.lower():
                try:
                    return folder.samefile(folder.with_name(name))
                except OSError:
                    return False
    return False


def _last_id():
    root = home.path("runtime_traces")
    folders, incomplete = trace_children(root)
    candidates = []
    for folder in folders:
        if not within_trace_dir(folder, root):
            incomplete = True
            continue
        try:
            if not folder.is_dir():
                continue
        except OSError:
            incomplete = True
            continue
        children, scan_incomplete = trace_children(folder)
        incomplete |= scan_incomplete
        for segment in children:
            if not segment.match("*.jsonl"):
                continue
            if not within_trace_dir(segment, folder):
                incomplete = True
                continue
            try:
                candidates.append((segment.stat().st_mtime_ns, segment))
            except OSError:
                incomplete = True
    for _, segment in sorted(candidates, reverse=True):
        last = None
        matches = {}
        try:
            with segment.open("rb") as stream:
                for line in stream:
                    row = trace_row(line)
                    if row is None:
                        incomplete = True
                        continue
                    run_id = row["run_id"]
                    if run_id not in matches:
                        matches[run_id] = _folder_matches_trace(segment.parent, run_id)
                    if matches[run_id]:
                        last = run_id
                    else:
                        incomplete = True
        except OSError:
            incomplete = True
        if last is not None:
            return last, incomplete
        incomplete = True
    return None, incomplete


def _operations(events):
    calls = {}
    for row in events:
        key = row.get("execution_id"), row.get("request_id"), row.get("call_id")
        if key[2] is None:
            continue
        match row["event"]:
            case "tool_entered" | "tool_rejected":
                # Old segments could print tool_rejected a second time after a nested result.
                calls.setdefault(key, {"execution_id": key[0], "call_id": key[2], "tool": row.get("tool"),
                                       "state": "unknown" if row["event"] == "tool_entered" else "not_executed",
                                       "request_id": key[1], "nested": bool(row.get("nested"))})
            case "tool_returned" | "tool_failed":
                item = calls.setdefault(key, {"execution_id": key[0], "call_id": key[2], "tool": row.get("tool"),
                                              "request_id": key[1], "nested": bool(row.get("nested"))})
                item.update(state="returned", status=row.get("status"))
            case "tool_receipt_saved":
                if key in calls:
                    if calls[key]["state"] != "not_executed":
                        calls[key]["state"] = "receipt_saved"
                    calls[key]["entry_id"] = row.get("entry_id")
                    calls[key]["receipt_status"] = row.get("status")
    return list(calls.values())


def _board_evidence(con, run_id):
    from misaka.core.platform.tasks import is_retry_stop

    submissions = {}
    current_links = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_cards'",
    ).fetchone()
    link_table = "research_cards" if current_links else "research_run_tasks"
    rows = con.execute(
        "SELECT e.id,e.kind,e.task_id,e.generation,e.created_at,e.payload "
        f"FROM {link_table} AS card JOIN events AS e ON e.task_id=card.task_id "
        "WHERE card.run_id=? AND e.kind IN ('submitted','research_v2_settled','gave_up') ORDER BY e.id",
        (run_id,),
    )
    for row in rows:
        try:
            payload = json.loads(row["payload"] or "{}")
        except (TypeError, ValueError, RecursionError):
            payload = None
        if not isinstance(payload, dict):
            yield None
            payload = {}
        event = {"event": row["kind"], "board_event_id": row["id"], "card_id": row["task_id"],
                 "generation": row["generation"], "created_at": row["created_at"]}
        if row["kind"] == "submitted":
            digests = payload.get("artifact_digests")
            event["artifact_hashes"] = sorted(
                value.lower() for value in digests.values() if isinstance(value, str) and _SHA256.fullmatch(value)
            ) if isinstance(digests, dict) else []
            submissions[row["id"]] = event
        elif row["kind"] == "research_v2_settled":
            submitted_id = payload.get("submitted_event")
            source = submissions.get(submitted_id) if type(submitted_id) is int else None
            if source and (source["card_id"], source["generation"]) != (event["card_id"], event["generation"]):
                source = None
            event["submission_event_id"] = source["board_event_id"] if source else None
            event["artifact_hashes"] = source["artifact_hashes"] if source else []
        else:
            reason = payload.get("reason")
            kind = payload.get("failure_kind")
            if reason == "consecutive_rate_limits":
                event["reason"] = reason
            elif is_retry_stop(kind):
                event["reason"] = kind
            else:
                continue
            for name in ("failures", "limit"):
                value = payload.get(name)
                if type(value) is int and value >= 0:
                    event[name] = value
        yield event


def _read_board(run_id):
    if not run_id.startswith("r_"):
        return None, [], False
    path = home.path("db")
    try:
        path.stat()
    except FileNotFoundError:
        return None, [], False
    except OSError:
        return None, [], True
    from misaka.core.research.usage import research_budget_summary

    evidence = []
    incomplete = False
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as con:
            con.row_factory = sqlite3.Row
            con.execute("BEGIN")
            if con.execute("SELECT 1 FROM research_runs WHERE id=?", (run_id,)).fetchone() is None:
                return None, [], False
            for event in _board_evidence(con, run_id):
                if event is None:
                    incomplete = True
                else:
                    evidence.append(event)
            return research_budget_summary(con, run_id), evidence, incomplete
    except (OSError, sqlite3.Error):
        # Older Boards may still have submissions when budget tables cannot be read.
        return None, evidence, True


def _context_requests(events, receipts):
    """One row per observed preparation or SDK payload, joined to its validated receipt."""
    rows = {}
    for event in events:
        key, kind = event.get("request_id"), event["event"]
        if not key:
            continue
        if kind.startswith("context_"):
            row = rows.setdefault(key, {"request_id": key, "sdk_submissions": 0, "http_attempts": None})
            if kind == "context_prepare":
                row["prepare"] = event.get("status")
            elif kind == "context_preflight":
                row["preflight"] = event.get("status")
                row["candidate_tokens"] = (event.get("counts") or {}).get("candidate_tokens")
            elif kind == "context_source":
                row["objective_entry"] = event.get("entry_id")
                if event.get("reason") == "objective_changed":
                    row.setdefault("changes", []).append("objective_changed")
            elif kind == "context_publication":
                row["published_entry"] = event.get("entry_id")
                if event.get("reason"):
                    row.setdefault("changes", []).append(event["reason"])
            elif kind.endswith(("_attempt", "_result")):
                field = kind.removeprefix("context_") + "s"
                row.setdefault(field, []).append({k: event[k] for k in
                    ("status", "duration_ms", "counts", "parent_request_id") if k in event})
            elif kind == "context_cleaning":
                row.setdefault("repairs", []).append({"reason": event.get("reason"), "counts": event.get("counts", {})})
            elif kind == "context_sdk_params":
                row["sdk_params"] = {field: event[field] for field in ("status", "previous_request_id", "counts", "duration_ms")
                                     if field in event}
            elif kind == "context_sdk_submit":
                row["sdk_submissions"] += 1
        elif key in rows:
            row = rows[key]
            if kind == "http_observable":
                row["http_attempts"] = row["http_attempts"] or 0
            elif kind == "http_attempt":
                row["http_attempts"] = (row["http_attempts"] or 0) + 1
            elif kind == "model_finished" and event.get("http_attempts") is not None:
                row["http_attempts"] = event["http_attempts"]
    for receipt in receipts:
        if (row := rows.get(receipt["request_id"])) is not None:
            row["usage"] = receipt
    for row in rows.values():
        # Only Chat Completions currently captures final SDK parameters. Distinguish
        # absent instrumentation from a request stopped before reaching a provider.
        params = row.get("sdk_params", {})
        status = params.get("status")
        counts = params.get("counts") or {}
        changes = row.setdefault("changes", [])
        if status and status != "unavailable":
            row["coverage"] = "sdk_params"
        elif row.get("prepare") in {"error", "aborted"} and not row["sdk_submissions"]:
            row["coverage"] = "preparation_only"
        else:
            row["coverage"] = "partial"
            if not row["sdk_submissions"]:
                row["sdk_submissions"] = None
        if status in {"append", "branch_changed", "route_changed", "changed"}:
            changes.append("model_changed" if counts.get("model_changed") else status)
        for key in ("tools_content_changed", "tools_reordered", "tools_key_order_only",
                    "payload_hook_changed", "options_changed"):
            if counts.get(key):
                changes.append({"tools_content_changed": "tools_changed",
                                "payload_hook_changed": "payload_hook"}.get(key, key))
        if "system_first_change" in counts:
            changes.append("system_changed")
        changes.extend(repair["reason"] for repair in row.get("repairs", ()) if repair.get("reason"))
        row["changes"] = list(dict.fromkeys(changes))
    return list(rows.values())


def report(run_id):
    events, incomplete = read_trace(run_id)
    budget, board_events, board_incomplete = _read_board(run_id)
    usage = _usage(events, include_details=True)
    return {"run_id": run_id, "recording": "incomplete" if incomplete else "present" if events else "unavailable",
            "events": events, "operations": _operations(events), "usage": usage, "budget": budget,
            "context_requests": _context_requests(events, usage["provider_confirmed"]["receipts"]),
            "context_events": [ev for ev in events if ev["event"].startswith("context_") and not ev.get("request_id")],
            "board_events": board_events, "board_incomplete": board_incomplete}


def run(argv):
    parser = argparse.ArgumentParser(prog="misaka trace", description=__doc__)
    parser_options(parser)
    args = parser.parse_args(argv)
    if args.op == "last":
        run_id, incomplete = _last_id()
        if incomplete:
            print("Runtime trace inventory incomplete.")
    else:
        run_id, incomplete = args.run_id, False
    if run_id is None:
        print("No readable runtime trace records found." if incomplete else "No runtime trace records found.")
        return 0
    try:
        data = report(run_id)
    except ValueError as error:
        parser.error(str(error))
    if args.op == "analyze":
        from misaka.cli.trace_analysis import analyze, render
        result = analyze(data, args.by)
        if args.csv:
            import sys

            from misaka.cli.trace_analysis import write_csv
            write_csv(result, sys.stdout)
            return 0
        print(json.dumps(result, ensure_ascii=True) if args.json else render(result))
        return 0
    if getattr(args, "json", False):
        print(json.dumps(data, ensure_ascii=True))
        return 0
    if getattr(args, "prefix", False):
        diffs = [ev for ev in data["events"] if ev.get("event") == "context_prefix_diff"]
        print(f"Prefix attribution for {run_id} ({len(diffs)} requests)")
        if not diffs:
            print("  No context_prefix_diff records found for this trace.")
            return 0
        for idx, ev in enumerate(diffs, 1):
            counts = ev.get("counts") or {}
            preserved = counts.get("preserved_prefix_messages", 0)
            total = counts.get("total_messages", 0)
            changed_at = counts.get("first_changed_index")
            loc = f" section={ev.get('reason')}" + (f" index={changed_at}" if changed_at is not None else "")
            print(f"  #{idx} {ev.get('status', 'unknown')} ({preserved}/{total} msgs preserved){loc}")
        return 0
    print(f"Runtime trace {run_id} ({data['recording']})")
    if data["recording"] == "unavailable":
        print("No runtime-event records for this ID. Older sessions may have only conversation history or Board records.")
    else:
        confirmed = (data.get("usage") or {}).get("provider_confirmed") or {}
        reqs = confirmed.get("requests", 0)
        tokens = confirmed.get("tokens", 0)
        sent_in = confirmed.get("sent_input", 0)
        cache_miss = confirmed.get("cache_miss", 0)
        cache_read = max(0, sent_in - cache_miss)
        cache_rate = f"{(cache_read / sent_in) * 100:.1f}%" if sent_in > 0 else "—"
        diffs = [ev for ev in data["events"] if ev.get("event") == "context_prefix_diff"]
        drift = sum(1 for ev in diffs if ev.get("status") not in ("first_request", "append_only"))
        retries = sum(1 for ev in data["events"] if ev.get("event") == "model_retry")
        print(
            f"摘要：已确认 {reqs} 次请求 · 合计 {tokens:,} tokens · 缓存命中率 {cache_rate}"
            f" · 前缀变动 {drift}/{len(diffs)} 次 · 重试 {retries} 次"
        )
        print(json.dumps(data["usage"], ensure_ascii=True))
    if data["board_incomplete"]:
        print("Research Board evidence incomplete.")
    if data["budget"] is not None:
        print("Research budget", json.dumps(data["budget"], ensure_ascii=True))
    if data["board_events"]:
        print("Research Board evidence")
        for event in data["board_events"]:
            print(" ", json.dumps(event, ensure_ascii=True))
    for event in data["events"]:
        fields = ("tool", "status", "reason", "status_code", "attempt", "retry_number", "duration_ms", "delay_ms",
                  "retry_source", "failure_count", "issues", "call_id", "request_id", "card_id", "entry_id",
                  "budget_scope", *BUDGET_TOKEN_FIELDS, "budget_leased")
        details = " ".join(f"{key}={event[key]}" for key in fields if event.get(key) is not None)
        print(f"  {event['at_ns']} {event['event']} {details}".rstrip())
    for operation in data["operations"]:
        if operation["state"] == "unknown" or (operation["state"] == "returned" and not operation.get("nested")):
            print(f"  {operation['state']}: {operation['tool']} {operation['call_id']}")
    return 0
