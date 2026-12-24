"""Native SQLite round identity and reservation fences for persistent goals.

Adapted from @deepseek-ai/dsh-goal-round-driver
MIT License

Copyright (c) 2026 DeepSeek

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import time

from misaka.core import goal
from misaka.core.platform import tasks

ACTIVE_PHASES = ("reserved", "admitted", "unknown")
FINISHABLE_PHASES = ("reserved", "admitted")


def _now() -> int:
    return int(time.time())


def _non_empty_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text else None


def _is_valid_version(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _goal_row(con, gid: str):
    return con.execute(
        """SELECT id, root, status, version, authorization_active, auth_version, auth_scope_json,
                  budget_cap, budget_spent, closeout_reserve, unknown_receipts
           FROM goal_runs
           WHERE id=?""",
        (gid,),
    ).fetchone()


def _is_drivable(row, expected_version: int, *, closeout: bool = False) -> bool:
    if row is None or type(closeout) is not bool:
        return False
    if row["status"] != "running":
        return False
    if not row["authorization_active"]:
        return False
    if not _is_valid_version(expected_version) or int(row["version"]) != expected_version:
        return False
    if int(row["unknown_receipts"] or 0) > 0:
        return False
    budget_cap = int(row["budget_cap"] or 0)
    if closeout:
        return (row["closeout_reserve"] > 0 and 0 < row["budget_spent"] < budget_cap
                and _closeout_scope(row) is not None)
    return budget_cap - row["budget_spent"] > row["closeout_reserve"]


def _closeout_scope(row):
    try:
        return goal.closeout_scope(json.loads(row["auth_scope_json"]))
    except (TypeError, ValueError):
        return None


def can_closeout(con, gid: str, *, expected_version: int, for_resume: bool = False) -> bool:
    """Read-only eligibility. The service also checks the original settled receipt and work product."""
    row = _goal_row(con, gid)
    if for_resume and row and row["status"] in ("paused", "blocked"):
        # An eligibility query never changes the row. reserve and admit require a live running goal.
        row = {**dict(row), "status": "running"}
    return (_is_drivable(row, expected_version, closeout=True)
            and active(con, gid) is None
            and con.execute(
                "SELECT 1 FROM goal_rounds WHERE goal_id=? AND closeout=1 AND phase!='cancelled'",
                (gid,),
            ).fetchone() is None)


def matches_closeout(con, row, payload) -> bool:
    """Bind the internal approval to this reserved token and the exact one-call scope."""
    rnd = active(con, row["id"])
    if (not rnd or not rnd["closeout"] or rnd["phase"] != "reserved"
            or not _is_drivable(row, rnd["expected_version"], closeout=True)):
        return False
    expected = dict(_closeout_scope(row), step=rnd["token"], cost=1)
    # JSON equality distinguishes true from 1, including in page ranges and cost.
    return goal._digest(payload) == goal._digest(expected)


def _round_to_dict(row) -> dict:
    return {
        "token": row["token"],
        "goal_id": row["goal_id"],
        "owner_id": row["owner_id"],
        "expected_version": int(row["expected_version"]),
        "phase": row["phase"],
        "closeout": "closeout" in row.keys() and bool(row["closeout"]),  # noqa: SIM118 - sqlite3.Row
        "created_at": int(row["created_at"]),
        "updated_at": int(row["updated_at"]),
    }


def init(con) -> None:
    """Create round-fence table and partial unique index without executescript."""
    with tasks.write_txn(con):
        con.execute(
            """CREATE TABLE IF NOT EXISTS goal_rounds (
                token TEXT PRIMARY KEY,
                goal_id TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                expected_version INTEGER NOT NULL,
                phase TEXT NOT NULL,
                closeout INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )"""
        )
        if "closeout" not in {col[1] for col in con.execute("PRAGMA table_info(goal_rounds)")}:
            con.execute("ALTER TABLE goal_rounds ADD COLUMN closeout INTEGER NOT NULL DEFAULT 0")
        con.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_goal_rounds_closeout
               ON goal_rounds(goal_id) WHERE closeout=1 AND phase!='cancelled'"""
        )
        con.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_goal_rounds_active
               ON goal_rounds(goal_id)
               WHERE phase IN ('reserved', 'admitted', 'unknown')"""
        )


def active(con, gid: str) -> dict | None:
    """Return the active or unknown-outcome round dict for a goal, or None."""
    goal_id = _non_empty_str(gid)
    if goal_id is None:
        return None
    row = con.execute(
        """SELECT * FROM goal_rounds
           WHERE goal_id=? AND phase IN ('reserved', 'admitted', 'unknown')
           ORDER BY created_at DESC, rowid DESC
           LIMIT 1""",
        (goal_id,),
    ).fetchone()
    return _round_to_dict(row) if row is not None else None


def reserve(con, gid: str, *, expected_version: int, owner_id: str, closeout: bool = False) -> str | None:
    """Reserve at most one round token for a drivable goal version."""
    goal_id = _non_empty_str(gid)
    owner = _non_empty_str(owner_id)
    if goal_id is None or owner is None or not _is_valid_version(expected_version):
        return None
    now = _now()
    with tasks.write_txn(con):
        row = _goal_row(con, goal_id)
        if not _is_drivable(row, expected_version, closeout=closeout):
            return None
        existing = con.execute(
            """SELECT 1 FROM goal_rounds
               WHERE goal_id=? AND phase IN ('reserved', 'admitted', 'unknown')
               LIMIT 1""",
            (goal_id,),
        ).fetchone()
        if existing is not None:
            return None
        token = "gr_" + secrets.token_hex(12)
        try:
            con.execute(
                """INSERT INTO goal_rounds(
                       token, goal_id, owner_id, expected_version, phase, closeout, created_at, updated_at
                   ) VALUES(?,?,?,?, 'reserved', ?, ?, ?)""",
                (token, goal_id, owner, int(expected_version), int(closeout), now, now),
            )
        except sqlite3.IntegrityError:
            return None
        return token


def admit(con, token: str, *, owner_id: str, closeout: bool = False) -> bool:
    """Admit a reserved round only if owner, token, version, and goal state match."""
    tok = _non_empty_str(token)
    owner = _non_empty_str(owner_id)
    if tok is None or owner is None:
        return False
    now = _now()
    with tasks.write_txn(con):
        rnd = con.execute(
            """SELECT token, goal_id, owner_id, expected_version, phase, closeout
               FROM goal_rounds
               WHERE token=?""",
            (tok,),
        ).fetchone()
        if rnd is None:
            return False
        if rnd["owner_id"] != owner or rnd["phase"] != "reserved" or bool(rnd["closeout"]) is not closeout:
            return False
        goal_row = _goal_row(con, rnd["goal_id"])
        if not _is_drivable(goal_row, rnd["expected_version"], closeout=closeout):
            return False
        if closeout:
            payload = dict(_closeout_scope(goal_row), cost=1, step=tok)
            stamp = goal._decision_stamp(goal_row["auth_version"], "revise", payload, closeout=True)
            if not con.execute(
                """SELECT 1 FROM goal_decisions
                   WHERE goal_id=? AND digest=? AND status='approved' AND auth_version=?""",
                (rnd["goal_id"], stamp, goal_row["auth_version"]),
            ).fetchone():
                return False
        cur = con.execute(
            """UPDATE goal_rounds
               SET phase='admitted', updated_at=?
               WHERE token=? AND owner_id=? AND phase='reserved'""",
            (now, tok, owner),
        )
        return cur.rowcount == 1


def finish(con, token: str, *, owner_id: str, unknown: bool = False) -> bool:
    """Finish a reserved or admitted round; unknown=True fences the goal against resend."""
    tok = _non_empty_str(token)
    owner = _non_empty_str(owner_id)
    if tok is None or owner is None:
        return False
    now = _now()
    next_phase = "unknown" if unknown else "finished"
    with tasks.write_txn(con):
        rnd = con.execute(
            """SELECT token, goal_id, owner_id, phase, closeout
               FROM goal_rounds
               WHERE token=?""",
            (tok,),
        ).fetchone()
        if rnd is None:
            return False
        if rnd["owner_id"] != owner or rnd["phase"] not in FINISHABLE_PHASES:
            return False
        if rnd["closeout"] and rnd["phase"] == "reserved" and not unknown:
            next_phase = "cancelled"
        cur = con.execute(
            """UPDATE goal_rounds
               SET phase=?, updated_at=?
               WHERE token=? AND owner_id=? AND phase IN ('reserved', 'admitted')""",
            (next_phase, now, tok, owner),
        )
        if cur.rowcount != 1:
            return False
        if unknown:
            con.execute(
                """UPDATE goal_runs
                   SET unknown_receipts=max(unknown_receipts, 1), updated_at=?,
                       status=CASE WHEN status='running' THEN 'blocked' ELSE status END,
                       blocker=CASE WHEN status='running' THEN 'uncertain_in_flight' ELSE blocker END
                   WHERE id=?""",
                (now, rnd["goal_id"]),
            )
        return True
