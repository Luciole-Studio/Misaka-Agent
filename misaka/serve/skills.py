"""Project-scoped, confirmed access to the existing Skills operation owners.

The catalogue and all Skill bytes stay in the core role store.  This module adds
only a request/confirmation receipt table to the service's existing catalogue DB;
it is not a second Skill database.  A mutation is reserved before dispatch and an
interrupted dispatch is never replayed automatically.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from dataclasses import asdict, is_dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.config import home
from misaka.core.skills import catalog as catalog_core
from misaka.core.skills import distribution, index, layers, operations, write
from misaka.core.skills.scope import SkillScope, is_excluded_skill_path, using_scope

from . import market_discovery, market_github, market_reviews, workspaces

BASE = "/api/v1/workspaces/{id}/skills"
CONFIRMATION_TTL = 300
_READ_ONLY = {
    "list", "scan", "pending", "ledger", "usage", "audit", "setup",
    "hub-browse", "hub-search", "hub-inspect", "hub-installed",
    "hub-update-check", "hub-snapshot-export", "tap-list", "bundled-diff",
    "bundled-modified", "optional-list", "sync-status", "curator-status",
    "generation-status", "backups",
}
_REMOTE_ORIGIN = {"sync-pull", "sync-push", "org-pull", "org-propose"}


class SkillArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(default="", max_length=256)
    query: str = Field(default="", max_length=220)
    source: str = Field(default="all", max_length=80)
    category: str = Field(default="", max_length=180)
    location: str = Field(default="", max_length=750)
    version: str = Field(default="", max_length=64)
    force: bool = False
    restore: bool = False
    dry_run: bool = False
    consolidate: bool = False
    online: bool = False
    expected_digest: str = Field(default="", max_length=64)
    reason: str = Field(default="manual", max_length=160)
    repo: str = Field(default="", max_length=200)
    protect_ids: list[str] = Field(default_factory=list, max_length=100)
    snapshot: dict[str, Any] | None = None
    remote_origin: str = Field(default="", max_length=500)


class SkillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    requestId: str = Field(min_length=1, max_length=256)
    operation: str = Field(min_length=1, max_length=64)
    arguments: SkillArguments = Field(default_factory=SkillArguments)
    confirmation: str = Field(default="", max_length=256)


def _jsonable(value):
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump())
    return value


def _canonical(value) -> str:
    return json.dumps(_jsonable(value), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _digest(operation: str, arguments: SkillArguments, *, action: str,
            confirmation: str = "") -> str:
    return hashlib.sha256(_canonical({
        "operation": operation,
        "arguments": arguments.model_dump(),
        "action": action,
        "confirmation": confirmation,
    }).encode()).hexdigest()


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS desk_skill_requests (
        workspace TEXT NOT NULL, client TEXT NOT NULL, request TEXT NOT NULL,
        operation TEXT NOT NULL, digest TEXT NOT NULL, status TEXT NOT NULL,
        confirmation TEXT, preview TEXT, result TEXT, error TEXT,
        base_digest TEXT, remote_origin TEXT, expires REAL,
        used INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL,
        PRIMARY KEY(workspace,client,request))""")


def _row(db, wid, client, request_id):
    _schema(db)
    return db.execute(
        "SELECT * FROM desk_skill_requests WHERE workspace=? AND client=? AND request=?",
        (wid, client, request_id),
    ).fetchone()


def _check_prior(row, digest):
    if row is not None and row["digest"] != digest:
        raise HTTPException(409, "同一请求编号不能提交不同内容。")


def _receipt(row) -> dict:
    result = {
        "requestId": row["request"],
        "operation": row["operation"],
        "status": row["status"],
    }
    for key, column in (("preview", "preview"), ("result", "result"),
                        ("error", "error"), ("baseDigest", "base_digest"),
                        ("remoteOrigin", "remote_origin")):
        if row[column]:
            result[key] = json.loads(row[column]) if column in {"preview", "result"} else row[column]
    if row["confirmation"]:
        result["confirmation"] = row["confirmation"]
    return result


def _reserve(db, wid, client, cmd, digest, *, status="unknown"):
    _schema(db)
    now = time.time()
    db.execute(
        """INSERT INTO desk_skill_requests
        (workspace,client,request,operation,digest,status,created,updated)
        VALUES(?,?,?,?,?,?,?,?)""",
        (wid, client, cmd.requestId, cmd.operation, digest, status, now, now),
    )


def _finish(db, wid, client, request_id, status, *, preview=None, result=None,
            error="", confirmation="", base_digest="", remote_origin="", expires=None):
    _schema(db)
    db.execute(
        """UPDATE desk_skill_requests SET status=?,preview=?,result=?,error=?,
        confirmation=?,base_digest=?,remote_origin=?,expires=?,updated=?
        WHERE workspace=? AND client=? AND request=?""",
        (status,
         _canonical(preview) if preview is not None else None,
         _canonical(result) if result is not None else None,
         error or None, confirmation or None, base_digest or None,
         remote_origin or None, expires, time.time(), wid, client, request_id),
    )


def _validate_tap(repo: str, path: str):
    if not market_github.REPO.fullmatch(repo):
        raise HTTPException(400, "tap 只接受公开 GitHub owner/repo。")
    relative = PurePosixPath(path or "skills/")
    if (relative.is_absolute() or ".." in relative.parts or "\\" in path
            or ":" in path or any(part.startswith(".") for part in relative.parts)):
        raise HTTPException(400, "tap 路径必须是仓库内的相对目录。")


def _validate(spec: catalog_core.Operation, arguments: SkillArguments, supplied: set[str]):
    allowed = {item.name for item in spec.parameters}
    if unknown := supplied - allowed:
        raise HTTPException(400, "此操作不接受参数：" + "、".join(sorted(unknown)))
    values = arguments.model_dump()
    for parameter in spec.parameters:
        value = values[parameter.name]
        if parameter.required and (value is None or value == "" or value == []):
            raise HTTPException(400, f"缺少参数：{parameter.name}")
        if parameter.choices and value not in (None, "", *parameter.choices):
            raise HTTPException(400, f"参数 {parameter.name} 的值无效。")
    if spec.id == "tap-add":
        _validate_tap(arguments.name, arguments.category)
    if spec.id == "hub-inspect" and not (arguments.name or arguments.location):
        raise HTTPException(400, "hub-inspect 需要 name 或 location。")
    if spec.id == "hub-install" and arguments.version and not arguments.name.startswith("gh-"):
        raise HTTPException(400, "version 只能用于已审核的 GitHub market 缓存。")
    if spec.id == "hub-snapshot-import":
        snapshot = arguments.snapshot or {}
        if not isinstance(snapshot.get("skills", []), list) or not isinstance(snapshot.get("taps", []), list):
            raise HTTPException(400, "快照必须包含 skills 和 taps 数组。")
        for tap in snapshot.get("taps", []):
            if not isinstance(tap, dict):
                raise HTTPException(400, "快照 tap 格式无效。")
            _validate_tap(str(tap.get("repo", "")), str(tap.get("path", "skills/")))
        for entry in snapshot.get("skills", []):
            if not isinstance(entry, dict) or not isinstance(entry.get("identifier"), str):
                raise HTTPException(400, "快照技能缺少来源标识。")


def _is_mutation(operation: str, arguments: SkillArguments) -> bool:
    if operation == "mode" and not arguments.name:
        return False
    return operation not in _READ_ONLY


def _scope(root: Path, wid: str) -> tuple[SkillScope, Path]:
    workspace = workspaces.workspace_path(root, wid)
    profile = home.path("roles_root") / "last_order"
    return SkillScope(profile, workspace), profile


def _public_scope(wid: str) -> dict:
    return {"workspaceId": wid, "role": "last_order", "storage": "core-role-skills"}


def _owned_pending(record: dict, scope: SkillScope) -> bool:
    payload = record.get("payload") or {}
    return (Path(payload.get("profile_dir", "")).absolute() == scope.profile
            and Path(payload.get("workspace", "")).absolute() == scope.workspace)


def _owned_ledger(row: dict, scope: SkillScope) -> bool:
    evidence = row.get("evidence") or {}
    if evidence.get("profile_dir") or evidence.get("workspace"):
        return (Path(evidence.get("profile_dir", "")).absolute() == scope.profile
                and Path(evidence.get("workspace", "")).absolute() == scope.workspace)
    changes = row.get("changes") or []
    return bool(changes) and all(
        Path(change.get("root", "")).absolute().is_relative_to(scope.profile / "skills")
        for change in changes
    )


def _base_digest(scope: SkillScope, operation: str) -> str:
    root = scope.profile / "skills"
    payload = {"skills": write.digest(root)}
    for relative in (".usage.json", ".curator_state", ".sync_state", ".sync_manifest",
                     ".bundled_manifest", ".no-bundled-skills", ".archive-origins.json",
                     ".hub/lock.json", ".hub/taps.json"):
        path = root / relative
        try:
            payload[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            payload[relative] = None
    if operation == "mode":
        payload["write_mode"] = write.write_mode()
    return hashlib.sha256(_canonical(payload).encode()).hexdigest()


def _assert_online(wid: str):
    if not market_github.online(wid):
        raise HTTPException(403, "仅本机模式，已停止外部连接。")


def _remote_origin(scope: SkillScope) -> str:
    from misaka.core.skills.vendor import skills_sync_client as sync
    with using_scope(scope):
        origin = sync.resolve_sync_base_url() or ""
    parsed = urlsplit(origin)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise HTTPException(409, "同步服务来源无效；未发送请求。")
    return origin.rstrip("/")


def _market_bundle(root: Path, wid: str, name: str, version: str):
    if name.startswith("my-") and version:
        raise HTTPException(409, "私人 market 方法保留在现有审核库中，不转换为 core 技能。")
    if not version or not name.startswith("gh-"):
        return None
    from misaka.core.skills.vendor.skills_hub_models import (
        SkillBundle,
        _parse_frontmatter,
    )
    with workspaces.catalog(root) as db:
        entry = market_reviews.lookup(db, wid, name, version, review=True)
    metadata = _parse_frontmatter(entry["texts"]["SKILL.md"])
    skill_name = metadata.get("name")
    if not isinstance(skill_name, str) or not skill_name.strip():
        raise HTTPException(409, "缓存的方法缺少有效名称。")
    identifier = f"misaka-desktop/{name}@{version}"
    return SkillBundle(
        name=skill_name.strip(),
        files=entry["texts"],
        source=entry["source"],
        identifier=identifier,
        trust_level="community",
        metadata={"repo": entry.get("repo", ""), "location": entry.get("location", ""),
                  "digest": entry["digest"], "version": version},
    )


def _core_arguments(operation: str, args: SkillArguments) -> dict:
    values = args.model_dump()
    allowed = {
        "hub-install": {"category", "force", "source"},
        "hub-update": {"force", "source"},
        "hub-update-check": {"source"},
        "hub-snapshot-import": {"force", "snapshot"},
        "tap-add": {"category"},
        "bundled-remove": {"dry_run"},
        "bundled-reset": {"restore"},
        "optional-restore": {"restore"},
        "curator-run": {"dry_run", "consolidate"},
        "generation-activate": {"expected_digest"},
        "backup": {"reason", "protect_ids"},
    }
    return {key: values[key] for key in allowed.get(operation, set())}


def _preview_local(operation: str, args: SkillArguments, scope: SkillScope) -> dict:
    from misaka.core.skills.vendor import curator, curator_backup, skill_usage
    with using_scope(scope):
        if operation == "mode":
            return {"current": write.write_mode(), "proposed": args.name}
        if operation in {"approve", "reject"}:
            record = write.get_pending(args.name)
            if record is None:
                raise HTTPException(404, "找不到待审核写入。")
            if not _owned_pending(record, scope):
                raise HTTPException(403, "待审核写入不属于当前角色和项目。")
            return {"pendingId": record.get("_pending_file_id") or record["id"],
                    "summary": record.get("summary", ""),
                    "payloadSha256": record.get("payload_sha256", ""),
                    "diff": write.pending_diff(record)}
        if operation == "rollback":
            target = next((row for row in write.entries() if row["id"] == args.name), None)
            if target is None:
                raise HTTPException(404, "找不到可回退的事务。")
            if not _owned_ledger(target, scope):
                raise HTTPException(403, "事务不属于当前角色和项目。")
            return {"ledgerId": target["id"], "action": target["action"],
                    "skill": target["skill"], "rollbackable": target.get("rollbackable", True)}
        if operation in {"adopt", "pin", "unpin", "archive", "restore", "sync-on", "sync-off"}:
            from misaka.core.skills.scope import find_skill
            found = find_skill(args.name)
            if found is None:
                raise HTTPException(404, "所选角色中没有这个可管理技能。")
            record = skill_usage.get_record(found["rel"])
            return {"skill": found["rel"], "current": record,
                    "proposed": {"pinned": operation == "pin"} if operation in {"pin", "unpin"} else {}}
        if operation in {"curator-pause", "curator-resume"}:
            return {"current": curator.load_state(), "paused": operation == "curator-pause"}
        if operation == "curator-run":
            return {"dryRun": args.dry_run, "consolidate": args.consolidate,
                    "candidates": len(skill_usage.curated_report()),
                    "note": "预览不调用模型；执行时 consolidate=false 只运行确定性整理。"}
        if operation == "backup":
            return {"reason": args.reason, "protectIds": args.protect_ids,
                    "skillFiles": sum(1 for path in (scope.profile / "skills").rglob("SKILL.md")
                                      if not is_excluded_skill_path(path))}
        if operation == "restore-backup":
            target = next((row for row in curator_backup.list_backups()
                           if row["id"] == args.name), None)
            if target is None:
                raise HTTPException(404, "找不到可恢复的备份。")
            return {"backup": target}
        return {"operation": operation, "name": args.name}


def _preview(root: Path, wid: str, cmd: SkillRequest, scope: SkillScope) -> dict:
    spec = catalog_core.get(cmd.operation)
    args = cmd.arguments
    if not _is_mutation(cmd.operation, args):
        return {"readOnly": True, "scope": _public_scope(wid)}
    base = _base_digest(scope, cmd.operation)
    remote_origin = _remote_origin(scope) if cmd.operation in _REMOTE_ORIGIN else ""
    if remote_origin:
        _assert_online(wid)
    if spec.support == "restricted":
        changes = {"restricted": True, "reason": spec.reason}
    elif cmd.operation in distribution.OPERATIONS:
        bundle = _market_bundle(root, wid, args.name, args.version) if cmd.operation == "hub-install" else None
        if cmd.operation in {"hub-install", "hub-update", "hub-update-check", "hub-snapshot-import"} and not bundle:
            if cmd.operation == "hub-snapshot-import" and not (args.snapshot or {}).get("skills"):
                pass
            else:
                _assert_online(wid)
        kwargs = _core_arguments(cmd.operation, args)
        if bundle is not None:
            kwargs["bundle"] = bundle
            kwargs["sources"] = []
        kwargs["dry_run"] = True
        changes = distribution.execute(cmd.operation, args.name or None, scope=scope, **kwargs)
    else:
        changes = _preview_local(cmd.operation, args, scope)
    target = args.model_dump(exclude={"snapshot", "protect_ids"})
    if args.snapshot is not None:
        target["snapshotSkills"] = len(args.snapshot.get("skills", []))
        target["snapshotTaps"] = len(args.snapshot.get("taps", []))
    return {"scope": _public_scope(wid), "target": target, "baseDigest": base,
            "remoteOrigin": remote_origin, "changes": changes,
            "permissions": list(spec.permissions), "cost": spec.cost.public(),
            "recipient": spec.recipient, "recovery": spec.recovery,
            "support": spec.support, "reason": spec.reason}


def _scan(workspace: Path) -> dict:
    from misaka.core.skills import guard
    root = workspace / "skills"
    reports = []
    for path in layers.iter_project_skill_files(root):
        result = guard.scan_skill(path.parent, source="project", honor_ignore=False)
        reports.append({"skill": path.parent.name, "verdict": result.verdict,
                        "summary": result.summary,
                        "report": guard.format_scan_report(result)})
    return {"success": True, "skills": reports, "count": len(reports)}


def _list(scope: SkillScope) -> dict:
    roots = layers.skill_roots(str(scope.profile), str(scope.workspace))
    rows = [{"name": row["name"], "description": row["description"],
             "category": row["category"], "layer": row["layer"],
             "source": row.get("source", ""), "path": row["path"]}
            for row in index.build(roots)]
    return {"success": True, "skills": rows, "count": len(rows)}


def _perform(root: Path, wid: str, cmd: SkillRequest, scope: SkillScope) -> dict:
    args = cmd.arguments
    operation = cmd.operation
    spec = catalog_core.get(operation)
    if spec.support == "restricted":
        raise HTTPException(403, spec.reason)
    if operation == "hub-browse":
        return {"success": True, **market_discovery.local(root, wid, browse=True)}
    if operation == "hub-search":
        if args.online:
            _assert_online(wid)
        return {"success": True, **market_discovery._search(
            root, wid, market_discovery.Query(query=args.query, online=args.online,
                                              refresh=False))}
    if operation == "hub-inspect" and args.location:
        _assert_online(wid)
        return {"success": True, **market_reviews.preview(
            root, wid, market_reviews.Request(location=args.location))}
    if operation == "hub-inspect":
        _assert_online(wid)
    if operation == "setup":
        from misaka.core.skills.runtime import SkillRuntime
        roots = layers.skill_roots(str(scope.profile), str(scope.workspace))
        entry, error = index.resolve(roots, args.name)
        if error:
            raise HTTPException(404, error)
        runtime = SkillRuntime(scope.profile, platform="desktop")
        try:
            return {"success": True, **runtime.readiness(
                entry["frontmatter"], args.name, capture=False)}
        finally:
            runtime.close()
    if operation == "scan":
        return _scan(scope.workspace)
    if operation == "list":
        return _list(scope)
    if operation == "mode":
        current = write.write_mode()
        if not args.name:
            return {"success": True, "mode": current}
        config = layers.load_skills_config()
        config["skill_write_mode"] = args.name
        layers.write_skills_config(config)
        return {"success": True, "previous": current, "mode": write.write_mode()}
    if operation in {"pending", "ledger", "backups"}:
        if operation == "pending":
            rows = [row for row in write.list_pending() if _owned_pending(row, scope)]
            return {"success": True, "mode": write.write_mode(), "pending": rows}
        if operation == "ledger":
            rows = [row for row in write.entries() if _owned_ledger(row, scope)]
            return {"success": True, "entries": rows[-100:]}
        from misaka.core.skills.vendor import curator_backup
        with using_scope(scope):
            return {"success": True, "backups": curator_backup.list_backups()}
    if operation in {"approve", "reject", "rollback"}:
        from misaka.core.skills import manage
        with using_scope(scope), write.mutation_lock():
            write.recover_transactions()
            if operation == "rollback":
                target = next((row for row in write.entries() if row["id"] == args.name), None)
                if target is None:
                    raise HTTPException(404, "找不到可回退的事务。")
                if not _owned_ledger(target, scope):
                    raise HTTPException(403, "事务不属于当前角色和项目。")
                ok, message = write.rollback(args.name)
                return {"success": ok, "message": message, "ledgerId": args.name}
            record = write.get_pending(args.name)
            if record is None and operation == "reject":
                record = next((row for row in write.list_pending()
                               if (row.get("payload") or {}).get("name") == args.name), None)
            if record is None:
                raise HTTPException(404, "找不到待审核写入。")
            if not _owned_pending(record, scope):
                raise HTTPException(403, "待审核写入不属于当前角色和项目。")
            pending_id = record.get("_pending_file_id") or record["id"]
            if operation == "reject":
                write.discard_pending(pending_id)
                write.record("reject", (record.get("payload") or {}).get("name", ""),
                             evidence={"pending_id": record["id"]})
                return {"success": True, "rejected": pending_id}
            result = manage.apply_pending(record)
            if result.get("success"):
                write.discard_pending(pending_id)
            return {**result, "pendingId": pending_id}
    if operation == "hub-snapshot-import" and args.snapshot is None:
        raise HTTPException(400, "快照导入需要 snapshot 对象，不接受文件路径。")
    bundle = _market_bundle(root, wid, args.name, args.version) if operation == "hub-install" else None
    if operation in {"hub-install", "hub-update", "hub-update-check"} and bundle is None:
        _assert_online(wid)
    if operation == "hub-snapshot-import" and (args.snapshot or {}).get("skills"):
        _assert_online(wid)
    if operation in _REMOTE_ORIGIN:
        _assert_online(wid)
    kwargs = _core_arguments(operation, args)
    if bundle is not None:
        kwargs["bundle"] = bundle
        kwargs["sources"] = []
    return operations.execute(operation, args.name or None,
                              profile_dir=str(scope.profile), workspace=str(scope.workspace), **kwargs)


def _preview_thread(root: Path, wid: str, client: str, cmd: SkillRequest,
                    supplied: set[str]) -> dict:
    spec = catalog_core.get(cmd.operation)
    _validate(spec, cmd.arguments, supplied)
    if cmd.confirmation:
        raise HTTPException(400, "预览请求不接收 confirmation。")
    digest = _digest(cmd.operation, cmd.arguments, action="preview",
                     confirmation=cmd.confirmation)
    scope, _ = _scope(root, wid)
    with workspaces.catalog(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prior = _row(db, wid, client, cmd.requestId)
        _check_prior(prior, digest)
        if prior is not None:
            return _receipt(prior)
        _reserve(db, wid, client, cmd, digest)
    try:
        preview = _preview(root, wid, cmd, scope)
        status = "previewed"
        error = ""
    except HTTPException as exc:
        preview = None
        status, error = "rejected", str(exc.detail)
    except Exception as exc:  # noqa: BLE001 - preview failure is a durable receipt
        preview = None
        status, error = "rejected", str(exc)
    with workspaces.catalog(root) as db:
        confirmation = secrets.token_urlsafe(32) if status == "previewed" else ""
        _finish(db, wid, client, cmd.requestId, status, preview=preview, error=error,
                confirmation=confirmation,
                base_digest=(preview or {}).get("baseDigest", ""),
                remote_origin=(preview or {}).get("remoteOrigin", ""),
                expires=time.time() + CONFIRMATION_TTL if confirmation else None)
        return _receipt(_row(db, wid, client, cmd.requestId))


def _reserve_execution(root: Path, wid: str, client: str, cmd: SkillRequest,
                       digest: str, base_digest: str) -> bool:
    with workspaces.catalog(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prior = _row(db, wid, client, cmd.requestId)
        _check_prior(prior, digest)
        if prior is not None:
            return False
        if _is_mutation(cmd.operation, cmd.arguments):
            if not cmd.confirmation:
                raise HTTPException(409, "变更操作需要先预览并确认。")
            preview = db.execute(
                """SELECT * FROM desk_skill_requests
                WHERE workspace=? AND client=? AND confirmation=? AND status='previewed'""",
                (wid, client, cmd.confirmation),
            ).fetchone()
            if (preview is None or preview["used"] or not preview["expires"]
                    or preview["expires"] <= time.time()):
                raise HTTPException(409, "确认已使用、过期或不存在，请重新预览。")
            expected_preview = _digest(cmd.operation, cmd.arguments, action="preview")
            if (preview["operation"] != cmd.operation or preview["digest"] != expected_preview
                    or preview["base_digest"] != base_digest):
                raise HTTPException(409, "预览后内容或状态已变化，请重新预览。")
            if preview["remote_origin"] and preview["remote_origin"] != cmd.arguments.remote_origin:
                raise HTTPException(409, "请核对并确认预览中的精确远端来源。")
            db.execute(
                "UPDATE desk_skill_requests SET used=1 WHERE workspace=? AND client=? AND request=?",
                (wid, client, preview["request"]),
            )
        _reserve(db, wid, client, cmd, digest)
    return True


def _execute_thread(root: Path, wid: str, client: str, cmd: SkillRequest,
                    supplied: set[str]) -> dict:
    spec = catalog_core.get(cmd.operation)
    _validate(spec, cmd.arguments, supplied)
    digest = _digest(cmd.operation, cmd.arguments, action="execute",
                     confirmation=cmd.confirmation)
    scope, _ = _scope(root, wid)
    mutation = _is_mutation(cmd.operation, cmd.arguments)
    base = _base_digest(scope, cmd.operation) if mutation else ""
    if spec.support == "restricted":
        raise HTTPException(403, spec.reason)
    inserted = _reserve_execution(root, wid, client, cmd, digest, base)
    with workspaces.catalog(root) as db:
        prior = _row(db, wid, client, cmd.requestId)
        if not inserted or prior["status"] != "unknown":
            return _receipt(prior)
    try:
        result = _perform(root, wid, cmd, scope)
        status = "completed" if result.get("success") else "accepted" if result.get("pending_id") else "rejected"
        error = "" if result.get("success") else str(result.get("error") or result.get("message") or "操作未完成。")
        http_status = 409
    except HTTPException as exc:
        status, result, error = "rejected", None, str(exc.detail)
        http_status = exc.status_code
    except Exception as exc:  # noqa: BLE001 - unknown outcome must never be replayed
        status, result, error = "unknown", None, str(exc)
        http_status = 409
    with workspaces.catalog(root) as db:
        _finish(db, wid, client, cmd.requestId, status, result=result, error=error,
                base_digest=base)
        receipt = _receipt(_row(db, wid, client, cmd.requestId))
    if status == "rejected" and error and result is None:
        raise HTTPException(http_status, error)
    return receipt


async def _catalog(request: Request):
    workspaces.workspace_path(request.app.state.root, request.path_params["id"])
    return JSONResponse({"operations": catalog_core.public_catalog(),
                         "scope": _public_scope(request.path_params["id"])})


async def _preview_request(request: Request):
    cmd = SkillRequest.model_validate(await request.json())
    receipt = await asyncio.to_thread(
        _preview_thread, request.app.state.root, request.path_params["id"],
        request.state.client_id, cmd, set(cmd.arguments.model_fields_set),
    )
    return JSONResponse(receipt)


async def _execute_request(request: Request):
    cmd = SkillRequest.model_validate(await request.json())
    receipt = await asyncio.to_thread(
        _execute_thread, request.app.state.root, request.path_params["id"],
        request.state.client_id, cmd, set(cmd.arguments.model_fields_set),
    )
    return JSONResponse(receipt)


async def _receipt_request(request: Request):
    row = await asyncio.to_thread(
        _read_receipt, request.app.state.root, request.path_params["id"],
        request.state.client_id, request.path_params["requestId"],
    )
    return JSONResponse(row)


def _read_receipt(root: Path, wid: str, client: str, request_id: str) -> dict:
    workspaces.workspace_path(root, wid)
    with workspaces.catalog(root) as db:
        row = _row(db, wid, client, request_id)
        if row is None:
            raise HTTPException(404, "找不到此请求的回执。")
        return _receipt(row)


routes = [
    Route(BASE, _catalog),
    Route(BASE + "/preview", _preview_request, methods=["POST"]),
    Route(BASE + "/execute", _execute_request, methods=["POST"]),
    Route(BASE + "/receipts/{requestId}", _receipt_request),
]
