"""Conservative checks on literal numerical statements and preserved table cells."""

from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal

_VALUE = r"[+\-−]?\d{1,15}(?:\.\d{1,15})?"
_SUBTRACTION = re.compile(
    rf"(?<![\d.])({_VALUE})\s*[%％]\s*[-−]\s*({_VALUE})\s*[%％]\s*[=＝]\s*"
    rf"({_VALUE})\s*(?:个?百分点|percentage points?|pp\b)",
    re.IGNORECASE,
)
_PRECISION = re.compile(
    rf"({_VALUE})\s*[(（,，]\s*(?:刊出|刊载|原文|报告|published|reported)(?:值|为)?[:： ]*({_VALUE})",
    re.IGNORECASE,
)
_EXACT = re.compile(
    r"(?<!不)(?<!未)(?:逐位|完全)(?:一致|吻合|相同|复现)|exactly match", re.IGNORECASE
)
_PAGES = re.compile(r"(?<!\d)(\d{1,5})\s*[-–—]\s*(\d{1,5})(?!\d)")
_NUM = re.compile(_VALUE)


def _decimal(value):
    return Decimal(value.replace("−", "-"))


def contradictions(text):
    """Evaluate explicit equalities only. A range or a qualitative comparison is not an equation."""
    for index, row in enumerate(text.splitlines(), 1):
        for match in _SUBTRACTION.finditer(row):
            a, b, printed = map(_decimal, match.groups())
            if a - b != printed:
                yield (
                    "percentage_sign",
                    f"Line {index}: recheck the percentage-point subtraction and sign.",
                )
        for sentence in re.split(r"[。；;]", row):
            for match in _PRECISION.finditer(sentence):
                a, b = map(_decimal, match.groups())
                if a == b:
                    continue
                prefix = sentence[max(0, match.start() - 50) : match.start()]
                suffix = sentence[match.end() : match.end() + 22]
                if _EXACT.search(prefix) or _EXACT.search(
                    re.split(r"[,，、]", suffix)[0]
                ):
                    yield (
                        "precision",
                        f"Line {index}: the reported and recalculated figures differ at the stated precision.",
                    )


def _rows(text):
    """Bind each named row to its ordered cells. Ambiguous labels are left for review."""
    result = defaultdict(list)
    for line in text.splitlines():
        if not line.strip().startswith("|"):
            continue
        label, *values = (s.strip() for s in line.strip().strip("|").split("|"))
        cells = tuple(
            tuple(_decimal(x) for x in _NUM.findall(value)) for value in values
        )
        if label and any(cells):
            result[label].append(cells)
    return {name: items[0] for name, items in result.items() if len(items) == 1}


def shifted_rows(original, candidate):
    before, after = _rows(original), _rows(candidate)
    names = before.keys() & after.keys()
    changed = {name for name in names if before[name] != after[name]}
    return sorted(
        name
        for name in changed
        if after[name] in {before[other] for other in changed - {name}}
    )


def _citations(text):
    by_file = defaultdict(set)
    for line in text.splitlines():
        paths = re.findall(
            r"sources/[^\s|<>#]+?\.(?:txt|pdf|html|md)\b", line, re.IGNORECASE
        )
        pages = {(a, b) for a, b in _PAGES.findall(line) if int(a) <= int(b)}
        if len(paths) == 1 and len(pages) == 1:
            by_file[paths[0]].update(pages)
    return {k: next(iter(v)) for k, v in by_file.items() if len(v) == 1}


def transferred_ranges(original, candidate):
    before, after = _citations(original), _citations(candidate)
    return sorted(
        k
        for k in before.keys() & after.keys()
        if before[k] != after[k] and after[k] in before.values()
    )


def _labeled_values(text):
    pairs = defaultdict(set)
    for part in re.split(r"[,，;；。|\n]", text):
        match = re.search(
            rf"([^\d,.，；\x60=]{{1,35}}?)\s*[=:：]?\s*\x60?({_VALUE})\x60?(?![\d.])",
            part,
        )
        if match and (label := match[1].strip().casefold()):
            pairs[label].add(_decimal(match[2]))
    return {key: next(iter(v)) for key, v in pairs.items() if len(v) == 1}


def shifted_labels(before, after):
    original, current = map(_labeled_values, (before, after))
    changed = {
        key for key in original.keys() & current if original[key] != current[key]
    }
    return any(
        current[a] == original[b] and current[b] == original[a]
        for a in changed
        for b in changed
        if a != b
    )


def substantive_reason(reason):
    """A status acknowledgement does not explain a decision."""
    return bool(reason.strip() and not re.fullmatch(
        r"(?i)(done|ok|todo|已处理|已修改|已修订|同意|采纳|驳回|已答复|具体理由及页码)[。.！!]*",
        reason.strip(),
    ))


def disputed_resolution(decision, reason):
    if decision == "accept":
        return bool(
            re.search(
                r"^(?:驳回|拒绝|不采纳|不同意|reject\b|decline\b)",
                reason.strip(),
                re.IGNORECASE,
            )
        )
    if decision == "reject":
        return bool(
            re.search(
                r"^(?:采纳|接受该|同意该|accept\b)", reason.strip(), re.IGNORECASE
            )
        )
    return False


def numerical_disagreement(text, calculations):
    """Only bind an explicit standalone reported statistic to an unambiguous row calculation."""
    live = [
        c
        for c in calculations
        if c.get("basis") == "source_rows"
        and c.get("status") in {"matched", "computed"}
    ]
    if len(live) != 1:
        return False
    record = live[0]
    op = record.get("specification", {}).get("op")
    label = {
        "mean": r"(?:均值|平均值|mean)",
        "sum": r"(?:合计|总数|sum)",
        "did": r"(?:双差|双重差分|difference-in-differences)",
        "ols": r"(?:主回归系数|main coefficient)",
    }.get(op)
    result = record["result"]
    if not label or "value" not in result:
        return False
    matches = re.findall(
        rf"{label}\s*(?:是|为|=|:|：)?\s*({_VALUE})", text, re.IGNORECASE
    )
    if len(matches) != 1:
        return False
    printed = _decimal(matches[0])
    rounded = Decimal(1).scaleb(printed.as_tuple().exponent) / 2
    value = Decimal(str(result["value"]))
    if abs(printed - value) > max(rounded, Decimal(str(record.get("tolerance") or 0))):
        return True
    n = re.findall(r"(?<!\w)n\s*=\s*(\d+)", text, re.IGNORECASE)
    return bool(
        len(n) == 1 and result.get("n") is not None and int(n[0]) != result["n"]
    )
