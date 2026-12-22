"""Shared core generation settings, payload preparation, usage, and receipt helpers."""
from __future__ import annotations

import inspect
import json
from dataclasses import dataclass, field

from misaka.core.model_controls import capability, needs_qwen_template
from misaka.utils.values import read_field

_SHORT_ANSWER = 2800
_REASONING_ANSWER = 8192


def payload_tokens(payload):
    """Use the installed capacity model, falling back to a conservative UTF-8 byte bound."""
    from misaka import extensions

    archive = extensions.desktop_api("context_archive")
    if archive is not None:
        return archive.payload_tokens(payload)
    if not isinstance(payload, dict):
        return 0
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode())


class InvalidSettings(ValueError):
    """Requested generation settings or resolved capabilities are invalid."""


class TooLarge(ValueError):
    """No request has been sent when raised in the pre-transport callback."""


@dataclass(frozen=True)
class Receipt:
    stop_reason: str
    text: str = field(repr=False)
    usage: dict
    usage_status: str
    reasoning_only: bool
    kind: str

    @property
    def reconciled(self):
        return self.usage_status == "reported"

    @property
    def confirmed_call(self):
        # A successful transport can omit token details. Conflicting counts require reconciliation.
        return self.reconciled or (self.usage_status != "conflicting" and
                                   self.kind in {"complete", "truncated", "tool", "empty", "reasoning_only"})


def resolve(caps, spec, *, research):
    if caps.get("supportsMaxOutputTokens") is False and spec.get("maxOutput") is not None:
        raise InvalidSettings("ChatGPT 订阅不支持严格输出上限。请明确清空该上限，或选择支持的服务。")
    window = spec.get("contextWindow")
    if window is None:
        window = caps["contextWindow"]
    if type(window) is not int or window <= 0 or window > caps["contextWindow"]:
        raise InvalidSettings("上下文窗口超过当前模型声明的上限，请切回自动或缩小窗口。")
    requested = spec.get("reasoning", "auto")
    level = caps["researchDefault"] if research and requested == "auto" else requested
    if level != "auto" and level not in caps["levels"]:
        raise InvalidSettings("模型不支持选定的推理强度。请重新选择，或设为自动。")
    short = research and caps["researchDefault"] in ("auto", "off")
    default = min(caps["maxOutput"], _SHORT_ANSWER if short else _REASONING_ANSWER)
    out = spec.get("maxOutput")
    if out is None:
        out = min(default, max(1, window // 2))
    if type(out) is not int or not 0 < out <= caps["maxOutput"] or out >= window:
        raise InvalidSettings("最大输出超过当前模型上限或占满上下文窗口，请调整。")
    return {"contextWindow": window, "reasoning": level, "maxOutput": out, "requested": requested,
            "endpoint": caps["endpoint"], "fingerprint": caps["fingerprint"]}


def single_turn(model, ref, config):
    """Resolve a single tool-free turn without inheriting a chat or its retry policy."""
    step5 = ref == "step5-air/step-5"
    if not config and read_field(model, "contextWindow"):
        caps = capability(model)
        spec = {}
        if step5:
            spec["maxOutput"] = caps["maxOutput"]
        config = resolve(caps, spec, research=True)
    if config:
        limit = config["maxOutput"]
        requested = config["reasoning"]
        level = None if requested in ("off", "auto") else requested
    else:
        # Older providers without a model descriptor retain the historical one-turn limits.
        limit, level = (model.maxTokens, "low") if step5 else (_SHORT_ANSWER, None)
    return config, {"maxTokens": limit, "reasoning": level, "temperature": None if level or step5 else 0.1,
                    "maxRetries": 0}


def _reasoning(payload):
    for container in (payload, payload.get("chat_template_kwargs")):
        if isinstance(container, dict) and isinstance(container.get("enable_thinking"), bool):
            return "enabled" if container["enable_thinking"] else "disabled"
    value = payload.get("reasoning_effort") or payload.get("reasoning") or payload.get("thinking")
    if isinstance(value, dict):
        value = value.get("effort") or value.get("type")
    if isinstance(value, str) and value in {"enabled", "disabled", "none", "off", "minimal", "low",
                                           "medium", "high", "xhigh", "max", "adaptive"}:
        return value
    return None


def breakdown(payload):
    """Estimate portions of the final request without storing any prompt text."""
    fixed = {k: payload.get(k) for k in ("system", "instructions", "systemInstruction")}
    messages = payload.get("messages") or payload.get("input") or payload.get("contents") or []
    if isinstance(messages, str):
        messages = [messages]

    def is_instruction(item):
        return isinstance(item, dict) and item.get("role") in {"system", "developer"}

    content = [msg for msg in messages if not is_instruction(msg)]
    fixed["messages"] = [msg for msg in messages if is_instruction(msg)]
    latest = messages[0] if isinstance(payload.get("input"), str) and messages else content[-1:]
    return {"system": payload_tokens(fixed), "tools": payload_tokens({"tools": payload.get("tools")}),
            "history": payload_tokens({"messages": content[:-1]}), "latest": payload_tokens({"messages": latest})}


def measure(payload, config):
    limit = config["maxOutput"]
    outputs = [item for item in (payload.get("max_completion_tokens"), payload.get("max_tokens"),
                                 payload.get("max_output_tokens"),
                                 (payload.get("generationConfig") or {}).get("maxOutputTokens"),
                                 (payload.get("inferenceConfig") or {}).get("maxTokens"))
               if item is not None]
    if any(type(value) is not int or not 0 < value <= limit for value in outputs) or len(set(outputs)) > 1:
        raise TooLarge("实际请求的输出上限无效、存在冲突或超过批准额度，未发送。")
    output = outputs[0] if outputs else None
    cost = payload_tokens(payload)
    if cost + limit > config["contextWindow"]:
        raise TooLarge("本机估算输入与保留输出超过窗口或输出上限，未发送。请调整取材、输出上限或窗口。")
    return {"contextWindow": config["contextWindow"], "estimatedInput": cost, "breakdown": breakdown(payload),
            "maxOutput": limit, "wireOutput": output, "wireReasoning": _reasoning(payload),
            "requested": config.get("requested", "auto"), "reasoning": config["reasoning"]}


def prepare(payload, model, config):
    """Verify capabilities, apply approved Qwen-off adaptation, measure, and observe once."""
    if capability(model)["fingerprint"] != config["fingerprint"]:
        raise InvalidSettings("实际接收地址与批准计划不一致，未发送。")
    if model.api == "openai-completions" and payload.get("model", model.id) != model.id:
        raise InvalidSettings("实际请求中的模型与批准计划不一致，未发送。")
    if needs_qwen_template(model) and config["reasoning"] == "off":
        # This gateway counts hidden reasoning against the visible output budget.
        template = payload.setdefault("chat_template_kwargs", {})
        if (not isinstance(template, dict)
                or any(k in payload for k in ("reasoning_effort", "reasoning", "thinking", "enable_thinking"))
                or template.get("enable_thinking", False) is not False):
            raise InvalidSettings("实际请求的推理开关与批准设置冲突，未发送。")
        template["enable_thinking"] = False
        template.setdefault("preserve_thinking", True)
    report = measure(payload, config)
    from misaka.ai.runtime_observation import observe

    observe("request_payload", status="prepared",
            counts={"estimated_input": report["estimatedInput"], **report["breakdown"]})
    return report


def bind_native(options, model, thinking_allowance, on_refused):
    """Apply final-payload checks to a copy already bounded by a native study lease."""
    prior = read_field(options, "onPayload")
    caps = capability(model) if read_field(model, "contextWindow") else None
    limit = read_field(options, "maxTokens")
    level = read_field(options, "reasoning") or "auto"

    async def before_send(payload, actual):
        try:
            if prior:
                updated = prior(payload, actual)
                if inspect.isawaitable(updated):
                    updated = await updated
                if updated is not None:
                    payload = updated
            if not caps:
                raise InvalidSettings("无法核实本次研究的模型窗口，未发送。")
            # The native meter separately reserves thinking added by some adapters.
            # Never increase the user's selected ceiling or the acquired lease here.
            spec = {"reasoning": level}
            if caps.get("supportsMaxOutputTokens") is not False:
                spec["maxOutput"] = min(limit + thinking_allowance, caps["maxOutput"])
            config = resolve(caps, spec, research=True)
            prepare(payload, actual, config)
            return payload
        except Exception:
            on_refused()
            raise

    if isinstance(options, dict):
        options["onPayload"] = before_send
    else:
        options.onPayload = before_send


def usage_info(usage):
    if usage is None or read_field(usage, "totalTokens", None) is None:
        return {}
    input_tokens = read_field(usage, "input", None)
    output_tokens = read_field(usage, "output", None)
    cache_read = read_field(usage, "cacheRead", None)
    cache_write = read_field(usage, "cacheWrite", None)
    reasoning = read_field(usage, "reasoning", None)
    sent_input = (input_tokens + cache_read + cache_write
                  if all(type(value) is int for value in (input_tokens, cache_read, cache_write)) else None)
    cost = read_field(usage, "cost", None)
    cost_total = read_field(cost, "total", None)
    return {
        "reportedInput": input_tokens,
        "reportedOutput": output_tokens,
        "reportedReasoning": reasoning,
        "nonReasoningOutput": (output_tokens - reasoning
                               if type(output_tokens) is int and type(reasoning) is int
                               and 0 <= reasoning <= output_tokens else None),
        "reportedCacheRead": cache_read,
        "reportedCacheWrite": cache_write,
        "reportedTotal": read_field(usage, "totalTokens", None),
        "sentInput": sent_input,
        "cacheMiss": (input_tokens + cache_write
                      if all(type(value) is int for value in (input_tokens, cache_write)) else None),
        "outputIncludesReasoning": True,
        "estimatedCostUsd": cost_total if type(cost_total) in (int, float) and cost_total > 0 else None,
    }


def _usage_status(usage):
    """Explicit contradictions block settlement. Absence of counters is a separate condition."""
    counts = [read_field(usage, key) for key in ("input", "output", "cacheRead", "cacheWrite")]
    total = read_field(usage, "totalTokens")
    reasoning = read_field(usage, "reasoning")
    if any(type(value) is not int or value < 0 for value in (*counts, total, reasoning) if value is not None):
        return "conflicting"
    if reasoning is not None and counts[1] is not None and reasoning > counts[1]:
        return "conflicting"
    if total is not None and sum(value or 0 for value in counts) > total:
        return "conflicting"
    if not any((*counts, total, reasoning)):
        return "missing"
    if total is None or None in counts:
        return "partial"
    return "reported" if total == sum(counts) else "conflicting"


def classify(result, *, tools=False) -> Receipt:
    """Keep manuscript state independent of whether the provider's usage adds up."""
    stop = read_field(result, "stopReason") or ""
    usage = read_field(result, "usage")
    status = _usage_status(usage)
    info = usage_info(usage)
    blocks = read_field(result, "content") or ()
    text = "".join(
        read_field(block, "text") for block in blocks
        if read_field(block, "type") == "text" and isinstance(read_field(block, "text"), str)
    ).strip()
    tool = tools and stop == "toolUse" and any(read_field(b, "type") == "toolCall" for b in blocks)
    output, reasoning = info.get("reportedOutput"), info.get("reportedReasoning")
    reasoning_only = (not text and not tool and type(reasoning) is int and type(output) is int
                      and 0 < reasoning <= output and (stop == "length" or reasoning == output))
    if tool:
        kind = "tool"
    elif stop in ("stop", "length"):
        if text:
            kind = "truncated" if stop == "length" else "complete"
        else:
            kind = "reasoning_only" if reasoning_only else "empty"
    else:
        kind = "failed" if status == "reported" else "unknown"
    return Receipt(stop, text, info, status, reasoning_only, kind)
