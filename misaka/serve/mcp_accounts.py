"""Browser authorization for a particular Notion workspace connection.

Keep OAuth in the service. The renderer receives a short-lived sign-in URL and
an opaque local ticket. Only the confirmed workspace connection gets a vault slot.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import sqlite3
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

from starlette.exceptions import HTTPException

from misaka.config import home
from misaka.core import system_vault
from misaka.mcp.oauth.callback import OAuthCallbackServer
from misaka.mcp.oauth.flow import authorizeMcp
from misaka.mcp.oauth.provider import McpOAuthProvider, MemoryOAuthStateStore

from . import desk_connectors, preferences

_logger = logging.getLogger(__name__)
_background_tasks: set[asyncio.Task[None]] = set()


def _discard_background_task(task: asyncio.Task[None]) -> None:
    _background_tasks.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        _logger.debug("MCP OAuth listener cleanup failed: %s", exc, exc_info=exc)


@contextmanager
def _vault():
    folder = home.path("credentials")
    home.private_dir(folder)
    path = folder / "desktop-mcp.sqlite"
    if (
        path.is_symlink()
        or path.resolve() != path.absolute()
        or (path.exists() and path.stat().st_nlink != 1)
    ):
        raise HTTPException(409, "系统凭据目录不可用。")
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS mcp(scope TEXT PRIMARY KEY, ref TEXT NOT NULL)"
            )
            yield db
    finally:
        db.close()


def _slot(app, wid, grant):
    return hashlib.sha256(f"mcp\0{app.state.root}\0{wid}\0{grant}".encode()).hexdigest()


def _ref(slot):
    with _vault() as db:
        row = db.execute("SELECT ref FROM mcp WHERE scope=?", (slot,)).fetchone()
    return row[0] if row else None


def connected(app, wid, grant):
    return bool(_ref(_slot(app, wid, grant)))


def save_generic(app, wid, grant, record):
    """Store a non-OAuth MCP credential in the same protected local vault."""

    save(app, wid, grant, record)


def save_stdio_env(app, wid, grant, secret_env: dict[str, str]):
    """Store secret environment variables for a local stdio MCP server in desktop-mcp.sqlite."""

    if not secret_env:
        return
    save(
        app,
        wid,
        grant,
        {
            "serverUrl": f"stdio://{grant}",
            "tokens": {"env": dict(secret_env)},
        },
    )


def read_stdio_env(app, wid, grant) -> dict[str, str]:
    """Read stored secret environment variables for a local stdio MCP server."""

    slot = _slot(app, wid, grant)
    ref = _ref(slot)
    if not ref:
        return {}
    try:
        state = json.loads(system_vault.reveal(slot, ref))
    except (system_vault.StoreUnavailable, ValueError):
        raise HTTPException(409, "系统凭据存储不可用，请重新连接。") from None
    if state.get("serverUrl") != f"stdio://{grant}":
        return {}
    env = state.get("tokens", {}).get("env")
    return {str(k): str(v) for k, v in env.items()} if isinstance(env, dict) else {}


def generic_token(app, wid, grant, server_url):
    """Read a generic MCP token without refreshing or replaying a tool call."""

    _permitted(wid)
    slot = _slot(app, wid, grant)
    ref = _ref(slot)
    if not ref:
        raise HTTPException(409, "请重新连接此 MCP 服务。")
    try:
        state = json.loads(system_vault.reveal(slot, ref))
    except (system_vault.StoreUnavailable, ValueError):
        raise HTTPException(409, "系统凭据存储不可用，请重新连接。") from None
    if state.get("serverUrl") != server_url:
        raise HTTPException(409, "服务地址已变化，请重新连接。")
    token = state.get("tokens", {}).get("access_token")
    if not isinstance(token, str) or not token:
        raise HTTPException(409, "请重新连接此 MCP 服务。")
    return token


def revoke(app, wid, grant):
    """Forget one connection credential. Active calls still reconcile remotely."""

    save(app, wid, grant, None)


def copy(app, wid, old_grant, new_grant):
    """Copy a protected connection record to a reconnected grant slot."""

    slot = _slot(app, wid, old_grant)
    ref = _ref(slot)
    if not ref:
        raise HTTPException(409, "原连接凭据不可用，请重新授权。")
    try:
        state = json.loads(system_vault.reveal(slot, ref))
    except (system_vault.StoreUnavailable, ValueError):
        raise HTTPException(409, "系统凭据存储不可用，请重新授权。") from None
    save(app, wid, new_grant, state)


def save(app, wid, grant, record):
    slot = _slot(app, wid, grant)
    old = _ref(slot)
    try:
        with _vault() as db:
            if record is not None:
                # Discovery and the PKCE verifier are not needed after sign-in.
                state = {
                    k: record[k]
                    for k in (
                        "tokens",
                        "tokensExpireAt",
                        "serverUrl",
                        "clientInformation",
                    )
                    if k in record
                }
                ref = system_vault.protect(slot, json.dumps(state))
                db.execute("INSERT OR REPLACE INTO mcp VALUES(?,?)", (slot, ref))
            else:
                db.execute("DELETE FROM mcp WHERE scope=?", (slot,))
        if old:
            system_vault.forget(slot, old)
    except system_vault.StoreUnavailable:
        raise HTTPException(
            409, "系统凭据存储不可用，请检查钥匙串或重新授权。"
        ) from None


def _permitted(wid):
    from .desk_bindings import offline

    if offline() or preferences.no_external(wid):
        raise HTTPException(403, "离线或仅本机模式不能连接外部 MCP 服务。")


def _provider(store, redirect, emit):
    return McpOAuthProvider(
        {
            "serverUrl": desk_connectors.NOTION,
            "redirectUrl": redirect,
            "clientMetadata": {"client_name": "Misaka Desktop"},
            "store": store,
            "onRedirect": emit,
        }
    )


def _options():
    return {"serverUrl": desk_connectors.NOTION, "scope": "default"}


async def token(app, wid, grant):
    """Refresh before invoking a tool. Never retry a tool after a 401."""
    _permitted(wid)
    locks = getattr(app.state, "mcp_refresh_locks", None)
    if locks is None:
        locks = app.state.mcp_refresh_locks = {}
    slot = _slot(app, wid, grant)
    async with locks.setdefault(slot, asyncio.Lock()):
        old = _ref(slot)
        if not old:
            raise HTTPException(409, "请重新登录 Notion。")
        try:
            state = json.loads(system_vault.reveal(slot, old))
        except (system_vault.StoreUnavailable, ValueError):
            raise HTTPException(
                409, "请检查系统凭据存储，或重新登录 Notion。"
            ) from None
        if state.get("serverUrl") != desk_connectors.NOTION:
            raise HTTPException(409, "服务地址已变化，请重新核对授权。")
        if state.get("tokensExpireAt", float("inf")) <= time.time() * 1000 + 60000:
            memory = MemoryOAuthStateStore()
            memory.save(state)
            provider = _provider(memory, "http://127.0.0.1/callback", lambda _: None)
            _permitted(wid)
            async with asyncio.timeout(20):
                if await authorizeMcp(provider, _options()) != "AUTHORIZED":
                    raise HTTPException(409, "Notion 登录已过期，请重新连接。")
            _permitted(wid)
            if _ref(slot) != old:
                raise HTTPException(409, "连接已经更改。")
            state = memory.load()
            save(app, wid, grant, state)
        return state["tokens"]["access_token"]


def _pending(app):
    if not hasattr(app.state, "notion_tickets"):
        app.state.notion_tickets = {}
    return app.state.notion_tickets


def _redirect(url):
    target = urlsplit(url)
    if (
        target.scheme != "https"
        or target.netloc not in ("mcp.notion.com", "www.notion.so", "api.notion.com")
        or target.fragment
        or target.path.rstrip("/")
        not in (
            "/authorize",
            "/oauth/authorize",
            "/install-integration",
            "/v1/oauth/authorize",
        )
    ):
        raise HTTPException(409, "Notion 登录地址不符合预期，请检查服务配置。")
    return url


async def start(request, wid, account):
    _permitted(wid)
    pending = _pending(request.app)
    client = request.state.client_id
    for ticket, old in tuple(pending.items()):
        if old["wid"] == wid and old["client"] == client:
            old["callback"].cancel()
            await old["listener"].close()
            pending.pop(ticket, None)
    listener = await OAuthCallbackServer.listen({"timeoutMs": 180000})
    memory = MemoryOAuthStateStore()
    redirects = []
    provider = _provider(
        memory, listener.redirectUrl, lambda url: redirects.append(url.href)
    )
    try:
        async with asyncio.timeout(25):
            if await authorizeMcp(provider, _options()) != "REDIRECT":
                raise HTTPException(409, "无法启动 Notion 授权。")
        callback = listener.waitForCallback(await provider.state())
        url = _redirect(redirects[0])
    except BaseException:
        await listener.close()
        raise
    ticket = secrets.token_hex(24)
    pending[ticket] = {
        "listener": listener,
        "wid": wid,
        "client": client,
        "provider": provider,
        "memory": memory,
        "account": account,
        "callback": callback,
    }

    def expired():
        if pending.pop(ticket, None):
            task = asyncio.create_task(listener.close())
            _background_tasks.add(task)
            task.add_done_callback(_discard_background_task)

    asyncio.get_running_loop().call_later(185, expired)
    return {"url": url, "ticket": ticket}


async def complete(request, wid, ticket, cancel):
    pending = _pending(request.app)
    entry = pending.get(ticket)
    if not entry or entry["client"] != request.state.client_id or entry["wid"] != wid:
        raise HTTPException(409, "此登录请求已过期，请重新开始。")
    callback = entry["callback"]
    if not cancel and not callback.done():
        return None
    pending.pop(ticket)
    await entry["listener"].close()
    if cancel:
        return None
    _permitted(wid)
    try:
        result = callback.result()
        options = {**_options(), "authorizationCode": result["code"]}
        if "iss" in result:
            options["iss"] = result["iss"]
        async with asyncio.timeout(25):
            if await authorizeMcp(entry["provider"], options) != "AUTHORIZED":
                raise HTTPException(409, "Notion 未完成授权。")
    except (RuntimeError, TimeoutError):
        raise HTTPException(409, "Notion 未完成授权，请重试。") from None
    _permitted(wid)
    return entry["account"], entry["memory"].load()


async def close(app):
    pending = _pending(app)
    for entry in tuple(pending.values()):
        entry["callback"].cancel()
        await entry["listener"].close()
    pending.clear()
