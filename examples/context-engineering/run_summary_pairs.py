"""Measure the native summary policy on the same newspaper excerpts at two time limits."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace

from run_studies import ENDPOINT, MODEL, configure, save


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    if not args.live:
        parser.error("Use --live to run the Westlake study.")
    folder = args.out.resolve()
    folder.mkdir(exist_ok=False, parents=True)
    configure(folder)

    from misaka.ai.runtime_observation import observation_context, observation_sink
    from misaka.core.model_registry import ModelRegistry
    from misaka.core.model_runtime import ModelRuntime
    from misaka.core.request_usage import summarize_requests
    from misaka.core.session_manager import SessionManager
    from misaka.extensions.misaka_lcm.host import llm
    from misaka.extensions.misaka_lcm.vendor import escalation, tokens

    llm.install()
    registry = ModelRegistry(asyncio.run(ModelRuntime.create()))
    model = registry.find("westlake", MODEL)
    if model.baseUrl.rstrip("/") != ENDPOINT or model.id != MODEL:
        raise RuntimeError("Unexpected model route")
    manager = SessionManager.inMemory(cwd=str(folder))
    ctx = SimpleNamespace(modelRegistry=registry, model=model, cwd=str(folder), sessionManager=manager)
    pages = args.pages.resolve()
    catalog = json.loads((pages / "catalog.json").read_bytes())
    reports = []
    for start, size, limits in ((0, 11500, [60, 120]), (10, 19500, [120, 60])):
        pieces = []
        for item in catalog[start:]:
            path = (pages / item["text_file"]).resolve()
            if path.parent != pages or path.suffix != ".txt":
                raise ValueError("Expected a local newspaper page.")
            pieces.append(path.read_text(encoding="utf-8"))
            if tokens.count_tokens("\n".join(pieces)) >= size:
                break
        source = "\n".join(pieces)
        count = tokens.count_tokens(source)
        for limit in limits:
            events = []
            def record(kind, data, sink=events):
                sink.append({"event": kind, **data})

            before = time.monotonic()
            with observation_sink(record), observation_context(session_id=manager.getSessionId()), llm.runtime(ctx):
                result, level = escalation.summarize_with_escalation(
                    source, count, 2000, timeout=limit, focus_topic="1906 San Francisco earthquake, timing and sources")
            usage = summarize_requests(events, include_details=True)
            name = f"summary-{start}-{limit}"
            record_data = {"name": name, "source_tokens": count, "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
                           "deadline": limit, "level": level, "seconds": round(time.monotonic() - before, 2),
                           "summary_tokens": tokens.count_tokens(result), "usage": usage,
                           "attempts": [{k: x[k] for k in ("request_id", "model", "status", "counts", "duration_ms") if k in x}
                                        for x in events if x["event"] == "context_lcm_attempt"]}
            reports.append(record_data)
            save(folder / "pairs.json", reports)
            (folder / (name + ".md")).write_text(result, encoding="utf-8")
            print(name, count, level, usage["requests"], [x["status"] for x in record_data["attempts"]], flush=True)
            if not record_data["attempts"]:
                raise RuntimeError("No observed summary request")


if __name__ == "__main__":
    main()
