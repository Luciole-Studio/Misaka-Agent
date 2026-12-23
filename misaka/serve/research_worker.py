"""One isolated native headless driver. No credentials or prompts on the command line."""
from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import closing
from pathlib import Path

from misaka.config import CFG, current_config
from misaka.core.platform import processes, tasks
from misaka.core.research import node, runs, workflow
from misaka.core.research.scope import MODELS_ENV, RUN_ENV, SCOPE_ENV


async def drive(con, run, *, resume, text, request_id=None):
    def acknowledge():
        from misaka.serve import research_store
        research_store.finish(con, request_id, "completed")

    return await workflow.run(
        con, dict(current_config()), node.ProcessSpawner(), run_id=run["id"],
        resume=resume, clarification=text,
        handoff=workflow.ResumeHandoff(run["root_session"], acknowledge) if resume else None,
    )


async def watch_parent(con, rid, pid, identity):
    """Settle owned work if the parent exits or the saved plan cannot be approved."""
    while True:
        observed = await asyncio.to_thread(processes.observe_liveness, pid, identity)
        parent_gone = observed.exit_kind in {"gone", "reused"}
        if parent_gone or _plan_spent_cap(con, rid):
            with tasks.write_txn(con):
                current = runs.get(con, rid)
                if (current and runs._local_driver_pid(current["driver_lock"]) == os.getpid()
                        and (parent_gone or _plan_spent_cap(con, rid))):
                    runs.request_stop(con, rid)
                    return
                if not current or current["status"] == "done":
                    return
        await asyncio.sleep(1)


def _plan_spent_cap(con, rid):
    """Do not leave a ready card retrying the reserved final call indefinitely."""
    from misaka.core.research.scope import card_budget_blocked
    if card_budget_blocked(con, rid):
        return True
    root = runs.root(con, rid)
    if not root or root["status"] != "awaiting_approval":
        return False
    return bool(con.execute(
        "SELECT 1 FROM desktop_studies s JOIN desktop_research_calls c ON s.run_id=c.run_id "
        "WHERE s.run_id=? AND s.call_cap IS NOT NULL GROUP BY s.call_cap "
        "HAVING count(*) >= s.call_cap AND sum(c.status='inFlight')=0", (rid,)
    ).fetchone())


async def supervise(con, run, spec):
    pid, identity = spec["parentPid"], spec["parentIdentity"]
    if (await asyncio.to_thread(processes.observe_liveness, pid, identity)).exit_kind in {"gone", "reused"}:
        return
    watcher = asyncio.create_task(watch_parent(con, run["id"], pid, identity))
    try:
        return await drive(con, run, resume=spec["resume"], text=spec["text"], request_id=spec["requestId"])
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


def _enter_study(row, workspace):
    """Only the isolated driver changes directory. Session cwd alone does not bind document tools."""
    from misaka.serve import research_store

    if not row["desk_digest"]:
        return
    root = Path(workspace)
    if root.parent != Path(row["root"]) / "studies" or root.resolve(strict=True) != root:
        raise ValueError("研究目录与授权记录不一致。")
    research_store.check_desk_grant(row, root, dispatch=True)
    os.chdir(root)


def main():
    from misaka.cli import bootstrap
    from misaka.cli.setup import setupCli

    setupCli()
    bootstrap.install()
    spec = json.loads(sys.stdin.buffer.readline())
    with closing(tasks.connect(CFG["db"])) as con:
        run = runs.get(con, spec["runId"])
        if not run or run["workspace"] != spec["workspace"] or run["root_session"] != spec["rootSession"]:
            return 1
        row = con.execute("SELECT * FROM desktop_studies WHERE run_id=?", (run["id"],)).fetchone()
        if not row or (row["call_cap"] is None and not spec["resume"] and not run["stop_requested"]):
            return 1
        os.environ["MISAKA_DISABLE_PROFILE_REFRESH"] = "1"
        os.environ[SCOPE_ENV] = run["workspace"]
        os.environ["MISAKA_DESKTOP_SERVICE"] = "1"
        os.environ[RUN_ENV] = run["id"]
        os.environ[MODELS_ENV] = row["models"]
        _enter_study(row, run["workspace"])
        asyncio.run(supervise(con, run, spec))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
