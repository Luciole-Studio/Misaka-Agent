"""One durable admission per request ID, with an independent terminal result.

No user text, material content, credentials or provider replies belong here.
Non-terminal rows are never jobs to replay.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.exceptions import HTTPException

from misaka.serve.contracts import Identifier
from misaka.serve.generation import Settings


class SessionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    requestId: Identifier
    action: Literal["input", "extract", "pause", "resume", "abort", "steer"]
    ownerInstanceId: Identifier
    revision: int = Field(ge=0)
    text: str = Field(default="", max_length=32000)
    sourceIds: list[Identifier] = Field(default_factory=list, max_length=12)
    methods: list[dict] | None = Field(default=None, max_length=4)
    generationSettings: Settings | None = None
    expectedSummaryFingerprint: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    expectedFingerprint: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    expectedProvider: str | None = Field(default=None, min_length=1, max_length=128)
    expectedModel: str | None = Field(default=None, min_length=1, max_length=512)

    @model_validator(mode="after")
    def validate_payload(self):
        if self.action != "input" and (self.generationSettings is not None or self.expectedFingerprint or self.expectedSummaryFingerprint):
            raise ValueError("Only input can change generation options")
        if self.methods and self.action != "input":
            raise ValueError("Only chat input can use methods")
        if self.methods:
            from .market import Choice
            for choice in self.methods:
                Choice.model_validate(choice)
        has_provider = self.expectedProvider is not None
        has_model = self.expectedModel is not None
        if has_provider != has_model or (has_provider and self.action != "input"):
            raise ValueError("Only chat input can specify a provider and model pair")
        if self.action in {"input", "extract"}:
            if not self.text.strip() or (self.action == "extract" and not self.sourceIds):
                raise ValueError("Missing text or materials")
            if len(set(self.sourceIds)) != len(self.sourceIds):
                raise ValueError("Duplicate material")
        elif self.action == "steer":
            if not self.text.strip():
                raise ValueError("Missing text")
            if self.sourceIds:
                raise ValueError("Unexpected payload")
        elif self.text or self.sourceIds:
            raise ValueError("Unexpected payload")
        return self

    def digest(self, sid):
        # An old v1 packet without an expected selection keeps its original digest.
        payload = self.model_dump(exclude_none=True)
        if self.generationSettings is not None:
            payload["generationSettings"] = self.generationSettings.model_dump(exclude_unset=True)
        body = json.dumps([sid, payload], sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(body.encode()).hexdigest()


def now():
    return datetime.now(UTC).isoformat()


UNCONFIRMED = "未能核实上次操作结果，请先检查已保存的消息。不会自动重发。"


class Ledger:
    """The caller holds the per-session service lock while admitting or recovering work."""

    def __init__(self, root: Path):
        self.path = root / "sessions.sqlite"
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS session_operations(
                    id TEXT PRIMARY KEY, digest TEXT NOT NULL, result TEXT);
                CREATE TABLE IF NOT EXISTS sessions(
                    id TEXT PRIMARY KEY, workspaceId TEXT NOT NULL, title TEXT NOT NULL,
                    filename TEXT NOT NULL UNIQUE, updatedAt TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1, error TEXT NOT NULL DEFAULT '',
                    stamp TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS requests(
                    id TEXT PRIMARY KEY, sid TEXT NOT NULL, digest TEXT NOT NULL, acceptedAt TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS requests_sid ON requests(sid);
                CREATE TABLE IF NOT EXISTS results(
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, error TEXT NOT NULL, finishedAt TEXT NOT NULL);
            """)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def add(self, sid, workspace_id, title, filename, stamp):
        with self.db() as db:
            db.execute("INSERT INTO sessions(id,workspaceId,title,filename,updatedAt,stamp) VALUES(?,?,?,?,?,?)",
                       (sid, workspace_id, title, filename, now(), stamp))

    def listing(self, workspace_id):
        with self.db() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,title,workspaceId,updatedAt FROM sessions WHERE workspaceId=? ORDER BY updatedAt DESC",
                (workspace_id,))]

    def row(self, sid):
        with self.db() as db:
            row = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if row is None:
            raise HTTPException(404, "找不到该会话。")
        return dict(row)

    def receipt(self, request_id, digest=None):
        with self.db() as db:
            row = db.execute("""SELECT requests.sid, requests.digest, results.status, results.error
                                FROM requests LEFT JOIN results USING(id) WHERE requests.id=?""",
                             (request_id,)).fetchone()
            if not row:
                operation = db.execute("SELECT * FROM session_operations WHERE id=?", (request_id,)).fetchone()
                if not operation:
                    return None
                if digest and digest != operation["digest"]:
                    raise HTTPException(409, "请求编号已用于其他操作。")
                return json.loads(operation["result"]) if operation["result"] else {
                    "requestId": request_id, "status": "unknown"}
        if digest and digest != row["digest"]:
            raise HTTPException(409, "请求编号已用于其他操作，请核对原回执。")
        return {"requestId": request_id, "sessionId": row["sid"], "status": row["status"] or "accepted",
                **({"error": row["error"]} if row["error"] else {})}

    def operation_receipt(self, request_id, digest=None):
        with self.db() as db:
            row = db.execute(
                "SELECT digest,result FROM session_operations WHERE id=?", (request_id,)
            ).fetchone()
        if row is None:
            return None
        if digest is not None and row["digest"] != digest:
            raise HTTPException(409, "请求编号已用于其他操作，请核对原回执。")
        return json.loads(row["result"]) if row["result"] else {
            "requestId": request_id, "status": "unknown"
        }

    def begin_operation(self, request_id, digest):
        """Admit one operation once; a concurrent identical submission stays unknown."""
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT digest,result FROM session_operations WHERE id=?", (request_id,)
            ).fetchone()
            if row is not None:
                if row["digest"] != digest:
                    raise HTTPException(409, "请求编号已用于其他操作，请核对原回执。")
                return json.loads(row["result"]) if row["result"] else {
                    "requestId": request_id, "status": "unknown"
                }
            db.execute("INSERT INTO session_operations VALUES(?,?,NULL)", (request_id, digest))
        return None

    def finish_operation(self, request_id, result):
        with self.db() as db:
            db.execute(
                "UPDATE session_operations SET result=? WHERE id=? AND result IS NULL",
                (json.dumps(result, ensure_ascii=False), request_id),
            )

    def record(self, sid, command, refusal=""):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM session_operations WHERE id=?", (command.requestId,)).fetchone():
                raise HTTPException(409, "请求编号已用于其他操作。")
            cursor = db.execute("INSERT OR IGNORE INTO requests VALUES(?,?,?,?)",
                                (command.requestId, sid, command.digest(sid), now()))
            if not cursor.rowcount:
                # A concurrent request won the same identifier.
                return False
            if refusal:
                db.execute("INSERT INTO results VALUES(?,?,?,?)", (command.requestId, "rejected", refusal, now()))
            else:
                db.execute("UPDATE sessions SET revision=revision+1,updatedAt=?,error='' WHERE id=?", (now(), sid))
            return True

    def complete_action(self, request_id, digest, result):
        """Record a side-effect-free action receipt without replaying client work."""
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM requests WHERE id=?", (request_id,)).fetchone():
                raise HTTPException(409, "请求编号已用于其他操作。")
            row = db.execute(
                "SELECT digest,result FROM session_operations WHERE id=?", (request_id,)
            ).fetchone()
            if row:
                if row["digest"] != digest:
                    raise HTTPException(409, "请求编号已用于其他操作。")
                return False, json.loads(row["result"]) if row["result"] else {
                    "requestId": request_id, "status": "unknown"}
            db.execute(
                "INSERT INTO session_operations VALUES(?,?,?)",
                (request_id, digest, json.dumps(result, ensure_ascii=False)),
            )
            return True, result

    def advance(self, sid, *, stamp=None):
        with self.db() as db:
            db.execute("UPDATE sessions SET revision=revision+1, stamp=COALESCE(?,stamp) WHERE id=?", (stamp, sid))

    def finish(self, sid, request_id, status, error="", *, stamp=None):
        with self.db() as db:
            db.execute("INSERT INTO results VALUES(?,?,?,?)", (request_id, status, error, now()))
            db.execute("""UPDATE sessions SET revision=revision+1, updatedAt=?,error=?,
                          stamp=COALESCE(?,stamp) WHERE id=?""", (now(), error, stamp, sid))

    def recover(self, sid):
        """Call only after acquiring the service lock. The last owner cannot record a result now."""
        with self.db() as db:
            cursor = db.execute("""INSERT OR IGNORE INTO results
                                   SELECT id, 'unknown', ?, ? FROM requests
                                   WHERE sid=? AND NOT EXISTS (SELECT 1 FROM results WHERE id=requests.id)""",
                                (UNCONFIRMED, now(), sid))
            if cursor.rowcount:
                db.execute("UPDATE sessions SET revision=revision+1, error=?, updatedAt=? WHERE id=?",
                           (UNCONFIRMED, now(), sid))
