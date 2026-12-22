"""Exercise the native Research CLI with public local sources and a fresh isolated Board.

Pass only the initial plan (no reference solutions) to reproduce a fixed-structure run.
Use --resume to resume the same project and --request-id with --choice for an explicit test decision.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from run_studies import ENDPOINT, HERE, MODEL, ROOT, configure, save

PROFILES = ("10032", "10033", "10034", "10035")
PROFILE = {
    "defaultProvider": "westlake",
    "defaultModel": MODEL,
    "defaultThinkingLevel": "off",
}
CONSTRAINTS = """
只使用项目 sources/ 提供的公开材料，不联网。检索后尽量合并相关区间读取。
把能复查的关键依据、反证和实际所读版本写入研究卡。数字须写明单位、样本及原始表格行列。
识别派生文本与原件，区分直接复算与转述。不要将意译填入 quote，quote 只能是逐字短引。
按问题范围交付中文答案，给出精确文件名和必要的行、表或页。只有影响核心结论的重大争议才需要新增路径。
"""


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def stamp(folder):
    items = [
        (p.relative_to(ROOT).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest())
        for p in sorted((ROOT / "misaka").rglob("*.py"))
    ]
    save(folder / "source-stamp.json", items)


def inputs(folder, materials, project, task):
    from misaka.core.documents import index as corpus

    files = {name for source in task["sources"] for name in source["local_files"]}
    if task["id"] == "09":
        files.update(
            "08/" + f
            for f in ("public.dat", "public-table.txt", "codebook.txt", "read.me.txt", "table3-state-facsimile.txt")
        )
    inventory, index = [], []
    for name in sorted(files):
        source = (materials / name).resolve()
        if (
            not source.is_relative_to(materials)
            or not source.is_file()
            or source.suffix not in {".txt", ".pdf", ".dat", ".jp2", ".html"}
        ):
            continue
        if source.suffix == ".pdf" and not source.read_bytes().startswith(b"%PDF-"):
            continue
        relative = Path("sources", source.relative_to(materials))
        dest = project / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        sha = hashlib.sha256(dest.read_bytes()).hexdigest()
        info = {
            "file": relative.as_posix(),
            "sha256": sha,
            "bytes": dest.stat().st_size,
        }
        if dest.suffix in {".txt", ".pdf"}:
            try:
                doc, pages = corpus.ingest(str(dest), workspace=str(project))
                info.update(doc_id=doc, pages=pages)
                index.append(f"{relative.as_posix()} [{doc}] {pages} 页")
            except (ValueError, OSError) as error:
                info.update(index_error=type(error).__name__)
        inventory.append(info)
    if not index:
        raise ValueError("No readable input for this case.")
    by_path = {row["file"]: row["doc_id"] for row in inventory if row.get("doc_id")}
    table = by_path.get("sources/08/table3-state-facsimile.txt")
    paper = by_path.get("sources/09/card-krueger-1994.pdf")
    if table and paper:
        # The first line of this partial transcription explicitly identifies its printed and PDF page.
        name = project / "sources/08/table3-state-facsimile.txt"
        if "PDF page 9, Table 3" in name.read_text(encoding="utf-8-sig").splitlines()[0]:
            corpus.associate_original(table, paper, {1: 9}, workspace=str(project), version="AER 84(4), p. 780")
    save(folder / "sources.json", inventory)
    return "\n".join(index)


def seed(folder, args, project):
    from misaka.config import home
    from misaka.core.platform import cards, tasks
    from misaka.core.research import commands, runs

    task = next(row for row in load(HERE / "tasks.json") if row["id"] == args.case)
    if args.sample:
        values = load(args.sample)
        if set(values) != {"prompt", "files"} or not isinstance(values["files"], list):
            raise ValueError("Provide only a question and a list of local input files.")
        task = {"id": "held-out", "prompt": values["prompt"], "sources": [{"local_files": values["files"]}]}
    project.mkdir(exist_ok=False)
    sources = inputs(folder, args.materials.resolve(), project, task)
    question = task["prompt"] + CONSTRAINTS + "\n索引文档\n" + sources
    for owner in (
        *[home.path("profiles_root") / sid for sid in PROFILES],
        home.path("roles_root") / "last_order",
    ):
        owner.mkdir(parents=True, exist_ok=True)
        save(owner / "settings.json", PROFILE)
        if owner.name in PROFILES:
            (owner / "SOUL.md").write_text(
                "你是一名人文社科研究者。独立核查所分配的材料，完成指定文件后用原生工具提交发现并结算。"
                "直接做本卡需要的工作。同一原件先批量定位，再读取必要上下文。"
                "主张用 misaka_card_note 的 findings 登记，source_file 使用 sources/ 下的具体文件名。"
                "遇到数值计算写清筛选和公式，计算用可复算的 calculation 规格。必要的其他脚本保留代码与依赖。"
                "担任红队时聚焦可能改变结论的问题，不虚构反例。" + CONSTRAINTS,
                encoding="utf-8",
            )
    if args.upgrade_case:
        if args.case != "09" or args.initial_plan:
            raise ValueError("The mid-run choice case requires an unseeded 09.")
        question += (
            "\n本次还要判断样本测量能否排除识别假设不同这一竞争解释。先核算现有证据。"
            "若仍存在会改变核心回答且需要增设独立路径的争议，使用 misaka_research_assess 说明分歧、"
            "已做核验、影响和拟议路径，留待我选择。"
        )
    initial = {
        "case": args.case,
        "question": question,
        "endpoint": ENDPOINT,
        "model": MODEL,
    }
    if args.initial_plan:
        if args.case != "09":
            raise ValueError("Use the fixed plan only with case 09.")
        plan = commands.Plan.model_validate(load(args.initial_plan)).model_dump()
        question += (
            "\n完整研究先按固定三项研究分工完成根节点，独立红队评审并按证据修订。"
            "各自沿测量和识别两条路径完成一个深度为 1 的独立分支，然后对读并形成完整报告。"
            "原始材料和反证须逐项可核查，必须保留修订依据。"
        )
        cards.init_project(str(project), draft_brief=False, git=False)
        with closing(tasks.connect(str(home.path("db")))) as db:
            runs.init(db)
            run = runs.create(
                db,
                workspace=str(project),
                question=question,
                limits={
                    "mode": "deep",
                    "diagnostics": True,
                    "max_depth": 1,
                    "max_nodes": 3,
                    "parallel": 2,
                    "sister_parallel": 3,
                    "max_followups": 0,
                    "max_revisions": 1,
                    "plan_approval": False,
                },
            )
            runs.record_action(
                db,
                run,
                runs.root(db, run["id"]),
                "plan",
                plan,
                session_file=None,
                tool_call_id="fixture-initial-plan",
            )
        initial.update(run_id=run["id"], fixed_initial_plan=plan, question=question)
    save(folder / "input.json", initial)
    return initial


def snapshot(folder, project, phase):
    from misaka.core.platform import tasks
    from misaka.core.research import modes, runs

    db_path = folder / "home/state/board.db"
    if not db_path.is_file():
        return {}
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = tasks.Row
        db.execute("BEGIN")
        latest = runs.latest(db, workspace=str(project))
        if not latest:
            return {}
        rid = latest["id"]
        stats = {
            "run_id": rid,
            "mode": modes.mode(latest),
            "quality": modes.quality(db, latest),
            "status": latest["status"],
            "phase": latest["phase"],
            "ticket": modes.pending(db, latest),
            "decision": modes.decision(db, latest),
            "nodes": len(runs.nodes(db, rid)),
            "budget": modes.phase_budget(db, latest),
            "cards": [],
        }
        for task in runs.tasks(db, rid):
            ids = [
                json.loads(r[0]).get("submitted_event")
                for r in db.execute(
                    "SELECT payload FROM events WHERE task_id=? AND generation=? AND kind='research_v2_settled'",
                    (task["id"], task["generation"]),
                )
            ]
            stats["cards"].append(
                {
                    **{
                        k: task[k]
                        for k in (
                            "id",
                            "research_kind",
                            "branch_id",
                            "generation",
                            "status",
                        )
                    },
                    "settled": ids,
                }
            )
        save(folder / f"board-{phase}.json", stats)
        return stats


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--materials", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--case", choices=[f"{i:02}" for i in range(1, 10)], required=True)
    ap.add_argument("--sample", type=Path, help="Alternate question and public inputs, without answers.")
    ap.add_argument("--mode", choices=("standard", "deep"))
    ap.add_argument("--initial-plan", type=Path)
    ap.add_argument("--upgrade-case", action="store_true")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--request-id")
    ap.add_argument("--choice", choices=("deep", "finish"))
    ap.add_argument("--live", action="store_true", required=True)
    args = ap.parse_args()
    if (args.mode or args.sample) and (args.initial_plan or args.upgrade_case or args.resume):
        raise ValueError("A sample or mode only applies to a fresh, unseeded case.")
    folder = args.out.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    project = folder / "project"
    if (
        bool(args.choice) != bool(args.request_id)
        or (args.choice and not args.resume)
        or args.resume != (folder / "input.json").exists()
    ):
        raise ValueError(
            "Use a new output, or --resume with the original project and both decision flags if choosing."
        )
    if not subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=folder,
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode:
        raise ValueError("Use a folder outside any repository.")
    os.environ.update(
        GIT_CEILING_DIRECTORIES=str(folder),
        PYTHONPATH=str(ROOT),
        MISAKA_OFFLINE="1",
        LCM_PROACTIVE_RECALL_ENABLED="false",
        LCM_EMBEDDINGS_ENABLED="false",
    )
    if not args.resume:
        if (folder / "home").exists() or project.exists():
            raise ValueError("Use a fresh experiment directory.")
        configure(folder)
        save(
            folder / "home/settings.json",
            {
                **PROFILE,
                "research": {"plan_approval": False, "token_cap": 0},
                "extensions": ["-builtin:mcp"],
                "cacheWarming": "off",
                "auxiliary": {"compression": {"provider": "westlake", "model": MODEL}},
            },
        )
        stamp(folder)
        initial = seed(folder, args, project)
        command = (
            ["--resume", initial["run_id"]]
            if args.initial_plan
            else [*(["--mode", args.mode] if args.mode else []), initial["question"], "--diagnostics"]
        )
    else:
        os.environ["MISAKA_HOME"] = str(folder / "home")
        if load(folder / "input.json")["case"] != args.case:
            raise ValueError("Different experiment.")
        command = ["--resume", snapshot(folder, project, "pre-resume")["run_id"]]
        if args.choice:
            command += ["--choice", args.choice, "--request-id", args.request_id]
    phase = str(time.time_ns())

    def cli(name, argv):
        with (
            (folder / f"{name}-{phase}").open("wb") as out,
            (folder / f"stderr-{phase}").open("ab") as err,
        ):
            return subprocess.run(
                [sys.executable, "-B", "-u", "-m", "misaka", *argv],
                cwd=project,
                check=False,
                stdout=out,
                stderr=err,
                stdin=subprocess.DEVNULL,
            ).returncode

    code = cli("research", ["research", *command])
    status = snapshot(folder, project, phase)
    if not status:
        return code or 1
    rid = status["run_id"]
    cli("usage", ["usage", "--run", rid])
    cli("analysis", ["trace", "analyze", rid, "--json"])
    cli("verify", ["research", "verify", rid, "--json"])
    print(args.case, rid, status["status"], status["quality"], flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
