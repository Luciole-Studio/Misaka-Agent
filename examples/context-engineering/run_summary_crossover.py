"""Paired Westlake summary trials, with isolated v2/v3 imports and a fixed five-block crossover.

Use --live only with public pages from run_newspaper_archive. Both checkouts must
be trusted. The key is read only via MISAKA_WESTLAKE_API_KEY.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from run_studies import ENDPOINT, MODEL, ROOT, configure, save

CASES = ((8000, 90), (4000, 90), (8000, 60), (16000, 90), (8000, 120))
STARTS = (0, 8, 16, 24, 32)


def assignments(group):
    for offset in range(len(CASES)):
        size, deadline = CASES[(offset + group) % len(CASES)]
        arms = (
            ("v3", "v2")
            if (group + (group + offset) % len(CASES)) % 2
            else ("v2", "v3")
        )
        for arm in arms:
            yield size, deadline, arm


def excerpt(pages, group, size):
    import tiktoken

    encoder = tiktoken.get_encoding("cl100k_base")
    catalog = json.loads((pages / "catalog.json").read_bytes())
    start = STARTS[group]
    pieces = []
    for item in catalog[start:] + catalog[:start]:
        path = (pages / item["text_file"]).resolve()
        if path.parent != pages or path.suffix != ".txt":
            raise ValueError("Expected a local public newspaper page")
        pieces.append(path.read_text(encoding="utf-8"))
        source = "\n".join(pieces)
        tokens = encoder.encode(source, disallowed_special=())
        if len(tokens) >= size:
            return encoder.decode(tokens[:size], errors="ignore")
    raise ValueError("Not enough material for a complete block")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def one(args, sample):
    group, size, deadline, arm = sample
    checkout = args.baseline if arm == "v2" else ROOT
    sys.path.insert(0, str(checkout))
    name = f"block-{group + 1}-{size}-{deadline}-{arm}"
    folder = args.out / name
    folder.mkdir()
    home = Path(tempfile.mkdtemp(prefix="summary-"))
    configure(home)
    os.environ.update(LCM_SUMMARY_THINKING="off")
    os.environ.pop("LCM_SUMMARY_OUTPUT_TOKENS", None)
    if arm in ("v3", "none"):
        config = home / "home" / "models.json"
        models = json.loads(config.read_bytes())
        custom = models["providers"]["westlake"]["models"][0]
        if arm == "none":
            custom.update(
                reasoning=True,
                thinkingLevelMap={"off": "none"},
                compat={"thinkingFormat": "openai", "supportsReasoningEffort": True},
            )
        else:
            custom.update(
                reasoning=True,
                compat={"thinkingFormat": "deepseek", "supportsReasoningEffort": True},
            )
        save(config, models)
    logging.disable(logging.CRITICAL)
    from misaka.ai.runtime_observation import observation_context, observation_sink
    from misaka.core.model_registry import ModelRegistry
    from misaka.core.model_runtime import ModelRuntime
    from misaka.core.request_usage import summarize_requests
    from misaka.core.session_manager import SessionManager
    from misaka.extensions.misaka_lcm.host import llm
    from misaka.extensions.misaka_lcm.vendor import escalation, tokens

    if not Path(llm.__file__).resolve().is_relative_to(checkout):
        raise RuntimeError("Unexpected checkout")
    llm.install()
    registry = ModelRegistry(asyncio.run(ModelRuntime.create()))
    model = registry.find("westlake", MODEL)
    manager = SessionManager.inMemory(cwd=str(home))
    ctx = SimpleNamespace(
        modelRegistry=registry, model=model, cwd=str(home), sessionManager=manager
    )
    source = excerpt(args.pages, group, size)
    source_tokens = tokens.count_tokens(source)
    if abs(source_tokens - size) > 2:
        raise ValueError("Unexpected token count")
    wire, events = [], []
    stream = llm._provider_stream

    def check(selected):
        if (
            selected.provider,
            selected.id,
            selected.api,
            selected.baseUrl.rstrip("/"),
        ) != (
            "westlake",
            MODEL,
            "openai-completions",
            ENDPOINT,
        ):
            raise RuntimeError("Unexpected route")

    def guarded(registry, selected, context, options):
        check(selected)
        callback = options.onPayload

        def record(payload, route):
            check(route)
            body = callback(payload, route)
            if body.get("model") != MODEL:
                raise RuntimeError("Unexpected payload")
            wire.append(
                {
                    k: body.get(k)
                    for k in (
                        "model",
                        "thinking",
                        "reasoning_effort",
                        "max_tokens",
                        "max_completion_tokens",
                        "stream",
                    )
                }
            )
            return body

        options.onPayload = record
        return stream(registry, selected, context, options)

    check(model)
    llm._provider_stream = guarded
    before = time.monotonic()
    with (
        observation_sink(lambda kind, row: events.append({"event": kind, **row})),
        observation_context(session_id=manager.getSessionId()),
        llm.runtime(ctx),
    ):
        result, level = escalation.summarize_with_escalation(
            source,
            source_tokens,
            2000,
            timeout=deadline,
            focus_topic="1906 San Francisco earthquake, timing and sources",
        )
    seconds = round(time.monotonic() - before, 3)
    usage = summarize_requests(events, include_details=True)
    attempts = [
        {
            k: x[k]
            for k in ("request_id", "model", "status", "counts", "duration_ms")
            if k in x
        }
        for x in events
        if x["event"] in ("context_lcm_attempt", "context_lcm_result")
    ]
    receipts = {
        x["request_id"]: x["raw"].get("completion_tokens_details.reasoning_tokens")
        for x in events
        if x["event"] == "provider_usage" and x.get("status") == "reported"
    }
    hashes = {
        Path(m.__file__).name: digest(Path(m.__file__)) for m in (llm, escalation)
    }
    budget = Path(llm.__file__).with_name("summary_budget.py")
    if budget.exists():
        hashes["summary_budget.py"] = digest(budget)
    report = {
        "group": group + 1,
        "size": size,
        "deadline": deadline,
        "arm": arm,
        "seconds": seconds,
        "source_tokens": source_tokens,
        "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
        "level": level,
        "summary_tokens": tokens.count_tokens(result),
        "wire": wire,
        "events": attempts,
        "usage": usage,
        "reasoning_tokens": receipts,
        "hashes": hashes,
    }
    (folder / "summary.md").write_text(result, encoding="utf-8")
    save(folder / "report.json", report)
    print(name, level, seconds, [item["status"] for item in attempts], flush=True)
    if not wire or not attempts:
        raise RuntimeError("No observed native request")


def plan(args, group):
    if args.effort_none:
        return [(8000, 90, "none")]
    return [(4000, 90, "v3")] if args.calibrate_short else list(assignments(group))


def run_group(args, group):
    for size, deadline, arm in plan(args, group):
        case = args.out / f"block-{group + 1}-{size}-{deadline}-{arm}"
        if args.resume and (case / "report.json").is_file():
            row = json.loads((case / "report.json").read_bytes())
            source = excerpt(args.pages, group, size)
            if row.get("source_sha256") != hashlib.sha256(
                source.encode()
            ).hexdigest() or not row.get("wire"):
                raise ValueError("Unexpected prior result")
            continue
        cmd = [
            sys.executable,
            "-B",
            str(Path(__file__).resolve()),
            "--live",
            "--baseline",
            str(args.baseline),
            "--pages",
            str(args.pages),
            "--out",
            str(args.out),
            "--sample",
            str(group),
            str(size),
            str(deadline),
            arm,
        ]
        subprocess.run(cmd, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--pages", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--effort-none",
        action="store_true",
        help="Run only five 8k cases with the explicit off to none effort mapping",
    )
    parser.add_argument(
        "--calibrate-short",
        action="store_true",
        help="Run only the five 4k v3 cases to measure the revised allowance",
    )
    parser.add_argument("--workers", type=int, choices=range(1, 6), default=3)
    parser.add_argument("--sample", nargs=4, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.live:
        parser.error("Live calls require explicit --live")
    args.baseline, args.pages, args.out = (
        args.baseline.resolve(),
        args.pages.resolve(),
        args.out.resolve(),
    )
    if args.sample:
        group, size, deadline, arm = args.sample
        return one(args, (int(group), int(size), int(deadline), arm))
    args.out.mkdir(exist_ok=args.resume, parents=True)
    schedule = {str(group + 1): plan(args, group) for group in range(len(STARTS))}
    prior = args.out / "schedule.json"
    if (
        args.resume
        and prior.exists()
        and json.loads(prior.read_bytes()) != json.loads(json.dumps(schedule))
    ):
        raise ValueError("Unexpected prior schedule")
    save(prior, schedule)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(lambda group: run_group(args, group), range(len(STARTS))))
    reports = [
        json.loads(p.read_bytes()) for p in sorted(args.out.glob("block-*/report.json"))
    ]
    save(args.out / "pairs.json", reports)


if __name__ == "__main__":
    main()
