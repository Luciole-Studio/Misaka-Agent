"""Bounded numeric and sample declarations shared by document consumers."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class Closure(_Record):
    field: str
    equals: float
    exempt: list[str] = Field(default_factory=list)


class Calculation(_Record):
    """All positions in a fixed-width layout are one-based and inclusive."""

    input_unit: Literal["fraction", "percent"] | None = None
    op: Literal["sum", "difference", "ratio", "growth", "percentage_points", "convert",
                "mean", "variance", "stddev", "stderr", "did", "ols"]
    expected: float | None = None
    tolerance: float = Field(default=0.0, ge=0)
    values: list[float] | None = Field(default=None, min_length=1, max_length=1024)
    operand_sources: list[str] | None = Field(default=None, min_length=1, max_length=32)
    factor: float | None = None
    field: str | None = None
    columns: dict[str, list[int]] | None = Field(default=None, min_length=1, max_length=256)
    where: dict[str, float] = Field(default_factory=dict, max_length=32)
    required: list[str] = Field(default_factory=list, max_length=128)
    before: dict[str, float] | None = Field(default=None, min_length=1, max_length=64)
    after: dict[str, float] | None = Field(default=None, min_length=1, max_length=64)
    group: str | None = None
    closed: Closure | None = None
    controls: list[str] = Field(default_factory=list, max_length=16)
    categorical: dict[str, list[float]] = Field(default_factory=dict, max_length=16)

    @model_validator(mode="after")
    def _rules(self):
        if self.operand_sources is not None and (
            not self.values or len(self.operand_sources) != len(self.values)
            or any(not key.strip() or len(key) > 1024 for key in self.operand_sources)
        ):
            raise ValueError("Supply one exact operand_sources locator per inline value.")
        if self.input_unit is not None and self.op != "percentage_points":
            raise ValueError("Only percentage_points accepts input_unit.")
        if self.op == "percentage_points" and self.values and self.input_unit is None and any(
                abs(x) > 1 for x in self.values):
            raise ValueError("Specify input_unit=percent for 18.7 or fraction for 0.187. Check both inputs.")
        if self.columns is not None:
            for name, span in self.columns.items():
                if not name or len(span) != 2 or not 1 <= span[0] <= span[1] <= 65536:
                    raise ValueError("Fixed-width fields require [first, last] with one-based inclusive columns.")
        if self.op in {"did", "ols"}:
            if not (self.before and self.after and self.group) or self.values or self.field:
                raise ValueError("Use group, before and after for the change between two waves.")
            if self.closed and not set(self.closed.exempt) <= set(self.required):
                raise ValueError("Only required fields can be exempted for closed units.")
            if self.op != "ols" and (self.controls or self.categorical):
                raise ValueError("Controls require ols.")
            if len(self.controls) + sum(map(len, self.categorical.values())) > 16:
                raise ValueError("Use at most 16 controls and category indicators.")
        elif self.group or self.before or self.after or self.closed or self.controls or self.categorical:
            raise ValueError("Change-of-outcome fields require did or ols.")
        elif bool(self.values) == bool(self.field):
            raise ValueError("Supply either numeric values or a table field.")
        elif self.values and (self.columns or self.required or self.where):
            raise ValueError("Inline values cannot specify a file layout or sample filter.")
        if (self.op == "convert") != (self.factor is not None):
            raise ValueError("Only convert requires a factor.")
        return self


def parse(spec):
    if isinstance(spec, str):
        if len(spec) > 32_768:
            raise ValueError("Calculation specification exceeds 32,768 characters.")
        return Calculation.model_validate_json(spec)
    return Calculation.model_validate(spec)
