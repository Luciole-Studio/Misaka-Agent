"""Read-only recovery guidance for a saved node whose plan still awaits the user's approval."""

import asyncio
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from misaka.config import CFG, home
from misaka.core import session_catalog, session_control
from misaka.core.platform import processes, tasks
from misaka.core.research import runs
from misaka.core.session_manager import readSessionHeader

_WAITING = """
SELECT n.id AS node_id, n.run_id, n.session_file, n.runner_pid, n.runner_identity, n.runner_key,
       r.root_session, r.origin_session, g.lease_token AS driver_lock, g.lease_expires AS driver_expires
FROM research_execution AS n
JOIN research_runs AS r ON r.id=n.run_id
JOIN graphs AS g ON g.id=r.id
WHERE n.status='awaiting_approval' AND r.status='active' AND r.stop_requested=0
  AND COALESCE(n.last_error,'')='' AND """
_NODE_DIR = re.compile(r"(r_[0-9a-f]+)--node-(b_[0-9a-f]+)")
_ROOT_DIR = re.compile(r"(r_[0-9a-f]+)--root-lo")
_UNVERIFIED = "The input endpoint is unverified. Check the original node window and the Research run status."


def _pending(con, condition, parameters):
    waiting = []
    for raw in con.execute(_WAITING + condition, parameters):
        row = dict(raw)
        rid, nid = row["run_id"], row["node_id"]
        _, plan = runs.current_plan(con, rid, nid)
        if (
            plan
            and plan["payload"].get("status") == "ready"
            and not runs.plan_started(con, rid, nid)
            and not runs.skipped(con, rid, nid)
        ):
            row["plan_call"] = plan["tool_call_id"]
            row["plan_session"] = plan["session_file"]
            waiting.append(row)
    return waiting


def _same_path(first, second):
    return bool(first and second and home.folded(first) == home.folded(second))


def _gone(pid, identity):
    if not pid and not identity:
        return True
    alive, reason = processes.explain_liveness(pid, identity)
    return not alive and reason in {"pid gone", "status dead", "status zombie"}


def _identities_agree(row, record):
    pid, identity = record.get("pid"), record.get("identity")
    if record.get("state") == "saved" or processes.explain_liveness(pid, identity) != (True, "alive"):
        return False
    if not row["runner_pid"] and not row["runner_identity"]:
        return True
    return row["runner_pid"] == pid and processes.same_identity(row["runner_identity"], identity)


def _verify_root_workflow(row, reply):
    if "workflow" not in reply:
        return "unverified"
    workflow = reply["workflow"]
    if workflow is None or workflow == {}:
        return "missing"  # Ordinary root chat reopened without its research driver.
    if (
        not isinstance(workflow, dict)
        or workflow.get("run_id") != row["run_id"]
        or workflow.get("node") != row["node_id"]
    ):
        return "unverified"
    return "live"


async def _endpoint(row, record):
    path = row["session_file"]
    node_id = (await asyncio.to_thread(readSessionHeader, path)).get("id") if path else None
    if not node_id or not _same_path(path, row["plan_session"]):
        return "unverified"
    if record and (
        record.get("id") != node_id
        or not _same_path(record.get("path"), path)
        or not record.get("instance")
        or record.get("state") not in {"idle", "working", "saved"}
    ):
        return "unverified"
    if record.get("control"):
        try:
            async with asyncio.timeout(1.0):
                reply = await session_control.request(record, "probe")
        except (FileNotFoundError, ConnectionRefusedError):
            pass  # The endpoint is absent; also check both recorded processes before offering recovery.
        except ValueError as error:
            # Older owners reject this new operation only after authenticating and checking they accept input.
            if str(error) == "Unknown session operation: probe" and await asyncio.to_thread(_identities_agree, row, record):
                return "unverified" if _same_path(path, row["root_session"]) and runs.driverless(row) else "live"
            return "unverified"
        except (OSError, TimeoutError, KeyError):
            return "unverified"
        else:
            matches = (
                isinstance(reply, dict)
                and reply.get("id") == node_id
                and reply.get("instance") == record["instance"]
                and reply.get("accepting") is True
                and await asyncio.to_thread(_identities_agree, row, record)
            )
            if not matches:
                return "unverified"
            if _same_path(path, row["root_session"]) and runs.driverless(row):
                return _verify_root_workflow(row, reply)
            return "live"
    if record and record["state"] != "saved":
        pid, identity = record.get("pid"), record.get("identity")
        if not pid or not identity or not await asyncio.to_thread(_gone, pid, identity):
            return "unverified"
    return "missing"


def _workers_are_gone(con, row):
    # A resume fences every worker in this run, including a live driver holding an expired lease
    # and any child reserved before its PID was published.
    if row["driver_lock"] and not runs._lease_holder_is_dead(row["driver_lock"]):
        return False
    workers = con.execute(
        "SELECT id, session_file, runner_pid, runner_identity FROM research_execution WHERE run_id=? "
        "AND (runner_key IS NOT NULL OR runner_pid IS NOT NULL OR runner_identity IS NOT NULL)",
        (row["run_id"],),
    )
    for worker in workers:
        if worker["runner_pid"] or worker["runner_identity"]:
            if not _gone(worker["runner_pid"], worker["runner_identity"]):
                return False
            continue
        # The root runs in the driver itself. Its normal reservation has no separate child PID.
        if not _same_path(worker["session_file"], row["root_session"]):
            return False
        root = runs.root(con, row["run_id"])
        if not root or root["id"] != worker["id"]:
            return False
    return True


def _recheck_board(con, row):
    current = _pending(con, "n.id=? AND n.run_id=?", (row["node_id"], row["run_id"]))
    if not current:
        return current, True
    if current != [row]:
        return current, True
    return current, _workers_are_gone(con, row)


async def _decision(recheck, row):
    path = row["session_file"]
    if not path:
        return "unverified"
    record = await asyncio.to_thread(session_catalog.owner_record, path, strict=True)
    state = await _endpoint(row, record)
    if state == "live":
        return None
    # IPC and process checks can overlap a takeover, a new registration or the user's approval.
    current, workers_gone = await recheck(row)
    if not current:
        return None
    if current != [row]:
        return None if not runs.driverless(current[0]) else "unverified"
    if await asyncio.to_thread(session_catalog.owner_record, path, strict=True) != record:
        return "unverified"
    if state == "unverified" or not runs.driverless(row):
        return "unverified"
    if not workers_gone:
        return "unverified"
    root = row["root_session"]
    original = (await asyncio.to_thread(readSessionHeader, root)).get("id") if root else None
    if not original or (row["origin_session"] and row["origin_session"] != original):
        return "unverified"
    return "interrupted"


async def _notices(recheck, rows):
    outcomes = []

    async def inspect(row):
        try:
            return await _decision(recheck, row)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError):
            return "unverified"

    for start in range(0, len(rows), 4):
        outcomes.extend(await asyncio.gather(*(inspect(row) for row in rows[start : start + 4])))
    interrupted = [row for row, outcome in zip(rows, outcomes) if outcome == "interrupted"]
    uncertain = [row["node_id"] for row, outcome in zip(rows, outcomes) if outcome == "unverified"]
    messages = []
    if interrupted:
        first = interrupted[0]  # Each caller inspects at most one run.
        nodes = ", ".join(row["node_id"] for row in interrupted)
        preserved = "The plan is saved." if len(interrupted) == 1 else "The plans are saved."
        rid = first["run_id"]
        headless = _same_path(Path(first["root_session"]).parent, runs.session_dir({"id": rid}, "root-lo"))
        instruction = (
            f"In a terminal, run misaka research --resume {rid}"
            if headless
            else f"Open the original Last Order session {first['root_session']} and enter /research resume {rid}"
        )
        messages.append(
            f"{nodes} — Research was interrupted while waiting for approval. "
            f"{preserved} {instruction}"
        )
    if uncertain:
        messages.append(f"{', '.join(uncertain)} — {_UNVERIFIED}")
    return "\n".join(messages) or None


async def for_run(con, run_id):
    """Inspect only this run's pending approvals; UI inspection never acquires a driver lease."""
    async def recheck(row):
        return _recheck_board(con, row)

    try:
        return await _notices(recheck, _pending(con, "n.run_id=?", (run_id,)))
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError):
        return _UNVERIFIED


def is_node_session_path(path):
    """Whether ``path`` sits in a managed research-node or headless-root session directory."""
    try:
        if not path:
            return False
        name = Path(path).expanduser().resolve().parent.name
        return bool(_NODE_DIR.fullmatch(name) or _ROOT_DIR.fullmatch(name))
    except OSError:
        return False


def _open_ro(database):
    con = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.25)
    con.row_factory = tasks.Row
    return con


def _load_pending_for_file(database, path, locator):
    if not database.is_file():
        return None
    with closing(_open_ro(database)) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='research_execution'").fetchone():
            return None
        if locator:
            run_id, node_id = locator.groups()
            rows = _pending(con, "n.id=? AND n.run_id=?", (node_id, run_id))
        else:
            rows = _pending(con, "1=1", ())
        return [row for row in rows if _same_path(row["session_file"], path)]


def _recheck_for_file(database, row):
    with closing(_open_ro(database)) as con:
        return _recheck_board(con, row)


async def for_session_file(path):
    """Look up one transcript when a saved viewer opens. Never initialize or migrate a board."""
    locator = None
    managed_root = False
    try:
        path = str(Path(path).expanduser().resolve())
        parent_name = Path(path).parent.name
        locator = _NODE_DIR.fullmatch(parent_name)
        managed_root = bool(_ROOT_DIR.fullmatch(parent_name))
        database = Path(CFG["db"]).expanduser().resolve()
        rows = await asyncio.to_thread(_load_pending_for_file, database, path, locator)
        if not rows:
            return None
        if len(rows) > 1:
            return _UNVERIFIED

        async def recheck(row):
            return await asyncio.to_thread(_recheck_for_file, database, row)

        return await _notices(recheck, rows)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError):
        return _UNVERIFIED if (locator or managed_root) else None
