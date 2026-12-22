"""Short-lived, owner-bound questions. Only the owning turn can await the answer."""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException

from misaka.serve.contracts import Identifier, Interaction


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ownerInstanceId: Identifier
    revision: int
    answers: dict[str, Annotated[str, Field(min_length=1, max_length=4096)]] = Field(default_factory=dict)
    cancel: bool = False


@dataclass
class _Pending:
    interaction: Interaction
    future: asyncio.Future
    deadline: float


class Inbox:
    """Mutations run on one event loop, without yielding between checking and answering."""

    def __init__(self, emit, *, lifetime=300):
        self.emit = emit
        self.lifetime = lifetime
        self._items: dict[str, _Pending] = {}

    def pending(self, workspace_id):
        return [entry.interaction.model_dump() for entry in self._items.values()
                if entry.interaction.workspaceId == workspace_id and not entry.future.done()
                and entry.deadline > asyncio.get_running_loop().time()]

    async def ask(self, workspace_id, session_id, owner, kind, questions):
        loop = asyncio.get_running_loop()
        item = Interaction(
            id=uuid.uuid4().hex, sessionId=session_id, workspaceId=workspace_id,
            ownerInstanceId=owner, revision=1, kind=kind, questions=questions,
            expiresAt=(datetime.now(UTC) + timedelta(seconds=self.lifetime)).isoformat(),
        )
        entry = _Pending(item, loop.create_future(), loop.time() + self.lifetime)
        self._items[item.id] = entry
        try:
            self.emit(workspace_id, "interaction", session_id)
            async with asyncio.timeout_at(entry.deadline):
                return await entry.future
        except TimeoutError:
            return {"action": "cancel"}
        finally:
            self._items.pop(item.id, None)
            self.emit(workspace_id, "interaction", session_id)

    def answer(self, item_id, body):
        try:
            answer = Answer.model_validate(body)
        except ValidationError:
            raise HTTPException(400, "请检查问题编号和答复内容。") from None
        entry = self._items.get(item_id)
        if (not entry or entry.future.done() or entry.deadline <= asyncio.get_running_loop().time()
                or answer.ownerInstanceId != entry.interaction.ownerInstanceId
                or answer.revision != entry.interaction.revision):
            raise HTTPException(409, "问题已失效或已由其他窗口答复，请刷新。")
        questions = entry.interaction.questions
        if answer.cancel:
            result = {"action": "cancel"}
        else:
            if (set(answer.answers) != {q.question for q in questions}
                    or any(not value.strip() for value in answer.answers.values())):
                raise HTTPException(400, "请逐项填写答复。")
            if entry.interaction.kind == "projectTrust":
                for question in questions:
                    if answer.answers[question.question] not in {opt.label for opt in question.options}:
                        raise HTTPException(400, "请明确选择是否允许。")
            result = {"action": "submit", "answers": answer.answers}
        entry.future.set_result(result)

    def cancel(self, session_id):
        for entry in self._items.values():
            if entry.interaction.sessionId == session_id and not entry.future.done():
                entry.future.set_result({"action": "cancel"})
