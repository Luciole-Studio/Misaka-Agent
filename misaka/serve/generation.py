"""Resolve user choices per recipient and check a fully assembled, provider-specific request."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from misaka.core import generation

# Legacy service and client imports share the same core implementations.
TooLarge = generation.TooLarge
breakdown = generation.breakdown
measure = generation.measure
usage_info = generation.usage_info
payload_tokens = generation.payload_tokens


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    contextWindow: int | None = Field(default=None, ge=1024, le=100_000_000)
    maxOutput: int | None = Field(default=None, ge=1, le=10_000_000)
    reasoning: Literal["auto", "off", "minimal", "low", "medium", "high", "xhigh", "max"] = "auto"


def fields(option):
    return option.model_dump(exclude_unset=True) if isinstance(option, Settings) else option or {}


def stage_for(run, actor):
    for step in run["stages"]:
        if step["by"] == actor and step["kind"] in ("cold", "review"):
            return step["kind"]
    return None


def options(prefs, role, once, roles, stage=None):
    return {**fields(prefs.generationSettings), **fields(prefs.rolesGeneration.get(role)),
            **fields(prefs.stageGeneration.get(stage)), **fields(once), **fields(roles.get(role))}


def resolve(caps, spec, *, research):
    try:
        return generation.resolve(caps, spec, research=research)
    except generation.InvalidSettings as error:
        raise HTTPException(409, str(error)) from None


def plan_options(run, prefs, capabilities):
    actors = {"总管": run["model"], **run["memberModels"]}
    roles = run.get("rolesGeneration", {})
    if set(roles) - {"last_order", *run["members"]}:
        raise HTTPException(409, "请重新选择研究成员与推理设置。")
    result = {}
    for who, model in actors.items():
        key = "last_order" if who == "总管" else who
        spec = options(prefs, key, run.get("generationSettings"), roles, stage_for(run, who))
        if model not in capabilities:
            raise HTTPException(409, f"无法确定 {who} 的模型能力，请核对模型设置。")
        if prefs.allowedLocalModel and (model != prefs.allowedLocalModel or not capabilities[model].get("isLocal")):
            raise HTTPException(409, f"{who} · 仅允许指定的本机回环模型，请重新核对。")
        try:
            result[who] = resolve(capabilities[model], spec, research=True)
        except HTTPException as e:
            raise HTTPException(e.status_code, f"{who} · {e.detail}") from None
    return result


def phase_options(run, prefs, capabilities, defaults):
    """Freeze distinct per-stage overrides without altering legacy recipient settings."""
    result = {}
    for step in run["stages"]:
        kind, actor = step["kind"], step["by"]
        if kind not in prefs.stageGeneration and stage_for(run, actor) not in prefs.stageGeneration:
            continue
        role = "last_order" if actor == "总管" else actor
        model = run["memberModels"].get(actor, run["model"])
        spec = options(prefs, role, run.get("generationSettings"), run.get("rolesGeneration", {}), kind)
        config = resolve(capabilities[model], spec, research=True)
        if config != defaults[actor]:
            result.setdefault(actor, {})[kind] = config
    return result


def config_for(run, stage):
    return run.get("generationByStage", {}).get(stage["by"], {}).get(
        stage["kind"], run.get("generationResolved", {}).get(stage["by"]))


def summary_target(prefs, caps, main, fingerprint=None):
    """Summaries may have narrower limits and their own explicitly approved recipient."""
    ref = prefs.stageModels.get("summary") or main
    target = caps.get(ref)
    if not target or (ref != main and not fingerprint) or fingerprint not in (None, target["fingerprint"]):
        raise HTTPException(409, "摘要接收者或模型能力已变化，请重新核对。")
    if prefs.localOnly or (prefs.allowedLocalModel and
                           (ref != prefs.allowedLocalModel or not target.get("isLocal"))):
        raise HTTPException(409, "摘要模型超出项目授权，请指定获准的本机模型。")
    return ref, resolve(target, fields(prefs.stageGeneration.get("summary")), research=False)
