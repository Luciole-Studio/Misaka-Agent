import asyncio
from types import SimpleNamespace

import pytest
from starlette.exceptions import HTTPException

from misaka.core.ask_user.extension import register

QUESTIONS = [{"header": "选择", "question": "先看哪里？", "multiSelect": False,
              "options": [{"label": "A", "description": "附录"}, {"label": "B", "description": "正文"}]}]


async def test_question_answered_once():
    from misaka.serve.interactions import Inbox

    inbox = Inbox(lambda *_: None)
    waiting = asyncio.create_task(inbox.ask("ws", "sid", "owner", "question", QUESTIONS))
    await asyncio.sleep(0)
    assert inbox.pending("other") == []
    item, = inbox.pending("ws")
    body = {"ownerInstanceId": "owner", "revision": item["revision"], "answers": {"先看哪里？": "B"}}
    for invalid in ({"ownerInstanceId": "stale"}, {"revision": 999}, {"answers": {"other": "A"}}):
        with pytest.raises(HTTPException):
            inbox.answer(item["id"], {**body, **invalid})
    inbox.answer(item["id"], body)
    with pytest.raises(HTTPException) as exc:
        inbox.answer(item["id"], body)
    assert exc.value.status_code == 409
    assert (await waiting)["answers"] == body["answers"]
    assert inbox.pending("ws") == []


async def test_expiry_declines_project_privileges():
    from misaka.serve.interactions import Inbox

    inbox = Inbox(lambda *_: None, lifetime=.01)
    answer = await inbox.ask("ws", "sid", "owner", "projectTrust", QUESTIONS)
    assert answer["action"] == "cancel"
    assert inbox.pending("ws") == []


async def test_structured_question_uses_ui_without_terminal():
    tools = []
    register(SimpleNamespace(registerTool=tools.append))

    async def question(items):
        assert items[0]["options"][0]["label"] == "A"
        return {"action": "submit", "answers": {"先看哪里？": "B"}}

    ctx = SimpleNamespace(hasUI=True, ui=SimpleNamespace(ask_questions=question))
    response = await tools[0].execute("call-id", {"questions": QUESTIONS}, None, None, ctx)
    assert response["details"]["answers"]["先看哪里？"] == "B"
