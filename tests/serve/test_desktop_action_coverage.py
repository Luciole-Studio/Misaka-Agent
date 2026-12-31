"""Changes to CLI operations and GUI aliases need an explicit coverage decision."""

import copy

import pytest

from scripts import check_desktop_actions as coverage


@pytest.fixture(scope="module")
def shipped():
    return coverage.inventory()


@pytest.mark.parametrize("catalog,old", [
    ("lcmOperations", "lcm.doctor.repair.apply"),
    ("mcpOperations", "mcp.tools.reconcile"),
])
def test_replacing_one_service_operation_invalidates_reference(shipped, catalog, old):
    changed = copy.deepcopy(shipped)
    changed[catalog].remove(old)
    changed[catalog].add(old + ".renamed")
    assert coverage.document(changed) != coverage.document(shipped)


def test_current_reference_matches_the_actual_parser_and_desktop_actions(shipped):
    assert coverage.document(shipped) == coverage.DOC.read_text(encoding="utf-8")
    assert set(shipped["operations"]["read act"]) == {
        name.split(".", 1)[1] for name in shipped["actions"] if name.startswith("read.")
    }
    assert {"chat", "doctor", "research", "read", "lcm", "mcp", "goal"} <= shipped[
        "operations"
    ][""]
    assert {"new --carry", "debug"} <= shipped["slash"]["直接分派"]
    assert {"--desk", "--stop"} <= shipped["flags"]["research"]
    assert "theme" in shipped["operations"][""] and "theme" in shipped["bundled"]
    assert shipped["operations"]["theme"] == {"list", "import", "export", "delete"}
    assert shipped["flags"]["theme import"] == {"--id", "--label"}
    assert "theme-packs" in shipped["slash"]["随包扩展"]
    assert {"session.clone", "session.fork", "session.compact"} == {
        action
        for action, (_, _, effect) in shipped["actions"].items()
        if effect == "session"
    }


@pytest.mark.parametrize(
    "group,key",
    [
        ("operations", ""),
        ("operations", "skills"),
        ("operations", "theme"),
        ("operations", "read act"),
        ("slash", "随包扩展"),
        ("slash", "核心"),
        ("slash", "动态"),
        ("slash", "直接分派"),
    ],
)
def test_unreviewed_commands_cannot_inherit_an_existing_status(shipped, group, key):
    changed = copy.deepcopy(shipped)
    changed[group][key].add("unregistered")
    with pytest.raises(ValueError, match="unregistered"):
        coverage.document(changed)


def test_unmapped_action_cannot_be_accepted_by_regenerating_the_file(shipped):
    changed = copy.deepcopy(shipped)
    changed["actions"]["demo"] = ("demo", "新动作", "open")
    with pytest.raises(ValueError, match="demo"):
        coverage.document(changed)


def test_skills_catalog_cannot_drift_from_the_parser_or_typed_rows(shipped):
    assert len(shipped["skillOperations"]) == 57
    changed = copy.deepcopy(shipped)
    changed["operations"]["skills"].add("unregistered")
    with pytest.raises(ValueError, match="unregistered"):
        coverage.document(changed)
    changed = copy.deepcopy(shipped)
    changed["skillOperations"].pop("scan")
    with pytest.raises(ValueError, match="scan"):
        coverage.document(changed)


def test_lcm_maintenance_group_cannot_disappear_from_the_service(shipped):
    changed = copy.deepcopy(shipped)
    changed["lcmOperations"].remove("lcm.backup")
    with pytest.raises(ValueError, match="backup"):
        coverage.document(changed)


def test_web_catalog_cannot_omit_a_cli_operation(shipped):
    changed = copy.deepcopy(shipped)
    changed["webOperations"].pop("configure")
    with pytest.raises(ValueError, match="configure"):
        coverage.document(changed)


@pytest.mark.parametrize("service,name", [("web", "gateway-login"), ("skills", "hub-publish")])
def test_restricted_commands_must_match_the_service_decision(shipped, service, name):
    changed = copy.deepcopy(shipped)
    if service == "web":
        changed["webOperations"][name] = "supported"
    else:
        changed["skillOperations"][name]["support"] = "supported"
    with pytest.raises(ValueError, match=name):
        coverage.document(changed)


def test_argument_alias_and_route_changes_invalidate_the_checked_in_result(shipped):
    expected = coverage.document(shipped)
    changed = copy.deepcopy(shipped)
    changed["flags"]["research"].add("--unreviewed")
    assert coverage.document(changed) != expected
    changed = copy.deepcopy(shipped)
    changed["actions"]["research"] = ("other", "新建研究", "open")
    assert coverage.document(changed) != expected


def test_action_contract_metadata_cannot_be_omitted(shipped):
    changed = copy.deepcopy(shipped)
    del changed["contracts"]["chat"]["modelPolicy"]
    with pytest.raises(ValueError, match="modelPolicy"):
        coverage.document(changed)


def test_action_parameter_contract_cannot_be_incomplete(shipped):
    changed = copy.deepcopy(shipped)
    del changed["contracts"]["doc.verify"]["parameters"][0]["descriptionKey"]
    with pytest.raises(ValueError, match="descriptionKey"):
        coverage.document(changed)


def test_every_action_has_a_unique_contract_and_gui_path(shipped):
    contracts = shipped["contracts"]
    assert set(contracts) == set(shipped["actions"])
    assert len({row["guiPath"] for row in contracts.values()}) == len(contracts)
    assert all(row["contractVersion"] == 1 for row in contracts.values())
