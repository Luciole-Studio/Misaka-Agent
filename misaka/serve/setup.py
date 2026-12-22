"""Authenticated onboarding endpoints. Credentials are accepted only in POST bodies."""

import asyncio

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.core import setup_actions as actions
from misaka.serve import compatible, history_import, preferences, workspaces


async def _response(operation) -> JSONResponse:
    try:
        status = await operation
    except actions.SisterExists as error:
        raise HTTPException(409, str(error)) from None
    except actions.SetupProblem as error:
        raise HTTPException(400, str(error)) from None
    except actions.VerificationFailed:
        raise HTTPException(502, "验证失败，请检查密钥、模型访问权限和网络连接。") from None
    except PermissionError:
        raise HTTPException(403, "无法访问配置。请检查当前用户对配置目录的读写权限。") from None
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(409, "无法读写配置。请检查本机配置文件是否完整或被占用。") from None
    return JSONResponse(status.model_dump(mode="json"))


async def inspect(request: Request) -> JSONResponse:
    if request.query_params.get("scope") == "desktop" or "workspaceId" in request.query_params:
        return await _snapshot(request, request.query_params.get("workspaceId"))
    return await _response(actions.inspect_setup())


async def _snapshot(request: Request, wid: str | None):
    if wid:
        workspaces.workspace_path(request.app.state.root, wid)
    try:
        return JSONResponse(preferences.snapshot(await actions.inspect_setup(), wid))
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(409, "无法读取配置，请检查模型凭据和本机存储。") from None


async def edit_preferences(request: Request) -> JSONResponse:
    change = preferences.Change.model_validate(await request.json())
    if change.workspaceId:
        workspaces.workspace_path(request.app.state.root, change.workspaceId)
    await preferences.save(change)
    return await _snapshot(request, change.workspaceId)


async def remove_key(request: Request) -> JSONResponse:
    change = actions.RemoveKey.model_validate(await request.json())
    return await _response(actions.remove_key(change))


async def manage_destination(request: Request):
    change = compatible.Change.model_validate(await request.json())
    try:
        status = await actions.inspect_setup()
        provider = await asyncio.to_thread(compatible.edit, change, status)
        return JSONResponse({"provider": provider})
    except (ValueError, OSError, RuntimeError):
        raise HTTPException(409, "无法修改服务，请检查本机配置。") from None


async def verify(request: Request) -> JSONResponse:
    change = actions.SetupChange.model_validate(await request.json())
    return await _response(actions.verify_setup(change))


async def apply(request: Request) -> JSONResponse:
    change = actions.SetupChange.model_validate(await request.json())
    return await _response(actions.apply_setup(change))


async def add_sister(request: Request) -> JSONResponse:
    change = actions.SetupSister.model_validate(await request.json())
    return await _response(actions.add_sister(change))


routes = [
    *history_import.routes,
    Route("/api/v1/setup/compatible", manage_destination, methods=["POST"]),
    Route("/api/v1/setup/preferences", edit_preferences, methods=["POST"]),
    Route("/api/v1/setup/remove", remove_key, methods=["POST"]),
    Route("/api/v1/setup", inspect),
    Route("/api/v1/setup/model/verify", verify, methods=["POST"]),
    Route("/api/v1/setup/apply", apply, methods=["POST"]),
    Route("/api/v1/setup/sister", add_sister, methods=["POST"]),
]
