"""Typed desktop service for the twenty ``misaka web`` operations.

Reads are local and side-effect free. Configuration changes use the same
preview/confirmation receipt shape as MCP writes. Browser and gateway operations
stay restricted: this service never attaches to an external browser or gateway
session.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.core.web import config, dispatch, registry
from misaka.core.web.scope import current_scope
from misaka.serve import service_catalog, workspaces
from misaka.serve.contracts import Identifier

ACTIONS = (
    "configure", "status", "set", "unset", "providers", "setup", "enable", "disable",
    "accounts", "login", "logout", "browser-status", "browser-providers", "browser-setup",
    "browser-install", "browser-connect", "browser-disconnect", "gateway-login",
    "gateway-logout", "gateway-status",
)
READS = {"configure", "status", "providers", "accounts"}
RESTRICTED = {
    "browser-status", "browser-providers", "browser-setup", "browser-install",
    "browser-connect", "browser-disconnect", "gateway-login", "gateway-logout",
    "gateway-status",
}
WRITES = set(ACTIONS) - READS - RESTRICTED


class WebCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    requestId: Identifier
    action: Literal[
        "configure", "status", "set", "unset", "providers", "setup", "enable", "disable",
        "accounts", "login", "logout", "browser-status", "browser-providers", "browser-setup",
        "browser-install", "browser-connect", "browser-disconnect", "gateway-login",
        "gateway-logout", "gateway-status",
    ]
    key: str = Field(default="", max_length=160)
    value: str | None = Field(default=None, max_length=16384)
    provider: str = Field(default="", max_length=100)
    capability: Literal["search", "extract", "both"] | None = None
    tier: Literal["auto", "free", "paid"] | None = None
    account: str = Field(default="", max_length=80)
    credentialRefs: dict[str, Identifier] = Field(default_factory=dict, max_length=32)
    ticket: str = Field(default="", max_length=100)


class WebExecute(WebCommand):
    digest: str = Field(default="", pattern=r"^[a-f0-9]{64}$")


class _DeviceInteraction:
    def __init__(self):
        from misaka.utils.js import AbortController

        self.signal = AbortController().signal
        self.ready = asyncio.Event()
        self.url = ""
        self.code = ""

    async def prompt(self, _prompt):
        raise RuntimeError("Login cancelled")

    def notify(self, event):
        if event.type == "device_code":
            self.url = event.verificationUri
            self.code = event.userCode
            self.ready.set()


def _schema(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS web_service_receipts("
        "client TEXT, request TEXT, digest TEXT, state TEXT, result TEXT, "
        "PRIMARY KEY(client,request))"
    )


def _digest(command: WebCommand) -> str:
    from misaka.serve.desk_connectors import digest

    return digest(command.model_dump(mode="json", exclude={"digest"}))


def _sensitive_key(key):
    return (
        config.is_credential_var(key.partition(".")[2])
        or key.startswith("vault.")
        or key in {"browser.cdp_url", "browser.controller_command", "browser.camofox_session_key"}
    )


def _public_value(command: WebCommand):
    if command.action != "set" or command.value is None:
        return command.value
    return "<redacted>" if _sensitive_key(command.key) else command.value


def _credential_reference(key, value):
    if not config.is_credential_var(key.partition(".")[2]):
        return value
    if value.startswith("vault:misaka-protected-v1:"):
        return value
    if value.startswith("env:") and value[4:].isidentifier():
        return value
    raise HTTPException(400, "桌面凭据只接受 env:变量名 或 vault:系统保护引用。")


def _load_receipt(root, client, request_id):
    with workspaces.catalog(root) as db:
        _schema(db)
        row = db.execute(
            "SELECT digest,state,result FROM web_service_receipts "
            "WHERE client=? AND request=?",
            (client, request_id),
        ).fetchone()
    return row


def _store_receipt(root, client, command, state, result, *, insert_only=False):
    digest = _digest(command)
    with workspaces.catalog(root) as db:
        _schema(db)
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT digest,state FROM web_service_receipts WHERE client=? AND request=?",
            (client, command.requestId),
        ).fetchone()
        if row:
            if row[0] != digest:
                raise HTTPException(409, "同一请求编号不能提交不同内容。")
            if insert_only or row[1] == "done":
                return json.loads(
                    db.execute(
                        "SELECT result FROM web_service_receipts WHERE client=? AND request=?",
                        (client, command.requestId),
                    ).fetchone()[0]
                )
            if row[1] not in {"preview", "running"}:
                raise HTTPException(409, "操作正在处理，请核对回执。")
        else:
            if not insert_only and command.action in WRITES:
                raise HTTPException(409, "请先预览当前操作。")
            db.execute(
                "INSERT INTO web_service_receipts VALUES(?,?,?,?,?)",
                (client, command.requestId, digest, state, json.dumps(result, ensure_ascii=False)),
            )
            return result
        db.execute(
            "UPDATE web_service_receipts SET state=?,result=? WHERE client=? AND request=?",
            (state, json.dumps(result, ensure_ascii=False), client, command.requestId),
        )
        return result


def _fail_receipt(root, client, command):
    with workspaces.catalog(root) as db:
        _schema(db)
        db.execute(
            "UPDATE web_service_receipts SET state='failed',result=? WHERE client=? AND request=?",
            (json.dumps({"error": "操作未完成，请核对本机回执。"}), client, command.requestId),
        )


def _offline():
    return os.environ.get("MISAKA_OFFLINE", "").lower() in {"1", "true", "yes", "on"}


def _provider_rows():
    registry.ensure_backends_registered()
    rows = []
    for provider in registry.list_providers(include_disabled=True):
        schema = provider.get_setup_schema()
        rows.append(
            {
                "name": provider.name,
                "displayName": provider.display_name,
                "capabilities": [
                    name for name in ("search", "extract")
                    if getattr(provider, "supports_" + name)()
                ],
                "enabled": not config.provider_disabled(provider.name),
                "ready": registry.provider_is_ready(provider),
                "owner": registry.current_scope().owners.get(provider.name, "builtin"),
                "setup": [
                    {
                        "name": row.get("name", provider.display_name),
                        "badge": row.get("badge", ""),
                        "tier": row.get("web_tier"),
                        "credentialRefs": [item["key"] for item in row.get("env_vars", [])],
                    }
                    for row in [schema, *schema.get("variants", [])]
                ],
            }
        )
    return rows


def _status():
    registry.ensure_backends_registered()
    backends = {}
    for capability, resolve in (("search", dispatch.resolve_provider), ("extract", dispatch.resolve_extractor)):
        provider, backend, error = resolve()
        backends[capability] = {
            "backend": backend or "none",
            "ready": bool(provider is not None and registry.provider_is_ready(provider)),
            "mode": "keyless-ring" if provider is not None and dispatch.serves_keyless(provider) else "provider-direct",
            "error": error,
        }
    own = config.own_section()
    return {
        "action": "status",
        "offline": _offline(),
        "backends": backends,
        "keyless": {
            "fallback": config.keyless_tier_enabled(),
            "rescue": config.keyless_rescue_enabled(),
        },
        "credentials": [
            {"name": name, "present": present, "source": source}
            for name, present, source in config.credential_status()
        ],
        "settings": config.redact_values(own),
        "calls": 0,
    }


def _accounts():
    from misaka.core.auth_storage import AuthStorage, oauth_account_key
    from misaka.core.web.backends.xai import _auth_path

    storage = AuthStorage.create(_auth_path())
    rows = []
    for info in asyncio.run(storage.list()):
        if info.providerId == "xai" or info.providerId.startswith("xai:"):
            rows.append(
                {
                    "account": info.providerId.partition(":")[2] or "(default)",
                    "type": info.type,
                    "key": oauth_account_key("xai", info.providerId.partition(":")[2] or None),
                }
            )
    return {"action": "accounts", "accounts": rows, "calls": 0}


def _configure():
    return {
        "action": "configure",
        "mode": "interactive-cli-or-typed-service",
        "editable": {
            "scalar": sorted(config._SCALAR_KEYS | config._BOOL_KEYS | config._LIST_KEYS),
            "sections": sorted(config._NESTED_KEYS),
            "providers": [row["name"] for row in _provider_rows()],
        },
        "status": _status(),
        "calls": 0,
    }


def _setup_changes(command):
    if not command.provider:
        raise HTTPException(400, "请选择 Web 提供者。")
    provider = registry.get_provider(command.provider, include_disabled=True)
    if provider is None:
        raise HTTPException(400, "未知 Web 提供者。")
    if config.provider_disabled(command.provider):
        raise HTTPException(409, "提供者已停用，请先启用。")
    rows = [provider.get_setup_schema(), *provider.get_setup_schema().get("variants", [])]
    if command.tier is not None:
        row = next((item for item in rows if item.get("web_tier") == command.tier), None)
        if row is None and command.tier != "auto":
            raise HTTPException(400, "该提供者没有所选服务层级。")
        row = rows[-1] if row is None else row
    else:
        row = rows[0]
    capabilities = [name for name in ("search", "extract") if getattr(provider, "supports_" + name)()]
    selected = capabilities if command.capability is None else (
        ["search", "extract"] if command.capability == "both" else [command.capability]
    )
    if not selected or any(name not in capabilities for name in selected):
        raise HTTPException(400, "提供者不支持所选能力。")
    changes = {f"{name}_backend": command.provider for name in selected}
    tier = command.tier if command.tier is not None else row.get("web_tier")
    if tier is not None:
        changes[f"provider_tier.{command.provider}"] = tier
    if command.credentialRefs:
        allowed = {item["key"] for row in rows for item in row.get("env_vars", [])}
        if set(command.credentialRefs) - allowed:
            raise HTTPException(400, "凭据引用不属于所选提供者。")
        for key, reference in command.credentialRefs.items():
            changes["env." + key] = _credential_reference("env." + key, reference)
    return changes


def _prospective(command):
    """Validate a proposed local write without changing either settings layer."""

    from copy import deepcopy

    from misaka.cli.web_setup import _validate
    from misaka.core.settings_manager import deepMergeSettings

    own = deepcopy(config.own_section())
    if command.action == "set":
        if not command.key or command.value is None:
            raise HTTPException(400, "set 需要配置键和值。")
        config._set_value(own, command.key, _credential_reference(command.key, command.value))
    elif command.action == "unset":
        if not command.key:
            raise HTTPException(400, "unset 需要配置键。")
        config._remove_key(own, command.key)
    elif command.action in {"enable", "disable"}:
        if not command.provider or registry.get_provider(command.provider, include_disabled=True) is None:
            raise HTTPException(400, "请选择已注册的提供者。")
        disabled = set(own.get("disabled_providers", []))
        disabled.discard(command.provider) if command.action == "enable" else disabled.add(command.provider)
        own["disabled_providers"] = sorted(disabled)
    elif command.action == "setup":
        own = deepcopy(own)
        for key, value in _setup_changes(command).items():
            config._set_value(own, key, value)
    shared = config.load_config() if config.current_scope().profile_dir else {}
    _validate(deepMergeSettings(shared, own))
    return own


def _preview(command):
    if command.action in RESTRICTED:
        raise HTTPException(403, "桌面服务不接管外部浏览器或网关会话。")
    registry.ensure_backends_registered()
    if command.action == "login" and _offline():
        raise HTTPException(403, "离线模式不能启动官方登录。")
    if command.action in WRITES:
        try:
            _prospective(command)
        except ValueError as error:
            raise HTTPException(400, config.redact_secrets(str(error))) from None
    if command.action == "status":
        return _status()
    if command.action == "providers":
        return {"action": "providers", "providers": _provider_rows(), "calls": 0}
    if command.action == "accounts":
        return _accounts()
    if command.action == "configure":
        return _configure()
    if command.action == "set":
        return {
            "action": "set", "key": command.key, "value": _public_value(command),
            "secret": _sensitive_key(command.key),
            "calls": 0,
        }
    if command.action == "unset":
        return {"action": "unset", "key": command.key, "calls": 0}
    if command.action == "setup":
        return {
            "action": "setup", "provider": command.provider,
            "capability": command.capability, "tier": command.tier,
            "credentialRefs": sorted(command.credentialRefs),
            "changes": _setup_changes(command), "calls": 0,
        }
    if command.action in {"enable", "disable"}:
        return {"action": command.action, "provider": command.provider, "calls": 0}
    if command.action == "login":
        if command.provider not in {"", "xai"}:
            raise HTTPException(400, "Web 服务只支持 xAI 官方登录。")
        return {
            "action": "login", "provider": "xai", "account": command.account or "(default)",
            "channel": "official-oauth", "calls": 0,
        }
    if command.action == "logout":
        return {"action": "logout", "account": command.account or "(default)", "calls": 0}
    raise HTTPException(400, "未知 Web 操作。")


def _execute(command):
    if command.action in RESTRICTED:
        raise HTTPException(403, "桌面服务不接管外部浏览器或网关会话。")
    if command.action == "login":
        raise RuntimeError("官方登录必须通过异步服务启动。")
    if command.action == "logout":
        from misaka.core.auth_storage import AuthStorage, oauth_account_key
        from misaka.core.web.backends.xai import _auth_path

        asyncio.run(AuthStorage.create(_auth_path()).delete(oauth_account_key("xai", command.account or None)))
        return {"action": "logout", "account": command.account or "(default)", "removed": True, "calls": 0}
    if command.action == "set":
        path = config.set_config(command.key, _credential_reference(command.key, command.value))
        return {"action": "set", "key": command.key, "path": path, "saved": True, "calls": 0}
    if command.action == "unset":
        path = config.unset_config(command.key)
        return {"action": "unset", "key": command.key, "path": path, "saved": True, "calls": 0}
    if command.action in {"enable", "disable"}:
        path = config.set_provider_enabled(command.provider, command.action == "enable")
        return {
            "action": command.action, "provider": command.provider,
            "path": path, "saved": True, "calls": 0,
        }
    if command.action == "setup":
        path = config.update_config(_setup_changes(command))
        return {
            "action": "setup", "provider": command.provider,
            "path": path, "saved": True, "calls": 0,
        }
    return _preview(command)


async def _start_login(request, command):
    from misaka.ai.auth.oauth.xai import xaiOAuth
    from misaka.ai.auth.types import LoginOptions
    from misaka.core.auth_storage import AuthStorage, oauth_account_key
    from misaka.core.provider_attribution import CLIENT_NAME
    from misaka.core.web.backends.xai import _auth_path

    interaction = _DeviceInteraction()
    key = oauth_account_key("xai", command.account or None)

    async def run():
        credential = await xaiOAuth.login(interaction, LoginOptions(agentName=CLIENT_NAME))
        if _offline():
            raise RuntimeError("本机模式已开启，授权已停止。")
        async def save(_current):
            return credential

        await AuthStorage.create(_auth_path()).modify(key, save)

    task = asyncio.create_task(run())
    ready = asyncio.create_task(interaction.ready.wait())
    try:
        done, _ = await asyncio.wait({ready, task}, timeout=25, return_when=asyncio.FIRST_COMPLETED)
        if task in done and ready not in done:
            task.result()
        if ready not in done:
            raise TimeoutError("官方授权未返回设备码。")
    except BaseException:
        ready.cancel()
        task.cancel()
        raise
    if not hasattr(request.app.state, "web_logins"):
        request.app.state.web_logins = {}
    entries = request.app.state.web_logins
    if len(entries) >= 32:
        raise HTTPException(429, "待处理登录过多，请稍后重试。")
    ticket = secrets.token_hex(24)
    entries[(request.state.client_id, ticket)] = {
        "task": task, "url": interaction.url, "code": interaction.code,
        "account": command.account or "(default)",
    }
    return {
        "action": "login", "account": command.account or "(default)", "ticket": ticket,
        "url": interaction.url, "userCode": interaction.code, "state": "waiting", "calls": 0,
    }


async def _login_status(request, command):
    entries = getattr(request.app.state, "web_logins", {})
    entry = entries.get((request.state.client_id, command.ticket))
    if not entry:
        raise HTTPException(409, "登录请求已过期或取消。")
    task = entry["task"]
    if not task.done():
        return {
            "action": "login", "account": entry["account"], "ticket": command.ticket,
            "url": entry["url"], "userCode": entry["code"], "state": "waiting", "calls": 0,
        }
    try:
        task.result()
    except BaseException:  # noqa: BLE001 - provider failures are redacted
        return {
            "action": "login", "account": entry["account"], "ticket": command.ticket,
            "state": "failed", "error": "官方授权未完成，未保存不完整凭据。", "calls": 0,
        }
    return {
        "action": "login", "account": entry["account"], "ticket": command.ticket,
        "state": "done", "saved": True, "calls": 0,
    }


async def catalog_response(_request):
    return JSONResponse(service_catalog.catalog().model_dump(mode="json"))


async def _reject_changed_receipt(request, command):
    digest = _digest(command)
    prior = await asyncio.to_thread(
        _load_receipt, request.app.state.root, request.state.client_id, command.requestId
    )
    if prior and prior[0] != digest:
        raise HTTPException(409, "同一请求编号不能提交不同内容。")
    return digest


async def available(request):
    if request.method == "GET":
        return JSONResponse(
            {
                "catalog": service_catalog.catalog().model_dump(mode="json"),
                "status": await asyncio.to_thread(_status),
                "calls": 0,
            }
        )
    command = WebCommand.model_validate(await request.json())
    if command.action in WRITES and not request.state.is_desktop:
        raise HTTPException(403, "配置写入仅限桌面应用会话。")
    digest = await _reject_changed_receipt(request, command)
    result = await asyncio.to_thread(_preview, command)
    if command.action in READS:
        return JSONResponse(result)
    receipt = await asyncio.to_thread(
        _store_receipt, request.app.state.root, request.state.client_id, command, "preview", result,
        insert_only=True,
    )
    return JSONResponse({**receipt, "requestId": command.requestId, "digest": digest, "state": "preview"})


async def preview(request):
    command = WebCommand.model_validate(await request.json())
    if command.action in WRITES and not request.state.is_desktop:
        raise HTTPException(403, "配置写入仅限桌面应用会话。")
    digest = await _reject_changed_receipt(request, command)
    result = await asyncio.to_thread(_preview, command)
    if command.action in READS:
        return JSONResponse(result)
    receipt = await asyncio.to_thread(
        _store_receipt, request.app.state.root, request.state.client_id, command, "preview", result,
        insert_only=True,
    )
    return JSONResponse({**receipt, "requestId": command.requestId, "digest": digest, "state": "preview"})


def _executed(command: WebExecute, receipt):
    state = receipt.get("state", "done") if command.action == "login" else "done"
    return JSONResponse({**receipt, "requestId": command.requestId, "state": state})


async def execute(request):
    command = WebExecute.model_validate(await request.json())
    if command.action == "login" and command.ticket:
        return JSONResponse(await _login_status(request, command))
    if command.action in WRITES and not request.state.is_desktop:
        raise HTTPException(403, "配置写入仅限桌面应用会话。")
    digest = _digest(command)
    if command.action in WRITES and command.digest != digest:
        raise HTTPException(409, "确认内容已变化，请重新预览。")
    prior = await asyncio.to_thread(
        _load_receipt, request.app.state.root, request.state.client_id, command.requestId
    )
    if prior:
        if prior[0] != digest:
            raise HTTPException(409, "同一请求编号不能提交不同内容。")
        if prior[1] == "done":
            return _executed(command, json.loads(prior[2]))
        if prior[1] != "preview":
            raise HTTPException(409, "操作正在处理，请核对回执。")
    elif command.action in WRITES:
        raise HTTPException(409, "请先预览当前操作。")
    await asyncio.to_thread(
        _store_receipt, request.app.state.root, request.state.client_id, command, "running", {},
    )
    try:
        with current_scope().activate():
            registry.ensure_backends_registered()
            if command.action == "login":
                result = await _start_login(request, command)
            else:
                result = await asyncio.to_thread(_execute, command)
    except HTTPException:
        await asyncio.to_thread(_fail_receipt, request.app.state.root, request.state.client_id, command)
        raise
    except (ValueError, RuntimeError, OSError) as error:
        await asyncio.to_thread(_fail_receipt, request.app.state.root, request.state.client_id, command)
        raise HTTPException(409, config.redact_secrets(str(error))) from None
    receipt = await asyncio.to_thread(
        _store_receipt, request.app.state.root, request.state.client_id, command, "done", result,
    )
    return _executed(command, receipt)


routes = [
    Route("/api/v1/service-catalog", catalog_response),
    Route("/api/v1/web", available, methods=["GET", "POST"]),
    Route("/api/v1/web/preview", preview, methods=["POST"]),
    Route("/api/v1/web/execute", execute, methods=["POST"]),
]


async def close(app):
    tasks = [entry["task"] for entry in getattr(app.state, "web_logins", {}).values()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    if hasattr(app.state, "web_logins"):
        app.state.web_logins.clear()
