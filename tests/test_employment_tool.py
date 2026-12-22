"""Survey formulas stay auditable without copying the paper's results into prompts."""
import importlib.util
import json
import zipfile
from pathlib import Path

import pytest


def _module():
    path = Path(__file__).resolve().parents[1] / "examples" / "context-engineering" / "employment_tool.py"
    spec = importlib.util.spec_from_file_location("employment_tool", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = _module()


@pytest.fixture
def survey(tmp_path):
    fields = ["SHEET", "STATE", "STATUS2", "EMPFT", "EMPPT", "NMGRS", "EMPFT2", "EMPPT2", "NMGRS2"]
    rows = [
        "1 0 1 10 2 1 12 4 1",
        "2 0 3 8 4 1 0 0 0",
        "1 1 1 10 2 3 12 4 1",
        "3 1 2 4 2 2 . . 3",
        "4 1 0 6 2 2 . . .",
    ]
    raw = "\n".join("".join(f"{v:>4}" for v in line.split()) for line in rows)
    book = "\n".join(f"{name} {i * 4 + 1} {i * 4 + 4}" for i, name in enumerate(fields))
    (tmp_path / "codebook.txt").write_text(book, encoding="utf-8")
    (tmp_path / "public-table.txt").write_text(
        "\t".join(fields) + "\n" + "\n".join(line.replace(" ", "\t") for line in rows), encoding="utf-8")
    archive = tmp_path / "survey.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("codebook", book)
        z.writestr("public.dat", raw)
        z.writestr("check.sas", "EMPTOT=EMPPT*.25+EMPFT+NMGRS;\n"
                               "EMPTOT2=EMPPT2*.25+EMPFT2+NMGRS2;\nDEMP=EMPTOT2-EMPTOT;;")
    return tmp_path, archive


async def test_explicit_archive_reuses_survey_definition_and_tracks_status(survey):
    folder, archive = survey
    tools = []
    tool.add_employment_tool(tools, folder, survey_archive=archive)
    result = await tools[0].execute("call", {"source_policy": "survey"}, None, None, None)
    report = json.loads(result["content"][0]["text"])
    assert report["check.sas lines"]["1"].startswith("EMPTOT=EMPPT*.25")
    assert report["available"]["1"]["stores"] == [3, 1]
    assert report["paired"]["1"]["change"] == .5
    assert report["paired"]["0"]["change"] == -3.75
    assert report["paired"]["change_1_minus_0"] == 4.25
    assert report["paired_STATUS2_2_4_5_as_zero"]["1"]["stores"] == [2, 2]
    assert report["paired_STATUS2_2_4_5_as_zero"]["1"]["means"][1] == 7
    assert report["all wave 2 components zero by STATUS2"] == {"3": 1}
    assert report["store_ids"] == {"rows": 5, "distinct_STATE_SHEET": 5, "repeated_SHEET": ["1"]}
    assert len(result["details"]["sources"]["public.dat"]) == 64


async def test_custom_weights_remain_available_without_authorizing_archive(survey):
    folder, _ = survey
    tools = []
    tool.add_employment_tool(tools, folder)
    with pytest.raises(ValueError, match="not authorized"):
        await tools[0].execute("survey", {"source_policy": "survey"}, None, None, None)
    params = tool.Selection(balanced=True, part_time_weight=.5, include_managers=False)
    result = await tools[0].execute("custom", params, None, None, None)
    assert json.loads(result["content"][0]["text"])[2]["mean_FTE"] == 11


def test_survey_refuses_mismatched_data_and_unknown_formula(survey):
    folder, archive = survey
    table = folder / "public-table.txt"
    table.write_text(table.read_text().replace("10", "40", 1))
    with pytest.raises(ValueError, match="differs"):
        tool.survey_summary(folder, archive)
    with pytest.raises(ValueError, match="resolve"):
        tool._formula("EMPTOT=unsupported;")


def test_display_rounding_distinguishes_three_subtraction_orders():
    result = {"0": {"means": [10.004, 8.996], "change": -1.008},
              "1": {"means": [10.003, 10.009], "change": .006},
              "change_1_minus_0": 1.014}
    paths = tool.display_comparison(result)
    assert paths["direct_state_changes_and_contrast"] == ["-1.01", "0.01", "1.01"]
    assert paths["from_displayed_means"] == ["-1.00", "0.01", "1.01"]
    assert paths["from_rounded_state_changes"] == "1.02"
