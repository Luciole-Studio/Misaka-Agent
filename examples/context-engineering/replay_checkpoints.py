"""Replay archived LCM cleanups locally. Output counts and entry ids only."""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from misaka.extensions.misaka_lcm.host import anchors, ingest


def records(study):
    events = json.loads((study / "trace-after-review-recovery.json").read_text(encoding="utf-8-sig"))["events"]
    published = {(e["session_id"], e["entry_id"]): e["at_ns"] for e in events
                 if e["event"] == "context_publication" and e.get("status") == "committed"}
    found = set()
    sessions = defaultdict(list)
    for path in (study / "home/state/sessions").rglob("*.jsonl"):
        with path.open("rb") as stream:
            session = json.loads(next(stream))["id"]
            for raw in stream:
                if b'"compaction"' not in raw:
                    continue
                entry = json.loads(raw)
                key = session, entry.get("id")
                if entry.get("type") != "compaction" or key not in published:
                    continue
                if key in found:
                    raise ValueError("Duplicate publication for one session")
                found.add(key)
                messages = entry.get("contextMessages") or []
                before = messages[0].get("content") if messages else None
                # Replay the same native position mapping as preflight. Only the
                # leading scaffold is relevant to this comparison.
                named, fixes = anchors.projection(entry)
                after = fixes.get(0, before)
                if fixes:
                    replay = ingest.Replay(messages)
                    _, active, corrected = anchors.map_positions(entry, replay, range(len(replay.messages)))
                    assert 0 in active and corrected.get(0) == after
                    assert messages[0]["content"] == before
                sessions[session].append((published[key], entry["id"], entry["summary"], before, after, 0 in named))
    if not published or found != published.keys():
        raise ValueError("Missing archived checkpoint records")
    return sessions


def replay(study):
    sessions = records(study)
    segments = []
    windows = changed = unresolved = 0
    for checks in sessions.values():
        checks.sort(key=lambda r: r[0])
        last = -2
        for i in range(2, len(checks)):
            group = checks[i - 2:i + 1]
            if any(row[2] != "LCM sanitized" for row in group):
                continue
            a, b, c = group
            if a[3] != c[3] or a[3] == b[3]:
                continue
            windows += 1
            if i != last + 1:
                segments.append({"first": a[1], "windows": 0, "unverified": 0, "still_different": 0})
            seg = segments[-1]
            last = i
            seg["last"] = c[1]
            seg["windows"] += 1
            if not all(item[5] for item in group):
                seg["unverified"] += 1
                unresolved += 1
            elif not a[4] == b[4] == c[4]:
                seg["still_different"] += 1
                changed += 1
    return {"checkpoints": sum(map(len, sessions.values())), "segments": len(segments), "windows": windows,
            "stable": windows - changed - unresolved, "still_different": changed, "unverified": unresolved,
            "details": segments}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = replay(args.study)
    with args.out.open("x", encoding="utf-8") as dest:
        json.dump(result, dest, indent=2)
    print({k: v for k, v in result.items() if k != "details"})
    if result["still_different"] or not result["windows"]:
        raise SystemExit(1)
