"""Paired reading actions. The CLI reader owns the graph, the desktop owns grants and calls."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import sources
from .contracts import Identifier
from .desk_commands import MaterialGrant


class _Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Open(_Fields):
    action: Literal["open"]
    requestId: Identifier
    question: str = Field(min_length=1, max_length=4000)
    materials: list[MaterialGrant] = Field(min_length=1, max_length=sources.MAX_SOURCES)
    limit: int = Field(default=12, ge=1, le=5000)


Node = Annotated[str, Field(pattern=r"^N[0-9]{1,8}$")]


class Operation(_Fields):
    method: Identifier
    nodeId: Node
    question: str = Field(default="", max_length=4000)
    focus: str = Field(default="", max_length=4000)
    using: list[Node] = Field(default_factory=list, max_length=8)
    lenses: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(
        default_factory=list, max_length=4
    )


class Step(_Fields):
    action: Literal["preview", "execute"]
    requestId: Identifier
    readingId: Identifier
    revision: int = Field(ge=0)
    operation: Operation
    model: Identifier
    approval: str = Field(default="", max_length=64)


class Stop(_Fields):
    action: Literal["stop"]
    requestId: Identifier
    readingId: Identifier
    target: Identifier


_command = TypeAdapter(Annotated[Open | Step | Stop, Field(discriminator="action")])


async def dispatch(request):
    from . import reading_operations as ops

    app = request.app
    wid = request.path_params["id"]
    provider = sources.reader()
    try:
        if request.method == "GET":
            rid = request.query_params.get("readingId")
            source = request.query_params.get("sourceId")
            result = ops.inspect(app.state.root, wid, rid, source)
        else:
            cmd = _command.validate_python(await request.json())
            if isinstance(cmd, Open):
                result = ops.create(app.state.root, wid, cmd)
            elif isinstance(cmd, Stop):
                result = ops.stop(app, wid, cmd)
            else:
                result = await ops.prepare(app, wid, cmd, request.state.client_id)
            if cmd.action != "preview":
                app.state.emit(wid, "reading", result["id"])
    except provider.error:
        raise HTTPException(
            409, "阅读记录已变化或其他操作正在执行，请刷新阅读图。"
        ) from None
    return JSONResponse(result)


routes = [
    Route("/api/v1/workspaces/{id}/reading-graph", dispatch, methods=["GET", "POST"])
]
