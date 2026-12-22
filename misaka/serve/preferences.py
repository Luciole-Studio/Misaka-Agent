"""Desktop preferences. Reads are side-effect free, permissions fail closed."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException

from misaka.config import home
from misaka.core import setup_actions
from misaka.serve import generation
from misaka.serve.contracts import Identifier


class Values(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    mode: Literal["standard", "deep"] = "standard"
    limit: int | None = Field(default=None, ge=1, le=5000)
    localOnly: bool = False
    allowedLocalModel: str = Field(default="", max_length=650)
    recommendIndependent: bool = True
    model: str = Field(default="", max_length=650)
    roles: dict[str, str] = Field(default_factory=dict, max_length=100)
    generationSettings: generation.Settings = Field(default_factory=generation.Settings)
    stageModels: dict[Literal["cold", "review", "summary"], str] = Field(default_factory=dict)
    stageGeneration: dict[Literal["select", "cold", "evidence", "counter", "draft", "review", "final", "summary"], generation.Settings] = Field(default_factory=dict)
    rolesGeneration: dict[str, generation.Settings] = Field(default_factory=dict, max_length=100)
    readingSize: Literal["compact", "regular", "large"] = "regular"
    readingFont: Literal["serif", "sans"] = "serif"
    textWidth: Literal["compact", "regular", "wide"] = "regular"
    terms: str = Field(default="", max_length=4000)
    openLast: bool = True
    notify: bool = True
    warnRemaining: int = Field(default=1, ge=0, le=5000)
    sendKey: Literal["enter", "modified"] = "enter"


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    scope: Literal["app", "project"]
    workspaceId: Identifier | None = None
    revision: int = Field(ge=0)
    values: Values


def _path():
    path = home.path("desktop") / "preferences.db"
    if path.resolve() != path.absolute() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise PermissionError("设置目录无效。")
    return path


def read(wid: str | None):
    rows = {"app": {"revision": 0, "values": {}}, "project": {"revision": 0, "values": {}}}
    path = _path()
    if not path.exists():
        return rows
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            for key, version, raw in db.execute(
                "SELECT id,version,config FROM preferences WHERE id IN ('app', ?)", ("p:" + (wid or ""),)
            ):
                fields = Values.model_validate_json(raw).model_dump(exclude_unset=True)
                rows["app" if key == "app" else "project"] = {"revision": version, "values": fields}
    except (sqlite3.Error, ValueError, ValidationError):
        raise HTTPException(409, "无法核实本机偏好设置。请检查配置备份后重试。") from None
    return rows


def merge(rows) -> Values:
    app, local = rows["app"]["values"], rows["project"]["values"]
    prefs = Values.model_validate({**app, **local})
    prefs.localOnly = bool(app.get("localOnly") or local.get("localOnly"))
    app_only = app.get("allowedLocalModel", "")
    if app_only and local.get("allowedLocalModel") not in (None, "", app_only):
        prefs.localOnly = True
    prefs.allowedLocalModel = app_only or local.get("allowedLocalModel", "")
    limits = [row["limit"] for row in (app, local) if row.get("limit") is not None]
    prefs.limit = min(limits, default=None)
    prefs.roles = {**app.get("roles", {}), **local.get("roles", {})}
    combined = {**app.get("generationSettings", {}), **local.get("generationSettings", {})}
    prefs.generationSettings = generation.Settings.model_validate(combined)
    prefs.stageModels = {**app.get("stageModels", {}), **local.get("stageModels", {})}
    prefs.stageGeneration = {
        key: generation.Settings.model_validate({
            **app.get("stageGeneration", {}).get(key, {}), **local.get("stageGeneration", {}).get(key, {})})
        for key in app.get("stageGeneration", {}).keys() | local.get("stageGeneration", {}).keys()
    }
    prefs.rolesGeneration = {
        role: generation.Settings.model_validate({
            **app.get("rolesGeneration", {}).get(role, {}), **local.get("rolesGeneration", {}).get(role, {})})
        for role in app.get("rolesGeneration", {}).keys() | local.get("rolesGeneration", {}).keys()
    }
    return prefs


def effective(wid: str | None) -> Values:
    return merge(read(wid))


def no_external(wid, source_ids=(), *, root=None):
    """One desktop decision for third-party services and research tools."""
    prefs = effective(wid)
    if prefs.localOnly or prefs.allowedLocalModel:
        return True
    if source_ids:
        from misaka.serve import desk_store
        with desk_store.transaction(root or home.path("desktop"), wid) as (_, state):
            return bool(set(source_ids).intersection(state.get("localOnly", ())))
    return False


def project_setup(status, prefs: Values):
    if prefs.model:
        status.provider, status.model = prefs.model.split("/", 1)
        target = next((p for p in status.providers if p.id == status.provider and status.model in p.models), None)
        status.configured = status.hasCredential = bool(target and target.hasCredential)
    from misaka.config import profiles
    pinned = profiles.pinned_model(home.path("roles_root") / "last_order")
    status.coordinatorModel = prefs.roles.get("last_order") or pinned or prefs.model or status.coordinatorModel
    for sid in status.sisters:
        pinned = profiles.pinned_model(home.path("profiles_root") / sid)
        status.sisterModels[sid] = prefs.roles.get(sid) or pinned or prefs.model or status.sisterModels.get(sid, "")
    return status


@contextmanager
def research_scope(wid: str | None):
    local = setup_actions.setup_transform
    token = local.set(lambda status: project_setup(status, effective(wid)))
    try:
        yield
    finally:
        local.reset(token)


def enforce_research(wid: str, run: dict):
    if run.get("practice"):
        return
    prefs = effective(wid)
    if prefs.localOnly:
        raise HTTPException(409, "本项目限制为仅本机阅读。可检索或批注，请在设置中核对材料与隐私。")
    if prefs.allowedLocalModel:
        if not run.get("model") or "generationSettings" not in run:
            raise HTTPException(409, "旧研究流程无法限定本机模型，请使用共读与研究。")
        targets = {run["model"], *run.get("memberModels", {}).values(), *run.get("stageModels", {}).values()}
        if targets != {prefs.allowedLocalModel}:
            raise HTTPException(409, "本项目只允许指定的本机模型处理，请核对所有接收人。")
    if prefs.limit is not None and (not run.get("limit") or run["limit"] > prefs.limit):
        raise HTTPException(409, f"本次调用超过生效的 {prefs.limit} 次上限，请重新拟定计划。")


def configured_pair(wid: str | None, fallback: tuple[str, str]):
    prefs = effective(wid)
    if prefs.localOnly:
        return "", ""
    if prefs.allowedLocalModel and (prefs.model or "/".join(fallback)) != prefs.allowedLocalModel:
        return "", ""
    if not prefs.model:
        return fallback
    provider, model = prefs.model.split("/", 1)
    return provider, model


async def save(change: Change):
    status = await setup_actions.inspect_setup()
    values = change.values.model_dump(exclude_unset=True)
    if change.scope == "project" and not change.workspaceId:
        raise HTTPException(400, "请先选择一个项目。")
    if change.scope == "app" and "model" in values:
        raise HTTPException(400, "请在模型与服务中切换全局默认模型。")
    previous = read(change.workspaceId)[change.scope]["values"]
    roles = {sid: model for sid, model in change.values.roles.items()
             if model != previous.get("roles", {}).get(sid)}
    changed_roles = {key for key, value in values.get("rolesGeneration", {}).items()
                     if value != previous.get("rolesGeneration", {}).get(key)}
    if (set(roles) | changed_roles) - {"last_order", *status.sisters}:
        raise HTTPException(400, "协作者已发生变化，请重新选择成员。")
    allowed = {f"{p.id}/{m}" for p in status.providers if p.hasCredential for m in p.models}
    local_ref = change.values.allowedLocalModel
    if local_ref and local_ref != previous.get("allowedLocalModel"):
        if local_ref not in allowed or not status.modelCapabilities.get(local_ref, {}).get("isLocal"):
            raise HTTPException(400, "请从已接入的本机回环服务中选择模型。")
        if change.scope == "project" and effective(None).allowedLocalModel not in ("", local_ref):
            raise HTTPException(409, "应用已限定本机模型，项目不能改选其他服务。")
    changed_model = change.values.model if change.values.model != previous.get("model") else ""
    changed_stage = {key for key in ("select", "cold", "evidence", "counter", "draft", "review", "final", "summary")
                     if any(values.get(field, {}).get(key) != previous.get(field, {}).get(key)
                            for field in ("stageModels", "stageGeneration"))}
    for model in (changed_model, *roles.values(), *(change.values.stageModels.get(k) for k in changed_stage)):
        if model and model not in allowed:
            raise HTTPException(400, "请从已连接的模型中选择。")
    if changed_roles or changed_stage or values.get("generationSettings") != previous.get("generationSettings"):
        rows = read(change.workspaceId if change.scope == "project" else None)
        rows[change.scope]["values"] = values
        prefs = merge(rows)
        resolved = project_setup(status, prefs)
        refs = {"last_order": resolved.coordinatorModel, **resolved.sisterModels,
                "chat": f"{resolved.provider}/{resolved.model}"}
        for stage in changed_stage:
            ref = prefs.stageModels.get(stage) or refs["chat"]
            if prefs.allowedLocalModel and ref != prefs.allowedLocalModel:
                raise HTTPException(409, "请选择本项目允许的指定本机模型。")
            if ref in status.modelCapabilities:
                generation.resolve(status.modelCapabilities[ref], generation.fields(prefs.stageGeneration.get(stage)),
                                   research=stage != "summary")
        for role in changed_roles | {"chat"}:
            if refs[role] in status.modelCapabilities:
                generation.resolve(status.modelCapabilities[refs[role]], generation.options(prefs, role, None, {}),
                                   research=role != "chat")
    key = "p:" + change.workspaceId if change.scope == "project" else "app"
    path = _path()
    home.private_dir(path.parent)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS preferences (id TEXT PRIMARY KEY, version INT, config TEXT)")
        db.execute("BEGIN IMMEDIATE")
        record = db.execute("SELECT version FROM preferences WHERE id = ?", (key,)).fetchone()
        if change.revision != (record[0] if record else 0):
            raise HTTPException(409, "其他窗口已修改设置，请重新检查后再保存。")
        db.execute("INSERT OR REPLACE INTO preferences VALUES (?, ?, ?)",
                   (key, change.revision + 1, json.dumps(values, ensure_ascii=False)))


def snapshot(status, wid):
    rows = read(wid)
    prefs = merge(rows)
    original = f"{status.provider}/{status.model}"
    result = project_setup(status, prefs).model_dump(mode="json")
    visible = prefs.model_dump(mode="json")
    # An omitted field inherits the prior scope. An explicit null selects automatic limits.
    visible["generationSettings"] = generation.fields(prefs.generationSettings)
    visible["rolesGeneration"] = {key: generation.fields(value) for key, value in prefs.rolesGeneration.items()}
    visible["stageGeneration"] = {key: generation.fields(value) for key, value in prefs.stageGeneration.items()}
    return {**result, "defaults": original, "preferences": visible,
            "preferenceScopes": rows, "supportsMigration": True}
