"""Persistent /goal state machine, scoped auto-approval, and restart reconciliation.

A session runs one model/tool exchange. A research run executes one investigation.
A goal tracks the author's overall objective, effective authorization, budget
reserve, linked runs/tasks, evidence/manuscript versions, real progress, and
safe stop/restart recovery.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path

from misaka.core.platform import tasks

STATUSES = frozenset({
    "running",
    "waiting_decision",
    "paused",
    "stopped",
    "blocked",
    "achieved",
    "bounded_closeout",
})
TERMINAL_STATUSES = frozenset({"achieved", "bounded_closeout"})
IN_SCOPE_ACTIONS = frozenset({
    "plan",
    "dispatch",
    "reassign",
    "supplement",
    "communicate",
    "approved_route",
    "review",
    "revise",
    "local_export",
    "closeout_export",
})
ALWAYS_MANUAL_ACTIONS = frozenset({
    "reframe",
    "expand_sources",
    "external_send",
    "tool_escalation",
    "account_escalation",
    "increase_budget",
    "public_publish",
    "adopt_on_behalf",
})
PROGRESS_KINDS = frozenset({
    "new_evidence",
    "conclusion_change",
    "exclusion",
    "verification",
    "manuscript_update",
})


class GoalConflict(ValueError):
    """Raised when a stale authorization version or conflicting state transition occurs."""


def _now() -> int:
    return int(time.time())


def _digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _canonical_root(root: str | Path | None) -> str:
    if root is None or str(root).strip() == "":
        return ""
    return str(Path(root).resolve())


def _ranges(material):
    if not isinstance(material, dict) or not isinstance(material.get("ranges"), list):
        raise ValueError("请选择材料和页段。")  # noqa: TRY004 - HTTP validation errors use ValueError
    spans = []
    for part in material["ranges"]:
        if not isinstance(part, dict) or set(part) != {"first", "last"}:
            raise ValueError("页段格式有误。")
        first, last = part["first"], part["last"]
        if type(first) is not int or type(last) is not int or not 1 <= first <= last or (
                spans and spans[-1][1] >= first):
            raise ValueError("请按页码顺序填写不重叠的页段。")
        spans.append((first, last))
    if not spans:
        raise ValueError("请明确授权页段。")
    return spans


def _strings(values):
    return isinstance(values, list) and all(isinstance(v, str) and v.strip() for v in values)


def validate_scope(scope):
    """Accept only the desk fields that the driver actually enforces."""
    if not isinstance(scope, dict) or set(scope) - {
        "materials", "models", "tools", "mode", "members", "memberModels", "allowSupplement", "model",
        "memberFirstSourceIds", "engine", "modelFingerprints", "allowCloseout",
    }:
        raise ValueError("授权范围中包含不支持的字段。")
    engine = scope.get("engine")
    if engine is not None and engine != "native":
        raise ValueError("不支持的研究引擎。")
    models, tools, members = scope.get("models"), scope.get("tools"), scope.get("members", [])
    if (not models or not _strings(models) or scope.get("model", models[0]) not in models
            or tools != ["read"] or scope.get("mode") not in ("standard", "deep")
            or not _strings(members) or len(members) != len(set(members))
            or type(scope.get("allowSupplement", False)) is not bool
            or type(scope.get("allowCloseout", False)) is not bool):
        raise ValueError("请明确获准的模型、成员、模式和工具。")
    if "modelFingerprints" in scope:
        bindings = scope["modelFingerprints"]
        if (not isinstance(bindings, dict) or set(bindings) != set(models)
                or any(not isinstance(value, str) or len(value) != 64
                       or any(c not in "0123456789abcdef" for c in value) for value in bindings.values())):
            raise ValueError("模型接收地址信息不完整，请重新核对。")
    if engine == "native":
        if scope.get("allowSupplement") is not True:
            raise ValueError("原生研究需要明确允许补充取证。")
        if not members:
            raise ValueError("原生研究需要指定完整协作者团队。")
        if scope.get("mode") == "deep" and len(members) < 2:
            raise ValueError("深度研究至少需要两位成员。")
    mapping = scope.get("memberModels", {})
    if not isinstance(mapping, dict) or any(k not in members or v not in models for k, v in mapping.items()):
        raise ValueError("成员与接收模型不匹配。")
    materials = scope.get("materials")
    if not isinstance(materials, list) or not materials:
        raise ValueError("请明确材料、版本和页段。")
    seen = set()
    for m in materials:
        if (not isinstance(m, dict) or set(m) != {"sourceId", "sourceVersion", "ranges"}
                or not _strings([m["sourceId"], m["sourceVersion"]]) or m["sourceId"] in seen):
            raise ValueError("每份材料需要唯一编号和确定版本。")
        seen.add(m["sourceId"])
        _ranges(m)
    if "memberFirstSourceIds" in scope:
        first = scope["memberFirstSourceIds"]
        if (scope.get("engine") != "native" or not members or not first or not _strings(first)
                or len(set(first)) != len(first) or not set(first) < seen):
            raise ValueError("请为总管和先行查阅的成员分别保留至少一份已授权材料。")


def closeout_scope(auth_scope: dict) -> dict:
    """Reduce an explicit grant to the original coordinator and materials for one synthesis."""
    validate_scope(auth_scope)
    if auth_scope.get("allowCloseout") is not True or auth_scope.get("engine") == "native":
        raise ValueError("当前目标未授权使用预留额度统稿。")
    model = auth_scope.get("model", auth_scope["models"][0])
    scope = {
        "materials": auth_scope["materials"], "model": model, "models": [model],
        "tools": ["read"], "mode": "standard", "members": [], "memberModels": {},
        "allowSupplement": False,
    }
    if "modelFingerprints" in auth_scope:
        scope["modelFingerprints"] = {model: auth_scope["modelFingerprints"][model]}
    return scope


def _check_scope_and_budget(row, kind: str, payload: dict) -> str | None:
    """Compare the effective operation with the grant, including each page interval."""
    grant = json.loads(row["auth_scope_json"])
    try:
        validate_scope(grant)
    except ValueError:
        return "scope_denied:invalid_grant"
    if not isinstance(payload, dict) or set(payload) - {
            "materials", "models", "model", "mode", "tools", "tool", "members", "memberModels",
            "memberFirstSourceIds", "engine", "modelFingerprints", "allowCloseout",
            "allowSupplement", "step", "cost", "estimatedCost", "calls", "workspaceId", "root", "runId"}:
        return "scope_denied:unknown_field"
    if "allowCloseout" in payload and payload["allowCloseout"] is not grant.get("allowCloseout", False):
        return "scope_denied:allowCloseout"
    if payload.get("modelFingerprints", grant.get("modelFingerprints")) != grant.get("modelFingerprints"):
        return "scope_denied:modelFingerprints"
    if payload.get("engine", grant.get("engine")) != grant.get("engine"):
        return "scope_denied:engine"
    if ("root" in payload and _canonical_root(payload["root"]) != row["root"]) or (
            payload.get("workspaceId", row["workspace_id"]) != row["workspace_id"]):
        return "scope_denied:workspace"
    if payload.get("mode", grant["mode"]) != grant["mode"]:
        return "scope_denied:mode"
    if payload.get("memberFirstSourceIds", []) != grant.get("memberFirstSourceIds", []):
        return "scope_denied:memberFirstSourceIds"
    if (kind == "supplement" or payload.get("allowSupplement")) and not grant.get("allowSupplement"):
        return "scope_denied:supplement"
    for key, singular in (("models", "model"), ("tools", "tool"), ("members", None)):
        values = payload.get(key, [])
        if not _strings(values) or not set(values) <= set(grant.get(key, [])):
            return "scope_denied:" + key
        if singular and singular in payload and payload[singular] not in grant[key]:
            return "scope_denied:" + key
    mapping = payload.get("memberModels", {})
    if not isinstance(mapping, dict) or any(k not in grant.get("members", []) or
            grant.get("memberModels", {}).get(k, grant["models"][0]) != v for k, v in mapping.items()):
        return "scope_denied:memberModels"
    materials = payload.get("materials", [])
    if not isinstance(materials, list) or (kind in {"plan", "dispatch", "reassign", "review", "revise",
            "supplement", "approved_route", "communicate"} and (not materials or
            not (payload.get("models") or payload.get("model")) or not (payload.get("tools") or payload.get("tool")))):
        return "scope_denied:incomplete"
    granted = {m["sourceId"]: m for m in grant["materials"]}
    try:
        for m in materials:
            if not isinstance(m, dict) or set(m) != {"sourceId", "sourceVersion", "ranges"}:
                return "scope_denied:materials"
            allowed = granted[m["sourceId"]]
            if m["sourceVersion"] != allowed["sourceVersion"] or any(
                    not any(a <= first <= last <= b for a, b in _ranges(allowed)) for first, last in _ranges(m)):
                return "scope_denied:materials"
    except (KeyError, TypeError, ValueError):
        return "scope_denied:materials"
    costs = [payload.get(key, 0) for key in ("cost", "estimatedCost", "calls")]
    if any(type(val) is not int or val < 0 for val in costs):
        return "scope_denied:invalid_cost"
    remaining = row["budget_cap"] - row["budget_spent"]
    if kind == "closeout_export":
        return "budget_exceeded" if max(costs) > remaining else None
    if remaining - row["closeout_reserve"] < max(1, *costs):
        return "closeout_reserve_reached"
    return None


def _table_exists(con, name: str) -> bool:
    return (
        con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        is not None
    )


def _column_names(con, table: str) -> set[str]:
    return {col[1] for col in con.execute(f"PRAGMA table_info({table})").fetchall()}


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _desk_artifact(con, row, ref, *, achieved):
    rid, _, version = ref.rpartition(":v")
    if not version.isdecimal() or rid not in json.loads(row["run_ids_json"]) or not _table_exists(con, "desks"):
        raise ValueError("缺少绑定研究的稿件记录。")
    desk = con.execute("SELECT document FROM desks WHERE workspace=?", (row["workspace_id"],)).fetchone()
    runs = json.loads(desk[0])["runs"] if desk else []
    run = next((item for item in runs if item["id"] == rid), None)
    if (not run or run.get("workspaceId") != row["workspace_id"] or run.get("_goalId") != row["id"]
            or run.get("status") not in {"done", "limited"} or run.get("practice")
            or run.get("_goalAuthVersion") != row["auth_version"]):
        raise ValueError("研究未交付、授权已变化或与目标不匹配。")
    edition = next((v for v in run.get("versions", []) if str(v.get("number")) == version), None)
    from misaka.core.research.desk_evidence import manuscript
    if not edition or not manuscript(edition.get("body") or ""):
        raise ValueError("缺少有效的稿件正文。")
    if not edition.get("sources") and (achieved or not edition.get("pending")):
        raise ValueError("缺少有来源的稿件版本。")
    from misaka.core.research.desk_evidence import delivery_digest
    if edition.get("deliveryDigest") != delivery_digest(run, edition):
        raise ValueError("稿件或证据版本已变化，请重新核验。")
    if achieved and (run["status"] != "done" or edition.get("pending") != [] or not edition.get("paragraphs")):
        raise ValueError("稿件还有待核对的内容。")
    return {"id": ref, "runId": rid, "kind": "manuscript", "sha256": _digest(edition)}


def _verify_bound_artifact(con, row, artifact_id: str, canon_root: str, *, achieved=False) -> dict:
    """Verify an artifact exists in native research_store, belongs to a bound run, and matches sha256."""
    if ":v" in artifact_id:
        return _desk_artifact(con, row, artifact_id, achieved=achieved)
    if not _table_exists(con, "research_artifacts") or not _table_exists(con, "research_runs"):
        raise ValueError("缺少研究产物存储，无法核验结束依据。")
    run_ids = json.loads(row["run_ids_json"])
    if not run_ids:
        raise ValueError("结束目标必须绑定至少一项已核实的研究运行。")
    art = con.execute(
        "SELECT id, run_id, path, sha256, kind FROM research_artifacts WHERE id=?",
        (artifact_id,),
    ).fetchone()
    if art is None:
        raise ValueError(f"找不到研究产物：{artifact_id}")
    if art["run_id"] not in run_ids:
        raise ValueError(f"研究产物未绑定到当前目标：{artifact_id}")

    effective_root = canon_root or row["root"]
    if effective_root and _table_exists(con, "desktop_studies"):
        study = con.execute(
            "SELECT root, workspace_id FROM desktop_studies WHERE run_id=?",
            (art["run_id"],),
        ).fetchone()
        if study is None or _canonical_root(study["root"]) != effective_root or study["workspace_id"] != row["workspace_id"]:
            raise ValueError(f"研究运行不属于当前项目目录或工作区：{art['run_id']}")

    run = con.execute("SELECT workspace FROM research_runs WHERE id=?", (art["run_id"],)).fetchone()
    if run is None or not run["workspace"]:
        raise ValueError(f"找不到研究运行记录：{art['run_id']}")
    workspace_dir = Path(run["workspace"])
    try:
        ws_resolved = workspace_dir.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise ValueError(f"研究目录不存在或不可访问：{art['run_id']}") from None
    if not ws_resolved.is_dir():
        raise ValueError(f"研究目录无效：{art['run_id']}")

    raw_path = Path(art["path"])
    candidate = raw_path if raw_path.is_absolute() else (ws_resolved / raw_path)
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise ValueError(f"研究产物文件不存在：{artifact_id}") from None
    if not resolved.is_relative_to(ws_resolved) or not resolved.is_file():
        raise ValueError(f"研究产物路径越界或不是有效文件：{artifact_id}")

    expected_sha = str(art["sha256"] or "").strip().lower()
    if not expected_sha:
        raise ValueError(f"研究产物缺少校验摘要：{artifact_id}")
    actual_sha = _file_sha256(resolved).lower()
    if not hmac.compare_digest(actual_sha, expected_sha):
        raise ValueError(f"研究产物摘要校验失败：{artifact_id}")
    return {"id": art["id"], "runId": art["run_id"], "kind": art["kind"], "sha256": actual_sha}


def init(con) -> None:
    if "version" in _column_names(con, "goal_runs"):
        return
    schema = """
        CREATE TABLE IF NOT EXISTS goal_runs (
            id TEXT PRIMARY KEY,
            root TEXT NOT NULL DEFAULT '',
            workspace_id TEXT NOT NULL,
            objective TEXT NOT NULL,
            acceptance_json TEXT NOT NULL DEFAULT '[]',
            required_answers_json TEXT NOT NULL DEFAULT '[]',
            verified_answers_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL,
            auth_version INTEGER NOT NULL DEFAULT 1,
            auth_scope_json TEXT NOT NULL DEFAULT '{}',
            authorization_active INTEGER NOT NULL DEFAULT 0,
            budget_cap INTEGER NOT NULL DEFAULT 0,
            budget_spent INTEGER NOT NULL DEFAULT 0,
            closeout_reserve INTEGER NOT NULL DEFAULT 0,
            unknown_receipts INTEGER NOT NULL DEFAULT 0,
            run_ids_json TEXT NOT NULL DEFAULT '[]',
            task_ids_json TEXT NOT NULL DEFAULT '[]',
            evidence_versions_json TEXT NOT NULL DEFAULT '[]',
            manuscript_versions_json TEXT NOT NULL DEFAULT '[]',
            owner_instance_id TEXT,
            completed_items_json TEXT NOT NULL DEFAULT '[]',
            pending_items_json TEXT NOT NULL DEFAULT '[]',
            last_progress_at INTEGER,
            last_progress_kind TEXT,
            stalled_rounds INTEGER NOT NULL DEFAULT 0,
            stalled_notice_sent INTEGER NOT NULL DEFAULT 0,
            blocker TEXT,
            next_step TEXT,
            end_reason TEXT,
            in_flight_on_stop INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS goal_bindings (
            root TEXT NOT NULL DEFAULT '',
            workspace_id TEXT NOT NULL,
            goal_id TEXT NOT NULL,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY(root, workspace_id)
        );
        CREATE TABLE IF NOT EXISTS goal_history (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            goal_id TEXT NOT NULL,
            event TEXT NOT NULL,
            objective TEXT NOT NULL,
            acceptance_json TEXT NOT NULL,
            auth_version INTEGER NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS goal_decisions (
            decision_id TEXT PRIMARY KEY,
            goal_id TEXT NOT NULL,
            digest TEXT NOT NULL,
            kind TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL,
            reason TEXT NOT NULL,
            auth_version INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            UNIQUE(goal_id, digest)
        );
        CREATE TABLE IF NOT EXISTS goal_commands (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            goal_id TEXT NOT NULL,
            root TEXT NOT NULL,
            workspace_id TEXT NOT NULL,
            request_id TEXT NOT NULL,
            action TEXT NOT NULL,
            auth_version INTEGER NOT NULL,
            digest TEXT NOT NULL,
            response_json TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            UNIQUE(root, workspace_id, request_id)
        );
        """
    # executescript commits an outer transaction, which would separate a mutation from its receipt.
    with tasks.write_txn(con):
        for statement in schema.split(";"):
            if statement.strip():
                con.execute(statement)
        cols = _column_names(con, "goal_runs")
        migrations = (
            ("version", "INTEGER NOT NULL DEFAULT 1"),
            ("root", "TEXT NOT NULL DEFAULT ''"),
            ("required_answers_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("verified_answers_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("unknown_receipts", "INTEGER NOT NULL DEFAULT 0"),
        )
        for name, ddl in migrations:
            if name not in cols:
                con.execute(f"ALTER TABLE goal_runs ADD COLUMN {name} {ddl}")
        binding_cols = _column_names(con, "goal_bindings")
        if "root" not in binding_cols:
            con.execute(
                """CREATE TABLE goal_bindings_new (
                    root TEXT NOT NULL DEFAULT '',
                    workspace_id TEXT NOT NULL,
                    goal_id TEXT NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY(root, workspace_id)
                )"""
            )
            con.execute(
                """INSERT INTO goal_bindings_new(root, workspace_id, goal_id, updated_at)
                   SELECT '', workspace_id, goal_id, updated_at FROM goal_bindings"""
            )
            con.execute("DROP TABLE goal_bindings")
            con.execute("ALTER TABLE goal_bindings_new RENAME TO goal_bindings")


def _row_to_dict(con, row) -> dict:
    if row is None:
        return {}
    gid = row["id"]
    bound = con.execute(
        "SELECT 1 FROM goal_bindings WHERE root=? AND workspace_id=? AND goal_id=?",
        (row["root"], row["workspace_id"], gid),
    ).fetchone() is not None
    history = [
        {
            "event": h["event"],
            "objective": h["objective"],
            "acceptance": json.loads(h["acceptance_json"]),
            "authVersion": h["auth_version"],
            "details": json.loads(h["details_json"]),
            "createdAt": h["created_at"],
        }
        for h in con.execute(
            "SELECT * FROM goal_history WHERE goal_id=? ORDER BY seq ASC", (gid,)
        ).fetchall()
    ]
    decisions = [
        {
            "id": d["decision_id"],
            "kind": d["kind"],
            "status": d["status"],
            "reason": d["reason"],
            "authVersion": d["auth_version"],
            "details": json.loads(d["details_json"]),
            "createdAt": d["created_at"],
        }
        for d in con.execute(
            "SELECT * FROM goal_decisions WHERE goal_id=? ORDER BY created_at DESC, decision_id ASC",
            (gid,),
        ).fetchall()
    ]
    return {
        "id": gid,
        "version": row["version"],
        "workspaceId": row["workspace_id"],
        "objective": row["objective"],
        "acceptance": json.loads(row["acceptance_json"]),
        "requiredAnswers": json.loads(row["required_answers_json"]),
        "verifiedAnswers": json.loads(row["verified_answers_json"]),
        "status": row["status"],
        "bound": bound,
        "authVersion": row["auth_version"],
        "authScope": json.loads(row["auth_scope_json"]),
        "authorizationActive": bool(row["authorization_active"]),
        "budgetCap": row["budget_cap"],
        "budgetSpent": row["budget_spent"],
        "closeoutReserve": row["closeout_reserve"],
        "budgetRemaining": max(0, row["budget_cap"] - row["budget_spent"]),
        "unknownReceipts": row["unknown_receipts"],
        "runIds": json.loads(row["run_ids_json"]),
        "taskIds": json.loads(row["task_ids_json"]),
        "evidenceVersions": json.loads(row["evidence_versions_json"]),
        "manuscriptVersions": json.loads(row["manuscript_versions_json"]),
        "ownerInstanceId": row["owner_instance_id"],
        "completedItems": json.loads(row["completed_items_json"]),
        "pendingItems": json.loads(row["pending_items_json"]),
        "lastProgressAt": row["last_progress_at"],
        "lastProgressKind": row["last_progress_kind"],
        "stalledRounds": row["stalled_rounds"],
        "stalledNoticeSent": bool(row["stalled_notice_sent"]),
        "blocker": row["blocker"],
        "nextStep": row["next_step"],
        "endReason": row["end_reason"],
        "inFlightOnStop": row["in_flight_on_stop"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "history": history,
        "decisions": decisions,
    }


def _require(con, goal_id: str, *, root: str | Path | None = None):
    row = con.execute("SELECT * FROM goal_runs WHERE id=?", (goal_id,)).fetchone()
    if row is None:
        raise KeyError(goal_id)
    if root is not None and row["root"] != _canonical_root(root):
        raise KeyError(goal_id)
    return row


def _record_history(con, row, event: str, details: dict | None = None) -> None:
    con.execute(
        "INSERT INTO goal_history(goal_id,event,objective,acceptance_json,auth_version,details_json,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (
            row["id"],
            event,
            row["objective"],
            row["acceptance_json"],
            row["auth_version"],
            json.dumps(details or {}, ensure_ascii=False),
            _now(),
        ),
    )


def get_goal(con, goal_id: str, *, root: str | Path | None = None) -> dict | None:
    init(con)
    row = con.execute("SELECT * FROM goal_runs WHERE id=?", (goal_id,)).fetchone()
    if row is None:
        return None
    if root is not None and row["root"] != _canonical_root(root):
        return None
    return _row_to_dict(con, row)


def current_goal(con, workspace_id: str, *, root: str | Path | None = None) -> dict | None:
    init(con)
    canon_root = _canonical_root(root)
    binding = con.execute(
        "SELECT goal_id FROM goal_bindings WHERE root=? AND workspace_id=?",
        (canon_root, workspace_id),
    ).fetchone()
    if not binding:
        return None
    return get_goal(con, binding["goal_id"], root=canon_root if root is not None else None)


def list_goals(con, workspace_id: str | None = None, *, root: str | Path | None = None) -> dict:
    init(con)
    if root is not None:
        canon_root = _canonical_root(root)
        if workspace_id is not None:
            rows = con.execute(
                "SELECT * FROM goal_runs WHERE root=? AND workspace_id=? ORDER BY created_at DESC, rowid DESC",
                (canon_root, workspace_id),
            ).fetchall()
            binding = con.execute(
                "SELECT goal_id FROM goal_bindings WHERE root=? AND workspace_id=?",
                (canon_root, workspace_id),
            ).fetchone()
            current_id = binding["goal_id"] if binding else None
        else:
            rows = con.execute(
                "SELECT * FROM goal_runs WHERE root=? ORDER BY created_at DESC, rowid DESC",
                (canon_root,),
            ).fetchall()
            current_id = None
    elif workspace_id is not None:
        rows = con.execute(
            "SELECT * FROM goal_runs WHERE root='' AND workspace_id=? ORDER BY created_at DESC, rowid DESC",
            (workspace_id,),
        ).fetchall()
        binding = con.execute(
            "SELECT goal_id FROM goal_bindings WHERE root='' AND workspace_id=?",
            (workspace_id,),
        ).fetchone()
        current_id = binding["goal_id"] if binding else None
    else:
        rows = con.execute("SELECT * FROM goal_runs ORDER BY created_at DESC, rowid DESC").fetchall()
        current_id = None
    return {"currentId": current_id, "goals": [_row_to_dict(con, r) for r in rows]}


def create_goal(
    con,
    workspace_id: str,
    objective: str,
    *,
    root: str | Path | None = None,
    acceptance=(),
    required_answers=(),
    auth_scope: dict | None = None,
    budget_cap: int = 0,
    closeout_reserve: int = 0,
    bind: bool = True,
) -> dict:
    init(con)
    canon_root = _canonical_root(root)
    text = str(objective or "").strip()
    if not text:
        raise ValueError("目标文本不能为空。")
    if budget_cap < 0 or closeout_reserve < 0:
        raise ValueError("预算上限与收尾预留不能为负数。")
    req_answers = [str(item).strip() for item in required_answers if str(item).strip()]
    gid = "g_" + secrets.token_hex(8)
    now = _now()
    with tasks.write_txn(con):
        con.execute(
            """INSERT INTO goal_runs(
                id,root,workspace_id,objective,acceptance_json,required_answers_json,status,auth_version,
                auth_scope_json,authorization_active,budget_cap,closeout_reserve,
                blocker,created_at,updated_at
            ) VALUES(?,?,?,?,?,?, 'waiting_decision',1,?,0,?,?,'awaiting_authorization',?,?)""",
            (
                gid,
                canon_root,
                workspace_id,
                text,
                json.dumps(list(acceptance), ensure_ascii=False),
                json.dumps(req_answers, ensure_ascii=False),
                json.dumps(auth_scope or {}, ensure_ascii=False),
                budget_cap,
                closeout_reserve,
                now,
                now,
            ),
        )
        if bind:
            con.execute(
                "INSERT INTO goal_bindings(root,workspace_id,goal_id,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(root,workspace_id) DO UPDATE SET goal_id=excluded.goal_id, updated_at=excluded.updated_at",
                (canon_root, workspace_id, gid, now),
            )
    return get_goal(con, gid, root=canon_root if root is not None else None)


def confirm_authorization(
    con,
    goal_id: str,
    *,
    root: str | Path | None = None,
    expected_version: int,
    auth_scope: dict,
    budget_cap: int | None = None,
    closeout_reserve: int | None = None,
    owner_instance_id: str | None = None,
) -> dict:
    init(con)
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        if row["status"] in TERMINAL_STATUSES:
            raise GoalConflict("已结束的目标不能重新授权。")
        if row["auth_version"] != expected_version:
            raise GoalConflict("目标授权版本已变化，请刷新后再确认。")
        if row["unknown_receipts"] or row["blocker"] == "uncertain_in_flight":
            raise GoalConflict("存在未知回执，请先核对。")
        validate_scope(auth_scope)
        new_cap = row["budget_cap"] if budget_cap is None else budget_cap
        new_reserve = row["closeout_reserve"] if closeout_reserve is None else closeout_reserve
        if new_cap < 0 or new_reserve < 0:
            raise ValueError("预算上限与收尾预留不能为负数。")
        if new_cap <= row["budget_spent"] + new_reserve:
            raise GoalConflict("扣除已用预算和收尾预留后没有可用预算。")
        _record_history(con, row, "authorized", {"previousAuthVersion": row["auth_version"]})
        con.execute(
            """UPDATE goal_runs
               SET version=version+1, status='running', auth_version=auth_version+1, auth_scope_json=?,
                   authorization_active=1, budget_cap=?, closeout_reserve=?,
                   owner_instance_id=coalesce(?, owner_instance_id),
                   blocker=NULL, updated_at=?
               WHERE id=?""",
            (
                json.dumps(auth_scope or {}, ensure_ascii=False),
                new_cap,
                new_reserve,
                owner_instance_id,
                _now(),
                goal_id,
            ),
        )
    return get_goal(con, goal_id, root=root)


def edit_goal(
    con,
    goal_id: str,
    new_objective: str,
    *,
    root: str | Path | None = None,
    expected_version: int | None = None,
    acceptance=None,
    reason: str = "",
) -> dict:
    init(con)
    text = str(new_objective or "").strip()
    if not text:
        raise ValueError("新目标文本不能为空。")
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        if row["status"] in TERMINAL_STATUSES:
            raise GoalConflict("已结束的目标不能直接编辑。")
        if expected_version is not None and row["auth_version"] != expected_version:
            raise GoalConflict("目标授权版本已变化，请刷新后再编辑。")
        _record_history(con, row, "edited", {"reason": reason})
        next_acc = row["acceptance_json"] if acceptance is None else json.dumps(list(acceptance), ensure_ascii=False)
        con.execute(
            """UPDATE goal_runs
               SET version=version+1, completed_items_json='[]', verified_answers_json='[]', objective=?, acceptance_json=?, status='waiting_decision',
                   auth_version=auth_version+1, authorization_active=0,
                   blocker='objective_changed', stalled_rounds=0, stalled_notice_sent=0,
                   updated_at=?
               WHERE id=?""",
            (text, next_acc, _now(), goal_id),
        )
    return get_goal(con, goal_id, root=root)


def revoke_authorization(con, goal_id: str, *, root: str | Path | None = None, reason: str = "revoked") -> dict:
    init(con)
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        _record_history(con, row, "revoked", {"reason": reason})
        next_status = row["status"] if row["status"] in TERMINAL_STATUSES | {"stopped"} else "paused"
        con.execute(
            """UPDATE goal_runs
               SET version=version+1, authorization_active=0, auth_version=auth_version+1,
                   status=?, blocker=?, updated_at=?
               WHERE id=?""",
            (next_status, reason or "authorization_revoked", _now(), goal_id),
        )
    return get_goal(con, goal_id, root=root)


def pause_goal(
    con,
    goal_id: str,
    *,
    root: str | Path | None = None,
    expected_version: int | None = None,
    reason: str = "user_paused",
) -> dict:
    init(con)
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        if row["status"] in TERMINAL_STATUSES:
            raise GoalConflict("已结束的目标不能暂停。")
        if expected_version is not None and row["auth_version"] != expected_version:
            raise GoalConflict("目标授权版本已变化，请刷新后再暂停。")
        _record_history(con, row, "paused", {"reason": reason})
        con.execute(
            "UPDATE goal_runs SET version=version+1, status='paused', blocker=?, updated_at=? WHERE id=?",
            (reason, _now(), goal_id),
        )
    return get_goal(con, goal_id, root=root)


def stop_goal(
    con,
    goal_id: str,
    *,
    root: str | Path | None = None,
    expected_version: int | None = None,
    in_flight: int = 0,
    reason: str = "user_stopped",
) -> dict:
    init(con)
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        if row["status"] in TERMINAL_STATUSES:
            raise GoalConflict("已结束的目标不能停止。")
        if expected_version is not None and row["auth_version"] != expected_version:
            raise GoalConflict("目标授权版本已变化，请刷新后再停止。")
        disclosure = reason if in_flight <= 0 else f"{reason}; in_flight={in_flight}"
        _record_history(con, row, "stopped", {"reason": reason, "inFlight": in_flight})
        con.execute(
            """UPDATE goal_runs
               SET version=version+1, status='stopped', blocker=NULL, end_reason=?, in_flight_on_stop=?,
                   owner_instance_id=NULL, updated_at=?
               WHERE id=?""",
            (disclosure, max(0, int(in_flight)), _now(), goal_id),
        )
    return get_goal(con, goal_id, root=root)


def resume_goal(
    con,
    goal_id: str,
    *,
    root: str | Path | None = None,
    expected_version: int | None = None,
    has_unknown_receipt: bool = False,
    owner_alive: bool = False,
    research_runs=(),
) -> dict:
    init(con)
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        if row["status"] in TERMINAL_STATUSES:
            raise GoalConflict("已结束的目标不能恢复。")
        if expected_version is not None and row["auth_version"] != expected_version:
            raise GoalConflict("目标授权版本已变化，请刷新后再恢复。")
        if row["status"] not in {"paused", "blocked"}:
            raise GoalConflict("只有已暂停或受阻的目标可以恢复。")
        if row["budget_spent"] + row["closeout_reserve"] >= row["budget_cap"]:
            from misaka.core import goal_research

            item = get_goal(con, goal_id, root=root)
            if not goal_research.can_resume_closeout(con, item, research_runs):
                raise GoalConflict("扣除收尾预留后没有可用预算。")
        validate_scope(json.loads(row["auth_scope_json"]))
        if owner_alive:
            raise GoalConflict("仍有活动执行者持有此目标，不能强制抢占。")
        if has_unknown_receipt or row["unknown_receipts"] > 0 or row["blocker"] == "uncertain_in_flight":
            raise GoalConflict("存在未知回执请求，不能自动重发或恢复。")
        if not row["authorization_active"]:
            raise GoalConflict("当前目标授权已失效，请重新确认授权范围。")
        _record_history(con, row, "resumed", {"fromStatus": row["status"]})
        con.execute(
            "UPDATE goal_runs SET version=version+1, status='running', blocker=NULL, stalled_rounds=0, stalled_notice_sent=0, updated_at=? WHERE id=?",
            (_now(), goal_id),
        )
    return get_goal(con, goal_id, root=root)


def clear_binding(
    con,
    workspace_id: str,
    *,
    root: str | Path | None = None,
    goal_id: str | None = None,
    expected_version: int | None = None,
) -> bool:
    init(con)
    canon_root = _canonical_root(root)
    with tasks.write_txn(con):
        binding = con.execute(
            "SELECT goal_id FROM goal_bindings WHERE root=? AND workspace_id=?",
            (canon_root, workspace_id),
        ).fetchone()
        if binding is None:
            return False
        if goal_id is not None and binding["goal_id"] != goal_id:
            raise GoalConflict("当前绑定目标已变化，不能清除其他目标的绑定。")
        if expected_version is not None:
            row = _require(con, binding["goal_id"], root=root)
            if row["auth_version"] != expected_version:
                raise GoalConflict("目标授权版本已变化，请刷新后再清除绑定。")
        con.execute(
            "DELETE FROM goal_bindings WHERE root=? AND workspace_id=?",
            (canon_root, workspace_id),
        )
        return True


def _decision_stamp(auth_version, kind, payload, *, closeout):
    # Preserve ordinary decision identities across upgrades. An ordinary approval cannot admit a closeout.
    return _digest([auth_version, kind, payload] + (["closeout"] if closeout is True else []))


def evaluate_decision(
    con,
    goal_id: str,
    kind: str,
    details: dict | None = None,
    *,
    root: str | Path | None = None,
    workspace_id: str | None = None,
    auth_version: int | None = None,
    closeout: bool = False,
) -> dict:
    """Approve strictly inside valid authorization, scope, and budget — including on replay."""
    init(con)
    payload = details or {}
    stamp = _decision_stamp(auth_version, kind, payload, closeout=closeout)
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        if workspace_id is not None and row["workspace_id"] != workspace_id:
            raise GoalConflict("目标不属于当前工作区。")

        def _live_check(existing_auth_version: int | None = None) -> tuple[bool, str]:
            if kind in ALWAYS_MANUAL_ACTIONS:
                return False, f"requires_user:{kind}"
            if kind not in IN_SCOPE_ACTIONS:
                return False, "unknown_action"
            if row["status"] != "running":
                return False, f"goal_not_running:{row['status']}"
            if not row["authorization_active"]:
                return False, "authorization_inactive"
            if auth_version != row["auth_version"]:
                return False, "stale_auth_version"
            if existing_auth_version is not None and existing_auth_version != row["auth_version"]:
                return False, "stale_auth_version"
            if row["unknown_receipts"] > 0:
                return False, "uncertain_in_flight"
            if closeout is True:
                from misaka.core import goal_rounds

                if kind != "revise" or not goal_rounds.matches_closeout(con, row, payload):
                    return False, "scope_denied:closeout"
                return True, "authorized_closeout"
            scope_error = _check_scope_and_budget(row, kind, payload)
            if scope_error is not None:
                return False, scope_error
            return True, "in_scope_auto"

        existing = con.execute(
            "SELECT * FROM goal_decisions WHERE goal_id=? AND digest=?", (goal_id, stamp)
        ).fetchone()
        if existing:
            # Always recheck live authorization, version, revocation, scope, and budget on replay.
            live_ok, live_reason = _live_check(existing_auth_version=existing["auth_version"])
            approved = (existing["status"] == "approved") and live_ok
            reason = existing["reason"] if live_ok else live_reason
            return {
                "decisionId": existing["decision_id"],
                "approved": approved,
                "reason": reason,
                "deduplicated": True,
            }

        approved, reason = _live_check()
        did = "gd_" + secrets.token_hex(8)
        status = "approved" if approved else "waiting_decision"
        con.execute(
            "INSERT INTO goal_decisions(decision_id,goal_id,digest,kind,details_json,status,reason,auth_version,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (
                did,
                goal_id,
                stamp,
                kind,
                json.dumps(payload, ensure_ascii=False),
                status,
                reason,
                row["auth_version"],
                _now(),
            ),
        )
        return {
            "decisionId": did,
            "approved": approved,
            "reason": reason,
            "deduplicated": False,
        }


def bind_research_run(
    con,
    goal_id: str,
    run_id: str,
    *,
    root: str | Path | None = None,
    workspace_id: str | None = None,
) -> dict:
    """Server-only: bind a verified native research run to this goal."""
    init(con)
    rid = str(run_id or "").strip()
    if not rid:
        raise ValueError("研究运行编号不能为空。")
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        if workspace_id is not None and row["workspace_id"] != workspace_id:
            raise GoalConflict("目标不属于当前工作区。")
        if not _table_exists(con, "research_runs"):
            raise ValueError("缺少研究运行存储。")
        run = con.execute("SELECT id FROM research_runs WHERE id=?", (rid,)).fetchone()
        if run is None:
            raise ValueError(f"找不到研究运行：{rid}")
        effective_root = _canonical_root(root) or row["root"]
        if effective_root and _table_exists(con, "desktop_studies"):
            study = con.execute(
                "SELECT root, workspace_id FROM desktop_studies WHERE run_id=?",
                (rid,),
            ).fetchone()
            if study is None or _canonical_root(study["root"]) != effective_root or study["workspace_id"] != row["workspace_id"]:
                raise ValueError(f"研究运行不属于当前项目目录或工作区：{rid}")
        run_ids = json.loads(row["run_ids_json"])
        if rid not in run_ids:
            run_ids.append(rid)
            _record_history(con, row, "run_bound", {"runId": rid})
            con.execute(
                "UPDATE goal_runs SET run_ids_json=?, updated_at=? WHERE id=?",
                (json.dumps(run_ids, ensure_ascii=False), _now(), goal_id),
            )
    return get_goal(con, goal_id, root=root)


def set_required_answers(
    con,
    goal_id: str,
    required_answers: list[str],
    *,
    root: str | Path | None = None,
) -> dict:
    """Server-only: define the required answer keys that must be verified before completion."""
    init(con)
    items = [str(item).strip() for item in required_answers if str(item).strip()]
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        if row["status"] in TERMINAL_STATUSES:
            raise GoalConflict("已结束的目标不能修改必需回答列表。")
        _record_history(con, row, "required_answers_set", {"requiredAnswers": items})
        con.execute(
            "UPDATE goal_runs SET required_answers_json=?, updated_at=? WHERE id=?",
            (json.dumps(items, ensure_ascii=False), _now(), goal_id),
        )
    return get_goal(con, goal_id, root=root)


def verify_required_answer(
    con,
    goal_id: str,
    answer_id: str,
    *,
    artifact_id: str,
    verified_by: str,
    basis: str = "",
    root: str | Path | None = None,
) -> dict:
    """Server-only: record a verified required answer backed by a real bound research artifact."""
    init(con)
    aid = str(answer_id or "").strip()
    verifier = str(verified_by or "").strip()
    if not aid or not verifier:
        raise ValueError("必需回答编号与核验者不能为空。")
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        canon_root = _canonical_root(root) or row["root"]
        verified_art = _verify_bound_artifact(con, row, artifact_id, canon_root)
        verified_list = json.loads(row["verified_answers_json"])
        entry = {
            "id": aid,
            "artifactId": verified_art["id"],
            "runId": verified_art["runId"],
            "sha256": verified_art["sha256"],
            "verifiedBy": verifier,
            "basis": str(basis or "").strip(),
            "verifiedAt": _now(),
        }
        verified_list = [item for item in verified_list if item.get("id") != aid]
        verified_list.append(entry)
        _record_history(con, row, "answer_verified", entry)
        con.execute(
            "UPDATE goal_runs SET verified_answers_json=?, updated_at=? WHERE id=?",
            (json.dumps(verified_list, ensure_ascii=False), _now(), goal_id),
        )
    return get_goal(con, goal_id, root=root)


def record_budget_charge(
    con,
    goal_id: str,
    amount: int,
    *,
    receipt_id: str = "",
    root: str | Path | None = None,
) -> dict:
    """Server-only: monotonically record an actual charge/reservation against the goal budget."""
    init(con)
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
        raise ValueError("支出金额必须是非负整数。")
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        new_spent = row["budget_spent"] + amount
        _record_history(con, row, "budget_charged", {"amount": amount, "receiptId": receipt_id, "budgetSpent": new_spent})
        con.execute(
            "UPDATE goal_runs SET budget_spent=?, updated_at=? WHERE id=?",
            (new_spent, _now(), goal_id),
        )
    return get_goal(con, goal_id, root=root)


def resolve_unknown_receipts(
    con,
    goal_id: str,
    *,
    count: int,
    basis: str,
    root: str | Path | None = None,
) -> dict:
    """Server-only: explicitly resolve verified unknown receipts; never called by HTTP or resume."""
    init(con)
    if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
        raise ValueError("已核销回执数量必须是正整数。")
    if not str(basis or "").strip():
        raise ValueError("核销未知回执必须提供核验依据。")
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        remaining_unknown = max(0, row["unknown_receipts"] - count)
        next_blocker = None if remaining_unknown == 0 and row["blocker"] == "uncertain_in_flight" else row["blocker"]
        _record_history(
            con,
            row,
            "unknown_receipts_resolved",
            {"resolvedCount": count, "remainingUnknown": remaining_unknown, "basis": basis.strip()},
        )
        con.execute(
            "UPDATE goal_runs SET unknown_receipts=?, blocker=?, updated_at=? WHERE id=?",
            (remaining_unknown, next_blocker, _now(), goal_id),
        )
    return get_goal(con, goal_id, root=root)


def record_progress(
    con,
    goal_id: str,
    *,
    kind: str,
    summary: str = "",
    completed_item: str | None = None,
    next_step: str = "",
    root: str | Path | None = None,
) -> dict:
    """Advance only on concrete evidence/verification/manuscript progress; notice then pause on stall."""
    init(con)
    now = _now()
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        if row["status"] != "running":
            raise GoalConflict("目标已不在运行中。")
        completed = json.loads(row["completed_items_json"])
        if kind in PROGRESS_KINDS and completed_item and completed_item not in completed:
            completed.append(completed_item)
        if kind in PROGRESS_KINDS:
            con.execute(
                """UPDATE goal_runs
                   SET last_progress_at=?, last_progress_kind=?, stalled_rounds=0,
                       stalled_notice_sent=0, completed_items_json=?, next_step=?,
                       blocker=CASE WHEN blocker='stalled' THEN NULL ELSE blocker END,
                       updated_at=?
                   WHERE id=?""",
                (now, kind, json.dumps(completed, ensure_ascii=False), next_step or row["next_step"], now, goal_id),
            )
        else:
            rounds = row["stalled_rounds"] + 1
            notice = 1 if rounds >= 1 else row["stalled_notice_sent"]
            next_status = "paused" if rounds >= 2 and row["status"] == "running" else row["status"]
            blocker = "stalled" if next_status == "paused" and rounds >= 2 else row["blocker"]
            _record_history(con, row, "stall_warning" if rounds == 1 else "stalled_paused", {"kind": kind, "summary": summary})
            con.execute(
                """UPDATE goal_runs
                   SET version=version+1, stalled_rounds=?, stalled_notice_sent=?, status=?, blocker=?,
                       completed_items_json=?, next_step=?, updated_at=?
                   WHERE id=?""",
                (
                    rounds,
                    notice,
                    next_status,
                    blocker,
                    json.dumps(completed, ensure_ascii=False),
                    next_step or row["next_step"],
                    now,
                    goal_id,
                ),
            )
    return get_goal(con, goal_id, root=root)


def complete_goal(
    con,
    goal_id: str,
    *,
    status: str,
    evidence_refs: list[str],
    basis: str,
    root: str | Path | None = None,
) -> dict:
    """Server-only completion requiring real bound research artifacts and verified required answers."""
    init(con)
    if status not in TERMINAL_STATUSES:
        raise ValueError("结束状态必须是 achieved 或 bounded_closeout。")
    if not evidence_refs or not str(basis or "").strip():
        raise ValueError("结束目标必须提供具体证据引用与结束依据，不能凭口头判断完成。")
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        if row["status"] != "running" or not row["authorization_active"] or row["unknown_receipts"]:
            raise GoalConflict("目标未运行、授权已失效或回执仍未核清。")
        canon_root = _canonical_root(root) or row["root"]
        verified_artifacts = [
            _verify_bound_artifact(con, row, ref, canon_root, achieved=status == "achieved")
            for ref in evidence_refs
        ]
        verified = {v["id"]: v for v in json.loads(row["verified_answers_json"])}
        for answer in json.loads(row["required_answers_json"]):
            entry = verified.get(answer)
            if not entry or entry["artifactId"] not in evidence_refs or not any(
                    art["id"] == entry["artifactId"] and art["sha256"] == entry["sha256"]
                    for art in verified_artifacts):
                raise ValueError(f"必答项尚未核验或产物已变化。{answer}")
        if row["status"] != "running":
            raise GoalConflict("目标已不在运行中。")
        completed = json.loads(row["completed_items_json"])
        pending = [a for a in json.loads(row["acceptance_json"]) if a not in completed]
        if status == "achieved" and (pending or json.loads(row["pending_items_json"])):
            raise ValueError("验收条件仍有未完成项。")
        if status == "bounded_closeout":
            pending = list(dict.fromkeys(pending + json.loads(row["pending_items_json"])))

        versions = json.loads(row["evidence_versions_json"])
        for ref in evidence_refs:
            if ref not in versions:
                versions.append(ref)
        _record_history(
            con,
            row,
            status,
            {
                "evidenceRefs": list(evidence_refs),
                "verifiedArtifacts": verified_artifacts,
                "basis": basis.strip(),
            },
        )
        con.execute(
            """UPDATE goal_runs
               SET version=version+1, status=?, evidence_versions_json=?, pending_items_json=?, end_reason=?, blocker=NULL, next_step=NULL,
                   owner_instance_id=NULL, updated_at=?
               WHERE id=?""",
            (status, json.dumps(versions, ensure_ascii=False), json.dumps(pending, ensure_ascii=False), basis.strip(), _now(), goal_id),
        )
    return get_goal(con, goal_id, root=root)


def reconcile_on_restart(
    con,
    goal_id: str,
    *,
    root: str | Path | None = None,
    owner_alive: bool = False,
    in_flight: int = 0,
    unknown_receipts: int = 0,
    budget_spent: int | None = None,
) -> dict:
    """Reconcile persisted state after service restart without resending uncertain work."""
    init(con)
    with tasks.write_txn(con):
        row = _require(con, goal_id, root=root)
        next_spent = row["budget_spent"]
        if budget_spent is not None and budget_spent >= 0:
            # Charges are monotonic; reconciliation can never lower recorded spend.
            next_spent = max(row["budget_spent"], budget_spent)
        next_unknown = max(row["unknown_receipts"], int(unknown_receipts), 0 if owner_alive else int(in_flight))
        if next_spent != row["budget_spent"] or next_unknown != row["unknown_receipts"]:
            con.execute(
                "UPDATE goal_runs SET budget_spent=?, unknown_receipts=?, updated_at=? WHERE id=?",
                (next_spent, next_unknown, _now(), goal_id),
            )
            row = _require(con, goal_id, root=root)
        status = row["status"]
        if status != "running":
            return {"action": "keep", "status": status, "reason": "not_running", "unknownReceipts": next_unknown}
        if owner_alive:
            return {"action": "keep", "status": status, "reason": "owner_alive", "unknownReceipts": next_unknown}
        if next_unknown > 0 or in_flight > 0:
            con.execute(
                "UPDATE goal_runs SET version=version+1, status='blocked', blocker='uncertain_in_flight', updated_at=? WHERE id=?",
                (_now(), goal_id),
            )
            _record_history(
                con, row, "restart_blocked", {"unknownReceipts": next_unknown, "inFlight": in_flight}
            )
            return {
                "action": "blocked",
                "status": "blocked",
                "reason": "uncertain_in_flight",
                "unknownReceipts": next_unknown,
                "inFlight": in_flight,
            }
        if not row["authorization_active"]:
            con.execute(
                "UPDATE goal_runs SET version=version+1, status='waiting_decision', blocker='authorization_inactive', updated_at=? WHERE id=?",
                (_now(), goal_id),
            )
            return {"action": "waiting_decision", "status": "waiting_decision", "reason": "authorization_inactive"}
        if row["budget_cap"] - row["budget_spent"] <= row["closeout_reserve"]:
            con.execute(
                "UPDATE goal_runs SET version=version+1, status='blocked', blocker='closeout_reserve_reached', updated_at=? WHERE id=?",
                (_now(), goal_id),
            )
            return {"action": "blocked", "status": "blocked", "reason": "closeout_reserve_reached"}
        return {"action": "eligible_to_resume", "status": "running", "reason": "reconciled"}


def lookup_command_receipt(
    con,
    *,
    root: str | Path | None,
    workspace_id: str,
    request_id: str,
    goal_id: str,
    action: str,
    auth_version: int | None,
    digest: str,
) -> dict | None:
    """Return cached command response for an exact versioned idempotency match, or raise GoalConflict."""
    init(con)
    canon_root = _canonical_root(root)
    row = con.execute(
        "SELECT * FROM goal_commands WHERE root=? AND workspace_id=? AND request_id=?",
        (canon_root, workspace_id, request_id),
    ).fetchone()
    if row is None:
        return None
    if row["goal_id"] != goal_id or row["action"] != action or row["digest"] != digest:
        raise GoalConflict("该请求编号已用于其他操作，请核对原请求。")
    if auth_version is not None and row["auth_version"] != auth_version:
        raise GoalConflict("该请求编号的授权版本与原操作不一致。")
    return json.loads(row["response_json"])


def record_command_receipt(
    con,
    *,
    root: str | Path | None,
    workspace_id: str,
    request_id: str,
    goal_id: str,
    action: str,
    auth_version: int,
    digest: str,
    response: dict,
) -> None:
    """Store an idempotent command receipt scoped by (canonical root, workspace_id, request_id)."""
    init(con)
    canon_root = _canonical_root(root)
    with tasks.write_txn(con):
        con.execute(
            """INSERT INTO goal_commands(
                goal_id, root, workspace_id, request_id, action, auth_version, digest, response_json, created_at
            ) VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                goal_id,
                canon_root,
                workspace_id,
                request_id,
                action,
                auth_version,
                digest,
                json.dumps(response, ensure_ascii=False),
                _now(),
            ),
        )
