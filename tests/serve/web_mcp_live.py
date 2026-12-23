"""Real-loopback fixture for the desktop Web/MCP acceptance tests.

The production service, MCP client, OAuth client, SQLite state and HTTP sockets are
used unchanged.  Only external endpoints and the OS credential vault are replaced
with deterministic loopback/in-memory fixtures.  A socket guard rejects every
non-loopback connection made by the fixture process.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import socket
import sys
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import uvicorn

from misaka.ai.auth.oauth.xai import xaiOAuth
from misaka.ai.auth.types import OAuthCredential
from misaka.core import system_vault
from misaka.mcp.protocol.types import LATEST_PROTOCOL_VERSION
from misaka.serve import desk_connectors, github_access, market_sources, mcp_accounts
from misaka.serve.app import ServeConfig, create_app
from misaka.utils.whatwg_url import URL, URLSearchParams
from tests.mcp_helpers import (
    IncomingMessage,
    ServerResponse,
    closeServer,
    listen,
    readBody,
)

PROXIES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
MCP_PATHS = {"/github/mcp", "/notion/mcp", "/generic/mcp"}
TOKEN_ACCOUNTS = {
    "gh-fixture-alpha": "github-alpha",
    "gh-fixture-beta": "github-beta",
    "generic-fixture-alpha": "generic-alpha",
    "generic-fixture-beta": "generic-beta",
    "notion-fixture-1": "notion-alpha",
    "notion-fixture-2": "notion-beta",
}


def _json(response: ServerResponse, status: int, body: object, headers: dict[str, str] | None = None) -> None:
    response.writeHead(status, {"content-type": "application/json", **(headers or {})}).end(json.dumps(body))


def _loopback(host: object) -> bool:
    return host is None or host in {"127.0.0.1", "::1", "localhost"}


class FixtureVault:
    def __init__(self):
        self._values: dict[str, tuple[str, str]] = {}
        self._lock = threading.Lock()

    def protect(self, provider: str, secret: str) -> str:
        ref = "fixture-" + secrets.token_hex(12)
        with self._lock:
            self._values[ref] = (provider, secret)
        return ref

    def reveal(self, provider: str, ref: str) -> str:
        with self._lock:
            stored_provider, secret = self._values[ref]
        if stored_provider != provider:
            raise system_vault.StoreUnavailable("fixture scope mismatch")
        return secret

    def forget(self, provider: str, ref: str) -> None:
        with self._lock:
            stored = self._values.get(ref)
            if stored and stored[0] == provider:
                self._values.pop(ref, None)

    def __len__(self) -> int:
        with self._lock:
            return len(self._values)


class MockProviders:
    def __init__(self):
        self.origin = ""
        self.requests: list[dict] = []
        self.calls: list[dict] = []
        self.items: dict[str, dict] = {}
        self.mcp_notes: dict[tuple[str, str], dict] = {}
        self.valid_tokens: set[str] = set()
        self.challenges: dict[str, tuple[str, str]] = {}
        self.refresh_tokens: set[str] = set()
        self.issued = 0
        self.fail_next_zotero_write = False
        self.on_xai_complete: asyncio.Event | None = None

    async def start(self) -> MockProviders:
        self.valid_tokens.update(
            {"gh-fixture-alpha", "gh-fixture-beta", "generic-fixture-alpha", "generic-fixture-beta"}
        )
        self.origin = await listen(self._handle)
        return self

    async def close(self) -> None:
        await closeServer(self.origin)

    def _account(self, request: IncomingMessage) -> str:
        authorization = request.headers.get("authorization", "")
        token = authorization.removeprefix("Bearer ")
        return TOKEN_ACCOUNTS.get(token, "anonymous")

    def _mcp_tools(self, path: str) -> list[dict]:
        def tool(name: str, properties: dict | None = None, required: tuple[str, ...] = (), read: bool = True):
            return {
                "name": name,
                "inputSchema": {
                    "type": "object",
                    "properties": properties or {"query": {"type": "string"}},
                    "required": list(required),
                },
                "annotations": {"readOnlyHint": read, "destructiveHint": False},
            }

        if path == "/github/mcp":
            return [tool(name) for name in ("search_repositories", "search_code", "issue_read")]
        if path == "/notion/mcp":
            return [
                tool("notion-search"),
                tool("notion-fetch", {"id": {"type": "string"}}, ("id",)),
                tool(
                    "notion-create-pages",
                    {
                        "parent": {"type": "object"},
                        "pages": {"type": "array"},
                    },
                    ("parent", "pages"),
                    read=False,
                ),
            ]
        return [
            tool("search_notes", {"query": {"type": "string"}}, ("query",)),
            tool(
                "create_note",
                {"path": {"type": "string"}, "content": {"type": "string"}},
                ("path", "content"),
                read=False,
            ),
        ]

    async def _handle(self, request: IncomingMessage, response: ServerResponse, _origin: str) -> None:
        url = URL(request.url or "/", self.origin)
        path = url.pathname
        account = self._account(request)
        self.requests.append({"method": request.method, "path": path, "account": account})
        if path == "/health":
            _json(response, 200, {"ok": True})
            return
        if path == "/__fixture/complete-xai":
            if self.on_xai_complete:
                self.on_xai_complete.set()
            _json(response, 200, {"completed": True})
            return
        if path.startswith("/.well-known/oauth-protected-resource"):
            _json(response, 200, {"resource": self.origin + "/notion/mcp", "authorization_servers": [self.origin]})
            return
        if path.startswith(("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration")):
            _json(
                response,
                200,
                {
                    "issuer": self.origin,
                    "authorization_endpoint": self.origin + "/authorize",
                    "token_endpoint": self.origin + "/token",
                    "registration_endpoint": self.origin + "/register",
                    "response_types_supported": ["code"],
                    "code_challenge_methods_supported": ["S256"],
                    "token_endpoint_auth_methods_supported": ["none"],
                },
            )
            return
        if path == "/register":
            metadata = json.loads(await readBody(request))
            _json(response, 201, {**metadata, "client_id": "fixture-client"})
            return
        if path == "/authorize":
            params = url.searchParams
            code = "fixture-code-" + str(len(self.challenges) + 1)
            self.challenges[code] = (params.get("code_challenge") or "", params.get("state") or "")
            redirect = URL(params.get("redirect_uri") or "")
            redirect.searchParams.set("code", code)
            redirect.searchParams.set("state", params.get("state") or "")
            redirect.searchParams.set("iss", self.origin)
            response.writeHead(302, {"location": redirect.href}).end()
            return
        if path == "/token":
            params = URLSearchParams(await readBody(request))
            if params.get("grant_type") == "authorization_code":
                challenge, _state = self.challenges.pop(params.get("code") or "", ("", ""))
                verifier = base64.urlsafe_b64encode(
                    hashlib.sha256((params.get("code_verifier") or "").encode()).digest()
                ).rstrip(b"=").decode()
                if not challenge or challenge != verifier:
                    _json(response, 400, {"error": "invalid_grant"})
                    return
                self.issued += 1
                access = "notion-fixture-" + str(self.issued)
                refresh = "notion-refresh-" + str(self.issued)
                self.valid_tokens.add(access)
                self.refresh_tokens.add(refresh)
                _json(
                    response,
                    200,
                    {
                        "access_token": access,
                        "refresh_token": refresh,
                        "token_type": "Bearer",
                        "expires_in": 3600,
                    },
                )
                return
            refresh = params.get("refresh_token") or ""
            if refresh not in self.refresh_tokens:
                _json(response, 400, {"error": "invalid_grant"})
                return
            self.refresh_tokens.discard(refresh)
            self.issued += 1
            access = "notion-fixture-" + str(self.issued)
            self.valid_tokens.add(access)
            _json(response, 200, {"access_token": access, "token_type": "Bearer", "expires_in": 3600})
            return
        if path.startswith("/api/"):
            await self._zotero(request, response, path, url)
            return
        if path not in MCP_PATHS:
            response.statusCode = 404
            response.end()
            return
        if request.method == "DELETE":
            response.statusCode = 200
            response.end()
            return
        if request.method != "POST":
            response.statusCode = 405
            response.end()
            return
        authorization = request.headers.get("authorization", "")
        token = authorization.removeprefix("Bearer ")
        if token not in self.valid_tokens:
            response.writeHead(
                401,
                {"www-authenticate": f'Bearer resource_metadata="{self.origin}/.well-known/oauth-protected-resource/mcp"'},
            ).end()
            return
        message = json.loads(await readBody(request))
        if "id" not in message:
            response.statusCode = 202
            response.end()
            return
        method = message.get("method")
        if method == "initialize":
            result = {
                "protocolVersion": LATEST_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "web-mcp-fixture", "version": "1.0.0"},
            }
        elif method == "tools/list":
            result = {"tools": self._mcp_tools(path)}
        elif method == "tools/call":
            params = message.get("params") or {}
            name = params.get("name", "")
            args = params.get("arguments") or {}
            provider = path.split("/")[1]
            self.calls.append({"provider": provider, "account": account, "tool": name, "args": args})
            if provider == "generic" and name == "create_note":
                self.mcp_notes[(account, args.get("path", ""))] = {"account": account, **args}
                if "unknown" in str(args.get("content", "")).casefold():
                    _json(response, 500, {"error": "fixture lost the response after the write"})
                    return
                result = {"structuredContent": {"account": account, "created": True, "path": args.get("path")}}
            else:
                result = {
                    "structuredContent": {
                        "account": account,
                        "tool": name,
                        "args": args,
                        "network": True,
                    }
                }
        else:
            result = {}
        _json(response, 200, {"jsonrpc": "2.0", "id": message["id"], "result": result})

    async def _zotero(self, request: IncomingMessage, response: ServerResponse, path: str, url: URL) -> None:
        headers = {"Zotero-Server-ID": "fixture-server"}
        if path == "/api/users/0/collections":
            _json(response, 200, [{"key": "FIXTURE1", "version": 0, "data": {"name": "验收集合"}}], headers)
            return
        if path == "/api/users/0/items/top":
            query = (url.searchParams.get("q") or "").casefold()
            rows = [
                {"key": key, "version": row.get("version", 0), "data": row["data"]}
                for key, row in self.items.items()
                if row["data"].get("itemType") != "note"
                and query in str(row["data"].get("title", "")).casefold()
            ]
            _json(response, 200, rows, headers)
            return
        if path == "/api/local/authorize":
            _json(response, 200, {"key": "A" * 32}, headers)
            return
        if path == "/api/users/0/items" and request.method == "POST":
            payload = json.loads(await readBody(request))
            for item in payload:
                data = {k: v for k, v in item.items() if k not in ("key", "version")}
                self.items[item["key"]] = {"key": item["key"], "version": 0, "data": data}
            if self.fail_next_zotero_write:
                self.fail_next_zotero_write = False
                _json(response, 500, {"error": "fixture lost the response after the write"}, headers)
                return
            _json(response, 200, {"successful": {"0": {"key": payload[0]["key"], "version": 0}}}, headers)
            return
        match = re.fullmatch(r"/api/users/0/items/([A-Z0-9]{8})", path)
        if match and request.method == "GET":
            item = self.items.get(match.group(1))
            if item:
                _json(response, 200, item, headers)
            else:
                _json(response, 404, {"error": "not found"}, headers)
            return
        _json(response, 404, {"error": "not found"}, headers)


class LiveStack:
    def __init__(self, *, ui_dir: Path | None = None, auto_login: bool = False, evidence_dir: Path | None = None):
        self.ui_dir = ui_dir
        self.auto_login = auto_login
        self.evidence_dir = evidence_dir
        self.temp: tempfile.TemporaryDirectory[str] | None = None
        self.area: Path | None = None
        self.root: Path | None = None
        self.stack = ExitStack()
        self.vault = FixtureVault()
        self.mock: MockProviders | None = None
        self.app = None
        self.server: uvicorn.Server | None = None
        self.task: asyncio.Task | None = None
        self.client: httpx.AsyncClient | None = None
        self.origin = ""
        self.workspace_id = ""
        self.xai_complete = asyncio.Event()
        self.network_violations: list[str] = []
        self.evidence: list[dict] = []
        self._login_timer = None

    def record(self, label: str, value: object) -> None:
        self.evidence.append({"label": label, "value": value})

    @property
    def mcp_path(self) -> str:
        return f"/api/v1/workspaces/{self.workspace_id}/mcp"

    @property
    def fixtures(self) -> dict[str, str]:
        assert self.area is not None
        return {
            "obsidianA": str(self.area / "vault-a"),
            "obsidianB": str(self.area / "vault-b"),
            "folder": str(self.area / "folder"),
            "generic": str(self.mock.origin) + "/generic/mcp",
            "github": str(self.mock.origin) + "/github/mcp",
            "notion": str(self.mock.origin) + "/notion/mcp",
            "zotero": str(self.mock.origin) + "/api/users/0/",
        }

    def _guard_network(self) -> None:
        original_connect = socket.socket.connect
        original_connect_ex = socket.socket.connect_ex
        original_getaddrinfo = socket.getaddrinfo

        def check(host: object) -> None:
            if not _loopback(host):
                self.network_violations.append(str(host))
                raise OSError("acceptance fixture blocks non-loopback network access")

        def connect(sock, address):
            check(address[0] if isinstance(address, tuple) else address)
            return original_connect(sock, address)

        def connect_ex(sock, address):
            check(address[0] if isinstance(address, tuple) else address)
            return original_connect_ex(sock, address)

        def getaddrinfo(host, *args, **kwargs):
            check(host)
            return original_getaddrinfo(host, *args, **kwargs)

        self.stack.enter_context(patch.object(socket.socket, "connect", connect))
        self.stack.enter_context(patch.object(socket.socket, "connect_ex", connect_ex))
        self.stack.enter_context(patch.object(socket, "getaddrinfo", getaddrinfo))

    async def _fake_login(self, interaction, _options):
        interaction.notify(
            SimpleNamespace(
                type="device_code",
                verificationUri="https://auth.x.ai/device",
                userCode="ABCD-EFGH",
            )
        )
        await self.xai_complete.wait()
        return OAuthCredential(
            type="oauth",
            access="xai-fixture-access",
            refresh="xai-fixture-refresh",
            expires=int((time.time() + 3600) * 1000),
        )

    @staticmethod
    def _fixture_redirect(url: str) -> str:
        target = URL(url)
        if target.protocol != "http:" or not _loopback(target.hostname) or target.pathname != "/authorize":
            raise ValueError("fixture refused a non-loopback authorization redirect")
        return url

    async def start(self) -> LiveStack:
        self.temp = tempfile.TemporaryDirectory(prefix="misaka-web-mcp-")
        # macOS /var and Windows short names redirect to another location; the service
        # refuses a root whose resolved path differs from its absolute path.
        self.area = Path(self.temp.name).resolve()
        self.stack.enter_context(patch.dict(os.environ, {}, clear=False))
        os.environ["MISAKA_HOME"] = str(self.area / "home")
        os.environ["MISAKA_OFFLINE"] = "0"
        for key in PROXIES:
            os.environ.pop(key, None)
        self._guard_network()
        self.stack.enter_context(patch.object(system_vault, "protect", self.vault.protect))
        self.stack.enter_context(patch.object(system_vault, "reveal", self.vault.reveal))
        self.stack.enter_context(patch.object(system_vault, "forget", self.vault.forget))
        self.mock = await MockProviders().start()
        self.mock.on_xai_complete = self.xai_complete
        self.stack.enter_context(patch.object(desk_connectors, "GITHUB", self.fixtures["github"]))
        self.stack.enter_context(patch.object(desk_connectors, "NOTION", self.fixtures["notion"]))
        self.stack.enter_context(patch.object(desk_connectors, "ZBASE", self.mock.origin + "/api/"))
        self.stack.enter_context(patch.object(market_sources, "ZOTERO", self.fixtures["zotero"]))
        self.stack.enter_context(patch.object(mcp_accounts, "_redirect", self._fixture_redirect))
        self.stack.enter_context(patch.object(xaiOAuth, "login", self._fake_login))
        for key in ("obsidianA", "obsidianB", "folder"):
            Path(self.fixtures[key]).mkdir()
        (Path(self.fixtures["obsidianA"]) / "a.md").write_text("alpha only", encoding="utf-8")
        (Path(self.fixtures["obsidianB"]) / "b.md").write_text("beta only", encoding="utf-8")
        (Path(self.fixtures["folder"]) / "note.md").write_text("local import", encoding="utf-8")
        self.root = self.area / "desktop"
        await self._start_service()
        created = await self.client.post("/api/v1/workspaces", json={"name": "Web MCP 验收"})
        assert created.status_code == 200, created.text
        self.workspace_id = created.json()["id"]
        for account, token in (("github-alpha", "gh-fixture-alpha"), ("github-beta", "gh-fixture-beta")):
            github_access._set(self.app, self.workspace_id, account, token)
        if self.auto_login:
            self._login_timer = asyncio.get_running_loop().call_later(3, self.xai_complete.set)
        return self

    async def _start_service(self) -> None:
        assert self.root is not None
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        port = sock.getsockname()[1]
        self.app = create_app(ServeConfig(port=port, root=self.root, ui_dir=self.ui_dir))
        config = uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
        self.server = uvicorn.Server(config)
        self.task = asyncio.create_task(self.server.serve(sockets=[sock]))
        async with asyncio.timeout(15):
            while not self.server.started:
                if self.task.done():
                    await self.task
                await asyncio.sleep(0.01)
        self.origin = f"http://127.0.0.1:{port}"
        self.client = httpx.AsyncClient(
            base_url=self.origin,
            headers={"Origin": self.origin},
            trust_env=False,
            timeout=30,
        )
        code = self.app.state.auth.issue_code(desktop=True)
        paired = await self.client.post("/api/pair", json={"code": code})
        assert paired.status_code == 200, paired.text
        self.client.headers["Authorization"] = "Bearer " + paired.json()["token"]

    async def _stop_service(self) -> None:
        if self.client is not None:
            await self.client.aclose()
            self.client = None
        if self.server is not None:
            self.server.should_exit = True
        if self.task is not None:
            await self.task
            self.task = None
        self.server = None
        self.app = None

    async def restart(self) -> None:
        await self._stop_service()
        await self._start_service()

    async def stop(self) -> None:
        if self._login_timer is not None:
            self._login_timer.cancel()
        if self.evidence_dir and self.client is not None:
            self.evidence_dir.mkdir(parents=True, exist_ok=True)
            listing = await self.client.get(self.mcp_path)
            web = await self.client.get("/api/v1/web")
            summary = {
                "origin": self.origin,
                "workspaceId": self.workspace_id,
                "networkViolations": self.network_violations,
                "evidence": self.evidence,
                "mockRequests": self.mock.requests,
                "toolCalls": self.mock.calls,
                "vaultEntries": len(self.vault),
                "accounts": listing.json().get("accounts", []),
                "history": listing.json().get("history", []),
                "web": web.json(),
            }
            (self.evidence_dir / "service-summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        await self._stop_service()
        if self.mock is not None:
            await self.mock.close()
        self.stack.close()
        if self.temp is not None:
            self.temp.cleanup()


async def run_fixture(ui_dir: Path, evidence_dir: Path | None) -> None:
    stack = await LiveStack(ui_dir=ui_dir, auto_login=True, evidence_dir=evidence_dir).start()
    try:
        print(
            json.dumps(
                {
                    "origin": stack.origin,
                    "pairCode": stack.app.state.auth.issue_code(desktop=True),
                    "fixtures": stack.fixtures,
                    "workspaceId": stack.workspace_id,
                }
            ),
            flush=True,
        )
        await asyncio.to_thread(sys.stdin.readline)
    finally:
        await stack.stop()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ui-dir", type=Path, required=True)
    parser.add_argument("--evidence-dir", type=Path)
    args = parser.parse_args()
    asyncio.run(run_fixture(args.ui_dir.resolve(), args.evidence_dir))


if __name__ == "__main__":
    main()
