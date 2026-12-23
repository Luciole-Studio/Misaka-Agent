"""Manage the local user's native MoA presets without invoking an advisor.

The explicit role preview is the only bridge into project settings. It yields
physical model references and leaves application, budgets and consent to the
ordinary research plan.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.core import setup_actions
from misaka.core.moa import provider
from misaka.core.settings_manager import SettingsManager
from misaka.serve import preferences, workspaces
from misaka.serve.contracts import Identifier


class _Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)


class Advisor(_Input):
    model: str = Field(min_length=3, max_length=650)
    enabled: bool = True
    original: int | None = Field(default=None, ge=0)


class Change(_Input):
    action: Literal["create", "edit", "default", "prepare"]
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^/\\\x00-\x1f:]+$")
    aggregator: str | None = Field(default=None, min_length=3, max_length=650)
    advisors: list[Advisor] | None = Field(default=None, min_length=1, max_length=99)
    workspaceId: Identifier | None = None
    members: list[Identifier] | None = Field(default=None, max_length=99)


def _revision(raw):
    return hashlib.sha256(
        json.dumps(raw, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _ref(slot):
    return slot["provider"] + "/" + slot["model"]


def _view(raw):
    normalized = provider.normalize_moa_config(raw)
    presets = [
        {
            "name": name,
            "enabled": p["enabled"],
            "aggregator": _ref(p["aggregator"]),
            "advisors": [
                {"model": _ref(slot), "enabled": slot["enabled"], "original": i}
                for i, slot in enumerate(p["reference_models"])
            ],
        }
        for name, p in normalized["presets"].items()
    ]
    return {
        "default": normalized["default_preset"],
        "presets": presets,
        "revision": _revision(raw),
    }


def _read():
    manager = SettingsManager.forRole(None)
    if manager.drainErrors():
        raise HTTPException(409, "无法读取当前设置，未更改任何模型组合。")
    if not isinstance(manager.getGlobalSettings().get("moa", {}), dict):
        raise HTTPException(409, "原有模型组合格式需要先核对。")
    return manager, manager.getScopedSection("global", "moa")


def _models(status, require_key=False):
    return {
        row.id + "/" + model
        for row in status.providers
        if row.id.lower() != "moa" and (not require_key or row.hasCredential)
        for model in row.models
    }


def _physical(ref, available, original=None):
    if ref not in available and not (original and _ref(original) == ref):
        raise HTTPException(409, "模型不在本机目录中或未连接，请重新选择。")
    pid, _, model = ref.partition("/")
    if pid.lower() == "moa" or not pid or not model:
        raise HTTPException(400, "不能嵌套 MoA 组合。")
    return {**(original or {}), "provider": pid, "model": model}


def _draft(data, preset, status):
    if not data.workspaceId or data.members is None or not preset["enabled"]:
        raise HTTPException(409, "请先选择项目和可用的模型组合。")
    advisors = [slot for slot in preset["reference_models"] if slot["enabled"]]
    if (
        len(data.members) != len(advisors)
        or len(set(data.members)) != len(data.members)
        or not set(data.members) <= set(status.sisters)
        or "last_order" in data.members
    ):
        raise HTTPException(409, "为每个启用的顾问选择一名不同的协作者。")
    prefs = preferences.effective(data.workspaceId)
    roles = {
        "last_order": _ref(preset["aggregator"]),
        **dict(zip(data.members, map(_ref, advisors), strict=True)),
    }
    if (
        prefs.localOnly
        or prefs.allowedLocalModel
        and set(roles.values()) != {prefs.allowedLocalModel}
    ):
        raise HTTPException(409, "组合与项目的本机限制不符。")
    if not set(roles.values()) <= _models(status, require_key=True):
        raise HTTPException(409, "请先连接组合中的全部模型。")
    return {"roles": roles, "calls": 0}


def _update(data, status):
    manager, raw = _read()
    if _revision(raw) != data.revision:
        raise HTTPException(409, "组合已在另一窗口修改，请重新读取。")
    cfg = provider.normalize_moa_config(raw)
    previous = cfg["presets"].get(data.name)
    if (data.action == "create") == bool(previous):
        raise HTTPException(409, "组合名称已被使用或记录不存在。")
    if data.action == "prepare":
        return _draft(data, previous, status)
    entries = raw.get("presets", {})
    if not isinstance(entries, dict) or any(
        not key or key != key.strip() for key in entries
    ):
        raise HTTPException(409, "无法无损编辑原有组合，请先核对设置文件。")
    if data.action == "default":
        if not previous["enabled"]:
            raise HTTPException(409, "此组合已停用。")
        changed = None
    else:
        if data.advisors is None or not data.aggregator:
            raise HTTPException(400, "需要一名汇总者和至少一名顾问。")
        existing = raw.get("presets", {}).get(data.name, {})
        if (
            not isinstance(existing, dict)
            or not isinstance(existing.get("aggregator", {}), dict)
            or (
                "aggregator" in existing
                and not provider._clean_slot(existing["aggregator"])
            )
        ):
            raise HTTPException(409, "原组合格式不兼容。请另建组合。")
        refs = existing.get(
            "reference_models", previous["reference_models"] if previous else []
        )
        if isinstance(refs, str):
            try:
                refs = json.loads(refs)
            except ValueError:
                raise HTTPException(409, "旧顾问列表格式不兼容，请另建组合。") from None
        if isinstance(refs, dict):
            refs = [refs]
        if not isinstance(refs, list) or not all(
            isinstance(s, dict) and provider._clean_slot(s) for s in refs
        ):
            raise HTTPException(409, "旧顾问列表格式不兼容，请另建组合。")
        available = _models(status)
        aggregate = _physical(data.aggregator, available, existing.get("aggregator"))
        slots = []
        indices = set()
        for item in data.advisors:
            old = None
            if item.original is not None:
                if item.original in indices or item.original >= len(refs):
                    raise HTTPException(409, "顾问列表已变化，请重新读取。")
                indices.add(item.original)
                old = refs[item.original]
            slots.append(
                {**_physical(item.model, available, old), "enabled": item.enabled}
            )
        changed = {**existing, "aggregator": aggregate, "reference_models": slots}

    def write(section):
        if _revision(section) != data.revision:
            raise HTTPException(409, "组合已在另一窗口修改，请重新读取。")
        presets = section.setdefault("presets", {})
        if not presets:
            presets[provider.DEFAULT_MOA_PRESET_NAME] = {}
        if changed is not None:
            presets[data.name] = changed
        else:
            section["default_preset"] = data.name

    return _view(manager.updateSection("moa", write))


async def manage(request):
    if not request.state.is_desktop:
        raise HTTPException(403, "请在桌面端管理本机账户的模型组合。")
    if request.method == "GET":
        _, raw = await asyncio.to_thread(_read)
        return JSONResponse(await asyncio.to_thread(_view, raw))
    cmd = Change.model_validate(await request.json())
    if cmd.action == "prepare":
        workspaces.workspace_path(request.app.state.root, cmd.workspaceId)
    status = await setup_actions.inspect_setup() if cmd.action != "default" else None
    result = await asyncio.to_thread(_update, cmd, status)
    return JSONResponse(result)


routes = [Route("/api/v1/setup/model-presets", manage, methods=["GET", "POST"])]
