"""Sign in with ChatGPT for the installed open-source desktop client."""

from __future__ import annotations

import asyncio
import os
import re
import secrets
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, urlencode, urlsplit

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.ai.auth.oauth import openai_chatgpt as protocol
from misaka.ai.auth.oauth.pkce import generatePKCE
from misaka.core import chatgpt, system_vault
from misaka.serve import preferences
from misaka.serve.contracts import Identifier


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["start", "cancel", "signOut", "refresh", "acknowledge"]
    workspaceId: Identifier | None = None
    provider: str | None = Field(
        default=None, pattern=r"^desktop-chatgpt-[a-f0-9]{24}$"
    )


def _offline(wid):
    return bool(os.environ.get("MISAKA_OFFLINE") == "1" or preferences.no_external(wid))


@dataclass
class Attempt:
    state: str
    nonce: str
    client_id: str
    verifier: str
    provider: str | None
    wid: str | None
    status: str = "waiting"
    error: str = ""
    server: asyncio.Server | None = None
    expiry: asyncio.TimerHandle | None = None
    callback: str = ""

    def stop(self, status):
        self.status = status
        if self.server:
            self.server.close()
        if self.expiry:
            self.expiry.cancel()

    def check(self, target):
        params = urlsplit(target)
        if params.scheme or params.netloc or params.path != "/auth/callback":
            return None
        query = parse_qs(params.query, keep_blank_values=True, max_num_fields=16)
        if query.get("state") != [self.state]:
            return None
        if "error" in query:
            self.stop("declined")
            return None
        client = query.get("client_id", [self.client_id])
        if (
            len(client) != 1
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", client[0])
            or client[0] == protocol._DYNAMIC_CLIENT_ID
            or self.provider
            and client[0] != self.client_id
        ):
            return None
        code = query.get("code", [])
        if len(code) != 1 or not code[0]:
            return None
        return code[0], client[0]

    async def receive(self, reader, writer):
        ok = False
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 6)
            line, *headers = head.decode("ascii").split("\r\n")
            method, target, _ = line.split()
            host = [
                h.partition(":")[2].strip()
                for h in headers
                if h.lower().startswith("host:")
            ]
            if (
                method != "GET"
                or host != [urlsplit(self.callback).netloc]
                or self.status != "waiting"
            ):
                return
            result = self.check(target)
            if not result:
                return
            self.stop("exchanging")
            try:
                if _offline(self.wid):
                    raise chatgpt.ConnectionProblem("本机模式已开启，授权已停止。")
                await asyncio.to_thread(
                    chatgpt.exchange,
                    self.provider,
                    result[1],
                    code=result[0],
                    nonce=self.nonce,
                    verifier=self.verifier,
                    callback=self.callback,
                )
                self.status, ok = "complete", True
            except (chatgpt.ConnectionProblem, system_vault.StoreUnavailable) as exc:
                self.status, self.error = "failed", str(exc)
            except Exception:  # noqa: BLE001 - Never expose callback parameters or provider error bodies.
                self.status, self.error = (
                    "failed",
                    "未通过 ChatGPT 身份核对或网络不可用。请重新连接。",
                )
        except (
            ValueError,
            OSError,
            TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ):
            return
        finally:
            text = "Return to Misaka." if ok else "Sign-in incomplete. Check Misaka."
            try:
                status = "200 OK" if ok else "400 Bad Request"
                writer.write(
                    (
                        f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\nCache-Control: no-store\r\n"
                        f"Referrer-Policy: no-referrer\r\nConnection: close\r\n\r\n{text}"
                    ).encode()
                )
                await writer.drain()
            except OSError:
                pass
            writer.close()


async def begin(app, action):
    host_id, client = await asyncio.to_thread(chatgpt.registration, action.provider)
    pkce = await generatePKCE()
    attempt = Attempt(
        secrets.token_urlsafe(32),
        secrets.token_urlsafe(32),
        client,
        pkce.verifier,
        action.provider,
        action.workspaceId,
    )
    attempt.server = await asyncio.start_server(
        attempt.receive, "127.0.0.1", 0, limit=16384
    )
    port = attempt.server.sockets[0].getsockname()[1]
    attempt.callback = f"http://127.0.0.1:{port}/auth/callback"
    attempt.expiry = asyncio.get_running_loop().call_later(300, attempt.stop, "expired")
    app.state.chatgpt_flow = attempt
    fields = {
        "client_id": client,
        "response_type": "code",
        "redirect_uri": attempt.callback,
        "scope": protocol._SCOPE,
        "resource": chatgpt.RESOURCE,
        "ext_agent_host_id": host_id,
        "state": attempt.state,
        "nonce": attempt.nonce,
        "code_challenge_method": "S256",
        "code_challenge": pkce.challenge,
    }
    if not action.provider:
        fields["agent_name_hint"] = "Misaka"
    else:
        fields["prompt"] = "consent"
    return protocol._AUTHORIZE_URL + "?" + urlencode(fields)


async def manage(request):
    if not request.state.is_desktop:
        raise HTTPException(403, "请从桌面端管理 ChatGPT 账户。")
    app = request.app
    if not hasattr(app.state, "chatgpt_lock"):
        app.state.chatgpt_lock = asyncio.Lock()
    action = (
        Action.model_validate(await request.json())
        if request.method == "POST"
        else None
    )
    additions = {}
    async with app.state.chatgpt_lock:
        flow = getattr(app.state, "chatgpt_flow", None)
        try:
            if action:
                operation, provider = action.action, action.provider
                offline = _offline(action.workspaceId)
                if flow and flow.status in {"waiting", "exchanging"}:
                    if operation != "cancel" or flow.status == "exchanging":
                        raise HTTPException(409, "正在核对账户，请稍候。")
                    flow.stop("cancelled")
                if operation in {"start", "refresh"} and offline:
                    raise HTTPException(403, "当前设置仅限本机处理。")
                if operation == "start":
                    additions["url"] = await begin(app, action)
                elif operation == "signOut" and provider:
                    additions["revoked"] = await asyncio.to_thread(
                        chatgpt.sign_out, provider, not offline
                    )
                    app.state.chatgpt_flow = None
                elif operation == "refresh" and provider:
                    await asyncio.to_thread(chatgpt.discover, provider)
                    app.state.chatgpt_flow = None
                elif operation == "acknowledge":
                    await asyncio.to_thread(chatgpt.first_use)
                elif operation != "cancel":
                    raise HTTPException(400, "请核对所选账户。")
            flow = getattr(app.state, "chatgpt_flow", None)
            public = await asyncio.to_thread(chatgpt.status)
            return JSONResponse(
                {
                    **public,
                    **additions,
                    "state": flow.status if flow else "idle",
                    "error": flow.error if flow else "",
                }
            )
        except HTTPException:
            raise
        except (chatgpt.ConnectionProblem, system_vault.StoreUnavailable) as exc:
            raise HTTPException(409, str(exc)) from None
        except Exception:  # noqa: BLE001 - redact upstream token, HTTP and keyring errors
            raise HTTPException(409, "连接未完成。请检查网络和系统凭据存储。") from None


async def close(app):
    if flow := getattr(app.state, "chatgpt_flow", None):
        flow.stop("cancelled")


routes = [Route("/api/v1/setup/chatgpt", manage, methods=["GET", "POST"])]
