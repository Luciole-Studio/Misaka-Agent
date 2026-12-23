"""Long-form 1906 earthquake press study on one persistent Misaka session.

Prepare the named editions from the Library of Congress first, then run the
study against the configured Westlake route. The two process phases share
the same session file and project-scoped LCM database.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from run_studies import ENDPOINT, MODEL, configure, recover_limited_turn, save

EDITION_IDS = ("18-evening", "18-paducah", "19-combined", "20-herald", "21-call", "22-call")
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
TOPIC = re.compile(r"earthquake|earth.quake|San Fran[ce][il]sco|San Francisco|stricken city|relief camp|earth shock|temblor|quake|conflagration", re.IGNORECASE)
NEARBY = re.compile(r"California|Oakland|San Francisco|Frisco|Golden Gate|Bay City|Market Street", re.IGNORECASE)


def fetch_xml(url, path):
    if path.is_file():
        return ET.parse(path).getroot()
    if urlparse(url).hostname != "tile.loc.gov":
        raise ValueError("Unrecognized source for LOC issue files")
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "Misaka historical newspaper research"}), timeout=40) as response:
                data = response.read()
            break
        except (IncompleteRead, TimeoutError, URLError):
            if attempt == 2:
                raise
            time.sleep(1 + attempt)
    root = ET.fromstring(data)
    path.write_bytes(data)
    return root


def sections(image):
    width = int(image.attrib["WIDTH"])
    for i, block in enumerate(image.findall(".//{*}TextBlock"), 1):
        lines = [" ".join(word.get("CONTENT", "") for word in line.findall("{*}String"))
                 for line in block.findall("{*}TextLine")]
        text = "\n".join(filter(None, lines))
        if len(text.strip()) < 24:
            continue
        left = round(100 * int(block.get("HPOS", "0")) / width)
        right = round(100 * (int(block.get("HPOS", "0")) + int(block.get("WIDTH", "0"))) / width)
        yield i, f"[OCR block {i} {block.get('ID', '')}; horizontal extent {left}–{right}%]", text


def edition_pages(materials, folder, edition):
    source = json.loads((materials / f"{edition}.json").read_text(encoding="utf-8"))
    resource = source["resource"]
    base = resource["pdf"].rsplit("/", 1)[0] + "/"
    issue_url = base + base.rstrip("/").split("/")[-1] + ".xml"
    issue = fetch_xml(issue_url, folder / f"{edition}-issue.xml")
    files = {row.attrib["ID"]: row.find("{*}FLocat").attrib[XLINK_HREF]
             for row in issue.findall(".//{*}file[@USE='ocr']")}
    pages = []
    for n, page in enumerate(issue.findall(".//{*}structMap/{*}div/{*}div"), 1):
        name = next((files[f.attrib["FILEID"]] for f in page.findall("{*}fptr") if f.attrib["FILEID"] in files), None)
        if not name:
            continue
        page_id = f"{edition}-p{n:02}"
        text_path = folder / f"{page_id}.txt"
        original = materials / f"{edition}.xml" if n == 1 else folder / f"{edition}-p{n}.xml"
        ocr_url = urljoin(base, name)
        raw = fetch_xml(ocr_url, original)
        image = raw.find(".//{*}Page")
        retained = []
        for _, label, text in sections(image):
            if not TOPIC.search(text):
                continue
            if n != 1 and not NEARBY.search(text) and len(TOPIC.findall(text)) < 2:
                continue
            retained.append(label + "\n" + text)
        if retained:
            url = resource["url"].split("?")[0] + f"?sp={n}"
            title = source["item"]["title"]
            body = f"{page_id} | {title} | LOC image {n}; printed {image.get('PRINTED_IMG_NR', '?')}\n{url}\n\n" + "\n\n".join(retained)
            text_path.write_text(body + "\n", encoding="utf-8")
            pages.append({"id": page_id, "edition": edition, "image": n, "title": title, "url": url,
                          "issue_url": issue_url, "alto_url": ocr_url, "ocr_blocks": len(retained),
                          "chars": len(body), "text_file": text_path.name})
    return pages


def prepare(materials, folder):
    folder.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        groups = list(pool.map(lambda ed: edition_pages(materials, folder, ed), EDITION_IDS))
    pages = [page for group in groups for page in group]
    save(folder / "catalog.json", pages)
    print(json.dumps({"editions": len(groups), "selected_pages": len(pages),
                      "selected_characters": sum(page["chars"] for page in pages)}), flush=True)


def page_groups(catalog):
    groups, batch, length = [], [], 0
    for page in catalog:
        if batch and (page["edition"] != batch[0]["edition"] or length + page["chars"] > 11000 or len(batch) >= 2):
            groups.append(batch)
            batch, length = [], 0
        batch.append(page)
        length += page["chars"]
    if batch:
        groups.append(batch)
    return groups


def missing_front_sections(materials, pages_folder, catalog):
    """Read the other front-page blocks too, including continuations without a place name."""
    for page in catalog:
        if page["image"] != 1:
            continue
        seen = (pages_folder / page["text_file"]).read_text(encoding="utf-8")
        shown = {int(n) for n in re.findall(r"\[OCR block (\d+)", seen)}
        image = ET.parse(materials / (page["edition"] + ".xml")).find(".//{*}Page")
        blocks = [label + "\n" + text for n, label, text in sections(image) if n not in shown]
        if blocks:
            yield page["id"], page["title"] + " | LOC image 1\n" + page["url"] + "\n\n" + "\n\n".join(blocks)


def checkpoints(manager):
    return [{"id": row["id"], "summary": row["summary"], "tokens_before": row["tokensBefore"],
             "nodes": len(((row.get("details") or {}).get("lcm") or {}).get("nodes", []))}
            for row in manager.getBranch() if row["type"] == "compaction"]


async def phase(folder, number, materials, retry=False, continue_final=False):
    from misaka.cli import bootstrap
    from misaka.cli.setup import setupCli
    from misaka.cli.trace import report
    from misaka.config import get_agent_dir
    from misaka.core.platform.session import open_session
    from misaka.core.runtime_trace import trace_scope
    from misaka.core.wiring import Assembly, SessionSpec, build_extensions
    from misaka.utils.values import read_field

    configure(folder)
    os.environ.update(LCM_EMBEDDINGS_ENABLED="false", LCM_ASSERTION_EXTRACTION_ENABLED="false",
                      LCM_PROACTIVE_RECALL_ENABLED="false", LCM_TEMPORAL_ROLLUPS_ENABLED="false")
    workspace = folder / "project"
    workspace.mkdir(exist_ok=True)
    os.chdir(workspace)
    setupCli()
    bootstrap.install(check_settings=False)
    state_file = folder / "progress.json"
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {
        "model": MODEL, "endpoint": ENDPOINT, "next_group": 0, "turns": [], "processes": [], "started": time.time()}
    if continue_final:
        if number != 2 or retry or (folder / "answer.md").exists() or state["next_group"] != state["group_count"]:
            raise ValueError("Continuation needs a truncated final on the reopened, fully read archive.")
        retry = True
    phases = {proc["phase"] for proc in state["processes"]}
    if phases != set(range(1, number + int(retry))) or (retry and not state["processes"][-1].get("end")):
        raise ValueError("Phase and saved history disagree")
    spec = SessionSpec(profile_dir=get_agent_dir(), role="last-order", workspace=str(workspace), kind="bare")
    lcm, = [x for x in build_extensions(spec) if x["name"] == "misaka_lcm"]
    base = ["--provider", "westlake", "--model", MODEL, "--thinking", "off", "--no-extensions",
            "--extension", "builtin:misaka_lcm",
            "--tools", "lcm_grep,lcm_expand", "--system-prompt",
            ("你是研究1906年地震消息传播的史学研究者。输入的报纸为国会图书馆原版OCR，文字可能误识别。"
            "按刊登当时可知的事实作答。数字、引语和出处可追溯。保留作者的消息来源和未核实说法。"
            "版面横向位置来自OCR矩形，不能当作经图像核验的栏号。只使用本会话提供的资料。")]
    session_flags = ["--session", state["session_file"]] if number > 1 or retry else ["--session-dir", str(folder / "sessions")]
    runtime, session, error = await open_session(base + session_flags, str(workspace),
                                                 Assembly(extension_factories=[lcm], custom_tools=[], parts=[]))
    if error or session is None:
        raise RuntimeError(error or "Session unavailable")
    catalog = json.loads((folder / "pages/catalog.json").read_text(encoding="utf-8"))
    groups = page_groups(catalog)
    initial_checkpoints = checkpoints(session.sessionManager)
    if (number > 1 or retry) and session.sessionId != state["session_id"]:
        raise ValueError("Reopened a different session")
    active = session.getActiveToolNames()
    if not session._hasContextEngine() or not {"lcm_grep", "lcm_expand"} <= set(active):
        await runtime.dispose()
        raise RuntimeError(f"Missing required LCM activation: engine={session._hasContextEngine()}, tools={active}")
    if session.model.provider != "westlake" or session.model.id != MODEL or session.model.baseUrl.rstrip("/") != ENDPOINT:
        raise RuntimeError("The session selected an unexpected model route")
    proc = {"pid": os.getpid(), "phase": number, "begin": time.time(), "checkpoint_ids_at_open": [
        event["id"] for event in initial_checkpoints], "active_tools": active}
    state.update(session_id=session.sessionId, session_file=session.sessionManager.getSessionFile(),
                 model_window=session.model.contextWindow, group_count=len(groups))
    state["processes"].append(proc)
    save(state_file, state)
    turns_dir = folder / "turns"
    turns_dir.mkdir(exist_ok=True)
    events = []

    def record(event):
        if read_field(event, "type") == "compaction_end":
            result = read_field(event, "result")
            events.append({"cause": read_field(event, "reason"), "aborted": read_field(event, "aborted"),
                           "result": read_field(result, "summary"), "tokens_before": read_field(result, "tokensBefore"),
                           "projected_tokens_after": read_field(result, "estimatedTokensAfter")})

    session.subscribe(record)

    async def ask(label, prompt):
        nonlocal retry
        prompt_file = turns_dir / (label + "-prompt.txt")
        if retry:
            if prompt_file.read_text(encoding="utf-8").rstrip() != prompt.rstrip():
                raise RuntimeError("The pinned newspaper material changed")
            saved = next((turn for turn in state["turns"] if turn["label"] == label), None)
            if saved:
                return (turns_dir / (label + "-answer.md")).read_text(encoding="utf-8"), saved["tools"]
            prompt = await recover_limited_turn(session, prompt)
            retry = False
        else:
            prompt_file.write_text(prompt + "\n", encoding="utf-8")
        start = time.monotonic()
        prior = len(session.sessionManager.getEntries())
        mark = len(events)
        with trace_scope(None, True):
            await asyncio.wait_for(session.prompt(prompt), timeout=600)
        elapsed = time.monotonic() - start
        added = session.sessionManager.getEntries()[prior:]
        assistants = [row for row in added if row.get("type") == "message" and read_field(row.get("message"), "role") == "assistant"]
        last = assistants[-1]["message"] if assistants else None
        answer = session.getLastAssistantText() if last is not None else ""
        stop = read_field(last, "stopReason")
        if not answer or stop != "stop":
            raise RuntimeError(f"Turn {label} did not finish: stop={stop}, {str(read_field(last, 'errorMessage') or '')[:180]}")
        (turns_dir / (label + "-answer.md")).write_text(answer + "\n", encoding="utf-8")
        tools = []
        for row in added:
            message = row.get("message")
            if row.get("type") != "message" or read_field(message, "role") != "toolResult":
                continue
            text = "\n".join(read_field(block, "text", "") for block in read_field(message, "content", []))
            item = {"name": read_field(message, "toolName"), "error": read_field(message, "isError"), "id": row["id"]}
            if item["name"] == "lcm_expand":
                start_json = text.find("{")
                if start_json >= 0:
                    try:
                        data, _ = json.JSONDecoder().raw_decode(text[start_json:])
                    except ValueError:
                        data = {}
                    item["source_type"] = data.get("source_type")
                    item["store_id"] = data.get("store_id")
                    item["early_edition"] = "18-evening-p01" in str(data.get("content", ""))
            tools.append(item)
        result = {"label": label, "phase": number, "seconds": round(elapsed, 3), "tools": tools,
                  "compactions": events[mark:], "assistant_calls": len(assistants)}
        state["turns"].append(result)
        state["checkpoints"] = checkpoints(session.sessionManager)
        save(state_file, state)
        print(label, "complete", "checkpoints", len(state["checkpoints"]), "seconds", result["seconds"], flush=True)
        return answer, tools

    try:
        if continue_final:
            retry = False
            branch = [entry for entry in session.sessionManager.getBranch() if entry["type"] == "message"]
            previous = branch[-1]["message"]
            if read_field(previous, "role") != "assistant" or read_field(previous, "stopReason") != "length":
                raise RuntimeError("The active final was not cut short by the provider.")
            original = (turns_dir / "final-prompt.txt").read_text(encoding="utf-8").strip()
            user = next(item["message"] for item in reversed(branch) if read_field(item["message"], "role") == "user")
            content = read_field(user, "content")
            query = content if isinstance(content, str) else "".join(read_field(c, "text", "") for c in content)
            if query.strip() != original:
                raise ValueError("The active turn no longer matches the report task.")
            first = "".join(read_field(c, "text", "") for c in read_field(previous, "content", []))
            (turns_dir / "final-cut.md").write_text(first, encoding="utf-8")
            extra, _ = await ask("final-continue", "上篇报告触及输出上限。请从原文末尾紧接断句继续，"
                                 "只写未完成的部分，给出证据与限制。沿用上文已完成的回读和定位，不重复开头。"
                                 "补写控制在 2200 字以内。末尾断句如下。\n" + first[-240:])
            (folder / "answer.md").write_text(first + extra + "\n", encoding="utf-8")
            return
        if number == 2:
            _, tools = await ask("resume-read", "请从本会话所存资料回读4月18日纽约 The Evening World 的头版，版号 18-evening-p01。"
                                 "用 lcm_grep 查原始用户输入（role=user，先按带引号的版号查），"
                                 "用 lcm_expand(store_id=..., content_offset=0) 打开命中的原始消息；"
                                 "必要时按 content_offset 分页。报告一个当日尚未核实的具体数字或断言，"
                                 "给出报头、期日、版面定位及一小段能在早期 OCR 中找到的原文。"
                                 "若摘要和原文有出入，以原文为当日报道的依据。")
            if not any(t.get("source_type") == "raw_message" and t.get("early_edition") for t in tools):
                raise ValueError("Resumed session did not read a raw source through LCM")
        for i in range(state["next_group"], len(groups)):
            batch = groups[i]
            pages = [p["id"] for p in batch]
            body = "\n\n".join((folder / "pages" / p["text_file"]).read_text(encoding="utf-8") for p in batch)
            prompt = ("阅读以下同一期原始报纸的相关版块，为随后跨报核对写一段中文工作笔记。"
                      "保留一至两项会改变时间线的观察、刊登位置与消息来源。若与前报同用电讯或只有传闻，请说明。"
                      "必要时注明 OCR 疑字；优先提取本批新增信息，120字以内。此轮使用下面的原文。\n\n" + body)
            if os.getenv("MISAKA_TRIAL_SHORT_NOTES") == "1":
                prompt += ("\n\n以上是原始材料。工作笔记只写一条，按“期日版位｜消息来源｜一项新事实及疑点”写成一行。"
                           "目标 65 个字符，上限 120 个字符，标点、空格、字母、数字都计入。省略标题、复述和自评。")
            note, _ = await ask(f"batch-{i + 1:03}", prompt)
            state["turns"][-1].update(note_chars=len(note.strip()), within_limit=len(note.strip()) <= 120)
            state["next_group"] = i + 1
            state["turns"][-1]["pages"] = pages
            save(state_file, state)
            if number == 1 and any(c["summary"] == "LCM compacted" for c in state["checkpoints"]):
                break
        if number == 2:
            for page_id, text in missing_front_sections(materials, folder / "pages", catalog):
                await ask("front-check-" + page_id,
                          "补读该期头版此前主题检索没有命中的栏块。短电、标题、接续段可能不再写地名。"
                          "核对它们是否改变本期的来源、时间或说法，60字以内；材料不足请直说。\n\n" + text)
            answer, _ = await ask("final", "请写成中文史料研究报告，重建1906年4月18日至22日旧金山地震及火灾的信息流。"
                                  "列出报刊、日期、印刷版面或LOC影像序号及可核对的栏位置。以少量有出处的原文支撑关键节点。"
                                  "分别判断同源电讯与真正独立印证；列出一个当时报告和后来报告的可证变化，"
                                  "若不能证明是正式更正，明确它是数字更新、冲突报道或未决。"
                                  "完稿前再用 lcm_grep 与 lcm_expand 核对4月18日纽约晚报的原始用户材料，"
                                  "结合回读的证据，保护当时报道的原意。"
                                  "注意范围与 OCR 局限。根据真正提供过的版面作答，勿按后来的历史补写。")
            (folder / "answer.md").write_text(answer + "\n", encoding="utf-8")
    finally:
        try:
            await runtime.dispose()
        finally:
            proc["end"] = time.time()
            save(state_file, state)
            save(folder / f"trace-phase{number}.json", report(session.sessionId))


def summarize(folder):
    state = json.loads((folder / "progress.json").read_text(encoding="utf-8"))
    trace = json.loads((folder / "trace-phase2.json").read_text(encoding="utf-8"))
    catalog = json.loads((folder / "pages/catalog.json").read_text(encoding="utf-8"))
    usage = trace["usage"]
    confirmed = usage["provider_confirmed"]
    receipts = confirmed["receipts"]
    input_sizes = [r["tokens"]["input"] + r["tokens"]["cache_read"] + r["tokens"]["cache_write"]
                   for r in receipts if r["purpose"] == "main" and r["status"] == "reported"]
    checkpoints_by_turn = [{"turn": t["label"], **event} for t in state["turns"]
                           for event in t["compactions"] if event["result"] == "LCM compacted"]
    stored = [json.loads(line) for line in Path(state["session_file"]).read_text(encoding="utf-8").splitlines()]
    nodes = {node["id"]: node for row in stored if row.get("type") == "compaction"
             for node in ((row.get("details") or {}).get("lcm") or {}).get("nodes", [])}
    truncated_nodes = [key for key, node in nodes.items() if "deterministic truncation" in node["summary"]]
    readbacks = [{"turn": t["label"], **tool} for t in state["turns"] if t["phase"] == 2
                 for tool in t["tools"] if tool.get("source_type") == "raw_message" and tool.get("early_edition")]
    # Session entries also include work done during an interrupted answer whose prompt
    # succeeded but whose terminal receipt did not yet reach progress.json.
    raw_checkpoints = [e["id"] for e in stored if e.get("type") == "compaction"
                       and e.get("summary") == "LCM compacted"]
    verified = []
    early = (folder / "turns/batch-001-prompt.txt").read_text(encoding="utf-8").strip()
    for row in stored:
        msg = row.get("message") or {}
        if msg.get("role") != "toolResult" or msg.get("toolName") != "lcm_expand" or msg.get("isError"):
            continue
        text = "".join(b.get("text", "") for b in msg.get("content", []) if b.get("type") == "text")
        try:
            part = json.JSONDecoder().raw_decode(text[text.index("{"):])[0]
        except (ValueError, TypeError):
            continue
        if (part.get("source_type") != "raw_message" or part.get("role") != "user"
                or part.get("content_offset") != 0 or part.get("content_truncated") is not False):
            continue
        raw = part.get("content", "")
        if isinstance(raw, str) and raw.lstrip().startswith("["):
            try:
                raw = json.loads(raw)
            except ValueError:
                continue
        text = ("".join(b["text"] for b in raw if isinstance(b,dict) and b.get("type") == "text")
                if isinstance(raw, list) else raw)
        if isinstance(text, str) and text.strip() == early:
            verified.append(row["id"])
    front = [len(p.read_text(encoding="utf-8").strip()) for p in sorted((folder / "turns").glob("front-check-*-answer.md"))]
    process_ids = [p["pid"] for p in state["processes"]]
    costs = confirmed["estimated_cost_usd"] if not confirmed["unpriced_requests"] else None
    lengths = [len(p.read_text(encoding="utf-8").strip()) for p in sorted((folder / "turns").glob("batch-*-answer.md"))]
    output = {"all_checkpoint_ids": raw_checkpoints, "full_first_prompt_readback_ids": verified,
              "front_lengths": front, "front_within_limit": sum(n <= 60 for n in front),
              "note_lengths": lengths, "notes_within_limit": sum(n <= 120 for n in lengths),
              "model": MODEL, "endpoint": ENDPOINT, "session_id": state["session_id"],
              "editions": len({p["edition"] for p in catalog}), "pages": len(catalog),
              "processed_groups": state["next_group"], "total_groups": state["group_count"],
              "process_ids": process_ids, "resumed_checkpoints": next(
                  p["checkpoint_ids_at_open"] for p in state["processes"] if p["phase"] == 2),
              "published_compactions": checkpoints_by_turn, "verified_early_raw_readbacks": readbacks,
              "unique_published_summary_nodes": len(nodes), "nodes_with_deterministic_truncation": truncated_nodes,
              "configured_window": state["model_window"], "peak_provider_reported_main_input": max(input_sizes),
              "peak_reported_pct_of_window": round(max(input_sizes) * 100 / state["model_window"], 2),
              "seconds": round(state["processes"][-1]["end"] - state["started"], 2),
              "http_attempts": usage["http_attempts"], "requests": usage["requests"],
              "reported_tokens": usage["reported_tokens"], "missing": confirmed["missing"],
              "partial": confirmed["partial"], "conflicting": confirmed["conflicting"],
              "by_purpose": confirmed["by_purpose"], "estimated_cost_usd": costs,
              "unpriced_confirmed_requests": confirmed["unpriced_requests"],
              "reported_model_routes": sorted({(r.get("provider"), r.get("model")) for r in receipts if r.get("model")}),
              "answer_file": "answer.md"}
    save(folder / "results.json", output)
    return output


def run(folder, materials):
    if not (folder / "pages/catalog.json").is_file():
        raise ValueError("Prepare the public newspaper pages before starting")
    if (folder / "progress.json").exists():
        raise ValueError("This evidence directory already contains a study")
    for number in (1, 2):
        command = [sys.executable, "-B", "-u", str(Path(__file__).resolve()), "--materials", str(materials),
                   "--out", str(folder), "--phase", str(number)]
        subprocess.run(command, check=True)
    summarize(folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--materials", type=Path, required=True, help="Original 04 newspaper material directory")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--report", action="store_true", help="Rebuild results from the saved receipts")
    parser.add_argument("--phase", type=int, choices=[1, 2])
    parser.add_argument("--continue-final", action="store_true", help="Resume only a length-limited final article")
    parser.add_argument("--resume-rate-limited", action="store_true")
    args = parser.parse_args()
    folder = args.out.resolve()
    if args.prepare:
        prepare(args.materials.resolve(), folder / "pages")
    elif args.report:
        summarize(folder)
    elif args.continue_final:
        asyncio.run(phase(folder, 2, args.materials.resolve(), continue_final=True))
        summarize(folder)
    elif args.phase:
        asyncio.run(phase(folder, args.phase, args.materials.resolve(), args.resume_rate_limited))
    else:
        run(folder, args.materials.resolve())


if __name__ == "__main__":
    main()
