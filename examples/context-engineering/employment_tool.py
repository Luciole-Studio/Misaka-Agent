"""Give the replication task arithmetic over the original store observations."""

import csv
import hashlib
import json
import re
import zipfile
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from statistics import fmean
from typing import Literal

from pydantic import BaseModel, Field


class Selection(BaseModel):
    balanced: bool = Field(description="Use the same stores in both waves, requiring complete employment in both.")
    part_time_weight: float = Field(ge=0, le=1, description="Number of full-time equivalents for one part-time employee.")
    include_managers: bool = Field(description="Include managers and assistant managers in full-time equivalents.")
    temporary_closures_as_zero: bool = Field(
        default=False, description="Set second-wave employment to zero for temporary closures only (Table 3 row 5).")


def aggregate(path, spec):
    groups = defaultdict(list)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            values = []
            for suffix in ("", "2"):
                # Per codebook lines 71–76 this changes the entire store total,
                # including any reported managers. A refusal stays missing.
                if suffix and spec.temporary_closures_as_zero and row["STATUS2"] in {"2", "4", "5"}:
                    values.append(0.0)
                    continue
                terms = [(row["EMPFT" + suffix], 1), (row["EMPPT" + suffix], spec.part_time_weight)]
                if spec.include_managers:
                    terms.append((row["NMGRS" + suffix], 1))
                values.append(sum(float(n) * weight for n, weight in terms)
                              if all(n not in {"", "."} for n, _ in terms) else None)
            if spec.balanced and None in values:
                continue
            for wave, value in enumerate(values, 1):
                if value is not None:
                    groups[(row["STATE"], wave)].append(value)
    return [{"STATE": state, "wave": wave, "stores": len(values), "mean_FTE": fmean(values)}
            for (state, wave), values in sorted(groups.items())]


class SurveyRequest(BaseModel):
    """A survey definition is an explicit alternative to the existing hand-picked weights."""

    source_policy: Literal["survey", "custom"] = "custom"
    balanced: bool | None = None
    part_time_weight: float | None = Field(None, ge=0, le=1)
    include_managers: bool | None = None
    temporary_closures_as_zero: bool | None = None


def _formula(script):
    """Recognize the two survey equations without evaluating arbitrary SAS."""
    rule = re.compile(
        r"EMPTOT(2?)=EMPPT\1\*(\d*\.?\d+)\+EMPFT\1(\+NMGRS\1)?;")
    definitions, citations = {}, {}
    for number, line in enumerate(script.splitlines(), 1):
        expression = "".join(line.upper().split())
        if match := rule.fullmatch(expression):
            wave, weight, managers = match.groups()
            if wave in definitions:
                raise ValueError("Ambiguous employment definition in check.sas.")
            definitions[wave] = float(weight), bool(managers)
            citations[number] = line.strip()
        elif expression.rstrip(";") == "DEMP=EMPTOT2-EMPTOT":
            citations[number] = line.strip()
    if set(definitions) != {"", "2"} or len(set(definitions.values())) != 1 or len(citations) != 3:
        raise ValueError("Cannot resolve compatible employment definitions in check.sas.")
    return definitions[""], citations


def _comparison(path, spec):
    rows = aggregate(path, spec)
    result = {}
    for state in ("0", "1"):
        waves = [r for r in rows if r["STATE"] == state]
        if len(waves) != 2:
            raise ValueError("A state has no usable observations in one wave.")
        first, second = waves
        result[state] = {"stores": [first["stores"], second["stores"]],
                         "means": [first["mean_FTE"], second["mean_FTE"]],
                         "change": second["mean_FTE"] - first["mean_FTE"]}
    result["change_1_minus_0"] = result["1"]["change"] - result["0"]["change"]
    result["display"] = display_comparison(result)
    return result


def display_comparison(result, digits=2):
    """Compare arithmetic paths at display precision, without inferring an author's method."""
    unit = Decimal(1).scaleb(-digits)

    def rounded(value):
        return Decimal(str(value)).quantize(unit, rounding=ROUND_HALF_UP)

    groups = [result[code] for code in ("0", "1")]
    cells = [[rounded(mean) for mean in group["means"]] for group in groups]
    changes = [rounded(g["change"]) for g in groups]
    from_cells = [after - before for before, after in cells]
    return {
        "means_by_state": [[str(v) for v in row] for row in cells],
        "direct_state_changes_and_contrast": [*map(str, changes), str(rounded(result["change_1_minus_0"]))],
        "from_displayed_means": [*map(str, from_cells), str(from_cells[1] - from_cells[0])],
        "from_rounded_state_changes": str(changes[1] - changes[0]),
    }


def compare_publication(summary, transcription):
    """Compare a separate printed point-estimate transcription with the survey at two decimals."""
    raw = transcription.read_bytes()
    published = {}
    for line in raw.decode("utf-8-sig").splitlines():
        if row := re.match(r"^\s*([1-5])\s+", line):
            values = re.findall(r"(?<!\S)([-+]?\d+\.\d+)\s*\(", line.replace("−", "-"))
            if len(values) != 3 or row[1] in published:
                raise ValueError("Expected three printed estimates per state comparison row.")
            published[row[1]] = values
    if set(published) != set("12345"):
        raise ValueError("Incomplete state-comparison transcription.")
    estimates = []
    for wave in range(2):
        pa, nj = (summary["available"][code]["means"][wave] for code in ("0", "1"))
        estimates.append([pa, nj, nj - pa])
    for name in ("available", "paired", "paired_STATUS2_2_4_5_as_zero"):
        table = summary[name]
        estimates.append([table["0"]["change"], table["1"]["change"], table["change_1_minus_0"]])
    rows = {}
    for number, values in enumerate(estimates, 1):
        printed = published[str(number)]
        display = [str(Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) for v in values]
        rows[str(number)] = {"printed": printed, "computed": values, "display": display,
                             "mismatch": [name for name, a, b in zip(("PA", "NJ", "NJ−PA"), printed, display,
                                                                    strict=True) if Decimal(a) != Decimal(b)],
                             "printed_cells_contrast": str(Decimal(printed[1]) - Decimal(printed[0]))}
    return {"transcription_sha256": hashlib.sha256(raw).hexdigest(), "rows": rows}


def _survey_inputs(materials, archive):
    """Pin all value-bearing columns to the authorized fixed-width original and codebook."""
    with zipfile.ZipFile(archive) as source:
        files = {name: source.read(name) for name in ("check.sas", "public.dat", "codebook")}
    script = files["check.sas"].decode("cp437")
    book = files["codebook"].decode("cp437").splitlines()
    expected = (materials / "codebook.txt").read_text("utf-8-sig").splitlines()
    if " ".join(" ".join(book).split()) != " ".join(" ".join(expected).split()):
        raise ValueError("The survey codebook differs from the supplied edition.")
    fields = {"SHEET", "STATE", "STATUS2", "EMPFT", "NMGRS", "EMPPT", "EMPFT2", "NMGRS2", "EMPPT2"}
    spans = {}
    for number, line in enumerate(book, 1):
        m = re.match(r"\s*(\w+)\s+(\d+)\s+(\d+)\b", line)
        if m and m[1] in fields:
            spans[m[1]] = (int(m[2]), int(m[3]), number)
    if spans.keys() != fields:
        raise ValueError("Required fixed-width fields missing from the survey codebook.")
    table = materials / "public-table.txt"
    originals = files["public.dat"].decode("ascii").splitlines()
    statuses = Counter()
    second_wave = Counter()
    sheet_ids, state_ids = Counter(), set()
    with table.open(encoding="utf-8-sig", newline="") as stream:
        for n, (row, line) in enumerate(zip(csv.DictReader(stream, delimiter="\t"), originals, strict=True), 1):
            for name, (left, right, _) in spans.items():
                value = line[left - 1:right].strip()
                if value != row[name] and not {value, row[name]} <= {"", "."}:
                    raise ValueError(f"public.dat row {n} differs from public-table.txt for {name}.")
            statuses[row["STATUS2"]] += 1
            sheet_ids[row["SHEET"]] += 1
            state_ids.add((row["STATE"], row["SHEET"]))
            components = [row[name] for name in ("EMPFT2", "NMGRS2", "EMPPT2")]
            if all(value not in ("", ".") and float(value) == 0 for value in components):
                second_wave[row["STATUS2"]] += 1
    hashes = {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}
    hashes[table.name] = hashlib.sha256(table.read_bytes()).hexdigest()
    identity = {"rows": len(originals), "distinct_STATE_SHEET": len(state_ids),
                "repeated_SHEET": [key for key, count in sheet_ids.items() if count > 1]}
    return script, spans, statuses, second_wave, hashes, identity


def survey_summary(materials, archive):
    script, fields, statuses, zero_totals, hashes, identity = _survey_inputs(materials, archive)
    (weight, managers), formulas = _formula(script)
    table = materials / "public-table.txt"
    result = {
        "sources": hashes, "check.sas lines": formulas,
        "codebook [first column,last column,line]": fields, "counts by STATUS2": dict(statuses),
        "all wave 2 components zero by STATUS2": dict(zero_totals),
        "store_ids": identity,
        "display_order": "STATE 0, STATE 1, contrast 1 minus 0. Arithmetic comparisons only, "
                         "not evidence of the publication's rounding procedure.",
        "order": "wave 1, wave 2; change = wave 2 minus wave 1. Blank or dot = missing.",
        "rerun": "python examples/context-engineering/employment_tool.py MATERIAL_DIR SURVEY_ZIP",
    }
    for name, paired, zero in (("available", False, False), ("paired", True, False),
                               ("paired_STATUS2_2_4_5_as_zero", True, True)):
        spec = Selection(balanced=paired, temporary_closures_as_zero=zero, include_managers=managers,
                         part_time_weight=weight)
        result[name] = _comparison(table, spec)
    return result


def add_employment_tool(tools, materials, *, survey_archive=None):
    from misaka.core.extensions.types import ToolDefinition

    async def calculate(tool_call_id, params, signal, on_update, ctx):
        raw = params.model_dump(exclude_none=True) if isinstance(params, BaseModel) else dict(params)
        if raw.pop("source_policy", "custom") == "survey":
            if survey_archive is None:
                raise ValueError("The survey archive is not authorized for this study.")
            if any(v is not None for v in raw.values()):
                raise ValueError("Use source_policy='survey' alone or supply only custom weights.")
            result = survey_summary(materials, survey_archive)
            sources = result.pop("sources")
            return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    "details": {"sources": sources}}
        spec = Selection.model_validate({k: v for k, v in raw.items() if v is not None})
        table = aggregate(materials / "public-table.txt", spec)
        return {"content": [{"type": "text", "text": json.dumps(table)}], "details": {}}

    survey = (" Use source_policy='survey' alone for the original check.sas formulas, codebook fields, "
              "sample sizes, wave means, changes and state contrasts under available, paired and closure "
              "rules in one call, with a local rerun command. No need to transcribe code."
              if survey_archive is not None else "")
    tools.append(ToolDefinition(name="employment_means", label="Recompute store employment means",
        description="Calculate employment means by original STATE code and interview wave from public store "
                    "observations. For custom estimates specify balanced, part_time_weight and include_managers."
                    + survey,
        parameters=SurveyRequest if survey_archive is not None else Selection, execute=calculate))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Verify and tabulate a supplied store employment survey.")
    parser.add_argument("materials", type=Path, help="Folder containing codebook.txt and public-table.txt")
    parser.add_argument("archive", type=Path, help="Survey ZIP containing check.sas, codebook and public.dat")
    args = parser.parse_args()
    print(json.dumps(survey_summary(args.materials, args.archive), ensure_ascii=False, indent=2))
