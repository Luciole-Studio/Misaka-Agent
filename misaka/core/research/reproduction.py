"""Recover bounded calculations from a submitted report when declarative rules are incomplete.

Only the candidate's own table cells and explicit expressions are eligible. Labels, signed
values, denominators, sample counts and input editions must survive a fresh local check.
The resulting rows remain conditional on the stated scope. Never evaluate submitted code.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from statistics import fmean

from misaka.core.documents import index as corpus
from misaka.core.research import bundle, drafts, recompute
from misaka.core.research.adjudication import Reproduction
from misaka.core.research.locators import source_path

_SIGNED = r"[+−-]?\d{1,15}(?:\.\d{1,12})?"
_FIELD = r"[a-zA-Z_][a-zA-Z_0-9]{0,63}"
_TRANSLATE = str.maketrans("−％", "-%")


@dataclass(frozen=True)
class _Source:
    path: str
    sha: str
    text: str


def _inputs(run, body, checks):
    """Restrict reads to pinned, explicitly cited local originals, including old corpus references."""
    cited = set(bundle.locators_in(body))
    pinned = checks.get("reproduction_sources", {})
    indexed = dict(re.findall(r"(?m)^(sources/[^\r\n]+?) \[([0-9a-f]{12})\] \d+ 页\s*$", run["question"]))
    remaining = recompute.MAX_BYTES
    seen = set()
    for record in checks["sources"]:
        path, sha = record.get("path"), record.get("sha256")
        if (not path or not sha or record["status"] != "located" or path in seen
                or not path.startswith("sources/") or record.get("ocr")
                or Path(path).suffix.lower() not in {".txt", ".dat", ".tsv", ".csv", ".md"}
                or not {path, record["locator"]} & cited):
            continue
        seen.add(path)
        try:
            real = source_path(path, run["workspace"])
            if not real:
                continue
            if pinned.get(path) != sha:
                # Some old runs list the codebook only in the approved document index.
                doc = indexed.get(path)
                if not doc or not sha.startswith(doc):
                    continue
                meta = corpus.doc_row(doc, workspace=run["workspace"])
                if not meta or meta["sha256"] != sha or source_path("doc:" + doc, run["workspace"]) != real:
                    continue
            with Path(real).open("rb") as stream:
                data = stream.read(remaining + 1)
            if len(data) > remaining:
                break
            remaining -= len(data)
            if hashlib.sha256(data).hexdigest() == sha:
                yield _Source(path, sha, data.decode("utf-8-sig"))
        except (OSError, UnicodeError, ValueError, KeyError):
            continue


def _matches(printed, value):
    """Check rounding at the precision actually used in this cell."""
    if not re.fullmatch(_SIGNED, printed):
        return False
    number = Decimal(printed.translate(_TRANSLATE))
    return abs(number - Decimal(str(value))) <= Decimal(1).scaleb(number.as_tuple().exponent) / 2


def _compact(text):
    return "".join(text.split()).translate(_TRANSLATE)


def _tables(lines):
    header, rows = [], []
    for n, line in enumerate([*lines, ""], 1):
        if line.strip().startswith("|") and line.strip().endswith("|"):
            cols = [s.strip().strip("*") for s in line.strip()[1:-1].split("|")]
            if not header:
                header = cols
            elif len(cols) == len(header) and any(re.search(r"\d", c) for c in cols):
                rows.append((n, cols))
        elif header:
            if rows:
                yield header, rows
            header, rows = [], []


def _rate_source(files, year, label, numerator, denominator, printed):
    """Require a printed percentage, its labeled numerator and its own total in one edition."""
    if not 0 < numerator <= denominator or not _matches(printed, 100 * numerator / denominator):
        return
    key = _compact(label)
    found = []
    for source in files:
        if year + "年" not in _compact(source.text):
            continue
        count = total = None
        for n, raw in enumerate(source.text.splitlines(), 1):
            line = _compact(raw)
            if (re.search(re.escape(key) + rf"[^\d+\-]{{0,16}}{numerator}(?!\d)", line)
                    and re.search(r"(?<![+\-.\d])" + re.escape(printed) + r"(?:%|\||$)", line)):
                count = n
            if re.search(rf"(?:共|合计|总计|总数|总量|分母)(?:为|[|:：])?{denominator}(?![.\d])", line):
                total = n
        if count and total:
            found.append((source, f"L{count}、L{total}"))
    if len(found) == 1:
        return found[0]


def _rates(digest, files, tables):
    for header, rows in tables:
        names = ["年份", "指标|门槛|类别|组别", "分子", "分母", r"(?:比重|比例|占比).*[%％]", r"百分点.*(?:差|变化)"]
        fields = [next((i for i, h in enumerate(header) if re.search(p, h)), None) for p in names]
        if None in fields or len(set(fields)) != len(fields):
            continue
        groups = defaultdict(list)
        scopes = []
        for number, row in rows:
            year, label, num, den, rate, change = [row[i] for i in fields]
            total = re.match(r"(?:同上\s*)?(\d{1,15})(?![.\d])", den)
            if (not re.fullmatch(r"\d{4}", year) or not re.fullmatch(r"\d{1,15}", num)
                    or not total or not re.fullmatch(r"[\w\s\-—+]{1,36}", label)):
                continue
            numerator, denominator = int(num), int(total[1])
            ref = _rate_source(files, year, label, numerator, denominator, rate)
            if ref:
                groups[label].append((number, year, numerator, denominator, change, *ref))
                scopes.extend(re.findall(r'["“]([^"”\n]{2,100})["”]', den))
        for label, periods in groups.items():
            if len(periods) != 2 or periods[0][1] >= periods[1][1]:
                continue
            (_, a, n0, d0, _, first, loc0), (line, b, n1, d1, shown, second, loc1) = periods
            if first.path == second.path or not re.fullmatch(_SIGNED, shown):
                continue
            common = [s for s in scopes if _compact(s) in _compact(first.text) and _compact(s) in _compact(second.text)]
            if not common:
                continue
            result = (n1 / d1 - n0 / d0) * 100
            note = f"{max(common, key=len)}，{a} 年 {n0}/{d0}（{loc0}），{b} 年 {n1}/{d1}（{loc1}），后期减前期"
            yield Reproduction(digest, line, shown, result, label + "比重变化", "个百分点", note,
                               {first.path: first.sha, second.path: second.sha})


def _percentage_rows(source):
    """Retain row and column identity across a multi-line, pipe-delimited percentage header."""
    headers = None
    for n, line in enumerate(source.text.splitlines(), 1):
        text = _compact(line)
        if not text:
            continue
        if re.fullmatch(r"单位[:：]%", text):
            headers = []
            continue
        if headers is None:
            continue
        cells = text.strip("|").split("|")
        values = cells[1:]
        if values and all(re.fullmatch(_SIGNED, v) for v in values):
            if len(headers) >= len(values) + 1:
                yield cells[0], n, list(zip(headers[-len(values):], values, strict=True))
        elif len(headers) < 80 and not any(re.fullmatch(_SIGNED, s) for s in cells) and len(text) <= 240:
            headers.extend(c.removeprefix("其中：") for c in cells)
        else:
            headers = None


def _contrasts(digest, files, lines):
    comparison = re.compile(r"([\w]{1,24})减([\w]{1,24})[:：]")
    expression = re.compile(rf"([\w+]{{1,30}}?)\s*(?:高|低)?\s*({_SIGNED})%?\s*-\s*({_SIGNED})%?\s*[=＝]\s*"
                            rf"({_SIGNED})\s*个?百分点")
    for source in files:
        rows = defaultdict(list)
        for name, n, cells in _percentage_rows(source):
            rows[name].append((n, cells))
        if not rows:
            continue
        for line, raw in enumerate(lines, 1):
            text = raw.replace("*", "").translate(_TRANSLATE)
            names = comparison.search(text)
            if not names:
                continue
            left, right = names.groups()
            if len(rows[left]) != 1 or len(rows[right]) != 1 or left == right:
                continue
            (i, x), (j, y) = rows[left][0], rows[right][0]
            for label, a, b, shown in expression.findall(text[names.end():]):
                if len(x) != len(y):
                    continue
                label = re.sub(r"^(\d+)\+$", r"\1岁及以上", label)
                if not any(col == other == label and (v, w) == (a, b)
                           for (col, v), (other, w) in zip(x, y, strict=True)):
                    continue
                periods = {year for row in lines if left in row and right in row and a in row and b in row
                           for year in re.findall(r"(\d{4})\s*年", row) if year + "年" in source.text}
                when = next(iter(periods)) + " 年，" if len(periods) == 1 else ""
                note = f"{when}{left} {a}%（L{i}）减{right} {b}%（L{j}），仅作同表比较，不能据此判断两地的历年趋势"
                yield Reproduction(digest, line, shown, float(Decimal(a) - Decimal(b)), label + "比重差",
                                   "个百分点", note, {source.path: source.sha})


def _formula(body):
    """Parse a literal weighted sum. A later, conflicting definition makes the measure ambiguous."""
    found = set()
    for raw in body.splitlines():
        declared = re.fullmatch(r"([A-Za-z][\w]{0,31})\s*[=＝]\s*(.{1,256})", raw.strip().strip("`"))
        if not declared:
            declared = re.search(r"([\u4e00-\u9fff]{1,16})等于\s*`([^`]{1,256})`", raw)
        if not declared:
            continue
        name, weight = declared.groups()
        parts = [re.fullmatch(rf"(?:(\d{{1,3}}(?:\.\d{{1,6}})?)\s*[*×·]\s*)?({_FIELD})", term.strip())
                 for term in weight.split("+")]
        if not (2 <= len(parts) <= 16 and all(parts)):
            continue
        terms = tuple(sorted((part[2], float(part[1] or 1)) for part in parts))
        if len(dict(terms)) == len(terms):
            found.add((name, terms))
    # A report may repeat the same definition separately for each wave. Collapse
    # those lines only when both the weights and the column mapping agree.
    for name, terms in sorted(found):
        first = (name + "1", terms)
        second = (name + "2", tuple((key + "2", w) for key, w in terms))
        if first in found and second in found:
            found.difference_update((first, second))
    if len(found) == 1:
        return found.pop()


def _dictionary(source):
    layout = {}
    group = []
    for line in source.text.splitlines():
        row = re.fullmatch(rf"\s*({_FIELD})\s+(\d{{1,5}})\s+(\d{{1,5}})(.*)", line)
        if not row:
            continue
        field, start, end, description = row.groups()
        if field in layout or not 1 <= int(start) <= int(end) <= 65536:
            return
        layout[field] = (int(start) - 1, int(end))
        labels = re.search(r"\b1\s+if\s+([A-Za-z]+)\s*;\s*0\s+if\s+([A-Za-z]+)\s*$", description, re.IGNORECASE)
        if labels:
            group.append((field, labels[1].upper(), labels[2].upper()))
    if len(group) == 1 and len(layout) <= 256:
        return layout, group[0]


def _panel_rows(table, raw, layout, group, weights):
    """When a fixed-width parent is cited, the entire delimited file must agree with it."""
    lines = table.text.splitlines()
    if not 2 <= len(lines) <= recompute.MAX_ROWS + 1:
        raise ValueError("Missing or oversized panel.")
    fields = lines[0].split("\t")
    if len(set(fields)) != len(fields) or set(fields) != set(layout):
        raise ValueError("Ambiguous or missing columns.")
    source = raw.text.splitlines() if raw else None
    if source is not None and len(source) != len(lines) - 1:
        raise ValueError("Derived record count changed.")
    measures = {key for key, _ in weights}
    if not (measures | {key + "2" for key in measures}) <= set(fields):
        raise ValueError("Unpaired outcome columns.")
    groups = {0: [], 1: []}
    for i, line in enumerate(lines[1:]):
        values = line.split("\t")
        if source is not None and values != [source[i][slice(*layout[k])].strip() for k in fields]:
            raise ValueError("Derived fields differ from the fixed-width parent.")
        row = dict(zip(fields, values, strict=True))
        indicator = recompute._numeric(row[group])
        if indicator not in groups:
            raise ValueError("Missing or unknown group.")
        waves = []
        for suffix in ("", "2"):
            entries = [(recompute._numeric(row[key + suffix]), weight) for key, weight in weights]
            waves.append(None if any(n is None for n, _ in entries) else sum(n * w for n, w in entries))
        groups[indicator].append(waves)
    return groups


def _summary(rows, paired):
    if paired:
        rows = [pair for pair in rows if None not in pair]
    before = [x for x, _ in rows if x is not None]
    after = [y for _, y in rows if y is not None]
    if min(len(before), len(after)) < 2:
        raise ValueError("Insufficient sample.")
    return (len(before), len(after)), (fmean(before), fmean(after)), fmean(after) - fmean(before)


def _reported_changes(lines, tables, paired, labels, samples):
    control, treatment = labels
    for header, rows in tables:
        if len(header) != 6 or _compact(header[-1]) not in {
                f"差分{treatment}-{control}", f"差中差{treatment}-{control}", f"DiD{treatment}-{control}"}:
            continue
        if not (header[1].startswith(control) and header[3].startswith(treatment)):
            continue
        for n, row in rows:
            if not re.search(r"两期均有效|平衡样本|配对" if paired else r"各期.*可用|分期可用", row[0]):
                continue
            if any(row[2 + g * 2] != (str(counts[0]) if paired else f"{counts[0]}/{counts[1]}")
                   or not _matches(row[1 + g * 2], change)
                   for g, (counts, _, change) in enumerate(samples)):
                continue
            yield n, row[-1]
        return
    # For prose, require a complete pair of before/after means and sample sizes
    # from the same paragraph. Numbers appearing only as citations are insufficient.
    for n, line in enumerate(lines, 1):
        text = line.replace("*", "")
        if not re.search(r"各自.*可得观测|各期.*可用", text):
            continue
        if paired:
            match = re.search(rf"(?:交集|配对|两期均有效)[^。]{{0,90}}?复算\s*({_SIGNED})", text)
        else:
            match = re.search(rf"差中差\s*({_SIGNED})", text)
        if match:
            yield n, match[1]


def _means_confirmed(line, samples):
    pairs = re.findall(rf"({_SIGNED})[（(][^（）()]{{0,55}}?n=(\d+)[）)]\s*→\s*({_SIGNED})[（(][^（）()]{{0,55}}?n=(\d+)[）)]", line)
    if len(pairs) != 2:
        return False
    return all((int(n0), int(n1)) == counts and _matches(a, means[0]) and _matches(b, means[1])
               for (a, n0, b, n1), (counts, means, _) in zip(pairs, reversed(samples), strict=True))


def _panel(digest, body, files, lines, tables):
    formula = _formula(body)
    if not formula:
        return
    unit, weights = formula
    if unit in {"FTE", "全时当量", "全职当量"} and "店" in body:
        unit = "全时当量/店"
    matrices = [s for s in files if "\t" in s.text.partition("\n")[0]]
    books = [(s, mapping) for s in files if (mapping := _dictionary(s))]
    parents = [s for s in files if s.path.lower().endswith(".dat")]
    if len(matrices) != 1 or len(books) != 1 or len(parents) > 1:
        return
    required = {path.split("#")[0] for path in bundle.locators_in(body)
                if path.startswith("sources/") and path.split("#")[0].lower().endswith(".dat")}
    if required and required != {s.path for s in parents}:
        return
    table, (book, (layout, group)) = matrices[0], books[0]
    field, treatment, control = group
    raw = parents[0] if parents else None
    sources = {s.path: s.sha for s in (table, book, raw) if s}
    expression = " + ".join(k if weight == 1 else f"{weight:g} × {k}" for k, weight in weights)
    try:
        data = _panel_rows(table, raw, layout, field, weights)
        for paired in (False, True):
            samples = [_summary(data[g], paired) for g in (0, 1)]
            result = samples[1][2] - samples[0][2]
            labels = [control, treatment]
            for line, shown in _reported_changes(lines, tables, paired, labels, samples):
                if (not lines[line-1].lstrip().startswith("|")
                        and not _means_confirmed(lines[line-1], [_summary(data[g], False) for g in (0, 1)])):
                    continue
                count = sum(sample[0][0] for sample in samples)
                opening = (f"{count} 家配对" if "店" in unit else f"{count} 条配对") if paired else "各期分别取有效记录"
                note = [opening, f"{field}=1 为 {treatment}，{field}=0 为 {control}",
                        expression + "，第二期使用同名后缀 2 列，缺项剔除、原始零值保留"]
                for label, (sizes, means, change) in zip(labels, samples, strict=True):
                    note.append(f"{label} {sizes[0]} 条均值 {means[0]:.4f} → {sizes[1]} 条均值 {means[1]:.4f}"
                                f"（变化 {change:+.4f}）")
                if raw:
                    note.append(f"已按码本逐字段核对定宽原件的 {sum(map(len, data.values()))} 行、{len(layout)} 列")
                else:
                    note.append("仅按所引分列表核算，未与定宽原件比对")
                yield Reproduction(digest, line, shown, result, f"{field} 两期变化差（{treatment} 减 {control}）",
                                   unit, "。".join(note), sources)
    except (ValueError, ArithmeticError):
        return


def recover(run, body, checks):
    """Keep only reproducible subresults. An unsupported format remains a documented gap."""
    lines = body.splitlines()
    files = list(_inputs(run, body, checks))
    if not files:
        return []
    tables = list(_tables(lines))
    digest = drafts.digest(body)
    recovered = []
    for rows in (_rates(digest, files, tables), _contrasts(digest, files, lines),
                 _panel(digest, body, files, lines, tables)):
        for row in rows:
            if row.supported(body, checks):
                recovered.append(row)
    return recovered
