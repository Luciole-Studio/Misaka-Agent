"""Read logical request usage from runtime observations, including interrupted requests."""

from __future__ import annotations

import json
import math

from misaka.ai.runtime_observation import normalized_purpose

TOKEN_FIELDS = ("input", "output", "cache_read", "cache_write", "total")
REQUEST_EVENTS = frozenset({
    "model_started", "model_finished", "provider_usage", "budget_refused",
    "circuit_rejected", "http_observable", "http_attempt", "http_response",
})
CONTEXT_EVENTS = frozenset({
    "request_payload", "context_retrieval", "context_citations", "context_lcm_result",
})


def _merge_receipts(prior, current):
    """An identical observation may be replayed. Unequal complete receipts cannot be added."""
    if prior is None or prior.get("status") == "missing":
        return current
    if current.get("status") == "missing" or prior is current:
        return prior
    if "conflicting" in (prior.get("status"), current.get("status")):
        return {"status": "conflicting"}
    first, second = prior.get("raw") or {}, current.get("raw") or {}
    if any(first[key] != second[key] for key in first.keys() & second.keys()):
        return {"status": "conflicting"}
    if prior.get("issues") or current.get("issues"):
        return {"status": "conflicting"}
    if prior.get("status") == current.get("status") == "reported":
        if prior.get("normalized") != current.get("normalized"):
            return {"status": "conflicting"}
        old_price, new_price = prior.get("estimated_cost_usd"), current.get("estimated_cost_usd")
        if prior.get("price_conflict") or (old_price is not None and new_price is not None and old_price != new_price):
            return {**prior, "estimated_cost_usd": None, "price_conflict": True}
        return current if new_price is not None else prior
    return prior if prior.get("status") == "reported" else current


def _token_counts(usage):
    if not isinstance(usage, dict):
        return None
    counts = tuple(usage.get(key) for key in TOKEN_FIELDS)
    if any(type(amount) is not int or amount < 0 for amount in counts) or sum(counts[:-1]) != counts[-1]:
        return None
    return counts


def _reasoning_count(usage, output):
    value = usage.get("reasoning") if isinstance(usage, dict) else None
    return value if type(value) is int and 0 <= value <= output else None


def _record_request(facts, row):
    event = row["event"]
    if event == "provider_usage":
        facts[event] = _merge_receipts(facts.get(event), row)
    elif event == "http_observable":
        facts.setdefault("observed_http", 0)
    elif event == "http_attempt":
        attempt = row.get("attempt")
        if type(attempt) is int:
            seen = facts.setdefault("http_attempt_ids", set())
            if attempt in seen:
                return
            seen.add(attempt)
        facts["observed_http"] = facts.get("observed_http", 0) + 1
        facts.setdefault("http_attempt_rows", []).append({
            key: row[key] for key in ("attempt", "status_code", "at_ns") if key in row
        })
    elif event == "http_response":
        facts.setdefault("http_responses", []).append({
            key: row[key] for key in ("status_code", "at_ns") if key in row
        })
    else:
        facts[event] = row
    purpose = row.get("purpose")
    if not purpose and type(row.get("auxiliary")) is bool:
        purpose = "auxiliary" if row["auxiliary"] else "main"
    if purpose:
        purpose = normalized_purpose(purpose)
        if facts.setdefault("purpose", purpose) != purpose:
            facts["purpose"] = "unknown"


def _tally():
    return {
        "requests": 0, "tokens": 0, "priced_requests": 0, "unpriced_requests": 0,
        "estimated_cost_usd": None, "sent_input": 0, "cache_miss": 0,
        "reasoning": 0, "reasoning_observed": 0, "reasoning_missing": 0,
    }


def _add_confirmed(tally, counts, price, reasoning=None):
    tally["requests"] += 1
    tally["tokens"] += counts[-1]
    tally["sent_input"] += counts[0] + counts[2] + counts[3]
    tally["cache_miss"] += counts[0] + counts[3]
    if reasoning is None:
        tally["reasoning_missing"] += 1
    else:
        tally["reasoning"] += reasoning
        tally["reasoning_observed"] += 1
    if type(price) in (int, float) and math.isfinite(price) and price >= 0:
        tally["priced_requests"] += 1
        tally["estimated_cost_usd"] = (tally["estimated_cost_usd"] or 0.0) + price
    else:
        tally["unpriced_requests"] += 1


def _empty_context():
    return {
        "payload": None, "payload_observations": 0, "payload_conflict": False,
        "retrieval": {"hits": None, "misses": None, "citations": None, "errors": None, "events": 0},
        "citations": {"citations": None, "lcm_citations": None, "page_citations": None, "events": 0},
        "compression": {"source_tokens": None, "events": 0},
    }


def _add_observed(slot, counts, keys):
    for key in keys:
        value = counts.get(key)
        if type(value) is int and value >= 0:
            slot[key] = (slot[key] or 0) + value
    slot["events"] += 1


def _context_facts(events, requests):
    """Attach content-free payload, retrieval, citation and compression observations."""
    facts = {request_id: _empty_context() for request_id in requests}
    seen = set()
    for row in events:
        kind = row.get("event")
        request_id = row.get("request_id")
        if kind not in CONTEXT_EVENTS or not request_id:
            continue
        try:
            signature = json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        except (TypeError, ValueError):
            signature = None
        if signature is not None:
            if signature in seen:
                continue
            seen.add(signature)
        requests.setdefault(request_id, {})
        slot = facts.setdefault(request_id, _empty_context())
        counts = row.get("counts") if isinstance(row.get("counts"), dict) else {}
        if kind == "request_payload":
            slot["payload_observations"] += 1
            if slot["payload"] is None:
                slot["payload"] = dict(counts)
            elif slot["payload"] != counts:
                slot["payload_conflict"] = True
        elif kind == "context_retrieval":
            _add_observed(slot["retrieval"], counts, ("hits", "misses", "citations", "errors"))
        elif kind == "context_citations":
            _add_observed(slot["citations"], counts, ("citations", "lcm_citations", "page_citations"))
        elif kind == "context_lcm_result":
            _add_observed(slot["compression"], counts, ("source_tokens",))
    for request_id, slot in facts.items():
        requests[request_id]["context"] = slot
    return facts


def _sum_context(facts, name):
    slots = [slot[name] for slot in facts.values()]
    events = sum(slot["events"] for slot in slots)
    if not events:
        return None
    return {
        key: sum(slot[key] or 0 for slot in slots) if any(slot[key] is not None for slot in slots) else None
        for key in slots[0] if key != "events"
    } | {"events": events}


def summarize_requests(events, *, session_counts=None, roles=None, include_details=False):
    """Keep reported/normalized compatibility totals and a strictly provider-confirmed subtotal."""
    requests = {}
    for row in events:
        request_id = row.get("request_id")
        if request_id and row["event"] in REQUEST_EVENTS:
            _record_request(requests.setdefault(request_id, {}), row)
    context_facts = _context_facts(events, requests)

    totals = dict.fromkeys(TOKEN_FIELDS, 0)
    confirmed, by_purpose, confirmed_counts = _tally(), {}, {}
    by_role, details = {}, []
    reported = missing = partial = conflicting = refused = circuit_refused = 0
    http_attempts = observed_http = without_raw = unfinished_http = 0
    estimated_inputs = []
    for request_id, facts in requests.items():
        end = facts.get("model_finished", {})
        receipt = facts.get("provider_usage")
        start = facts.get("model_started", {})
        fields = {**end, **(receipt or {}), **start}
        purpose = facts.get("purpose", "unknown")
        item = {"request_id": request_id, "purpose": purpose, "status": "missing"}
        network_attempts = None
        if include_details:
            details.append(item)
            for key in ("parent_request_id", "session_id", "execution_id", "card_id", "card_attempt",
                        "model", "reported_model", "provider", "run_id", "node_id", "phase", "research_mode"):
                if fields.get(key) is not None:
                    item[key] = fields[key]
            item["main_request_id"] = request_id if purpose == "main" else fields.get("parent_request_id")
            if facts.get("http_attempt_rows"):
                item["network_attempts"] = list(facts["http_attempt_rows"])
            if facts.get("http_responses"):
                item["network_responses"] = list(facts["http_responses"])
            context = facts.get("context") or _empty_context()
            item["payload"] = context["payload"]
            item["payload_conflict"] = bool(context["payload_conflict"])
            item["retrieval"] = context["retrieval"]
            item["citations"] = context["citations"]
            item["compression"] = context["compression"]
        if roles is not None:
            card_roles, session_roles = roles
            item["role"] = card_roles.get(fields.get("card_id"), session_roles.get(fields.get("session_id"), "unknown"))
        if isinstance(end.get("http_attempts"), int):
            observed_http += 1
            network_attempts = end["http_attempts"]
            http_attempts += network_attempts
        elif "observed_http" in facts:
            observed_http += 1
            unfinished_http += 1
            network_attempts = facts["observed_http"]
            http_attempts += network_attempts
        if network_attempts is not None:
            item["network_attempt_count"] = network_attempts
        payload = (facts.get("context") or {}).get("payload") or {}
        estimate = payload.get("estimated_input")
        if type(estimate) is int and estimate >= 0:
            estimated_inputs.append(estimate)
        if "budget_refused" in facts:
            item["status"] = "budget_refused"
            refused += 1
            continue
        if "circuit_rejected" in facts:
            item["status"] = "circuit_refused"
            circuit_refused += 1
            continue
        if receipt is None:
            without_raw += 1
            usage = end.get("usage")
        else:
            status = receipt.get("status")
            if status == "conflicting" or (status == "reported" and receipt.get("issues")):
                item["status"] = "conflicting"
                conflicting += 1
                continue
            if status == "partial":
                item["status"] = "partial"
                partial += 1
                continue
            usage = receipt.get("normalized") if status == "reported" else None
        if not isinstance(usage, dict):
            missing += 1
            continue
        counts = _token_counts(usage)
        if counts is None:
            item["status"] = "conflicting"
            conflicting += 1
            continue
        reasoning = _reasoning_count(usage, counts[1])
        reported += 1
        for key, count in zip(TOKEN_FIELDS, counts):
            totals[key] += count
        if receipt is not None:
            price = receipt.get("estimated_cost_usd")
            _add_confirmed(confirmed, counts, price, reasoning)
            _add_confirmed(by_purpose.setdefault(purpose, _tally()), counts, price, reasoning)
            if roles is not None:
                _add_confirmed(by_role.setdefault(item["role"], _tally()), counts, price, reasoning)
            item.update(status="reported", tokens=dict(zip(TOKEN_FIELDS, counts)),
                        sent_input=counts[0] + counts[2] + counts[3],
                        cache_miss=counts[0] + counts[3], reasoning=reasoning,
                        estimated_cost_usd=price)
            confirmed_counts[request_id] = counts

    confirmed["by_purpose"] = by_purpose
    if roles is not None:
        confirmed["by_role"] = by_role
    if include_details:
        confirmed["receipts"] = details
    confirmed["missing"] = len(requests) - confirmed["requests"] - conflicting - partial - refused - circuit_refused
    confirmed["partial"] = partial
    confirmed["conflicting"] = conflicting
    if session_counts is not None:
        shared = confirmed_counts.keys() & session_counts.keys()
        confirmed["session_match"] = {
            "matched": sum(confirmed_counts[key] == session_counts[key] for key in shared),
            "different": sum(confirmed_counts[key] != session_counts[key] for key in shared),
            "confirmed_only": len(confirmed_counts.keys() - shared),
            "session_only": len(session_counts.keys() - shared),
        }
    return {
        "requests": len(requests),
        "http_attempts": http_attempts if observed_http else None,
        "requests_with_http_counts": observed_http,
        "reported": reported,
        "partial": partial,
        "missing": missing,
        "conflicting": conflicting,
        "circuit_refused": circuit_refused,
        "unfinished_http_counts": unfinished_http,
        "without_provider_usage_details": without_raw,
        "budget_refused": refused,
        "reported_tokens": totals if reported else None,
        "sent_input_tokens": confirmed["sent_input"] if confirmed["requests"] else None,
        "cache_miss_tokens": confirmed["cache_miss"] if confirmed["requests"] else None,
        "reasoning_tokens": confirmed["reasoning"] if confirmed["reasoning_observed"] else None,
        "reasoning_missing": confirmed["reasoning_missing"],
        "estimated_input_tokens": sum(estimated_inputs) if estimated_inputs else None,
        "retrieval": _sum_context(context_facts, "retrieval"),
        "citations": _sum_context(context_facts, "citations"),
        "compression": _sum_context(context_facts, "compression"),
        "token_semantics": {
            "input": "uncached input",
            "cache_read": "subset of sent input",
            "cache_write": "subset of sent input",
            "sent_input": "input + cache_read + cache_write",
            "cache_miss": "input + cache_write",
            "output": "includes reasoning",
            "reasoning": "subset of output; unknown when absent",
        },
        "provider_confirmed": confirmed,
    }
