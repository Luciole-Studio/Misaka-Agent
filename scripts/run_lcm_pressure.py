"""Measure the installed Misaka LCM preflight on three fixed, offline 32k-window histories."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from misaka.ai.api.openai_completions import _buildParams
from misaka.ai.types import Context, Model
from misaka.ai.utils.transcript import normalizeContext
from misaka.core.messages import convertToLlm
from misaka.core.session_manager import SessionManager
from misaka.extensions.misaka_lcm.host import context_engine as ce
from misaka.extensions.misaka_lcm.host import ingest, storage
from misaka.extensions.misaka_lcm.native.request_pressure import (
    _preflight_request_tokens,
)
from misaka.extensions.misaka_lcm.vendor import engine as vendor

WINDOW = 32_000
FACT = "Bulletin-04 recorded the indigo gauge at 47."
QUESTION = "Which gauge and value did Bulletin-04 report?"


def measure(built, native):
    rows = ingest.Replay(native).messages
    route = SimpleNamespace(_usage_anchor=None, tools=[], api_mode=built.api_mode,
                            provider=built.provider, model=built.model, base_url=built.base_url)
    return _preflight_request_tokens(route, rows, "")


def history(characters):
    period = "The archive retained the printed issue and its measurements. "
    rows = []
    for i in range(48):
        text = FACT if i == 0 else f"Archive note {i:02d}."
        if i < 8:
            size = characters // 8 + int(i < characters % 8)
            text += " " + (period * (1 + size // len(period)))[:size]
        rows.append({"role": "user", "content": text, "timestamp": 1_800_000_000_000 + i})
    rows.append({"role": "user", "content": QUESTION, "timestamp": 1_800_000_000_100})
    return rows


def calibrated_history(built, target):
    low, high = 0, target * 5
    while low < high:
        middle = (low + high) // 2
        if measure(built, history(middle)) < target:
            low = middle + 1
        else:
            high = middle
    rows = history(low)
    actual = measure(built, rows)
    if abs(actual - target) > 4:
        raise RuntimeError(f"Requested {target} tokens; product estimator measured {actual}")
    return rows


def one_case(directory, percent, basis):
    directory.mkdir()
    model = Model(id="offline-32k", name="offline-32k", api="openai-completions",
                  provider="offline-fixture", baseUrl="http://127.0.0.1:9/v1",
                  reasoning=False, input=["text"], cost={"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                  contextWindow=WINDOW, maxTokens=512)
    manager = SessionManager.create(str(directory), str(directory / "sessions"))
    manager.appendCustomEntry("lcm-project", {"workspace": str(directory)})
    ctx = storage.context(SimpleNamespace(cwd=str(directory), sessionManager=manager, model=model), directory)
    built = ce.bound_engine(ctx)
    budget = built._effective_assembly_token_cap()
    denominator = WINDOW if basis == "window" else budget
    target = round(denominator * percent / 100)
    rows = calibrated_history(built, target)
    entries = [manager.appendMessage(row) for row in rows]
    manager.rewrite_file()
    summary_sources = []

    def summarize(*, text, source_tokens, **_):
        summary_sources.append({"source_tokens": source_tokens, "has_fact": FACT in text})
        return ("Fixture digest. " + (FACT if FACT in text else "Archive entries were retained."), 1)

    passes = []
    try:
        with patch.object(vendor, "summarize_with_escalation", summarize), patch.object(
                built, "_overflow_recovery_assembly_cap", wraps=built._overflow_recovery_assembly_cap) as recovery:
            for _ in range(2):
                visible = manager.buildSessionProjection().messages
                before = measure(built, visible)
                count_before, calls_before = len(summary_sources), recovery.call_count
                start = time.perf_counter()
                prepared = ce.prepare({"reason": "threshold", "preflight": True, "allowCompression": True,
                                       "messages": visible, "model": model, "systemPrompt": "", "tools": []}, ctx)
                result = ce.compact(prepared) if prepared is not None else None
                checkpoint = None
                if result is not None:
                    checkpoint = manager.appendCompaction(result.summary, result.firstKeptEntryId, result.tokensBefore,
                                                          details=result.details, contextMessages=result.contextMessages,
                                                          contextSummaries=result.contextSummaries)
                elapsed = time.perf_counter() - start
                after = measure(built, manager.buildSessionProjection().messages)
                passes.append({"preflight_tokens": before, "pressure_pct": round(100 * before / denominator, 3),
                               "engine_decided_to_compress": prepared.compress if prepared else False,
                               "published_checkpoint": checkpoint, "result": result.summary if result else None,
                               "overflow_cap_calculations": recovery.call_count - calls_before,
                               "synthetic_summary_calls": len(summary_sources) - count_before,
                               "projected_tokens_after": after, "seconds": round(elapsed, 3)})
        ce.sync(ctx)
        rebuilt = SessionManager.openInMemory(manager.getSessionFile())
        visible = rebuilt.buildSessionProjection().messages
        params = _buildParams(model, normalizeContext(Context(messages=convertToLlm(visible))))
        visible_text = json.dumps(params["messages"], ensure_ascii=False)
        matches = json.loads(built.handle_tool_call("lcm_grep", {"query": '"indigo gauge"', "limit": 5}))
        archive_map = ce._archive_map(built, ce.snapshot(ctx))[1]
        source_ids = archive_map[entries[0]]
        stored = [built._store.get(row) for row in source_ids]
        fact_in_source = any(FACT in str(row["content"]) for row in stored)
        hit = next((row for row in matches.get("results", []) if row.get("store_id") in source_ids), None)
        expanded = json.loads(built.handle_tool_call("lcm_expand", {"store_id": hit["store_id"], "max_tokens": 256})) if hit else {}
        return {"nominal_percent": percent, "target_input_tokens": target, "pressure_denominator": denominator,
                "window": built.context_length,
                "threshold_tokens": built.threshold_tokens, "assembly_cap": built._effective_assembly_token_cap(),
                "reserve_floor": built._config.reserve_tokens_floor, "passes": passes,
                "summary_inputs": summary_sources, "archive_rows": built._store.get_session_count(built.current_session_id),
                "task_question_visible_after_reopen": QUESTION in visible_text,
                "fact_in_reopened_sdk_messages": FACT in visible_text,
                "fact_in_source_row": fact_in_source,
                "source_found_by_lcm_grep": hit is not None,
                "fact_read_back_with_lcm_expand": FACT in str(expanded.get("content", "")),
                "session_file": manager.getSessionFile()}
    finally:
        ce.close_all()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="A new evidence directory")
    parser.add_argument("--basis", choices=["effective", "window"], default="effective",
                        help="Measure against the real assembly cap or the nominal model window.")
    args = parser.parse_args()
    directory = args.out.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    for key in list(os.environ):
        if key.startswith("LCM_"):
            del os.environ[key]
    os.environ.update({"MISAKA_HOME": str(directory / "home"), "MISAKA_OFFLINE": "1",
                       "LCM_EMBEDDINGS_ENABLED": "false", "LCM_PROACTIVE_RECALL_ENABLED": "false",
                       "LCM_ASSERTION_EXTRACTION_ENABLED": "false", "LCM_TEMPORAL_ROLLUPS_ENABLED": "false"})
    report = {"pressure_unit": f"Misaka request estimator / {args.basis} input budget",
              "summary_backend": "offline extractive fixture", "provider_usage": None, "cases": []}
    for percent in (40, 80, 105):
        case = one_case(directory / f"p{percent}", percent, args.basis)
        report["cases"].append(case)
        (directory / "pressure.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(case), flush=True)
    for case in report["cases"]:
        if not (case["task_question_visible_after_reopen"] and case["fact_in_source_row"]
                and case["fact_read_back_with_lcm_expand"]):
            raise SystemExit("The reopened task or the archived observation could not be recovered")


if __name__ == "__main__":
    main()
