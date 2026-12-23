"""Passage-level checks over an already authorized, immutable text layer.

Offsets count Unicode code points in Source.text(). Lexical overlap is only a
way of suggesting where to look. It never verifies a model's interpretation.
"""
from __future__ import annotations

import hashlib
import heapq
import json
import re
from collections import defaultdict
from difflib import SequenceMatcher

from misaka.core.research import desk_scope, fact_checks

CITE = re.compile(r"\[(\d{1,7}):(\d{1,7})\]")
_BREAK = re.compile(r"\r?\n(?:[ \t]*\r?\n)+")
_SENTENCE = re.compile(r"(?:[^。！？!?.\r\n]|\.(?=\d)){1,1000}[。！？!?.]?")
_PATH = re.compile(r"(?i)(?:(?:file|https?)://|[a-z]:[\\/]|[/\\]|\.\.?[\\/]).+|[^\r\n]+\.(?:docx?|md|pdf|txt|html?)")
_CLAIM_END = re.compile(r"(?:[。！？!?]+|\.(?=\s|$|\[))(?:[ \t]*\[\d{1,7}:\d{1,7}\])*|\r?\n")


def manuscript(body):
    """A location or a list of citation markers alone is not a delivery."""
    for line in CITE.sub("", body).splitlines():
        if re.match(r"\s*#{1,6}\s+", line) or re.fullmatch(r"\s*!?\[[^]]*]\([^)]+\)\s*", line):
            continue
        text = line.strip(" \t#*。.:：<>")
        if re.search(r"\w", text) and not _PATH.fullmatch(text):
            return True
    return False


def paragraphs(body, base):
    """Preserve verbatim Markdown and the range to replace for a proposed edit."""
    old = base.get("paragraphs", [])
    number = base.get("number", 0) + 1
    parts = []
    start = 0
    for end, next_start in [(m.start(), m.end()) for m in _BREAK.finditer(body)] + [(len(body), len(body))]:
        text = body[start:end]
        if text.strip():
            parts.append({"id": f"p{number}-{len(parts) + 1}", "text": text,
                          "start": start, "end": end, "pending": []})
        start = next_start
    # Equal-sized replacements retain lineage, never the old semantic check.
    # For ambiguous splits/joins allocate fresh identities and require new checks.
    diff = SequenceMatcher(None, [p["text"] for p in old], [p["text"] for p in parts])
    for op, i, j, a, b in diff.get_opcodes():
        if op in ("equal", "replace") and j - i == b - a:
            for new, prior in zip(parts[a:b], old[i:j]):
                new["id"] = prior["id"]
        elif op == "replace":
            for new in parts[a:b]:
                new["unknownLineage"] = True
    return parts


def _claim_spans(text):
    """Keep exact Markdown offsets while separating list structure from sentences."""
    fence = None
    for row in re.finditer(r"[^\n]*\n|[^\n]+$", text):
        line = row[0]
        block = re.match(r"^\s*([~]{3,}|[\x60]{3,})", line)
        if block:
            if not fence:
                fence = block[1]
            elif block[1].startswith(fence):
                fence = None
            continue
        if fence:
            continue
        if "|" in line and not CITE.search(line):
            divider = r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$"
            newline = text.find("\n", row.end())
            following = text[row.end():newline if newline >= 0 else None]
            if re.fullmatch(divider, line) or re.fullmatch(divider, following):
                continue
        if not CITE.search(line) and (
            re.match(r"^\s*#{1,6}\s+", line)
            or re.fullmatch(r"\s*(?:[-*+]\s+)?\*\*[^*。！？!?]+[：:]\*\*\s*", line)
        ):
            continue
        marker = re.match(r"^\s*(?:[-*+]|\d{1,9}[.)])\s+", line)
        start = marker.end() if marker else 0
        for match in _CLAIM_END.finditer(line, start):
            # Abbreviations inside a parenthetical name are not independent claims.
            if match[0] == "." and re.search(r"[(（][^()（）]*$", line[:match.start()]) and re.match(
                r"[^()（）]*[)）]", line[match.end():]
            ):
                continue
            yield row.start() + start, row.start() + match.end()
            start = match.end()
        if start < len(line):
            yield row.start() + start, row.end()


def _claims(run, part):
    """Keep uncited assertions distinct from their cited neighbours."""
    text, claims = part["text"], []
    for start, end in _claim_spans(text):
        sentence = text[start:end]
        pages = sorted({desk_scope.key(run, int(a), int(n)) for a, n in CITE.findall(sentence)},
                       key=desk_scope.address)
        if manuscript(re.sub(r"\[\^[^\]\s]+]", "", sentence)):
            claims.append({"id": f"{part['id']}-c{len(claims) + 1}", "text": sentence, "pages": pages,
                           "start": part["start"] + start, "end": part["start"] + end})
        elif pages and claims and not re.search(r"\w", CITE.sub("", sentence)):
            # Standalone trailing locators on the next line refer to the last sentence.
            last = claims[-1]
            last["pages"] = sorted(set(last["pages"]) | set(pages), key=desk_scope.address)
            last["text"] = text[last["start"] - part["start"]:end]
            last["end"] = part["start"] + end
    return claims


def _terms(text):
    text = re.sub(r"[\W_]", "", text.casefold())
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _ranked_sentences(page, claim):
    words = _terms(CITE.sub("", claim))
    for match in _SENTENCE.finditer(page):
        quote = match[0].strip()
        if quote:
            start = match.start() + len(match[0]) - len(match[0].lstrip())
            yield len(words & _terms(quote)), start, quote


def candidate_page(page, claim, offset=0, limit=12):
    """Return a bounded view, retaining even low-overlap counterexamples by offset."""
    ranked = sorted(_ranked_sentences(page, claim), key=lambda row: (-row[0], row[1]))
    rows = [{"start": start, "end": start + len(quote), "quote": quote}
            for _, start, quote in ranked[offset:offset + limit]]
    end = offset + len(rows)
    return {"items": rows, "total": len(ranked), "nextOffset": end if end < len(ranked) else None}


def _candidates(page, claim):
    """Only persist a preview. Further candidates use the same authorized page."""
    best = heapq.nlargest(2, _ranked_sentences(page, claim), key=lambda hit: hit[0])
    for index, (score, start, quote) in enumerate(best):
        # Include a second, similarly relevant sentence for comparison. It
        # may contradict the first. Only a reader can classify that relation.
        if index and (score < 2 or score * 2 < best[0][0] or quote == best[0][2]):
            break
        yield {"start": start, "quote": quote, "relation": "pending", "verified": False, "matched": bool(score),
               "reason": "请对照同页原句核实本段判断。" if score else "仅定位到页，请选取准确原句。"}


def layer_digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _claim_ids(claims, quote):
    """A shared page alone cannot connect every sentence to every quote."""
    if len(claims) <= 1:
        return [claim["id"] for claim in claims]
    terms = _terms(quote)
    scores = [(len(_terms(CITE.sub("", claim["text"])) & terms), claim["id"]) for claim in claims]
    best = max(score for score, _ in scores)
    return [cid for score, cid in scores if score == best and best]


def _anchor(run, label, k, page, layer, pid, row, claims):
    index, number = desk_scope.address(k)
    grant = desk_scope.materials(run)[index - 1]
    start, quote = row["start"], row["quote"]
    end = start + len(quote)
    return {**row, "label": grant.get("name", label), "index": index, **desk_scope.location(run, k),
            "printedPage": grant.get("printedPages", {}).get(str(number)), "claimIds": _claim_ids(claims, quote),
            "version": grant["sourceVersion"], "layer": layer, "paragraphId": pid, "end": end,
            "before": page[max(0, start - 96):start], "after": page[end:end + 96]}


def _checked_rows(run, checks, pages, parts, base):
    known = {p["id"] for p in base.get("paragraphs", [])}
    allowed = {(p["id"], desk_scope.key(run, int(a), int(n))) for p in parts for a, n in CITE.findall(p["text"])}
    rows = defaultdict(list)
    seen = set()
    for row in checks:
        pid, number, quote = row["paragraphId"], desk_scope.selected(run, row), row["quote"]
        if pid not in known or (pid, number) not in allowed or number not in pages:
            raise ValueError("引文页或段落已改变。请先核对正文中的引用，再提交原句。")
        if not quote.strip() or not row["reason"].strip():
            raise ValueError("请选择原句并填写核对理由。")
        page = pages[number]
        start = row.get("start")
        if start is None:
            start = page.find(quote)
            if page.find(quote, start + 1) >= 0:
                raise ValueError("原句多次出现，请在原页选定具体位置。")
        if start < 0 or page[start:start + len(quote)] != quote:
            raise ValueError("原句和所选页不一致，请重新选取。")
        key = (pid, number, start, quote)
        if key in seen:
            raise ValueError("同一句原文不能重复核对。")
        seen.add(key)
        rows[pid, number].append({**row, "start": start, "verified": row["relation"] != "pending",
                                  "checkedBy": "作者", "reason": row["reason"].strip()})
    return rows


def _matches(ref, row):
    start, end = row["start"], row["start"] + len(row["quote"])
    if ref.get("checkedBy") == "作者":
        return (start, end) == (ref["start"], ref["end"])
    return row["quote"] == ref["quote"] or ref["start"] <= start < end <= ref["end"]


def _retained(saved, supplied, claims, changed):
    """A check replaces one anchor. Editing a claim never disposes of a competing one."""
    for ref in saved:
        if changed and ref["relation"] not in ("pending", "contradict"):
            continue
        if any(_matches(ref, row) for row in supplied) or (supplied and ref.get("matched") is False):
            continue
        row = {**ref, "claimIds": _claim_ids(claims, ref["quote"])}
        if changed:
            row["verified"] = False
            if ref.get("checkedBy"):
                row["reason"] = "正文已修改，请重核原判断。"
        yield row


def _author_record(text):
    """A short, first-person verification note from old desk clients."""
    return bool(re.fullmatch(r"(?:作者|本人|我)?(?:已|曾)?(?:核对|复核|核实)(?:过|后|了)?的?"
                             r"(?:判断|说明|原文|数据|范围|分母|口径|出处|条件|页码)?", CITE.sub("", text).strip(" 。")))


def _practice_edit(base, part):
    # Only the fixed exercise permits shortening a previously checked
    # measurement. Do not transfer that check to a new denominator or page.
    claim = CITE.sub("", part["text"]).strip(" 。")
    if _author_record(claim):
        return True
    prior = next((p["text"] for p in base.get("paragraphs", [])
                  if CITE.findall(p["text"]) == CITE.findall(part["text"])), "")
    if not prior or base.get("pending"):
        return False
    excerpt = re.sub(r"^(?:作者|本人)?(?:保留|摘录)\s*", "", claim)
    measured = re.fullmatch(r"(\w+?)\s*(\d+(?:\.\d+)?%)", excerpt)
    return bool(measured and prior.startswith(measured[1]) and measured[2] in prior)


_EVIDENCE_SIGNAL = re.compile(
    r"\d|[一二三四五六七八九十百千万亿]+(?:人|户|名|家|店|年|月|日|成|倍)|"
    r"“|「|记载|原文|登记|统计|显示|据此|证明|导致|主因|全[县省国]|所有|首次|必然|从未|"
    r"\b(?:reported|according to|caused|always|never|all|first)\b", re.IGNORECASE)


def evidence(run, pages, label, body, *, base, checks, review, proposal, example=False):
    parts = paragraphs(body, base)
    checked = _checked_rows(run, checks, pages, parts, base)
    previous = {p["id"]: p for p in base.get("paragraphs", [])}
    original = defaultdict(list)
    for ref in base.get("sources", []):
        if ref.get("paragraphId"):
            original[ref["paragraphId"], desk_scope.selected(run, ref)].append(ref)
    refs, pending, layers = [], [], {}
    for index, part in enumerate(parts, 1):
        text, pid = part["text"], part["id"]
        part["claims"] = _claims(run, part)
        prior = previous.get(pid, {}).get("text", "")
        if run["practice"] and (example or (text == prior and previous.get(pid, {}).get("lesson"))):
            part["lesson"] = True
        cited = sorted({(int(a), int(n)) for a, n in CITE.findall(text)})
        local = []
        for number, claim in enumerate(part["claims"], 1):
            if not claim["pages"] and not part.get("lesson") and _EVIDENCE_SIGNAL.search(claim["text"]):
                part["pending"].append(f"第 {number} 句未关联原文，请补充引用。{claim['text'].strip()[:80]}")
        for source, number in cited:
            n = desk_scope.key(run, source, number)
            page = pages.get(n, "")
            if not page.strip():
                part["pending"].append(f"引文 [{source}:{number}] 未获准或不可定位。")
                continue
            grant = desk_scope.materials(run)[source - 1]
            if n not in layers:
                layers[n] = layer_digest(page)
            claims = [c for c in part["claims"] if n in c["pages"]]
            supplied = checked[pid, n]
            saved = [ref for ref in original[pid, n] if ref["layer"] == layers[n]
                     and ref["version"] == grant["sourceVersion"]]
            retained = list(_retained(saved, supplied, claims, text != prior))
            local.extend(retained)
            if not saved or text != prior:
                candidates = list(_candidates(page, "".join(c["text"] for c in claims)))
                if not candidates and not supplied and not retained:
                    part["pending"].append(f"材料 {source} 第 {number} 页缺少可定位的原句。")
                if not proposal and run["practice"] and (example or base and _practice_edit(base, part)):
                    for row in candidates:
                        row.update(relation="support", verified=True, checkedBy="演示", reason="内置练习的核对项。")
                elif (not proposal and base and not base.get("sources") and len(parts) == len(cited) == 1
                      and len(candidates) == 1 and candidates[0]["quote"] == page.strip() and _author_record(text)):
                    # Old clients used a single author declaration to repair a
                    # sole missing locator. Never clear existing counterevidence.
                    candidates[0].update(relation="support", verified=True, checkedBy="作者",
                                         reason=review or "作者补正了唯一出处并声明已核对。")
                for row in candidates:
                    anchor = _anchor(run, label, n, page, layers[n], pid, row, claims)
                    if not row["matched"] and (supplied or retained):
                        continue
                    if not any(_matches(anchor, r) for r in (*supplied, *retained)):
                        local.append(anchor)
            local.extend(_anchor(run, label, n, page, layers[n], pid, row, claims) for row in supplied)
        kinds = {ref["relation"] for ref in local}
        if "contradict" in kinds:
            part["pending"].append("存在反证，请重新核对或修改本段。")
        if "pending" in kinds:
            part["pending"].append("原句与本段判断的关系尚待核实。")
        if kinds and kinds <= {"indirect", "same_source"}:
            part["pending"].append("本段只有转引或同源材料，仍缺直接依据。")
        supported = {cid for ref in local if ref["relation"] == "support" and len(ref["claimIds"]) == 1
                     for cid in ref["claimIds"]}
        if not part["pending"] and any(c["pages"] and c["id"] not in supported for c in part["claims"]):
            part["pending"].append("有判断未能单独关联支持原句，请分段核对。")
        if proposal and prior != text and not part["pending"]:
            part["pending"].append("新建议需要作者核对。")
        refs.extend({**ref, "paragraphNumber": index} for ref in local)
        pending.extend(f"第 {index} 段 · {note}" for note in part["pending"])
    return parts, refs, pending


def needs_only_author_review(version):
    """Each paragraph with pending sources contributes one review item in evidence().

    Count these by paragraph, never by matching localized messages. Additional
    items from delivery, coverage, objections or missing citations need work.
    """
    pending = version.get("pending") or []
    review = set()
    covered = set()
    for ref in version.get("sources", ()):
        if ref.get("relation") == "pending":
            if not ref.get("matched") or not ref.get("quote") or not ref.get("claimIds"):
                return False
            review.add(ref["paragraphId"])
        elif ref.get("relation") != "support" or not ref.get("verified"):
            return False
        covered.update(ref.get("claimIds") or [])
    if not review or len(pending) != len(review):
        return False
    parts = version.get("paragraphs") or []
    return (review == {p["id"] for p in parts if p.get("pending")}
            and all(len(p["pending"]) == 1 for p in parts if p["id"] in review)
              and any(p.get("claims") for p in parts)
              and all("claims" in p and all(c["id"] in covered for c in p["claims"]) for p in parts))


def links(run, refs):
    """Use the frozen handoff version, never the current contents of the note."""
    return [{"noteId": item["noteId"], "noteVersion": item["noteVersion"],
             "part": item["part"], **desk_scope.location(run, desk_scope.selected(run, item)),
             "paragraphIds": list(dict.fromkeys(r["paragraphId"] for r in refs
                                                if desk_scope.selected(run, r) == desk_scope.selected(run, item)))}
            for item in run["chosen"] if item.get("noteId")]


def delivery_digest(run, version):
    """Tie the copy shown to the author to its source list and decisions."""
    fields = ("number", "baseVersion", "body", "sources", "issues", "review", "pending", "paragraphs")
    record = {field: version.get(field) for field in fields}
    record.update(run=run.get("id"), question=run.get("question"))
    return layer_digest(json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def valid_decision(run, pages, row):
    reason = row["reason"]
    disposition = {"修订": "accept", "暂不采纳": "reject"}.get(row["decision"])
    if not fact_checks.substantive_reason(reason) or fact_checks.disputed_resolution(disposition, reason):
        return False
    return all(pages.get(desk_scope.key(run, int(a), int(n)), "").strip() for a, n in CITE.findall(reason))


def is_objection(item):
    return isinstance(item, dict) and "impact" in item and "check" in item


def objection_state(decision, *, answered):
    return {
        "delivered": True,
        "answered": answered,
        "adopted": True if decision == "修订" else (None if decision == "待核" else False),
        "manuscriptAction": {"修订": "pending", "保留": "retained", "暂不采纳": "none", "待核": "pending"}[decision],
    }


def revisit(items, base, body):
    """Only carry an earlier decision when every paragraph it cited still matches."""
    def by_page(texts):
        index = defaultdict(list)
        for text in texts:
            for key in set(CITE.findall(text)):
                index[key].append(text)
        return index

    previous = by_page(p["text"] for p in base.get("paragraphs", []))
    updated = by_page(_BREAK.split(body))
    rows = []
    for item in items:
        anchors = set(CITE.findall(item["reason"]))
        if item["decision"] == "待核" or (
            anchors and all(previous[key] and previous[key] == updated[key] for key in anchors)
        ):
            rows.append(item)
            continue
        copy = {**item, "decision": "待核", "reason": f"正文已改动，请复核第 {base['number']} 版的处置。"}
        copy.pop("checkedBy", None)
        if is_objection(copy):
            copy.update(objection_state("待核", answered=False))
        rows.append(copy)
    return rows


def review_issues(items, checks, review, *, run, pages, reviewer="作者"):
    """Apply decisions to this version only. A general remark cannot resolve a list."""
    rows = [dict(item) for item in items]
    remaining = [i for i, item in enumerate(items, 1) if item["decision"] == "待核"]
    if review and not checks and len(remaining) == 1 and not is_objection(rows[remaining[0] - 1]):
        checks = [{"index": remaining[0], "decision": "修订", "reason": review}]
    seen = set()
    for change in checks:
        i = change["index"]
        if i in seen or not 1 <= i <= len(rows) or not valid_decision(run, pages, change):
            raise ValueError("请逐项核对问题编号、具体处置理由和获准的出处。")
        seen.add(i)
        rows[i - 1].update(decision=change["decision"], reason=change["reason"].strip(), checkedBy=reviewer)
        if is_objection(rows[i - 1]):
            rows[i - 1].update(objection_state(change["decision"], answered=True))
    return rows
