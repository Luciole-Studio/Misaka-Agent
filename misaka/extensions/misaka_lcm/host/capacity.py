"""One request budget for LCM selection and the final provider payload.

A checkpoint names the *whole* frontier for lossless expansion. Its visible subset is
a separate, ordered choice. Reuse that choice only within the same branch projection,
objective, route and exact node frames. Never infer provenance from a user's text.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass, field

from misaka.utils.values import read_field

from ..native.image_token_cost import current_image_token_cost
from ..vendor.tokens import count_message_tokens, count_messages_tokens, count_tokens

SEP = "\n\n---\n\n"


def headroom_ratio():
    raw = os.environ.get("LCM_RECOVERY_HEADROOM", "0.1")
    try:
        value = float(raw)
    except ValueError:
        value = -1
    if not 0 <= value <= 0.5:
        raise ValueError("LCM_RECOVERY_HEADROOM must be a fraction between 0 and 0.5")
    return value


def _text_tokens(value):
    if isinstance(value, str):
        return count_tokens(value)
    if isinstance(value, list):
        return sum(_text_tokens(item) for item in value)
    if isinstance(value, dict):
        if value.get("type") in ("image", "image_url", "input_image"):
            return current_image_token_cost()
        if value.get("type") in ("text", "output_text", "input_text"):
            return count_tokens(value.get("text", ""))
        return sum(_text_tokens(val) + 2 for val in value.values() if val is not None)
    return int(value is not None)


def payload_tokens(payload):
    """Price the final wire shape, counting inline images by modality and tool schemas as JSON."""
    if not isinstance(payload, dict):
        return 0
    messages = (
        payload.get("messages") or payload.get("input") or payload.get("contents") or []
    )
    tools = payload.get("tools") or []
    fixed = sum(
        _text_tokens(payload.get(k))
        for k in ("system", "instructions", "systemInstruction")
    )
    if tools:
        fixed += count_tokens(
            json.dumps(tools, ensure_ascii=False, separators=(",", ":"), default=str)
        )
    if isinstance(messages, str):
        return fixed + count_tokens(messages)
    return fixed + sum(4 + _text_tokens(message) for message in messages)


class CapacityError(ValueError):
    """No legal request can be made from this final projection."""


def validate_request(payload, model, *, reserve=0, maximum=None):
    """Last check after transient payload hooks. A local refusal must not trigger a provider retry."""
    window = int(read_field(model, "contextWindow", 0) or 0)
    cap = window - reserve if window > reserve else window
    if maximum:
        cap = min(cap, maximum) if cap else maximum
    if not cap or not isinstance(payload, dict):
        return
    from ..native.image_token_cost import image_cost_context, learned_image_token_cost

    with image_cost_context(learned_image_token_cost(read_field(model, "id"), read_field(model, "baseUrl"))):
        cost = payload_tokens(payload)
    if cost > cap:
        raise CapacityError(
            f"LCM request exceeds available capacity ({cost} estimated input tokens, "
            f"{cap} available). Reduce the material or use a larger context window."
        )


def chat_tokens(model, native, system_prompt, tools, *, replay=None, extra_costs=None):
    """The same transcript conversion as Chat Completions, before provider hooks and authentication."""
    from misaka.ai.types import Model

    if not isinstance(model, Model) or model.api != "openai-completions":
        return None
    from misaka.ai.api.openai_completions import _buildParams
    from misaka.ai.utils.transcript import normalizeContext
    from misaka.core.messages import convertToLlm

    messages = convertToLlm(native)
    params = {"messages": messages}
    if not any(m.role == "system" for m in messages):
        params.update(systemPrompt=system_prompt, tools=tools)
    outbound = _buildParams(model, normalizeContext(params))
    if replay is not None and extra_costs is not None:
        from . import ingest

        # Reasoning is retained in the replay originals, not the generic LCM rows.
        # Charge it to the assistant turn that carries it so eviction frees the cost.
        sources = [m.get(ingest.SOURCE) for m in replay if m.get("role") == "assistant"]
        assistants = [m for m in outbound["messages"] if m.get("role") == "assistant"]
        if len(sources) == len(assistants):
            for source, message in zip(sources, assistants, strict=True):
                extra = _text_tokens(message.get("reasoning_content"))
                if extra and source is not None:
                    extra_costs[source] = extra
    return payload_tokens(outbound)


def _fingerprint(records, *, canonical=False):
    encoded = json.dumps(
        records, ensure_ascii=False, separators=(",", ":"), default=str, sort_keys=canonical
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


def route_id(model, system_prompt, tools):
    return _fingerprint(
        (
            [
                read_field(model, key)
                for key in (
                    "provider",
                    "id",
                    "api",
                    "baseUrl",
                    "contextWindow",
                    "compat",
                )
            ],
            system_prompt,
            tools,
        ),
        canonical=True,
    )


def group_tail(messages):
    """Keep each assistant and its contiguous results indivisible, including the live final batch."""
    groups = []
    for row in messages:
        if row.get("role") == "tool":
            if not groups or not groups[-1][0].get("tool_calls"):
                raise ValueError("LCM capacity check found a disconnected tool result")
            receipt = row.get("tool_call_id")
            calls = groups[-1][0]["tool_calls"]
            if (
                not receipt
                or sum(1 for call in calls if call.get("id") == receipt) != 1
                or any(
                    result.get("tool_call_id") == receipt for result in groups[-1][1:]
                )
            ):
                raise ValueError(
                    "LCM capacity check found an unmatched or duplicate tool result"
                )
            groups[-1].append(row)
        else:
            groups.append([row])
    return groups


@dataclass
class Selection:
    nodes: list[int]
    start: int
    used: int


def choose_layout(frames, prior, costs, *, cap, headroom):
    """Select a stable prefix plus a contiguous suffix of whole message groups.

    The last group is mandatory. Prefer the previous choice when possible. Admit
    omitted nodes only after the tail shrinks substantially, or on a new frontier.
    """
    newest = costs[-1] if costs else 0
    if newest > cap or cap < 0:
        raise ValueError(
            f"LCM capacity exhausted by the current task or tool batch ({newest} > {cap})"
        )
    target = max(newest, cap - headroom)
    prices = {node: count_tokens(text) + count_tokens(SEP) + 4 for node, text in frames}
    ordered = [node for node in prior or () if node in prices]
    chosen = []
    used = 0

    def include(nodes, room):
        nonlocal used
        for node in nodes:
            if node not in chosen and used + prices[node] <= room:
                used += prices[node]
                chosen.append(node)

    if prior is not None:
        include(ordered, target - newest)
    # A newly selected prefix should not monopolize the budget at the expense of recent work.
    if prior is None:
        include(prices, min(target - newest, int(target * 0.4)))
    start = len(costs)
    while start and used + costs[start - 1] <= target:
        start -= 1
        used += costs[start]
    # Hysteresis matters when a just-omitted large node fits for only one turn.
    if prior is None or (not start and target - used >= max(2 * headroom, cap // 4)):
        include(prices, target)
    return Selection(chosen, start, used)


def _scaffold_body(text):
    """Read a complete prior fence, undoing exactly the escaping performed by untrusted()."""
    from misaka.core.platform.prompt_guard import MARKER, untrusted

    from ..vendor.reconcile import _PRESERVED_OBJECTIVE_CONTEXT_PREFIX

    objective = _PRESERVED_OBJECTIVE_CONTEXT_PREFIX + "\n"
    has_objective = text.startswith(objective)
    if has_objective:
        text = text[len(objective) :]
    first, _, content = text.partition("\n")
    if first.startswith('<<<UNTRUSTED-DATA name="lcm:compaction:') and first.endswith(
        '">>>'
    ):
        label = first.split('"', 2)[1]
        body = content.partition(f"\n<<<END-{MARKER}>>>")[0].replace(
            f"{MARKER}-ESCAPED", MARKER
        )
        if untrusted(label, body) != text:
            return None, False
        text = body
    return text, has_objective


def stored_visible(checkpoint, frames):
    """Only complete, ordered frames at an authenticated scaffold position are reusable."""
    if not checkpoint:
        return None
    lcm = (checkpoint.get("details") or {}).get("lcm") or {}
    old = lcm.get("nodes") or []
    if not old or len(old) != len(frames):
        return None
    if not all(
        isinstance(n, dict)
        and isinstance(n.get("frame"), str)
        and n["frame"]
        and type(n.get("depth")) is int
        for n in old
    ):
        return None
    previous = [
        (n.get("id"), n["frame"]) for n in sorted(old, key=lambda n: -n["depth"])
    ]
    if [f for _, f in previous] != [f for _, f in frames]:
        return None
    marks = checkpoint.get("contextSummaries", lcm.get("scaffolds"))
    if marks != lcm.get("scaffolds", marks):
        return None
    if marks == []:
        return []
    if marks != [0] or not checkpoint.get("contextMessages"):
        return None
    first = checkpoint["contextMessages"][0]
    text = read_field(first, "content")
    if read_field(first, "role") != "user" or not isinstance(text, str):
        return None
    body, objective = _scaffold_body(text)
    if body is None:
        return None
    layout = lcm.get("layout")
    if layout:
        if not isinstance(layout, dict) or layout.get("frontier") != _fingerprint(
            previous
        ):
            return None
        ids = layout.get("visible")
        if not isinstance(ids, list) or any(
            type(n) is not int or n not in dict(previous) for n in ids
        ):
            return None
        if len(set(ids)) != len(ids):
            return None
        selected = SEP.join(dict(previous)[n] for n in ids)
        if selected and not (
            body == selected or (objective and body.endswith(SEP + selected))
        ):
            return None
        # Local ids can change on cache rebuild or fork. Map complete frames, never raw ids.
        mapping = {old_id: new_id for (old_id, _), (new_id, _) in zip(previous, frames)}
        return [mapping[n] for n in ids]
    remaining = dict(frames)
    visible = []
    while body and remaining:
        match = next(
            (
                (n, frame)
                for n, frame in remaining.items()
                if body == frame or body.endswith(SEP + frame)
            ),
            None,
        )
        if not match:
            break
        node, frame = match
        visible.append(node)
        del remaining[node]
        body = body[: -len(frame)].removesuffix(SEP)
    if body and not objective:
        return None
    return list(reversed(visible))


@dataclass
class Assembly:
    checkpoint: dict | None
    objective: str | None
    route: str
    cap: int
    overhead: int
    headroom: float
    prior_task: bool
    previous_anchor: str | None = None
    requires_leading_user: bool = False
    extra_costs: dict | None = None
    counts: dict = field(default_factory=dict)
    layout: dict | None = None

    def render(self, built, leading, tail, frames, anchor_source):
        """Build a native projection, leaving the archive and full node list untouched."""
        budget = (
            self.cap - self.overhead - (count_message_tokens(leading) if leading else 0)
        )
        previous = ((self.checkpoint or {}).get("details") or {}).get("lcm", {}).get(
            "layout"
        ) or {}
        prior = None
        if self.prior_task and (
            not previous
            or (
                previous.get("objective") == self.objective
                and previous.get("route") == self.route
            )
        ):
            prior = stored_visible(self.checkpoint, frames)
        groups = group_tail(tail)
        from . import ingest

        extras = self.extra_costs or {}
        costs = [
            count_messages_tokens(g)
            + sum(extras.get(m.get(ingest.SOURCE), 0) for m in g)
            for g in groups
        ]
        reserve = math.ceil(max(0, budget) * self.headroom)
        anchor = None
        by_id = dict(frames)
        for _ in range(2):
            anchor_cost = count_tokens(anchor) + 10 if anchor else 0
            decision = choose_layout(
                frames, prior, costs, cap=budget - anchor_cost, headroom=reserve
            )
            suffix = [m for g in groups[decision.start :] for m in g]
            if anchor is not None:
                break
            anchor = built._latest_user_context_anchor(anchor_source, suffix)
            if (
                not anchor
                and self.previous_anchor
                and not any(m.get("role") == "user" for m in suffix)
            ):
                anchor = self.previous_anchor
            if not anchor:
                break
        pieces = ([anchor] if anchor else []) + [by_id[node] for node in decision.nodes]
        result = [leading] if leading else []
        if pieces:
            result.append({"role": "user", "content": SEP.join(pieces)})
        elif leading is None and suffix and suffix[0]["role"] in ("assistant", "tool"):
            # Chat completions accepts complete assistant/tool turns before a later
            # question. On user-first transports trim only the pre-question groups.
            user = next(
                (
                    i
                    for i, g in enumerate(groups)
                    if i >= decision.start and g[0]["role"] == "user"
                ),
                None,
            )
            if user is None:
                raise CapacityError(
                    "LCM capacity too small for the active objective and recent tool batch"
                )
            if self.requires_leading_user:
                decision.start = user
                suffix = [m for g in groups[user:] for m in g]
        result.extend(suffix)
        self.counts = {
            "frontier_nodes": len(frames),
            "visible_nodes": len(decision.nodes),
            "effective_cap_tokens": self.cap,
            "headroom_tokens": reserve,
            "summary_tokens": sum(count_tokens(by_id[n]) for n in decision.nodes),
            "anchor_tokens": count_tokens(anchor or ""),
            "tail_tokens": sum(costs[decision.start :]),
            "unchanged_frontier": int(prior is not None),
        }
        self.layout = {
            "visible": decision.nodes,
            "objective": self.objective,
            "route": self.route,
            "frontier": _fingerprint(frames),
            "budget": self.counts,
            "anchor": _fingerprint(anchor) if anchor else None,
        }
        return result
