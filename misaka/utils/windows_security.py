"""Shared Windows token and ACL helpers (no core/network imports; safe for config, core, and extensions)."""

from __future__ import annotations

import os
import re
import subprocess
import sys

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


def build_icacls_grant_args(path: str | os.PathLike[str], sid: str, *, recursive: bool = True) -> list[str]:
    """Build safe icacls grant arguments using ``/L`` so symlinks inside skills/ are never traversed outside."""
    if not is_valid_windows_sid(sid):
        raise ValueError(f"Invalid Windows SID: {sid!r}")
    args = [str(path), "/grant", f"*{sid}:(OI)(CI)M", "/C", "/Q", "/L"]
    if recursive:
        args.append("/T")
    return args


def heal_windows_acl(path: str | os.PathLike[str], *, recursive: bool = True) -> tuple[bool, str]:
    """Grant the current Windows user modify rights on ``path`` without following reparse points."""
    if sys.platform != "win32" or not path or not os.path.exists(path):
        return True, ""
    sid = current_windows_user_sid()
    if not sid:
        return False, "Could not determine a valid Windows user SID."
    cmd = ["icacls.exe", *build_icacls_grant_args(path, sid, recursive=recursive)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=20)
    except (OSError, subprocess.SubprocessError) as error:
        return False, str(error)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"icacls exited {proc.returncode}").strip()
        return False, detail
    return True, ""


__all__ = [
    "build_icacls_grant_args",
    "current_windows_user_sid",
    "heal_windows_acl",
    "is_valid_windows_sid",
    "is_windows_elevated",
]
