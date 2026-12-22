"""Read-only replay of capacity pressure from native checkpoints. Never sends or exports any text.

Use the original CLI --json trace AND its own session directory. Count only
publications whose (session,entry) appears on the trace, never inherited copies.
Each sample starts with the v2 archived tail and measured fixed input residual.
Within an execution the previous v3 node choice is retained if the frontier is
identical. This is a counterfactual selection comparison, not a provider cache estimate.
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from misaka.core.platform.prompt_guard import untrusted
from misaka.extensions.misaka_lcm.host import capacity, ingest
from misaka.extensions.misaka_lcm.vendor import tokens
from misaka.extensions.misaka_lcm.vendor.reconcile import (
    _PRESERVED_OBJECTIVE_CONTEXT_PREFIX,
)


def load(path):
    return json.loads(path.read_bytes().decode("utf-8-sig"))


def samples(trace, sessions):
    pubs = {
        (e["session_id"], e["entry_id"]): e
        for e in trace["events"]
        if e["event"] == "context_publication"
    }
    receipts = {
        r["request_id"]: r.get("tokens") or {}
        for r in trace["usage"]["provider_confirmed"]["receipts"]
    }
    candidates = {
        item["request_id"]: item.get("candidate_tokens")
        for item in trace["context_requests"]
    }
    for file in sorted(sessions.rglob("*.jsonl")):
        prev = None
        task = last_task = None
        with file.open("rb") as source:
            for line in source:
                if b'"session"' in line[:48]:
                    sid = json.loads(line)["id"]
                if b'"compaction"' not in line[:64]:
                    if b'"custom_message"' in line[:47] or b'"message"' in line[:40]:
                        raw = json.loads(line)
                        if ingest.is_task_message(
                            raw
                            if raw["type"] == "custom_message"
                            else raw.get("message")
                        ):
                            task = raw["id"]
                    continue
                cp = json.loads(line)
                event = pubs.get((sid, cp["id"]))
                if event is None:
                    continue
                key = event.get("request_id")
                receipt = receipts.get(key, {})
                inp = receipt.get("input", 0) + receipt.get("cache_read", 0)
                yield (
                    event,
                    cp,
                    prev,
                    inp,
                    receipt.get("input"),
                    candidates.get(key),
                    task != last_task,
                )
                prev, last_task = cp, task


def view(cp):
    lcm = cp["details"]["lcm"]
    frames = [
        (node["id"], node["frame"])
        for node in sorted(lcm["nodes"], key=lambda node: -node["depth"])
    ]
    masks = cp.get("contextSummaries", lcm.get("scaffolds")) or []
    messages = cp["contextMessages"]
    head = messages[0]["content"] if 0 in masks else ""
    tail = [msg for i, msg in enumerate(messages) if i not in masks]
    return frames, head, ingest.Replay(tail).messages


def shape(ids, head, tail):
    return {"node_ids": ids, "chars": len(head), "tail_messages": len(tail)}


def compare(trace, sessions, window, reserve, ratios):
    samples_used = collections.Counter()
    outputs = {ratio: [] for ratio in ratios}
    previous = {}
    previous_cost = {}
    for event, cp, prev, inp, uncached, estimate, task_changed in samples(
        trace, sessions
    ):
        kind = cp["summary"]
        samples_used[kind] += 1
        if not (kind == "LCM overflow_recovery" and prev or inp > window):
            continue
        frames, head, tail = view(cp)
        old = capacity.stored_visible(cp, frames)
        prior = capacity.stored_visible(prev, frames)
        old_ids = (
            [node["id"] for node in prev["details"]["lcm"]["nodes"]] if prev else []
        )
        if kind == "LCM overflow_recovery" and old_ids != [
            n["id"] for n in cp["details"]["lcm"]["nodes"]
        ]:
            raise ValueError("A recovery changed the DAG")
        marker = _PRESERVED_OBJECTIVE_CONTEXT_PREFIX
        # Account for preserved user objectives and fences separately from rendered frames.
        texts = dict(frames)
        extras = max(
            0,
            tokens.count_tokens(head)
            - sum(tokens.count_tokens(texts[i]) for i in old or []),
        )
        head_cost = tokens.count_tokens(head) + 4
        groups = capacity.group_tail(tail)
        costs = [tokens.count_messages_tokens(g) for g in groups]
        key = event["session_id"], event["execution_id"]
        if inp:
            fixed = max(0, inp - sum(costs) - head_cost)
            previous_cost[key] = fixed
        else:
            fixed = previous_cost.get(key)
            if fixed is None:
                fixed = max(0, cp["tokensBefore"] - sum(costs) - head_cost)
        limit = window - reserve - fixed - extras
        objective = None
        for i, g in enumerate(groups):
            if g[0]["role"] == "user":
                objective = i
        for ratio in ratios:
            out = outputs[ratio]
            state = previous.get((ratio, key))
            prior_ids = (
                state["new"]["node_ids"]
                if state
                and prev
                and state["entry"] == prev["id"]
                and state["frontier"] == old_ids
                else prior
            )
            compare_ids = prior_ids
            if task_changed:
                prior_ids = None
            target = math.ceil(limit * ratio)
            pick = capacity.choose_layout(
                frames, prior_ids, costs, cap=limit, headroom=target
            )
            anchor_cost = 0
            if objective is not None and pick.start > objective:
                anchor_cost = costs[objective] + tokens.count_tokens(marker) + 10
                pick = capacity.choose_layout(
                    frames, prior_ids, costs, cap=limit - anchor_cost, headroom=target
                )
            suffix = [m for g in groups[pick.start :] for m in g]
            selected = capacity.SEP.join(texts[n] for n in pick.nodes)
            old_shape = shape(old or [], head, tail)
            new_shape = shape(pick.nodes, selected, suffix)
            line = head.partition("\n")[0]
            if (
                line.startswith('<<<UNTRUSTED-DATA name="lcm:compaction:')
                and line.endswith('">>>')
                and selected
            ):
                new_shape["chars"] = len(untrusted(line.split('"', 2)[1], selected))
            elif selected:
                new_shape["chars"] += max(
                    0, len(head) - len(capacity.SEP.join(texts[n] for n in old or []))
                )
            if anchor_cost:
                new_shape["chars"] += (
                    len(ingest._text_of(groups[objective][0]["content"]))
                    + len(marker)
                    + 1
                )
            estimated = fixed + extras + pick.used + anchor_cost
            item = {
                "session": key[0],
                "execution": key[1],
                "entry": cp["id"],
                "frontier": [n["id"] for n in cp["details"]["lcm"]["nodes"]],
                "turn": event.get("turn"),
                "reason": kind,
                "prior": prior,
                "old": old_shape,
                "new": new_shape,
                "actual": inp or None,
                "candidate": estimate,
                "uncached": uncached,
                "fixed_estimate": fixed,
                "estimated": estimated,
                "full_groups": len(groups),
                "kept_groups": len(groups) - pick.start,
                "task_changed": task_changed,
                "old_change": prior != old,
                "new_change": compare_ids != pick.nodes,
                "receipt": bool(inp),
                "over_window": bool(inp > window),
            }
            if estimated > window - reserve or suffix and suffix[-1] != tail[-1]:
                raise ValueError("Invalid selection")
            previous[ratio, key] = item
            out.append(item)
    return samples_used, outputs


def run(args):
    counts, outputs = compare(
        load(args.trace), args.sessions, args.window, args.reserve, args.ratios
    )
    results = {
        "publications": dict(counts),
        "window": args.window,
        "reserve": args.reserve,
        "tokenizer": "cl100k_base" if tokens._get_encoder() is not None else "estimate",
        "ratios": {},
    }
    for ratio, rows in outputs.items():
        cases = [row for row in rows if row["reason"] == "LCM overflow_recovery"]
        runs = collections.defaultdict(list)
        for case in cases:
            if case["receipt"]:
                runs[case["execution"]].append(case)
        spans = []
        for group in runs.values():
            cur = []
            for row in group:
                if cur and row["turn"] != cur[-1]["turn"] + 1:
                    spans.append(cur)
                    cur = []
                cur.append(row)
            spans.append(cur)
        example = max(spans, key=lambda s: (len(s), sum(r["uncached"] for r in s)))
        results["ratios"][ratio] = {
            "recovery_count": len(cases),
            "old_node_changes": sum(x["old_change"] for x in cases),
            "new_node_changes": sum(x["new_change"] for x in cases),
            "worst_estimate": max(x["estimated"] for x in rows),
            "over_window": [x for x in rows if x["over_window"]],
            "unpriced": sum(not x["receipt"] for x in rows),
            "retained_groups": sum(x["kept_groups"] for x in cases),
            "all_groups": sum(x["full_groups"] for x in cases),
            "longest": len(example),
            "observed_uncached": sum(r["uncached"] for r in example),
            "changes_in_longest": sum(r["new_change"] for r in example),
        }
        for tag, changed in (("same_task", False), ("new_task", True)):
            subset = [row for row in cases if row["task_changed"] is changed]
            results["ratios"][ratio][tag] = {
                "count": len(subset),
                "old_node_changes": sum(row["old_change"] for row in subset),
                "new_node_changes": sum(row["new_change"] for row in subset),
                "unverified_previous": sum(row["prior"] is None for row in subset),
            }
        if ratio == 0.1:
            anonymous = [{k: r[k] for k in ("turn", "old", "new")} for r in example]
            save(args.out / "nine-turns.json", {"turns": anonymous})
        save(args.out / f"selection-{round(100 * ratio)}.json", rows)
    save(args.out / "recovery-replay.json", results)
    print(
        json.dumps(
            {
                "publications": counts,
                "ratios": {
                    k: {n: a for n, a in v.items() if n != "over_window"}
                    for k, v in results["ratios"].items()
                },
            }
        )
    )


def save(file, data):
    file.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", required=True, type=Path)
    parser.add_argument("--sessions", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--window", type=int, default=128000)
    parser.add_argument("--reserve", type=int, default=16384)
    parser.add_argument("--ratios", type=float, nargs="+", default=[0.05, 0.10, 0.15])
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    run(args)
