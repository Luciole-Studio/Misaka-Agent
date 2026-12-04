"""Creation and permission feedback for personal Sister directories."""

import builtins
from pathlib import Path
from unittest.mock import patch

import pytest

from misaka.cli import setup_wizard
from misaka.config import product
from misaka.core.network import roster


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
