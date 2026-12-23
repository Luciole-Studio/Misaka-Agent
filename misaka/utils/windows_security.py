"""Shared Windows token and ACL helpers (no core/network imports; safe for config, core, and extensions)."""

from __future__ import annotations

import os
import re
import stat
import sys
from pathlib import Path

_WINDOWS_SID_RE = re.compile(r"^S-1-\d+(?:-\d+)+$")
_FILE_READ_DATA = 0x1
_FILE_WRITE_DATA = 0x2
_DELETE = 0x10000
_PROFILE_SAVE_ACCESS = _FILE_READ_DATA | _FILE_WRITE_DATA | _DELETE
_FILE_SHARE_READ = 0x1
_FILE_SHARE_ALL = 0x1 | 0x2 | 0x4  # READ, WRITE, DELETE
_OPEN_EXISTING = 3
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000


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
        return _windows_sid_text(advapi32, kernel32, sid_ptr) if sid_ptr else None
    finally:
        kernel32.CloseHandle(token)


def _windows_sid_text(advapi32, kernel32, sid: int) -> str | None:
    import ctypes
    from ctypes import wintypes

    convert = advapi32.ConvertSidToStringSidW
    convert.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)]
    convert.restype = wintypes.BOOL
    free = kernel32.LocalFree
    free.argtypes = [wintypes.HLOCAL]
    free.restype = wintypes.HLOCAL
    sid_text = wintypes.LPWSTR()
    if not convert(sid, ctypes.byref(sid_text)):
        return None
    try:
        value = sid_text.value
        return value if is_valid_windows_sid(value) else None
    finally:
        free(sid_text)


def verify_windows_profile_save(path: Path) -> None:
    """Probe Windows read, write and replacement access without changing the file."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel32.CreateFileW
    open_file.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    open_file.restype = wintypes.HANDLE
    close = kernel32.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    handle = open_file(str(path), _PROFILE_SAVE_ACCESS, _FILE_SHARE_ALL, None,
                       _OPEN_EXISTING, _FILE_FLAG_OPEN_REPARSE_POINT, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = (wintypes.DWORD * 2)()  # FILE_ATTRIBUTE_TAG_INFO
        attributes = kernel32.GetFileInformationByHandleEx
        attributes.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        attributes.restype = wintypes.BOOL
        if not attributes(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):  # FileAttributeTagInfo
            raise OSError(f"Cannot verify the opened profile file: {ctypes.WinError(ctypes.get_last_error())}")
        if info[0] & (stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise OSError("The opened profile file is a directory or reparse point.")
    finally:
        close(handle)


def _dacl_has_explicit_deny(dacl: int, sid: str, advapi32, kernel32) -> bool | None:
    import ctypes
    from ctypes import wintypes

    class AclHeader(ctypes.Structure):
        _fields_ = [("revision", wintypes.BYTE), ("reserved", wintypes.BYTE), ("size", wintypes.WORD),
                    ("ace_count", wintypes.WORD), ("reserved2", wintypes.WORD)]

    class AccessAceHeader(ctypes.Structure):
        _fields_ = [("type", wintypes.BYTE), ("flags", wintypes.BYTE),
                    ("size", wintypes.WORD), ("mask", wintypes.DWORD)]

    get_ace = advapi32.GetAce
    get_ace.argtypes = [wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID)]
    get_ace.restype = wintypes.BOOL
    for index in range(AclHeader.from_address(dacl).ace_count):
        entry = wintypes.LPVOID()
        if not get_ace(dacl, index, ctypes.byref(entry)) or entry.value is None:
            return None
        header = AccessAceHeader.from_address(entry.value)
        if header.flags & 0x10:  # INHERITED_ACE
            continue
        if header.type in (6, 10, 12):  # Object or callback deny ACE
            return None
        if header.type != 1:  # ACCESS_DENIED_ACE_TYPE
            continue
        header_size = ctypes.sizeof(AccessAceHeader)
        if header.size < header_size + 8:  # SID revision, count and identifier authority.
            return None
        ace_sid = _windows_sid_text(advapi32, kernel32, entry.value + header_size)
        if ace_sid is None:
            return None
        if ace_sid == sid:
            return True
    return False


def _windows_has_explicit_deny(path: Path, sid: str) -> bool | None:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # Named security metadata stays readable on some directories that cannot be opened.
    security_info = advapi32.GetNamedSecurityInfoW
    security_info.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID,
        ctypes.POINTER(wintypes.LPVOID), wintypes.LPVOID, ctypes.POINTER(wintypes.LPVOID),
    ]
    security_info.restype = wintypes.DWORD
    dacl, descriptor = wintypes.LPVOID(), wintypes.LPVOID()
    free = kernel32.LocalFree
    free.argtypes = [wintypes.HLOCAL]
    free.restype = wintypes.HLOCAL
    try:
        # SE_FILE_OBJECT, DACL_SECURITY_INFORMATION.
        if security_info(str(path), 1, 4, None, None, ctypes.byref(dacl), None, ctypes.byref(descriptor)):
            return None
        return _dacl_has_explicit_deny(dacl.value, sid, advapi32, kernel32) if dacl.value else False
    finally:
        if descriptor.value:
            free(descriptor)


def windows_acl_grant_blocker(path: Path, sid: str, *, directory: bool) -> str | None:
    """Require a readable ACL because a grant can remove deny entries for the same SID."""
    kind = "dir" if directory else "file"
    if acl_target_state(path)[0] != kind:
        return "无法核实 Windows 权限修复目标，请检查路径后重试。"
    denied = _windows_has_explicit_deny(path, sid)
    if acl_target_state(path)[0] != kind:
        return "Windows 权限修复目标已变更，请检查路径后重试。"
    if denied is None:
        return "无法核实此路径的 Windows 权限，请让管理员在文件安全属性中检查权限后重试。"
    if denied:
        return "检测到对当前账号的显式拒绝权限，已保留该条目。请在 Windows 文件安全属性中检查，或请管理员调整。"
    return None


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
    """Check the actual path components used for a single-object ACL operation.

    A redirected ancestor (the junction or symlink that OneDrive and folder redirection leave
    behind) is resolved to the directory it really is, so a relocated home can still be repaired.
    The target itself must stay a plain object.
    """
    target = Path(os.path.abspath(path))
    for parent in reversed(target.parents):
        state, _, error = probe_path_state(parent)
        if state == "link":
            parent = Path(os.path.realpath(parent))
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


def elevated_grant_command(
    path: str | os.PathLike[str], sid: str, real_home: str | os.PathLike[str], *, directory: bool,
) -> list[str] | None:
    """Argv for the elevated step: our own helper, which grants by handle instead of by path.

    Nothing here is resolved from PATH or ``SystemRoot``; the helper is the file next to this
    module and runs under the interpreter that is already executing Misaka.
    """
    if sys.platform != "win32" or not is_valid_windows_sid(sid):
        return None
    helper = Path(__file__).resolve().with_name("windows_acl_apply.py")
    executable = sys.executable
    if not executable or probe_path_state(executable)[0] != "file" or probe_path_state(helper)[0] != "file":
        return None
    return [
        executable, "-I", "-S", str(helper), os.path.normpath(path), sid, os.path.normpath(real_home),
        "dir" if directory else "file",
    ]


def _query_session_text(query, free_memory, session: int, info_class: int) -> str | None:
    import ctypes
    from ctypes import wintypes

    pointer, returned = wintypes.LPWSTR(), wintypes.DWORD(0)
    if not query(None, session, info_class, ctypes.byref(pointer), ctypes.byref(returned)):
        return None
    try:
        return pointer.value
    finally:
        free_memory(ctypes.cast(pointer, wintypes.LPVOID))


def _lookup_account_sid(advapi32, kernel32, account: str) -> str | None:
    import ctypes
    from ctypes import wintypes

    lookup = advapi32.LookupAccountNameW
    lookup.argtypes = [
        wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID, ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
    ]
    lookup.restype = wintypes.BOOL
    sid_size, domain_size, sid_use = wintypes.DWORD(0), wintypes.DWORD(0), wintypes.DWORD(0)
    lookup(None, account, None, ctypes.byref(sid_size), None, ctypes.byref(domain_size), ctypes.byref(sid_use))
    if not sid_size.value:
        return None
    sid_buffer = ctypes.create_string_buffer(sid_size.value)
    domain = ctypes.create_unicode_buffer(domain_size.value or 1)
    if not lookup(
        None, account, sid_buffer, ctypes.byref(sid_size), domain, ctypes.byref(domain_size), ctypes.byref(sid_use),
    ):
        return None
    return _windows_sid_text(advapi32, kernel32, ctypes.cast(sid_buffer, ctypes.c_void_p).value)


def console_windows_user_sid() -> tuple[str | None, str]:
    """The SID of the account signed in at the console session, and why it may be missing.

    ``no-session`` means Windows reports no console session at all. ``unverified`` means a session
    exists but its account could not be resolved, which must not be read as "nobody is signed
    in": an elevated process would then grant rights to whichever account it happens to run as.
    """
    if sys.platform != "win32":
        return None, "no-session"
    import ctypes
    from ctypes import wintypes

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD
        query = wtsapi32.WTSQuerySessionInformationW
        free_memory = wtsapi32.WTSFreeMemory
    except (AttributeError, OSError):
        return None, "unverified"

    session = kernel32.WTSGetActiveConsoleSessionId()
    if session == 0xFFFFFFFF:  # no console session is attached
        return None, "no-session"

    query.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(wintypes.DWORD),
    ]
    query.restype = wintypes.BOOL
    free_memory.argtypes = [wintypes.LPVOID]
    free_memory.restype = None

    name = _query_session_text(query, free_memory, session, 5)  # WTSUserName
    domain = _query_session_text(query, free_memory, session, 7)  # WTSDomainName
    if not name or domain is None:
        # A domain query that fails leaves `CORP\alice` indistinguishable from a local `alice`,
        # and LookupAccountNameW resolves local accounts first.
        return None, "unverified"
    account = f"{domain}\\{name}" if domain else name
    sid = _lookup_account_sid(advapi32, kernel32, account)
    return (sid, "ok") if sid else (None, "unverified")


def interactive_windows_user_sid() -> str | None:
    """The SID of the account signed in at the console session, or None when there is none."""
    return console_windows_user_sid()[0]


def repair_target_sid() -> tuple[str | None, str]:
    """The SID whose profile may be repaired, or the reason it cannot be trusted.

    A UAC prompt or ``runas`` can leave the process running as a different account, and granting
    that account modify rights leaves the signed-in user unable to save while the repair reports
    success. Refuse instead of granting the wrong account.
    """
    token_sid = current_windows_user_sid()
    if not is_valid_windows_sid(token_sid):
        return None, "Could not determine a valid Windows user SID."
    console_sid, status = console_windows_user_sid()
    if status == "unverified":
        return None, (
            "无法核实当前登录的 Windows 账号，已拒绝修改权限。"
            "请在普通终端中用自己的账号重新打开 Misaka 后重试。"
        )
    if status == "ok" and console_sid != token_sid:
        return None, (
            "当前进程以另一个 Windows 账号运行，权限会授给错误的账号。请用你自己的账号重新打开 Misaka，"
            "或用自己的凭据通过管理员确认框，再运行权限修复。"
        )
    return token_sid, ""


def heal_windows_acl(path: str | os.PathLike[str], *, real_home: str | None = None) -> tuple[bool, str]:
    """Grant the current Windows user modify rights on one verified path.

    ``real_home`` makes the grant refuse an object that resolves outside MISAKA home; pass it
    whenever the path was not validated by the caller in this very process.
    """
    if sys.platform != "win32" or not path:
        return True, ""
    state, reason = acl_target_state(path)
    if state == "missing":
        return True, ""
    if state not in {"dir", "file"}:
        return False, reason
    sid, sid_error = repair_target_sid()
    if sid is None:
        return False, sid_error
    if blocker := windows_acl_grant_blocker(Path(path), sid, directory=state == "dir"):
        return False, blocker
    from misaka.utils.windows_acl_apply import apply_grant

    code, message = apply_grant(str(path), sid, real_home, directory=state == "dir")
    return (True, "") if code == 0 else (False, message or f"权限写入失败（代码 {code}）。")


def _replace_profile(kernel32, target: Path, staged: Path, backup: Path) -> bool:
    from ctypes import wintypes

    replace = kernel32.ReplaceFileW
    replace.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                        wintypes.LPVOID, wintypes.LPVOID]
    replace.restype = wintypes.BOOL
    return bool(replace(str(target), str(staged), str(backup), 0, None, None))


def rewrite_profile_file(path: str | os.PathLike[str], expected: bytes, text: str) -> tuple[bool, str]:
    """Stage and flush UTF-8 before replacing a verified, write-locked profile.

    ReplaceFileW keeps the target's permissions. Sharing deletion permits that
    specific replacement, so retain the displaced file as a private recovery
    copy and detect a competing rename by comparing file identities.
    """
    if sys.platform != "win32":
        return False, "rewrite_profile_file is only available on Windows."
    import ctypes
    import msvcrt
    import tempfile
    import uuid
    from ctypes import wintypes

    target = Path(path)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    data = text.encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".utf8-", delete_on_close=False) as stage:
        if stage.write(data) != len(data):
            return False, "临时文件写入不完整。"
        stage.flush()
        os.fsync(stage.fileno())
        staged = Path(stage.name)
        saved = os.fstat(stage.fileno())
        stage.close()
        if staged.read_bytes() != data:
            return False, "临时文件复核失败。"
        handle = create(str(target), 0x80000000, _FILE_SHARE_READ | 0x4, None,
                        _OPEN_EXISTING, _FILE_FLAG_OPEN_REPARSE_POINT, None)
        if handle in (0, wintypes.HANDLE(-1).value):
            return False, f"无法锁定原文件（错误 {ctypes.get_last_error()}）。"
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            kernel32.CloseHandle(wintypes.HANDLE(handle))
            raise
        with os.fdopen(fd, "rb") as opened:
            original = os.fstat(fd)
            if original.st_nlink != 1 or opened.read() != expected:
                return False, "changed"
            backup = target.with_name(f".{target.name}.pre-utf8-{uuid.uuid4().hex}.bak")
            if not os.path.samestat(original, target.lstat()):
                return False, "changed"
            if not _replace_profile(kernel32, target, staged, backup):
                code = ctypes.get_last_error()
                if backup.exists() and not target.exists():
                    # Windows rename refuses to overwrite a concurrent save.
                    backup.rename(target)
                return False, f"替换原文件失败（错误 {code}）。"
            if not os.path.samestat(original, backup.lstat()):
                # A competing save won just before ReplaceFileW. Roll it back
                # only if this conversion is still the current file.
                if not os.path.samestat(saved, target.lstat()):
                    return False, f"检测到并发保存，请检查 {backup.name}。"
                # Another editor can win the race *again* during rollback. Never send
                # the displaced file to the temporary path that the context manager owns.
                recovery = target.with_name(f".{target.name}.rollback-{uuid.uuid4().hex}.bak")
                if not _replace_profile(kernel32, target, backup, recovery):
                    return False, f"并发保存后回滚失败，请检查 {backup.name} 和 {recovery.name}。"
                try:
                    with recovery.open("rb") as displaced:
                        if os.path.samestat(saved, os.fstat(displaced.fileno())) and displaced.read(len(data) + 1) == data:
                            return False, "changed"
                except OSError:
                    return False, f"无法复核回滚时保留的文件，请检查 {recovery.name}。"
                return False, f"回滚时再次发生并发保存，另一份修改已保留在 {recovery.name}。"
            if not os.path.samestat(saved, target.lstat()) or target.read_bytes() != data:
                return False, f"替换后文件变动，请检查 {backup.name}。"
    return True, ""


__all__ = [
    "acl_target_state",
    "console_windows_user_sid",
    "current_windows_user_sid",
    "elevated_grant_command",
    "heal_windows_acl",
    "interactive_windows_user_sid",
    "is_valid_windows_sid",
    "is_windows_elevated",
    "probe_path_state",
    "repair_target_sid",
    "rewrite_profile_file",
    "verify_windows_profile_save",
    "windows_acl_grant_blocker",
]
