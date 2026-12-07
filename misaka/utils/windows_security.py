"""Shared Windows token and ACL helpers (no core/network imports; safe for config, core, and extensions)."""

from __future__ import annotations

import locale
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

_WINDOWS_SID_RE = re.compile(r"^S-1-\d+(?:-\d+)+$")


def is_valid_windows_sid(sid: str | None) -> bool:
    return bool(isinstance(sid, str) and _WINDOWS_SID_RE.fullmatch(sid))


def is_windows_elevated() -> bool:
    """Return True when the current process runs with an elevated Windows token."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(wintypes.HANDLE(-1), 0x0008, ctypes.byref(token)):
        return False
    try:
        elevated, length = wintypes.DWORD(), wintypes.DWORD()
        ok = advapi32.GetTokenInformation(
            token, 20, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(length),
        )
        return bool(ok and elevated.value)
    finally:
        kernel32.CloseHandle(token)


def current_windows_user_sid() -> str | None:
    """Return the logged-in Windows user's validated SID string (e.g. S-1-5-21-...), or None."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(wintypes.HANDLE(-1), 0x0008, ctypes.byref(token)):
        return None
    try:
        needed = wintypes.DWORD(0)
        advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))  # TokenUser = 1
        if needed.value == 0:
            return None
        buf = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(token, 1, buf, needed.value, ctypes.byref(needed)):
            return None
        sid_ptr = ctypes.c_void_p.from_buffer(buf).value
        if not sid_ptr:
            return None
        sid_str = wintypes.LPWSTR()
        if not advapi32.ConvertSidToStringSidW(ctypes.c_void_p(sid_ptr), ctypes.byref(sid_str)):
            return None
        try:
            value = str(sid_str.value) if sid_str.value else None
            return value if is_valid_windows_sid(value) else None
        finally:
            kernel32.LocalFree(sid_str)
    finally:
        kernel32.CloseHandle(token)


def probe_path_state(path: str | os.PathLike[str]) -> tuple[str, os.stat_result | None, OSError | None]:
    """Read metadata without following links and distinguish missing entries from denied access."""
    try:
        info = os.lstat(path)
        attributes = getattr(info, "st_file_attributes", None)
        is_junction = getattr(os.path, "isjunction", None)
        if stat.S_ISLNK(info.st_mode) or (
            attributes is None and callable(is_junction) and is_junction(path)
        ) or (attributes or 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
            return "link", info, None
    except (FileNotFoundError, NotADirectoryError) as error:
        return "missing", None, error
    except PermissionError as error:
        return "denied", None, error
    except OSError as error:
        return "error", None, error
    if stat.S_ISDIR(info.st_mode):
        return "dir", info, None
    if stat.S_ISREG(info.st_mode):
        return "file", info, None
    return "error", info, OSError(f"Unsupported file type: {path}")


def _is_denied_plain_directory(path: Path) -> bool:
    """Windows can expose the entry's attributes when opening it fails with access denied."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    attributes = ctypes.WinDLL("kernel32", use_last_error=True).GetFileAttributesW
    attributes.argtypes = [wintypes.LPCWSTR]
    attributes.restype = wintypes.DWORD
    result = attributes(str(path))
    return (result != 0xFFFFFFFF and bool(result & stat.FILE_ATTRIBUTE_DIRECTORY)
            and not result & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def acl_target_state(path: str | os.PathLike[str]) -> tuple[str, str]:
    """Check the actual path components used for a single-object ACL operation."""
    target = Path(os.path.abspath(path))
    for parent in reversed(target.parents):
        state, _, error = probe_path_state(parent)
        if state == "missing":
            return state, str(error)
        if state != "dir":
            detail = f" ({error})" if error else ""
            return "error", f"Cannot verify directory {parent}{detail}."
    state, info, error = probe_path_state(target)
    if state == "denied" and _is_denied_plain_directory(target):
        return "dir", ""
    if state == "link" or (state == "file" and info is not None and info.st_nlink > 1):
        return "link", f"Target {target} has a link to another path."
    return state, str(error) if error else ""


def resolve_icacls() -> str | None:
    """Resolve the system utility once so direct repair and UAC launch the same executable."""
    root = os.environ.get("SystemRoot")
    if root and os.path.isabs(root):
        candidate = Path(root, "System32", "icacls.exe")
        if probe_path_state(candidate)[0] == "file":
            return str(candidate)
    candidate = shutil.which("icacls.exe")
    if candidate and os.path.isabs(candidate) and os.path.normcase(os.path.dirname(candidate)) != os.path.normcase(os.getcwd()):
        return candidate
    return None


def build_icacls_grant_args(path: str | os.PathLike[str], sid: str, *, directory: bool = True) -> list[str]:
    """Grant this object Modify, inheritable only for directories."""
    if not is_valid_windows_sid(sid):
        raise ValueError(f"Invalid Windows SID: {sid!r}")
    rights = "(OI)(CI)M" if directory else "M"
    # /T still walks through directory junctions, even with /L.
    return [os.path.normpath(path), "/grant", f"*{sid}:{rights}", "/C", "/Q", "/L"]


def _decode_icacls_output(data: bytes) -> str:
    for encoding in dict.fromkeys(("utf-8", "mbcs", locale.getpreferredencoding(False))):
        try:
            return data.decode(encoding).strip()
        except (UnicodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace").strip()


def heal_windows_acl(path: str | os.PathLike[str]) -> tuple[bool, str]:
    """Grant the current Windows user modify rights on one verified path."""
    if sys.platform != "win32" or not path:
        return True, ""
    state, reason = acl_target_state(path)
    if state == "missing":
        return True, ""
    if state not in {"dir", "file"}:
        return False, reason
    sid = current_windows_user_sid()
    if not is_valid_windows_sid(sid):
        return False, "Could not determine a valid Windows user SID."
    executable = resolve_icacls()
    if executable is None:
        return False, "Could not locate the Windows icacls.exe utility."
    cmd = [executable, *build_icacls_grant_args(path, sid, directory=state == "dir")]
    try:
        proc = subprocess.run(cmd, capture_output=True, check=False, timeout=20)
    except (OSError, subprocess.SubprocessError) as error:
        return False, str(error)
    if proc.returncode != 0:
        detail = _decode_icacls_output(proc.stderr or proc.stdout) or f"icacls exited {proc.returncode}"
        return False, detail
    return True, ""


__all__ = [
    "acl_target_state",
    "build_icacls_grant_args",
    "current_windows_user_sid",
    "heal_windows_acl",
    "is_valid_windows_sid",
    "is_windows_elevated",
    "probe_path_state",
    "resolve_icacls",
]
