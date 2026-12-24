"""Windows profile permission repair toolkit, deterministic UAC helper, and Last Order maintenance extension.

Keeps path-whitelisted NTFS repair logic, ShellExecuteExW UAC wait, CLI ``misaka doctor --fix-permissions``,
and Last Order's conversational repair tool isolated inside ``misaka/extensions/windows_repair``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import stat
import subprocess
import sys
import uuid
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from misaka.ai.utils.typebox_helpers import typeboxSchema
from misaka.config import home
from misaka.config.product import SISTER_STAGING_PREFIX
from misaka.core.extensions.types import ToolDefinition
from misaka.core.network import roster
from misaka.utils.windows_security import (
    acl_target_state,
    current_windows_user_sid,
    elevated_grant_command,
    heal_windows_acl,
    is_valid_windows_sid,
    is_windows_elevated,
    probe_path_state,
    repair_target_sid,
    verify_windows_profile_save,
    windows_acl_grant_blocker,
)

EXTENSION_NAME = "windows_repair"
BUILTIN = True
ROLES = {"last_order"}
SESSION_KINDS = {"foreground", "dm"}
COMMAND = "doctor"
SKILLS = str(Path(__file__).resolve().parent / "skills")
_UAC_TIMEOUT_MS = 30_000
_MAX_VERIFY_DEPTH = 2
_MAX_VERIFY_DIRS = 256
_MAX_REPAIR_ROUNDS = _MAX_VERIFY_DEPTH + 2  # root, each directory level, then files
_HOME_RUNTIME_DIRS = {"state", "cache", "logs", "run", "credentials"}


def _real_home() -> Path:
    return Path(os.path.realpath(home.configured_root()))


def _is_home_root(directory: Path) -> bool:
    """True for the home however it is spelled: a relocated home is scanned through its real path."""
    return directory in {Path(os.path.abspath(home.configured_root())), _real_home()} or Path(
        os.path.realpath(directory)
    ) == _real_home()


def validate_repair_target(path: str | os.PathLike[str] | None = None) -> tuple[bool, Path | None, str]:
    """Check containment and the original path components before granting access."""
    home_root = Path(os.path.abspath(home.configured_root()))
    raw = Path(path).expanduser() if path is not None else Path(roster.profile_root())
    parts = raw.parts[1:] if raw.anchor else raw.parts
    if sys.platform == "win32" and any(
        ":" in part or (part != ".." and part.rstrip(". ") != part) for part in parts
    ):
        return False, None, f"Refused: Windows 路径包含不安全的目录名或数据流。{raw}"
    target = Path(os.path.abspath(raw))
    resolved_home = _real_home()
    resolved_target = Path(os.path.realpath(target))
    # A relocated home (junction, folder redirection) makes roster.profile_root() report the real
    # path while configured_root() still reports the junction, so containment is decided on the
    # resolved components; the granted object is the resolved one either way.
    if not (target.is_relative_to(home_root) or resolved_target.is_relative_to(resolved_home)):
        return False, None, f"Refused: permission repair is restricted strictly to MISAKA home ({home_root})."
    if not resolved_target.is_relative_to(resolved_home):
        return False, None, "Refused: 此路径经链接解析后已超出 MISAKA 主目录。"
    state, reason = acl_target_state(target)
    if state not in {"dir", "file", "missing"}:
        return False, None, f"Refused: 无法安全修复此路径。{reason}"
    return True, target, ""


@dataclass(frozen=True)
class _AccessFailure:
    path: Path
    reason: str
    permission: bool = False

    def message(self) -> str:
        return f"{self.path}: {self.reason}"


def _access_error(path: Path, error: OSError) -> _AccessFailure:
    code = getattr(error, "winerror", None)
    if code in (32, 33):
        return _AccessFailure(path, "文件正被其他程序占用，请关闭占用程序后重试。")
    return _AccessFailure(path, str(error), isinstance(error, PermissionError) and code in (None, 5))


def _verify_file(path: Path, info: os.stat_result) -> _AccessFailure | None:
    if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_READONLY", 0):
        return _AccessFailure(path, "文件标为只读，请先在文件属性中取消只读。")
    try:
        if sys.platform == "win32":
            verify_windows_profile_save(path)
        else:
            with open(path, "r+b") as handle:
                handle.read(16)
    except OSError as error:
        return _access_error(path, error)
    return None


def _verify_directory_contents(directory: Path) -> list[_AccessFailure]:
    failures: list[_AccessFailure] = []
    for name in ("DESCRIBE.md", "SOUL.md"):
        child = directory / name
        state, info, error = probe_path_state(child)
        if state in {"missing", "link"}:
            continue
        if state != "file" or info is None:
            failures.append(_access_error(child, error) if error else _AccessFailure(child, "档案不是普通文件。"))
            continue
        if failure := _verify_file(child, info):
            failures.append(failure)

    if failure := _verify_directory_save(directory):
        failures.append(failure)
    return failures


def _verify_directory_save(directory: Path) -> _AccessFailure | None:
    probe = directory / f".acl-probe-{uuid.uuid4().hex}"
    try:
        with ExitStack() as cleanup:
            with open(probe, "xb") as handle:
                cleanup.callback(probe.unlink, missing_ok=True)
                handle.write(b"ok")
            if sys.platform == "win32":
                destination = probe.with_suffix(".tmp")
                with open(destination, "xb"):
                    cleanup.callback(destination.unlink, missing_ok=True)
                os.replace(probe, destination)
    except OSError as error:
        return _access_error(directory, error)
    return None


def _skip_repair_entry(entry: os.DirEntry, skip: set[str]) -> bool:
    if (entry.name.startswith((".", SISTER_STAGING_PREFIX)) or entry.name in skip or entry.is_symlink()):
        return True
    is_junction = getattr(entry, "is_junction", None)
    return callable(is_junction) and is_junction()


def _scan_failures(target: Path) -> list[_AccessFailure]:
    """Every blocked object in one pass, so a repair can grant them all before re-checking."""
    state, info, error = probe_path_state(target)
    if state == "file" and info is not None:
        failures = [failure] if (failure := _verify_file(target, info)) else []
        if not failures and sys.platform == "win32" and (failure := _verify_directory_save(target.parent)):
            failures.append(failure)
        return failures
    if state != "dir":
        return [_access_error(target, error) if error else _AccessFailure(target, "无法核实目标类型。")]

    profile_tree = Path(roster.profile_root())
    if target not in profile_tree.parents or acl_target_state(profile_tree)[0] != "dir":
        profile_tree = None
    failures: list[_AccessFailure] = []
    pending = deque([(target, 0)])
    seen: set[Path] = set()
    inodes: set[tuple[int, int]] = set()
    while pending:
        directory, depth = pending.popleft()
        if directory in seen:
            continue
        state, info, error = probe_path_state(directory)
        if state == "link" and directory != target:
            continue
        if state != "dir" or info is None:
            failures.append(_access_error(directory, error) if error else _AccessFailure(directory, "无法核实目录类型。"))
            continue
        inode = (info.st_dev, info.st_ino)
        if all(inode) and inode in inodes:
            continue
        seen.add(directory)
        inodes.add(inode)
        skip = {"__pycache__", "node_modules"}
        if _is_home_root(directory):
            skip.update(_HOME_RUNTIME_DIRS)
        if directory == target and profile_tree is not None:
            pending.appendleft((profile_tree, 0))
        try:
            with os.scandir(directory) as entries:
                failures.extend(_verify_directory_contents(directory))
                if depth >= _MAX_VERIFY_DEPTH:
                    continue
                for entry in entries:
                    if _skip_repair_entry(entry, skip) or not entry.is_dir(follow_symlinks=False):
                        continue
                    child = Path(entry.path)
                    if child == profile_tree:
                        continue
                    if len(seen) + len(pending) >= _MAX_VERIFY_DIRS:
                        failures.append(_AccessFailure(child, "目录超出单次复检范围，请选择更具体的档案目录。"))
                        return failures
                    pending.append((child, depth + 1))
        except OSError as error:
            failures.append(_access_error(directory, error))
    return failures


def _verify_access(target: Path) -> _AccessFailure | None:
    return next(iter(_scan_failures(target)), None)


def verify_accessible(target: Path) -> tuple[bool, str]:
    """Verify non-destructive read/write access in the requested directory and Sister tree."""
    failure = _verify_access(target)
    return (False, failure.message()) if failure else (True, "")


_ELEVATED_GRANT_MESSAGES = {
    3: "提权进程无法打开目标对象。",
    4: "目标对象解析到 MISAKA 主目录之外，提权修复已拒绝。",
    5: "提权进程无法读取目标对象的现有权限。",
    6: "提权进程写入权限失败。",
}


def _launch_uac_grant(target: Path, sid: str) -> tuple[bool, str]:
    """Trigger Windows standard UAC confirmation via ShellExecuteExW and wait deterministically for exit.

    The elevated process re-checks the object by handle and writes the DACL to that handle, so a
    path swapped while the confirmation dialog was up cannot redirect the grant.
    """
    if sys.platform != "win32":
        return False, "UAC is only available on Windows."
    if not is_valid_windows_sid(sid):
        return False, f"Invalid Windows SID: {sid!r}"
    state, reason = acl_target_state(target)
    if state not in {"dir", "file"}:
        return False, f"Refused: 无法核实提权修复目标。{reason}"
    if blocker := windows_acl_grant_blocker(target, sid, directory=state == "dir"):
        return False, blocker
    command = elevated_grant_command(target, sid, _real_home(), directory=state == "dir")
    if command is None:
        return False, "找不到可用的 Python 解释器或授权脚本，提权修复未启动。"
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

    params_str = subprocess.list2cmdline(command[1:])
    info = _SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "runas"
    info.lpFile = command[0]
    info.lpParameters = params_str
    info.nShow = 0

    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        err = ctypes.get_last_error()
        if err == 1223:  # ERROR_CANCELLED
            return False, "已取消 Windows 管理员确认，提权修复未启动，可随时重试。"
        return False, f"无法打开 Windows 管理员确认框（错误 {err}）。"
    proc_handle = info.hProcess
    if not proc_handle:
        return False, "Windows UAC launched without a waitable process handle."
    try:
        wait_res = kernel32.WaitForSingleObject(proc_handle, _UAC_TIMEOUT_MS)
        if wait_res == 0x102:  # WAIT_TIMEOUT
            return False, "等待 Windows 权限修复超时，结果尚未确认，修复程序可能仍在运行。"
        if wait_res != 0:
            return False, f"无法取得 Windows 权限修复的等待结果（{wait_res:#x}）。"
        exit_code = wintypes.DWORD(1)
        if not kernel32.GetExitCodeProcess(proc_handle, ctypes.byref(exit_code)):
            return False, "Could not read the exit code of the elevated repair."
        if exit_code.value != 0:
            return False, _ELEVATED_GRANT_MESSAGES.get(
                exit_code.value, f"提权修复进程以代码 {exit_code.value} 退出。"
            )
    finally:
        kernel32.CloseHandle(proc_handle)

    return True, ""


def _repair_result(target: Path | str, method: str, message: str, *, ok: bool = False) -> dict[str, Any]:
    return {"ok": ok, "method": method, "path": str(target), "verified_readable": ok, "message": message}


def _grant_blocker(failure: _AccessFailure) -> str | None:
    if failure.permission:
        state, _ = acl_target_state(failure.path)
        if state in {"dir", "file"} and (sid := current_windows_user_sid()):
            return windows_acl_grant_blocker(failure.path, sid, directory=state == "dir")
    return None


def _direct_repair(scope: Path) -> tuple[_AccessFailure | None, str]:
    """Grant every blocked object a fresh scan finds, re-checking until nothing new shows up.

    A directory that cannot be listed hides the files behind it, so the first scan reports only
    the directory and the files surface once it has been granted. Each round grants objects that
    have not been attempted yet, so an object that stays blocked still stops the repair.
    """
    attempted: set[Path] = set()
    for _ in range(_MAX_REPAIR_ROUNDS):
        pending = [item for item in _scan_failures(scope) if item.permission and item.path not in attempted]
        if not pending:
            break
        for candidate in pending[:_MAX_VERIFY_DIRS]:
            valid, target, reason = validate_repair_target(candidate.path)
            if not valid or target is None or not target.is_relative_to(scope):
                detail = reason or f"{candidate.reason} 请将该目录选为修复目标后重试。"
                return _AccessFailure(candidate.path, detail), ""
            attempted.add(candidate.path)
            healed, error = heal_windows_acl(target, real_home=str(_real_home()))
            if not healed:
                return candidate, error
    remaining = _verify_access(scope)
    if remaining is None:
        return None, ""
    if not remaining.permission:
        return remaining, ""
    reason = _grant_blocker(remaining) or remaining.reason
    return _AccessFailure(remaining.path, f"已授予修改权限，但复检仍未通过。{reason}"), ""


def _repair_elevated_file(path: Path) -> _AccessFailure | None:
    state, info, error = probe_path_state(path)
    if state != "file" or info is None:
        return _access_error(path, error) if error else _AccessFailure(path, "档案不是普通文件。")
    if (failure := _verify_file(path, info)) and not failure.permission:
        return failure
    healed, heal_error = heal_windows_acl(path, real_home=str(_real_home()))
    if not healed:
        return _AccessFailure(path, heal_error)
    return _verify_file(path, info)


def _repair_elevated_scope(scope: Path, state: str) -> _AccessFailure | None:
    """Grant the current user's SID modify rights per object when already running elevated."""
    if state == "denied":
        state = acl_target_state(scope)[0]
    if state == "file":
        if failure := _repair_elevated_file(scope):
            return failure
        return _verify_directory_save(scope.parent)
    if state != "dir":
        return _AccessFailure(scope, "无法核实目标类型。")

    profile_tree = Path(roster.profile_root())
    if scope not in profile_tree.parents or acl_target_state(profile_tree)[0] != "dir":
        profile_tree = None
    pending = deque([(scope, 0)])
    seen: set[Path] = set()
    inodes: set[tuple[int, int]] = set()
    while pending:
        directory, depth = pending.popleft()
        if directory in seen:
            continue
        dir_state, info, error = probe_path_state(directory)
        if dir_state == "link" and directory != scope:
            continue
        already_healed = False
        if dir_state == "denied" and acl_target_state(directory)[0] == "dir":
            healed, heal_error = heal_windows_acl(directory, real_home=str(_real_home()))
            if not healed:
                return _AccessFailure(directory, heal_error)
            already_healed = True
            dir_state, info, error = probe_path_state(directory)
        if dir_state != "dir" or info is None:
            return _access_error(directory, error) if error else _AccessFailure(directory, "无法核实目录类型。")
        inode = (info.st_dev, info.st_ino)
        if all(inode) and inode in inodes:
            continue
        seen.add(directory)
        inodes.add(inode)
        if not already_healed:
            healed, heal_error = heal_windows_acl(directory, real_home=str(_real_home()))
            if not healed:
                return _AccessFailure(directory, heal_error)
        for name in ("DESCRIBE.md", "SOUL.md"):
            child = directory / name
            child_state, _child_info, child_error = probe_path_state(child)
            if child_state in {"missing", "link"}:
                continue
            if child_state != "file":
                return _access_error(child, child_error) if child_error else _AccessFailure(child, "档案不是普通文件。")
            if failure := _repair_elevated_file(child):
                return failure
        if failure := _verify_directory_save(directory):
            return failure
        skip = {"__pycache__", "node_modules"}
        if _is_home_root(directory):
            skip.update(_HOME_RUNTIME_DIRS)
        if directory == scope and profile_tree is not None:
            pending.appendleft((profile_tree, 0))
        if depth >= _MAX_VERIFY_DEPTH:
            continue
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if _skip_repair_entry(entry, skip) or not entry.is_dir(follow_symlinks=False):
                        continue
                    child_dir = Path(entry.path)
                    if child_dir == profile_tree:
                        continue
                    if len(seen) + len(pending) >= _MAX_VERIFY_DIRS:
                        return _AccessFailure(child_dir, "目录超出单次修复范围，请选择更具体的档案目录。")
                    pending.append((child_dir, depth + 1))
        except OSError as scan_error:
            return _access_error(directory, scan_error)
    return None


def repair_profile_permissions(
    target: str | os.PathLike[str] | None = None,
    *,
    allow_uac: bool = True,
) -> dict[str, Any]:
    """Deterministically repair Windows ACLs on a whitelisted MISAKA directory and verify read/write."""
    ok_path, scope, reason = validate_repair_target(target)
    if not ok_path or scope is None:
        return _repair_result(target or "", "rejected", reason)
    state, _info, _error = probe_path_state(scope)
    if state == "missing":
        return _repair_result(scope, "missing", f"目标路径尚不存在。{scope}")
    if sys.platform != "win32":
        access = _verify_access(scope)
        reason = access.message() if access else "Windows ACL repair is not needed on this OS."
        return _repair_result(scope, "noop", reason, ok=access is None)
    if is_windows_elevated():
        failure = _repair_elevated_scope(scope, state)
        if failure is not None:
            return _repair_result(scope, "elevated", failure.message())
        return _repair_result(
            scope,
            "elevated",
            "已在管理员终端中为当前账号补齐读写和替换权限。"
            f"管理员令牌的复检不能完全替代普通账号，建议用 Obsidian 或普通终端再确认一次可保存。{scope}",
            ok=True,
        )
    access = _verify_access(scope)

    obsidian_hint = "（若 Obsidian 仍留有先前的保存失败提示，关闭旧通知后按 Ctrl+S 即可确认保存成功。）"
    verified = (f"文件可正常读写和替换保存。{scope}" if state == "file"
                else f"目录和复检范围内的档案可正常读写和替换保存。{scope}")
    if access is None:
        return _repair_result(scope, "direct", verified, ok=True)
    access, command_error = _direct_repair(scope)
    if access is None:
        return _repair_result(scope, "direct", f"权限已修复。{verified}{obsidian_hint}", ok=True)
    if not access.permission:
        return _repair_result(scope, "direct", access.message())
    if blocker := _grant_blocker(access):
        return _repair_result(scope, "direct", f"{access.path}: {blocker}")
    if not allow_uac:
        detail = f" {command_error}" if command_error else ""
        return _repair_result(scope, "direct", f"可通过 Windows 管理员确认框继续修复。{access.message()}{detail}")

    valid, blocked, reason = validate_repair_target(access.path)
    if not valid or blocked is None or not blocked.is_relative_to(scope):
        return _repair_result(scope, "rejected", reason or "Refused: 待修复对象已超出确认范围。")
    sid, sid_error = repair_target_sid()
    if not sid:
        return _repair_result(scope, "direct", sid_error)
    elevated, error = _launch_uac_grant(blocked, sid)
    if not elevated:
        return _repair_result(scope, "uac", f"{error} {blocked}")
    remaining = _verify_access(scope)
    if remaining:
        if blocker := _grant_blocker(remaining):
            return _repair_result(scope, "uac", f"{remaining.path}: {blocker}")
        return _repair_result(scope, "uac", f"已执行提权修复，复检仍发现受限对象。{remaining.message()}")
    return _repair_result(scope, "uac", f"已通过 Windows 管理员确认修复。{verified}{obsidian_hint}", ok=True)


def command(argv: list[str]) -> int:
    """Diagnose local MISAKA runtime, credentials, PDF/OCR toolchain, LCM DB, and repair Windows profile permissions."""
    parser = argparse.ArgumentParser(
        prog="misaka doctor",
        description="Diagnose local MISAKA environment (offline by default) or repair Windows profile permissions.",
    )
    parser.add_argument("--fix-permissions", action="store_true", help="Repair Windows ACLs on MISAKA profile directories.")
    parser.add_argument("--target", default=None, help="Optional directory inside MISAKA home to repair.")
    parser.add_argument("--no-uac", action="store_true", help="Do not trigger a Windows UAC elevation prompt.")
    parser.add_argument("--online", action="store_true", help="Also probe configured gateway reachability (zero token).")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON diagnostics report.")
    parser.add_argument("--cwd", default=None, help="Project directory to inspect (default: current directory).")
    args = parser.parse_args(argv)
    if args.fix_permissions:
        result = repair_profile_permissions(args.target, allow_uac=not args.no_uac)
        stream = sys.stdout if result["ok"] else sys.stderr
        print(result["message"], file=stream)
        return 0 if result["ok"] else 1
    from misaka.cli import doctor as doctor_cli

    forwarded: list[str] = []
    if args.online:
        forwarded.append("--online")
    if args.json:
        forwarded.append("--json")
    if args.cwd:
        forwarded.extend(["--cwd", args.cwd])
    return doctor_cli.run(forwarded)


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
        if params.sister is None:
            target = root
        else:
            # Only an omitted ID means the whole sisters root. An empty or blank one is a mistake,
            # and repairing the root would grant rights over every other Sister's folder too.
            sid = params.sister.strip()
            if not sid or any(separator in sid for separator in "/\\:") or sid in {".", ".."}:
                return {"content": [{"type": "text", "text": f"Invalid Sister ID: {params.sister!r}"}], "details": {}}
            target = root / sid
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
