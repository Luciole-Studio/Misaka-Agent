"""Declarative, bounded arithmetic and table checks. Never import or run a researcher's script."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import statistics
from collections import Counter
from decimal import Decimal
from pathlib import Path

from misaka.core.documents.calculation import parse

VERSION = "1"
MAX_BYTES = 16 * 1024 * 1024
MAX_ROWS = 100_000


def matches(value, expected, tolerance):
    """The literal decimal boundary belongs to the accepted interval."""
    return abs(Decimal(str(value)) - Decimal(str(expected))) <= Decimal(str(tolerance))


def _arithmetic(rule, values):
    if not values:
        raise ValueError("No eligible values.")
    if rule.op in {"difference", "ratio", "growth", "percentage_points"}:
        if len(values) != 2:
            raise ValueError("This calculation needs exactly two values in order.")
        a, b = values
        if rule.op == "difference":
            return float(Decimal(str(a)) - Decimal(str(b)))
        if rule.op == "percentage_points":
            if rule.input_unit is None and (abs(a) > 1 or abs(b) > 1):
                raise ValueError("Specify input_unit for percentage_points before checking this table.")
            scale = 1 if rule.input_unit == "percent" else 100
            return float(scale * (Decimal(str(a)) - Decimal(str(b))))
        if (a if rule.op == "growth" else b) == 0:
            raise ValueError("Zero denominator.")
        return (b / a - 1) * 100 if rule.op == "growth" else a / b
    if rule.op == "convert":
        if len(values) != 1:
            raise ValueError("convert needs one value and a factor.")
        return values[0] * rule.factor
    if rule.op == "stderr":
        return statistics.stdev(values) / math.sqrt(len(values))
    return {"sum": math.fsum, "mean": statistics.fmean, "stddev": statistics.stdev,
            "variance": statistics.variance}[rule.op](values)


def _numeric(text):
    if text.strip().lower() in {"", ".", "n/a", "na", "null"}:
        return None
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("Non-finite input.")
    return number


def _rows(rule, data):
    fields = set(rule.where) | set(rule.required) | set(rule.controls) | set(rule.categorical)
    fields.update(rule.before or {})
    fields.update(rule.after or {})
    fields.add(rule.group or rule.field)
    if rule.closed:
        fields.add(rule.closed.field)
    text = data.decode("utf-8-sig")
    if rule.columns:
        if not fields <= rule.columns.keys():
            raise ValueError("A selected field is absent from the fixed-width layout.")
        spans = {k: slice(a-1, b) for k, (a, b) in rule.columns.items() if k in fields}
        for n, line in enumerate(io.StringIO(text), 1):
            if line.strip():
                yield n, {k: _numeric(line[span]) for k, span in spans.items()}
        return
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    names = next(reader, [])
    if not fields <= set(names) or len(names) != len(set(names)) or len(names) > 256:
        raise ValueError("A selected field is absent or the CSV header is ambiguous.")
    selected = {k: names.index(k) for k in fields}
    for n, row in enumerate(reader, 2):
        if not row:
            continue
        if len(row) != len(names):
            raise ValueError("CSV record does not match its header.")
        yield n, {k: _numeric(row[j]) for k, j in selected.items()}


def _ols(xs, ys):
    """Givens QR fit with an intercept. The reported coefficient is the group indicator."""
    n, k = len(ys), len(xs[0])
    if n <= k:
        raise ValueError("Regression has no residual degrees of freedom.")
    r = [[0.0] * (k + 1) for _ in range(k)]
    for row, y in zip(xs, ys, strict=True):
        v = [*row, y]
        for j in range(k):
            if not v[j]:
                continue
            h = math.hypot(r[j][j], v[j])
            a, b = r[j][j] / h, v[j] / h
            for c in range(j, k + 1):
                r[j][c], v[c] = a * r[j][c] + b * v[c], a * v[c] - b * r[j][c]
    if any(abs(r[j][j]) < 1e-12 * max(1, math.hypot(*(r[i][j] for i in range(j+1)))) for j in range(k)):
        raise ValueError("Rank-deficient regression design.")
    beta = [0.0] * k
    for i in reversed(range(k)):
        beta[i] = (r[i][k] - math.fsum(r[i][j] * beta[j] for j in range(i+1, k))) / r[i][i]
    # Solve R' z = e_group for the sampling variance of the group coefficient.
    z = []
    for i in range(k):
        z.append(((i == 1) - math.fsum(r[j][i] * z[j] for j in range(i))) / r[i][i])
    sse = math.fsum((y - math.sumprod(x, beta))**2 for x, y in zip(xs, ys, strict=True))
    return {"value": beta[1], "se": math.sqrt(sse * math.sumprod(z, z) / (n-k)),
            "se_method": "OLS homoskedastic", "parameters": k, "coefficients": beta}


def _table(rule, data):
    omitted = Counter()
    xs, ys = [], []
    sample = hashlib.sha256()
    closed_count = 0
    for total, (index, row) in enumerate(_rows(rule, data), 1):
        if total > MAX_ROWS:
            raise ValueError("Too many rows for the built-in verifier.")
        if any(row[k] != wanted for k, wanted in rule.where.items()):
            omitted["filter"] += 1
            continue
        if rule.closed and row[rule.closed.field] is None:
            omitted["unknown_closure"] += 1
            continue
        closed = bool(rule.closed and row[rule.closed.field] == rule.closed.equals)
        needed = set(rule.required)
        if closed:
            needed.difference_update(rule.closed.exempt)
        if rule.group:
            needed.update(rule.before)
            if not closed:
                needed.update(rule.after)
            needed.update([rule.group, *rule.controls, *rule.categorical])
        else:
            needed.add(rule.field)
        if any(row[k] is None for k in needed):
            omitted["missing"] += 1
            continue
        sample.update(f"{index}\n".encode("ascii"))
        if not rule.group:
            ys.append(row[rule.field])
            continue
        group = row[rule.group]
        if group not in (0, 1):
            raise ValueError("The group indicator must be zero or one.")
        before = math.fsum(row[k] * weight for k, weight in rule.before.items())
        after = 0 if closed else math.fsum(row[k] * weight for k, weight in rule.after.items())
        closed_count += int(closed)
        ys.append(after - before)
        controls = [row[k] for k in rule.controls]
        indicators = [float(row[k] == val) for k, category in rule.categorical.items() for val in category]
        xs.append([1.0, group, *controls, *indicators])
    summary = {"n": len(ys), "excluded": sum(omitted.values()), "exclusions": dict(omitted),
               "sample_sha256": sample.hexdigest(), "source_sha256": hashlib.sha256(data).hexdigest()}
    if not rule.group:
        return {**summary, "value": _arithmetic(rule, ys)}
    groups = [[y for x, y in zip(xs, ys, strict=True) if x[1] == g] for g in (0, 1)]
    if any(len(g) < 2 for g in groups):
        raise ValueError("Each group needs two or more complete observations.")
    stats = {"mean": statistics.fmean(ys), "sd": statistics.stdev(ys), "closed_n": closed_count,
             "group_n": list(map(len, groups))}
    if rule.op == "ols":
        return {**summary, **stats, **_ols(xs, ys)}
    a, b = groups
    return {**summary, **stats, "value": statistics.fmean(b) - statistics.fmean(a),
            "se": math.sqrt(statistics.variance(a)/len(a) + statistics.variance(b)/len(b)),
            "se_method": "Welch"}


def calculate(spec, path=None):
    """Return the observed statistic, exclusions and input identity. Callers resolve authorized paths."""
    rule = parse(spec)
    try:
        if rule.values:
            result = {"value": _arithmetic(rule, rule.values), "n": len(rule.values), "excluded": 0}
        else:
            if path is None:
                raise ValueError("A numeric file is required for this calculation.")
            with Path(path).open("rb") as f:
                data = f.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("Source exceeds the built-in verifier's byte limit.")
            result = _table(rule, data)
        # Catch non-finite intermediate results before they can be mistaken for a match.
        json.dumps(result, allow_nan=False)
    except (OverflowError, csv.Error, ZeroDivisionError) as error:
        raise ValueError("Numeric input cannot be checked by the built-in verifier.") from error
    return {"algorithm": f"{rule.op}/{VERSION}", **result}
