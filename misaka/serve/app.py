"""Loopback-only HTTP API and its optional same-origin web client."""

import asyncio
import json
import secrets
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.staticfiles import StaticFiles

from misaka import extensions
from misaka.config import VERSION, home
from misaka.serve.auth import Pairing
from misaka.serve.contracts import API_MAJOR, Hello
from misaka.serve.events import EventBus, events

MANAGER_PATHS = {
    "/api/hello",
    "/api/v1/pair-code",
    "/api/v1/workspaces/pick",
    "/api/v1/activity",
    "/api/v1/stop-all",
}
WEB_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "font-src 'self'; img-src 'self' blob: data:; connect-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


@dataclass(frozen=True)
class ServeConfig:
    port: int
    host: str = "127.0.0.1"
    ui_dir: Path | None = None
    root: Path | None = None

    @property
    def origin(self) -> str:
        if self.host != "127.0.0.1" or not 1 <= self.port <= 65535:
            raise ValueError("Use a bound 127.0.0.1 socket.")
        return "http://127.0.0.1" + (f":{self.port}" if self.port != 80 else "")


def _authorize(request: Request):
    state = request.app.state
    headers = request.headers
    if headers.getlist("host") != [state.origin.removeprefix("http://")]:
        raise HTTPException(403, "无法识别本机地址。")
    origins = headers.getlist("origin")
    if (origins or request.method not in {"GET", "HEAD"}) and origins != [state.origin]:
        raise HTTPException(403, "请从本机应用打开页面。")
    path = request.scope["path"]
    if not path.startswith("/api/") or path == "/api/pair":
        return
    keys = headers.getlist("authorization")
    principal = state.auth.authenticate(keys[0] if len(keys) == 1 else "")
    if principal.project_link and path != "/api/v1/project-link/command":
        raise HTTPException(403, "此配对只允许访问已选研究。")
    request.state.project_link = principal.project_link
    if principal.is_manager and path not in MANAGER_PATHS:
        raise HTTPException(403, "此操作需要应用会话。")
    request.state.client_id = principal.client_id
    request.state.is_desktop = principal.is_desktop
    request.state.is_manager = principal.is_manager


async def _error(request, exc: HTTPException):
    fields = getattr(exc, "fields", None)
    body = {**(fields if isinstance(fields, dict) else {}), "error": exc.detail}
    code = getattr(exc, "code", None)
    if isinstance(code, str):
        body["code"] = code
    return JSONResponse(body, status_code=exc.status_code)


class LocalAccess:
    """Check the actual Host and Origin before routing, including for streams."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        started = False

        async def send_secure(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = CSP
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                headers["Cache-Control"] = "no-store"
                headers["Cross-Origin-Resource-Policy"] = "same-origin"
            await send(message)

        request = Request(scope)
        # Bound both fixed and chunked JSON before request.json() buffers the body.
        # Material uploads enforce their own streaming limit.
        remaining = 1024 if scope["path"] == "/api/pair" else 1024 * 1024

        async def receive_json():
            nonlocal remaining
            message = await receive()
            remaining -= len(message.get("body", b""))
            if remaining < 0:
                raise HTTPException(413, "请求内容过长。")
            return message

        try:
            _authorize(request)
            limited = request.method in {"POST", "DELETE", "PUT", "PATCH"} and not (
                request.method == "POST" and scope["path"].endswith("/materials")
            )
            await self.app(scope, receive_json if limited else receive, send_secure)
            return
        except HTTPException as exc:
            error = await _error(request, exc)
        except (json.JSONDecodeError, UnicodeDecodeError, ValidationError):
            error = JSONResponse({"error": "请求格式不正确。"}, 400)
        except Exception:
            # Never echo an exception, the request body or a provider key.
            if started:
                raise
            error = JSONResponse({"error": "操作未完成，请检查最新状态。"}, 500)
        await error(scope, receive, send_secure)


async def _pair(request: Request):
    data = await request.json()
    if not isinstance(data, dict) or not isinstance(data.get("code"), str):
        raise HTTPException(400, "请输入配对码。")
    return JSONResponse({"token": request.app.state.auth.exchange(data["code"])})


async def _pair_code(request: Request):
    data = await request.json() if await request.body() else {}
    if not isinstance(data, dict):
        raise HTTPException(400, "请求格式不正确。")
    desktop = data.get("desktop") is True
    if desktop and not request.state.is_manager:
        raise HTTPException(403, "此操作仅限桌面管理进程。")
    return JSONResponse({"code": request.app.state.auth.issue_code(desktop=desktop)})


async def _hello(request: Request):
    state = request.app.state
    hello = Hello(
        apiMajors=[API_MAJOR],
        serverInstanceId=state.server_instance_id,
        agentVersion=VERSION,
        capabilities=state.capabilities,
    )
    return JSONResponse(hello.model_dump())


async def _activity(request: Request):
    if not request.state.is_manager:
        raise HTTPException(403, "此操作仅限桌面管理进程。")
    app = request.app
    owners = [module for module in app.state.modules if hasattr(module, "active_count")]
    if request.method == "POST":
        body = await request.json()
        if (
            not isinstance(body, dict)
            or body.get("confirm") is not True
            or body.get("serverInstanceId") != app.state.server_instance_id
        ):
            raise HTTPException(409, "请确认要停止当前实例的所有任务。")
        await asyncio.gather(*(module.stop_all(app) for module in owners))
    from misaka.serve import goal_service
    return JSONResponse(
        {
            "active": sum(module.active_count(app) for module in owners),
            "activeGoals": goal_service.active_count(app),
            "serverInstanceId": app.state.server_instance_id,
        }
    )


async def _doctor(request: Request):
    from misaka.core.doctor import run_doctor

    report = await asyncio.to_thread(run_doctor, cwd=request.app.state.root, online=False)
    return JSONResponse(report.to_dict())


def _ui(directory: Path):
    directory = directory.resolve(strict=True)
    index = directory / "index.html"
    if not index.is_file() or not index.resolve().is_relative_to(directory):
        raise ValueError("The UI directory must contain index.html.")
    files = StaticFiles(directory=directory)

    async def frontend(request: Request):
        path = request.path_params["path"]
        if (
            path.split("/")[0] == "api"
            or "\\" in path
            or ":" in path
            or any(part.startswith(".") for part in path.split("/"))
        ):
            raise HTTPException(404)
        suffix = Path(path).suffix
        if not suffix or path == "index.html":
            path, media_type = "index.html", "text/html; charset=utf-8"
        elif suffix in WEB_TYPES:
            media_type = WEB_TYPES[suffix]
        else:
            raise HTTPException(404)
        response = await files.get_response(path, request.scope)
        response.headers["Content-Type"] = media_type
        return response

    return Route("/{path:path}", frontend)


def create_app(config: ServeConfig) -> Starlette:
    # Missing modules must prevent an incomplete bundle from announcing readiness.
    from misaka.serve import (
        actions,
        chatgpt_login,
        desk,
        desk_bindings,
        feedback,
        github_access,
        goal_service,
        goals,
        market,
        model_presets,
        native_reading,
        notebook,
        project_links,
        project_search,
        reading_layers,
        research,
        sessions,
        setup,
        skills,
        store,
        team_actions,
        web_service,
        workspaces,
    )

    modules = (model_presets, team_actions, project_search, chatgpt_login, feedback, github_access, goals, project_links, native_reading, actions, setup, skills, store, web_service, workspaces, sessions, research, desk, notebook, market, desk_bindings, reading_layers)
    archive = extensions.desktop_api("context_archive")
    if archive is not None:
        from misaka.serve import lcm
        modules = (*modules, lcm)
    theme_ext = extensions.desktop_api("theme")
    if theme_ext is not None:
        modules = (*modules, theme_ext)
    modules = (*modules, goal_service)
    routes = [
        Route("/api/pair", _pair, methods=["POST"]),
        Route("/api/hello", _hello),
        Route("/api/v1/events", events),
        Route("/api/v1/pair-code", _pair_code, methods=["POST"]),
        Route("/api/v1/activity", _activity),
        Route("/api/v1/stop-all", _activity, methods=["POST"]),
        Route("/api/v1/diagnostics/doctor", _doctor),
    ]
    for module in modules:
        routes.extend(module.routes)
    if config.ui_dir:
        routes.append(_ui(config.ui_dir))

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:
            for module in modules:
                if hasattr(module, "close"):
                    stack.push_async_callback(module.close, app)
            stack.callback(app.state.events.close)
            await goal_service.recover(app)
            yield

    app = Starlette(
        routes=routes,
        middleware=[Middleware(LocalAccess)],
        lifespan=lifespan,
        exception_handlers={HTTPException: _error},
    )
    app.router.redirect_slashes = False
    state = app.state
    state.origin = config.origin
    state.root = config.root or home.path("desktop")
    if state.root.resolve() != state.root.absolute():
        raise ValueError("The service directory must not redirect to another location.")
    if config.root is None:
        home.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    home.private_dir(state.root)
    state.modules = modules
    state.workspaces = workspaces
    state.capabilities = [
        "events",
        "workspaces",
        *(["reading","nativeReading"] if extensions.desktop_api("reading") is not None else []),
        "sessions",
        "setup",
        "research",
        "desk",
        "drafts",
        "market",
        "store",
        "skillOperations",
        "preferences",
        "deskMaterials",
        "deskPlanEdit",
        "deskSupplement",
        "modelControls",
        "modelCapabilities",
        "generationSettings",
        "contextUsage",
        *([archive.capability] if archive is not None else []),
        *([theme_ext.capability] if theme_ext is not None else []),
        "githubSkills",
        "toolBindings",
        "toolOperations",
        "serviceCatalog",
        "webOperations",
        "mcpAccounts",
        "mcpRoleGrants",
        "connections",
        "researchExtensions",
        "migration",
        "readingLayers",
        "deskDerive",
        "researchGraph",
        "deskNativeResearch",
        "readingSelections",
        "actions",
        "projectLinks",
        "githubLogin",
        "feedback",
        "chatgptLogin",
        "projectSearch",
        "teamActions",
        "modelPresets",
        "sourcePack",
        "goals",
        "goalNative",
        "goalModelBinding",
        "goalCloseout",
    ]
    state.server_instance_id = secrets.token_hex(16)
    state.lcm_secret = secrets.token_bytes(32)
    state.auth = Pairing()
    state.events = EventBus(state.server_instance_id)
    state.emit = state.events.emit
    return app
