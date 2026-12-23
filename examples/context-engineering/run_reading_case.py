"""Drive the standard Misaka reading CLI through two independent lines and a reread."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

from run_studies import HERE, MODEL, ROOT, configure, save


def verify_recovery(folder, state, materials):
    """Check the original recorded prompts and parent sessions for these actions."""
    original = Path(state["steps"]["open"]["runDirectory"])
    baseline = folder / "before-note-recovery"
    prior = json.loads((baseline / "graph.json").read_text(encoding="utf-8"))
    graph = json.loads((original / "graph.json").read_text(encoding="utf-8"))
    old_nodes = {node["id"]: node for node in prior["nodes"]}
    nodes = {node["id"]: node for node in graph["nodes"]}
    compared, reread = (state["steps"][name]["nodeId"] for name in ("recover-compare", "recover-reread"))
    root = state["steps"]["open"]["currentNodeId"]
    first, second = state["steps"]["fork"]["nodeIds"]
    needed = {root: [], second: [], compared: [first, second], reread: [compared, root]}
    checks = {}
    for node_id, parents in needed.items():
        records = [json.loads(line) for line in Path(nodes[node_id]["sessionFile"]).read_text(encoding="utf-8").splitlines()]
        cut = max(i for i, row in enumerate(records) if row.get("message", {}).get("role") == "user")
        entry = records[cut]
        prompt = entry["message"]["content"]
        if isinstance(prompt, list):
            prompt = "\n".join(block["text"] for block in prompt if block.get("type") == "text")
        if "# Reading action:" not in prompt:
            raise ValueError(f"{node_id} did not receive an action prompt")
        checked = {}
        for parent in parents:
            note = (original / nodes[parent]["bodyPath"]).read_text(encoding="utf-8").strip()
            if note not in prompt:
                raise ValueError(f"The full note {parent} is missing from {node_id}'s prompt")
            checked[parent] = {"note_chars": len(note), "starts_at": prompt.index(note)}
        submitted = [row["id"] for row in records[cut+1:] if row.get("message", {}).get("role") == "toolResult"
                     and row["message"].get("toolName") == "reading_submit" and not row["message"].get("isError")]
        if not submitted:
            raise ValueError(f"{node_id} lacks a successful note receipt")
        match = True
        if not parents:
            previous = old_nodes[node_id]["sessionFile"]
            match = os.path.normcase(records[0].get("parentSession", "")) == os.path.normcase(previous)
            if not match:
                raise ValueError(f"{node_id} continued a different reading line")
            before = (baseline / f"{node_id}.md").read_text(encoding="utf-8").strip()
            if not (original / nodes[node_id]["bodyPath"]).read_text(encoding="utf-8").startswith(before):
                raise ValueError(f"{node_id}'s original note was replaced")
        checks[node_id] = {"user_entry": entry["id"], "prompt_chars": len(prompt), "full_prior_notes": checked,
                           "continued_original_session": match if not parents else None, "submit_receipts": submitted}
    earlier = [n for n in old_nodes if n not in (root, second)]
    if not all(old_nodes[n] == nodes[n] for n in earlier):
        raise ValueError("An earlier independent or comparison node changed")
    sources = {key: " ".join((materials / "01" / filename).read_text(encoding="utf-8-sig").split())
               for key, filename in (("ibsen", "ibsen-mirror.txt"), ("luxun", "luxun.txt"))}
    quote_checks = {
        "ibsen": ["It was like being a man.", "Two on the same piece of wreckage would stand a better chance than each on their own.",
                  "The sound of a door shutting is heard from below."],
        "luxun": ["自由固不是錢所能買到的，但能夠為錢而賣掉。", "可惜我不知道這權柄如何取得"],
    }
    quoted = {}
    for source, lines in quote_checks.items():
        for quote in lines:
            present = [n for n in needed if quote in (original / nodes[n]["bodyPath"]).read_text(encoding="utf-8")]
            if quote not in sources[source] or not present:
                raise ValueError(f"Expected a verifiable quotation in {source}: {quote}")
            quoted[quote] = present
    save(folder / "recovery-checks.json", {"run_id": graph["runId"], "nodes": checks, "quotes": quoted})


def recovery_duration(folder, state):
    earlier = json.loads((folder / "before-note-recovery/run.json").read_text(encoding="utf-8"))
    return round(earlier["duration_s"] + state["recovery_duration_s"], 2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--materials", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--recover-notes", action="store_true",
                        help="Continue the original N0 and N2 sessions and compare their repaired notes")
    parser.add_argument("--check-recovery", action="store_true", help="Check the saved prompts and receipts offline")
    args = parser.parse_args()
    folder = args.out.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    project = folder / "project"
    project.mkdir(exist_ok=True)
    state_file = folder / "run.json"
    state = (json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists()
             else {"id": "01-reading", "trace_id": "reading-" + uuid4().hex, "steps": {}, "started_utc": time.time()})
    if args.check_recovery or (args.recover_notes and "recover-reread" in state["steps"]):
        verify_recovery(folder, state, args.materials.resolve())
        state["duration_s"] = recovery_duration(folder, state)
        save(state_file, state)
        print("Verified the original sessions, four note receipts, four note-to-prompt edges and source excerpts.")
        return 0
    configure(folder)
    os.environ.update(PYTHONPATH=str(ROOT), PYTHONUTF8="1", MISAKA_TRACE_RUN_ID=state["trace_id"], MISAKA_TRACE_DIAGNOSTICS="1")
    task = next(t for t in json.loads((HERE / "tasks.json").read_text(encoding="utf-8-sig")) if t["id"] == "01")
    files = [str((args.materials / s["local_files"][0]).resolve()) for s in task["sources"]]
    if args.recover_notes:
        if not all(name in state["steps"] for name in ("open", "fork", "reread")):
            raise RuntimeError("A completed baseline reading is required before recovery")
        prior = folder / "before-note-recovery"
        if not prior.exists():
            prior.mkdir()
            original = Path(state["steps"]["open"]["runDirectory"])
            for file in (state_file, folder / "trace.json", original / "graph.json",
                         original / "nodes/N0.md", original / "nodes/N2.md"):
                shutil.copyfile(file, prior / file.name)
        state.setdefault("recovery_started_utc", time.time())

    def step(name, *commands):
        if name in state["steps"]:
            return state["steps"][name]
        state.update(active_step=name, status="running")
        save(state_file, state)
        cli = [sys.executable, "-B", "-m", "misaka", "read", *commands, "--model", "westlake/" + MODEL,
               "--workspace", str(project), "--json"]
        with (folder / (name + ".stderr")).open("a", encoding="utf-8") as errors:
            result = subprocess.run(cli, cwd=project, stdout=subprocess.PIPE, stderr=errors,
                                    encoding="utf-8", timeout=1200, check=False)
        (folder / (name + ".stdout")).write_text(result.stdout, encoding="utf-8")
        if result.returncode:
            raise RuntimeError(f"misaka read {name} exited {result.returncode}")
        value = json.loads(result.stdout)
        state["steps"][name] = value
        save(state_file, state)
        return value

    try:
        opened = step("open", "open", *files, "--question", task["prompt"], "--intent", "独立细读、对读、重读早期证据。")
        run_id, node = opened["runId"], opened["currentNodeId"]
        step("act", "act", run_id, "reconstruct", "--node", node, "--focus", "从第一幕的借款或劳动细节与舞台结尾重建问题。")
        lenses = ("戏剧行动、人物的选择与林太太", "出走后的生计与鲁迅对经济权的追问")
        if "fork" not in state["steps"]:
            graph_path = Path(opened["runDirectory"]) / "graph.json"
            graph = json.loads(graph_path.read_text(encoding="utf-8"))
            if graph["runId"] != run_id:
                raise ValueError("Unexpected reading graph")
            saved = {}
            for edge in graph["generationEdges"]:
                if edge["kind"] == "fork" and edge["from"] == node and edge["label"] in lenses:
                    if edge["label"] in saved:
                        raise ValueError("Ambiguous saved reading line")
                    saved[edge["label"]] = edge["to"]
            if saved:
                # The fork command can fail after committing a successful sibling.
                for index, lens in enumerate(lenses):
                    if lens not in saved:
                        retried = step(f"recover-fork-{index}", "fork", run_id, "--node", node,
                                       "--lens", lens, "--question", task["prompt"] +
                                       "只交付这条独立读法，定点查阅必要段落后用 reading_submit 写一份约500字的笔记。")
                        saved[lens], = retried["nodeIds"]
                state["steps"]["fork"] = {"nodeIds": [saved[lens] for lens in lenses], "recovered": True}
                save(state_file, state)
            else:
                step("fork", "fork", run_id, "--node", node, "--lens", lenses[0], "--lens", lenses[1])
        branches = state["steps"]["fork"]["nodeIds"]
        compared = step("compare", "compare", run_id, *branches, "--question", "分别有哪些支持与限制初步解释的原段？")
        focus = "回到第一幕和第三幕的具体原句，说明哪条早期证据修正了或支持仍然保留的判断。"
        if any(item["step"] == "reread" for item in state.get("interruptions", [])):
            focus += ("沿用已保存的两条读法与对读笔记，核查第一幕借款、第三幕婚姻条件句，"
                      "并对照鲁迅讲演中谈到‘回来’的原句。请直接用 reading_submit 提交约500字，"
                      "在正文保留原语短引、位置、反证和判断改变的理由。")
        step("reread", "reread", run_id, "--node", node, "--using", compared["nodeId"], "--focus", focus)
        if args.recover_notes:
            submit = ("沿用本条会话已经读到的材料，仅对缺少的原句做定点复核。"
                      "直接用 reading_submit 提交，understanding 中用中文写可独立阅读的实证笔记，"
                      "请控制在350字左右，准确给幕次或讲演段落和原语短引。")
            step("recover-N0", "act", run_id, "reconstruct", "--node", node, "--context", "continue",
                 "--focus", submit + "聚焦第一幕借款、劳动与结尾行动的因果联系。"
                 "区分人物台词与收末舞台指示，指出林太太的选择给你的解释加了什么条件。")
            step("recover-N2", "act", run_id, "reconstruct", "--node", branches[1], "--context", "continue",
                 "--focus", submit + "聚焦鲁迅讲演怎样追问出走后的物质条件，再与剧中林太太处境核对。"
                 "给出独立判断、文本限定和一项可能反例，分别归给剧中人物、讲演者或阅读者。")
            latest = step("recover-compare", "compare", run_id, *branches, "--question",
                          "依据两条独立笔记直接提交约400字中文对读。各从笔记带入一项有定位的原语短引，"
                          "指出戏剧行动读法和经济条件读法在哪一处相互限制。用林太太检验一个初步判断。"
                          "明确说法来自人物、舞台、讲演还是阅读者。请用 reading_submit 提交正文。")
            step("recover-reread", "reread", run_id, "--node", node, "--using", latest["nodeId"],
                 "--focus", "带着刚才的对读重新看第一幕及结尾。直接用 reading_submit 提交约400字中文成稿，"
                 "逐句指出一项先前判断为什么保留或修正；两份材料各用一句可定位的原语短引，"
                 "明确末尾舞台指示、人物台词、鲁迅本人的说法和你由此所作的推断。")
            state["recovery_duration_s"] = round(time.time() - state["recovery_started_utc"], 2)
            verify_recovery(folder, state, args.materials.resolve())
        state.update(status="completed")
        state.pop("error", None)
    except Exception as error:  # noqa: BLE001 - persist the failed operation so an explicit retry can resume
        state.setdefault("interruptions", []).append({"step": state.get("active_step"), "reason": str(error)})
        state.update(status="failed", error=str(error))
    finally:
        from misaka.cli.trace import report
        save(folder / "trace.json", report(state["trace_id"]))
        state["duration_s"] = (recovery_duration(folder, state) if args.recover_notes and "recovery_duration_s" in state
                               else round(time.time() - state["started_utc"], 2))
        save(state_file, state)
    print(state["status"], state.get("active_step"), flush=True)
    return int(state["status"] != "completed")


if __name__ == "__main__":
    raise SystemExit(main())
