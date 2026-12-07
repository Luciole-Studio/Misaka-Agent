"""Windows profile permission repair toolkit, deterministic UAC helper, and Last Order maintenance extension.

Keeps path-whitelisted NTFS repair logic, ShellExecuteExW UAC wait, CLI ``misaka doctor --fix-permissions``,
and Last Order's conversational repair tool isolated inside ``misaka/extensions/windows_repair``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from misaka.ai.utils.typebox_helpers import typeboxSchema
from misaka.config import home
from misaka.config.product import SISTER_STAGING_PREFIX
from misaka.core.extensions.types import ToolDefinition
from misaka.core.network import roster
from misaka.utils.windows_security import (
    build_icacls_grant_args,
    current_windows_user_sid,
    heal_windows_acl,
    is_valid_windows_sid,
)

EXTENSION_NAME = "windows_repair"
BUILTIN = True
ROLES = {"last_order"}
SESSION_KINDS = {"foreground", "dm"}
COMMAND = "doctor"
SKILLS = str(Path(__file__).resolve().parent / "skills")
_UAC_TIMEOUT_MS = 30_000


def validate_repair_target(path: str | os.PathLike[str] | None = None) -> tuple[bool, Path | None, str]:
    """Strictly restrict repair targets to non-symlink paths inside the active MISAKA_HOME directory."""
    home_root = Path(home.home()).expanduser().resolve()
    raw = Path(path).expanduser() if path is not None else Path(roster.profile_root())
    if raw.is_symlink():
        return False, None, f"Refused: target {raw} is a symbolic link."
    try:
        resolved = raw.resolve()
    except OSError as error:
        return False, None, f"Could not resolve path: {error}"
    try:
        resolved.relative_to(home_root)
    except ValueError:
        return False, None, f"Refused: permission repair is restricted strictly to MISAKA home ({home_root})."
    return True, resolved, ""


def _probe_dir_rw(directory: Path) -> tuple[bool, str]:
    """Check both directory listing/profile reading and non-destructive write access."""
    try:
        with os.scandir(directory):
            pass
        for name in ("DESCRIBE.md", "SOUL.md"):
            child = directory / name
            if child.is_file() and not child.is_symlink():
                with open(child, "rb") as f:
                    f.read(16)
        probe = directory / f".misaka-acl-probe-{uuid.uuid4().hex}"
        try:
            with open(probe, "wb") as f:
                f.write(b"ok")
        finally:
            try:
                probe.unlink(missing_ok=True)
            except OSError:
                pass
        return True, ""
    except OSError as error:
        return False, f"{directory}: {error}"


def verify_accessible(target: Path) -> tuple[bool, str]:
    """Verify full read/write access on ``target`` and (for profiles root) every non-staging Sister subfolder."""
    if not target.exists():
        return False, f"Target does not exist: {target}"
    if target.is_file():
        try:
            with open(target, "r+b") as f:
                f.read(16)
            return True, ""
        except OSError as error:
            return False, f"{target}: {error}"
    ok, reason = _probe_dir_rw(target)
    if not ok:
        return False, reason
    try:
        entries = list(os.scandir(target))
    except OSError as error:
        return False, f"{target}: {error}"
    for entry in entries:
        if entry.name.startswith(SISTER_STAGING_PREFIX) or entry.name.startswith("."):
            continue
        if entry.is_symlink():
            continue
        if entry.is_dir(follow_symlinks=False):
            child_ok, child_reason = _probe_dir_rw(Path(entry.path))
            if not child_ok:
                return False, child_reason
    return True, ""


def _launch_uac_icacls(target: Path, sid: str) -> tuple[bool, str]:
    """Trigger Windows standard UAC confirmation via ShellExecuteExW and wait deterministically for exit."""
    if sys.platform != "win32":
        return False, "UAC is only available on Windows."
    if not is_valid_windows_sid(sid):
        return False, f"Invalid Windows SID: {sid!r}"
    import ctypes
    from ctypes import wintypes

    class _SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", wintypes.LPVOID),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    params_str = subprocess.list2cmdline(build_icacls_grant_args(target, sid, recursive=True))
    info = _SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "runas"
    info.lpFile = "icacls.exe"
    info.lpParameters = params_str
    info.nShow = 0

    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        err = ctypes.get_last_error()
        return False, f"Windows UAC confirmation was cancelled or failed (error {err})."
    proc_handle = info.hProcess
    if not proc_handle:
        return False, "Windows UAC launched without a waitable process handle."
    try:
        wait_res = kernel32.WaitForSingleObject(proc_handle, _UAC_TIMEOUT_MS)
        if wait_res != 0:
            return False, "Timed out waiting for Windows permission repair (icacls.exe) to finish."
        exit_code = wintypes.DWORD(1)
        if not kernel32.GetExitCodeProcess(proc_handle, ctypes.byref(exit_code)):
            return False, "Could not read exit code from icacls.exe."
        if exit_code.value != 0:
            return False, f"Elevated icacls.exe exited with code {exit_code.value}."
    finally:
        kernel32.CloseHandle(proc_handle)

    accessible, reason = verify_accessible(target)
    return (True, "") if accessible else (False, f"Permissions updated, but verification failed: {reason}")


def repair_profile_permissions(
    target: str | os.PathLike[str] | None = None,
    *,
    allow_uac: bool = True,
) -> dict[str, Any]:
    """Deterministically repair Windows ACLs on a whitelisted MISAKA directory and verify read/write."""
    ok_path, resolved, reason = validate_repair_target(target)
    if not ok_path or resolved is None:
        return {"ok": False, "method": "rejected", "path": str(target or ""), "verified_readable": False, "message": reason}
    if not resolved.exists():
        return {
            "ok": False,
            "method": "missing",
            "path": str(resolved),
            "verified_readable": False,
            "message": f"Target directory does not exist yet: {resolved}",
        }
    if sys.platform != "win32":
        accessible, acc_err = verify_accessible(resolved)
        return {
            "ok": accessible,
            "method": "noop",
            "path": str(resolved),
            "verified_readable": accessible,
            "message": "Windows ACL repair is not needed on this OS." if accessible else acc_err,
        }

    healed, err = heal_windows_acl(resolved, recursive=True)
    accessible, acc_err = verify_accessible(resolved)
    if healed and accessible:
        return {
            "ok": True,
            "method": "direct",
            "path": str(resolved),
            "verified_readable": True,
            "message": f"权限已修复，并确认 {resolved} 及全部 Sister 子目录均可正常读写。",
        }

    if allow_uac:
        sid = current_windows_user_sid()
        if not sid:
            return {
                "ok": False,
                "method": "direct",
                "path": str(resolved),
                "verified_readable": False,
                "message": "无法读取当前 Windows 用户 SID，无法拉起 UAC 修复。",
            }
        uac_ok, uac_err = _launch_uac_icacls(resolved, sid)
        if uac_ok:
            return {
                "ok": True,
                "method": "uac",
                "path": str(resolved),
                "verified_readable": True,
                "message": f"已通过 Windows UAC 确认修复权限，并验证 {resolved} 及子目录可正常读写。",
            }
        return {
            "ok": False,
            "method": "uac",
            "path": str(resolved),
            "verified_readable": False,
            "message": uac_err or err or acc_err or "Windows 权限修复未完成。",
        }

    return {
        "ok": False,
        "method": "direct",
        "path": str(resolved),
        "verified_readable": accessible,
        "message": acc_err or err or "需要通过 Windows 管理员确认框（UAC）完成权限修复。",
    }


def command(argv: list[str]) -> int:
    """Repair MISAKA Windows profile permissions (``misaka doctor --fix-permissions``)."""
    parser = argparse.ArgumentParser(prog="misaka doctor", description="Diagnose and repair local MISAKA permissions.")
    parser.add_argument("--fix-permissions", action="store_true", help="Repair Windows ACLs on MISAKA profile directories.")
    parser.add_argument("--target", default=None, help="Optional directory inside MISAKA home to repair.")
    parser.add_argument("--no-uac", action="store_true", help="Do not trigger a Windows UAC elevation prompt.")
    args = parser.parse_args(argv)
    if not args.fix_permissions:
        parser.print_help()
        return 0
    result = repair_profile_permissions(args.target, allow_uac=not args.no_uac)
    stream = sys.stdout if result["ok"] else sys.stderr
    print(result["message"], file=stream)
    return 0 if result["ok"] else 1


class FixPermissionsParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_confirmed: bool = Field(
        description="Must be true only after the user explicitly agreed to repair the folder permissions.",
    )
    sister: str | None = Field(
        None,
        description="Optional Sister ID to repair just her folder; omit to repair the whole profiles/sisters folder.",
    )


def register(harn: Any) -> None:
    async def execute(tool_call_id, raw, signal, on_update, ctx):
        params = raw if isinstance(raw, FixPermissionsParams) else FixPermissionsParams(**(raw or {}))
        if not params.user_confirmed:
            return {
                "content": [{
                    "type": "text",
                    "text": "Refused: ask the user in plain language and get explicit confirmation before repairing folder permissions.",
                }],
                "details": {},
            }
        root = Path(roster.profile_root())
        if params.sister:
            sid = params.sister.strip()
            if not sid or "/" in sid or "\\" in sid or sid in {".", ".."}:
                return {"content": [{"type": "text", "text": f"Invalid Sister ID: {sid!r}"}], "details": {}}
            target = root / sid
        else:
            target = root
        result = await asyncio.to_thread(repair_profile_permissions, target, allow_uac=True)
        return {"content": [{"type": "text", "text": result["message"]}], "details": result}

    harn.registerTool(ToolDefinition(
        name="misaka_fix_profile_permissions",
        label="Repair Windows Sister folder permissions",
        description=(
            "Repair Windows access-denied permissions on registered MISAKA Sister profile folders inside MISAKA home. "
            "Triggers standard Windows UAC confirmation (one click on Yes) when needed and verifies subdirectory read/write."
        ),
        parameters=typeboxSchema(FixPermissionsParams),
        execute=execute,
        promptSnippet="Repair Windows access-denied Sister profile folders after user confirmation",
        promptGuidelines=[
            (
                "When a Sister folder cannot be opened in File Explorer/Obsidian or permission is denied, explain the cause in plain language, "
                "ask the user for confirmation, and call misaka_fix_profile_permissions instead of asking them to type icacls commands."
            ),
            "After repair succeeds, verify DESCRIBE.md and SOUL.md are readable via misaka_sister_view.",
        ],
    ))

    async def before_agent_start(event, ctx):
        if sys.platform == "win32":
            sections = event["systemPromptOptions"]["sections"]
            sections["windows_permission_repair"] = (
                "If a Sister folder is unreadable or the user reports that File Explorer/Obsidian cannot open or save "
                "a Sister's files, explain the cause simply and offer to run `misaka_fix_profile_permissions` after their "
                "confirmation rather than asking them to run system commands manually."
            )

    async def discover_resources(event, ctx):
        return {"skillPaths": [SKILLS]}

    harn.on("before_agent_start", before_agent_start)
    harn.on("resources_discover", discover_resources)


def activate(_spec: Any):
    return register
