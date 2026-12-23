"""Apply one ACL grant to an opened handle; the elevated half of Windows permission repair.

The elevated step must not trust a path it was handed. Between the pre-flight check and the UAC
confirmation a process running as the same user can replace a validated ancestor directory with a
junction that points outside MISAKA home, and a path-based grant would then hand that account
modify rights on an object nobody asked for. Holding a handle does not freeze the path either:
measured on Windows, only a handle that itself holds DELETE access blocks a rename, and the
denied directories this repair exists for are exactly the ones the user cannot open that way.

So the target is opened by handle, the handle's final path is checked against the real home, and
the DACL is written to that same handle. Nothing that happens to the path afterwards can redirect
the grant.

Standalone by design: it is launched as ``python <this file> ...`` from the elevated process and
imports nothing but the standard library.
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

_SE_FILE_OBJECT = 1
_DACL_SECURITY_INFORMATION = 0x4
# Security descriptor control bit; the SetSecurityInfo flag that preserves it is a different value.
_SE_DACL_PROTECTED = 0x1000
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_ACL_REVISION = 2
_ACCESS_ALLOWED_ACE_TYPE = 0x0
_INHERITED_ACE = 0x10
_OBJECT_INHERIT_ACE = 0x1
_CONTAINER_INHERIT_ACE = 0x2
# FILE_GENERIC_READ | FILE_GENERIC_WRITE | DELETE | SYNCHRONIZE, what icacls prints as "M".
_MODIFY_MASK = 0x001301BF
_READ_CONTROL = 0x00020000
_WRITE_DAC = 0x00040000
_FILE_SHARE_ALL = 0x1 | 0x2 | 0x4
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_ERROR_ACCESS_DENIED = 5
# NtOpenFile CreateOptions and OBJECT_ATTRIBUTES.Attributes.
_FILE_DIRECTORY_FILE = 0x00000001
_FILE_NON_DIRECTORY_FILE = 0x00000040
_OBJ_CASE_INSENSITIVE = 0x00000040

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_CANNOT_OPEN = 3
EXIT_OUTSIDE_HOME = 4
EXIT_SECURITY_UNAVAILABLE = 5
EXIT_GRANT_FAILED = 6


class _AclHeader(ctypes.Structure):
    _fields_ = [
        ("revision", wintypes.BYTE),
        ("sbz1", wintypes.BYTE),
        ("size", wintypes.WORD),
        ("ace_count", wintypes.WORD),
        ("sbz2", wintypes.WORD),
    ]


class _AceHeader(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.BYTE),
        ("flags", wintypes.BYTE),
        ("size", wintypes.WORD),
        ("mask", wintypes.DWORD),
    ]


def _inside(path: str, root: str) -> bool:
    path = os.path.normcase(os.path.abspath(path))
    root = os.path.normcase(os.path.abspath(root))
    return path == root or path.startswith(root + os.sep)


def _final_path(kernel32, handle: int) -> str | None:
    query = kernel32.GetFinalPathNameByHandleW
    query.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    query.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    length = query(handle, buffer, len(buffer), 0)  # VOLUME_NAME_DOS
    if not length or length >= len(buffer):
        return None
    text = buffer.value
    return text.removeprefix("\\\\?\\")


class _UnicodeString(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.USHORT),
        ("maximum_length", wintypes.USHORT),
        ("buffer", wintypes.LPWSTR),
    ]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.ULONG),
        ("root_directory", wintypes.HANDLE),
        ("object_name", ctypes.POINTER(_UnicodeString)),
        ("attributes", wintypes.ULONG),
        ("security_descriptor", wintypes.LPVOID),
        ("security_quality_of_service", wintypes.LPVOID),
    ]


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [("status", ctypes.c_long), ("information", ctypes.c_void_p)]


def _nt_open_for_security(path: str, *, directory: bool) -> tuple[int, str]:
    """``READ_CONTROL | WRITE_DAC`` on the object ``path`` leads to, through the native open.

    CreateFileW asks for SYNCHRONIZE on top of the requested access, and an object whose DACL
    grants this account nothing denies that even when the access mask is empty: measured on
    Windows, no CreateFileW mask opens such a directory, while the owner still holds the security
    rights the grant needs. NtOpenFile asks for exactly those.
    """
    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    open_file = ntdll.NtOpenFile
    open_file.argtypes = [
        ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, ctypes.POINTER(_ObjectAttributes),
        ctypes.POINTER(_IoStatusBlock), wintypes.DWORD, wintypes.DWORD,
    ]
    open_file.restype = ctypes.c_long

    text = "\\??\\" + os.path.normpath(path)
    buffer = ctypes.create_unicode_buffer(text)
    name = _UnicodeString()
    # Length is in bytes of UTF-16, and one code point outside the BMP is two units.
    name.length = len(text.encode("utf-16-le", "surrogatepass"))
    name.maximum_length = name.length + 2
    name.buffer = ctypes.cast(buffer, wintypes.LPWSTR)
    attributes = _ObjectAttributes()
    attributes.length = ctypes.sizeof(_ObjectAttributes)
    attributes.object_name = ctypes.pointer(name)
    attributes.attributes = _OBJ_CASE_INSENSITIVE

    handle = wintypes.HANDLE()
    status = open_file(
        ctypes.byref(handle), _READ_CONTROL | _WRITE_DAC, ctypes.byref(attributes),
        ctypes.byref(_IoStatusBlock()), _FILE_SHARE_ALL,
        _FILE_DIRECTORY_FILE if directory else _FILE_NON_DIRECTORY_FILE,
    )
    if status != 0:
        return 0, f"NTSTATUS {status & 0xFFFFFFFF:#x}"
    return handle.value, ""


def _open_for_security(kernel32, path: str, *, directory: bool) -> tuple[int, str]:
    """A handle that can read and write the object's DACL, or why there is none."""
    create = kernel32.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    handle = create(
        os.path.normpath(path), _READ_CONTROL | _WRITE_DAC, _FILE_SHARE_ALL, None,
        _OPEN_EXISTING, _FILE_FLAG_BACKUP_SEMANTICS, None,
    )
    if handle not in (0, wintypes.HANDLE(-1).value):
        return handle, ""
    error = ctypes.get_last_error()
    if error != _ERROR_ACCESS_DENIED:
        return 0, f"错误 {error}"
    return _nt_open_for_security(path, directory=directory)


def _single_link(kernel32, handle) -> bool:
    """Recheck the actual file, including after a UAC prompt or a path change."""
    class _FileStandardInfo(ctypes.Structure):
        _fields_ = [("allocation", ctypes.c_longlong), ("length", ctypes.c_longlong),
                    ("links", wintypes.DWORD), ("pending", ctypes.c_ubyte), ("directory", ctypes.c_ubyte)]

    get_info = kernel32.GetFileInformationByHandleEx
    get_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    get_info.restype = wintypes.BOOL
    info = _FileStandardInfo()
    return bool(get_info(handle, 1, ctypes.byref(info), ctypes.sizeof(info))
                and info.links == 1 and not info.directory and not info.pending)


def apply_grant(path: str, sid: str, real_home: str | None, *, directory: bool) -> tuple[int, str]:
    """Grant ``sid`` modify rights on the object ``path`` resolves to, or explain why not.

    ``real_home`` is the resolved MISAKA home the object must stay inside; pass ``None`` only
    when the caller already proved in this process which object ``path`` names.
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    close = kernel32.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL

    handle, open_error = _open_for_security(kernel32, path, directory=directory)
    if not handle:
        return EXIT_CANNOT_OPEN, f"无法打开目标对象（{open_error}）。"
    try:
        # Opened without FILE_FLAG_OPEN_REPARSE_POINT, so this is the object the path really
        # leads to and the check below is about the object the grant will touch.
        final = _final_path(kernel32, handle)
        if final is None:
            return EXIT_SECURITY_UNAVAILABLE, "无法解析目标对象的真实路径。"
        if real_home and not _inside(final, real_home):
            return EXIT_OUTSIDE_HOME, f"目标对象解析到 MISAKA 主目录之外，已拒绝授权。{final}"

        if not directory and not _single_link(kernel32, handle):
            return EXIT_SECURITY_UNAVAILABLE, "无法核实目标为单链接文件，已拒绝授权。"

        get_security = advapi32.GetSecurityInfo
        get_security.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID),
            ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.LPVOID),
            ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.LPVOID),
        ]
        get_security.restype = wintypes.DWORD
        dacl, descriptor = wintypes.LPVOID(), wintypes.LPVOID()
        status = get_security(
            handle, _SE_FILE_OBJECT, _DACL_SECURITY_INFORMATION, None, None,
            ctypes.byref(dacl), None, ctypes.byref(descriptor),
        )
        if status != 0:
            return EXIT_SECURITY_UNAVAILABLE, f"无法读取目标的现有权限（错误 {status}）。"
        try:
            if not dacl.value:
                # A NULL DACL already grants everyone full access; writing one would narrow it.
                return EXIT_OK, ""
            return _write_grant(advapi32, kernel32, handle, descriptor, dacl, sid, directory)
        finally:
            if descriptor.value:
                kernel32.LocalFree(descriptor)
    finally:
        close(wintypes.HANDLE(handle))


def _write_grant(advapi32, kernel32, handle, descriptor, dacl, sid: str, directory: bool) -> tuple[int, str]:
    free = kernel32.LocalFree
    free.argtypes = [wintypes.HLOCAL]
    free.restype = wintypes.HLOCAL

    convert = advapi32.ConvertStringSidToSidW
    convert.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPVOID)]
    convert.restype = wintypes.BOOL
    sid_pointer = wintypes.LPVOID()
    if not convert(sid, ctypes.byref(sid_pointer)):
        return EXIT_SECURITY_UNAVAILABLE, f"无法解析账号 SID（错误 {ctypes.get_last_error()}）。"
    try:
        return _append_allow_ace(advapi32, handle, descriptor, dacl, sid_pointer, directory)
    finally:
        if sid_pointer.value:
            free(sid_pointer)


def _append_allow_ace(advapi32, handle, descriptor, dacl, sid_pointer, directory: bool) -> tuple[int, str]:
    get_ace = advapi32.GetAce
    get_ace.argtypes = [wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID)]
    get_ace.restype = wintypes.BOOL
    add_ace = advapi32.AddAce
    add_ace.argtypes = [wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD]
    add_ace.restype = wintypes.BOOL
    add_allow = advapi32.AddAccessAllowedAceEx
    add_allow.argtypes = [wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
    add_allow.restype = wintypes.BOOL
    initialize = advapi32.InitializeAcl
    initialize.argtypes = [wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD]
    initialize.restype = wintypes.BOOL
    sid_length = advapi32.GetLengthSid
    sid_length.argtypes = [wintypes.LPVOID]
    sid_length.restype = wintypes.DWORD
    control = advapi32.GetSecurityDescriptorControl
    control.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(wintypes.DWORD)]
    control.restype = wintypes.BOOL
    set_security = advapi32.SetSecurityInfo
    set_security.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID,
        wintypes.LPVOID, wintypes.LPVOID,
    ]
    set_security.restype = wintypes.DWORD
    equal_sid = advapi32.EqualSid
    equal_sid.argtypes = [wintypes.LPVOID, wintypes.LPVOID]
    equal_sid.restype = wintypes.BOOL

    flags = (_OBJECT_INHERIT_ACE | _CONTAINER_INHERIT_ACE) if directory else 0
    explicit: list[tuple[wintypes.LPVOID, int]] = []
    inherited: list[tuple[wintypes.LPVOID, int]] = []
    ace_count = 0
    existing_size = 0
    if dacl.value:
        header = _AclHeader.from_address(dacl.value)
        existing_size, ace_count = header.size, header.ace_count
    for index in range(ace_count):
        entry = wintypes.LPVOID()
        if not get_ace(dacl, index, ctypes.byref(entry)) or entry.value is None:
            return EXIT_GRANT_FAILED, f"无法读取现有权限条目 {index}。"
        ace = _AceHeader.from_address(entry.value)
        if ace.flags & _INHERITED_ACE:
            inherited.append((entry, ace.size))
            continue
        explicit.append((entry, ace.size))
        if (
            ace.type == _ACCESS_ALLOWED_ACE_TYPE
            and (ace.mask & _MODIFY_MASK) == _MODIFY_MASK
            and (ace.flags & flags) == flags
            and equal_sid(ctypes.c_void_p(entry.value + ctypes.sizeof(_AceHeader)), sid_pointer)
        ):
            # A repeated repair must not pile up another entry for the same account.
            return EXIT_OK, ""

    allow_size = ctypes.sizeof(_AceHeader) + sid_length(sid_pointer)
    allow_size = (allow_size + 3) & ~3
    buffer = ctypes.create_string_buffer(existing_size + allow_size + 8)
    if not initialize(buffer, ctypes.sizeof(buffer), _ACL_REVISION):
        return EXIT_GRANT_FAILED, f"无法创建新的权限表（错误 {ctypes.get_last_error()}）。"

    # Explicit entries keep their order, so an explicit deny for this account stays in front of the
    # new allow and keeps denying, which is what icacls /grant does as well. Inherited entries are
    # written last: an inherited deny placed in front of the new allow would win and the grant
    # would silently do nothing.
    for index, (entry, ace_size) in enumerate(explicit):
        if not add_ace(buffer, _ACL_REVISION, index, entry, ace_size):
            return EXIT_GRANT_FAILED, f"无法复制现有权限条目 {index}（错误 {ctypes.get_last_error()}）。"
    if not add_allow(buffer, _ACL_REVISION, flags, _MODIFY_MASK, sid_pointer):
        return EXIT_GRANT_FAILED, f"无法追加授权条目（错误 {ctypes.get_last_error()}）。"
    for offset, (entry, ace_size) in enumerate(inherited):
        if not add_ace(buffer, _ACL_REVISION, len(explicit) + 1 + offset, entry, ace_size):
            return EXIT_GRANT_FAILED, f"无法复制继承的权限条目 {offset}（错误 {ctypes.get_last_error()}）。"

    information = _DACL_SECURITY_INFORMATION
    control_value, revision = wintypes.WORD(), wintypes.DWORD()
    if control(descriptor, ctypes.byref(control_value), ctypes.byref(revision)) and (
        control_value.value & _SE_DACL_PROTECTED
    ):
        information |= _PROTECTED_DACL_SECURITY_INFORMATION
    status = set_security(handle, _SE_FILE_OBJECT, information, None, None, buffer, None)
    if status != 0:
        return EXIT_GRANT_FAILED, f"写入权限失败（错误 {status}）。"
    return EXIT_OK, ""


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 4 or arguments[3] not in {"dir", "file"}:
        print("usage: windows_acl_apply <path> <sid> <real home> <dir|file>", file=sys.stderr)
        return EXIT_USAGE
    path, sid, real_home, kind = arguments
    code, message = apply_grant(path, sid, real_home, directory=kind == "dir")
    if message:
        print(message, file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
