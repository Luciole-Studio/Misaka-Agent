"""Validate and migrate only an isolated copy, without dispatching or replaying work."""

import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from misaka.serve import desk_store, research_store, workspaces
from misaka.serve.receipts import Ledger

from misaka.config import home


def healthy(db):
    if db.execute("PRAGMA quick_check").fetchall()[0][0] != "ok":
        raise ValueError("Invalid database.")


def migrate(live, source, candidate):
    if (
        home.home() != candidate
        or candidate in (live, source)
        or os.environ.get("MISAKA_OFFLINE") != "1"
    ):
        raise ValueError("Expected an isolated profile.")
    state = candidate / "state"
    root = home.path("desktop")
    for path in (
        state / "board.db",
        state / "messages.db",
        root / "workspaces.db",
        root / "preferences.db",
        root / "sessions.sqlite",
    ):
        if path.exists():
            with closing(sqlite3.connect(path)) as db:
                healthy(db)

    # The catalog stores absolute paths and device/inode pairs. Keep the
    # absolute path stable across the swap. Rebind only verified in-profile
    # projects. In particular never refresh a revoked external grant.
    with workspaces.catalog(root) as db:
        desk_store.empty_schema(db)
        for project, directory, identity in db.execute(
            "SELECT id, directory, identity FROM projects"
        ).fetchall():
            location = Path(directory)
            if location.parent != live / "state/desktop/projects":
                continue
            if location.name in ("", ".", ".."):
                raise ValueError("Invalid project directory.")
            relative = location.relative_to(live)
            old = source / relative
            copy = candidate / relative
            if workspaces._identity(old) != identity:
                raise ValueError("Changed project directory.")
            db.execute(
                "UPDATE projects SET identity=? WHERE id=?",
                (workspaces._identity(copy), project),
            )
        healthy(db)
    if (root / "sessions.sqlite").exists():
        Ledger(root)
    if source.parent in (live.parent / "manual-backups", live.parent / "profile-backups"):
        # A historical grant must never restart a charge or silently re-enable sending.
        import json
        with closing(sqlite3.connect(root / "workspaces.db")) as catalog, catalog:
            tables = {r[0] for r in catalog.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "tool_registry" in tables:
                # Restore results, never the archived authority to use a connection.
                catalog.execute("""UPDATE tool_registry SET document='{"revision":0,"connections":{},"bindings":{}}'""")
            if "tool_operations" in tables:
                for row, document in catalog.execute("SELECT rowid,document FROM tool_operations").fetchall():
                    op = json.loads(document)
                    if op.get("state") in ("sending", "pending"):
                        op["state"] = "unknown" if op["state"]=="sending" else "cancelled"
                        catalog.execute("UPDATE tool_operations SET document=? WHERE rowid=?",(json.dumps(op),row))
        with closing(sqlite3.connect(root / "preferences.db")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS preferences (id TEXT PRIMARY KEY, version INT, config TEXT)")
            row = db.execute("SELECT version,config FROM preferences WHERE id='app'").fetchone()
            values = json.loads(row[1]) if row else {}
            values.update(localOnly=True, openLast=False)
            db.execute("INSERT OR REPLACE INTO preferences VALUES ('app',?,?)",
                       ((row[0] if row else 0) + 1, json.dumps(values)))
    for path in (state / "board.db", root / "workspaces.db"):
        if path.exists():
            with closing(research_store.connect(path)) as db:
                healthy(db)


if __name__ == "__main__":
    migrate(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
