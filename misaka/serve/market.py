"""Project-scoped Skills Hub with separately reviewed text and tool releases."""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import (
    market_discovery as discovery,
)
from . import market_methods as methods
from . import (
    market_reviews as reviews,
)
from . import (
    market_sources,
    workspaces,
)

BASE = "/api/v1/workspaces/{id}/market"
# Generated from the fixed identifiers and UTF-8 SKILL.md bodies in this release.
PIN = "ae29a1bebdcfbbadcac018e4d097337942fae96e6e2e81436b5558282687dfaf"


def _verified():
    if methods.release_digest() != PIN:
        raise HTTPException(409, "内置方法内容与版本不一致，请修复配套安装。")


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str
    version: str
    role: str = Field(min_length=1, max_length=160)
    title: str | None = None
    digest: str | None = None


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    action: str
    id: str
    version: str | None = None
    role: str = Field(default="", max_length=160)
    digest: str | None = None
    reviewed: bool = False


def _state(db, wid):
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_methods'"
    ).fetchone():
        row = db.execute(
            "SELECT state FROM desk_methods WHERE workspace=?", (wid,)
        ).fetchone()
        if row:
            return json.loads(row[0])
    return {"revision": 0, "installed": {}, "history": []}


def _change(db, wid, state, cmd):
    if cmd.revision != state["revision"]:
        raise HTTPException(409, "此项目的方法已变更，请刷新列表后重试。")
    installed, key = state["installed"], cmd.id
    current = installed.get(key)
    before = current["version"] if current else None
    external = reviews.external(key)
    pending = external and cmd.action in ("install", "update", "rollback")
    if (
        external
        and cmd.action == "rollback"
        and (not current or current.get("previous") != cmd.version)
    ):
        raise HTTPException(409, "可回退的版本已变化，请重新查看。")
    if pending:
        proposed = reviews.lookup(db, wid, key, cmd.version, review=True)
        if not cmd.reviewed or cmd.digest != proposed["digest"]:
            raise HTTPException(409, "请核对当前预览中的内容和所需权限，再确认安装。")
    latest = cmd.version if external else methods.LATEST
    if cmd.action == "install" and not current:
        version = cmd.version or latest
        current = installed[key] = {
            "enabled": not external,
            "role": cmd.role,
            "grant": secrets.token_hex(16),
        }
    elif not current:
        raise HTTPException(409, "此项目尚未安装该方法。")
    elif cmd.action == "update" and before != latest:
        version = latest
        current["previous"] = before
    elif cmd.action == "rollback" and current.get("previous"):
        version = current.pop("previous")
    elif cmd.action in ("disable", "enable", "restrict", "remove"):
        version = before
        # Disabling and restoring an installation must not revive a stale authorization.
        current["grant"] = secrets.token_hex(16)
        if cmd.action == "remove":
            del installed[key]
        elif cmd.action == "restrict":
            current["role"] = cmd.role
        else:
            current["enabled"] = cmd.action == "enable"
    else:
        raise HTTPException(409, "此版本不支持该操作，请核对已安装版本。")
    if external:
        _, _, digest = reviews.package(db, wid, key, version, review=pending)
        if pending:
            db.execute(
                "UPDATE desk_skill_reviews SET installed=1 WHERE workspace=? AND id=? AND version=?",
                (wid, key, version),
            )
    else:
        _, _, digest = methods.package(key, version)
    current.update(version=version, digest=digest)
    state["revision"] += 1
    state["history"].insert(
        0,
        {
            "id": key,
            "version": version,
            "previous": before,
            "action": cmd.action,
            "role": current["role"],
            "digest": digest,
            "at": datetime.now(UTC).isoformat(),
        },
    )
    state["history"] = state["history"][:100]


def _snapshot(root, wid, cmd):
    workspaces.workspace_path(root, wid)
    _verified()
    with workspaces.catalog(root) as db:
        if cmd:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS desk_methods(workspace TEXT PRIMARY KEY, state TEXT)"
            )
        state = _state(db, wid)
        if cmd:
            _change(db, wid, state, cmd)
            db.execute(
                "INSERT OR REPLACE INTO desk_methods VALUES(?,?)",
                (wid, json.dumps(state)),
            )
        more = reviews.catalog(db, wid, state["installed"])
    for item in state["installed"].values():
        item.pop("grant")
    return {
        **state,
        "catalog": [*methods.catalog(), *more],
        "github": discovery.local(root, wid, browse=True),
    }


async def dispatch(request):
    cmd = (
        Change.model_validate(await request.json())
        if request.method == "POST"
        else None
    )
    data = await asyncio.to_thread(
        _snapshot, request.app.state.root, request.path_params["id"], cmd
    )
    return JSONResponse(data)


def _resolve(root, wid, method, question=""):
    _verified()
    # Desk owns the active write transaction. This connection must never ask for a write lock.
    with closing(sqlite3.connect(root / "workspaces.db")) as db:
        db.execute("PRAGMA query_only=ON")
        record = _state(db, wid)["installed"].get(method.id)
        if reviews.external(method.id):
            item, text, digest = reviews.package(
                db, wid, method.id, method.version, question=question
            )
            current = (
                reviews.package(db, wid, method.id, record["version"])[2]
                if record
                else None
            )
        else:
            item, text, digest = methods.package(method.id, method.version)
            current = (
                methods.package(method.id, record["version"])[2] if record else None
            )
    if (
        not record
        or not record["enabled"]
        or (record["role"] and record["role"] != method.role)
        or (method.digest and method.digest != digest)
        or (method.title and method.title != item.title)
        or record["digest"] != current
    ):
        raise HTTPException(
            409, "研究方法已停用、变更或不适用于该成员。请重新核对计划。"
        )
    return item, text, digest, record


def _is_global_skill(method_id: str) -> bool:
    return method_id not in methods.METHODS and not reviews.external(method_id)


def chat_instructions(root, wid, choices, question):
    """Resolve enabled built-in methods and installed global skills picked for this turn."""
    from . import store as store_api

    steps, used = [], set()
    global_raw = []
    for raw in choices:
        choice = Choice.model_validate(raw)
        if choice.role != "总管" or choice.id in used or len(used) >= 4:
            raise HTTPException(409, "请核对方法、版本和适用成员。")
        if not choice.digest or not choice.digest.strip():
            raise HTTPException(409, "请核对方法、版本和适用成员。")
        if _is_global_skill(choice.id):
            global_raw.append(raw if isinstance(raw, dict) else choice.model_dump())
            used.add(choice.id)
            continue
        item, text, _, record = _resolve(root, wid, choice, question)
        if record["version"] != choice.version or getattr(item, "requires", ()):
            raise HTTPException(409, "版本变化或需要工具，请在研究计划中核对。")
        steps.append(f"{len(steps)+1}. {item.title} ({choice.version})\n{text}")
        used.add(choice.id)
    if global_raw:
        global_text, _warnings = store_api.resolve_workspace_skill_instructions(
            root, wid, global_raw, question
        )
        if global_text:
            steps.append(global_text)
    return "\n\n".join(steps)


def attach(root, wid, run, selection):
    if selection is None:
        return
    try:
        method = Choice.model_validate(selection)
    except ValidationError:
        raise HTTPException(400, "研究方法选项无效。") from None
    if run["practice"] or not any(
        stage["by"] == method.role and stage["kind"] not in ("select", "cold")
        for stage in run["stages"]
    ):
        raise HTTPException(
            409, "演示和独立初读不加载研究方法，请选择参与正式研究的成员。"
        )
    if _is_global_skill(method.id):
        if not method.digest or not method.digest.strip():
            raise HTTPException(409, "请核对方法、版本和适用成员。")
        from . import store as store_api

        title, _, digest, grant = store_api.resolve_desk_global_skill(
            root, wid, method.id, method.role, method.digest
        )
        run["method"] = {**method.model_dump(), "title": title, "digest": digest}
        run["_methodGrant"] = grant
        return
    item, _, digest, record = _resolve(root, wid, method)
    if record["version"] != method.version:
        raise HTTPException(409, "研究方法已更新，请重新选择版本。")
    if isinstance(item, reviews.External) and item.requires:
        from . import desk_bindings

        bindings = desk_bindings.available(root, wid, method.id, digest, item.requires)
        if not bindings:
            raise HTTPException(409, "请先在插件市场绑定此版本所需的工具。")
        run["toolBindings"] = bindings
    run["method"] = {**method.model_dump(), "title": item.title, "digest": digest}
    run["_methodGrant"] = record["grant"]


def validate(root, wid, run):
    if run.get("method"):
        choice = Choice.model_validate(run["method"])
        if _is_global_skill(choice.id):
            from . import store as store_api

            _, text, _, grant = store_api.resolve_desk_global_skill(
                root, wid, choice.id, choice.role, choice.digest
            )
            if grant != run.get("_methodGrant"):
                raise HTTPException(
                    409, "方法授权已变化，原研究不能沿用。请核对后建立新计划。"
                )
            return text
        item, text, _, record = _resolve(root, wid, choice, run.get("question", ""))
        if record["grant"] != run.get("_methodGrant"):
            raise HTTPException(
                409, "方法授权已变化，原研究不能沿用。请核对后建立新计划。"
            )
        if isinstance(item, reviews.External) and item.requires:
            from . import desk_bindings

            if not run.get("toolBindings"):
                raise HTTPException(409, "研究工具尚未获得授权。")
            desk_bindings.assert_current(root, wid, run)
        return text
    return None


def apply_method(root, wid, run, stage, prompt):
    method = run.get("method")
    if (
        not method
        or stage["kind"] in ("select", "cold")
        or stage["by"] != method["role"]
    ):
        return prompt, None
    text = validate(root, wid, run)
    if run.get("toolBindings"):
        from .desk_bindings import instructions

        text += instructions(run, stage)
    return f"研究方法（{method['version']}）\n{text}\n\n{prompt}", method


routes = [
    Route(BASE, dispatch, methods=["GET", "POST"]),
    Route(BASE + "/install", dispatch, methods=["POST"]),
    *discovery.routes(BASE),
    *market_sources.routes,
]
