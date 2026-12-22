"""Hand-offs from settled hooks must respect the run that queued the command."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from misaka.core.agent_session import AgentSession


def fake():
    handler = AsyncMock(return_value={"ok": True})
    runner = SimpleNamespace(assertActive=lambda: None, createCommandContext=lambda: None)
    ctx = SimpleNamespace(
        sessionId="session", sessionManager=SimpleNamespace(getSessionFile=lambda: None),
        _extensionRunner=runner, isIdle=True, _isEmittingAgentSettled=True, _agentRunAbortRequested=False,
        _deferredSettledActions=[], _cacheWarmer=None, _emit=lambda _: None, _settleAgentRun=lambda: None,
        moments=SimpleNamespace(command=lambda _: SimpleNamespace(request_handler=handler)),
        _commandEpoch=0,
    )
    return ctx, runner, handler


async def test_abort_is_not_cleared_by_earlier_deferred_work():
    session, runner, handler = fake()
    receipts = []

    async def earlier():
        session._agentRunAbortRequested = False

    async def hook(event):
        session._deferredSettledActions.append(earlier)
        receipts.append(AgentSession._submitCoreCommand(session, runner, "research", {}))
        session._agentRunAbortRequested = True

    runner.emit = hook
    await AgentSession._emitAgentSettled(session)
    assert not handler.called
    with pytest.raises(RuntimeError):
        await receipts[0]


async def test_deferred_receipt_cannot_be_awaited_by_its_own_settled_handler():
    session, runner, handler = fake()
    receipt = AgentSession._submitCoreCommand(session, runner, "research", {})
    with pytest.raises(RuntimeError, match="agent_settled"):
        async with asyncio.timeout(0.4):
            await receipt
    session._isEmittingAgentSettled = False
    await session._deferredSettledActions.pop()()
    assert not handler.called


async def test_cancelling_a_pending_dispose_releases_only_its_own_wait():
    from misaka.core.agent_session_runtime import AgentSessionRuntime

    runtime = AgentSessionRuntime(SimpleNamespace(), None, None)
    async with runtime._transition:
        first = asyncio.create_task(runtime.dispose())
        second = asyncio.create_task(runtime.dispose())
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert runtime._closing
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        assert not runtime._closing and not runtime._disposed


async def test_cancellation_cannot_be_acknowledged_after_dispatch_begins():
    session, runner, handler = fake()
    entered, release = asyncio.Event(), asyncio.Event()

    async def act(*_):
        entered.set()
        await release.wait()
        return {"started": True}

    handler.side_effect = act
    receipt = AgentSession._submitCoreCommand(session, runner, "research", {})
    session._isEmittingAgentSettled = False
    delivery = asyncio.create_task(session._deferredSettledActions.pop()())
    await entered.wait()
    try:
        assert not receipt.cancel()
    finally:
        release.set()
        await delivery
    assert (await receipt)["started"]
