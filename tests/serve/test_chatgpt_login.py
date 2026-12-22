"""Open-source sign-in with a loopback callback, synthetic signing key and isolated account."""

import asyncio
import json
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.exceptions import HTTPException

from misaka.config import home
from misaka.core import chatgpt, setup_actions, system_vault
from misaka.serve import chatgpt_login, desk_model, generation
from tests.serve.test_desk import browser

ROUTE = "/api/v1/setup/chatgpt"


@pytest.fixture
def provider(tmp_path, monkeypatch):
    monkeypatch.setenv(home.ENV_HOME, str(tmp_path / "only-for-test"))
    monkeypatch.setattr(chatgpt_login, "_offline", lambda wid: False)
    key = rsa.generate_private_key(65537, 2048)
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    vault = {}
    requests = []
    state = {
        "id": "oaiapp_test",
        "sub": "synthetic_user",
        "scope": chatgpt.DIRECT,
        "requests": requests,
    }

    def save(pid, secret):
        ref = "mock" + str(time.monotonic_ns())
        vault[ref] = secret
        return ref

    monkeypatch.setattr(system_vault, "protect", save)
    monkeypatch.setattr(system_vault, "reveal", lambda pid, ref: vault[ref])
    monkeypatch.setattr(system_vault, "forget", lambda pid, ref: vault.pop(ref, None))

    send = httpx.Client.send

    def fake(self, request, *args, **kwargs):
        url = str(request.url)
        if request.url.host == "127.0.0.1":
            return send(self, request, *args, **kwargs)
        requests.append(request.url.path)
        if url == chatgpt.ISSUER + "/.well-known/jwks.json":
            data = {"keys": [{**public, "kid": "test"}]}
        elif url == chatgpt.ISSUER + "/.well-known/openid-configuration":
            data = {
                "issuer": chatgpt.ISSUER,
                "revocation_endpoint": chatgpt.ISSUER + "/revoke",
            }
        elif url == chatgpt.ISSUER + "/revoke":
            assert parse_qs(request.content.decode())["token"] == ["test-replacement"]
            data = {}
        elif url == chatgpt.RESOURCE + "/models":
            assert request.headers["authorization"] == "Bearer synthetic-token"
            data = {
                "models": [
                    {
                        "slug": "test-reasoner",
                        "display_name": "Test",
                        "visibility": "list",
                        "context_window": 32768,
                        "supported_reasoning_levels": [{"effort": "medium"}],
                    },
                    {"slug": "hidden", "visibility": "hidden"},
                ]
            }
        else:
            assert url == chatgpt.protocol._TOKEN_URL
            params = parse_qs(request.content.decode())
            assert params["client_id"] == [state["id"]] and params["resource"] == [
                chatgpt.RESOURCE
            ]
            if params["grant_type"] == ["refresh_token"]:
                assert (
                    params["refresh_token"] == ["test-refresh"]
                    and "scope" not in params
                )
                data = {
                    "access_token": "synthetic-token",
                    "expires_in": 3600,
                    "refresh_token": "test-replacement",
                }
            else:
                assert (
                    params["redirect_uri"] == [state["redirect"]]
                    and params["code_verifier"]
                )
                claims = {
                    "iss": chatgpt.ISSUER,
                    "exp": time.time() + 300,
                    "aud": state["id"],
                    "sub": state["sub"],
                    "nonce": state.get("override") or state["nonce"],
                }
                data = {
                    "access_token": "synthetic-token",
                    "refresh_token": "test-refresh",
                    "scope": state["scope"],
                    "expires_in": 30 if state["scope"] else 3600,
                    "id_token": jwt.encode(
                        claims, key, algorithm="RS256", headers={"kid": "test"}
                    ),
                }
        return httpx.Response(200, json=data, request=request)

    monkeypatch.setattr(httpx.Client, "send", fake)
    with browser(tmp_path / "catalog") as client:
        yield client, state


def start(c, state, pid=None):
    result = c.post(ROUTE, json={"action": "start", "provider": pid})
    assert result.status_code == 200, result.text
    fields = parse_qs(urlsplit(result.json()["url"]).query)
    assert fields["client_id"] == [state["id"] if pid else "dynamic_agent_client"]
    if pid:
        assert (
            "agent_name_hint" not in fields
            and fields["ext_agent_host_id"] == state["host"]
        )
    else:
        assert fields["agent_name_hint"] == ["Misaka"]
    state.update(
        nonce=fields["nonce"][0],
        redirect=fields["redirect_uri"][0],
        host=fields["ext_agent_host_id"],
    )
    return fields["state"][0]


def finish(state, code):
    params = {"code": "test", "client_id": state["id"], "state": code}
    with httpx.Client(trust_env=False) as transport:
        return transport.get(
            state["redirect"] + "?" + urlencode(params), timeout=8
        ).status_code


def test_identity_only_and_invalid_nonce(provider):
    c, state = provider
    state["scope"] = "openid"
    code = start(c, state)
    assert finish(state, "wrong") == 400 and not state["requests"]
    assert finish(state, code) == 200
    account = c.get(ROUTE).json()["accounts"][0]
    assert account["signedIn"] and not account["enabled"] and not chatgpt.providers()
    state["override"] = "wrong"
    assert finish(state, start(c, state, account["provider"])) == 400
    assert c.get(ROUTE).json()["accounts"] == [account]


def test_desktop_only_and_private_mode(provider, monkeypatch):
    c, state = provider
    auth = c.app.state.auth
    token = auth.exchange(auth.issue_code())
    assert c.get(ROUTE, headers={"Authorization": "Bearer " + token}).status_code == 403
    monkeypatch.setattr(chatgpt_login, "_offline", lambda wid: True)
    assert c.post(ROUTE, json={"action": "start"}).status_code == 403
    assert state["requests"] == []


def test_real_adapter_and_shared_budget(provider, monkeypatch):
    c, state = provider
    assert finish(state, start(c, state)) == 200
    resp = c.get(ROUTE)
    pid = resp.json()["accounts"][0]["provider"]
    assert "synthetic-token" not in resp.text + chatgpt._file().read_text()
    sent = []

    async def transport(self, request, **kwargs):
        assert request.headers["Authorization"] == "Bearer synthetic-token"
        assert str(request.url) == chatgpt.RESOURCE + "/responses"
        payload = json.loads(request.content)
        sent.append(payload)
        item = {
            "type": "message",
            "role": "assistant",
            "id": "msg_test",
            "status": "completed",
            "content": [
                {"type": "output_text", "text": "原文 [1:5]", "annotations": []}
            ],
        }
        events = [
            {"type": "response.created", "response": {"id": "test"}},
            {"type": "response.output_item.added", "output_index": 0, "item": item},
            {"type": "response.output_item.done", "output_index": 0, "item": item},
            {
                "type": "response.completed",
                "response": {"id": "test", "status": "completed"},
            },
        ]
        stream = "".join(
            "event: " + e["type"] + "\ndata: " + json.dumps(e) + "\n\n" for e in events
        )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=stream,
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", transport)
    model = pid + "/test-reasoner"
    status = asyncio.run(setup_actions.inspect_setup())
    caps = status.modelCapabilities[model]
    assert status.providers[-1].hasCredential
    assert not caps["supportsMaxOutputTokens"]
    with pytest.raises(HTTPException, match="严格输出上限"):
        generation.resolve(caps, {"maxOutput": 600}, research=True)
    config = generation.resolve(caps, {}, research=True)
    reply = asyncio.run(desk_model.ask(model, "第5页写了什么？", lambda: None, config))
    assert "原文" in reply[0] and not reply[-1]["wireOutput"]
    assert len(sent) == 1 and sent[0]["stream"] and not sent[0]["store"]
    assert not {
        "temperature",
        "prompt_cache_retention",
        "max_output_tokens",
        "user",
    }.intersection(sent[0])
    assert c.post(ROUTE, json={"action": "signOut", "provider": pid}).json()["revoked"]
    assert not chatgpt.providers()
    assert model not in asyncio.run(setup_actions.inspect_setup()).modelCapabilities
    assert state["requests"].count("/api/accounts/oauth/token") == 2


def test_plan_usage_exhaustion_does_not_fall_back_or_retry(provider, monkeypatch):
    c, state = provider
    assert finish(state, start(c, state)) == 200
    pid = c.get(ROUTE).json()["accounts"][0]["provider"]
    calls = []

    async def exhausted(self, request, **kwargs):
        calls.append((str(request.url), request.headers["Authorization"]))
        return httpx.Response(
            429,
            json={
                "error": {
                    "message": "exhausted",
                    "code": "subscription_sharing_usage_limit_exceeded",
                }
            },
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", exhausted)
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-use")
    with pytest.raises(HTTPException, match="套餐用量"):
        asyncio.run(desk_model.ask(pid + "/test-reasoner", "原文？", lambda: None))
    assert calls == [(chatgpt.RESOURCE + "/responses", "Bearer synthetic-token")]
