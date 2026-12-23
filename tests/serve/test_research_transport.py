import asyncio
import os
import socket
import tempfile
from pathlib import Path

import pytest

from misaka.utils import local_socket


@pytest.mark.skipif(os.name != "posix", reason="POSIX session fallback")
async def test_private_session_loopback_fallback_authenticates_both_ends(monkeypatch):
    original = socket.socket

    class RestrictedSocket(original):
        def __init__(self, family=-1, *args, **kwargs):
            if family == socket.AF_UNIX:
                raise PermissionError("Restricted environment")
            super().__init__(family, *args, **kwargs)

    monkeypatch.setattr(socket, "socket", RestrictedSocket)
    served = []

    async def handler(reader, writer):
        served.append(await reader.readline())
        writer.write(b"ok\n")
        writer.close()

    with tempfile.TemporaryDirectory(prefix="misaka-session-") as directory:
        path = Path(directory) / "control.sock"
        server = await local_socket.start_server(handler, str(path), limit=1024)
        async with server:
            assert path.stat().st_mode & 0o777 == 0o600
            port = server.sockets[0].getsockname()[1]
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"no ticket" * 12)
            await writer.drain()
            await reader.read()
            writer.close()
            assert not served
            reader, writer = await local_socket.open_connection(str(path), limit=1024)
            writer.write(b"request\n")
            assert await reader.readline() == b"ok\n"
            writer.close()
            assert served == [b"request\n"]
            path.write_bytes(path.read_bytes()[:2] + b"0" * 32)
            with pytest.raises(PermissionError, match="owner changed"):
                await local_socket.open_connection(str(path), limit=1024)
            assert served == [b"request\n"]
            path.chmod(0o644)
            with pytest.raises(PermissionError):
                await local_socket.open_connection(str(path), limit=1024)
        with pytest.raises(PermissionError):
            await local_socket.start_server(handler, str(Path(directory) / "panel.sock"), limit=1024)
