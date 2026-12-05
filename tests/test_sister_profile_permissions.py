"""Creation and permission feedback for personal Sister directories."""

import builtins
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from misaka.cli import setup_wizard
from misaka.config import product
from misaka.core.network import roster


@pytest.mark.parametrize("args,interactive", [
    (["create", "Maeve"], False), (["setup", "sisters"], False), (["setup"], False),
    (["setup", "--", "sisters"], False), (["setup", "--"], False),
    (["create", "Maeve"], True), (["setup", "sisters"], True), ([], True),
])
def test_first_elevated_start_stops_before_creating_the_home(tmp_path, monkeypatch, capsys, args, interactive):
    from misaka.cli import app
    target = tmp_path / "fresh-home"
    monkeypatch.setenv("MISAKA_HOME", str(target))
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: interactive)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: interactive)
    monkeypatch.setattr(setup_wizard, "configured_anywhere", lambda: False)
    monkeypatch.setattr(setup_wizard, "model_saved", lambda: False)
    def decline(question):
        assert interactive and not target.exists()
        assert "[y/N]" in question
        return ""
    monkeypatch.setattr("builtins.input", decline)
    assert app.main(["--offline", *args]) == 1
    assert not target.exists()
    error = capsys.readouterr().err
    assert str(target / "profiles" / "sisters") in error and "regular terminal" in error


@pytest.mark.parametrize("elevated", [False, True])
def test_first_create_without_or_with_explicit_elevation_consent(tmp_path, monkeypatch, capsys, elevated):
    from misaka.cli import app
    target = tmp_path / "fresh-home"
    root = target / "profiles" / "sisters"
    previous_root = tmp_path / "previous-home" / "profiles" / "sisters"
    monkeypatch.setenv("MISAKA_HOME", str(target))
    # The CLI may be called after roster was imported for a different home.
    monkeypatch.setattr(roster, "ROOT", str(previous_root))
    monkeypatch.setattr(roster, "_windows_elevated", lambda: elevated)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    prompts = []
    def answer(question):
        if "[y/N]" in question:
            assert elevated and not target.exists()
            prompts.append(question)
            return "yes"
        return ""
    monkeypatch.setattr("builtins.input", answer)
    with pytest.raises(SystemExit) as exit_info:
        app.main(["--offline", "create", "Maeve"])
    assert exit_info.value.code == 0
    assert len(prompts) == int(elevated)
    assert not previous_root.exists()
    assert capsys.readouterr().err.count("elevated") == int(elevated)
    assert roster.roster_names(root) == ["Maeve"]
    assert (root / "Maeve" / "DESCRIBE.md").is_file()


@pytest.mark.parametrize("args", [["setup", "sisters"], []])
def test_explicit_consent_reaches_the_wizard_once(tmp_path, monkeypatch, capsys, args):
    from misaka.cli import app
    from misaka.ui.panel import ghostty

    target = tmp_path / "fresh-home"
    root = target / "profiles" / "sisters"
    monkeypatch.setenv("MISAKA_HOME", str(target))
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(setup_wizard, "configured_anywhere", lambda: False)
    monkeypatch.setattr(setup_wizard, "model_saved", lambda: False)
    monkeypatch.setattr(setup_wizard.ui, "run_steps", lambda steps: dict(steps)["Roles"]())
    monkeypatch.setattr(setup_wizard.Wizard, "_sister_model", lambda self: None)
    monkeypatch.setattr(setup_wizard.Wizard, "summary", lambda self: None)
    monkeypatch.setattr(setup_wizard, "prompt_yes_no", lambda *args: False)
    responses = iter(["Maeve", ""])
    monkeypatch.setattr(setup_wizard, "prompt", lambda *args: next(responses))
    monkeypatch.setattr(ghostty, "unavailable", lambda: None)
    monkeypatch.setitem(app.COMMANDS, "panel", lambda args: 0)
    def consent(question):
        assert not target.exists() and "[y/N]" in question
        return "y"
    monkeypatch.setattr("builtins.input", consent)
    if args:
        with pytest.raises(SystemExit) as result:
            app.main(args)
        assert result.value.code == 0
    else:
        assert app.main(args) == 0
    output = capsys.readouterr()
    assert (output.out + output.err).count("This Windows process is elevated") == 1
    assert roster.roster_names(root) == ["Maeve"]


@pytest.mark.parametrize("command", [[], ["setup"], ["create"]])
def test_help_does_not_create_profiles_or_request_consent(tmp_path, monkeypatch, command):
    from misaka.cli import app
    target = tmp_path / "fresh-home"
    monkeypatch.setenv("MISAKA_HOME", str(target))
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True)
    with pytest.raises(SystemExit) as result:
        app.main([*command, "--help"])
    assert result.value.code == 0 and not target.exists()


@pytest.mark.parametrize("args,configured,saved,expected", [
    ([], True, False, ["panel"]), ([], False, True, ["model", "panel"]),
    (["setup", "model"], False, False, ["model"]),
])
def test_startup_outside_the_roles_wizard_keeps_its_route(tmp_path, monkeypatch, args, configured, saved, expected):
    from misaka.cli import app
    from misaka.ui.panel import ghostty
    target = tmp_path / "fresh-home"
    monkeypatch.setenv("MISAKA_HOME", str(target))
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda question: pytest.fail(question))
    monkeypatch.setattr(setup_wizard, "configured_anywhere", lambda: configured)
    monkeypatch.setattr(setup_wizard, "model_saved", lambda: saved)
    calls = []
    monkeypatch.setattr(setup_wizard, "run", lambda section: calls.append(section) or 0)
    monkeypatch.setattr(ghostty, "unavailable", lambda: None)
    monkeypatch.setitem(app.COMMANDS, "panel", lambda args: calls.append("panel") or 0)
    if args:
        with pytest.raises(SystemExit) as result:
            app.main(args)
        assert result.value.code == 0
    else:
        assert app.main([]) == 0
    assert calls == expected


@pytest.mark.parametrize("elevated", [False, True])
def test_create_warns_before_writing_only_when_elevated(tmp_path, monkeypatch, capsys, elevated):
    monkeypatch.setattr(roster, "_windows_elevated", lambda: elevated, raising=False)
    real_open = builtins.open
    def check_notice(path, mode="r", *args, **kwargs):
        if Path(path).name == "SOUL.md" and mode == "w":
            output = capsys.readouterr().err
            if elevated:
                assert "elevated" in output and str(tmp_path) in output
            else:
                assert not output
        return real_open(path, mode, *args, **kwargs)
    with patch("builtins.open", side_effect=check_notice):
        assert roster.create_sister("Seth", root=str(tmp_path))[0]


def test_setup_warns_once_for_two_sisters(tmp_path, monkeypatch):
    monkeypatch.setattr(roster, "ROOT", str(tmp_path))
    monkeypatch.setitem(product.CFG, "profiles_root", str(tmp_path))
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True, raising=False)
    wizard = setup_wizard.Wizard()
    monkeypatch.setattr(wizard, "_sister_model", lambda: None)
    prompts = iter(["Maeve", "", "Intel", ""])
    more = iter([True, False])
    monkeypatch.setattr(setup_wizard, "prompt", lambda *args: next(prompts))
    monkeypatch.setattr(setup_wizard, "prompt_yes_no", lambda *args: next(more))
    with patch.object(setup_wizard.ui, "print_warning") as warn:
        wizard.sisters()
    warn.assert_called_once()
    assert str(tmp_path) in warn.call_args.args[0]
    assert wizard.state["sisters"] == ["Maeve", "Intel"]


def test_missing_root_and_denied_listing_are_distinct(tmp_path, monkeypatch):
    monkeypatch.setitem(product.CFG, "profiles_root", str(tmp_path))
    assert not roster.roster_names(tmp_path / "missing")
    with patch("os.scandir", side_effect=PermissionError("access denied")), \
            patch("os.listdir", side_effect=PermissionError("access denied")):
        for read in (lambda: roster.roster_names(tmp_path), product.sisters):
            with pytest.raises(PermissionError) as denied:
                read()
            assert str(tmp_path) in str(denied.value)
            assert "list" in str(denied.value)


def test_unreadable_profile_names_the_file_and_recovery_guide(tmp_path):
    assert roster.describe("Maeve", tmp_path) == (None, None)
    with patch("builtins.open", side_effect=PermissionError("access denied")):
        message, body = roster.describe("Maeve", tmp_path)
    assert body is None and str(tmp_path / "Maeve" / "DESCRIBE.md") in message
    assert "permission" in message.lower()


def test_unreadable_profile_in_routing_catalog_does_not_publish_its_local_path(tmp_path):
    (tmp_path / "Seth").mkdir()
    with patch("builtins.open", side_effect=PermissionError("access denied")), patch.object(roster, "allies", return_value={}):
        [entry] = roster.routing_catalog(tmp_path)
    assert "permission" in entry["description"].lower() and str(tmp_path) not in entry["description"]


async def test_chat_can_start_when_the_sister_catalog_cannot_be_listed(tmp_path):
    from misaka.core.network.wiring import capabilities
    part = capabilities.SisterCapabilitiesPart(str(tmp_path))
    sections = {}
    denied = product.ProfilePermissionError("list", tmp_path)
    with patch.object(capabilities, "routing_catalog", side_effect=denied):
        await part.before_agent_start({"systemPromptOptions": {"sections": sections}}, None)
    note = sections["sister_capabilities"]
    assert "permission" in note.lower() and str(tmp_path) not in note


@pytest.mark.parametrize("denied_mode", ["w", "r"])
def test_partial_create_can_be_retried_after_fixing_permissions(tmp_path, denied_mode):
    real_open = builtins.open
    def deny_describe(path, mode="r", *args, **kwargs):
        if Path(path).name == "DESCRIBE.md" and mode == denied_mode:
            assert not roster.roster_names(tmp_path)
            raise PermissionError(13, "access denied", str(path))
        return real_open(path, mode, *args, **kwargs)
    with patch("builtins.open", side_effect=deny_describe):
        ok, reason = roster.create_sister("Seth", root=tmp_path)
    assert not ok and str(tmp_path / "Seth" / "DESCRIBE.md") in reason
    assert roster.create_sister("Seth", root=tmp_path)[0]


def test_create_returns_write_failure_with_actual_path(tmp_path):
    path = tmp_path / "Seth" / "skills"
    with patch("os.makedirs", side_effect=PermissionError(13, "access denied", str(path))):
        ok, reason = roster.create_sister("Seth", root=tmp_path)
    assert not ok and str(path) in reason and "permission" in reason.lower()
