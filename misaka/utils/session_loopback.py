"""Session control only, on hosts that reject creation of AF_UNIX sockets.

The session's private control directory holds a fresh random key. Neither peer
sends the key over TCP. Both must prove possession before exchanging commands.
"""
from __future__ import annotations

import asyncio
import hmac
import os
import secrets
import socket
import stat
from pathlib import Path


def _check(path):
    path = Path(path)
    if path.name != "control.sock" or not path.parent.name.startswith("misaka-session-"):
        raise PermissionError("Only session controls support loopback fallback")
    current_uid = getattr(os, "geteuid", None)
    if current_uid is None:
        raise PermissionError("POSIX ownership is required")
    uid = current_uid()
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != uid or parent.st_mode & 0o077:
        raise PermissionError("Expected a private session directory")
    return uid


def connect(path, timeout):
    uid = _check(path)
    marker = Path(path).lstat()
    if not stat.S_ISREG(marker.st_mode) or marker.st_uid != uid or marker.st_mode & 0o077:
        raise PermissionError("Expected a private session marker")
    ticket = Path(path).read_bytes()
    if len(ticket) != 34:
        raise PermissionError("Invalid session marker")
    port, key = int.from_bytes(ticket[:2], "big"), ticket[2:]
    with_timeout = timeout if timeout is not None else 5
    sock = socket.create_connection(("127.0.0.1", port), timeout=with_timeout)
    try:
        nonce = secrets.token_bytes(32)
        sock.sendall(nonce)
        with sock.makefile("rb", buffering=0) as stream:
            answer = bytearray()
            while len(answer) < 64:
                part = stream.read(64 - len(answer))
                if not part:
                    raise ConnectionError("Session disconnected")
                answer.extend(part)
        challenge = nonce + answer[:32]
        if not hmac.compare_digest(answer[32:], hmac.digest(key, b"server" + challenge, "sha256")):
            raise PermissionError("Session owner changed")
        sock.sendall(hmac.digest(key, b"client" + challenge, "sha256"))
        sock.settimeout(timeout)
        return sock
    except BaseException:
        sock.close()
        raise


async def start_server(callback, path, limit):
    _check(path)
    key = secrets.token_bytes(32)

    async def serve(reader, writer):
        try:
            async with asyncio.timeout(3):
                nonce = secrets.token_bytes(32)
                challenge = (await reader.readexactly(32)) + nonce
                writer.write(nonce + hmac.digest(key, b"server" + challenge, "sha256"))
                await writer.drain()
                proof = await reader.readexactly(32)
                if not hmac.compare_digest(proof, hmac.digest(key, b"client" + challenge, "sha256")):
                    return
            await callback(reader, writer)
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0, limit=limit)
    try:
        port = server.sockets[0].getsockname()[1]
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as marker:
            marker.write(port.to_bytes(2, "big") + key)
        return server
    except BaseException:
        server.close()
        raise
