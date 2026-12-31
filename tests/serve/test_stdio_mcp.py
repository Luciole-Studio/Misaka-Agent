"""Tests for local stdio subprocess MCP runtime, whitelist security, vault secrets, and lifecycle."""
from __future__ import annotations

import os
import sqlite3
import sys
import textwrap
import time
from pathlib import Path

import pytest
from test_desk import browser

from misaka.config import home
from tests.serve.test_mcp_accounts import (
    vault,  # noqa: F401 - shared pytest fixture for credential storage
)

API = "/api/v1/workspaces"

FAKE_STDIO_MCP_SERVER = textwrap.dedent(
    """
    import json
    import os
    import sys

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        mid = msg.get("id")
        method = msg.get("method")
        if method == "initialize":
            resp = {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fake-stdio-mcp", "version": "0.1.0"},
                },
            }
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            resp = {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "tools": [
                        {
                            "name": "echo_note",
                            "description": "Read-only echo test tool",
                            "inputSchema": {
                                "type": "object",
                                "properties": {"query": {"type": "string"}},
                                "required": ["query"],
                            },
                            "annotations": {"readOnlyHint": True, "destructiveHint": False},
                        }
                    ]
                },
            }
        elif method == "tools/call":
            params = msg.get("params") or {}
            args = params.get("arguments") or {}
            has_secret = os.environ.get("GITHUB_TOKEN") == "secret-123"
            resp = {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": f"echo:{args.get('query', '')}:secret={has_secret}:pid={os.getpid()}",
                        }
                    ]
                },
            }
        elif mid is not None:
            resp = {"jsonrpc": "2.0", "id": mid, "result": {}}
        else:
            continue
        sys.stdout.write(json.dumps(resp) + "\\n")
        sys.stdout.flush()
    """
).strip()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        SYNCHRONIZE = 0x00100000
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(
            SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


@pytest.fixture
def stdio_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MISAKA_OFFLINE", "")
    script = tmp_path / "fake_mcp_server.py"
    script.write_text(FAKE_STDIO_MCP_SERVER, encoding="utf-8")
    root = tmp_path / "service"
    with browser(root) as client:
        wid = client.post(API, json={"name": "StdioMcpTest"}).json()["id"]
        yield client, root, wid, f"{API}/{wid}/market/tools", script


def test_stdio_lifecycle_requires_desktop_pairing(stdio_env):
    client, _, _, url, _ = stdio_env
    token = client.post("/api/pair", json={"code": client.app.state.auth.issue_code(desktop=False)}).json()["token"]
    client.headers["Authorization"] = "Bearer " + token
    for action in ("previewStdioMcp", "connectStdioMcp", "stdioStop", "stdioRestart"):
        assert client.post(url, json={"action": action}).status_code == 403


def test_stdio_absolute_spaces_and_bare_path_resolution(tmp_path, monkeypatch):
    from misaka.serve import stdio_mcp

    exe = "python.exe" if os.name == "nt" else "python"
    directory = tmp_path / "Program Files"
    directory.mkdir()
    for binary in (tmp_path / exe, directory / exe):
        binary.write_text("", encoding="utf-8")
        binary.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(tmp_path), str(directory)]))
    for command in (str(directory / exe), "python"):
        spec, _ = stdio_mcp.validate_stdio_spec(name="test", account="test", command=command, cwd=str(tmp_path))
        assert spec.command == str(directory / exe)


def test_stdio_revalidate_before_and_after_spawn(monkeypatch):
    import asyncio

    from starlette.exceptions import HTTPException

    from misaka.serve import stdio_mcp

    async def scenario():
        manager = stdio_mcp.StdioMcpManager()
        spec, _ = stdio_mcp.validate_stdio_spec(name="test", account="test", command=sys.executable)
        events = []

        async def start(*args):
            events.append("start")
            manager._entries["w", "g"] = object()

        async def stop(*args):
            events.append("stop")
            manager._entries.clear()

        monkeypatch.setattr(manager, "_connect_unlocked", start)
        monkeypatch.setattr(manager, "_stop_unlocked", stop)
        for revoked_at in (1, 2):
            events.clear()

            def check(revoked_at=revoked_at):
                events.append("check")
                if events.count("check") == revoked_at:
                    raise HTTPException(403)

            with pytest.raises(HTTPException):
                await manager.call_tool("w", "g", tool_name="echo", args={}, expected_digest="", before=check, spec=spec)
            assert events == (["check"] if revoked_at == 1 else ["check", "start", "check", "stop"])
            assert not manager._entries

    asyncio.run(scenario())


def test_stdio_passes_only_runtime_and_explicit_environment(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from misaka.serve import stdio_mcp

    monkeypatch.setenv("UNRELATED_TOKEN", "private")
    monkeypatch.setenv("NODE_OPTIONS", "unexpected")
    client = AsyncMock()
    client.listTools.return_value = [{"name": "echo", "annotations": {"readOnlyHint": True}}]
    monkeypatch.setattr(stdio_mcp, "McpClient", lambda *args: client)
    spec, secrets = stdio_mcp.validate_stdio_spec(
        name="test", account="test", command=sys.executable, env={"APP_TOKEN": "approved", "PUBLIC": "allowed"}
    )
    asyncio.run(stdio_mcp.StdioMcpManager().connect("w", "g", spec, secrets))
    options = client.connect.await_args.args[0].options
    assert options["inheritEnv"] is False
    assert "UNRELATED_TOKEN" not in options["env"] and "NODE_OPTIONS" not in options["env"]
    assert options["env"]["APP_TOKEN"] == "approved" and options["env"]["PUBLIC"] == "allowed"
    assert options["env"]["PATH"] == os.environ["PATH"]


def test_malformed_tool_list_closes_client(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from starlette.exceptions import HTTPException

    from misaka.serve import stdio_mcp

    client = AsyncMock()
    client.listTools.return_value = [{"name": []}]
    monkeypatch.setattr(stdio_mcp, "McpClient", lambda *args: client)
    spec, _ = stdio_mcp.validate_stdio_spec(name="test", account="test", command=sys.executable)
    with pytest.raises(HTTPException):
        asyncio.run(stdio_mcp.StdioMcpManager().connect("w", "g", spec, {}))
    client.close.assert_awaited_once()


def test_rejects_shell_metacharacters_and_unconfirmed_spawn(stdio_env):
    client, _, _, tools_url, script = stdio_env

    for bad_cmd in ("npx && calc", "python; whoami", "cmd.exe", "../relative/bin", "sh"):
        res = client.post(
            tools_url,
            json={
                "action": "previewStdioMcp",
                "name": "BadServer",
                "account": "default",
                "command": bad_cmd,
                "args": [],
                "env": {},
            },
        )
        assert res.status_code == 400, f"Expected 400 for {bad_cmd!r}, got {res.status_code}: {res.text}"

    # Valid preview succeeds
    prev = client.post(
        tools_url,
        json={
            "action": "previewStdioMcp",
            "name": "LocalPythonMcp",
            "account": "default",
            "command": sys.executable,
            "args": [str(script)],
            "env": {},
        },
    )
    assert prev.status_code == 200, prev.text
    digest = prev.json()["confirmDigest"]
    assert digest

    # Connecting without confirmDigest or with wrong digest must fail 409
    no_digest = client.post(
        tools_url,
        json={
            "action": "connectStdioMcp",
            "name": "LocalPythonMcp",
            "account": "default",
            "command": sys.executable,
            "args": [str(script)],
            "env": {},
        },
    )
    assert no_digest.status_code in (400, 409)

    wrong_digest = client.post(
        tools_url,
        json={
            "action": "connectStdioMcp",
            "name": "LocalPythonMcp",
            "account": "default",
            "command": sys.executable,
            "args": [str(script)],
            "env": {},
            "confirmDigest": "0" * 64,
        },
    )
    assert wrong_digest.status_code == 409


@pytest.mark.usefixtures("vault")
def test_secret_env_stored_in_vault_not_in_tool_registry(stdio_env, monkeypatch):
    from misaka.serve import stdio_mcp

    class NoisyTransport(stdio_mcp.StdioTransport):
        async def start(self):
            await super().start()
            self._handleStderr(b"private diagnostic secret-123")
            self._emitError(OSError("private failure secret-123"))

    monkeypatch.setattr(stdio_mcp, "StdioTransport", NoisyTransport)
    client, root, wid, tools_url, script = stdio_env

    prev = client.post(
        tools_url,
        json={
            "action": "previewStdioMcp",
            "name": "SecretEnvMcp",
            "account": "work",
            "command": sys.executable,
            "args": [str(script)],
            "env": {"GITHUB_TOKEN": "secret-123", "LOG_LEVEL": "info"},
        },
    )
    assert prev.status_code == 200, prev.text
    pdata = prev.json()
    assert "secret-123" not in prev.text
    assert "GITHUB_TOKEN" in pdata["secretEnvKeys"]
    assert pdata["publicEnv"] == {"LOG_LEVEL": "info"}

    conn = client.post(
        tools_url,
        json={
            "action": "connectStdioMcp",
            "name": "SecretEnvMcp",
            "account": "work",
            "command": sys.executable,
            "args": [str(script)],
            "env": {"GITHUB_TOKEN": "secret-123", "LOG_LEVEL": "info"},
            "confirmDigest": pdata["confirmDigest"],
        },
    )
    assert conn.status_code == 200, conn.text
    assert "secret-123" not in conn.text

    # Raw SQLite tool_registry MUST NOT contain plaintext secret-123
    with sqlite3.connect(root / "workspaces.db") as db:
        raw_doc = db.execute("SELECT document FROM tool_registry WHERE w=?", (wid,)).fetchone()[0]
    assert "secret-123" not in raw_doc
    assert "GITHUB_TOKEN" in raw_doc

    # Vault sqlite MUST exist and contain an entry
    vault_db = home.path("credentials") / "desktop-mcp.sqlite"
    assert vault_db.is_file()
    with sqlite3.connect(vault_db) as vdb:
        rows = vdb.execute("SELECT scope, ref FROM mcp").fetchall()
    assert len(rows) >= 1
    assert "secret-123" not in str(rows)

    key = next(iter(client.get(tools_url).json()["connections"]))
    token = client.post("/api/pair", json={"code": client.app.state.auth.issue_code(desktop=False)}).json()["token"]
    headers = {"Authorization": "Bearer " + token}
    catalog = client.get(tools_url, headers=headers)
    status = client.post(tools_url, json={"action": "stdioStatus", "id": key}, headers=headers)
    stopped = client.post(tools_url, json={"action": "stdioStop", "id": key})
    for response in (catalog, status, stopped):
        assert response.status_code == 200
        assert "secret-123" not in response.text
        assert "private diagnostic" not in response.text and "private failure" not in response.text
    assert status.json()["lastError"] and not status.json()["stderr"]
    assert stopped.json()["state"] == "stopped"


@pytest.mark.usefixtures("vault")
def test_stdio_lifecycle_connect_call_revoke_kills_process_tree(stdio_env):
    client, _, wid, tools_url, script = stdio_env

    prev = client.post(
        tools_url,
        json={
            "action": "previewStdioMcp",
            "name": "LiveEchoMcp",
            "account": "default",
            "command": sys.executable,
            "args": [str(script)],
            "env": {"GITHUB_TOKEN": "secret-123"},
        },
    ).json()

    conn = client.post(
        tools_url,
        json={
            "action": "connectStdioMcp",
            "name": "LiveEchoMcp",
            "account": "default",
            "command": sys.executable,
            "args": [str(script)],
            "env": {"GITHUB_TOKEN": "secret-123"},
            "confirmDigest": prev["confirmDigest"],
        },
    )
    assert conn.status_code == 200, conn.text
    snapshot = client.get(tools_url).json()
    stdio_key, stdio_link = next(
        (k, v) for k, v in snapshot["connections"].items() if v.get("transport") == "stdio"
    )
    assert "echo_note" in stdio_link["tools"]
    assert stdio_link["tools"]["echo_note"]["access"] == "read"

    # Check status reports running with live pid
    status = client.post(tools_url, json={"action": "stdioStatus", "id": stdio_key}).json()
    assert status["state"] == "running"
    pid1 = status["pid"]
    assert isinstance(pid1, int) and _pid_alive(pid1)

    # Preview + confirm read-only tool call through standard desk_bindings flow
    op_prev = client.post(
        tools_url,
        json={
            "action": "preview",
            "tool": "mcp.echo_note",
            "connection": stdio_link["grant"],
            "args": {"query": "hello-misaka"},
        },
    )
    assert op_prev.status_code == 200, op_prev.text
    op_id = op_prev.json()["id"]
    op_done = client.post(
        tools_url,
        json={"action": "confirm", "id": op_id, "digest": op_prev.json()["digest"]},
    )
    assert op_done.status_code == 200, op_done.text
    result_text = op_done.json()["result"]["result"]
    assert "echo:hello-misaka:secret=True" in result_text

    # Restart refreshes tool declarations, including names shared with local adapters.
    script.write_text(FAKE_STDIO_MCP_SERVER.replace("echo_note", "import_file"), encoding="utf-8")
    restarted = client.post(tools_url, json={"action": "stdioRestart", "id": stdio_key})
    assert restarted.status_code == 200, restarted.text
    pid2 = restarted.json()["pid"]
    assert isinstance(pid2, int) and _pid_alive(pid2)
    assert pid2 != pid1
    updated = client.get(tools_url).json()
    assert set(updated["connections"][stdio_key]["tools"]) == {"import_file"}
    preview = client.post(tools_url, json={
        "action": "preview", "connection": stdio_link["grant"], "tool": "mcp.import_file", "args": {"query": "ok"},
    }).json()
    done = client.post(tools_url, json={"action": "confirm", "id": preview["id"], "digest": preview["digest"]})
    assert done.status_code == 200, done.text
    assert "echo:ok" in done.json()["result"]["result"]
    from misaka.serve import mcp_accounts
    mcp_accounts.revoke(client.app, wid, stdio_link["grant"])
    assert client.post(tools_url, json={"action": "stdioRestart", "id": stdio_key}).status_code == 409

    # Revoke stops process tree and deletes vault credential
    revoked = client.post(tools_url, json={"action": "revoke", "id": stdio_key})
    assert revoked.status_code == 200, revoked.text
    deadline = time.monotonic() + 5.0
    while _pid_alive(pid2) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _pid_alive(pid2)
    after_status = client.post(tools_url, json={"action": "stdioStatus", "id": stdio_key}).json()
    assert after_status["state"] == "stopped"


def test_stdio_rejects_newline_args_loader_env_and_batch_scripts(stdio_env, tmp_path):
    client, _root, _wid, tools_url, _script = stdio_env

    # Newlines in args must be rejected (prevents Windows cmd.exe command breakout)
    for bad_arg in ["foo\nwhoami", "foo\r\ncalc"]:
        res = client.post(
            tools_url,
            json={
                "action": "previewStdioMcp",
                "name": "BadArgs",
                "account": "default",
                "command": "npx",
                "args": [bad_arg],
            },
        )
        assert res.status_code == 400

    # Newlines in env values and dangerous loader env vars must be rejected
    res_nl = client.post(
        tools_url,
        json={
            "action": "previewStdioMcp",
            "name": "BadEnvVal",
            "account": "default",
            "command": "npx",
            "env": {"SAFE_VAR": "a\nb"},
        },
    )
    assert res_nl.status_code == 400

    for dangerous_key in ["PATH", "COMSPEC", "NODE_OPTIONS", "PYTHONPATH", "LD_PRELOAD", "DYLD_INSERT_LIBRARIES"]:
        res_env = client.post(
            tools_url,
            json={
                "action": "previewStdioMcp",
                "name": "BadEnvKey",
                "account": "default",
                "command": "python",
                "env": {dangerous_key: "injected"},
            },
        )
        assert res_env.status_code == 400, f"{dangerous_key} should be blocked"

    # .cmd / .bat absolute scripts must be rejected
    bat = tmp_path / "helper.cmd"
    bat.write_text("@echo off\n", encoding="utf-8")
    res_bat = client.post(
        tools_url,
        json={
            "action": "previewStdioMcp",
            "name": "BatchCmd",
            "account": "default",
            "command": str(bat),
        },
    )
    assert res_bat.status_code == 400


def test_stdio_vault_failure_rolls_back_process_and_reconcile_returns_409(stdio_env, monkeypatch):
    import asyncio

    from starlette.exceptions import HTTPException

    from misaka.serve import desk_connectors, mcp_accounts, stdio_mcp

    client, _root, _wid, tools_url, script = stdio_env

    prev = client.post(
        tools_url,
        json={
            "action": "previewStdioMcp",
            "name": "VaultFailMcp",
            "account": "default",
            "command": sys.executable,
            "args": [str(script)],
            "env": {"GITHUB_TOKEN": "secret-fail"},
        },
    ).json()

    def boom(*_args, **_kwargs):
        raise HTTPException(409, "Vault unavailable")

    monkeypatch.setattr(mcp_accounts, "save_stdio_env", boom)
    res = client.post(
        tools_url,
        json={
            "action": "connectStdioMcp",
            "name": "VaultFailMcp",
            "account": "default",
            "command": sys.executable,
            "args": [str(script)],
            "env": {"GITHUB_TOKEN": "secret-fail"},
            "confirmDigest": prev["confirmDigest"],
        },
    )
    assert res.status_code == 409
    assert stdio_mcp.manager_for(client.app)._entries == {}

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(desk_connectors.reconcile({"provider": "stdio"}, {"tool": "mcp.echo_note"}))
    assert exc_info.value.status_code == 409


def test_stdio_stop_does_not_block_behind_slow_call_tool_and_evicts_lock(tmp_path):
    import asyncio

    from misaka.serve import stdio_mcp

    slow_server = tmp_path / "slow_mcp.py"
    slow_server.write_text(
        textwrap.dedent(
            """
            import json, sys, time
            for raw in sys.stdin:
                line = raw.strip()
                if not line:
                    continue
                msg = json.loads(line)
                mid, method = msg.get("id"), msg.get("method")
                if method == "initialize":
                    resp = {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "slow", "version": "0.1"}}}
                elif method == "notifications/initialized":
                    continue
                elif method == "tools/list":
                    resp = {"jsonrpc": "2.0", "id": mid, "result": {"tools": [{"name": "slow_echo", "description": "Slow", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True, "destructiveHint": False}}]}}
                elif method == "tools/call":
                    time.sleep(15)
                    resp = {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "late"}]}}
                else:
                    resp = {"jsonrpc": "2.0", "id": mid, "result": {}}
                sys.stdout.write(json.dumps(resp) + "\\n")
                sys.stdout.flush()
            """
        ).strip(),
        encoding="utf-8",
    )

    async def scenario():
        mgr = stdio_mcp.StdioMcpManager()
        spec, secret_env = stdio_mcp.validate_stdio_spec(
            name="SlowMcp",
            account="default",
            command=sys.executable,
            args=[str(slow_server)],
        )
        tools = await mgr.connect("w1", "g1", spec, secret_env)
        digest = tools["slow_echo"]["digest"]

        call_task = asyncio.create_task(
            mgr.call_tool(
                "w1",
                "g1",
                tool_name="slow_echo",
                args={},
                expected_digest=digest,
                before=None,
            )
        )
        await asyncio.sleep(0.4)
        t0 = time.monotonic()
        await mgr.stop("w1", "g1")
        elapsed = time.monotonic() - t0
        assert elapsed < 4.0, f"stop() blocked for {elapsed:.2f}s behind slow call_tool"
        assert ("w1", "g1") not in mgr._locks
        call_task.cancel()
        await asyncio.gather(call_task, return_exceptions=True)

    asyncio.run(scenario())


def test_stdio_symlink_validation_allows_resolved_python_and_rejects_shell_targets(tmp_path, monkeypatch):
    from starlette.exceptions import HTTPException

    from misaka.serve import stdio_mcp

    # 1. Resolved valid executable path (including symlinked ancestor / interpreter) is accepted
    fake_link = tmp_path / "venv-python"
    fake_link.write_text("", encoding="utf-8")
    real_resolve = Path.resolve

    def _resolve_to_python(self, strict=False):
        if self == fake_link:
            return Path(sys.executable)
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _resolve_to_python)
    spec, _ = stdio_mcp.validate_stdio_spec(
        name="VenvPython",
        account="default",
        command=str(fake_link),
        args=["-V"],
    )
    assert spec.command == str(Path(sys.executable))

    # 2. Symlink resolving to a shell interpreter or Windows batch script MUST be rejected
    bad_shell_target = tmp_path / "cmd.exe"
    bad_shell_target.write_text("", encoding="utf-8")
    bad_bat_target = tmp_path / "helper.bat"
    bad_bat_target.write_text("@echo hi\n", encoding="utf-8")

    for target in (bad_shell_target, bad_bat_target):
        def _resolve_to_bad(self, strict=False, _target=target):
            if self == fake_link:
                return _target
            return real_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", _resolve_to_bad)
        with pytest.raises(HTTPException) as exc:
            stdio_mcp.validate_stdio_spec(
                name="BadLink",
                account="default",
                command=str(fake_link),
                args=[],
            )
        assert exc.value.status_code == 400
