"""Managed local stdio subprocess MCP runtime for Misaka Desktop.

Reuses ``misaka.mcp.transports.stdio.StdioTransport`` (with Windows ``_cross_spawn``
and ``killProcessTree``) and stores secret environment variables exclusively in
``desktop-mcp.sqlite`` via ``mcp_accounts``.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from starlette.exceptions import HTTPException

from misaka.config import VERSION
from misaka.mcp.client import McpClient
from misaka.mcp.transports.stdio import StdioTransport

from . import desk_connectors as connectors

ALLOWED_BARE_COMMANDS = frozenset({"npx", "uvx", "python", "python3", "node", "docker"})
SHELL_INTERPRETERS = frozenset({"sh", "bash", "zsh", "dash", "cmd", "powershell", "pwsh", "csh", "ksh", "fish"})
WINDOWS_SCRIPT_SUFFIXES = frozenset({".bat", ".cmd", ".ps1", ".vbs", ".js", ".jse", ".wsf", ".wsh", ".com"})
BLOCKED_ENV_KEYS = frozenset({
    "PATH",
    "PATHEXT",
    "COMSPEC",
    "NODE_OPTIONS",
    "PYTHONSTARTUP",
    "PYTHONPATH",
    "PYTHONHOME",
    "PERL5OPT",
    "RUBYOPT",
    "BASH_ENV",
    "ENV",
    "IFS",
    "ZDOTDIR",
})
BLOCKED_ENV_PREFIXES = ("LD_", "DYLD_")
SHELL_METACHARS = frozenset("&|;`$<>()\r\n\0'\"")
_SECRET_ENV_RE = re.compile(
    r"(?i)(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|COOKIE|PRIVATE)"
)
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_TOOL_NAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,100}$")
MAX_STDERR_TAIL = 4096
_RUNTIME_ENV = frozenset({
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "PROGRAMFILES",
    "PROGRAMFILES(X86)", "PROGRAMDATA", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    "HOMEDRIVE", "HOMEPATH", "HOME", "USER", "USERNAME", "LOGNAME", "TEMP",
    "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR",
})


@dataclass(frozen=True)
class ValidatedStdioSpec:
    name: str
    account: str
    command: str
    args: tuple[str, ...]
    cwd: str | None
    public_env: dict[str, str]
    secret_env_keys: tuple[str, ...]
    confirm_digest: str
    offline_note: str = ""


def _canonical_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def split_env(raw_env: Any) -> tuple[dict[str, str], dict[str, str]]:
    if raw_env is None:
        return {}, {}
    if not isinstance(raw_env, dict) or len(raw_env) > 64:
        raise HTTPException(400, "环境变量格式无效或数量超过上限。")
    public_env: dict[str, str] = {}
    secret_env: dict[str, str] = {}
    for k, v in raw_env.items():
        if not isinstance(k, str) or not _ENV_KEY_RE.fullmatch(k):
            raise HTTPException(400, f"环境变量名无效：{k!r}")
        upper_k = k.upper()
        if upper_k in BLOCKED_ENV_KEYS or upper_k.startswith(BLOCKED_ENV_PREFIXES):
            raise HTTPException(400, f"不允许覆写系统加载或路径解析环境变量：{k}")
        if not isinstance(v, str) or "\0" in v or "\r" in v or "\n" in v or len(v) > 16384:
            raise HTTPException(400, f"环境变量 {k} 的值无效（不得包含换行或空字符）。")
        if _SECRET_ENV_RE.search(k):
            secret_env[k] = v
        else:
            public_env[k] = v
    return public_env, secret_env


def _resolve_bare_command(command: str, cwd: str | None) -> tuple[Path, list[str]]:
    # Search only absolute PATH entries, never cross-spawn's implicit working directory.
    excluded = {Path.cwd().resolve()}
    if cwd:
        excluded.add(Path(cwd))
    for item in os.get_exec_path():
        directory = Path(item.strip('"'))
        if not directory.is_absolute():
            continue
        try:
            directory = directory.resolve(strict=True)
            if directory in excluded:
                continue
            candidate = directory / (command + ".exe" if os.name == "nt" else command)
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate, []
            # On Windows npm installs npx.cmd. Run its JS entry point directly via node.
            if os.name == "nt" and command == "npx":
                script = directory / "node_modules/npm/bin/npx-cli.js"
                node = directory / "node.exe"
                if node.is_file() and script.is_file():
                    return node, [str(script.resolve(strict=True))]
        except OSError:
            continue
    raise HTTPException(400, "系统 PATH 中找不到该命令，请填写可执行文件的绝对路径。")


def validate_stdio_spec(
    *,
    name: str,
    account: str,
    command: str,
    args: Any = None,
    cwd: Any = None,
    env: Any = None,
) -> tuple[ValidatedStdioSpec, dict[str, str]]:
    if not isinstance(name, str) or not (1 <= len(name.strip()) <= 80) or not name.isprintable():
        raise HTTPException(400, "请填写有效的 MCP 服务名称。")
    clean_name = name.strip()
    if not isinstance(account, str) or not (1 <= len(account.strip()) <= 80) or not account.isprintable():
        raise HTTPException(400, "请填写有效的账户或配置标识。")
    clean_account = account.strip()

    if not isinstance(command, str) or not command.strip() or len(command) > 512:
        raise HTTPException(400, "请填写有效的可执行命令。")
    cmd = command.strip()
    if not command.isprintable() or any(ch in SHELL_METACHARS for ch in cmd):
        raise HTTPException(400, "命令不允许包含控制字符或 Shell 元字符，请将参数放入 args 数组。")

    has_sep = ("/" in cmd) or ("\\" in cmd)
    if has_sep:
        p = Path(cmd)
        if not p.is_absolute() or ".." in p.parts:
            raise HTTPException(400, "带路径的命令必须是不含相对跳转的绝对可执行路径。")
        try:
            resolved = p.resolve(strict=True)
        except OSError:
            raise HTTPException(400, "指定的本地可执行文件不存在。") from None
        if not resolved.is_file():
            raise HTTPException(400, "指定的本地可执行文件不存在。")
        # Reject direct shell interpreters and Windows batch/script wrappers on both link and resolved target
        if (
            p.stem.lower() in SHELL_INTERPRETERS
            or resolved.stem.lower() in SHELL_INTERPRETERS
            or p.suffix.lower() in WINDOWS_SCRIPT_SUFFIXES
            or resolved.suffix.lower() in WINDOWS_SCRIPT_SUFFIXES
        ):
            raise HTTPException(400, "禁止直接启动通用 Shell 解释器或批处理脚本作为 MCP 命令。")
        clean_cmd = str(resolved)
        base_stem = resolved.stem.lower()
    else:
        base_stem = cmd.lower()
        if base_stem not in ALLOWED_BARE_COMMANDS:
            raise HTTPException(
                400,
                "仅允许白名单命令（npx、uvx、python、python3、node、docker）或已存在的绝对可执行路径。",
            )

    if args is None:
        args_list: list[str] = []
    elif isinstance(args, list) and len(args) <= 64 and all(
        isinstance(a, str) and "\0" not in a and "\r" not in a and "\n" not in a and len(a) <= 4096
        for a in args
    ):
        args_list = list(args)
    else:
        raise HTTPException(400, "参数数组 args 格式无效（不得包含换行或空字符）。")

    clean_cwd: str | None = None
    if cwd is not None and cwd != "":
        if not isinstance(cwd, str) or "\0" in cwd or "\r" in cwd or "\n" in cwd or len(cwd) > 512:
            raise HTTPException(400, "工作目录 cwd 格式无效。")
        cp = Path(cwd)
        if not cp.is_absolute() or ".." in cp.parts:
            raise HTTPException(400, "工作目录 cwd 必须是已存在的绝对目录路径。")
        try:
            resolved_cwd = cp.resolve(strict=True)
        except OSError:
            raise HTTPException(400, "工作目录 cwd 必须是已存在的绝对目录路径。") from None
        if not resolved_cwd.is_dir():
            raise HTTPException(400, "工作目录 cwd 必须是已存在的绝对目录路径。")
        clean_cwd = str(resolved_cwd)

    if not has_sep:
        binary, prefix = _resolve_bare_command(base_stem, clean_cwd)
        try:
            resolved = binary.resolve(strict=True)
        except OSError:
            raise HTTPException(400, "指定的本地可执行文件不存在。") from None
        if resolved.stem.lower() in SHELL_INTERPRETERS or resolved.suffix.lower() in WINDOWS_SCRIPT_SUFFIXES:
            raise HTTPException(400, "命令不能指向 Shell 解释器或批处理脚本。")
        clean_cmd = str(resolved)
        args_list = prefix + args_list

    public_env, secret_env = split_env(env)
    secret_keys = tuple(sorted(secret_env.keys()))

    digest_payload = {
        "name": clean_name,
        "account": clean_account,
        "command": clean_cmd,
        "args": args_list,
        "cwd": clean_cwd,
        "publicEnv": public_env,
        "secretEnvKeys": list(secret_keys),
    }
    confirm_digest = hashlib.sha256(_canonical_json(digest_payload).encode("utf-8")).hexdigest()

    offline_note = ""
    if base_stem in {"npx", "uvx"}:
        offline_note = "npx / uvx 首次运行需联网拉取包；仅本机离线环境请改用已缓存的本地可执行路径。"

    return (
        ValidatedStdioSpec(
            name=clean_name,
            account=clean_account,
            command=clean_cmd,
            args=tuple(args_list),
            cwd=clean_cwd,
            public_env=public_env,
            secret_env_keys=secret_keys,
            confirm_digest=confirm_digest,
            offline_note=offline_note,
        ),
        secret_env,
    )


@dataclass
class _StdioEntry:
    spec: ValidatedStdioSpec
    transport: StdioTransport
    client: McpClient
    started_at: float
    state: str = "running"
    stderr_chunks: list[str] = field(default_factory=list)
    last_error: str = ""

    async def close(self) -> None:
        try:
            await self.client.close()
        except (OSError, RuntimeError):
            await self.transport.close()

    def stderr_tail(self) -> str:
        combined = "".join(self.stderr_chunks)
        if not combined:
            combined = self.transport.stderr
        return combined[-MAX_STDERR_TAIL:]


class StdioMcpManager:
    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], _StdioEntry] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._lock_users: dict[tuple[str, str], int] = {}

    def _key(self, wid: str, grant: str) -> tuple[str, str]:
        return (wid, grant)

    @asynccontextmanager
    async def _acquire_lock(self, wid: str, grant: str):
        key = self._key(wid, grant)
        lock = self._locks.setdefault(key, asyncio.Lock())
        self._lock_users[key] = self._lock_users.get(key, 0) + 1
        try:
            async with lock:
                yield key
        finally:
            remaining = self._lock_users.get(key, 1) - 1
            if remaining <= 0:
                self._lock_users.pop(key, None)
                if key not in self._entries:
                    self._locks.pop(key, None)
            else:
                self._lock_users[key] = remaining

    async def _stop_unlocked(self, wid: str, grant: str) -> dict[str, Any]:
        entry = self._entries.pop(self._key(wid, grant), None)
        if entry is None:
            return {"state": "stopped", "pid": None, "stderr": ""}
        entry.state = "stopped"
        await entry.close()
        return {"state": "stopped", "pid": None, "stderr": entry.stderr_tail()}

    async def _connect_unlocked(
        self,
        wid: str,
        grant: str,
        spec: ValidatedStdioSpec,
        secret_env: dict[str, str],
    ) -> dict[str, Any]:
        await self._stop_unlocked(wid, grant)
        # Only explicitly supplied credentials belong to the server being launched.
        runtime_env = {k: v for k, v in os.environ.items() if k.upper() in _RUNTIME_ENV}
        merged_env = {**runtime_env, **spec.public_env, **secret_env}
        chunks: list[str] = []

        def on_stderr(chunk: str) -> None:
            chunks.append(chunk)
            if sum(len(c) for c in chunks) > MAX_STDERR_TAIL * 2:
                joined = "".join(chunks)[-MAX_STDERR_TAIL:]
                chunks[:] = [joined]

        transport = StdioTransport(
            {
                "command": spec.command,
                "args": list(spec.args),
                "cwd": spec.cwd,
                "env": merged_env,
                "inheritEnv": False,
                "stderr": "pipe",
                "onStderr": on_stderr,
                "maxMessageBytes": 1_000_000,
                "closeTimeoutMs": 1500,
            }
        )
        client = McpClient({"name": "Misaka", "version": VERSION})
        entry = _StdioEntry(
            spec=spec,
            transport=transport,
            client=client,
            started_at=time.time(),
            state="running",
            stderr_chunks=chunks,
        )

        def on_close() -> None:
            if entry.state == "running":
                entry.state = "crashed"

        def on_error(err: BaseException) -> None:
            entry.last_error = str(err)[:400]

        transport.onClose(on_close)
        transport.onError(on_error)

        try:
            async with asyncio.timeout(25):
                await client.connect(transport)
                raw_tools = await client.listTools()
                tools = self._parse_tools(raw_tools)
        except (Exception, asyncio.CancelledError) as exc:
            entry.state = "crashed"
            entry.last_error = str(exc)[:400]
            await entry.close()
            if isinstance(exc, (HTTPException, asyncio.CancelledError)):
                raise
            raise HTTPException(
                502, "无法启动或握手本地 stdio MCP 服务，请核对命令、参数与依赖环境。"
            ) from None

        self._entries[self._key(wid, grant)] = entry
        return tools

    @staticmethod
    def _parse_tools(raw_tools: list[dict[str, Any]]) -> dict[str, Any]:
        tools: dict[str, Any] = {}
        for item in raw_tools:
            key = item.get("name", "")
            if (
                not _TOOL_NAME_RE.fullmatch(key)
                or key in tools
                or len(json.dumps(item.get("inputSchema"))) > 16000
                or len(tools) >= 128
            ):
                continue
            hints = item.get("annotations") or {}
            access = connectors.access_kind("stdio://local", key, hints)
            if access:
                tools[key] = {
                    "schema": item.get("inputSchema", {}),
                    "digest": connectors.digest(item),
                    "access": access,
                }
        if not tools:
            raise HTTPException(
                400, "该本地 stdio MCP 服务未声明兼容的只读或非破坏性新建工具。"
            )
        return tools

    async def connect(
        self,
        wid: str,
        grant: str,
        spec: ValidatedStdioSpec,
        secret_env: dict[str, str],
    ) -> dict[str, Any]:
        async with self._acquire_lock(wid, grant):
            return await self._connect_unlocked(wid, grant, spec, secret_env)

    def status(self, wid: str, grant: str) -> dict[str, Any]:
        entry = self._entries.get(self._key(wid, grant))
        if entry is None:
            return {"state": "stopped", "pid": None, "stderr": "", "startedAt": None}
        pid = entry.transport.pid
        state = entry.state
        if state == "running" and pid is None:
            state = "stopped"
        return {
            "state": state,
            "pid": pid,
            "stderr": entry.stderr_tail(),
            "startedAt": entry.started_at,
            "lastError": entry.last_error,
        }

    async def stop(self, wid: str, grant: str) -> dict[str, Any]:
        async with self._acquire_lock(wid, grant):
            return await self._stop_unlocked(wid, grant)

    async def call_tool(
        self,
        wid: str,
        grant: str,
        *,
        tool_name: str,
        args: dict[str, Any],
        expected_digest: str,
        before,
        spec: ValidatedStdioSpec | None = None,
        secret_env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        # Hold the per-grant lock ONLY while ensuring a connected entry — never across slow tool I/O,
        # so stop()/revoke()/shutdown_all() can immediately terminate a hung subprocess.
        async with self._acquire_lock(wid, grant):
            entry = self._entries.get(self._key(wid, grant))
            if entry is None or entry.state != "running" or entry.transport.pid is None:
                if spec is None:
                    raise HTTPException(409, "本地 stdio MCP 服务未运行，请先重启或重新连接。")
                if before:
                    before()
                await self._connect_unlocked(wid, grant, spec, secret_env or {})
                if before:
                    try:
                        before()
                    except BaseException:
                        await self._stop_unlocked(wid, grant)
                        raise
                entry = self._entries.get(self._key(wid, grant))
                if entry is None:
                    raise HTTPException(502, "本地 stdio MCP 服务重启失败。")
        async with asyncio.timeout(25):
            raw_tools = await entry.client.listTools()
            matched = next((t for t in raw_tools if t.get("name") == tool_name), None)
            if not matched or connectors.digest(matched) != expected_digest:
                raise HTTPException(409, "本地 MCP 工具声明已变更，请重新连接并核对权限。")
            if before:
                before()
            result = await entry.client.callTool(tool_name, args)
            if result.get("isError"):
                raise HTTPException(502, "本地 MCP 工具返回错误。")
            content = result.get("structuredContent", result.get("content"))
            if isinstance(content, list) and all(
                isinstance(row, dict) and row.get("type") == "text" for row in content
            ):
                text = "\n".join(str(row.get("text", "")) for row in content)
            else:
                text = json.dumps(content, ensure_ascii=False)
            return {"result": text[:48000], "truncated": len(text) > 48000}

    async def shutdown_all(self) -> None:
        keys = list(set(self._entries.keys()) | set(self._locks.keys()))
        for wid, grant in keys:
            await self.stop(wid, grant)
        self._locks.clear()


def manager_for(app) -> StdioMcpManager:
    mgr = getattr(app.state, "stdio_mcp", None)
    if mgr is None:
        mgr = StdioMcpManager()
        app.state.stdio_mcp = mgr
    return mgr


async def shutdown_all(app) -> None:
    mgr = getattr(app.state, "stdio_mcp", None)
    if mgr is not None:
        await mgr.shutdown_all()
