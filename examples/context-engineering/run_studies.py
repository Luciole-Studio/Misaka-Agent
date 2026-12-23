"""Run the standard research tasks on a fixed Chat Completions route through Misaka."""

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
MODEL = "deepseek-flash"
ENDPOINT = "https://hpc-api.westlake.edu.cn/v1"
DOC_TOOLS = {"doc_list", "doc_read", "doc_find", "doc_verify"}


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def configure(folder):
    if not os.environ.get("MISAKA_WESTLAKE_API_KEY"):
        raise RuntimeError("Set MISAKA_WESTLAKE_API_KEY for the selected Westlake route.")
    home = folder / "home"
    home.mkdir(parents=True, exist_ok=True)
    os.environ.update(MISAKA_HOME=str(home), MISAKA_OFFLINE="1", PYTHONUTF8="1")
    model = {"id": MODEL, "name": MODEL, "contextWindow": 128000, "maxTokens": 8192}
    if os.getenv("MISAKA_TRIAL_EFFORT") == "none":
        model.update(reasoning=True, thinkingLevelMap={"off": "none"},
                     compat={"thinkingFormat": "openai", "supportsReasoningEffort": True})
    save(home / "models.json", {"providers": {"westlake": {"baseUrl": ENDPOINT,
         "api": "openai-completions", "apiKey": "$MISAKA_WESTLAKE_API_KEY", "models": [model]}}})
    save(home / "settings.json", {"defaultProvider": "westlake", "defaultModel": MODEL,
         "defaultThinkingLevel": "off", "cacheWarming": "off", "retry": {"enabled": False},
         "auxiliary": {"compression": {"provider": "westlake", "model": MODEL}}})


def prepare_sources(task, materials, workspace, *, supplement=False):
    from misaka.core.documents import index as corpus

    inventory = []
    destination = workspace / "sources" / ("supplement" if supplement else "")
    destination.mkdir(parents=True, exist_ok=True)
    for source in task["sources"]:
        readable = [name for name in source["local_files"] if Path(name).suffix.lower() in {".txt", ".md"}]
        if not readable:
            raise ValueError(f"No readable research material for {source['id']}")
        for name in readable:
            src = (materials / name).resolve()
            if not src.is_relative_to(materials) or not src.is_file():
                raise ValueError(f"Missing source {name}")
            label = source["id"] if len(readable) == 1 else source["id"] + "-" + src.stem
            path = destination / (label + src.suffix)
            shutil.copyfile(src, path)
            doc_id, pages = corpus.ingest(str(path), label, False, None, str(workspace))
            inventory.append({"source": label, "doc_id": doc_id, "pages": pages, "url": source["url"],
                              "edition": source.get("edition", ""), "material": name})
    return inventory


async def recover_limited_turn(session, original):
    """Preserve the failed branch, and never repeat an already executed tool turn."""
    from misaka.utils.values import read_field
    rows = [e for e in session.sessionManager.getBranch() if e["type"] == "message"]
    last = rows[-1]["message"]
    if (read_field(last, "role") != "assistant" or read_field(last, "stopReason") != "error"
            or "429" not in str(read_field(last, "errorMessage"))):
        raise RuntimeError("Expected a terminal HTTP 429 in the original session.")
    user = next(row for row in reversed(rows) if read_field(row["message"], "role") == "user")
    content = read_field(user["message"], "content")
    text = content if isinstance(content, str) else "".join(read_field(c, "text", "") for c in content)
    if text.strip() != original.strip():
        raise RuntimeError("The saved prompt does not match the selected turn.")
    if user["id"] == rows[-2]["id"]:
        result = await session.navigateTree(user["id"])
        if result.get("cancelled") or session.sessionManager.getLeafId() != user.get("parentId"):
            raise RuntimeError("Could not reopen the original branch point.")
        return original
    return "刚才的服务限流中断了这一轮。请沿用上文已完成的检索结果，继续这次研究，按原问题交付。"


async def study(task, materials, folder, resume=False, supplement=False, complete_draft=False, limited=False,
                review=None, *, survey_archive=None):
    from misaka.cli import bootstrap
    from misaka.cli.setup import setupCli
    from misaka.cli.trace import report
    from misaka.core.documents.wiring import documents
    from misaka.core.platform.session import open_session
    from misaka.core.runtime_trace import trace_scope
    from misaka.core.wiring import Assembly, ToolCollector

    configure(folder)
    workspace = folder / "project"
    workspace.mkdir(exist_ok=True)
    os.chdir(workspace)
    setupCli()
    bootstrap.install(check_settings=False)
    inventory = (json.loads((folder / "sources.json").read_text(encoding="utf-8")) if (resume or complete_draft or limited or review) and not supplement
                 else prepare_sources(task, materials, workspace, supplement=supplement))
    if supplement or not (folder / "sources.json").exists():
        save(folder / ("supplement-sources.json" if supplement else "sources.json"), inventory)
    collector = ToolCollector()
    documents.register(collector)
    tools = [tool for tool in collector.tools if tool.name in DOC_TOOLS]
    if task["id"] == "08":
        from employment_tool import add_employment_tool
        add_employment_tool(tools, materials / "08", survey_archive=survey_archive)
    assembly = Assembly(extension_factories=[], custom_tools=tools, parts=[])
    flags = ["--session-dir", str(folder / "sessions"), "--provider", "westlake", "--model", MODEL,
             "--thinking", "off", "--no-extensions", "--tools", ",".join(t.name for t in tools),
             "--system-prompt", ("你是人文社科研究者。用文档工具阅读工作区的固定来源，作答时给出可核对的出处。"
             "引用须能在对应材料中定位。识别实际证据缺口。直接写研究成果。")]
    prior = {}
    output = folder / "review" if review else folder
    if resume or supplement or complete_draft or limited or review:
        prior = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        matches = list((folder / "sessions").glob("*" + prior["session"] + ".jsonl"))
        if len(matches) != 1:
            raise RuntimeError("Cannot identify the original research session")
        flags.extend(["--session", str(matches[0])])
    runtime, session, error = await open_session(flags, str(workspace), assembly)
    if error or not session:
        raise RuntimeError(error or "Session creation failed")
    sid = session.sessionId
    start = time.monotonic()
    try:
        if session.model.provider != "westlake" or session.model.id != MODEL or session.model.baseUrl.rstrip("/") != ENDPOINT:
            raise RuntimeError("Unexpected model route")
        if prior and sid != prior["session"]:
            raise RuntimeError("Reopened a different session")
        catalogue = "\n".join(f"{r['source']} | {r['doc_id']} | {r['pages']}页 | {r['url']} | {r.get('edition', '')}"
                              for r in inventory)
        prompt = task["prompt"] + "\n\n本次固定材料（文档 ID、索引总页数、版本来源）\n" + catalogue
        if review:
            prompt = ("独立复核者对初稿提出以下待核实的问题。请使用文档工具回查原材料，"
                      "说明哪些判断保留或修正及其依据，提交可单独阅读的完整修订稿，"
                      "不要提及工作流。篇幅控制在约1800字。\n" + review + "\n原任务\n" + prompt)
            (output / "prompt.txt").write_text(prompt, encoding="utf-8")
        elif supplement:
            prompt = ("材料已按原始出版物重新核对。请用下面指定的最新版文档 ID 查阅，核实上一稿中有关材料缺失、"
                      "引用归属、日期或计算口径的判断，交付简短勘误。已有结论若成立，只说明回查所得。"
                      "经济学任务须用原始数据先计算，再用表3原表和代码簿核对。\n" + catalogue)
            (folder / "supplement-prompt.txt").write_text(prompt, encoding="utf-8")
        elif complete_draft:
            prompt = ("前一轮达到输出上限时没有交付可见的主体正文。请根据本会话已读材料交付一份可独立阅读的完整研究稿，"
                      "含三项研究各自的数据、方法、结果、分歧和准确的文献版本。请直接从正文开始，控制在约1800字。\n"
                      + task["prompt"] + "\n" + catalogue)
            (folder / "complete-draft-prompt.txt").write_text(prompt, encoding="utf-8")
        elif limited:
            prompt = await recover_limited_turn(session, (folder / "prompt.txt").read_text(encoding="utf-8"))
            save(folder / f"interruption-{time.time_ns()}.json", prior)
        elif not resume:
            (folder / "prompt.txt").write_text(prompt, encoding="utf-8")
        save(output / "run.json", {"id": task["id"], "status": "running", "session": sid,
             "provider": "westlake", "endpoint": ENDPOINT, "model": MODEL,
             "pricing": "no price supplied by this gateway profile", "started_utc": prior.get("started_utc", time.time())})
        continuation = ("上条研究稿达到了输出长度上限。请从中断位置续完尚未完成的结论和必要出处，"
                        "不重抄已有引文或表格，尽量在900个汉字以内收束。")
        destination = output / ("supplement.md" if supplement else "completed-draft.md" if complete_draft else "answer.md")
        chunks = [destination.read_text(encoding="utf-8").rstrip()] if resume and not supplement else []
        next_prompt = continuation if chunks else prompt
        with trace_scope(None, True):
            for part in range(len(chunks), 3):
                await asyncio.wait_for(session.prompt(next_prompt), timeout=900)
                last = session.agent.state.messages[-1]
                stop = getattr(last, "stopReason", None)
                final = "\n".join(b.text for b in getattr(last, "content", ()) if getattr(b, "type", None) == "text").strip()
                if stop not in ("stop", "length") or (not final and stop == "stop"):
                    raise RuntimeError(f"No finished study (stop={stop}): {str(getattr(last, 'errorMessage', ''))[:280]}")
                if final:
                    chunks.append(final)
                    destination.write_text("\n\n".join(chunks) + "\n", encoding="utf-8")
                if stop == "stop":
                    break
                next_prompt = continuation if chunks else "输出上限前未收到可见正文。请直接交付完整的研究稿，约1800字，依据本轮材料。\n" + task["prompt"]
        return {"id": task["id"], "status": "truncated" if stop == "length" else "completed",
                "parts": len(chunks), "supplement": supplement, "complete_draft": complete_draft, "session": sid,
                "started_utc": prior.get("started_utc", time.time() - (time.monotonic() - start)),
                "duration_s": round(prior.get("duration_s", 0.0) + time.monotonic() - start, 2),
                "provider": "westlake", "model": MODEL, "endpoint": ENDPOINT, "stop": stop}
    finally:
        try:
            await runtime.dispose()
        finally:
            save(output / "trace.json", report(sid))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--materials", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--tasks", nargs="+", required=True)
    p.add_argument("--jobs", type=int, default=2)
    p.add_argument("--survey-archive", type=Path, help="Authorize the original survey ZIP for task 08.")
    p.add_argument("--review", type=Path, help="JSON of independent review questions keyed by task id.")
    p.add_argument("--resume-rate-limited", action="store_true", help="Continue an interrupted HTTP 429 turn.")
    p.add_argument("--finish-truncated", action="store_true", help="Continue a length-limited answer in its original session.")
    p.add_argument("--supplement-materials", action="store_true", help="Index corrected source material and append an erratum in the same session.")
    p.add_argument("--complete-draft", action="store_true", help="Recover a completed session whose first truncated response had no visible draft.")
    p.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args()
    args.materials, args.out = args.materials.resolve(), args.out.resolve()
    if args.survey_archive is not None:
        args.survey_archive = args.survey_archive.resolve(strict=True)
    tasks = {t["id"]: t for t in json.loads((HERE / "tasks.json").read_text(encoding="utf-8-sig"))}
    if any(k not in tasks for k in args.tasks):
        p.error("Unknown task in manifest")
    if args.worker:
        key, = args.tasks
        folder = args.out / (key + "-standard")
        old = folder / "run.json"
        output = folder / "review" if args.review else folder
        note = None
        previous = json.loads(old.read_text(encoding="utf-8")) if old.exists() else {}
        resume = args.finish_truncated and previous.get("status") == "truncated" and previous.get("parts", 1) < 3
        supplement = args.supplement_materials and previous.get("status") in {"completed", "truncated"} and not previous.get("supplement")
        complete_draft = args.complete_draft and previous.get("status") == "completed" and not previous.get("complete_draft")
        limited = args.resume_rate_limited and previous.get("status") == "failed" and "429" in previous.get("error", "")
        if args.resume_rate_limited and not limited:
            p.error("Only interrupted 429 requests can be resumed this way.")
        if args.review:
            note = json.loads(args.review.read_text(encoding="utf-8"))[key]
            if (not isinstance(note, str) or not note.strip() or previous.get("status") != "completed"
                    or output.exists() or resume or supplement or complete_draft or limited):
                p.error("Review requires a completed original study and a fresh review folder.")
        if old.exists() and not (resume or supplement or complete_draft or limited or note):
            p.error("This task already has a run; use a separate output directory for a new trial.")
        output.mkdir(parents=True, exist_ok=not args.review)
        try:
            status = asyncio.run(study(tasks[key], args.materials, folder, resume, supplement, complete_draft, limited,
                                       note, survey_archive=args.survey_archive))
        except Exception as error:  # noqa: BLE001 - save a failed run for the parent and retain the session
            prior = output / "run.json"
            status = json.loads(prior.read_text(encoding="utf-8")) if prior.exists() else {"id": key}
            status.update(status="failed", error_type=type(error).__name__, error=str(error)[:500])
        save(output / "run.json", status)
        print(key, status["status"], flush=True)
        return 0 if status["status"] == "completed" else 1

    def run(key):
        return subprocess.call([sys.executable, "-B", "-u", str(Path(__file__).resolve()),
              "--worker", "--materials", str(args.materials), "--out", str(args.out), "--tasks", key,
              *(["--survey-archive", str(args.survey_archive)] if key == "08" and args.survey_archive else []),
              *(["--review", str(args.review.resolve())] if args.review else []),
              *(["--resume-rate-limited"] if args.resume_rate_limited else []),
              *(["--finish-truncated"] if args.finish_truncated else []),
              *(["--supplement-materials"] if args.supplement_materials else []),
              *(["--complete-draft"] if args.complete_draft else [])])

    with ThreadPoolExecutor(max_workers=max(1, min(args.jobs, len(args.tasks)))) as pool:
        return max(pool.map(run, args.tasks))


if __name__ == "__main__":
    raise SystemExit(main())
