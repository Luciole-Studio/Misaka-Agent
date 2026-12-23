"""OS-protected provider keys. Only protected values or opaque references go in auth.json."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import subprocess
import sys
from pathlib import Path

from misaka.config import home

PREFIX = "misaka-protected-v1:"
_LABEL = b"Misaka Desktop"


class StoreUnavailable(RuntimeError):
    pass


def revision(record: dict) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()


def _account(provider: str) -> str:
    # A temporary test profile and a user's installed profile never share a key slot.
    return hashlib.sha256((str(home.home()) + "\x00" + provider).encode()).hexdigest()


def _apple(action: str, account: str, data: bytes | None) -> bytes:
    # Pass the password to the system framework in memory, never via a command line.
    import ctypes as c

    security = c.CDLL("/System/Library/Frameworks/Security.framework/Security")
    core = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    account_bytes = account.encode()
    args = [None, len(_LABEL), _LABEL, len(account_bytes), account_bytes]
    if action == "store" and data:
        if security.SecKeychainAddGenericPassword(*args, len(data), data, None):
            raise StoreUnavailable
        return b""
    length, password, item = c.c_uint32(), c.c_void_p(), c.c_void_p()
    if security.SecKeychainFindGenericPassword(*args, c.byref(length), c.byref(password), c.byref(item)):
        raise StoreUnavailable
    try:
        if action == "clear":
            if security.SecKeychainItemDelete(item):
                raise StoreUnavailable
            return b""
        return c.string_at(password, length.value)
    finally:
        security.SecKeychainItemFreeContent(None, password)
        core.CFRelease(item)


def _native(action: str, provider: str, ref: str, data: bytes | None = None) -> bytes:
    if not re.fullmatch(r"[0-9a-f]{32}", ref):
        raise StoreUnavailable
    account = _account(provider) + "-" + ref
    if sys.platform == "darwin":
        return _apple(action, account, data)
    tool = Path("/usr/bin/secret-tool")
    if not sys.platform.startswith("linux") or not tool.is_file():
        raise StoreUnavailable
    args = [str(tool), action]
    if action == "store":
        args += ["--label=Misaka Desktop"]
    result = subprocess.run(
        [*args, "application", "misaka-desktop", "account", account], input=data or b"",
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=True,
    )
    return result.stdout.rstrip(b"\n")


def protect(provider: str, secret: str) -> str:
    try:
        if sys.platform == "win32":
            import win32crypt
            blob = win32crypt.CryptProtectData(secret.encode(), "Misaka Desktop", _account(provider).encode(),
                                              None, None, 1)
            return PREFIX + "dpapi:" + base64.b64encode(blob).decode("ascii")
        ref = secrets.token_hex(16)
        _native("store", provider, ref, secret.encode())
        return PREFIX + "vault:" + ref
    except Exception:  # noqa: BLE001 - redact native error payloads, including platform-specific exception types
        raise StoreUnavailable("系统凭据存储不可用。") from None


def reveal(provider: str, ref: str) -> str:
    try:
        kind, value = ref.removeprefix(PREFIX).split(":", 1)
        if kind == "dpapi" and sys.platform == "win32":
            import win32crypt
            raw = win32crypt.CryptUnprotectData(base64.b64decode(value, validate=True),
                                               _account(provider).encode(), None, None, 1)[1]
        elif kind == "vault":
            raw = _native("lookup", provider, value)
        else:
            raise StoreUnavailable
        if not raw:
            raise StoreUnavailable
        return raw.decode("ascii")
    except Exception:  # noqa: BLE001 - never return native credential details in a runtime error
        raise StoreUnavailable("无法读取系统保存的密钥，请解锁凭据存储或重新配置。") from None


def forget(provider: str, ref: str) -> None:
    if ref.startswith(PREFIX + "vault:"):
        try:
            _native("clear", provider, ref.removeprefix(PREFIX + "vault:"))
        except (OSError, RuntimeError, subprocess.SubprocessError):
            raise StoreUnavailable("请到系统凭据存储检查旧记录。") from None
