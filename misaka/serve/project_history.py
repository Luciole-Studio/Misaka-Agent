"""Read-only projection of a separately configured CLI board.

Only project-scoped research metadata is visible here. Never load sessions, settings,
tools, project instructions, or model credentials from a linked folder.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from starlette.exceptions import HTTPException

from misaka.config import home
from misaka.core.research import runs, usage
from misaka.serve import history_import, workspaces
from misaka.serve.sources import checked_child


def _board():
    folder = home.default_cli_home()
    if folder.resolve() == home.home():
        return None
    path = checked_child(home.path("db", folder))
    for suffix in ("-wal", "-shm", "-journal"):
        checked_child(path.with_name(path.name + suffix))
    return path if path.is_file() else None


def project(folder: Path, root: Path):
    choice = workspaces._inspect(root, folder)
    if not (folder / "cards").is_dir() or (
        not (folder / "PROJECT.md").is_file() and not (folder / "research").is_dir()
    ):
        raise HTTPException(
            409, "请选择包含 cards 和 PROJECT.md 或 research 的 Misaka 项目。"
        )
    return choice


def _records(con, folder, details):
    tables = {
        r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if "research_runs" not in tables:
        return {"format": "empty", "schema": None, "active": 0, "records": []}
    version = (
        con.execute(
            "SELECT max(version) FROM schema_migrations WHERE component='research'"
        ).fetchone()[0]
        if "schema_migrations" in tables
        else None
    )
    current = version == runs.RESEARCH_SCHEMA_VERSION and runs._matches_current_schema(
        con
    )
    columns = {item[1] for item in con.execute("PRAGMA table_info(research_runs)")}
    if not {"id", "status", "workspace", "question"}.issubset(columns):
        return {"format": "unknown", "schema": version, "active": None, "records": []}
    where = " FROM research_runs WHERE workspace=?"
    active = con.execute(
        "SELECT count(*)"
        + where
        + " AND status IN ('active','stopping','waiting_input')",
        (str(folder),),
    ).fetchone()[0]
    rows = []
    for rid, status, question in con.execute(
        "SELECT id,status,substr(question,1,240)"
        + where
        + " ORDER BY rowid DESC LIMIT 100",
        (str(folder),),
    ):
        row = {"id": rid, "status": status}
        if details:
            row["question"] = history_import._safe(question)
            if current:
                row["artifacts"] = con.execute(
                    "SELECT count(*) FROM research_artifacts WHERE run_id=?", (rid,)
                ).fetchone()[0]
                row["findings"] = con.execute(
                    "SELECT count(*) FROM research_findings WHERE run_id=?", (rid,)
                ).fetchone()[0]
                row["budget"] = usage.research_budget_summary(con, rid)
        rows.append(row)
    return {
        "format": "current" if current else "legacy",
        "schema": version,
        "active": active,
        "records": rows,
    }


def inspect(folder, *, details=False):
    """No schema creation or migration of the CLI database, even for legacy boards."""
    path = _board()
    if path is None:
        return {"format": "unavailable", "schema": None, "active": None, "records": []}
    try:
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
        ) as con:
            con.execute("PRAGMA trusted_schema=OFF")
            con.execute("PRAGMA query_only=ON")
            con.execute("BEGIN")
            return _records(con, folder, details)
    except sqlite3.Error:
        raise HTTPException(
            409, "未能以只读方式检查 CLI 记录。请检查版本和项目状态。"
        ) from None


def report(folder, rid):
    """Read only a named, frozen final document. Never project a work in progress."""
    dbfile = _board()
    if not dbfile or not re.fullmatch(r"r_[a-f0-9]{10,32}", rid):
        raise HTTPException(409, "无法核对原研究编号。")
    try:
        with closing(
            sqlite3.connect(dbfile.as_uri() + "?mode=ro", uri=True, timeout=1)
        ) as con:
            con.execute("PRAGMA trusted_schema=OFF")
            con.execute("BEGIN")
            row = con.execute(
                """
                SELECT a.path,a.sha256,a.id,substr(r.question,1,240)
                FROM research_runs r JOIN research_artifacts a ON a.id=r.final_artifact
                WHERE r.workspace=? AND r.status='done' AND r.id=? AND a.run_id=r.id
                AND a.kind='final' AND a.branch_id IS NULL AND a.task_id IS NULL
                """,
                (str(folder), rid),
            ).fetchone()
            file = checked_child(folder / runs.run_path({"id": rid}, "final.md"))
            if (
                not row
                or Path(row[0]) != file
                or not file.is_file()
                or file.stat().st_size > 800_000
            ):
                raise ValueError
            raw = file.read_bytes()
            if (
                not raw
                or len(raw) > 800_000
                or hashlib.sha256(raw).hexdigest() != row[1]
            ):
                raise ValueError
            record = history_import.Record(
                kind="research",
                name=file.name,
                title=row[3],
                messages=[
                    history_import.Visible(role="report", text=raw.decode("utf8"))
                ],
            )
            copy = history_import.preview(record)
            return {
                "runId": rid,
                "artifactId": row[2],
                "originalDigest": row[1],
                "question": copy["title"],
                "digest": copy["id"],
                "name": copy["name"],
                "body": copy["messages"][0]["text"],
            }
    except (sqlite3.Error, OSError, ValueError):
        raise HTTPException(
            409, "登记的终稿未封存、已改变、格式不兼容或超过 800 KB。未导入。"
        ) from None
