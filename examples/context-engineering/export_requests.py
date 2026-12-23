"""Export recorded SDK changes and usage from the twelve study homes without model calls."""
import argparse
import csv
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from misaka.cli.trace import report


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def export(evidence, live="live"):
    readings = []
    totals = []
    for folder in sorted((evidence / live).iterdir()):
        if not folder.is_dir() or not (folder.name.endswith("-standard") or
                                      folder.name in {"04-archive", "09-research", "01-reading"}):
            continue
        if folder.name == "04-archive":
            rid = read(folder / "progress.json")["session_id"]
        elif folder.name == "09-research":
            rid = read(folder / "input.json")["run_id"]
        else:
            state = read(folder / "run.json")
            rid = state.get("trace_id") or state["session"]
        os.environ["MISAKA_HOME"] = str(folder / "home")
        result = report(rid)
        usage = result["usage"]["provider_confirmed"]
        comparison = {x["request_id"]: x for x in result["context_requests"]}
        receipts = {x["request_id"]: x for x in usage["receipts"]}
        for key in dict.fromkeys([*comparison, *receipts]):
            item, receipt = comparison.get(key, {}), receipts.get(key, {})
            sdk = item.get("sdk_params", {})
            counts, tokens = sdk.get("counts", {}), receipt.get("tokens", {})
            readings.append({"study": folder.name, "request_id": key, "parent": receipt.get("parent_request_id"),
                "requested_provider": receipt.get("provider"), "requested_model": receipt.get("model"),
                "reported_model": receipt.get("reported_model"), "sdk_comparison_ms": sdk.get("duration_ms"),
                "purpose": receipt.get("purpose"), "prepare": item.get("prepare"), "preflight": item.get("preflight"),
                "published": item.get("published_entry"), "comparison": sdk.get("status"), "previous": sdk.get("previous_request_id"),
                "first_message": counts.get("messages_first_change"), "first_system": counts.get("system_first_change"),
                "first_tool": counts.get("tools_first_change"), "submissions": item.get("sdk_submissions"),
                "http_attempts": item.get("http_attempts"), "usage": receipt.get("status"), "input_uncached": tokens.get("input"),
                "cache_read": tokens.get("cache_read"), "cache_write": tokens.get("cache_write"),
                "output": tokens.get("output"), "total": tokens.get("total"), "estimated_usd": receipt.get("estimated_cost_usd")})
        totals.append((folder.name,usage["requests"],usage["tokens"],usage["missing"],usage["partial"],
                       usage["conflicting"],sum("sdk_params" in x for x in comparison.values()),usage["unpriced_requests"]))
    with (evidence / "requests.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(readings[0]))
        writer.writeheader()
        writer.writerows(readings)
    lines = ["# 十二项研究的逐请求变化与用量", "",
        "逐行记录见 [requests.csv](requests.csv)。一行对应一个逻辑请求或提前终止的准备操作。空字段表示该项缺少观测。比较位置从零起算，SDK 参数变化与服务端实报缓存分别列出。", "",
        "|研究|完整回执|确认 token|缺失|部分|冲突|已观察 SDK 参数|未定价回执|",
        "|---|---:|---:|---:|---:|---:|---:|---:|"]
    lines += ["|"+ "|".join(map(str,row))+"|" for row in totals]
    lines += ["", ("用量以服务商完整回执为准。缺失的请求字段留空，未定价的用量单列。"
                   "同一会话内的勘误与续写包括在该研究的实际消耗中。")]
    (evidence / "REQUESTS.md").write_text("\n".join(lines)+"\n",encoding="utf-8")


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence",type=Path)
    parser.add_argument("--live", choices=["live", "online"], default="live")
    args = parser.parse_args()
    export(args.evidence.resolve(), args.live)
