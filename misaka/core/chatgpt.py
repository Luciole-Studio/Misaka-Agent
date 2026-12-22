"""Per-registration ChatGPT plan access. No API-key fallback or shared CLI tokens."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import uuid
from urllib.parse import urlsplit

import httpx
from filelock import FileLock

from misaka.ai.auth.oauth import openai_chatgpt as protocol
from misaka.config import home
from misaka.core import system_vault
from misaka.utils import atomic

ISSUER = "https://auth.openai.com"
RESOURCE = protocol._RESOURCE
DIRECT = protocol._DIRECT_TOKEN_SCOPE
PREFIX = "desktop-chatgpt-"
MARKER = "chatgpt-registration"
PROBLEM = "ChatGPT 授权不可用，请重新连接。没有切换到 API 密钥。"


class ConnectionProblem(RuntimeError):
    """Never return token responses or upstream error bodies to the user."""


def _file():
    folder = home.path("vault")
    path = folder / "chatgpt.json"
    if (
        path.resolve() != path
        or path.exists()
        and (not path.is_file() or path.stat().st_nlink != 1)
    ):
        raise ConnectionProblem(PROBLEM)
    return path


def _lock():
    file = _file()
    home.private_dir(file.parent)
    return FileLock(str(file) + ".lock", timeout=30)


def _load():
    file = _file()
    if not file.exists():
        return {"accounts": {}}
    data = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("accounts"), dict):
        raise ConnectionProblem(PROBLEM)
    return data


def _store(data):
    atomic.write_text(_file(), json.dumps(data), mode=0o600)


def _current(data, pid):
    entry = data["accounts"].get(pid)
    if not entry:
        raise ConnectionProblem(PROBLEM)
    return entry


def registration(pid):
    """A registration belongs to a single installation, user and workspace."""
    with _lock():
        data = _load()
        if "host" not in data:
            data["host"] = protocol._agentHostId(str(uuid.uuid4()))
            _store(data)
        client = _current(data, pid)["client"] if pid else protocol._DYNAMIC_CLIENT_ID
        return data["host"], client


def _catalog(access):
    with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
        response = client.get(
            RESOURCE + "/models", headers={"Authorization": "Bearer " + access}
        )
    if response.status_code != 200:
        raise ConnectionProblem("ChatGPT 模型目录暂不可用。请稍后重新读取。")
    options = []
    for item in response.json()["models"]:
        slug = item.get("slug", "")
        if item.get("visibility") != "list" or not re.fullmatch(
            r"[a-zA-Z0-9_.:-]{1,150}", slug
        ):
            continue
        # A conservative local envelope applies if the catalog omits capacities.
        context = item.get("context_window") or 8192
        limit = item.get("max_output_tokens") or min(context // 2, 8192)
        if type(context) is not int or not 1024 <= context <= 100_000_000:
            continue
        if type(limit) is not int or not 0 < limit <= 10_000_000:
            continue
        levels = item.get("supported_reasoning_levels", [])
        efforts = {x.get("effort") if isinstance(x, dict) else x for x in levels or []}
        supported = {
            level: (level if level in efforts else None)
            for level in ("off", "minimal", "low", "medium", "high", "xhigh", "max")
        }
        options.append(
            {
                "id": slug,
                "name": str(item.get("display_name") or slug)[:128],
                "contextWindow": context,
                "maxTokens": limit,
                "input": ["text"],
                "reasoning": bool(efforts),
                **({"thinkingLevelMap": supported} if efforts else {}),
            }
        )
    return options


def providers():
    """Only public model information is projected into the normal model runtime."""
    try:
        return {
            pid: {
                "name": "ChatGPT · " + pid[-6:],
                "api": "openai-responses",
                "baseUrl": RESOURCE,
                "models": profile["models"],
                "apiKey": MARKER,
            }
            for pid, profile in _load()["accounts"].items()
            if re.fullmatch(PREFIX + "[a-f0-9]{24}", pid)
            and profile.get("enabled")
            and profile.get("vault")
            and profile.get("models")
        }
    except (ConnectionProblem, AttributeError, TypeError, ValueError, OSError):
        return {}


def status():
    data = _load()
    return {
        "accounts": [
            {
                "provider": pid,
                "signedIn": bool(entry.get("vault")),
                "enabled": bool(entry.get("enabled") and entry.get("vault")),
                "models": [
                    {"name": m["name"], "id": m["id"]} for m in entry.get("models", [])
                ],
            }
            for pid, entry in data["accounts"].items()
        ],
        "confirmed": bool(data.get("confirmed")),
    }


def first_use():
    with _lock():
        data = _load()
        data["confirmed"] = True
        _store(data)


def _replace(data, pid, profile, value):
    prior = data["accounts"].get(pid, {}).get("vault", "")
    new = system_vault.protect(pid, json.dumps(value)) if value else ""
    try:
        data["accounts"][pid] = {**profile, "vault": new}
        _store(data)
    except BaseException:
        system_vault.forget(pid, new)
        raise
    system_vault.forget(pid, prior)


def _token(form):
    with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
        result = client.post(protocol._TOKEN_URL, data={**form, "resource": RESOURCE})
    if result.status_code != 200:
        raise ConnectionProblem(PROBLEM)
    return result.json()


def _validate_identity(encoded, client_id, nonce):
    import jwt

    with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
        keys = (
            client.get(ISSUER + "/.well-known/jwks.json")
            .raise_for_status()
            .json()["keys"]
        )
    header = jwt.get_unverified_header(encoded)
    if header["alg"] not in ("RS256", "ES256") or not header.get("kid"):
        raise ConnectionProblem(PROBLEM)
    candidates = [
        k
        for k in keys
        if k.get("kid") == header["kid"]
        and k.get("use", "sig") == "sig"
        and k.get("alg", header["alg"]) == header["alg"]
    ]
    if len(candidates) != 1:
        raise ConnectionProblem(PROBLEM)
    key = jwt.PyJWK.from_dict(candidates[0], algorithm=header["alg"])
    claims = jwt.decode(
        encoded,
        key.key,
        algorithms=[header["alg"]],
        issuer=ISSUER,
        audience=client_id,
        options={"require": ["exp", "sub", "nonce", "iss", "aud"]},
    )
    if (
        claims["nonce"] != nonce
        or not claims["sub"]
        or claims.get("azp", client_id) != client_id
    ):
        raise ConnectionProblem(PROBLEM)
    return claims["sub"]


def _tokens(response, prior=None):
    prior = prior or {}
    access = response.get("access_token")
    refresh = response.get("refresh_token", prior.get("refresh"))
    ttl = response.get("expires_in")
    if (
        type(ttl) not in (int, float)
        or not math.isfinite(ttl)
        or ttl <= 0
        or not isinstance(access, str)
        or not access
        or not isinstance(refresh, str)
        or not refresh
    ):
        raise ConnectionProblem(PROBLEM)
    return {
        "access": access,
        "refresh": refresh,
        "expires": time.time() + ttl,
        "identity": response.get("id_token", prior.get("identity")),
        "scope": response.get("scope", prior.get("scope", "")),
    }


def exchange(pid, client_id, *, code, nonce, verifier, callback):
    response = _token(
        {
            "client_id": client_id,
            "code": code,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": callback,
        }
    )
    subject = _validate_identity(response["id_token"], client_id, nonce)
    key = (
        PREFIX
        + hashlib.sha256(json.dumps([client_id, subject]).encode()).hexdigest()[:24]
    )
    value = _tokens(response)
    enabled = DIRECT in value["scope"].split()
    with _lock():
        data = _load()
        if pid and (pid != key or _current(data, pid)["client"] != client_id):
            raise ConnectionProblem(PROBLEM)
        _replace(
            data, key, {"client": client_id, "enabled": enabled, "models": []}, value
        )
    if enabled:
        discover(key)
    return key


def _renew(data, pid, entry):
    if not entry["vault"] or not entry["enabled"]:
        raise ConnectionProblem(PROBLEM)
    value = json.loads(system_vault.reveal(pid, entry["vault"]))
    if DIRECT not in value["scope"].split():
        raise ConnectionProblem(PROBLEM)
    if value["expires"] <= time.time() + 90:
        grant = _token(
            {
                "client_id": entry["client"],
                "refresh_token": value["refresh"],
                "grant_type": "refresh_token",
            }
        )
        value = _tokens(grant, value)
        if DIRECT not in value["scope"].split():
            _replace(data, pid, {**entry, "enabled": False, "models": []}, value)
            raise ConnectionProblem(PROBLEM)
        _replace(data, pid, entry, value)
    return value["access"]


def discover(pid):
    with _lock():
        data = _load()
        access = _renew(data, pid, _current(data, pid))
        data["accounts"][pid]["models"] = _catalog(access)
        _store(data)


def access_for(model):
    """Resolve the token only after the final provider and model have been checked."""
    if model.baseUrl != RESOURCE or model.api != "openai-responses" or model.headers:
        raise ConnectionProblem(PROBLEM)
    with _lock():
        data = _load()
        entry = _current(data, model.provider)
        if not any(item["id"] == model.id for item in entry["models"]):
            raise ConnectionProblem(PROBLEM)
        return _renew(data, model.provider, entry)


def _revoke(client_id, value):
    with httpx.Client(timeout=6, trust_env=False, follow_redirects=False) as client:
        discovery = (
            client.get(ISSUER + "/.well-known/openid-configuration")
            .raise_for_status()
            .json()
        )
        url = discovery["revocation_endpoint"]
        if (
            discovery.get("issuer") != ISSUER
            or not url.startswith(ISSUER + "/")
            or urlsplit(url).netloc != "auth.openai.com"
        ):
            return False
        for delay in (0, 0.5):
            if delay:
                time.sleep(delay)
            try:
                result = client.post(
                    url,
                    data={
                        "client_id": client_id,
                        "token": value["refresh"],
                        "token_type_hint": "refresh_token",
                    },
                )
                if result.status_code < 500:
                    return result.status_code == 200
            except httpx.TransportError:
                continue
    return False


def sign_out(pid, remote):
    with _lock():
        data = _load()
        entry = _current(data, pid)
        ok = False
        if entry.get("vault") and remote:
            try:
                value = json.loads(system_vault.reveal(pid, entry["vault"]))
                ok = _revoke(entry["client"], value)
            except (OSError, KeyError, RuntimeError, ValueError, httpx.HTTPError):
                ok = False
        _replace(data, pid, {**entry, "enabled": False, "models": []}, None)
        return ok
