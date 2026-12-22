"""Per-project GitHub login for the web client and approved MCP connections."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.config import home
from misaka.core import system_vault

from . import preferences, workspaces

BASE = "/api/v1/workspaces/{id}/github"
# A distributor may set its registered, public GitHub App client ID at build time.
GITHUB_APP_ID = ""
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")


def permitted(wid):
    if preferences.no_external(wid) or os.getenv("MISAKA_OFFLINE", "").lower() in {
        "yes",
        "1",
        "true",
        "on",
    }:
        raise HTTPException(403, "本机限定或离线状态下不会连接 GitHub。")


def _vault(app):
    store = home.path("credentials")
    home.private_dir(store)
    path = store / "desktop-github.sqlite"
    if (
        path.is_symlink()
        or path.resolve() != path.absolute()
        or (path.exists() and path.stat().st_nlink != 1)
    ):
        raise HTTPException(409, "系统凭据目录不可用。")
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE IF NOT EXISTS github(scope TEXT, login TEXT, ref TEXT, expires REAL, PRIMARY KEY(scope,login))"
    )
    return db


def _scope(app, wid):
    return hashlib.sha256((str(app.state.root) + "\0" + wid).encode()).hexdigest()


def github_accounts(app, wid):
    with closing(_vault(app)) as db:
        return [
            r[0]
            for r in db.execute(
                "SELECT login FROM github WHERE scope=? AND expires>? ORDER BY login",
                (_scope(app, wid), time.time()),
            )
        ]


def _set(app, wid, name, token, ttl=0):
    scope = _scope(app, wid)
    provision = scope + ":" + name
    with closing(_vault(app)) as db, db:
        row = db.execute(
            "SELECT ref FROM github WHERE scope=? AND login=?", (scope, name)
        ).fetchone()
        if token:
            try:
                ref = system_vault.protect(provision, token)
            except system_vault.StoreUnavailable:
                raise HTTPException(409, "系统凭据存储不可用，未保存账户。") from None
            db.execute(
                "INSERT OR REPLACE INTO github VALUES (?,?,?,?)",
                (scope, name, ref, time.time() + ttl if ttl else 1e12),
            )
        else:
            db.execute("DELETE FROM github WHERE scope=? AND login=?", (scope, name))
    if row:
        system_vault.forget(provision, row[0])


def github_token(app, wid, account):
    permitted(wid)
    scope = _scope(app, wid)
    with closing(_vault(app)) as db:
        row = db.execute(
            "SELECT ref FROM github WHERE scope=? AND login=? AND expires>?",
            (scope, account, time.time()),
        ).fetchone()
    if row:
        try:
            return system_vault.reveal(scope + ":" + account, row[0])
        except system_vault.StoreUnavailable:
            pass
    raise HTTPException(403, "GitHub 授权不可用，请重新登录。")


class Refused(HTTPException):
    """The remote API explicitly refused an operation before creating an issue."""

    def __init__(self, status):
        self.remote_status = status
        super().__init__(409, "GitHub 未接受请求，请核对授权、项目访问范围或稍后重试。")


async def exchange(method, path, *, token="", form=None, payload=None, params=None):
    base = "https://github.com" if form else "https://api.github.com"
    headers = {"Accept": "application/json", "User-Agent": "Misaka-Desktop"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        async with httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=15
        ) as client:
            result = await client.request(
                method,
                base + path,
                headers=headers,
                data=form,
                json=payload,
                params=params,
            )
            if result.status_code in (400, 401, 403, 404, 422, 429):
                raise Refused(result.status_code)
            result.raise_for_status()
            return result.json()
    except (ValueError, httpx.HTTPError):
        raise HTTPException(502, "暂未收到 GitHub 的有效回执，请先核对记录。") from None


class Login(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    action: str
    attempt: str = ""
    account: str = ""
    clientId: str = Field(default="", max_length=80)
    key: SecretStr | None = None


async def access(request):
    app, wid = request.app, request.path_params["id"]
    workspaces.workspace_path(app.state.root, wid)
    if not hasattr(app.state, "github_auth"):
        app.state.github_auth = {}
    cache = app.state.github_auth
    owner = (wid, request.state.client_id)
    if request.method == "GET":
        return JSONResponse(
            {
                "accounts": await asyncio.to_thread(github_accounts, app, wid),
                "registered": bool(GITHUB_APP_ID),
            }
        )
    data = Login.model_validate(await request.json())
    if data.action == "disconnect":
        await asyncio.to_thread(_set, app, wid, data.account, None)
        return JSONResponse({"removed": True})
    if data.action == "cancel":
        cache.pop(owner, None)
        return JSONResponse({"cancelled": True})
    permitted(wid)
    if data.action == "start":
        registration = GITHUB_APP_ID or data.clientId
        if not re.fullmatch("[A-Za-z0-9_.-]{10,80}", registration):
            raise HTTPException(409, "当前发行版未登记 GitHub 应用，可使用独立授权。")
        cfg = await exchange(
            "POST", "/login/device/code", form={"client_id": registration}
        )
        if "device_code" not in cfg:
            raise HTTPException(409, "请核对 GitHub 应用是否启用了设备授权。")
        now = time.monotonic()
        seconds = max(5, int(cfg.get("interval", 5)))
        attempt = secrets.token_hex(16)
        cache[owner] = {
            "attempt": attempt,
            "code": cfg["device_code"],
            "app": registration,
            "expiry": now + min(int(cfg.get("expires_in", 900)), 900),
            "next": now + seconds,
            "interval": seconds,
        }
        return JSONResponse(
            {"attempt": attempt, "code": cfg["user_code"], "interval": seconds}
        )
    ttl = 0
    if data.action == "poll":
        ticket = cache.get(owner)
        if (
            not ticket
            or ticket["attempt"] != data.attempt
            or time.monotonic() >= ticket["expiry"]
        ):
            raise HTTPException(409, "授权已过期或取消。")
        if time.monotonic() < ticket["next"]:
            return JSONResponse({"interval": ticket["interval"]})
        ticket["next"] = time.monotonic() + ticket["interval"]
        res = await exchange(
            "POST",
            "/login/oauth/access_token",
            form={
                "client_id": ticket["app"],
                "device_code": ticket["code"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            },
        )
        if cache.get(owner) is not ticket:
            raise HTTPException(409, "授权已取消。")
        if res.get("error") in ("authorization_pending", "slow_down"):
            if res["error"] == "slow_down":
                ticket["interval"] += 5
                ticket["next"] = time.monotonic() + ticket["interval"]
            return JSONResponse({"interval": ticket["interval"]})
        if not res.get("access_token"):
            cache.pop(owner, None)
            raise HTTPException(409, "GitHub 未完成授权，请重试。")
        token = res["access_token"]
        ttl = int(res.get("expires_in", 0))
    elif data.action == "connect" and data.key:
        token = data.key.get_secret_value().strip()
        if not re.fullmatch("[a-zA-Z0-9_-]{16,512}", token):
            raise HTTPException(400, "请核对 GitHub 访问令牌。")
    else:
        raise HTTPException(400, "未知登录操作。")
    user = await exchange("GET", "/user", token=token)
    if not LOGIN.fullmatch(user.get("login", "")):
        raise HTTPException(409, "未能确认 GitHub 账户。")
    if data.action == "poll" and cache.get(owner) is not ticket:
        raise HTTPException(409, "授权已取消。")
    permitted(wid)
    cache.pop(owner, None)
    await asyncio.to_thread(_set, app, wid, user["login"], token, ttl)
    return JSONResponse({"account": user["login"]})


routes = [Route(BASE, access, methods=["GET", "POST"])]
