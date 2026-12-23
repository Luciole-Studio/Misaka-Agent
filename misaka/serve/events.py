"""Bounded workspace invalidations. A reconnect always starts with a fresh snapshot."""

import asyncio
from collections import defaultdict

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import StreamingResponse

from misaka.serve.contracts import Change


class EventBus:
    def __init__(self, server_id: str):
        self.server_id = server_id
        self.closed = False
        self.sequence: dict[str, int] = defaultdict(int)
        self.listeners: dict[str, set[asyncio.Queue[Change]]] = defaultdict(set)

    def _event(self, workspace_id: str, kind: str, object_id: str) -> Change:
        return Change(
            workspaceId=workspace_id,
            serverInstanceId=self.server_id,
            sequence=self.sequence[workspace_id],
            kind=kind,
            objectId=object_id,
        )

    def emit(self, workspace_id: str, kind: str, object_id: str) -> None:
        self.sequence[workspace_id] += 1
        change = self._event(workspace_id, kind, object_id)
        for queue in self.listeners.get(workspace_id, ()):
            if queue.full():
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(self._event(workspace_id, "resync", ""))
            else:
                queue.put_nowait(change)

    def close(self) -> None:
        """Release listeners before Uvicorn waits for long-lived requests."""
        if self.closed:
            return
        self.closed = True
        for workspace_id in self.listeners:
            self.emit(workspace_id, "resync", "")

    async def stream(self, workspace_id: str, valid):
        queue = asyncio.Queue(maxsize=32)
        self.listeners[workspace_id].add(queue)
        try:
            queue.put_nowait(self._event(workspace_id, "resync", ""))
            while not self.closed:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    if self.closed or not valid():
                        break
                    yield ": heartbeat\n\n"
                else:
                    if self.closed or not valid():
                        break
                    yield f"id: {event.sequence}\ndata: {event.model_dump_json()}\n\n"
        finally:
            self.listeners[workspace_id].discard(queue)
            if not self.listeners[workspace_id]:
                del self.listeners[workspace_id]


async def events(request: Request) -> StreamingResponse:
    # Starlette automatically registers HEAD on GET routes. It must not open a stream.
    if request.method != "GET":
        raise HTTPException(405)
    workspace_id = request.query_params.get("workspaceId")
    if not workspace_id:
        raise HTTPException(400, "请选择项目。")
    state = request.app.state
    await asyncio.to_thread(state.workspaces.workspace_path, state.root, workspace_id)

    def valid():
        try:
            state.auth.authenticate(request.headers["authorization"])
        except HTTPException:
            return False
        return True

    return StreamingResponse(
        state.events.stream(workspace_id, valid),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )
