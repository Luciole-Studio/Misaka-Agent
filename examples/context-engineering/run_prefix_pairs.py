"""Compare alternate and repaired LCM heads on the same pinned route using synthetic data."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from misaka.extensions.misaka_lcm.host.anchors import projection
from misaka.extensions.misaka_lcm.vendor.reconcile import (
    _PRESERVED_OBJECTIVE_CONTEXT_PREFIX,
)

ROUTE = "https://hpc-api.westlake.edu.cn/v1/chat/completions"


def trial(pair, arm, turn, nonce):
    # Equal-sized independent namespaces prevent a preceding control warming its mate.
    prefix = hashlib.sha256(f"{nonce}/{pair}/{arm}".encode()).hexdigest()[:16]
    frame = f"[Recent Summary (d0, node {pair + 1})]\nSynthetic table, thousands of units. Audit code 4817."
    duplicate = _PRESERVED_OBJECTIVE_CONTEXT_PREFIX + "\n" + frame + "\n\n---\n\n" + frame
    old = duplicate if turn % 2 else frame
    _, repaired = projection({"contextMessages": [{"role": "user", "content": old}],
                              "contextSummaries": [0], "details": {"lcm": {
                                  "nodes": [{"frame": frame, "depth": 0}], "scaffolds": [0]}}})
    head = old if arm == "legacy" else repaired.get(0, old)
    size = 192 if pair % 2 == 0 else 512
    table = "\n".join(f"site-{i:04d},north,{(i+7)*(pair+29)%9173:04d},2015" for i in range(size))
    messages = [{"role": "system", "content": f"{prefix} Answer with the four digits only."},
                {"role": "user", "content": head},
                {"role": "assistant", "content": "Ready for the table."},
                {"role": "user", "content": table}]
    for i in range(turn + 1):
        if i:
            messages.append({"role": "assistant", "content": "4817"})
        messages.append({"role": "user", "content": f"Check {i + 1}. What is the summary audit code?"})
    return messages


def summarize(rows):
    totals = {}
    for arm in ("legacy", "repaired"):
        observed = [r for r in rows if r["arm"] == arm]
        warm = [r for r in observed if r["turn"] and r.get("cached") is not None]
        tokens = sum(r["input"] for r in warm)
        hit = sum(r["cached"] for r in warm)
        totals[arm] = {"requests": len(observed), "correct": sum(r["correct"] for r in observed),
                       "total": sum(r["total"] for r in observed), "warm_observed": len(warm),
                       "warm_input": tokens, "warm_hits": hit, "warm_misses": tokens - hit,
                       "warm_hit_fraction": hit / tokens if tokens else None,
                       "median_ms": statistics.median(r["ms"] for r in warm) if warm else None}
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--resume", action="store_true", help="Resume only at a complete pair boundary.")
    parser.add_argument("--live", action="store_true", help="Send synthetic prompts to Westlake DeepSeek Flash.")
    args = parser.parse_args()
    if not args.live or not 1 <= args.pairs <= 16:
        parser.error("Choose --live and 1 to 16 pairs.")
    key = os.environ["MISAKA_WESTLAKE_API_KEY"]
    args.out.mkdir(exist_ok=args.resume, parents=True)
    rows = []
    if args.resume:
        rows = [json.loads(line) for line in (args.out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
        grouped = {(r["pair"], r["arm"], r["turn"]) for r in rows}
        expected = {(p, arm, turn) for p in range(len(rows) // 10)
                    for arm in ("legacy", "repaired") for turn in range(5)}
        if (not rows or len(rows) != len(expected) or grouped != expected
                or len({r["nonce"] for r in rows}) != 1 or len(rows) > args.pairs * 10):
            parser.error("Expected complete, unique pairs with one trial id.")
    nonce = rows[0]["nonce"] if rows else os.urandom(12).hex()
    with httpx.Client(timeout=120, follow_redirects=False) as client:
        for pair in range(len(rows) // 10, args.pairs):
            arms = ("repaired", "legacy") if pair % 2 else ("legacy", "repaired")
            if pair % 4 >= 2:
                arms = arms[::-1]
            for turn in range(5):
                for arm in arms:
                    messages = trial(pair, arm, turn, nonce)
                    started = time.monotonic()
                    response = client.post(ROUTE, headers={"Authorization": "Bearer " + key}, json={
                        "model": "deepseek-flash", "messages": messages, "temperature": 0,
                        "stream": False, "max_tokens": 256, "thinking": {"type": "disabled"}})
                    response.raise_for_status()
                    body = response.json()
                    usage = body["usage"]
                    choice = body["choices"][0]
                    assert body["model"] == "deepseek-flash"
                    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
                    row = {"pair": pair, "arm": arm, "turn": turn, "nonce": nonce,
                           "model": body["model"], "stop": choice["finish_reason"],
                           "correct": str(choice["message"].get("content")).strip() == "4817",
                           "ms": round((time.monotonic()-started)*1000),
                           "input": usage["prompt_tokens"], "output": usage["completion_tokens"],
                           "cached": usage.get("prompt_cache_hit_tokens", cached), "total": usage["total_tokens"]}
                    rows.append(row)
                    with (args.out / "results.jsonl").open("a", encoding="utf-8") as f:
                        print(json.dumps(row), file=f)
                    if len(rows) % 10 == 0:
                        print(len(rows), summarize(rows), flush=True)
                    if len(rows) < args.pairs * 10:
                        time.sleep(4)
    (args.out / "summary.json").write_text(json.dumps(summarize(rows), indent=2)+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()
