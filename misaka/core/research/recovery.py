"""Read-only recovery guidance for a saved node whose plan still awaits the user's approval."""

import asyncio
import re
import sqlite3
import time
from contextlib import closing, nullcontext
from functools import cache
from pathlib import Path

from misaka.config import CFG, home
from misaka.core import session_catalog, session_control
from misaka.core.platform import processes, tasks
from misaka.core.research import runs
from misaka.core.session_manager import readSessionHeader

_ACTIVE_RUN = "r.status='active' AND r.stop_requested=0"
_WAITING = f"""
SELECT n.id AS node_id, n.run_id, n.session_file, n.runner_pid, n.runner_identity, n.runner_key,
       r.root_session, r.origin_session, r.status AS run_status,
       g.lease_token AS driver_lock, g.lease_expires AS driver_expires
FROM research_execution AS n
JOIN research_runs AS r ON r.id=n.run_id
JOIN graphs AS g ON g.id=r.id
WHERE n.status='awaiting_approval' AND (({_ACTIVE_RUN}) OR r.status='stopped')
  AND COALESCE(n.last_error,'')='' AND """
_NODE_DIR = re.compile(r"(r_[0-9a-f]+)--node-(b_[0-9a-f]+)")
_ROOT_DIR = re.compile(r"(r_[0-9a-f]+)--root-lo")
_UNVERIFIED = "The input endpoint is unverified. Check the original node window and the Research run status."


def _pending(con, condition, parameters):
    waiting = []
    for raw in con.execute(_WAITING + condition, parameters):
        row = dict(raw)
        rid, nid = row["run_id"], row["node_id"]
        current = runs.current_plan(con, rid, nid)
        _, plan = current
        if (
            plan
            and plan["payload"].get("status") == "ready"
            and not runs.plan_started(con, rid, nid, current=current)
            and not runs.skipped(con, rid, nid)
        ):
            row["plan_call"] = plan["tool_call_id"]
            row["plan_session"] = plan["session_file"]
            waiting.append(row)
    return waiting


def _same_path(first, second):
    return bool(first and second and home.folded(first) == home.folded(second))


async def _identities_agree(row, record, liveness):
    pid, identity = record.get("pid"), record.get("identity")
    if record.get("state") == "saved" or (await liveness(pid, identity)).reason != "alive":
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


async def _endpoint(row, record, driverless, liveness):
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
    control = record.get("control")
    if control is not None and (not isinstance(control, str) or not control):
        return "unverified"
    if control:
        try:
            async with asyncio.timeout(1.0):
                reply = await session_control.request(record, "probe")
        except (FileNotFoundError, ConnectionRefusedError):
            pass  # The endpoint is absent; also check both recorded processes before offering recovery.
        except ValueError as error:
            # Older owners reject this new operation only after authenticating and checking they accept input.
            if str(error) == "Unknown session operation: probe" and await _identities_agree(row, record, liveness):
                return "unverified" if _same_path(path, row["root_session"]) and driverless else "live"
            return "unverified"
        except (OSError, TimeoutError, KeyError):
            return "unverified"
        else:
            matches = (
                isinstance(reply, dict)
                and reply.get("id") == node_id
                and reply.get("instance") == record["instance"]
                and reply.get("accepting") is True
                and await _identities_agree(row, record, liveness)
            )
            if not matches:
                return "unverified"
            if _same_path(path, row["root_session"]) and driverless:
                return _verify_root_workflow(row, reply)
            return "live"
    if record and record["state"] != "saved":
        pid, identity = record.get("pid"), record.get("identity")
        exit_kind = (await liveness(pid, identity)).exit_kind
        if exit_kind != "gone" and not (exit_kind == "reused" and control):
            return "unverified"
    return "missing"


def _worker_claims(con, run_id):
    """Snapshot every worker fenced by resume, including reservations without a PID."""
    workers = con.execute(
        "SELECT id, session_file, runner_key, runner_pid, runner_identity FROM research_execution WHERE run_id=? "
        "AND (runner_key IS NOT NULL OR runner_pid IS NOT NULL OR runner_identity IS NOT NULL) ORDER BY id",
        (run_id,),
    )
    claims = tuple((w["id"], w["session_file"], w["runner_key"], w["runner_pid"], w["runner_identity"]) for w in workers)
    # A root reservation belongs to the driver itself; a PID-less child may still be starting.
    root = runs.root(con, run_id) if any(not pid and not identity for _, _, _, pid, identity in claims) else None
    return claims, root["id"] if root else None


async def _reused_owner(path, pid, liveness, *, identity=None, session_id=None, lease_expires=None):
    if not path:
        return None
    try:
        record = await asyncio.to_thread(session_catalog.owner_record, path, strict=True)
        sid = session_id or (await asyncio.to_thread(readSessionHeader, path)).get("id")
        expected = record.get("identity")
        instance = record.get("instance")
        control = record.get("control")
        if (
            not sid or record.get("id") != sid or not _same_path(record.get("path"), path)
            or record.get("pid") != pid or not isinstance(instance, str) or not instance
            or record.get("state") not in {"idle", "working", "saved"}
            or (record["state"] != "saved" and not control)
            or (identity is not None and not processes.same_identity(expected, identity))
        ):
            return None
        observed = await liveness(pid, expected if identity is None else identity)
        if observed.reuse_times is None:
            return None
        if lease_expires is not None:
            old_start, new_start = observed.reuse_times
            # Match the lease to the old process, rather than a later process that used the same PID.
            tolerance = processes.IDENTITY_TOLERANCE_SECONDS
            if not old_start - tolerance <= lease_expires < new_start - tolerance:
                return None
        if await asyncio.to_thread(session_catalog.control_endpoint_state, control) == "absent":
            return record
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


async def _recoverable_claims(read, row, liveness):
    root_session = row["root_session"]
    original = (await asyncio.to_thread(readSessionHeader, root_session)).get("id") if root_session else None
    if not original or (row["origin_session"] and row["origin_session"] != original):
        return None
    reused = {}
    # An expired lease can still belong to a live driver.
    lock = row["driver_lock"]
    if lock and not await asyncio.to_thread(runs._lease_holder_is_dead, lock):
        pid, expires = runs._local_driver_pid(lock), row["driver_expires"]
        if pid is None or expires is None or expires >= int(time.time()):
            return None
        record = await _reused_owner(root_session, pid, liveness, session_id=original, lease_expires=expires)
        if record is None:
            return None
        reused[root_session] = record
    snapshot = await read(_worker_claims, row["run_id"])
    claims, root_id = snapshot
    for nid, path, _, pid, identity in claims:
        if not pid and not identity:
            if nid != root_id or not _same_path(path, root_session):
                return None
            continue
        exit_kind = (await liveness(pid, identity)).exit_kind
        if exit_kind == "gone":
            continue
        if exit_kind != "reused":
            return None
        record = await _reused_owner(path, pid, liveness, identity=identity)
        if record is None or (path in reused and reused[path] != record):
            return None
        reused[path] = record
    return snapshot, reused


def _final_rows(con, rows, states, claims):
    # This read-only snapshot is taken after the last IPC, process and catalog check.
    # Do not borrow another thread's transaction on the driver's shared Board connection.
    run_id = rows[0]["run_id"]
    node_ids = [row["node_id"] for row, state in zip(rows, states) if state != "live"]
    placeholders = ",".join("?" for _ in node_ids)
    with con.serialized() if hasattr(con, "serialized") else nullcontext():
        con.execute("SAVEPOINT research_notice")
        try:
            same_workers = claims is not None and _worker_claims(con, run_id) == claims
            current = _pending(con, f"n.run_id=? AND n.id IN ({placeholders})", (run_id, *node_ids))
        finally:
            con.execute("RELEASE research_notice")
    return same_workers, {row["node_id"]: row for row in current}


def _format_notices(interrupted, uncertain, first):
    messages = []
    if interrupted:
        first = interrupted[0]  # Each caller inspects at most one run.
        nodes = ", ".join(row["node_id"] for row in interrupted)
        reason = "stopped" if first["run_status"] == "stopped" else "interrupted"
        preserved = "The plan is saved." if len(interrupted) == 1 else "The plans are saved."
        rid = first["run_id"]
        headless = _same_path(Path(first["root_session"]).parent, runs.session_dir({"id": rid}, "root-lo"))
        instruction = (
            f"In a terminal, run misaka research --resume {rid}"
            if headless
            else f"Open the original Last Order session {first['root_session']} and enter /research resume {rid}"
        )
        messages.append(
            f"{nodes} — Research was {reason} while waiting for approval. "
            f"{preserved} {instruction}"
        )
    if uncertain:
        original = f" Original Last Order session: {first['root_session']}." if first["root_session"] else ""
        messages.append(f"{', '.join(uncertain)} — {_UNVERIFIED} Research run {first['run_id']}.{original}")
    return "\n".join(messages) or None


async def _notices(read, rows):
    if not rows:
        return None
    # Both callers restrict a notice to one run. Keep process evidence only for this observation.
    first = rows[0]
    driverless = await asyncio.to_thread(runs.driverless, first)

    @cache
    def liveness(pid, identity):
        return asyncio.create_task(asyncio.to_thread(processes.observe_liveness, pid, identity))

    async def inspect(row):
        try:
            record = await asyncio.to_thread(session_catalog.owner_record, row["session_file"], strict=True)
            return await _endpoint(row, record, driverless, liveness), record
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError):
            return "unverified", None

    endpoints = []
    for start in range(0, len(rows), 4):
        endpoints.extend(await asyncio.gather(*(inspect(row) for row in rows[start : start + 4])))

    states = [state for state, _ in endpoints]
    if all(state == "live" for state in states):
        return None
    claims, reused = None, {}
    if driverless and "missing" in states:
        result = await _recoverable_claims(read, first, liveness)
        if result is not None:
            claims, reused = result
    if claims is not None:
        for i, (row, (state, record)) in enumerate(zip(rows, endpoints)):
            if state != "missing":
                continue
            try:
                if await asyncio.to_thread(session_catalog.owner_record, row["session_file"], strict=True) != record:
                    states[i] = "unverified"
            except (OSError, ValueError, TypeError):
                states[i] = "unverified"
        for path, record in reused.items():
            try:
                unchanged = await asyncio.to_thread(session_catalog.owner_record, path, strict=True) == record
            except (OSError, ValueError, TypeError):
                unchanged = False
            if not unchanged:
                claims = None
                break

    same_workers, current_rows = await read(_final_rows, rows, states, claims)
    interrupted, uncertain = [], []
    for row, state in zip(rows, states):
        node_id = row["node_id"]
        current = current_rows.get(node_id)
        if current is None:
            continue
        if current != row:
            if await asyncio.to_thread(runs.driverless, current):
                uncertain.append(node_id)
        elif state == "missing" and same_workers:
            interrupted.append(row)
        else:
            uncertain.append(node_id)
    return _format_notices(interrupted, uncertain, first)


async def for_run(con, run_id):
    """Inspect only this run's pending approvals; UI inspection never acquires a driver lease."""
    async def read(query, *args):
        # This caller owns its SQLite connection on the event loop thread.
        return query(con, *args)

    try:
        return await _notices(read, _pending(con, "n.run_id=?", (run_id,)))
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError):
        return _UNVERIFIED


def _open_ro(database):
    con = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.25)
    con.row_factory = tasks.Row
    return con


def _session_rows(con, path, locator, root_dir):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='research_execution'").fetchone():
        return [], False
    condition, params = "", ()
    if locator:
        condition, params = " AND n.run_id=? AND n.id=?", locator.groups()
    elif root_dir:
        condition, params = " AND n.run_id=?", root_dir.groups()

    candidates = con.execute(
        "SELECT n.id, n.run_id, n.status, n.session_file, r.root_session, r.status AS run_status "
        "FROM research_execution AS n JOIN research_runs AS r ON r.id=n.run_id "
        f"WHERE (({_ACTIVE_RUN}) OR (r.status IN ('stopping','stopped') AND n.status='awaiting_approval'))" + condition,
        params,
    )
    target = home.folded(path)

    @cache
    def matches(pointer):
        return bool(pointer and home.folded(pointer) == target)

    waiting, watch = [], False
    for candidate in candidates:
        node_matches = matches(candidate["session_file"])
        # A managed filename can become the node or root's pointer after this viewer opens.
        unbound_managed = (locator and not candidate["session_file"]) or (root_dir and not candidate["root_session"])
        if node_matches or matches(candidate["root_session"]) or unbound_managed:
            watch = True
        if node_matches and candidate["status"] == "awaiting_approval" and candidate["run_status"] != "stopping":
            waiting.extend(_pending(con, "n.run_id=? AND n.id=?", (candidate["run_id"], candidate["id"])))
    return waiting, watch


async def observe_session_file(path):
    """Return (approval notice, watch for later changes) from the current board association."""
    locator = root_dir = None
    try:
        path = Path(path).expanduser().resolve()
        locator = _NODE_DIR.fullmatch(path.parent.name)
        root_dir = _ROOT_DIR.fullmatch(path.parent.name)
        database = Path(CFG["db"]).expanduser().resolve()
        if not database.is_file():
            return None, False

        def read_board(query, *args):
            with closing(_open_ro(database)) as con:
                return query(con, *args)

        async def read(query, *args):
            return await asyncio.to_thread(read_board, query, *args)

        rows, watch = await read(_session_rows, path, locator, root_dir)
        if len(rows) > 1:
            return _UNVERIFIED, True
        return await _notices(read, rows), watch
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError):
        # An unreadable board cannot rule out an active association. Retry on the viewer's timer.
        return _UNVERIFIED if locator or root_dir else None, True


async def for_session_file(path):
    """Read the current hint for a disconnected input viewer."""
    hint, _ = await observe_session_file(path)
    return hint
