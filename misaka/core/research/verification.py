"""Read-only verification of research evidence, declared arithmetic and saved reports."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from misaka.core.documents import index as corpus
from misaka.core.documents.line_ranges import line_ranges, split_lines
from misaka.core.platform import tasks
from misaka.core.research import bundle, ledger, recompute, runs
from misaka.core.research.locators import (
    DOC_LOCATOR,
    scope_paths,
    source_path,
)
from misaka.utils.paths import posix_relpath

_SIGNS = str.maketrans("−－＋", "--+")
_NUMERIC_TOKEN = re.compile(r"(?<![\w./])[-+−]?\d+(?:[.,]\d+)*[%％]?(?![a-zA-Z])", re.ASCII)


def _numeric_tokens(text):
    return {
        n.replace("−", "-").replace("％", "%")
        for n in _NUMERIC_TOKEN.findall(str(text or ""))
    }


def _supported_claim_record(fid, row, allowed, desk_page):
    """Build a conservative textual-analysis recovery record, or None if ineligible."""
    if allowed is not None:
        return None
    claim_type = row.get("claim_type")
    if claim_type not in {"fact", "interpretation", "inference"}:
        return None
    if row.get("calculation") or row.get("author_reported") or row.get("risks"):
        return None
    if row.get("verification_status") != "located":
        return None
    text = " ".join(str(row.get("text") or "").split())
    if not text or len(text) > 600:
        return None
    refs = row.get("claims") or []
    if not refs:
        return None
    evidence = []
    quote_numbers = set()
    for ref in refs:
        if ref.get("check") != "located":
            return None
        page = desk_page(ref) if ref.get("path") == "sources.md" else None
        if not page and not _original(ref):
            return None
        quote = " ".join(str(ref.get("quote") or "").split())
        if not quote or len(quote) > 480:
            return None
        if ref.get("doc_id") and re.search(r"\d", quote):
            return None
        quote_numbers.update(_numeric_tokens(quote))
        evidence.append({
            "locator": ref["locator"],
            "path": ref["path"],
            "sha256": ref["sha256"],
            "quote": quote,
            "match": corpus.MATCH_LITERAL,
            "kana_folded": False,
            **({"desk_page": page} if page else {}),
        })
    text_numbers = _numeric_tokens(text)
    if text_numbers and not text_numbers <= quote_numbers:
        return None
    # A card's "fact" label cannot establish entailment from a matching quotation.
    if claim_type == "fact" and text not in {item["quote"] for item in evidence}:
        return None
    return {
        "finding_id": fid,
        "claim_type": claim_type,
        "support_kind": "quoted_fact" if claim_type == "fact" else "interpretation",
        "text": text,
        "evidence": evidence,
    }


def _whole_numbers(text, quote):
    """Reject slices which remove a numeric sign, decimal, digit or percent suffix."""
    if not re.search(r"\d", quote):
        return True
    text = text.replace("\r\n", "\n").replace("\r", "\n").translate(_SIGNS)
    quote = quote.strip().replace("\r\n", "\n").replace("\r", "\n").translate(_SIGNS)
    left = r"(?<![\d.,+−–—\-])" if quote[:1].isdigit() else ""
    right = r"(?!\d|[.,]\d|\s*[%％])" if quote[-1:].isdigit() else ""
    for match in re.finditer(left + re.escape(quote) + right, text):
        if left and re.search(r"[+−–—\-]\s*$", text[max(0, match.start()-16):match.start()]):
            continue
        return True
    return False


KANA_FOLDED = "located_kana_folded"


def _one_line(text, limit=160):
    """One clipped line of raw source wording for an issue message."""
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _text_location(path, locator, quote):
    """Keep file line numbers independent of printed and indexed pages.

    Returns ``"located"`` when the quotation matches the file's own kana script (after the
    extraction-artefact normalisation: line-break hyphens, soft hyphens, NFKC, whitespace) and
    ``"located_kana_folded"`` when it matches only after katakana is folded onto hiragana. The
    other states -- ``"lines_exist"``, ``"unavailable"``, ``"quote_mismatch"``,
    ``"invalid_lines"`` -- are unchanged. A folded match is a located source, never a verbatim one.
    """
    spans = line_ranges(locator)
    if not spans and not quote.strip():
        return None
    if path.suffix.lower() not in {".csv", ".tsv", ".dat", ".txt", ".md", ".rst", ".json", ".html"}:
        return "unavailable"
    if any(a > b for a, b in spans):
        return "invalid_lines"
    try:
        with path.open("rb") as stream:
            data = stream.read(recompute.MAX_BYTES + 1)
        if len(data) > recompute.MAX_BYTES:
            return "unavailable"
        text = data.decode("utf-8-sig")
    except (OSError, UnicodeError):
        return "unavailable"
    if spans:
        lines = text.splitlines()
        if any(end > len(lines) for _, end in spans):
            return "invalid_lines"
    if not quote.strip():
        return "lines_exist"
    for fold in (False, True):
        for keep in (False, True):
            needle = corpus.normalize_for_quote_match(quote, keep, fold_kana=fold)
            segments = ("\n".join(lines[a-1:b]) for a, b in spans) if spans else (text,)
            for part in segments:
                if needle and needle in corpus.normalize_for_quote_match(part, keep, fold_kana=fold):
                    if _whole_numbers(part, quote):
                        return KANA_FOLDED if fold else "located"
                    # A normalized OCR or partial-number match cannot prove the signed operands.
                    return "unavailable"
    return "quote_mismatch"


def _excerpt_lines(path):
    """Read only the selected local excerpts, after checking the card's file scope."""
    if not path or Path(path).name != "sources.md":
        return None
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(recompute.MAX_BYTES + 1)
        if len(raw) > recompute.MAX_BYTES:
            return None
        return raw.decode("utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return None


def _unique_excerpt(lines, quote):
    """A line number requires one literal occurrence, including overlapping matches."""
    quote = quote.strip()
    if not quote:
        return ""
    found = ""
    for n, line in enumerate(lines, 1):
        start = line.find(quote)
        if start < 0:
            continue
        if found or line.find(quote, start + 1) >= 0 or not _whole_numbers(line, quote):
            return ""
        found = f"sources.md#L{n}-L{n}"
    return found


def _line_hint(path, quote):
    """Never silently move an explicitly given citation to another line."""
    lines = _excerpt_lines(path) if quote.strip() else None
    if lines is None:
        return ""
    if locator := _unique_excerpt(lines, quote):
        return f" Exact text found on {locator}. Verify its source label before resubmitting."
    return f" The file has {len(lines)} lines. No unique exact line match."


def check_note(workspace, items, allowed, *, unresolved=None):
    """Validate the batch, then fill missing line numbers on its scoped card receipts."""
    errors = []
    inferred = []
    uncertain = []
    excerpts = {}
    for index, item in enumerate(items):
        field = f"findings[{index}]"
        location = item.get("source_file")
        if location and re.search(r"[,、，;；]\s*(?:sources/|doc:)", location):
            errors.append(f"{field}.source_file accepts one path. Submit each quoted source as a fact and "
                          "list its exact locator in calculation.operand_sources in the order of values.")
            continue
        if (location and not location.startswith(("http://","https://","doc:"))
                and (item.get("quote") or line_ranges(location))):
            try:
                filename = source_path(location, workspace, allowed=allowed)
            except (OSError, ValueError):
                filename = None
            if (location == "sources.md" and item.get("quote", "").strip()
                    and not item.get("doc_id") and not item.get("calculation")):
                if filename not in excerpts:
                    excerpts[filename] = _excerpt_lines(filename)
                lines = excerpts[filename]
                if lines is None:
                    errors.append(f"{field} sources.md unavailable for this card.")
                elif locator := _unique_excerpt(lines, item["quote"]):
                    inferred.append((item, locator))
                elif unresolved is not None and not item.get("supersedes"):
                    uncertain.append(index)
                else:
                    errors.append(f"{field} No unique exact line match. Provide a verbatim quotation "
                                  "with complete numbers or specify the exact sources.md#Lstart-Lend.")
            elif filename:
                status = _text_location(Path(filename), location, item.get("quote", ""))
                if status in {"invalid_lines","quote_mismatch"}:
                    hint = _line_hint(Path(filename), item.get("quote") or "")
                    errors.append(f"{field} {status}.{hint} Check the exact #L range and quote. "
                                  "For paraphrases keep the precise locator and omit quote.")
        if item.get("calculation"):
            spec = recompute.parse(item["calculation"])
            if not spec.values and location and line_ranges(location):
                errors.append(f"{field} use the full table path and express sample exclusions as filters.")
            if spec.values and spec.expected is not None and not item.get("author_reported"):
                try:
                    observed = recompute.calculate(item["calculation"])["value"]
                except (ArithmeticError, ValueError) as exc:
                    errors.append(f"{field} cannot compute the supplied values: {exc}")
                else:
                    if not recompute.matches(observed, spec.expected, spec.tolerance):
                        errors.append(f"{field} supplied operation gives {observed:.12g}. Check operands, units and sign. "
                                      "Use author_reported=true only to retain an actual source disagreement.")
    if errors:
        raise ValueError("No declarations from this call were recorded. Correct the affected items or record the "
                         "unresolved points under uncertain. " + " ".join(errors[:10]))
    for item, locator in inferred:
        item["source_file"] = locator
    for index in uncertain:
        item = items[index]
        unresolved.append(f"引文待定位（未核实） {item.get('text', '')} — {item['quote']}")
    for index in reversed(uncertain):
        items.pop(index)


def _source_file(ref):
    """A located project source file, pinned to its original edition and not read by OCR."""
    path = ref.get("path") or ""
    return (path.startswith("sources/") and ref.get("status") == "located"
            and ref.get("evidence_sha") and not ref.get("ocr"))


def _original(ref):
    # A model-authored intermediate deliverable may quote an error later withdrawn. A quote that
    # matched only after kana folding is not the page's verbatim wording: it is never an original
    # excerpt or a source read back for reproduction. It is still a located source (see _basis).
    return (_source_file(ref)
            and ref.get("check") not in {"quote_mismatch", "invalid_lines", "unavailable", KANA_FOLDED})


def _operand_locator(calc, refs):
    """Check literal signed operands in one located quotation. This does not certify interpretation."""
    from collections import Counter
    from decimal import Decimal

    spec = calc.get("specification", {})
    values = spec.get("values", ())
    if not values or spec.get("op") == "convert":
        return None
    wanted = Counter(Decimal(str(v)) for v in values)
    for ref in refs:
        if not _original(ref) or ref.get("check") != "located":
            continue
        text = ref["quote"].translate(_SIGNS)
        if ref.get("doc_id") or re.search(r"\d[,，]\d|[‑–—]\s*\d|[+-]\s+\d|\d[eE][+-]?\d", text):
            continue
        tokens = re.findall(r"(?<![+.\d-])([+-]?\d+(?:\.\d+)?)(?:\s*([%％]))?(?!\d)", text)
        percent = spec.get("input_unit") == "percent"
        tokens = [(v, suffix) for v, suffix in tokens if bool(suffix) == percent]
        if not wanted - Counter(Decimal(v) for v, _ in tokens):
            return ref["locator"]
    return None


def _operand_sources(calc, row, quotes, check):
    """Use explicit original references on the same card. Never search other cards by value."""
    spec = calc["specification"]
    if spec["op"] == "difference" and row.get("unit") in {"percentage_points", "百分点", "个百分点"}:
        # A difference between two literal percentages preserves their displayed scale.
        spec = {**spec, "input_unit": "percent"}
        calc["output_unit"] = "percentage_points"
    sources = spec.get("operand_sources")
    if not sources:
        single = _operand_locator({"specification": spec}, row["claims"])
        return [single] if single else []
    grouped = {}
    for locator, value in zip(sources, spec["values"], strict=True):
        grouped.setdefault(locator, []).append(value)
    for loc, values in grouped.items():
        name, span = split_lines(loc)
        refs = []
        for ref in quotes.get((row["task_id"], name), ()):
            if ref["locator"] == loc:
                refs.append(ref)
                continue
            if not span or not _original(ref) or ref.get("check") != "located":
                continue
            # A narrower reference must still contain the entire signed quotation.
            allowed = line_ranges(ref["locator"])
            if allowed and not all(any(lo <= a <= b <= hi for lo, hi in allowed)
                                   for a, b in line_ranges(loc)):
                continue
            sub = check.source(loc, claim=ref, allowed=check.allowed(row["task_id"]))
            if sub.get("sha256") == ref["evidence_sha"] and sub.get("check") == "located":
                refs.append({**ref, **sub})
        partial = {"specification": {**spec, "values": values}}
        if not _operand_locator(partial, refs):
            return []
    return sources


def _basis(record):
    calc = record.get("calculation")
    refs = record["claims"]
    if any(r["status"] == "changed" or r.get("check") in {"quote_mismatch", "invalid_lines"} for r in refs):
        return "disputed"
    if any(r["status"] != "located" or r.get("check") == "unavailable" for r in refs):
        return "insufficient"
    if calc and calc["status"] == "mismatch":
        return "disputed"
    if calc and calc["status"] == "insufficient":
        return "insufficient"
    if calc and calc["status"] == "matched" and calc.get("basis") == "source_rows":
        return "reproduced"
    if record.get("author_reported") and refs:
        return "author_reported"
    if calc:
        return "computed"
    return "located" if refs else "insufficient"


def _supports_correction(row):
    if row["verification_status"] in {"insufficient", "disputed"}:
        return False
    if not all(x.get("evidence_sha") for x in row["claims"]):
        return False
    calc = row.get("calculation") or {}
    if calc.get("basis") == "declared_operands":
        return bool(calc.get("operand_locators"))
    return bool(row["claims"])


class _Evidence:
    """One snapshot. Never cache material access or quote decisions across runs."""

    def __init__(self, con, run):
        self.con, self.run = con, run
        self.root = os.path.realpath(run["workspace"])
        self.rows = {r["id"]: dict(r) for r in ledger.findings(con, run["id"])}
        self.metadata = ledger.evidence_records(con, run["id"])
        self.tasks = {r["id"]: r for r in con.execute(
            "SELECT t.* FROM tasks t JOIN research_cards c ON t.id=c.task_id WHERE c.run_id=?", (run["id"],))}
        self.folders = {Path(os.path.realpath(t["output_dir"])): t for t in self.tasks.values() if t["output_dir"]}
        self.outputs = {(r["task_id"], Path(r["path"])): r["sha256"]
                        for r in runs.artifacts(con, run["id"], kind="task_output")}
        self.access = {}
        self.paths = {}
        self.digests = {}
        self.sources = {}
        self.problems = []
        self.risks = set()
        self.calculations = []
        self.corrections = []
        self.located_quotes = []
        self.folded_quotes = []
        self.supported_claims = []
        self.desk_pages = None
        self.reproduction_sources = {}

    def desk_page(self, ref):
        """sources.md includes selected notes. Check an exact, unambiguous original page too."""
        if ref.get("status") != "located" or not ref.get("evidence_sha") or not ref.get("quote"):
            return None
        if self.desk_pages is None:
            self.desk_pages = {}
            if any(c[1] == "desk_digest" for c in self.con.execute("PRAGMA table_info(desktop_studies)")):
                study = self.con.execute("SELECT * FROM desktop_studies WHERE run_id=?",
                                         (self.run["id"],)).fetchone()
                # A member-first grant additionally pins the coordinator's masked copy.
                # The ledger cites sources.md alone. desk_page_texts rechecks the whole grant.
                if study and (study["desk_digest"] or "").partition(":")[0] == ref["sha256"]:
                    from misaka.serve.research_store import desk_page_texts
                    self.desk_pages = desk_page_texts(study, self.root)
        matches = [page for page, text in self.desk_pages.items()
                   if ref["quote"] in text and _whole_numbers(text, ref["quote"])]
        return matches[0] if len(matches) == 1 else None

    def issue(self, code, message, fid=None, *, severity="error", risk=None):
        scope = "answer"
        if code in {"settled_artifact_changed", "source_changed", "review_changed", "bundle_changed",
                    "reproduction_changed", "final_changed"}:
            scope = "integrity"
        elif fid and code != "withdrawn_claim" and not (code == "operands_unsourced" and severity == "error"):
            scope = "upstream"
        owner = "writer"
        if scope == "upstream":
            owner = "calculator" if code in {
                "calculation_mismatch", "operands_unsourced", "insufficient_calculation"
            } else "source"
        elif code == "missing_answer" or scope == "integrity":
            owner = "coordinator"
        self.problems.append({"code": code, "message": message, "severity": severity, "finding_id": fid,
                              "scope": scope, "owner": owner, "task_id": self.rows.get(fid, {}).get("task_id")})
        if risk:
            self.risks.add(risk)

    def allowed(self, tid):
        if tid not in self.access:
            if tid not in self.tasks:
                return frozenset()
            self.access[tid] = scope_paths(self.con, self.tasks[tid])
        return self.access[tid]

    def source(self, locator, *, claim=None, allowed=None, hash_only=False):
        """Only return file identities inside the project and the original card's contract."""
        record = {"locator": locator, "sha256": None, "path": None, "status": "missing"}
        doc = DOC_LOCATOR.fullmatch(locator)
        if locator.startswith("doc:") and not doc:
            return {**record, "status": "invalid"}
        try:
            # Cache only within this verification snapshot and this exact access set.
            # Line checks and quote matches still run against the requested location.
            name = locator if doc or locator.startswith(("http://", "https://")) else split_lines(locator)[0]
            key = name, allowed
            if key not in self.paths:
                self.paths[key] = source_path(name, self.root, allowed=allowed)
            real = self.paths[key]
            if not real:
                return record
            path = Path(real)
            for owner in path.parents:
                task = self.folders.get(owner)
                if task and self.allowed(task["id"]) is not None and path not in self.allowed(task["id"]):
                    return record
            if real not in self.digests:
                self.digests[real] = corpus.sha256_file(real)
            digest = self.digests[real]
            record.update(sha256=digest, path=posix_relpath(real, self.root), status="located")
            if claim and claim["evidence_sha"] and digest != claim["evidence_sha"]:
                record["status"] = "changed"
            if doc:
                row = corpus.doc_row(doc[1], workspace=self.root)
                if not row or digest != row["sha256"]:
                    record["status"] = "changed"
                record["doc_id"] = doc[1]
                record["page"] = int(doc[2]) if doc[2] else None
                record["ocr"] = bool(row and (row.get("ocr") or row.get("ocr_pages")))
            if hash_only or record["status"] != "located":
                return record
            quote = claim["quote"] if claim else ""
            if doc and quote.strip():
                found = corpus.locate_quote(doc[1], quote, page=record["page"], workspace=self.root,
                                            include_labels=False)
                record["location"] = found
                if found["status"] != "on_page":
                    record["check"] = "quote_mismatch"
                elif found.get("match") == corpus.MATCH_FOLDED:
                    record["check"] = KANA_FOLDED
                else:
                    record["check"] = "located"
                if record["check"] in {"located", KANA_FOLDED}:
                    record["match"] = found.get("match", corpus.MATCH_LITERAL)
                    record["kana_folded"] = bool(found.get("kana_folded"))
            elif not doc:
                record["check"] = _text_location(path, locator, quote)
                if record["check"] in {"located", KANA_FOLDED}:
                    record["match"] = (corpus.MATCH_FOLDED if record["check"] == KANA_FOLDED
                                       else corpus.MATCH_LITERAL)
                    record["kana_folded"] = record["check"] == KANA_FOLDED
        except (OSError, KeyError, TypeError, ValueError):
            record["status"] = "invalid"
        return record

    def _card_reference(self, ref, owner, claim, allowed):
        """Recover a historical relative name only from the same card's registered output."""
        locator = claim["source_file"]
        directory = self.tasks[owner]["output_dir"] if owner in self.tasks else None
        if ref["status"] != "missing" or not directory or not locator or ":" in locator:
            return ref
        name, _, section = locator.partition("#")
        if (not name or Path(name).anchor or ".." in Path(name).parts
                or name.replace("\\", "/").startswith(("sources/", "nodes/", "final/", "downloads/", "cards/"))):
            return ref
        path = Path(directory) / name
        expected = self.outputs.get((owner, path))
        if not expected:
            return ref
        relative = posix_relpath(path, self.root)
        span = line_ranges(locator)
        suffix = "#" + section if span else ""
        found = self.source(relative + suffix, claim=claim, allowed=allowed)
        if not found["path"]:
            return ref
        found["declared_locator"] = locator
        if found["sha256"] != expected:
            found["status"] = "changed"
        if section and not span:
            # A section label alone cannot establish a line or quotation match.
            found["locator"] = relative + "#" + section
            found["check"] = "unavailable"
        return found

    def detail(self, fid, *, reader_task_id=None):
        row = self.rows.get(fid)
        if not row:
            return None
        owner = row["task_id"]
        allowed = self.allowed(owner)
        if reader_task_id is not None:
            if reader_task_id not in self.tasks:
                return None
            if owner != reader_task_id and (self.allowed(reader_task_id) is not None or allowed is not None):
                return None
            if allowed == frozenset():
                return None
        refs = []
        for claim in ledger.claims(self.con, fid):
            ref = self.source(claim["source_file"], claim=claim, allowed=allowed)
            ref = self._card_reference(ref, owner, claim, allowed)
            if reader_task_id is not None and ref["status"] != "located":
                return None
            refs.append({**ref, "evidence_sha": claim["evidence_sha"], "quote": claim["quote"]})
        record = {**row, **self.metadata.get(fid, {}), "claims": refs}
        record["correction"] = ({"supersedes": record["supersedes"], "reason": record["correction_reason"]}
                                if record.get("supersedes") else None)
        if record.get("calculation"):
            record["calculation"] = self.calculate(record)
        else:
            record["calculation"] = None
        record["verification_status"] = _basis(record)
        return record

    def calculate(self, row):
        data = {"finding_id": row["id"], "status": "insufficient", "expected": None,
                "tolerance": None, "result": None}
        try:
            spec = recompute.parse(row["calculation"])
            data.update(expected=spec.expected, tolerance=spec.tolerance,
                        specification=spec.model_dump(exclude_unset=True))
            source = row["claims"][0] if row["claims"] else None
            if not spec.values and (not source or source["status"] != "located" or not source["evidence_sha"]):
                return data
            if not spec.values and line_ranges(source["locator"]):
                data["error"] = "Cite the whole input table and specify sample filters for row-level calculations."
                return data
            path = Path(self.root, source["path"]) if source and source["path"] else None
            result = recompute.calculate(data["specification"], path)
            if not spec.values and result["source_sha256"] != source["evidence_sha"]:
                return data
            data["result"] = result
            if spec.expected is None:
                data["status"] = "computed"
            else:
                same = recompute.matches(result["value"], spec.expected, spec.tolerance)
                data["status"] = "matched" if same else "mismatch"
            data["basis"] = "declared_operands" if spec.values else "source_rows"
        except (ValueError, TypeError, OSError, ArithmeticError):
            data["error"] = "The inputs or sample rules did not support this calculation."
        return data

    def check_source(self, ref, fid=None):
        key = ref["locator"]
        saved = self.sources.get(key)
        if not saved or ref["status"] != "located":
            self.sources[key] = {k: v for k, v in ref.items() if k != "quote"}
        if fid and ref.get("status") == "located" and not ref.get("evidence_sha"):
            self.issue("unversioned_source", f"{key}: submission did not pin the original edition.", fid,
                       severity="warning")
        if ref["status"] != "located":
            reason = ref["status"]
            self.issue("source_" + reason, f"{key}: {reason} source or invalid page.", fid,
                       risk="version_conflict" if reason == "changed" else "source_conflict",
                       severity="error" if reason == "changed" else "warning")
        elif ref.get("check") in {"quote_mismatch", "invalid_lines"}:
            self.issue(ref["check"], f"{key}: quotation or cited lines do not match.", fid,
                       risk="ocr" if ref.get("ocr") else "source_conflict")
        elif ref.get("check") == "unavailable":
            self.issue("quote_unavailable", f"{key}: cannot inspect the quoted passage.", fid, severity="warning")
        elif ref.get("check") == KANA_FOLDED:
            raw = (ref.get("location") or {}).get("matched_text")
            shown = f" The page reads: {_one_line(raw, 120)!r}." if raw else ""
            self.issue("quote_kana_folded",
                       f"{key}: quotation matched only after folding katakana onto hiragana; "
                       f"it is not a verbatim match -- check the original wording on the page.{shown}",
                       fid, severity="warning", risk="kana_folded")

    def resolved(self, reader_task_id=None):
        """Apply corrections only while the facts they cite still survive in this view."""
        rows = {fid: row for fid in self.rows
                if (row := self.detail(fid, reader_task_id=reader_task_id)) is not None}
        excluded, prior = set(), set()
        candidates = rows
        while True:
            quotes = {}
            for item in candidates.values():
                if item["claim_type"] == "fact" and not item.get("calculation"):
                    for claim in item["claims"]:
                        name, _ = split_lines(claim["locator"])
                        quotes.setdefault((item["task_id"], name), []).append(claim)
            active, changes = {}, {}
            for fid, row in rows.items():
                calc = row.get("calculation") or {}
                if calc.get("basis") == "declared_operands":
                    calc["operand_locators"] = _operand_sources(calc, row, quotes, self)
                earlier = row.get("supersedes")
                if earlier in active and fid not in excluded and _supports_correction(row):
                    changes[fid] = active.pop(earlier)
                active[fid] = row
            if set(active) == set(candidates):
                return rows, active, changes
            # Removing a cited fact can invalidate the correction itself. Do not allow
            # circular support to make a withdrawn statement reappear as proof.
            if candidates is not rows:
                excluded.update(fid for fid in prior if fid not in changes)
            prior = set(changes)
            candidates = active

    def check_findings(self, markdown):
        rows, active, changes = self.resolved()
        for fid, row in rows.items():
            earlier = row.get("supersedes")
            if not earlier:
                continue
            if fid not in changes:
                self.issue("invalid_correction", "Correction needs an earlier finding and intact evidence.", fid,
                           risk="source_conflict")
                continue
            original = changes[fid]
            self.corrections.append({"finding_id": fid, "supersedes": earlier,
                                     "reason": row["correction_reason"], "text": row["text"],
                                     "previous": original["text"]})
            if original["text"] in markdown and row["text"] not in markdown:
                self.issue("withdrawn_claim", "The draft repeats a superseded claim without its correction.",
                           earlier, risk="inconsistent")

        for fid, row in active.items():
            self.risks.update(row.get("risks") or ())
            for ref in row["claims"]:
                self.check_source(ref, fid)
                if _original(ref) and self.allowed(row["task_id"]) is None:
                    self.reproduction_sources[ref["path"]] = ref["sha256"]
                allowed = self.allowed(row["task_id"])
                allowed_excerpt = allowed is None or (Path(self.root) / "sources.md") in allowed
                page = self.desk_page(ref) if allowed_excerpt and ref.get("path") == "sources.md" else None
                if ((_original(ref) or page) and ref.get("check") == "located" and ref["quote"].strip()
                        and not (ref.get("doc_id") and re.search(r"\d", ref["quote"]))
                        and len(ref["quote"]) <= 480 and (allowed is None or page)):
                    self.located_quotes.append({"finding_id": fid, "locator": ref["locator"], "quote": ref["quote"],
                                                **({"desk_page": page} if page else {}),
                                                "match": corpus.MATCH_LITERAL, "kana_folded": False,
                                                "risk": bool(row.get("risks") or row.get("supersedes"))})
                if (_source_file(ref) and ref.get("check") == KANA_FOLDED and ref["quote"].strip()
                        and not (ref.get("doc_id") and re.search(r"\d", ref["quote"]))
                        and len(ref["quote"]) <= 480 and self.allowed(row["task_id"]) is None):
                    raw = (ref.get("location") or {}).get("matched_text")
                    self.folded_quotes.append({
                        "finding_id": fid, "locator": ref["locator"], "quote": ref["quote"],
                        "matched_text": _one_line(raw, 480) if raw else None,
                        "match": corpus.MATCH_FOLDED, "kana_folded": True,
                        "note": "Matched only after folding katakana onto hiragana (not a verbatim quotation; "
                                "check the original wording shown by the page).",
                        "risk": bool(row.get("risks") or row.get("supersedes"))})
            calc = row.get("calculation")
            if supported := _supported_claim_record(fid, row, self.allowed(row["task_id"]), self.desk_page):
                self.supported_claims.append(supported)
            if calc:
                if calc.get("basis") == "source_rows" and row["claims"] and _original(row["claims"][0]):
                    calc["table_locator"] = row["claims"][0]["locator"]
                if self.allowed(row["task_id"]) is not None or row["verification_status"] in {"insufficient", "disputed"}:
                    calc["withheld"] = True
                if row.get("unit"):
                    calc["declared_unit"] = row["unit"]
                if row.get("sample"):
                    calc["sample"] = row["sample"]
                self.calculations.append(calc)
                if calc.get("specification", {}).get("op") in {"did", "ols"}:
                    self.risks.add("complex_table")
                if calc["status"] == "mismatch":
                    self.issue("calculation_mismatch", "Recomputed value differs beyond the declared tolerance.",
                               fid, risk="calculation_mismatch")
                elif calc.get("basis") == "declared_operands" and not calc.get("operand_locators"):
                    asserted = row["text"] in markdown and re.search(r"\d", row["text"])
                    self.issue("operands_unsourced", "Arithmetic checked on declared operands only.", fid,
                               severity="error" if asserted else "warning")
                elif calc["status"] == "insufficient":
                    self.issue("insufficient_calculation", "The calculation lacks usable inputs.", fid,
                               severity="warning", risk="source_conflict")
            elif row["claim_type"] == "calculation" and not row.get("author_reported"):
                self.issue("insufficient_calculation", "Calculation missing a reproducible rule.", fid,
                           severity="warning")
            elif row["claim_type"] == "fact" and not row["claims"]:
                self.issue("unlocated_fact", "No source was supplied for this fact.", fid, severity="warning")


def visible_findings(con, run, rows, reader_task_id):
    check = _Evidence(con, run)
    if reader_task_id not in check.tasks or check.allowed(reader_task_id) == frozenset():
        return []
    return [row for row in rows if row["task_id"] == reader_task_id or (
        check.allowed(reader_task_id) is None and check.allowed(row["task_id"]) is None)]


def finding_detail(con, run, finding_id, *, reader_task_id=None):
    """One finding scoped to the specified run and, for a tool, to the caller's card."""
    check = _Evidence(con, run)
    found = check.detail(finding_id, reader_task_id=reader_task_id)
    if found is None:
        return None
    found["superseded_by"] = []
    if any(item.get("supersedes") == finding_id for item in check.metadata.values()):
        _, _, changes = check.resolved(reader_task_id=reader_task_id)
        found["superseded_by"] = [key for key, old in changes.items() if old["id"] == finding_id]
    return found


def evidence_snapshot(con, run):
    """Material signatures for an upgrade ticket, including old, unpinned declarations."""
    check = _Evidence(con, run)
    pinned = [(c["finding_id"], c["source_file"], c["evidence_sha"],
             check.source(c["source_file"], allowed=check.allowed(c["task_id"]), hash_only=True)["sha256"] or "")
            for c in con.execute(
                "SELECT f.task_id,c.finding_id,c.evidence_sha,c.source_file FROM research_claims c "
                "JOIN research_findings f ON f.id=c.finding_id WHERE f.run_id=? ORDER BY f.id,c.id", (run["id"],))]
    for row in runs.artifacts(con, run["id"]):
        if row["kind"] not in {"synthesis", "task_output"}:
            continue
        path = Path(runs.artifact_path(row))
        if path.suffix.lower() not in {".md", ".txt", ".rst", ".markdown"}:
            continue
        allowed = check.allowed(row["task_id"]) if row["task_id"] else None
        if not source_path(str(path), check.root, allowed=allowed):
            continue
        for ref in bundle.locators_in(runs.artifact_text(row)):
            seen = check.source(ref, allowed=allowed, hash_only=True)
            pinned.append((row["id"], ref, seen["status"], seen["sha256"] or ""))
    return sorted(pinned)



def _published_assertions(check, metadata, markdown):
    from misaka.core.research import adjudication, report

    try:
        # The digest of the delivered text alone cannot attest to the attached calculation receipts.
        records = [adjudication.Reproduction(**row) for row in metadata.get("reproductions", [])]
        if (metadata.get("restricted") and len(records) != len(re.findall(r"候选第 \d+ 行（原列 ", markdown))):
            raise ValueError("Missing calculation receipts.")
        for row in records:
            if (row.candidate_sha256 != metadata.get("candidate_sha256") or not row.sources
                    or not row.sources.items() <= metadata["delivery_sources"].items()
                    or not row.agrees() or row.render() not in markdown):
                raise ValueError("Changed calculation receipt.")
    except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError):
        check.issue("reproduction_changed", "A rechecked result no longer matches the candidate or its sources.",
                    risk="version_conflict")

    decisions = metadata.get("resolutions") or []
    pending = metadata.get("pending_review", [])
    # Older restricted finals predate pending_review and were disclosed as limited
    # with their original error list; their missing dispositions are not a forgery.
    legacy = (not decisions and not pending and metadata.get("review_task_id") is not None
              and "pending_review" not in metadata and metadata.get("quality") == "limited"
              and bool(metadata.get("errors"))
              and set(metadata) <= {"artifact", "sha256", "review_task_id", "review_generation",
                                    "review_submission_id", "quality", "resolutions", "repairs", "limitations",
                                    "candidate_sha256", "checks", "errors", "changes"}
              and "## 评审意见与处置" not in markdown)
    if not decisions and not pending and not legacy and metadata.get("review_task_id") is None:
        return markdown
    try:
        draft = runs.artifact(check.con, metadata["artifact"])
        if not draft or draft["run_id"] != check.run["id"] or not source_path(draft["path"], check.root):
            raise ValueError("Invalid draft reference.")
        receipt = report.review_receipt(check.con, check.run, draft, metadata["review_task_id"], restore=False)
        numbers = [d["issue"] for d in decisions]
        if (metadata["review_submission_id"] != receipt["submission_id"]
                or metadata["review_generation"] != receipt["generation"]
                or (not legacy and sorted([*pending, *numbers]) != list(range(1, len(receipt["issues"]) + 1)))
                or any(d["task_id"] != receipt["task_id"] or d["generation"] != receipt["generation"]
                       or d["submission_id"] != receipt["submission_id"] for d in decisions)):
            raise ValueError("Different receipt.")
        if legacy or metadata.get("separate_notes"):
            return markdown
        if metadata.get("restricted"):
            if not markdown.endswith(adjudication.restricted_appendix(decisions, pending)):
                raise ValueError("Missing restricted appendix.")
            return markdown
        if adjudication.appendix(receipt, decisions).strip() not in markdown:
            raise ValueError("Missing appendix.")
        return adjudication.assertions(markdown, receipt, decisions)
    except (KeyError, IndexError, TypeError, ValueError, OSError):
        check.issue("review_changed", "The review submission or the reviewed draft cannot be confirmed.")
        return markdown


def has_answer(markdown):
    """An absent body cannot pass by citing a located source or a generated appendix."""
    body = re.split(r"(?m)^\s*##\s+(?:评审意见与处置|更正所据原件|核验限制)\s*$", markdown, maxsplit=1)[0]
    for line in body.splitlines():
        if line.lstrip().startswith(("#", ">")):
            continue
        for loc in bundle.locators_in(line):
            line = line.replace(loc, "")
        line = re.sub(r"\[[^\]]*\]\(\s*\)", "", line)
        line = re.sub(r"(?:第\s*)?\d+(?:\s*[-–—]\s*\d+)?\s*[页行]", "", line)
        words = re.sub(r"[\W\d_]+", "", line)
        if not re.fullmatch(r"(?:sources?|来源|材料|资料|依据|参考资料|仅供核查|仅供参考)*", words, re.IGNORECASE):
            return True
    return False


def verify(con, run, markdown=None):
    """Recheck candidate or published evidence without issuing model calls or modifying the Board."""
    check = _Evidence(con, run)
    historical = markdown is None
    recorded = None
    frozen = []
    if historical:
        finals = runs.artifacts(con, run["id"], kind="final", run_level=True)
        markdown = ""
        if finals:
            artifact = finals[-1]
            metadata = json.loads(artifact["metadata_json"] or "{}")
            recorded = metadata.get("quality")
            frozen = (metadata.get("checks") or {}).get("sources", [])
            try:
                if not source_path(artifact["path"], check.root):
                    raise ValueError("Missing result.")
                markdown = _published_assertions(check, metadata, runs.artifact_text(artifact))
                if metadata.get("delivered_sha256") and not bundle.matches_delivery(run, artifact, metadata):
                    check.issue("bundle_changed", "The delivered report or source bundle does not match its receipt.",
                                risk="version_conflict")
                if metadata.get("answer_status") == "missing":
                    check.issue("missing_answer", "The delivered draft could not retain a supported answer.")
            except (OSError, ValueError):
                check.issue("final_changed", "The published file is unavailable or its digest changed.",
                            risk="version_conflict")
    from misaka.core.research.fact_checks import contradictions, numerical_disagreement
    if not has_answer(markdown):
        check.issue("missing_answer", "Missing answer. Supply the findings or explain the gap and its cause.")
    check.check_findings(markdown)
    for receipt in runs.artifacts(con, run["id"], kind="task_output"):
        # A settlement covers the bytes of the whole deliverable. An editor could change a
        # paragraph outside the quoted region, including one no remaining claim mentions.
        ref = check.source(runs.artifact_path(receipt), allowed=check.allowed(receipt["task_id"]), hash_only=True)
        if ref.get("status") != "located" or ref.get("sha256") != receipt["sha256"]:
            check.issue("settled_artifact_changed", f"Card {receipt['task_id']} artifact {receipt['id']} "
                        "is missing or differs from the accepted version.", risk="version_conflict")
    if numerical_disagreement(markdown, check.calculations):
        check.issue("report_mismatch", "The reported statistic or sample is inconsistent with the row calculation.",
                    risk="calculation_mismatch")
    for code, message in contradictions(markdown):
        check.issue(code, message, risk="inconsistent")
    for locator in bundle.locators_in(markdown):
        if locator.startswith("/") and not corpus.under(locator, check.root):
            # A path component in a cited web address is not itself a project file.
            continue
        if locator in check.sources:
            continue
        if not locator.startswith(("doc:", "http://", "https://")):
            # A directory can be mentioned as the source area. It is not a citation to one file.
            candidate = os.path.join(check.root, locator)
            if corpus.under(candidate, check.root) and os.path.isdir(candidate):
                continue
        check.check_source(check.source(locator))
    for previous in frozen:
        key = previous.get("locator")
        if not key or not previous.get("sha256") or previous.get("status") != "located":
            continue
        current = check.sources.get(key) or check.source(key)
        if current.get("status") != "changed" and (
                current.get("sha256") != previous["sha256"] or current.get("path") != previous.get("path")):
            check.check_source({**current, "status":"changed"})
    if any(i["severity"] == "error" for i in check.problems):
        quality = "needs_revision"
    elif historical and recorded not in {"verified", "limited"}:
        quality = "unchecked"
    elif check.problems or recorded == "limited" or not (check.sources or check.calculations):
        quality = "limited"
    else:
        quality = "verified"
    blocked_fids = {
        item.get("finding_id")
        for item in check.problems
        if item.get("severity") == "error" and item.get("finding_id")
    }
    withdrawn_texts = {
        " ".join(str(item.get("previous") or "").split())
        for item in check.corrections
        if item.get("previous")
    }
    supported_claims = [
        entry for entry in check.supported_claims
        if entry["finding_id"] not in blocked_fids and entry["text"] not in withdrawn_texts
    ]
    return {"run_id": run["id"], "quality": quality, "recorded_quality": recorded,
            "risks": sorted(check.risks), "issues": check.problems, "located_quotes": check.located_quotes,
            "folded_quotes": check.folded_quotes, "supported_claims": supported_claims,
            "sources": list(check.sources.values()), "corrections": check.corrections,
            "reproduction_sources": check.reproduction_sources,
            "calculations": check.calculations,
            "counts": {"sources": len(check.sources), "findings": len(check.rows),
                       "located": sum(item["status"] == "located" for item in check.sources.values()),
                       "folded": sum(item.get("check") == KANA_FOLDED for item in check.sources.values()),
                       "calculations": len(check.calculations), "corrections": len(check.corrections),
                       "issues": len(check.problems)}}


def verify_cli(run_id, *, json_output=False):
    """Only local, declarative checks. Never initialize, migrate, settle or resume a run."""
    from misaka.config import CFG

    db = Path(CFG["db"]).expanduser().resolve()
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
            con.row_factory = tasks.Row
            con.execute("PRAGMA query_only=ON")
            con.execute("BEGIN")
            run = con.execute("SELECT * FROM research_runs WHERE id=?", (run_id,)).fetchone()
            if not run:
                raise ValueError("Research run not found.")
            result = verify(con, run)
    except (OSError, ValueError, sqlite3.Error) as error:
        if json_output:
            print(json.dumps({"run_id": run_id, "error": str(error)}, ensure_ascii=False))
        else:
            print(f"Cannot verify {run_id}. {error}", file=sys.stderr)
        return 2
    if json_output:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        counts = result["counts"]
        print(f"Research {run_id} — {result['quality']}")
        print(f"{counts['findings']} findings, {counts['located']}/{counts['sources']} sources located, "
              f"{counts['calculations']} calculations, {counts['corrections']} corrections.")
        for row in result["calculations"]:
            print(f"  {row['finding_id']} {row['status']}  {row['result']}")
        for issue in result["issues"]:
            print(f"  [{issue['severity']}] {issue['finding_id'] or run_id} {issue['message']}")
        print("Source location and calculated values do not certify interpretation. Use --json for details.")
    return 1 if result["quality"] == "needs_revision" else 0
