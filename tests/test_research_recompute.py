"""Numeric checks use public, declarative operations and raw rows."""
import json
import math

import pytest


@pytest.mark.parametrize("op,values,extra,value", [
    ("sum", [1,4,6], {}, 11), ("difference", [190635280,118831709], {}, 71803571),
    ("difference", [5.9,6.2], {}, -.3), ("ratio", [12,6], {}, 2),
    ("growth", [4.25,5.05], {}, 100*(5.05/4.25-1)),
    ("percentage_points", [.045,.007], {}, 3.8),
    ("convert", [30], {"factor":60}, 1800),
    ("mean", [2,4,6], {}, 4), ("stddev", [2,4,6], {}, 2),
    ("variance", [2,4,6], {}, 4), ("stderr", [2,4,6], {}, 2/math.sqrt(3))
])
def test_scalar_ops(op, values, extra, value):
    from misaka.core.research.recompute import calculate

    result = calculate(json.dumps({"op":op, "values":values, **extra}))
    assert result["value"] == pytest.approx(value)


@pytest.mark.parametrize("spec", [
    {"op":"exec","program":"__import__('os')"}, {"op":"ratio","values":[1,0]},
    {"op":"mean","values":[1,math.nan]}, {"op":"mean","values":[1,False]},
    {"op":"sum","values":[1,2],"postprocess":"run()"},
    {"op":"sum","values":[1],"expected":1,"tolerance":-1},
    {"op":"difference","values":[5.9,6.2,3]},
])
def test_no_execution_or_ambiguous_data(spec):
    from misaka.core.research.recompute import calculate

    with pytest.raises(ValueError):
        calculate(spec)


def test_sample_rules_preserve_closed_stores_and_explain_missing_rows(tmp_path):
    from misaka.core.research.recompute import calculate

    f = tmp_path / "table.csv"
    f.write_text("T,F,P,A,B,STATUS,W,W2\n1,3,2,7,4,1,5,5\n1,2,2,.,.,3,6,.\n"
                 "0,1,4,2,2,1,5,6\n0,2,2,4,2,1,4,5\n0,.,2,4,4,1,3,8\n1,1,2,3,2,1,3,.\n",
                 encoding="utf-8")
    spec = {"op":"did", "before":{"F":1,"P":.5}, "after":{"A":1,"B":.5}, "group":"T",
            "required":["W","W2"],"closed":{"field":"STATUS","equals":3,"exempt":["W2"]}}
    data = calculate(spec,f)
    assert data["n"] == 4 and data["excluded"] == 2
    assert data["value"] == pytest.approx(0)
    assert data["se"] == pytest.approx(math.sqrt(17))
    fit = calculate({**spec,"op":"ols"},f)
    assert fit["value"] == pytest.approx(0) and fit["se"] == pytest.approx(math.sqrt(17))
    assert fit["n"] == data["n"] and fit["sample_sha256"] == data["sample_sha256"]
    with pytest.raises(ValueError):
        calculate({**spec,"op":"ols","controls":["T"]},f)
    with pytest.raises(ValueError):
        calculate({**spec,"required":["NONEXISTENT"]},f)


def test_fixed_width_uses_one_based_inclusive_spans(tmp_path):
    from misaka.core.research.recompute import calculate

    f = tmp_path / "raw.dat"
    f.write_text("11 12  3\n21 19  4\n31  .  5\n", encoding="ascii")
    result = calculate({"op":"sum","field":"WAGE","columns":{"WAGE":[4,5]}},f)
    assert result["value"] == 31 and result["excluded"] == 1
