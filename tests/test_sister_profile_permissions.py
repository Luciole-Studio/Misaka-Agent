"""Creation and permission feedback for personal Sister directories."""

import builtins
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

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
    monkeypatch.setattr(roster, "ROOT", str(previous_root), raising=False)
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


@pytest.mark.parametrize("interactive,answer,created", [(False, "", False), (True, "", False), (True, "yes", True)])
def test_elevated_create_checks_consent_in_an_existing_root(tmp_path, monkeypatch, capsys, interactive, answer, created):
    from misaka.cli import app

    root = tmp_path / "profiles" / "sisters"
    root.mkdir(parents=True)
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: interactive)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: interactive)
    confirmations = []

    def reply(question):
        assert interactive
        if "[y/N]" in question:
            confirmations.append(question)
            assert not (root / "Maeve").exists()
            return answer
        return ""

    monkeypatch.setattr("builtins.input", reply)
    before = set(tmp_path.rglob("*"))
    try:
        code = app.main(["create", "Maeve"])
    except SystemExit as result:
        code = result.code
    assert (root / "Maeve" / "DESCRIBE.md").is_file() is created
    assert code == (0 if created else 1)
    if not created:
        assert set(tmp_path.rglob("*")) == before
    assert len(confirmations) == int(interactive)
    assert str(root) in capsys.readouterr().err


@pytest.mark.parametrize("section", [[], ["sisters"]])
def test_noninteractive_elevated_setup_does_not_seed_existing_homes(tmp_path, monkeypatch, section):
    from misaka.cli import app

    root = tmp_path / "profiles" / "sisters"
    root.mkdir(parents=True)
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    before = set(tmp_path.rglob("*"))
    try:
        code = app.main(["setup", *section])
    except SystemExit as result:
        code = result.code
    assert code == 1
    assert set(tmp_path.rglob("*")) == before


def test_first_elevated_consent_cannot_authorize_a_different_home(tmp_path, monkeypatch):
    from misaka.cli import app

    first, second = tmp_path / "first", tmp_path / "second"
    monkeypatch.setenv("MISAKA_HOME", str(first))
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    def reply(question):
        if "[y/N]" in question:
            assert not first.exists() and not second.exists()
            monkeypatch.setenv("MISAKA_HOME", str(second))
            return "yes"
        return ""

    monkeypatch.setattr("builtins.input", reply)
    try:
        code = app.main(["create", "Maeve"])
    except SystemExit as exit_info:
        code = exit_info.code
    assert not first.exists() and not second.exists()
    assert code == 1


@pytest.mark.parametrize("accepted", [False, True])
def test_elevated_setup_checks_consent_before_adding_to_an_existing_roster(tmp_path, monkeypatch, accepted):
    from misaka.cli import app

    root = tmp_path / "profiles" / "sisters"
    (root / "Intel").mkdir(parents=True)
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True)
    monkeypatch.setattr(setup_wizard.Wizard, "_sister_model", lambda self: None)
    answers = iter(["Maeve", ""])
    monkeypatch.setattr(setup_wizard, "prompt", lambda *args: next(answers))
    confirmations = []

    def choose(question, default=True):
        if "administrator permissions" in question:
            assert not default
            assert not (root / "Maeve").exists()
            confirmations.append(question)
            return accepted
        return question == "Add another Sister?"

    monkeypatch.setattr(setup_wizard, "prompt_yes_no", choose)
    with pytest.raises(SystemExit) as result:
        app.main(["setup", "sisters"])
    assert result.value.code == 0
    assert (root / "Maeve" / "DESCRIBE.md").is_file() is accepted
    assert len(confirmations) == 1


def _create_command_context(choice):
    ui = SimpleNamespace(input=AsyncMock(return_value="archive research"), select=AsyncMock(side_effect=choice),
                         confirm=AsyncMock(return_value=True), notify=Mock())
    runtime = SimpleNamespace(getAvailableSnapshot=list)
    return SimpleNamespace(ui=ui, modelRegistry=SimpleNamespace(modelRuntime=runtime))


@pytest.mark.parametrize("accepted", [False, True])
async def test_elevated_slash_create_defaults_to_no(tmp_path, monkeypatch, accepted):
    root = tmp_path / "profiles" / "sisters"
    root.mkdir(parents=True)
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(roster, "ROOT", str(root), raising=False)
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True)
    confirmations = []

    async def choose(title, choices):
        if "administrator permissions" in title:
            assert choices[0] == "No"
            assert str(root) in title
            assert not (root / "Maeve").exists()
            confirmations.append(title)
            return "Yes" if accepted else choices[0]
        return roster.DEFAULT_CHOICE

    context = _create_command_context(choose)
    await roster.commands()[0].handler("Maeve", context)
    assert (root / "Maeve" / "DESCRIBE.md").is_file() is accepted
    assert len(confirmations) == 1


async def test_slash_create_uses_current_home_for_duplicate_check_prompt_and_write(tmp_path, monkeypatch):
    old_root = tmp_path / "old" / "profiles" / "sisters"
    (old_root / "Maeve").mkdir(parents=True)
    target = tmp_path / "current"
    root = target / "profiles" / "sisters"
    monkeypatch.setenv("MISAKA_HOME", str(target))
    monkeypatch.setattr(roster, "ROOT", str(old_root), raising=False)
    monkeypatch.setattr(roster, "_windows_elevated", lambda: False)
    context = _create_command_context(lambda *_: roster.DEFAULT_CHOICE)

    await roster.commands()[0].handler("Maeve", context)

    assert (root / "Maeve" / "DESCRIBE.md").is_file()
    assert not (old_root / "Maeve" / "DESCRIBE.md").exists()
    assert str(root / "Maeve") in context.ui.confirm.call_args.args[1]
    assert roster.roster_names() == ["Maeve"]


def test_setup_summary_reads_the_same_root_as_sister_creation(tmp_path, monkeypatch):
    previous = tmp_path / "old" / "profiles" / "sisters"
    (previous / "Intel").mkdir(parents=True)
    target = tmp_path / "current"
    root = target / "profiles" / "sisters"
    monkeypatch.setenv("MISAKA_HOME", str(target))
    monkeypatch.setattr(roster, "ROOT", str(previous), raising=False)
    monkeypatch.setattr(roster, "_windows_elevated", lambda: False)
    wizard = setup_wizard.Wizard()
    monkeypatch.setattr(wizard, "_sister_model", lambda: None)
    answers = iter(["Maeve", ""])
    monkeypatch.setattr(setup_wizard, "prompt", lambda *args: next(answers))
    monkeypatch.setattr(setup_wizard, "prompt_yes_no", lambda *args: False)
    monkeypatch.setattr(setup_wizard, "find_tool", lambda _: None)

    wizard.sisters()
    assert (root / "Maeve" / "DESCRIBE.md").is_file()
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "after"))
    with patch.object(setup_wizard.ui, "print_check") as report:
        wizard.summary()
    report.assert_any_call(True, "sisters", "Maeve")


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
    monkeypatch.setattr(ghostty, "unavailable", lambda: "test fixture opens chat in the same process")

    def after_setup(args):
        assert (root / "Maeve" / "DESCRIBE.md").is_file()
        assert roster.elevation_notice(root), "the next creation must get its own consent"
        return 0

    monkeypatch.setitem(app.COMMANDS, "chat", after_setup)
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


def test_elevated_writer_requires_consent_for_its_root_even_without_a_ui(tmp_path, monkeypatch):
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True)
    root = tmp_path / "sisters"
    with roster.confirmed_elevation(tmp_path / "other-sisters"):
        ok, reason = roster.create_sister("Seth", root=root)
    assert not ok and "elevated" in reason and str(root) in reason
    assert not root.exists()

    with roster.confirmed_elevation(root):
        assert roster.create_sister("Seth", root=root)[0]
    assert (root / "Seth" / "DESCRIBE.md").is_file()
    assert not roster.create_sister("Maeve", root=root)[0]
    assert roster.roster_names(root) == ["Seth"]


def test_setup_warns_once_for_two_sisters(tmp_path, monkeypatch):
    monkeypatch.setitem(product.CFG, "profiles_root", str(tmp_path))
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True, raising=False)
    wizard = setup_wizard.Wizard()
    monkeypatch.setattr(wizard, "_sister_model", lambda: None)
    prompts = iter(["Maeve", "", "Intel", ""])
    more = iter([True, False])
    monkeypatch.setattr(setup_wizard, "prompt", lambda *args: next(prompts))
    def choose(question, default=True):
        if "administrator permissions" in question:
            assert not default
            return True
        return next(more)

    monkeypatch.setattr(setup_wizard, "prompt_yes_no", choose)
    with patch.object(setup_wizard.ui, "print_warning") as warn:
        wizard.sisters()
    warn.assert_called_once()
    assert str(tmp_path) in warn.call_args.args[0]
    assert wizard.state["sisters"] == ["Maeve", "Intel"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows profile names")
@pytest.mark.parametrize("sid", ["Maeve.", "NUL", "AUX.notes", "LAST-ORDER", "Last_Order"])
def test_create_cli_rejects_ids_that_cannot_be_registered_as_entered(tmp_path, monkeypatch, capsys, sid):
    from misaka.cli import app

    target = tmp_path / "home"
    monkeypatch.setenv("MISAKA_HOME", str(target))
    monkeypatch.setattr(roster, "_windows_elevated", lambda: False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    with pytest.raises(SystemExit) as exited:
        app.main(["create", sid, "--desc", "Review a source"])
    assert exited.value.code == 1
    assert "Invalid Sister ID" in capsys.readouterr().out
    assert roster.roster_names(target / "profiles" / "sisters") == []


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


@pytest.mark.parametrize("sid,expected", [
    ("Maeve", "already registered"),
    ("NUL" if sys.platform == "win32" else "last-order", "Invalid Sister ID"),
])
def test_elevated_create_rejects_invalid_or_duplicate_id_before_prompting_in_existing_root(
    tmp_path, monkeypatch, capsys, sid, expected
):
    from misaka.cli import app

    root = tmp_path / "profiles" / "sisters"
    (root / "Maeve").mkdir(parents=True)
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda question: pytest.fail(f"unexpected prompt: {question}"))
    with pytest.raises(SystemExit) as exited:
        app.main(["create", sid])
    assert exited.value.code == 1
    assert expected in capsys.readouterr().out


def test_layout_ensure_creates_profiles_root_when_elevated(tmp_path, monkeypatch):
    import os

    from misaka.config import layout
    from misaka.utils import windows_security

    healed = []
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(windows_security, "is_windows_elevated", lambda: True)
    monkeypatch.setattr(
        windows_security, "heal_windows_acl",
        lambda path, **kwargs: (healed.append((str(path), kwargs.get("real_home"))), (True, ""))[1],
    )
    layout.ensure()
    # An elevated process would otherwise leave a directory the regular account cannot open.
    assert (tmp_path / "profiles" / "sisters").is_dir()
    assert healed == [(str(tmp_path / "profiles" / "sisters"), os.path.realpath(str(tmp_path)))]
    assert roster.roster_names(str(tmp_path / "profiles" / "sisters")) == []


def test_elevated_create_rejects_invalid_id_before_initializing_fresh_home(tmp_path, monkeypatch, capsys):
    from misaka.cli import app
    from misaka.utils import windows_security

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(windows_security, "is_windows_elevated", lambda: True)
    monkeypatch.setattr("builtins.input", lambda question: pytest.fail(f"unexpected prompt: {question}"))
    bad = "CON" if sys.platform == "win32" else "last-order"
    with pytest.raises(SystemExit) as exited:
        app.main(["create", bad])
    assert exited.value.code == 1
    assert "Invalid Sister ID" in capsys.readouterr().out
    assert not (tmp_path / "profiles" / "sisters").exists()


def test_setup_sisters_returns_nonzero_when_creation_fails_and_preserves_existing(tmp_path, monkeypatch):
    from misaka.cli import setup_wizard

    root = tmp_path / "profiles" / "sisters"
    assert roster.create_sister("Alice", root=root)[0]
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(roster, "_windows_elevated", lambda: False)

    # User says yes to add another Sister, enters "Bob", fails with permission denied, declines retry.
    yes_no = iter([True, False])
    prompts = iter(["Bob", "Sociology"])
    monkeypatch.setattr(setup_wizard, "prompt_yes_no", lambda *_a, **_k: next(yes_no))
    monkeypatch.setattr(setup_wizard, "prompt", lambda *_a, **_k: next(prompts))
    monkeypatch.setattr(setup_wizard.Wizard, "_sister_model", lambda self: None)
    monkeypatch.setattr(roster, "create_sister", lambda *_a, **_k: (False, "Permission denied writing Sister profile"))
    successes = []
    monkeypatch.setattr(setup_wizard.ui, "print_success", lambda msg, *_a, **_k: successes.append(msg))

    code = setup_wizard.run("sisters")
    assert code == 1
    assert not any("Roles done" in s for s in successes)
    assert roster.roster_names(root) == ["Alice"]


@pytest.mark.parametrize("existing_root", [False, True])
def test_elevated_confirmed_create_triggers_windows_acl_self_heal(tmp_path, monkeypatch, existing_root):
    healed = []
    monkeypatch.setattr(roster, "_windows_elevated", lambda: True)
    monkeypatch.setattr(
        roster,
        "heal_windows_profile_acl",
        lambda path, **_kwargs: (healed.append(str(path)), (True, ""))[1],
    )
    root = tmp_path / "profiles" / "sisters"
    if existing_root:
        root.mkdir(parents=True)
    with roster.confirmed_elevation(root):
        ok, msg = roster.create_sister("Katie", root=root, specialty="Sports sociology")
    assert ok, msg
    # An existing root keeps its other Sisters' permissions; only a root this call created is repaired.
    expected = [str(root / "Katie")] if existing_root else [str(root), str(root / "Katie")]
    assert healed == expected


@pytest.mark.parametrize("failure", ["settings", "home", "env"])
def test_doctor_reaches_registered_repair_when_home_startup_fails(tmp_path, monkeypatch, failure):
    from misaka.cli import app
    from misaka.config import home, product
    from misaka.extensions import windows_repair

    def unusable():
        raise PermissionError("isolated home is not readable")

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    if failure == "settings":
        monkeypatch.setattr(product, "validate_settings", unusable)
    elif failure == "home":
        monkeypatch.setattr(home, "ensure", unusable)
    else:
        home.path("env").write_text("missing-assignment\n", encoding="utf-8")
    called = []

    def repair(target, *, allow_uac):
        called.append((target, allow_uac))
        return {"ok": True, "message": "repair reached"}

    monkeypatch.setattr(windows_repair, "repair_profile_permissions", repair)
    assert app.main(["doctor", "--fix-permissions", "--target", str(tmp_path), "--no-uac"]) == 0
    assert called == [(str(tmp_path), False)]


def test_setup_sisters_skips_taken_numbers_on_every_prompt(tmp_path, monkeypatch):
    from misaka.cli import setup_wizard

    root = tmp_path / "profiles" / "sisters"
    (root / "10033").mkdir(parents=True)
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    decisions = iter([True, True, False])
    monkeypatch.setattr(setup_wizard, "prompt_yes_no", lambda *_args: next(decisions))
    monkeypatch.setattr(setup_wizard.Wizard, "_sister_model", lambda self: None)
    defaults = []

    def accept(question, default):
        if question == "Sister ID":
            defaults.append(default)
        return default

    monkeypatch.setattr(setup_wizard, "prompt", accept)
    wizard = setup_wizard.Wizard()
    wizard.sisters()
    assert defaults == ["10032", "10034"]
    assert wizard.state["sisters_failed"] is False


def test_dot_folders_such_as_obsidian_are_not_sisters(tmp_path):
    root = tmp_path / "sisters"
    for name in ("Katie", ".obsidian", ".git", product.SISTER_STAGING_PREFIX + "abc"):
        (root / name).mkdir(parents=True)
    (root / "notes.md").write_text("x", encoding="utf-8")
    assert product.sisters(str(root)) == {"Katie"}
    assert roster.roster_names(root=str(root)) == ["Katie"]
