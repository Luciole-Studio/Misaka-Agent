"""Tests for windows_repair and research_recovery bundled extensions."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from misaka import extensions
from misaka.ai.types import AssistantMessage, Usage, UsageCost
from misaka.ai.utils.diagnostics import recordProviderFailure, trackProviderRequest
from misaka.core.platform import repo, tasks
from misaka.core.research import recovery, runs
from misaka.extensions import research_recovery, windows_repair
from misaka.utils import windows_security


class _FakeHarness:
    def __init__(self):
        self.tools = {}
        self.hooks = {}
        self.sent_user_messages = []

    def registerTool(self, tool):
        self.tools[tool.name] = tool

    def on(self, event, fn):
        self.hooks[event] = fn

    def sendUserMessage(self, content, options=None):
        self.sent_user_messages.append((content, dict(options or {})))


def test_extensions_discover_and_command_registration(tmp_path):
    from misaka.config import home
    from misaka.core.wiring import SessionSpec

    cmds = extensions.commands()
    assert "doctor" in cmds
    lo_spec = SessionSpec(
        role="last_order",
        profile_dir=str(home.path("roles_root") / "last_order"),
        kind="foreground",
        workspace=str(tmp_path),
    )
    sister_spec = SessionSpec(
        role="sisters/Katie",
        profile_dir=str(home.path("profiles_root") / "Katie"),
        kind="foreground",
        workspace=str(tmp_path),
    )
    lo_names = {item["name"] for item in extensions.discover(lo_spec)}
    sister_names = {item["name"] for item in extensions.discover(sister_spec)}
    assert "windows_repair" in lo_names
    assert "research_recovery" in lo_names
    assert "windows_repair" not in sister_names
    assert "research_recovery" not in sister_names


def test_windows_repair_rejects_paths_outside_misaka_home(tmp_path, monkeypatch):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("MISAKA_HOME", str(home_dir))

    res = windows_repair.repair_profile_permissions(outside, allow_uac=False)
    assert res["ok"] is False
    assert res["method"] == "rejected"
    assert "restricted strictly to MISAKA home" in res["message"]


async def test_windows_repair_tool_requires_confirmation_and_supports_uac_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(windows_repair, "is_windows_elevated", lambda: False)
    home_dir = tmp_path / "home"
    sisters_dir = home_dir / "profiles" / "sisters"
    (sisters_dir / "Katie").mkdir(parents=True)
    (sisters_dir / "Katie" / "DESCRIBE.md").write_text("# Katie", encoding="utf-8")
    monkeypatch.setenv("MISAKA_HOME", str(home_dir))

    harn = _FakeHarness()
    windows_repair.register(harn)
    tool = harn.tools["misaka_fix_profile_permissions"]

    # Refuses without user confirmation.
    refused = await tool.execute("c1", {"user_confirmed": False}, None, None, SimpleNamespace())
    assert "Refused" in refused["content"][0]["text"]

    # Bundled skill is exposed via resources_discover.
    discovered = await harn.hooks["resources_discover"]({}, SimpleNamespace())
    skill_md = Path(discovered["skillPaths"][0]) / "windows-permission-repair" / "SKILL.md"
    assert skill_md.is_file()

    assert windows_security.is_valid_windows_sid("S-1-5-21-1000-1001") is True
    assert windows_security.is_valid_windows_sid("not-a-sid") is False

    # Simulate direct ACL heal denied -> triggers UAC helper -> succeeds.
    uac_calls = []
    real_scandir = os.scandir

    def scandir(path):
        if path == sisters_dir / "Katie" and not uac_calls:
            raise PermissionError("Access denied")
        return real_scandir(path)

    monkeypatch.setattr(windows_repair.sys, "platform", "win32")
    monkeypatch.setattr(windows_repair.os, "scandir", scandir)
    monkeypatch.setattr(windows_repair, "heal_windows_acl", lambda path, **_kwargs: (False, "Access denied"))
    monkeypatch.setattr(windows_repair, "repair_target_sid", lambda: ("S-1-5-21-1000-1001", ""))
    monkeypatch.setattr(windows_repair, "windows_acl_grant_blocker", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        windows_repair,
        "_launch_uac_grant",
        lambda path, sid: (uac_calls.append((str(path), sid)), (True, ""))[1],
    )
    ok_res = await tool.execute("c2", {"user_confirmed": True, "sister": "Katie"}, None, None, SimpleNamespace())
    assert ok_res["details"]["ok"] is True
    assert ok_res["details"]["method"] == "uac"
    assert uac_calls == [(str((sisters_dir / "Katie").resolve()), "S-1-5-21-1000-1001")]


def test_windows_repair_verify_accessible_detects_unreadable_child_directory(tmp_path, monkeypatch):
    root = tmp_path / "profiles" / "sisters"
    child = root / "Ms.Katie"
    child.mkdir(parents=True)
    (child / "DESCRIBE.md").write_text("# Ms.Katie", encoding="utf-8")
    assert windows_repair.verify_accessible(root)[0] is True

    real_scandir = os.scandir

    def blocked_child_scandir(path):
        if Path(path).resolve() == child.resolve():
            raise PermissionError("Access is denied")
        return real_scandir(path)

    monkeypatch.setattr(windows_repair.os, "scandir", blocked_child_scandir)
    ok, reason = windows_repair.verify_accessible(root)
    assert ok is False
    assert "Ms.Katie" in reason


@pytest.mark.parametrize("kind", ["home", "profiles"])
def test_permission_verification_reaches_sister_files_from_higher_targets(tmp_path, monkeypatch, kind):
    import builtins

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    profiles = tmp_path / "profiles"
    sister = profiles / "sisters" / "Ms.Katie"
    sister.mkdir(parents=True)
    describe = sister / "DESCRIBE.md"
    describe.write_text("Keep this text", encoding="utf-8")
    real_open = builtins.open

    def deny_profile_save(file):
        if file == describe:
            raise PermissionError("read only fixture")

    def deny_writes(file, mode="r", *args, **kwargs):
        if mode == "r+b":
            deny_profile_save(file)
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", deny_writes)
    monkeypatch.setattr(windows_repair, "verify_windows_profile_save", deny_profile_save)
    ok, reason = windows_repair.verify_accessible(tmp_path if kind == "home" else profiles)
    assert not ok
    assert str(describe) in reason and "read only fixture" in reason


@pytest.mark.skipif(os.name != "nt", reason="Uses real Windows DOS read-only attributes")
def test_permission_repair_does_not_elevate_for_readonly_attribute(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    profile = tmp_path / "DESCRIBE.md"
    profile.write_text("Read only fixture", encoding="utf-8")
    profile.chmod(stat.S_IREAD)
    monkeypatch.setattr(windows_repair, "_launch_uac_grant", lambda *_args, **_kwargs: pytest.fail("Unexpected UAC"))
    try:
        result = windows_repair.repair_profile_permissions(profile)
        assert not result["ok"] and "只读" in result["message"]
        assert str(profile) in result["message"]
    finally:
        profile.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_permission_repair_does_not_repeat_grant_when_access_still_denied(tmp_path, monkeypatch):
    monkeypatch.setattr(windows_repair, "is_windows_elevated", lambda: False)
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(windows_repair.sys, "platform", "win32")
    healed = []
    monkeypatch.setattr(windows_repair, "heal_windows_acl", lambda path, **_kwargs: (healed.append(path), (True, ""))[1])
    monkeypatch.setattr(windows_repair, "current_windows_user_sid", lambda: None)
    monkeypatch.setattr(windows_repair, "_launch_uac_grant", lambda *_args, **_kwargs: pytest.fail("Grant already succeeded"))

    def denied(_directory):
        raise PermissionError("Explicit deny")

    monkeypatch.setattr(windows_repair.os, "scandir", denied)
    result = windows_repair.repair_profile_permissions(tmp_path, allow_uac=False)
    assert len(healed) == 1 and Path(healed[0]) == tmp_path
    assert not result["ok"] and "复检仍未通过" in result["message"] and "Explicit deny" in result["message"]


def test_permission_repair_uac_targets_one_blocked_file_and_rechecks_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(windows_repair, "is_windows_elevated", lambda: False)
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    files = [tmp_path / "DESCRIBE.md", tmp_path / "SOUL.md"]
    for path in files:
        path.write_text("Keep the profile", encoding="utf-8")
    blocked = set(files)

    def deny_blocked_profile_save(file):
        if file in blocked:
            raise PermissionError("Explicit ACL")

    elevated = []

    def grant_one(path, _sid):
        elevated.append(path)
        blocked.remove(path)
        return True, ""

    monkeypatch.setattr(windows_repair, "verify_windows_profile_save", deny_blocked_profile_save)
    monkeypatch.setattr(windows_repair.sys, "platform", "win32")
    monkeypatch.setattr(windows_repair, "heal_windows_acl", lambda *_, **__: (False, "ACL write denied"))
    monkeypatch.setattr(windows_repair, "repair_target_sid", lambda: ("S-1-5-21-1000-1001", ""))
    monkeypatch.setattr(windows_repair, "windows_acl_grant_blocker", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(windows_repair, "_launch_uac_grant", grant_one)
    result = windows_repair.repair_profile_permissions(tmp_path)
    assert elevated == files[:1]
    assert not result["ok"] and str(files[1]) in result["message"]


def test_acl_heal_does_not_treat_unlistable_target_as_missing(tmp_path, monkeypatch):
    from misaka.utils import windows_acl_apply

    calls = []
    real_exists = os.path.exists
    monkeypatch.setattr(os.path, "exists", lambda path: False if path == tmp_path else real_exists(path))
    monkeypatch.setattr(windows_security.sys, "platform", "win32")
    monkeypatch.setattr(windows_security, "current_windows_user_sid", lambda: "S-1-5-21-1000-1001")
    monkeypatch.setattr(windows_security, "console_windows_user_sid", lambda: ("S-1-5-21-1000-1001", "ok"))
    monkeypatch.setattr(windows_security, "windows_acl_grant_blocker", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        windows_acl_apply,
        "apply_grant",
        lambda path, sid, real_home, *, directory: (calls.append((path, sid, real_home, directory)), (0, ""))[1],
    )
    assert windows_security.heal_windows_acl(tmp_path, real_home=str(tmp_path)) == (True, "")
    assert calls == [(str(tmp_path), "S-1-5-21-1000-1001", str(tmp_path), True)]


def test_acl_heal_refuses_when_the_console_account_cannot_be_verified(tmp_path, monkeypatch):
    from misaka.utils import windows_acl_apply

    monkeypatch.setattr(windows_security.sys, "platform", "win32")
    monkeypatch.setattr(windows_security, "current_windows_user_sid", lambda: "S-1-5-21-1000-1001")
    monkeypatch.setattr(windows_security, "console_windows_user_sid", lambda: (None, "unverified"))
    monkeypatch.setattr(windows_acl_apply, "apply_grant", lambda *_a, **_kw: pytest.fail("Unexpected ACL write"))

    healed, reason = windows_security.heal_windows_acl(tmp_path)
    assert healed is False and "无法核实当前登录的 Windows 账号" in reason


def test_permission_repair_preserves_acl_when_metadata_is_unavailable(tmp_path, monkeypatch):
    from misaka.utils import windows_acl_apply

    profile = tmp_path / "DESCRIBE.md"
    profile.write_bytes(b"Existing profile")
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(windows_repair.sys, "platform", "win32")

    def deny_profile_save(_path):
        raise PermissionError("DACL cannot be opened")

    def current_user_sid():
        return "S-1-5-21-1000-1001"

    monkeypatch.setattr(windows_repair, "verify_windows_profile_save", deny_profile_save)
    monkeypatch.setattr(windows_repair, "current_windows_user_sid", current_user_sid)
    monkeypatch.setattr(windows_security, "current_windows_user_sid", current_user_sid)
    monkeypatch.setattr(windows_security, "console_windows_user_sid", lambda: ("S-1-5-21-1000-1001", "ok"))
    monkeypatch.setattr(windows_security, "_windows_has_explicit_deny", lambda *_: None)
    monkeypatch.setattr(windows_acl_apply, "apply_grant", lambda *_a, **_kw: pytest.fail("Unexpected ACL change"))
    monkeypatch.setattr(windows_repair, "_launch_uac_grant", lambda *_a, **_kw: pytest.fail("Unexpected UAC"))

    result = windows_repair.repair_profile_permissions(profile)
    assert not result["ok"] and "无法核实" in result["message"]
    assert str(profile) in result["message"]
    assert profile.read_bytes() == b"Existing profile"


def _make_junction(target, alias):
    if os.name != "nt":
        alias.symlink_to(target, target_is_directory=True)
        return
    import _winapi

    try:
        _winapi.CreateJunction(str(target), str(alias))
    except OSError as error:
        if error.winerror in (1, 5, 50, 1314):
            pytest.skip(f"Cannot create a junction on this filesystem: {error}")
        raise


def test_permission_repair_follows_a_link_ancestor_inside_home(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    real = tmp_path / "real"
    real.mkdir()
    (real / "DESCRIBE.md").write_text("Real profile", encoding="utf-8")
    alias = tmp_path / "alias"
    _make_junction(real, alias)
    result = windows_repair.repair_profile_permissions(alias / "DESCRIBE.md", allow_uac=False)
    assert result["method"] != "rejected"


def test_permission_repair_refuses_a_link_ancestor_outside_home(tmp_path, monkeypatch):
    home_root = tmp_path / "home"
    home_root.mkdir()
    monkeypatch.setenv("MISAKA_HOME", str(home_root))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "DESCRIBE.md").write_text("Outside profile", encoding="utf-8")
    alias = home_root / "alias"
    _make_junction(outside, alias)
    result = windows_repair.repair_profile_permissions(alias / "DESCRIBE.md", allow_uac=False)
    assert result["method"] == "rejected" and "Refused" in result["message"]


def test_elevated_grant_command_never_resolves_an_executable_from_path(tmp_path, monkeypatch):
    planted = tmp_path / "icacls.exe"
    planted.write_text("", encoding="utf-8")
    interpreter = tmp_path / "python.exe"
    interpreter.write_text("", encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.setattr(windows_security.sys, "platform", "win32")
    monkeypatch.setattr(windows_security.sys, "executable", str(interpreter))

    command = windows_security.elevated_grant_command(
        tmp_path / "Ms.Katie", "S-1-5-21-1000-1001", tmp_path, directory=True,
    )
    helper = Path(windows_security.__file__).resolve().with_name("windows_acl_apply.py")
    assert command == [
        str(interpreter), "-I", "-S", str(helper), os.path.normpath(tmp_path / "Ms.Katie"),
        "S-1-5-21-1000-1001", os.path.normpath(tmp_path), "dir",
    ]
    assert "icacls" not in " ".join(command)

    monkeypatch.setattr(windows_security.sys, "executable", str(tmp_path))
    assert windows_security.elevated_grant_command(
        tmp_path / "Ms.Katie", "S-1-5-21-1000-1001", tmp_path, directory=True,
    ) is None


def test_elevated_grant_command_refuses_an_invalid_sid_or_a_non_windows_platform(tmp_path, monkeypatch):
    monkeypatch.setattr(windows_security.sys, "platform", "win32")
    assert windows_security.elevated_grant_command(tmp_path, "not-a-sid", tmp_path, directory=False) is None
    monkeypatch.setattr(windows_security.sys, "platform", "linux")
    assert windows_security.elevated_grant_command(
        tmp_path, "S-1-5-21-1000-1001", tmp_path, directory=False,
    ) is None


def test_repair_target_sid_refuses_a_different_interactive_account(monkeypatch):
    monkeypatch.setattr(windows_security, "current_windows_user_sid", lambda: "S-1-5-21-1000-1001")
    monkeypatch.setattr(windows_security, "console_windows_user_sid", lambda: ("S-1-5-21-1000-2002", "ok"))
    sid, reason = windows_security.repair_target_sid()
    assert sid is None and "另一个 Windows 账号" in reason


def test_repair_target_sid_accepts_the_signed_in_account(monkeypatch):
    monkeypatch.setattr(windows_security, "current_windows_user_sid", lambda: "S-1-5-21-1000-1001")
    monkeypatch.setattr(windows_security, "console_windows_user_sid", lambda: ("S-1-5-21-1000-1001", "ok"))
    assert windows_security.repair_target_sid() == ("S-1-5-21-1000-1001", "")


def test_repair_target_sid_refuses_an_unverifiable_console_account(monkeypatch):
    monkeypatch.setattr(windows_security, "current_windows_user_sid", lambda: "S-1-5-21-1000-1001")
    monkeypatch.setattr(windows_security, "console_windows_user_sid", lambda: (None, "unverified"))
    sid, reason = windows_security.repair_target_sid()
    assert sid is None and "无法核实当前登录的 Windows 账号" in reason


def test_repair_target_sid_accepts_the_token_when_no_console_session_exists(monkeypatch):
    monkeypatch.setattr(windows_security, "current_windows_user_sid", lambda: "S-1-5-21-1000-1001")
    monkeypatch.setattr(windows_security, "console_windows_user_sid", lambda: (None, "no-session"))
    assert windows_security.repair_target_sid() == ("S-1-5-21-1000-1001", "")


def _restrict_new_fixture(acl, path, sid, rights):
    # A runner can add explicit grants in addition to inheritance on new test objects.
    # Keep READ_CONTROL/WRITE_DAC so the test account can repair and restore this fixture.
    acl(path, "/inheritance:r", "/grant:r", f"*{sid}:({rights},RC,WDAC)")
    acl(path, "/remove:g", "*S-1-5-32-544", "*S-1-3-4")  # Administrators and OWNER RIGHTS


@pytest.mark.skipif(os.name != "nt", reason="Requires a native NTFS ACL and junction")
@pytest.mark.parametrize("blocked", ["profile_directory", "profile_file"])
def test_native_doctor_restores_access_without_granting_through_junction(tmp_path, monkeypatch, blocked):
    home = tmp_path / "home"
    profile = home / "profiles" / "sisters" / "Ms.Katie"
    profile.mkdir(parents=True)
    describe = profile / "DESCRIBE.md"
    describe.write_text("Obsidian profile", encoding="utf-8")
    outside = tmp_path / "unrelated"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("Fixed outside fixture", encoding="utf-8")
    _make_junction(outside, profile / "other-folder")
    monkeypatch.setenv("MISAKA_HOME", str(home))
    sid = windows_security.current_windows_user_sid()
    assert sid
    icacls = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"

    def acl(path, *args):
        return subprocess.check_output([str(icacls), str(path), *args], stderr=subprocess.STDOUT, timeout=20)

    try:
        acl(sentinel, "/inheritance:r", "/grant:r", f"*{sid}:R")
        original_acl = acl(sentinel)
        if blocked == "profile_directory":
            _restrict_new_fixture(acl, profile, sid, "RA")
            with pytest.raises(PermissionError):
                list(profile.iterdir())
        else:
            _restrict_new_fixture(acl, describe, sid, "R")
            with pytest.raises(PermissionError), describe.open("r+b"):
                pytest.fail("Expected read-only access to profile file")
        result = subprocess.run(
            [sys.executable, "-B", "-m", "misaka", "doctor", "--fix-permissions", "--target", str(profile), "--no-uac"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=45, check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        with describe.open("r+b") as handle:
            assert handle.read() == b"Obsidian profile"
        assert acl(sentinel) == original_acl
    finally:
        acl(profile, "/inheritance:e", "/grant:r", f"*{sid}:(OI)(CI)F")
        acl(describe, "/inheritance:e")
        acl(sentinel, "/inheritance:e")


@pytest.mark.skipif(os.name != "nt", reason="Requires native NTFS file permissions")
@pytest.mark.parametrize("access", ["missing_delete", "delete_from_parent", "explicit_deny"])
def test_native_doctor_checks_permissions_for_atomic_profile_save(tmp_path, monkeypatch, access):
    profile = tmp_path / "Ms.Katie"
    profile.mkdir()
    describe = profile / "DESCRIBE.md"
    describe.write_bytes(b"Original profile")
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    sid = windows_security.current_windows_user_sid()
    executable = str(Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe")
    assert sid and Path(executable).is_file()

    def acl(path, *args):
        return subprocess.check_output([executable, str(path), *args], stderr=subprocess.STDOUT, timeout=20)

    try:
        _restrict_new_fixture(acl, describe, sid, "R,W")
        if access == "delete_from_parent":
            acl(profile, "/grant", f"*{sid}:(DC)")
        else:
            acl(profile, "/deny", f"*{sid}:(DC)")
        if access == "explicit_deny":
            acl(describe, "/deny", f"*{sid}:(DE)")
        parent_acl, file_acl = acl(profile), acl(describe)
        with describe.open("r+b") as handle:
            assert handle.read() == b"Original profile"

        replacement = profile / "new-profile.tmp"
        replacement.write_bytes(b"Saved from the editor")
        if access == "delete_from_parent":
            # Normal repair must accept DELETE_CHILD without changing either ACL.
            with monkeypatch.context() as normal:
                normal.setattr(windows_repair, "is_windows_elevated", lambda: False)
                result = windows_repair.repair_profile_permissions(describe, allow_uac=False)
                assert result["ok"] and result["method"] == "direct"
                assert acl(describe) == file_acl and acl(profile) == parent_acl
            entries_before = _native_acl_entries(describe, sid)
        else:
            with pytest.raises(PermissionError):
                os.replace(replacement, describe)

        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-m", "misaka", "doctor",
             "--fix-permissions", "--target", str(describe), "--no-uac"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=45, check=False,
        )
        assert describe.read_bytes() == b"Original profile"
        assert acl(profile) == parent_acl
        if access == "explicit_deny":
            assert result.returncode == 1 and "显式拒绝" in result.stderr, result
            assert str(describe) in result.stderr
            assert acl(describe) == file_acl
            with pytest.raises(PermissionError):
                os.replace(replacement, describe)
        else:
            assert result.returncode == 0, result
            if access == "delete_from_parent":
                if windows_security.is_windows_elevated():
                    # Elevated doctor explicitly grants Modify to this account even when
                    # the administrator token can already replace the profile.
                    assert _native_acl_entries(describe, sid) == [*entries_before, (0, 0, 0x001301BF, True)]
                else:
                    assert acl(describe) == file_acl
            os.replace(replacement, describe)
            assert describe.read_bytes() == b"Saved from the editor"
    finally:
        acl(profile, "/remove:d", f"*{sid}")
        acl(describe, "/remove:d", f"*{sid}")
        acl(describe, "/inheritance:e")


@pytest.mark.skipif(os.name != "nt", reason="Requires native Windows file sharing")
@pytest.mark.parametrize("share_mode", [0x3, 0x5, 0x7], ids=["blocks-delete", "blocks-write", "shared"])
def test_native_profile_save_sharing_never_triggers_acl_repair(tmp_path, monkeypatch, share_mode):
    monkeypatch.setattr(windows_repair, "is_windows_elevated", lambda: False)
    import ctypes
    from ctypes import wintypes

    describe = tmp_path / "DESCRIBE.md"
    describe.write_bytes(b"Open in editor")
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(windows_repair, "heal_windows_acl", lambda *_, **__: pytest.fail("Unexpected ACL change"))
    monkeypatch.setattr(windows_repair, "_launch_uac_grant", lambda *_, **__: pytest.fail("Unexpected UAC"))
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateFileW(str(describe), 0x1, share_mode, None, 3, 0, None)
    assert handle != wintypes.HANDLE(-1).value
    try:
        result = windows_repair.repair_profile_permissions(describe)
        assert result["ok"] == (share_mode == 0x7), result
        if not result["ok"]:
            assert "占用" in result["message"] and str(describe) in result["message"]
    finally:
        kernel.CloseHandle(handle)
    assert describe.read_bytes() == b"Open in editor"
    assert windows_repair.verify_accessible(describe)[0]


@pytest.mark.skipif(os.name != "nt", reason="Checks Windows profile save semantics")
def test_windows_file_target_detects_parent_replace_failure_without_repairing_parent(tmp_path, monkeypatch):
    import ctypes

    describe = tmp_path / "DESCRIBE.md"
    describe.write_bytes(b"Unchanged profile")
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(windows_repair, "is_windows_elevated", lambda: False)
    monkeypatch.setattr(windows_repair, "heal_windows_acl", lambda *_, **__: pytest.fail("Parent is out of scope"))
    monkeypatch.setattr(windows_repair, "_launch_uac_grant", lambda *_, **__: pytest.fail("Parent is out of scope"))

    def deny_replace(source, target):
        assert Path(source).parent == Path(target).parent == tmp_path
        assert Path(source).is_file() and Path(target).is_file()
        assert describe not in (source, target)
        raise ctypes.WinError(5)

    monkeypatch.setattr(windows_repair.os, "replace", deny_replace)
    result = windows_repair.repair_profile_permissions(describe)
    assert not result["ok"] and str(tmp_path) in result["message"], result
    assert list(tmp_path.iterdir()) == [describe] and describe.read_bytes() == b"Unchanged profile"


@pytest.mark.skipif(os.name != "nt", reason="Uses the native UAC argument structure")
@pytest.mark.parametrize("status, expected", [(1223, "已取消"), (258, "尚未确认")])
def test_uac_distinguishes_cancellation_and_timeout_without_recursive_grant(tmp_path, monkeypatch, status, expected):
    import ctypes

    launched, closed = [], []

    def execute(info):
        launched.append((info._obj.lpFile, info._obj.lpParameters))
        info._obj.hProcess = 47
        return status != 1223

    shell = SimpleNamespace(ShellExecuteExW=execute)
    kernel = SimpleNamespace(
        WaitForSingleObject=lambda *_args: 258, GetExitCodeProcess=lambda *_args: 0,
        CloseHandle=lambda handle: closed.append(handle),
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, **_kwargs: shell if name == "shell32" else kernel)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: status)
    command = [str(tmp_path / "python.exe"), str(tmp_path / "windows_acl_apply.py"),
               str(tmp_path), "S-1-5-21-1000-1001", str(tmp_path), "dir"]
    monkeypatch.setattr(windows_repair, "elevated_grant_command", lambda *_a, **_kw: command)
    monkeypatch.setattr(windows_repair, "windows_acl_grant_blocker", lambda *_args, **_kwargs: None)
    ok, reason = windows_repair._launch_uac_grant(tmp_path, "S-1-5-21-1000-1001")
    assert not ok and expected in reason
    exe, params = launched[0]
    assert exe == command[0]
    assert "windows_acl_apply.py" in params and "S-1-5-21-1000-1001" in params
    assert "icacls" not in params
    assert closed == ([47] if status == 258 else [])


def test_elevated_windows_terminal_heals_profile_objects_and_warns_to_verify_as_ordinary_user(tmp_path, monkeypatch):
    profile = tmp_path / "profiles" / "sisters" / "Ms.Katie"
    profile.mkdir(parents=True)
    describe = profile / "DESCRIBE.md"
    soul = profile / "SOUL.md"
    describe.write_text("profile", encoding="utf-8")
    soul.write_text("soul", encoding="utf-8")
    healed: list[Path] = []
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(windows_repair.sys, "platform", "win32")
    monkeypatch.setattr(windows_repair, "is_windows_elevated", lambda: True)
    monkeypatch.setattr(windows_repair, "heal_windows_acl", lambda p, **_kwargs: (healed.append(Path(p)) or True, ""))
    monkeypatch.setattr(windows_repair, "_launch_uac_grant", lambda *_, **__: pytest.fail("Already elevated"))

    result = windows_repair.repair_profile_permissions(profile)
    assert result["ok"] is True
    assert result["verified_readable"] is True
    assert result["method"] == "elevated"
    assert healed == [profile, describe, soul]
    assert "已" in result["message"] and "普通终端" in result["message"] and str(profile) in result["message"]


def test_elevated_windows_terminal_preserves_deny_blocker_and_in_use_file(tmp_path, monkeypatch):
    profile = tmp_path / "profiles" / "sisters" / "Ms.Katie"
    profile.mkdir(parents=True)
    describe = profile / "DESCRIBE.md"
    describe.write_text("profile", encoding="utf-8")
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(windows_repair.sys, "platform", "win32")
    monkeypatch.setattr(windows_repair, "is_windows_elevated", lambda: True)

    # Explicit Deny ACE blocker surfaces cleanly as failure.
    monkeypatch.setattr(
        windows_repair,
        "heal_windows_acl",
        lambda p, **_kwargs: (False, "检测到对当前账号的显式拒绝权限，已保留该条目。") if Path(p) == describe else (True, ""),
    )
    denied = windows_repair.repair_profile_permissions(describe)
    assert denied["ok"] is False and denied["method"] == "elevated" and "显式拒绝" in denied["message"]

    # File in use (WinError 32) stops before calling heal_windows_acl.
    busy_err = PermissionError("busy")
    busy_err.winerror = 32
    monkeypatch.setattr(windows_repair, "verify_windows_profile_save", lambda *_: (_ for _ in ()).throw(busy_err))
    monkeypatch.setattr(windows_repair, "heal_windows_acl", lambda *_, **__: pytest.fail("Should not heal busy file"))
    busy = windows_repair.repair_profile_permissions(describe)
    assert busy["ok"] is False and busy["method"] == "elevated" and "占用" in busy["message"]


async def test_permission_tool_rejects_sister_with_alternate_stream_separator(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(windows_repair, "repair_profile_permissions", lambda *_args, **_kw: pytest.fail("Unauthorized path"))
    harn = _FakeHarness()
    windows_repair.register(harn)
    result = await harn.tools["misaka_fix_profile_permissions"].execute(
        "acl", {"user_confirmed": True, "sister": "Katie:stream"}, None, None, SimpleNamespace(),
    )
    assert "Invalid Sister ID" in result["content"][0]["text"]


@pytest.mark.parametrize("sister", ["", "   ", "..", "nested/Katie"])
async def test_permission_tool_rejects_a_blank_or_relative_sister_id(tmp_path, monkeypatch, sister):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setattr(windows_repair, "repair_profile_permissions", lambda *_args, **_kw: pytest.fail("Unauthorized path"))
    harn = _FakeHarness()
    windows_repair.register(harn)
    result = await harn.tools["misaka_fix_profile_permissions"].execute(
        "acl", {"user_confirmed": True, "sister": sister}, None, None, SimpleNamespace(),
    )
    assert "Invalid Sister ID" in result["content"][0]["text"]


def test_acl_apply_helper_reports_a_usage_error_without_touching_the_filesystem():
    from misaka.utils import windows_acl_apply

    assert windows_acl_apply.main([]) == windows_acl_apply.EXIT_USAGE
    assert windows_acl_apply.main(["a", "b", "c", "maybe"]) == windows_acl_apply.EXIT_USAGE


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows handle security APIs")
def test_handle_bound_grant_grants_an_object_inside_home(tmp_path):
    from misaka.utils import windows_acl_apply

    home_dir = tmp_path / "home"
    home_dir.mkdir()
    target = home_dir / "DESCRIBE.md"
    target.write_text("inside", encoding="utf-8")
    sid = windows_security.current_windows_user_sid()
    assert sid

    assert windows_acl_apply.apply_grant(str(target), sid, str(home_dir), directory=False) == (
        windows_acl_apply.EXIT_OK, "",
    )


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows handle security APIs")
def test_handle_bound_grant_refuses_an_object_that_resolves_outside_home(tmp_path):
    from misaka.utils import windows_acl_apply

    home_dir = tmp_path / "home"
    home_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "DESCRIBE.md"
    target.write_text("outside", encoding="utf-8")
    alias = home_dir / "alias"
    _make_junction(outside, alias)
    sid = windows_security.current_windows_user_sid()
    assert sid

    for path in (target, alias / "DESCRIBE.md"):
        code, message = windows_acl_apply.apply_grant(str(path), sid, str(home_dir), directory=False)
        assert code == windows_acl_apply.EXIT_OUTSIDE_HOME
        assert "MISAKA 主目录之外" in message
        assert os.path.normcase(str(outside)) in os.path.normcase(message)


def _native_acl_entries(target, sid):
    import ctypes
    from ctypes import wintypes

    from misaka.utils import windows_acl_apply

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    get = advapi32.GetNamedSecurityInfoW
    get.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.LPVOID),
    ]
    get.restype = wintypes.DWORD
    convert = advapi32.ConvertStringSidToSidW
    convert.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPVOID)]
    convert.restype = wintypes.BOOL
    equal = advapi32.EqualSid
    equal.argtypes = [wintypes.LPVOID, wintypes.LPVOID]
    equal.restype = wintypes.BOOL
    get_ace = advapi32.GetAce
    get_ace.argtypes = [wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID)]
    get_ace.restype = wintypes.BOOL

    dacl, descriptor, sid_pointer = wintypes.LPVOID(), wintypes.LPVOID(), wintypes.LPVOID()
    assert get(str(target), 1, 0x4, None, None, ctypes.byref(dacl), None, ctypes.byref(descriptor)) == 0
    assert convert(sid, ctypes.byref(sid_pointer))
    try:
        header = windows_acl_apply._AclHeader.from_address(dacl.value)
        rows = []
        for index in range(header.ace_count):
            entry = wintypes.LPVOID()
            assert get_ace(dacl, index, ctypes.byref(entry))
            ace = windows_acl_apply._AceHeader.from_address(entry.value)
            mine = bool(equal(ctypes.c_void_p(entry.value + ctypes.sizeof(windows_acl_apply._AceHeader)), sid_pointer))
            rows.append((ace.type, ace.flags, ace.mask, mine))
        return rows
    finally:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LocalFree(descriptor)
        kernel32.LocalFree(sid_pointer)


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows handle security APIs")
def test_handle_bound_grant_keeps_the_new_entry_explicit_and_never_duplicates_it(tmp_path):
    from misaka.utils import windows_acl_apply

    home_dir = tmp_path / "home"
    home_dir.mkdir()
    target = home_dir / "sisters"
    target.mkdir()
    sid = windows_security.current_windows_user_sid()
    assert sid

    assert windows_acl_apply.apply_grant(str(target), sid, str(home_dir), directory=True) == (
        windows_acl_apply.EXIT_OK, "",
    )
    first = _native_acl_entries(target, sid)
    assert windows_acl_apply.apply_grant(str(target), sid, str(home_dir), directory=True) == (
        windows_acl_apply.EXIT_OK, "",
    )
    assert _native_acl_entries(target, sid) == first, "a repeated repair must not add another entry"

    granted = [index for index, (kind, flags, mask, mine) in enumerate(first)
               if mine and kind == 0 and not flags & 0x10 and mask & 0x001301BF == 0x001301BF]
    inherited = [index for index, (_kind, flags, _mask, _mine) in enumerate(first) if flags & 0x10]
    assert granted, first
    assert not inherited or max(granted) < min(inherited), first


@pytest.mark.skipif(os.name != "nt", reason="Uses Windows handle sharing")
def test_rewrite_profile_file_replaces_only_the_expected_content(tmp_path):
    path = tmp_path / "DESCRIBE.md"
    path.write_bytes("原始内容".encode())
    assert windows_security.rewrite_profile_file(path, "原始内容".encode(), "转换后") == (True, "")
    assert path.read_bytes() == "转换后".encode()

    written, reason = windows_security.rewrite_profile_file(path, "别的内容".encode(), "不该写入")
    assert (written, reason) == (False, "changed")
    assert path.read_bytes() == "转换后".encode()


def test_dm_delivery_reports_a_profile_permission_error_instead_of_exiting(monkeypatch, capsys):
    from misaka.cli import dm
    from misaka.config import product

    def unreadable():
        raise product.ProfilePermissionError("list the Sister profiles", "profiles/sisters")

    monkeypatch.setattr("misaka.config.sisters", unreadable)
    assert dm._deliver_once("Katie", "hello") == 1
    error = capsys.readouterr().err
    assert "cannot list the Sister profiles" in error and "--fix-permissions" in error


async def test_research_recovery_extension_proactively_prompts_gates_on_confirmation_and_respects_live_guard(
    tmp_path, monkeypatch
):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(repo, "enabled", lambda *a: False)
    monkeypatch.setattr(tasks, "task_state_dir", lambda tid: str(tmp_path / "state" / tid))
    db_path = tmp_path / "board.db"
    monkeypatch.setitem(research_recovery.CFG, "db", str(db_path))

    with closing(tasks.connect(str(db_path))) as con:
        runs.init(con)
        # First create an older interrupted run with NO awaiting plan, then one WITH an awaiting plan.
        # Candidate #1 shown to the user and resolved by choice=1 MUST stay aligned!
        other_run = runs.create(con, workspace=str(ws), question="Background run without awaiting plan")
        other_root = runs.root(con, other_run["id"])
        runs.set_node(con, other_root["id"], status="running")

        run = runs.create(con, workspace=str(ws), question="Chengdu football fandom ethnography")
        root = runs.root(con, run["id"])
        plan = {"status": "ready", "plan_markdown": "Saved plan", "red_team": {}, "tasks": []}
        runs.record_action(con, run, root, "plan", plan, session_file="root.jsonl", tool_call_id="p1")
        runs.set_node(con, root["id"], status="awaiting_approval", session_file="root.jsonl")
        rid = run["id"]

    harn = _FakeHarness()
    research_recovery.register(harn)
    notified: list[tuple[str, str]] = []
    ctx = SimpleNamespace(
        cwd=str(ws),
        hasUI=True,
        ui=SimpleNamespace(notify=lambda msg, level="info": notified.append((level, msg))),
        sessionManager=SimpleNamespace(getSessionId=lambda: "s1", getSessionFile=lambda: None),
    )

    # session_start shows a friendly Chinese banner without leaking raw .jsonl paths.
    await harn.hooks["session_start"]({}, ctx)
    assert notified and "检测到中断的研究" in notified[0][1]
    assert ".jsonl" not in notified[0][1]

    sections: dict = {}
    await harn.hooks["before_agent_start"]({"systemPromptOptions": {"sections": sections}}, ctx)
    assert "research_recovery" in sections
    assert rid in sections["research_recovery"]
    assert "saved plans awaiting approval: 1" in sections["research_recovery"]
    # Choice #1 in the prompt must be the awaiting-approval run `rid`, NOT `other_run`.
    assert f"- #1: {rid}" in sections["research_recovery"]

    tool = harn.tools["misaka_research_resume_assistant"]

    # 1. Refuses without explicit user confirmation.
    res_unconfirmed = await tool.execute("t1", {"choice": 1, "user_confirmed": False}, None, None, ctx)
    assert "Refused" in res_unconfirmed["content"][0]["text"]

    # 2. Refuses if verify_takeover sees a live process.
    monkeypatch.setattr(
        recovery,
        "verify_takeover",
        AsyncMock(return_value=recovery.TakeoverCheck(False, "live", "Old driver still alive", "lock", None, ())),
    )
    res_live = await tool.execute("t2", {"choice": 1, "user_confirmed": True}, None, None, ctx)
    assert "Old driver still alive" in res_live["content"][0]["text"]

    # 3. An idle host reports success only after the native command acknowledges the resume.
    monkeypatch.setattr(
        recovery,
        "verify_takeover",
        AsyncMock(return_value=recovery.TakeoverCheck(True, "recoverable", None, None, None, ())),
    )
    ctx.submitCoreCommand = AsyncMock(return_value={
        "resumed": True, "run_id": rid, "awaiting_approval_count": 1,
    })
    res_ok = await tool.execute("t3", {"choice": 1, "user_confirmed": True}, None, None, ctx)
    assert res_ok["details"]["resumed"] is True
    assert res_ok["details"]["run_id"] == rid
    assert "none were auto-approved" in res_ok["content"][0]["text"]
    ctx.submitCoreCommand.assert_awaited_once_with("research", {
        "run_id": rid, "user_confirmed": True, "adopt_here": False, "clarification": "",
        "selection": recovery.ResumeSelection(rid, None, "active", ((root["id"], "p1"),)),
    })
    assert harn.sent_user_messages == []

    # 4. Dismissed after resume -> before_agent_start no longer prompts again this session.
    sections2: dict = {}
    await harn.hooks["before_agent_start"]({"systemPromptOptions": {"sections": sections2}}, ctx)
    assert "research_recovery" not in sections2


async def test_explain_last_failure_tool_surfaces_sanitized_receipt():
    harn = _FakeHarness()
    research_recovery.register(harn)
    msg = AssistantMessage(
        content=[],
        api="openai-codex-responses",
        provider="openai-codex",
        model="gpt-5.4",
        usage=Usage(input=0, output=0, cacheRead=0, cacheWrite=0, totalTokens=0,
                    cost=UsageCost(input=0, output=0, cacheRead=0, cacheWrite=0, total=0)),
        stopReason="error",
        errorMessage="You have hit your ChatGPT usage limit.",
        timestamp=1,
    )
    from misaka.ai.runtime_observation import observation_context

    with observation_context(session_id="original", request_id="req"), trackProviderRequest("openai-codex"):
        recordProviderFailure(msg, RuntimeError("429 quota"), stage="response_headers", status_code=429)
    tool = harn.tools["misaka_explain_last_failure"]
    ctx = SimpleNamespace(sessionManager=SimpleNamespace(sessionId="original"))
    res = await tool.execute("e1", {"provider": "openai-codex", "limit": 3}, None, None, ctx)
    data = json.loads(res["content"][0]["text"])
    assert data[-1]["category"] == "auth_or_quota"
    assert data[-1]["status_code"] == 429
    assert data[-1]["active_concurrency"] >= 1
