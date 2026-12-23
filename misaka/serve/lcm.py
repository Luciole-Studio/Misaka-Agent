"""Typed, preview-first LCM maintenance API for the local desktop service.

The LCM database and session archives remain the only content stores. This module
adds operation schemas, confirmation tickets and receipts; it does not execute
scripts supplied by a client or create a second LCM database.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import hmac
import importlib
import json
import re
import secrets
import shutil
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.core.session_manager import SessionManager
from misaka.extensions.misaka_lcm.host import (
    config_bridge,
    context_engine,
    repair,
    settings,
    storage,
)
from misaka.serve import sessions, worker, workspaces
from misaka.serve.contracts import Identifier

# The vendor command/tools modules evaluate Path.home() at import time, so they
# must stay lazy: restricted desktop-service processes can start without HOME.
_LAZY_VENDOR = {
    "lcm_command": ("misaka.extensions.misaka_lcm.vendor.command", None),
    "lcm_tools": ("misaka.extensions.misaka_lcm.vendor.tools", None),
    "presets": ("misaka.extensions.misaka_lcm.vendor.presets", None),
    "rebuild_assertions": ("misaka.extensions.misaka_lcm.vendor.assertion_rebuild", "rebuild_assertions"),
    "backup_database": ("misaka.extensions.misaka_lcm.vendor.maintenance", "backup_database"),
}


def __getattr__(name: str):
    try:
        module_name, attribute = _LAZY_VENDOR[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    module = importlib.import_module(module_name)
    value = module if attribute is None else getattr(module, attribute)
    globals()[name] = value
    return value


def _vendor(name: str):
    """Resolve a lazy vendor attribute, honouring module-level overrides."""
    value = globals().get(name)
    return value if value is not None else __getattr__(name)


_REPAIR_BACKUP_PATH = re.compile(r"^The files as they were: (.+)$", re.MULTILINE)
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LOCKS: dict[tuple[int, str], threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _workspace_lock(app, workspace_id: str):
    key = (id(app), workspace_id)
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


class EmptyParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DoctorParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    section: Literal[
        "summary", "clean", "clean-lifecycle", "repair", "schema-stamp", "source", "retention"
    ] = "summary"


class RollupsRebuildParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    period: Literal["day", "week", "month", "all"]
    date: str | None = Field(default=None, pattern=_DATE.pattern)

    @model_validator(mode="after")
    def valid_date(self):
        if self.date is not None:
            try:
                date.fromisoformat(self.date)
            except ValueError:
                raise ValueError("date must be a valid YYYY-MM-DD date") from None
        return self


class AssertionsParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    limit: int = Field(default=100, ge=1, le=1000)


class PresetShowParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=128)


class PresetApplyParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=128)


class EmbedBackfillParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    limit: int = Field(default=200, ge=1, le=10000)
    corpus: Literal["summary", "chunks", "both"] = "summary"
    policy: Literal["conversational", "heads", "full"] | None = None
    retryUncertain: bool = False
    confirmRawText: bool = False
    dtype: Literal["float32", "int8"] | None = None

    @model_validator(mode="after")
    def corpus_options(self):
        if self.policy is not None and self.corpus == "summary":
            raise ValueError("policy requires the chunks or both corpus")
        if self.confirmRawText and self.corpus == "summary":
            raise ValueError("confirmRawText requires the chunks or both corpus")
        return self


class RecallConfigureParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool
    provider: str | None = Field(default=None, min_length=1, max_length=128)
    model: str | None = Field(default=None, min_length=1, max_length=512)


class LCMCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    requestId: Identifier
    workspaceId: Identifier
    operation: Identifier
    sessionId: Identifier | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    confirmation: str = Field(default="", max_length=256)

    def digest(self, operation: str) -> str:
        payload = self.model_dump(exclude={"confirmation"})
        payload["operation"] = operation
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class OperationSpec:
    name: str
    parameters: type[BaseModel]
    effect: Literal["read", "write"]
    description: str
    permission: str
    model_calls: Literal["none", "on-execute"]
    backup: str
    restore: str
    requires_session: bool = False
    executable: bool = True

    @property
    def read_only(self) -> bool:
        return self.effect == "read"


_SPECS = {
    "lcm.doctor": OperationSpec(
        "lcm.doctor", DoctorParameters, "read", "Read LCM database, index, payload and lifecycle health.",
        "paired-session", "none", "none", "none"),
    "lcm.doctor.clean": OperationSpec(
        "lcm.doctor.clean", EmptyParameters, "read", "Scan pattern-matched cleanup candidates without deleting.",
        "paired-session", "none", "none", "none"),
    "lcm.doctor.clean.apply": OperationSpec(
        "lcm.doctor.clean.apply", EmptyParameters, "write", "Delete only previewed pattern-matched cleanup candidates.",
        "paired-session+confirmation; LCM_DOCTOR_CLEAN_APPLY_ENABLED=true", "none",
        "automatic timestamped SQLite backup", "restore the reported backup with LCM stopped"),
    "lcm.doctor.clean-lifecycle": OperationSpec(
        "lcm.doctor.clean-lifecycle", EmptyParameters, "read", "Scan empty lifecycle rows without deleting.",
        "paired-session", "none", "none", "none"),
    "lcm.doctor.clean-lifecycle.apply": OperationSpec(
        "lcm.doctor.clean-lifecycle.apply", EmptyParameters, "write", "Delete only previewed empty lifecycle rows.",
        "paired-session+confirmation; LCM_DOCTOR_CLEAN_APPLY_ENABLED=true", "none",
        "automatic timestamped SQLite backup", "restore the reported backup with LCM stopped"),
    "lcm.doctor.repair": OperationSpec(
        "lcm.doctor.repair", EmptyParameters, "read", "Inspect message and summary FTS indexes without repairing.",
        "paired-session", "none", "none", "none"),
    "lcm.doctor.repair.apply": OperationSpec(
        "lcm.doctor.repair.apply", EmptyParameters, "write", "Rebuild the previewed message and summary FTS indexes.",
        "paired-session+confirmation", "none", "automatic timestamped SQLite backup",
        "restore the reported backup with LCM stopped"),
    "lcm.doctor.repair.schema-stamp": OperationSpec(
        "lcm.doctor.repair.schema-stamp", EmptyParameters, "read", "Classify an interim LCM schema stamp without changing it.",
        "paired-session", "none", "none", "none"),
    "lcm.doctor.repair.schema-stamp.apply": OperationSpec(
        "lcm.doctor.repair.schema-stamp.apply", EmptyParameters, "write", "Reset only a previewed interim schema stamp.",
        "paired-session+confirmation", "none", "automatic timestamped SQLite backup",
        "restore the reported backup with LCM stopped"),
    "lcm.doctor.source": OperationSpec(
        "lcm.doctor.source", EmptyParameters, "read", "Inspect legacy blank-source rows without normalizing.",
        "paired-session", "none", "none", "none"),
    "lcm.doctor.source.apply": OperationSpec(
        "lcm.doctor.source.apply", EmptyParameters, "write", "Normalize previewed legacy blank-source rows to unknown.",
        "paired-session+confirmation", "none", "automatic timestamped SQLite backup",
        "restore the reported backup with LCM stopped"),
    "lcm.doctor.retention": OperationSpec(
        "lcm.doctor.retention", EmptyParameters, "read", "Report stored-session retention evidence without deleting.",
        "paired-session", "none", "none", "none"),
    "lcm.rollups.status": OperationSpec(
        "lcm.rollups.status", EmptyParameters, "read", "Read temporal-rollup status for the selected session.",
        "paired-session", "none", "none", "none"),
    "lcm.rollups.rebuild": OperationSpec(
        "lcm.rollups.rebuild", RollupsRebuildParameters, "write", "Rebuild a bounded UTC set of derived temporal rollups.",
        "paired-session+confirmation", "none", "derived data; no content backup required",
        "rebuild the same periods again", requires_session=True),
    "lcm.assertions.rebuild": OperationSpec(
        "lcm.assertions.rebuild", AssertionsParameters, "write", "Rebuild one bounded batch of derived assertions.",
        "paired-session+confirmation", "on-execute", "durable per-source receipts; optional SQLite backup",
        "restore an optional backup or rebuild assertions", requires_session=True),
    "lcm.preset.show": OperationSpec(
        "lcm.preset.show", PresetShowParameters, "read", "Inspect shipped preset metadata and benchmark provenance.",
        "paired-session", "none", "none", "none"),
    "lcm.preset.suggest": OperationSpec(
        "lcm.preset.suggest", EmptyParameters, "read", "Suggest a shipped preset without changing configuration.",
        "paired-session", "none", "none", "none"),
    "lcm.preset.apply": OperationSpec(
        "lcm.preset.apply", PresetApplyParameters, "read", "Preview preset environment changes; upstream apply is preview-only.",
        "paired-session", "none", "none", "none", executable=False),
    "lcm.embed.warmup": OperationSpec(
        "lcm.embed.warmup", EmptyParameters, "write", "Probe the configured embedding provider and register its dimension.",
        "paired-session+confirmation", "on-execute", "optional lcm.backup before changing the embedding profile",
        "restore an optional backup and rerun warmup"),
    "lcm.embed.backfill": OperationSpec(
        "lcm.embed.backfill", EmbedBackfillParameters, "write", "Populate a bounded set of missing embeddings.",
        "paired-session+confirmation; raw cloud text requires confirmRawText", "on-execute",
        "durable in-flight ledger; optional lcm.backup", "restore an optional backup; uncertain rows require explicit retry"),
    "lcm.recall.get": OperationSpec(
        "lcm.recall.get", EmptyParameters, "read", "Read saved and effective automatic-recall settings.",
        "paired-session", "none", "none", "none"),
    "lcm.recall.configure": OperationSpec(
        "lcm.recall.configure", RecallConfigureParameters, "write", "Change automatic-recall and embedding preferences.",
        "paired-session+confirmation", "on-execute when enabling", "automatic settings-file copy",
        "restore the reported settings copy or apply saved_before"),
    "lcm.backup": OperationSpec(
        "lcm.backup", EmptyParameters, "write", "Create a timestamped SQLite backup of the existing LCM cache.",
        "paired-session+confirmation", "none", "the backup is the artifact",
        "stop LCM and restore the reported .sqlite3 file"),
    "lcm.repair": OperationSpec(
        "lcm.repair", EmptyParameters, "write", "Name legacy checkpoint summaries in this workspace's session archives.",
        "paired-session+confirmation", "none", "automatic per-file copies under state/lcm-repair-*",
        "copy the reported originals back with LCM stopped"),
    "lcm.rotate": OperationSpec(
        "lcm.rotate", EmptyParameters, "write", "Advance the selected session's lifecycle frontier past pre-tail raw messages.",
        "paired-session+confirmation", "none", "automatic rolling rotate-latest SQLite backup",
        "restore the rolling backup with LCM stopped", requires_session=True),
}

_ALIASES = {
    "doctor": "lcm.doctor",
    "rollups": "lcm.rollups.status",
    "assertions": "lcm.assertions.rebuild",
    "preset": "lcm.preset.show",
    "embed": "lcm.embed.warmup",
    "recall": "lcm.recall.get",
    "recall.settings": "lcm.recall.get",
    "sources": "lcm.doctor.source",
    "index": "lcm.doctor.repair",
    "backup": "lcm.backup",
    "repair": "lcm.repair",
    "rotate": "lcm.rotate",
}


def _spec(operation: str) -> OperationSpec:
    try:
        return _SPECS[_ALIASES.get(operation, operation)]
    except KeyError:
        raise HTTPException(404, "未知 LCM 操作。") from None


def catalog() -> list[dict]:
    return [
        {
            "id": spec.name,
            "description": spec.description,
            "effect": spec.effect,
            "permission": spec.permission,
            "requiresConfirmation": not spec.read_only,
            "requiresSession": spec.requires_session,
            "executable": spec.executable,
            "modelCalls": spec.model_calls,
            "backup": spec.backup,
            "restore": spec.restore,
            "parameters": spec.parameters.model_json_schema(),
        }
        for spec in _SPECS.values()
    ]


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, default=str).encode()).hexdigest()


def _scalar(value: str):
    if value in {"true", "false"}:
        return value == "true"
    if re.fullmatch(r"-?\d+", value):
        try:
            return int(value)
        except ValueError:
            pass
    if re.fullmatch(r"-?\d+\.\d+", value):
        try:
            return float(value)
        except ValueError:
            pass
    return value


def _text_data(text: str) -> dict:
    fields = {}
    for line in text.splitlines():
        if line.startswith("- ") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip()] = _scalar(value.strip())
    return {"format": "text", "text": text, "fields": fields}


def _context(app, command: LCMCommand):
    workspace = workspaces.workspace_path(app.state.root, command.workspaceId)
    if command.sessionId is None:
        ctx = storage.context(SimpleNamespace(cwd=str(workspace), sessionManager=None,
                                              model=None, modelRegistry=None), workspace, "misaka")
        return ctx, workspace, None
    manager = sessions._manager(app)
    row, path, _cwd = manager._lookup(command.sessionId)
    if row["workspaceId"] != command.workspaceId:
        raise HTTPException(403, "该会话不属于当前项目。")
    native = SessionManager.open(str(path))
    ctx = storage.context(SimpleNamespace(cwd=str(workspace), sessionManager=native,
                                          model=None, modelRegistry=None), workspace, "misaka")
    return ctx, workspace, native


def _engine(ctx):
    database = Path(config_bridge.database_path(ctx))
    if not database.is_file():
        return None, database
    return context_engine.bound_engine(ctx), database


def _release(ctx) -> None:
    try:
        context_engine.close(ctx)
    finally:
        context_engine.release_project(ctx)


def _base_plan(app, command: LCMCommand, spec: OperationSpec, target: str, data: dict,
               *, executable=True, impact=None, session_required=False) -> dict:
    if spec.requires_session and command.sessionId is None:
        raise HTTPException(400, "该操作需要选择会话。")
    return {
        "requestId": command.requestId,
        "operation": spec.name,
        "workspaceId": command.workspaceId,
        "sessionId": command.sessionId,
        "status": "completed" if spec.read_only else "preview",
        "readOnly": spec.read_only,
        "executable": bool(executable and spec.executable),
        "permission": spec.permission,
        "requiresConfirmation": not spec.read_only,
        "modelCalls": spec.model_calls,
        "calls": 0,
        "target": target,
        "impact": impact or spec.description,
        "backup": spec.backup,
        "restore": spec.restore,
        "data": data,
    }


def _doctor_data(engine, database: Path, section: str) -> dict:
    if engine is None:
        return {"databaseExists": False, "overall": "unavailable", "databasePath": str(database)}
    if section == "summary":
        return json.loads(_vendor("lcm_tools").lcm_doctor({}, engine=engine))
    if section == "clean":
        return _vendor("lcm_command")._scan_clean_candidates(engine)
    if section == "clean-lifecycle":
        return json.loads(_vendor("lcm_tools").lcm_doctor({}, engine=engine)) | {
            "lifecycleCleanup": _empty_lifecycle(engine)
        }
    if section == "repair":
        return _vendor("lcm_command")._scan_fts_repair(engine)
    if section == "schema-stamp":
        return _vendor("lcm_command")._classify_schema_stamp(database)
    if section == "source":
        return engine._store.get_source_normalization_plan()
    if section == "retention":
        return _vendor("lcm_command")._scan_retention_candidates(engine)
    raise ValueError("Unknown doctor section")


def _empty_lifecycle(engine) -> dict:
    """Read the same empty-row evidence used by the text command, without deleting."""
    text = _vendor("lcm_command")._doctor_clean_lifecycle_text(engine)
    return _text_data(text)


def _preview(app, command: LCMCommand, spec: OperationSpec):
    try:
        params = spec.parameters.model_validate(command.parameters)
    except ValueError as error:
        raise HTTPException(400, "LCM 操作参数不正确。") from error
    ctx, workspace, _native = _context(app, command)
    try:
        name = spec.name
        if name == "lcm.recall.get":
            config = config_bridge.load_config(ctx=ctx)
            data = {
                "target": str(settings.path()),
                "saved": settings.read(),
                "effective": {key: getattr(config, key) for key in settings._FIELDS},
                "configSources": {key: config.config_sources.get(key, "default") for key in settings._FIELDS},
            }
            return _base_plan(app, command, spec, str(settings.path()), data), {"ctx": ctx, "params": params}
        if name == "lcm.recall.configure":
            preview = settings.preview(params.enabled, provider=params.provider, model=params.model)
            return _base_plan(app, command, spec, preview["target"], preview,
                              impact="Changes global MISAKA LCM recall preferences; enabling probes embeddings."), {
                                  "ctx": ctx, "params": params, "settings": preview}
        if name == "lcm.repair":
            plan = repair.plan(workspace=workspace)
            data = plan.public()
            return _base_plan(app, command, spec, str(plan.root), data,
                              executable=plan.changed > 0,
                              impact=f"Names {plan.entries} checkpoint summaries in {plan.changed} session files."), {
                                  "ctx": ctx, "params": params, "repair": plan}
        if name.startswith("lcm.preset."):
            presets = _vendor("presets")
            if name == "lcm.preset.show":
                preset = presets.get_preset(params.name)
                if preset is None:
                    raise HTTPException(404, "找不到该 LCM preset。")
                data = dataclasses.asdict(preset)
            else:
                config = config_bridge.load_config(ctx=ctx)
                engine = SimpleNamespace(context_length=128_000, provider="", model="", _config=config,
                                         context_threshold=config.context_threshold,
                                         _context_threshold_source="")
                if name == "lcm.preset.suggest":
                    data = presets.preset_status_payload(engine)
                else:
                    preset = presets.get_preset(params.name)
                    if preset is None:
                        raise HTTPException(404, "找不到该 LCM preset。")
                    data = {
                        "preset": dataclasses.asdict(preset),
                        "dryRunDelta": presets._preset_dry_run_delta(preset, config),
                        "environmentDiff": presets.preset_env_diff(preset, config),
                        "readOnly": True,
                        "runtimeMutation": False,
                        "note": "Upstream preset apply is preview-only; no environment or runtime settings were changed.",
                    }
            return _base_plan(app, command, spec, "lcm-presets", data), {"ctx": ctx, "params": params}

        engine, database = _engine(ctx)
        if name.startswith("lcm.doctor.") or name == "lcm.doctor":
            section = "summary" if name == "lcm.doctor" else {
                "lcm.doctor.clean": "clean",
                "lcm.doctor.clean.apply": "clean",
                "lcm.doctor.clean-lifecycle": "clean-lifecycle",
                "lcm.doctor.clean-lifecycle.apply": "clean-lifecycle",
                "lcm.doctor.repair": "repair",
                "lcm.doctor.repair.apply": "repair",
                "lcm.doctor.repair.schema-stamp": "schema-stamp",
                "lcm.doctor.repair.schema-stamp.apply": "schema-stamp",
                "lcm.doctor.source": "source",
                "lcm.doctor.source.apply": "source",
                "lcm.doctor.retention": "retention",
            }[name]
            data = _doctor_data(engine, database, section)
            executable = True
            if engine is not None and name == "lcm.doctor.clean.apply":
                executable = bool(engine._config.doctor_clean_apply_enabled and data.get("candidates"))
            elif engine is not None and name == "lcm.doctor.clean-lifecycle.apply":
                fields = data["lifecycleCleanup"]["fields"]
                executable = bool(engine._config.doctor_clean_apply_enabled
                                  and int(fields.get("empty_rows", 0)) > 0)
            elif engine is not None and name == "lcm.doctor.repair.schema-stamp.apply":
                executable = data.get("status") == "dry-run"
            elif engine is not None and name == "lcm.doctor.source.apply":
                executable = int(data.get("would_update_messages", 0)) > 0
            elif engine is not None and name == "lcm.doctor.repair.apply":
                executable = bool(data.get("needs_repair"))
            if engine is None and not spec.read_only:
                executable = False
            return _base_plan(app, command, spec, str(database), data, executable=executable), {
                "ctx": ctx, "params": params, "engine": engine, "database": database}
        if name == "lcm.rollups.status":
            data = _vendor("lcm_tools")._temporal_rollups_status(engine) if engine is not None else {
                "enabled": False, "databaseExists": False, "databasePath": str(database)}
            return _base_plan(app, command, spec, str(database), data), {
                "ctx": ctx, "params": params, "engine": engine, "database": database}
        if name == "lcm.rollups.rebuild":
            if command.sessionId is None:
                raise HTTPException(400, "重建 rollup 需要选择会话。")
            if engine is None:
                raise HTTPException(409, "LCM 数据库不存在。")
            status = _vendor("lcm_tools")._temporal_rollups_status(engine)
            target_date = date.fromisoformat(params.date) if params.date else datetime.now().astimezone().date()
            targets = _vendor("lcm_command")._rollup_period_targets(params.period, target_date)
            data = {"status": status, "sessionId": command.sessionId, "period": params.period,
                    "date": target_date.isoformat(),
                    "targets": [{"kind": kind, "start": start.isoformat()} for kind, start in targets]}
            return _base_plan(app, command, spec, command.sessionId, data,
                              executable=bool(engine._config.temporal_rollups_enabled),
                              impact=f"Rebuilds {len(targets)} derived rollup period(s)."), {
                                  "ctx": ctx, "params": params, "engine": engine, "database": database}
        if name == "lcm.assertions.rebuild":
            if command.sessionId is None:
                raise HTTPException(400, "重建 assertions 需要选择会话。")
            if engine is None or engine._assertions is None:
                raise HTTPException(409, "LCM assertions 不可用。")
            result = _vendor("rebuild_assertions")(engine._assertions, apply=False, limit=params.limit)
            data = dataclasses.asdict(result)
            return _base_plan(app, command, spec, command.sessionId, data,
                              executable=bool(engine._config.assertions_enabled and result.selected_count),
                              impact=f"Processes at most {result.selected_count} exact source row(s)."), {
                                  "ctx": ctx, "params": params, "engine": engine, "database": database}
        if name in {"lcm.embed.warmup", "lcm.embed.backfill"}:
            if engine is None:
                raise HTTPException(409, "LCM 数据库不存在。")
            config = engine._config
            if name == "lcm.embed.warmup":
                data = {"databasePath": str(database), "embeddingsEnabled": bool(config.embeddings_enabled),
                        "provider": config.embedding_provider, "model": config.embedding_model,
                        "note": "May download a local model and writes the embedding profile."}
                executable = bool(config.embeddings_enabled and config.embedding_provider and config.embedding_model)
            else:
                raw = _backfill_command(params, apply=False)
                data = _text_data(_vendor("lcm_command").handle_lcm_command(raw, engine))
                executable = data["fields"].get("status") not in {"error", "refused", "denied"}
            return _base_plan(app, command, spec, str(database), data, executable=executable), {
                "ctx": ctx, "params": params, "engine": engine, "database": database}
        if name == "lcm.backup":
            if engine is None:
                raise HTTPException(409, "LCM 数据库不存在。")
            stat = database.stat()
            data = {"databasePath": str(database), "databaseExists": True,
                    "databaseSize": stat.st_size, "databaseMtimeNs": stat.st_mtime_ns,
                    "databaseInode": stat.st_ino, "schemaDigest": _schema_digest(engine),
                    "backupDirectory": str(engine.backup_dir()),
                    "note": "Creates one timestamped .sqlite3 file; existing backups are not replaced."}
            return _base_plan(app, command, spec, str(database), data), {
                "ctx": ctx, "params": params, "engine": engine, "database": database}
        if name == "lcm.rotate":
            if command.sessionId is None:
                raise HTTPException(400, "旋转 LCM 需要选择会话。")
            if engine is None:
                raise HTTPException(409, "LCM 数据库不存在。")
            data = _text_data(_vendor("lcm_command").handle_lcm_command("rotate", engine))
            return _base_plan(app, command, spec, command.sessionId, data,
                              executable=data["fields"].get("status") == "preview"), {
                                  "ctx": ctx, "params": params, "engine": engine, "database": database}
        raise HTTPException(404, "未知 LCM 操作。")
    except BaseException:
        _release(ctx)
        raise


def _backfill_command(params: EmbedBackfillParameters, *, apply: bool) -> str:
    parts = ["embed", "backfill"]
    if apply:
        parts.append("--apply")
    if params.retryUncertain and apply:
        parts.append("--retry-uncertain")
    if params.confirmRawText:
        parts.append("--confirm-raw-text")
    parts += ["--limit", str(params.limit), "--corpus", params.corpus]
    if params.policy:
        parts += ["--policy", params.policy]
    if params.dtype:
        parts += ["--dtype", params.dtype]
    return " ".join(parts)


def _execute_text(raw: str) -> dict:
    data = _text_data(raw)
    status = data["fields"].get("status")
    if status in {"error", "refused", "denied"}:
        detail = data["fields"].get("error") or data["fields"].get("reason") or status
        raise ValueError(f"LCM 操作未执行：{detail}")
    return data


def _token(app, command: LCMCommand, spec: OperationSpec, plan_digest: str) -> str:
    payload = "\0".join((app.state.server_instance_id, command.workspaceId, spec.name,
                         command.sessionId or "", command.digest(spec.name), plan_digest)).encode()
    return hmac.digest(app.state.lcm_secret, payload, "sha256").hex()


def _with_confirmation(app, command: LCMCommand, spec: OperationSpec, plan: dict) -> dict:
    plan["planDigest"] = _digest(plan)
    if not spec.read_only:
        plan["confirmation"] = _token(app, command, spec, plan["planDigest"])
    return plan


def _schema_digest(engine) -> str:
    rows = engine._store.connection.execute(
        "SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
    ).fetchall()
    return _digest([list(row) for row in rows])


def _settings_backup(target: Path) -> str | None:
    if not target.is_file():
        return None
    backup = target.with_name(f"{target.name}.backup-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}")
    shutil.copy2(target, backup)
    return str(backup)


def _execute(app, command: LCMCommand, spec: OperationSpec, plan: dict, runtime: dict) -> dict:
    name = spec.name
    params = runtime["params"]
    if name == "lcm.recall.configure":
        target = Path(plan["target"])
        backup = _settings_backup(target)
        config = settings.configure(params.enabled, provider=params.provider, model=params.model,
                                    expected_saved=plan["data"]["saved_before"])
        return {"target": str(target), "backupPath": backup,
                "effective": {key: getattr(config, key) for key in settings._FIELDS}}
    if name == "lcm.repair":
        said = []
        repair.apply_plan(runtime["repair"], say=said.append)
        match = _REPAIR_BACKUP_PATH.search("\n".join(said))
        return {"plan": plan["data"], "backupPath": match.group(1) if match else None,
                "messages": said}
    if name == "lcm.backup":
        result = _vendor("backup_database")(runtime["engine"])
        if not result.get("ok"):
            raise ValueError(str(result.get("error") or "LCM 备份未能完成。"))
        return json.loads(json.dumps(result, default=str))
    if name.startswith("lcm.doctor.") and name.endswith(".apply"):
        raw = {
            "lcm.doctor.clean.apply": "doctor clean apply",
            "lcm.doctor.clean-lifecycle.apply": "doctor clean lifecycle apply",
            "lcm.doctor.repair.apply": "doctor repair apply",
            "lcm.doctor.repair.schema-stamp.apply": "doctor repair schema-stamp apply",
            "lcm.doctor.source.apply": "doctor source apply",
        }[name]
        data = _execute_text(_vendor("lcm_command").handle_lcm_command(raw, runtime["engine"]))
        return data
    if name == "lcm.rollups.rebuild":
        raw = f"rollups rebuild {params.period}" + (f" {params.date}" if params.date else "")
        return _execute_text(_vendor("lcm_command").handle_lcm_command(raw, runtime["engine"]))
    if name == "lcm.assertions.rebuild":
        raw = f"assertions rebuild --apply --limit {params.limit}"
        return _execute_text(_vendor("lcm_command").handle_lcm_command(raw, runtime["engine"]))
    if name == "lcm.embed.warmup":
        return _execute_text(_vendor("lcm_command").handle_lcm_command("embed warmup", runtime["engine"]))
    if name == "lcm.embed.backfill":
        raw = _backfill_command(params, apply=True)
        return _execute_text(_vendor("lcm_command").handle_lcm_command(raw, runtime["engine"]))
    if name == "lcm.rotate":
        return _execute_text(_vendor("lcm_command").handle_lcm_command("rotate apply", runtime["engine"]))
    raise HTTPException(404, "未知 LCM 操作。")


def _receipt(app, command: LCMCommand, spec: OperationSpec, plan: dict, data: dict,
             status="completed") -> dict:
    fields = data.get("fields", {}) if isinstance(data, dict) else {}
    backup = (data.get("backupPath") or data.get("backup_path") or fields.get("backup_path")
              or fields.get("rotate_backup_path"))
    return {
        "requestId": command.requestId,
        "operation": spec.name,
        "workspaceId": command.workspaceId,
        "sessionId": command.sessionId,
        "status": status,
        "readOnly": False,
        "planDigest": plan["planDigest"],
        "target": plan["target"],
        "modelCalls": spec.model_calls,
        "calls": 0 if spec.model_calls == "none" else None,
        "backupPath": str(backup) if backup else None,
        "data": data,
    }


def _preview_request(app, command: LCMCommand):
    with _workspace_lock(app, command.workspaceId):
        return _preview_locked(app, command)


def _preview_locked(app, command: LCMCommand):
    spec = _spec(command.operation)
    try:
        plan, runtime = _preview(app, command, spec)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    try:
        return _with_confirmation(app, command, spec, plan)
    finally:
        _release(runtime["ctx"])


def _execute_request(app, command: LCMCommand):
    with _workspace_lock(app, command.workspaceId):
        return _execute_locked(app, command)


def _execute_locked(app, command: LCMCommand):
    spec = _spec(command.operation)
    if spec.read_only:
        raise HTTPException(400, "只读 LCM 操作请使用 preview。")
    # Revalidate the workspace grant before returning even an old receipt.
    workspaces.workspace_path(app.state.root, command.workspaceId)
    ledger = sessions._manager(app).ledger
    digest = command.digest(spec.name)
    existing = ledger.operation_receipt(command.requestId, digest)
    if existing is not None:
        return existing
    try:
        plan, runtime = _preview(app, command, spec)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    try:
        plan = _with_confirmation(app, command, spec, plan)
        if not plan["executable"]:
            raise HTTPException(409, "当前预览没有可执行的变更。")
        expected = plan["confirmation"]
        if not command.confirmation.isascii() or not hmac.compare_digest(expected, command.confirmation):
            raise HTTPException(409, "请先预览并确认当前 LCM 操作。")
        pending = ledger.begin_operation(command.requestId, digest)
        if pending is not None:
            return pending
        try:
            data = _execute(app, command, spec, plan, runtime)
        except (HTTPException, ValueError) as error:
            detail = error.detail if isinstance(error, HTTPException) else str(error)
            result = _receipt(app, command, spec, plan, {"error": detail}, "rejected")
            ledger.finish_operation(command.requestId, result)
            if isinstance(error, HTTPException):
                raise
            raise HTTPException(409, detail) from error
        except Exception:  # noqa: BLE001 - unknown outcome must be recorded, never replayed
            result = _receipt(app, command, spec, plan, {
                "error": "LCM 操作结果未能核实，请检查备份和当前状态；不会自动重放。"
            }, "unknown")
            ledger.finish_operation(command.requestId, result)
        else:
            result = _receipt(app, command, spec, plan, data)
            ledger.finish_operation(command.requestId, result)
        app.state.emit(command.workspaceId, "lcm", command.requestId)
        return result
    finally:
        _release(runtime["ctx"])


async def _available(request):
    workspace_id = request.query_params.get("workspaceId")
    workspaces.workspace_path(request.app.state.root, workspace_id)
    return JSONResponse({"operations": catalog(), "capabilities": request.app.state.capabilities})


async def _preview_route(request):
    command = LCMCommand.model_validate(await request.json())
    result = await asyncio.to_thread(_preview_request, request.app, command)
    return JSONResponse(result)


async def _execute_route(request):
    command = LCMCommand.model_validate(await request.json())
    result = await asyncio.to_thread(_execute_request, request.app, command)
    return JSONResponse(result)


async def _receipt_route(request):
    workspace_id = request.query_params.get("workspaceId")
    workspaces.workspace_path(request.app.state.root, workspace_id)
    result = sessions._manager(request.app).ledger.operation_receipt(request.path_params["requestId"])
    if result and result.get("workspaceId") not in (None, workspace_id):
        raise HTTPException(403, "该回执不属于当前项目。")
    return JSONResponse(result or {"requestId": request.path_params["requestId"], "status": "unknown"})


async def _settings_route(request):
    workspace_id = request.query_params.get("workspaceId")
    workspaces.workspace_path(request.app.state.root, workspace_id)
    command = LCMCommand(requestId="settings-read", workspaceId=workspace_id, operation="lcm.recall.get")
    result = await asyncio.to_thread(_preview_request, request.app, command)
    return JSONResponse(result["data"])


def _session_usage(app, session_id: str):
    manager = sessions._manager(app)
    row, path, _cwd = manager._lookup(session_id)
    history = worker.messages(path)
    last = next((item for item in reversed(history) if item.get("role") == "assistant"), {})
    return row, path, last


async def _usage_route(request):
    workspace_id = request.query_params.get("workspaceId")
    session_id = request.query_params.get("sessionId")
    if not session_id:
        raise HTTPException(400, "请选择会话。")
    workspaces.workspace_path(request.app.state.root, workspace_id)
    row, _path, last = await asyncio.to_thread(_session_usage, request.app, session_id)
    if row["workspaceId"] != workspace_id:
        raise HTTPException(403, "该会话不属于当前项目。")
    from misaka.cli.trace import report
    trace = await asyncio.to_thread(report, session_id)
    return JSONResponse({
        "sessionId": session_id,
        "workspaceId": workspace_id,
        "recording": trace["recording"],
        "usage": trace["usage"],
        "contextRequests": trace["context_requests"],
        "contextUsage": last.get("contextUsage"),
        "usageTrace": last.get("usageTrace"),
    })


async def _trace_route(request):
    workspace_id = request.query_params.get("workspaceId")
    session_id = request.query_params.get("sessionId")
    if not session_id:
        raise HTTPException(400, "请选择会话。")
    workspaces.workspace_path(request.app.state.root, workspace_id)
    row, _path, _last = await asyncio.to_thread(_session_usage, request.app, session_id)
    if row["workspaceId"] != workspace_id:
        raise HTTPException(403, "该会话不属于当前项目。")
    from misaka.cli.trace import report
    return JSONResponse(await asyncio.to_thread(report, session_id))


routes = [
    Route("/api/v1/lcm/operations", _available),
    Route("/api/v1/lcm/preview", _preview_route, methods=["POST"]),
    Route("/api/v1/lcm/execute", _execute_route, methods=["POST"]),
    Route("/api/v1/lcm/receipts/{requestId}", _receipt_route),
    Route("/api/v1/lcm/settings", _settings_route),
    Route("/api/v1/lcm/usage", _usage_route),
    Route("/api/v1/lcm/trace", _trace_route),
]
