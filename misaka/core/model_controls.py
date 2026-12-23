"""Advertise capabilities of the resolved model, never credentials or URL queries."""
from __future__ import annotations

import hashlib
import json
from urllib.parse import urlsplit

from misaka.ai.models import getSupportedThinkingLevels


def needs_qwen_template(model):
    """Research compatibility for the verified gateway alias without a configured adapter."""
    return (model.api == "openai-completions" and model.id == "Qwen"
            and (model.baseUrl or "").rstrip("/") == "https://hpc-api.westlake.edu.cn/v1"
            and not getattr(getattr(model, "compat", None), "thinkingFormat", None)
            and not model.thinkingLevelMap)


def capability(model):
    provider = model.provider
    url = model.baseUrl or ""
    parsed = urlsplit(url)
    base = ""
    if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username:
        base = f"{parsed.scheme}://{parsed.netloc}"
        if provider.startswith("desktop-") and not parsed.query and not parsed.fragment:
            base += parsed.path
    levels = getSupportedThinkingLevels(model)
    compat = getattr(model, "compat", None)
    thinking = getattr(compat, "thinkingFormat", None)
    supports = getattr(compat, "supportsReasoningEffort", None)
    if model.reasoning and model.api == "openai-completions":
        if not (model.thinkingLevelMap or {}).get("off") and thinking not in {
            "deepseek", "together", "qwen", "qwen-chat-template", "zai", "minimax",
        }:
            levels = [level for level in levels if level != "off"]
        if supports is False and not thinking:
            levels = []
    auto = "low" if provider == "step5-air" and model.id == "step-5" else "auto"
    if needs_qwen_template(model):
        auto = "off"
        if "off" not in levels:
            levels = ["off", *levels]
    values = {"contextWindow": int(model.contextWindow or 0), "maxOutput": int(model.maxTokens or 0),
              "levels": levels, "endpoint": base, "researchDefault": auto}
    values["isLocal"] = bool(provider.startswith("desktop-") and parsed.hostname in {"127.0.0.1", "::1"}
                             and model.api == "openai-completions" and base == url)
    if provider.startswith("desktop-chatgpt-"):
        values["supportsMaxOutputTokens"] = False
    binding = [provider, model.id, model.api, url, model.thinkingLevelMap, values, supports, thinking]
    values["fingerprint"] = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    return values
