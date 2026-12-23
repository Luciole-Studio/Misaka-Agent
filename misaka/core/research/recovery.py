"""Read-only recovery guidance for a saved node whose plan still awaits the user's approval."""

import asyncio
import re
import sqlite3
import time
from contextlib import closing, nullcontext
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from misaka.config import CFG, home
from misaka.core import graph, session_catalog, session_control
from misaka.core.platform import processes, tasks
from misaka.core.research import runs
from misaka.core.session_manager import readSessionHeader

_ACTIVE_RUN = "r.status='active' AND r.stop_requested=0"
_WAITING = f"""
SELECT n.id AS node_id, n.run_id, n.status AS node_status, n.session_file, n.runner_pid, n.runner_identity, n.runner_key,
       r.root_session, r.origin_session, r.status AS run_status, r.limits_json
FROM research_execution AS n
JOIN research_runs AS r ON r.id=n.run_id
WHERE n.status IN ('awaiting_approval','planning') AND (({_ACTIVE_RUN}) OR r.status='stopped')
  AND (r.origin_session IS NOT NULL OR NOT EXISTS (
       SELECT 1 FROM events e WHERE e.task_id=r.id AND e.kind='research_conversation_closed'))
  AND (COALESCE(n.last_error,'')=''
       OR n.last_error='the node''s window was closed before its routine finished'
       OR n.last_error GLOB 'claim refused: runner key mismatch:*'
       OR n.last_error='claim refused: this process was started without a runner key') AND """
_NODE_DIR = re.compile(r"(r_[0-9a-f]+)--node-(b_[0-9a-f]+)")
_ROOT_DIR = re.compile(r"(r_[0-9a-f]+)--root-lo")
_UNVERIFIED = "The input endpoint is unverified. Check the original node window and the Research run status."


def _pending(con, condition, parameters):
    waiting = []
    leases = {}
    for raw in con.execute(_WAITING + condition, parameters):
        row = dict(raw)
        rid, nid = row["run_id"], row["node_id"]
        if rid not in leases:
            leases[rid] = graph.get(con, rid)
        held = leases[rid]
        if held is None:
            continue
        row["driver_lock"], row["driver_expires"] = held.lease_token, held.lease_expires
        planning = row["node_status"] == "planning"
        current = runs.current_plan(con, rid, nid)
        if planning and not runs.plan_requires_approval(row, current):
            continue
        if runs.plan_pending_approval(con, rid, nid, current=current, planning=planning):
            _, plan = current
            row["plan_call"] = plan["tool_call_id"]
            row["plan_session"] = plan["session_file"]
            waiting.append(row)
    return waiting


async def _owner_record(path):
    """The catalog owner record for a transcript, read off the event loop."""
    return await asyncio.to_thread(session_catalog.owner_record, path, strict=True)


def waiting_plans(con, run_id):
    return tuple(sorted((row["node_id"], row["plan_call"])
                        for row in _pending(con, "n.run_id=?", (run_id,))))


class ChangedSelection(RuntimeError):
    """The run changed after the user saw a numbered recovery offer."""


@dataclass(frozen=True)
class ResumeSelection:
    """The exact saved conversation and pending decisions the user selected."""
    run_id: str
    saved_root: str | None
    status: str | None
    waiting_plans: tuple
    origin_session: str | None = None

    @classmethod
    def from_item(cls, item, default_root=None):
        return cls(item["run_id"], item.get("root_session", default_root) or None, item.get("status"),
                   item.get("waiting_plans", ()), item.get("origin_session"))

    def matches(self, con):
        run = runs.get(con, self.run_id)
        return bool(run and run["status"] != "done" and (not self.status or self.status == run["status"])
                    and self.origin_session == run["origin_session"] and self.saved_root == run["root_session"]
                    and not runs.explicitly_closed(con, self.run_id)
                    and self.waiting_plans == waiting_plans(con, self.run_id))

    def check(self, con, run_id):
        if run_id != self.run_id or not self.status or not self.matches(con):
            raise ChangedSelection(f"Research run {run_id} changed. Check /research status and select it again.")


def manual_action(run_id, status):
    if status == "waiting_input":
        return (f"研究 {run_id} 仍待澄清。若子窗口仍可写，先关闭该窗口，"
                f"再在原窗口输入 /research resume {run_id} YOUR_ANSWER。")
    if status == "active":
        return (f"研究 {run_id} 尚未接续。请用 /research status {run_id} 核对当前计划、任务卡和执行窗口，"
                f"确认后用 /research resume {run_id} 继续。")
    return None


def _same_path(first, second):
    return bool(first and second and home.folded(first) == home.folded(second))


async def _identities_agree(row, record, liveness):
    pid, identity = record.get("pid"), record.get("identity")
    if record.get("state") == "saved" or (await liveness(pid, identity)).reason != "alive":
        return False
    if not row["runner_pid"] and not row["runner_identity"]:
        return True
    return row["runner_pid"] == pid and processes.same_identity(row["runner_identity"], identity)


def _verify_node_workflow(run_id, node_id, reply, *, empty="live", unknown="live"):
    if "workflow" not in reply:
        return unknown
    workflow = reply["workflow"]
    if workflow is None or workflow == {}:
        return empty
    if (
        not isinstance(workflow, dict)
        or workflow.get("run_id") != run_id
        or workflow.get("node") != node_id
    ):
        return "unverified"
    return "live"


async def _probe_control(row, path, session_id, record, liveness):
    """Authenticate a recorded owner and distinguish missing, live and uncertain endpoints."""
    if record == {}:
        return "missing", None
    if (
        not isinstance(record, dict) or not session_id or record.get("id") != session_id
        or not _same_path(record.get("path"), path)
        or not isinstance(record.get("instance"), str) or not record["instance"]
        or record.get("state") not in {"idle", "working", "saved"}
    ):
        return "unverified", None
    control = record.get("control")
    if control is not None and (not isinstance(control, str) or not control):
        return "unverified", None
    if record["state"] == "saved":
        return ("unverified" if control else "missing"), None
    pid, identity = record.get("pid"), record.get("identity")
    if type(pid) is not int or pid <= 0 or not isinstance(identity, str) or not identity:
        return "unverified", None
    if control:
        try:
            async with asyncio.timeout(1.0):
                reply = await session_control.request(record, "probe")
        except (FileNotFoundError, ConnectionRefusedError):
            pass  # The endpoint is absent; also check both recorded processes before offering recovery.
        except ValueError as error:
            # Older owners reject this new operation only after authenticating and checking they accept input.
            if str(error) == "Unknown session operation: probe" and await _identities_agree(row, record, liveness):
                return "legacy", None
            return "unverified", None
        except (OSError, TimeoutError, KeyError, TypeError):
            return "unverified", None
        else:
            matches = (
                isinstance(reply, dict)
                and reply.get("id") == session_id
                and reply.get("instance") == record["instance"]
                and reply.get("accepting") is True
                and await _identities_agree(row, record, liveness)
            )
            return ("live", reply) if matches else ("unverified", None)
    exit_kind = (await liveness(pid, identity)).exit_kind
    if exit_kind == "gone" or (exit_kind == "reused" and control):
        return "missing", None
    return "unverified", None


async def _endpoint(row, record, driverless, liveness):
    path = row["session_file"]
    session_id = await _session_identity(path, record)
    if not session_id:
        return "unverified"
    # --here rebinds the root, preserving the old plan's evidence file.
    if not _same_path(path, row["plan_session"]) and not (
            _same_path(path, row["root_session"]) and row["origin_session"] == session_id):
        return "unverified"
    state, reply = await _probe_control(row, path, session_id, record, liveness)
    is_root = _same_path(path, row["root_session"])
    if state == "legacy":
        return "unverified" if is_root and driverless else "live"
    if state == "live":
        if is_root and driverless:
            return _verify_node_workflow(row["run_id"], row["node_id"], reply, empty="missing", unknown="unverified")
        if not is_root:
            return _verify_node_workflow(row["run_id"], row["node_id"], reply)
    return state


async def check_root_window(path, session):
    """Check the catalog too, for an old Last Order without the new file lock."""
    try:
        record = await _owner_record(path)
        if not record:
            return "missing"
        session_id = await _session_identity(path, record)
        holds_writer = getattr(getattr(session, "sessionManager", None), "holdsWriter", None)
        if callable(holds_writer) and holds_writer(path):
            for part in session.moments.parts:
                if (isinstance(part, session_catalog.CatalogPart) and part.session is session
                        and part.instance == record.get("instance") and part.session_id == session_id
                        and session_id == record.get("id") and _same_path(record.get("path"), path)):
                    return "current"

        async def liveness(pid, identity):
            return await asyncio.to_thread(processes.observe_liveness, pid, identity)

        state, _ = await _probe_control({"runner_pid": None, "runner_identity": None}, path, session_id, record, liveness)
        return "live" if state == "legacy" else state
    except (OSError, ValueError, KeyError, TypeError):
        return "unverified"


def _worker_claims(con, run_id):
    """Snapshot every worker fenced by resume, including reservations without a PID."""
    claims = runs.worker_claim_rows(con, run_id)
    # A root reservation belongs to the driver itself; a PID-less child may still be starting.
    root = runs.root(con, run_id) if any(not pid and not identity for _, _, _, pid, identity in claims) else None
    return claims, root["id"] if root else None


def _owner_candidates(record):
    out = []
    if isinstance(record, dict) and record:
        out.append(record)
        prev = record.get("previous_owner")
        if isinstance(prev, dict) and prev:
            out.append(prev)
    return out


async def _reused_owner(path, pid, liveness, *, identity=None, session_id=None, lease_expires=None):
    if not path:
        return None
    try:
        record = await _owner_record(path)
        sid = session_id or await _session_identity(path, record)
        if not sid:
            return None
        for candidate in _owner_candidates(record):
            expected = candidate.get("identity")
            instance = candidate.get("instance")
            control = candidate.get("control")
            if (
                candidate.get("id") != sid or not _same_path(candidate.get("path"), path)
                or candidate.get("pid") != pid or not isinstance(instance, str) or not instance
                or candidate.get("state") not in {"idle", "working", "saved"}
                or (candidate["state"] != "saved" and not control)
                or (identity is not None and not processes.same_identity(expected, identity))
            ):
                continue
            observed = await liveness(pid, expected if identity is None else identity)
            if observed.reuse_times is None:
                continue
            if lease_expires is not None:
                old_start, new_start = observed.reuse_times
                # Match the lease to the old process, rather than a later process that used the same PID.
                tolerance = processes.IDENTITY_TOLERANCE_SECONDS
                if not old_start - tolerance <= lease_expires < new_start - tolerance:
                    continue
            if await asyncio.to_thread(session_catalog.control_endpoint_state, control) == "absent":
                return record
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


async def _check_driver_lease(run_id, lock, expires, root_session, original_sid, liveness, reused):
    """Verify the existing driver lease is dead or proven PID-reused; returns (ok, state, message, stale_lock)."""
    if not lock:
        return True, "recoverable", None, None
    if await asyncio.to_thread(runs._lease_holder_is_dead, lock):
        return True, "recoverable", None, lock
    pid = runs._local_driver_pid(lock)
    if pid is None:
        return False, "unverified", f"Research run {run_id} has an unverified lease ({lock}); refusing takeover.", None
    if expires is None or expires >= int(time.time()):
        return (
            False,
            "live",
            f"Research run {run_id} is already being driven by another process (lease {lock}); wait for it or stop that process.",
            None,
        )
    record = await _reused_owner(root_session, pid, liveness, session_id=original_sid, lease_expires=expires)
    if record is None:
        return (
            False,
            "live",
            (
                f"Research run {run_id}'s previous driver process (PID {pid}, lease {lock}) "
                "is still running or unverified; keeping existing state and process untouched."
            ),
            None,
        )
    reused[root_session] = record
    return True, "recoverable", None, lock


async def _check_worker_claims(run_id, claims, root_id, root_session, liveness, reused):
    """After verifying the old lease, verify all worker processes and PID-less reservations."""
    for nid, path, key, pid, identity in claims:
        if pid is None and identity is None:
            if not key or not path or (nid == root_id) != _same_path(path, root_session):
                return False, "unverified", f"Research run {run_id} node {nid} has an unverified pending runner; refusing takeover."
            state = await _reservation_endpoint(run_id, nid, path, liveness, reused, root=nid == root_id)
            if state != "missing":
                return False, state, f"Research run {run_id} node {nid} has a {state} reserved endpoint; refusing takeover."
            continue
        observed = await liveness(pid, identity)
        if observed.exit_kind == "gone":
            continue
        if observed.exit_kind == "reused":
            record = await _reused_owner(path, pid, liveness, identity=identity)
            if record is None or (path in reused and reused[path] != record):
                return False, "unverified", f"Research run {run_id} node {nid} PID {pid} reuse could not be verified; refusing takeover."
            reused[path] = record
            continue
        if observed.reason == "alive":
            return False, "live", f"Research run {run_id} node {nid} is still running in PID {pid}; refusing takeover."
        return False, "unverified", f"Research run {run_id} node {nid} process liveness is unverified; refusing takeover."
    return True, "recoverable", None


async def _session_identity(path, record=None):
    """The id of the transcript at ``path``, or of a reservation whose transcript does not exist yet.

    A driver registers its session before the first turn is written, so a killed driver can leave a
    record with no file to read; the catalog record is then the only identity, and the probe that
    consumes it still checks the record's own path, owner and endpoint.
    """
    if not path:
        return None
    if not await asyncio.to_thread(Path(path).exists):
        if record is None:
            record = await _owner_record(path)
        if isinstance(record, dict) and record.get("pending") and record.get("state") != "saved":
            return record.get("id")
    return (await asyncio.to_thread(readSessionHeader, path)).get("id")


async def _reservation_endpoint(run_id, node_id, path, liveness, records, *, root):
    try:
        record = await _owner_record(path)
        session_id = await _session_identity(path, record)
        if not session_id:
            return "unverified"
        state, reply = await _probe_control({"runner_pid": None, "runner_identity": None}, path, session_id, record, liveness)
        if state == "live" and root:
            state = _verify_node_workflow(run_id, node_id, reply, empty="missing", unknown="unverified")
        if state == "missing" and records.setdefault(path, record) != record:
            return "unverified"
        return "live" if state == "legacy" else state
    except (OSError, ValueError, KeyError, TypeError):
        return "unverified"


async def _recoverable_claims(read, row, liveness):
    root_session = row["root_session"]
    original = await _session_identity(root_session)
    if not original or (row["origin_session"] and row["origin_session"] != original):
        return None
    reused = {}
    ok_driver, _, _, _ = await _check_driver_lease(
        row["run_id"], row["driver_lock"], row["driver_expires"], root_session, original, liveness, reused,
    )
    if not ok_driver:
        return None
    snapshot = await read(_worker_claims, row["run_id"])
    claims, root_id = snapshot
    ok_workers, _, _ = await _check_worker_claims(row["run_id"], claims, root_id, root_session, liveness, reused)
    return (snapshot, reused) if ok_workers else None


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
        zh_instruction = (
            f"待批准计划已保留。在终端运行 `misaka research --resume {rid}` 即可恢复审批。"
            if headless
            else f"待批准计划已保留。请切回原 Last Order 窗口输入 `/research resume {rid}` 即可继续审批。"
        )
        messages.append(
            f"{nodes} — Research was {reason} while waiting for approval. "
            f"{preserved} {instruction}\n{zh_instruction}"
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
            record = await _owner_record(row["session_file"])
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
                if await _owner_record(row["session_file"]) != record:
                    states[i] = "unverified"
            except (OSError, ValueError, TypeError):
                states[i] = "unverified"
        for path, record in reused.items():
            try:
                unchanged = await _owner_record(path) == record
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
        if isinstance(con, tasks.SerializedConnection):
            return await asyncio.to_thread(query, con, *args)
        return query(con, *args)

    try:
        rows = await read(_pending, "n.run_id=?", (run_id,))
        return await _notices(read, rows)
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
        "SELECT n.id, n.run_id, n.status, n.session_file, r.root_session, r.status AS run_status, r.limits_json "
        "FROM research_execution AS n JOIN research_runs AS r ON r.id=n.run_id "
        f"WHERE (({_ACTIVE_RUN}) OR (r.status IN ('stopping','stopped') "
        "AND n.status IN ('awaiting_approval','planning')))" + condition,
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
        if (node_matches and candidate["run_status"] != "stopping"
                and candidate["status"] in {"awaiting_approval", "planning"}):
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


@dataclass(frozen=True)
class TakeoverCheck:
    ok: bool
    state: str  # "recoverable" | "live" | "unverified"
    message: str | None
    expected_lock: str | None
    expected_root_session: str | None
    expected_claims: tuple
    verified_stale_lock: str | None = None


async def _child_endpoint_state(run_id, node, root_session, liveness, checked_records):
    """Fail-closed tri-state check for lingering child node endpoints: 'absent' | 'live' | 'unverified'."""
    path = node.get("session_file")
    if not path or _same_path(path, root_session):
        return "absent"
    try:
        record = await _owner_record(path)
        session_id = await _session_identity(path, record) if record else None
        state, reply = await _probe_control(node, path, session_id, record, liveness)
        if record and await _session_identity(path, record) != session_id:
            return "unverified"
        if state == "missing" and checked_records.setdefault(path, record) != record:
            return "unverified"
    except (OSError, ValueError, TypeError):
        return "unverified"
    if state == "missing":
        return "absent"
    if state != "live":
        return "live" if state == "legacy" else state
    empty = "absent" if node.get("status") in {"closed", "parked"} else "live"
    state = _verify_node_workflow(run_id, node["id"], reply, empty=empty)
    if state == "absent" and checked_records.setdefault(path, record) != record:
        return "unverified"
    return state


async def verify_takeover(con, run_id):
    """Verify outside any write transaction that taking over ``run_id`` cannot disturb a live process."""
    run = runs.get(con, run_id)
    if run is None:
        raise ValueError(f"Research run not found: {run_id}")
    expected_lock = run["driver_lock"]
    expected_root = run["root_session"]
    expected_claims, root_id = _worker_claims(con, run_id)
    reused = {}

    @cache
    def liveness(pid, identity):
        return asyncio.create_task(asyncio.to_thread(processes.observe_liveness, pid, identity))

    def refuse(state, message):
        return TakeoverCheck(False, state, message, expected_lock, expected_root, expected_claims)

    if run["status"] == "revoked" or run.get("phase") == "withdrawn":
        return refuse("revoked", f"Research run {run_id} has been revoked; its authorization was withdrawn.")

    original = (await asyncio.to_thread(readSessionHeader, expected_root)).get("id") if expected_root else None
    if original and run["origin_session"] and original != run["origin_session"]:
        return refuse("unverified", f"Research run {run_id} root session identity changed. Check the saved window.")
    ok_driver, drv_state, drv_msg, verified_stale_lock = await _check_driver_lease(
        run_id, expected_lock, run["driver_expires"], expected_root, original, liveness, reused,
    )
    if not ok_driver:
        return refuse(drv_state, drv_msg)

    claims = expected_claims
    if (verified_stale_lock and root_id and not expected_root
            and runs.first_root_reservation(con, run, root_id)):
        # Retain the original claim in the CAS even though no endpoint could have been published.
        claims = tuple(c for c in expected_claims if c[0] != root_id)
    ok_workers, wrk_state, wrk_msg = await _check_worker_claims(
        run_id, claims, root_id, expected_root, liveness, reused,
    )
    if not ok_workers:
        return refuse(wrk_state, wrk_msg)

    for node in runs.nodes(con, run_id):
        ep_state = await _child_endpoint_state(run_id, node, expected_root, liveness, reused)
        if ep_state == "live" and node["status"] == "waiting_input":
            return refuse("live", f"Research node {node['id']} still has a writable child window. "
                          f"Close that window first, then answer in the root with /research resume {run_id} YOUR_ANSWER.")
        if ep_state == "live":
            return refuse("live", f"Research run {run_id} node {node['id']} still has an active window endpoint; refusing takeover.")
        if ep_state == "unverified":
            return refuse("unverified", f"Research run {run_id} node {node['id']} endpoint ownership is unverified; refusing takeover.")

    for path, record in reused.items():
        try:
            if await _owner_record(path) != record:
                return refuse("unverified", f"Research run {run_id} session ownership changed during verification; refusing takeover.")
        except (OSError, ValueError, TypeError):
            return refuse("unverified", f"Research run {run_id} session ownership could not be re-verified; refusing takeover.")

    if original and (await asyncio.to_thread(readSessionHeader, expected_root)).get("id") != original:
        return refuse("unverified", f"Research run {run_id} root session changed during verification.")
    latest = runs.get(con, run_id)
    if (
        latest is None
        or latest["driver_lock"] != expected_lock
        or latest["root_session"] != expected_root
        or latest["origin_session"] != run["origin_session"]
        or runs.worker_claim_rows(con, run_id) != expected_claims
    ):
        return refuse("unverified", f"Research run {run_id} changed state during ownership verification; retry once stable.")

    return TakeoverCheck(True, "recoverable", None, expected_lock, expected_root, expected_claims, verified_stale_lock)


async def inspect_recoverable_runs(con, workspace=None, *, session_id=None):
    """Read-only inspection of non-finished research runs for conversational recovery and resume pickers."""
    from misaka.core.research import modes

    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='research_runs'").fetchone():
        return []
    rows = con.execute(
        "SELECT id, question, status, workspace, root_session, origin_session, updated_at "
        "FROM research_runs WHERE status NOT IN ('done', 'revoked') ORDER BY updated_at DESC",
    ).fetchall()
    folded_ws = home.folded(workspace) if workspace else None
    results = []
    for raw in rows:
        row = dict(raw)
        if row["origin_session"] is None and runs.explicitly_closed(con, row["id"]):
            continue
        matches_ws = bool(folded_ws and row.get("workspace") and home.folded(row["workspace"]) == folded_ws)
        matches_session = bool(session_id and row.get("origin_session") == session_id)
        if not matches_session and session_id and row.get("root_session"):
            header = await asyncio.to_thread(readSessionHeader, row["root_session"])
            matches_session = header.get("id") == session_id
        if (folded_ws or session_id) and not (matches_ws or matches_session):
            continue
        check = await verify_takeover(con, row["id"])
        waiting = _pending(con, "n.run_id=?", (row["id"],))
        current = runs.get(con, row["id"])
        if not current or current["status"] != row["status"]:
            continue
        # A mode decision is private to the human. Keep the request ID out of recovery tools.
        needs_choice = bool(check.ok and modes.pending(con, current))
        results.append({
            "mode": modes.mode(current), "quality": modes.quality(con, current),
            "run_id": row["id"],
            "question": (row.get("question") or "").strip(),
            "status": row["status"],
            "origin_session": row.get("origin_session"),
            "workspace": row.get("workspace") or "",
            "root_session": row.get("root_session") or "",
            "awaiting_approval_nodes": [w["node_id"] for w in waiting],
            "waiting_plans": tuple(sorted((w["node_id"], w["plan_call"]) for w in waiting)),
            "state": "upgrade" if needs_choice else check.state,
            "ok": check.ok and not needs_choice,
            "message": (f"研究 {row['id']} 等待选择深入或收尾，请在原窗口查看 /research status {row['id']}。"
                        if needs_choice else check.message),
        })
    return results
