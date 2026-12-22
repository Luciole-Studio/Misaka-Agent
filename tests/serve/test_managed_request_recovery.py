"""Managed research shares reservations and does not automatically replay uncertain outcomes."""

import asyncio
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest

from misaka.ai.providers.faux import fauxAssistantMessage
from misaka.ai.runtime_observation import observation_context, observation_sink
from misaka.ai.types import Context, ErrorEvent, SimpleStreamOptions
from misaka.ai.utils.event_stream import AssistantMessageEventStream, spawn_stream_task
from misaka.ai.utils.provider_retry import retryProviderRequest
from misaka.ai.utils.retry import isRetryableAssistantError
from misaka.config import CFG
from misaka.core.platform import budget, metering
from misaka.core.research import reopen, runs, scope
from misaka.serve import research_store as store
from misaka.utils.js import AbortController
from tests.serve.test_research_calls import MODEL, attempt, finished
from tests.serve.test_research_calls import (
    study as study,  # noqa: PLC0414 - pytest fixture
)
from tests.test_research_reopen_policy import chat, interrupted_study


async def test_ambiguous_delivery_blocks_network_and_session_retry_and_holds_allowance(study):
    con, rid = study
    sends, events = [], []

    async def disconnected():
        sends.append(1)
        raise httpx.ReadError("Connection reset by peer")

    def send(_):
        stream = AssistantMessageEventStream()

        async def run():
            try:
                await retryProviderRequest(disconnected, {"maxRetries": 3})
            except (httpx.ReadError, RuntimeError) as exc:
                msg = fauxAssistantMessage([], {"stopReason": "error", "errorMessage": str(exc)})
                stream.push(ErrorEvent(reason="error", error=msg), cause=exc)
                stream.end()

        spawn_stream_task(run(), stream=stream)
        return stream

    with (metering.local_allowance(10_000), observation_sink(lambda kind, row: events.append((kind, row))),
          observation_context(request_id="req", purpose="lcm_summary", parent_request_id="main")):
        response = await attempt(send)
        assert sends == [1]
        assert not isRetryableAssistantError(response)
        hold = metering.request_estimate(MODEL, Context(messages=[]))["budget_desired"]
        assert metering.allowance() == (10_000 - hold, 10_000)
    assert store.call_status(con, rid, 2) == {"inFlight": 0, "confirmed": 0, "unknown": 1, "remaining": 1}
    [record] = [data for kind, data in events if kind == "budget_unconfirmed"]
    assert record["request_id"] == "req" and record["parent_request_id"] == "main"
    assert record["budget_held"] == hold and "usage" not in record


@pytest.mark.parametrize("announced", [True, False])
async def test_direct_adapter_disconnect_disallows_retry_even_when_no_error_event_is_returned(study, announced):
    from misaka.ai.utils.diagnostics import recordProviderRetryEvent

    con, rid = study

    def disconnected(_):
        if announced:
            recordProviderRetryEvent(attempt=True)
        raise httpx.ReadError("Connection reset by peer")

    reply = await attempt(disconnected)
    assert reply.stopReason == "error" and reply.retryStop == "unconfirmed_delivery"
    assert not isRetryableAssistantError(reply)
    assert not isRetryableAssistantError(reply.model_copy(update={"retryStop": None}))
    assert store.call_status(con, rid, 2)["unknown"] == 1


async def test_reopen_cannot_start_while_even_a_small_token_reservation_is_unconfirmed(tmp_path, monkeypatch):
    from tests.test_research_reopen_policy import root_session
    with closing(store.connect()) as con:
        sm = chat(tmp_path)
        row = interrupted_study(con, sm, monkeypatch)
        session = root_session(sm)
        monkeypatch.setattr(budget, "default_cap", lambda: 100_000)
        ticket = reopen.issue(con, row)
        assert ticket
        con.execute("INSERT INTO budget_reservations(id,task_id,generation,tokens,expires_at,created_at) "
                    "VALUES('pending',?,1,10,4102444800,1)", (row["run_id"],))
        try:
            assert not (await reopen.consume(con, ticket, session))[0]
        finally:
            sm.closeWriter()


async def test_window_can_probe_its_own_control_only_after_verifying_session_and_owner(tmp_path, monkeypatch):
    from misaka.core import session_catalog, session_control

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    sm = chat(tmp_path)
    sm.rewrite_file()
    session = SimpleNamespace(sessionManager=sm, sessionId=sm.sessionId, isIdle=True, subscribe=lambda _: lambda: None,
                              getSteeringMessages=list, getFollowUpMessages=list, state=SimpleNamespace(streamingMessage=None))
    catalog = session_catalog.CatalogPart()
    catalog.attach(session)
    await catalog.session_start(None, session)
    record = session_catalog.owner_record(sm.getSessionFile(), strict=True)

    async def denied(*_args, **_kwargs):
        raise PermissionError("No IPC available")

    monkeypatch.setattr(session_control.local_socket, "open_connection", denied)
    try:
        control = catalog.control
        control.describe = lambda: {"run_id": "run-a"}
        reply = await session_control.request(record, "probe")
        assert reply["id"] == session.sessionId and reply["workflow"] == {"run_id": "run-a"}
        snapshot = await session_control.request(record, "snapshot")
        assert snapshot["cursor"][0] == sm.getLeafId()
        assert (await session_control.request(record, "snapshot", cursor=snapshot["cursor"]))["entries"] is None
        for key in ("instance", "identity", "id"):
            with pytest.raises((ValueError, PermissionError)):
                await session_control.request({**record, key: "wrong"}, "probe")
        for key in ("pid", "identity"):
            with pytest.raises((ValueError, PermissionError)):
                await session_control.request({k: v for k, v in record.items() if k != key}, "snapshot")
        with pytest.raises(PermissionError):
            await session_control.request({**record, "pid": -1}, "probe")
        with pytest.raises(PermissionError):
            await session_control.request(record, "pause")
        assert not control.paused
        control.accepting = False
        assert not (await session_control.request(record, "probe"))["accepting"]

        def inactive():
            raise ValueError("owner changed")

        control.check_active = inactive
        with pytest.raises(ValueError, match="owner changed"):
            await session_control.request(record, "probe")
        with pytest.raises(ValueError, match="owner changed"):
            await session_control.request(record, "snapshot")
    finally:
        await catalog.session_shutdown(None, session)
        sm.closeWriter()
    with pytest.raises(PermissionError):
        await session_control.request(record, "probe")


async def test_unsent_cancel_releases_only_its_own_reservation(study, monkeypatch):
    con, rid = study
    cancel = AbortController()
    reserve = scope.StudyCall.reserve
    second = scope.StudyCall(MODEL, None)

    def reserve_and_cancel(call):
        reserve(call)
        reserve(second)
        cancel.abort()

    monkeypatch.setattr(scope.StudyCall, "reserve", reserve_and_cancel)
    stream = metering.meter(MODEL, Context(messages=[]), SimpleStreamOptions(signal=cancel.signal),
                            lambda _: pytest.fail("cancelled before adapter"))
    assert (await stream.result()).stopReason == "aborted"
    await stream.settled()
    assert store.call_status(con, rid, 2) == {"inFlight": 1, "confirmed": 0, "unknown": 0, "remaining": 1}
    second.finish(True)
    monkeypatch.setattr(scope.StudyCall, "reserve", reserve)
    assert (await attempt(lambda _: finished())).stopReason == "stop"
    assert store.call_status(con, rid, 2)["confirmed"] == 2


async def test_concurrent_last_call_is_reserved_once_and_restart_does_not_refill(study):
    _, rid = study
    assert (await attempt(lambda _: finished())).stopReason == "stop"
    sent = []

    async def card(number):
        with budget.usage_context(CFG["db"], f"card-{number}", 1, 0):
            return await attempt(lambda _: sent.append(number) or finished())

    replies = await asyncio.gather(*(card(i) for i in (1, 2)))
    assert len(sent) == 1 and sorted(x.stopReason for x in replies) == ["error", "stop"]
    with closing(store.connect()) as reopened:
        assert store.call_status(reopened, rid, 2) == {"inFlight": 0, "confirmed": 2, "unknown": 0, "remaining": 0}


@pytest.mark.parametrize("status,cap", [("inFlight", 2), ("unknown", 2), ("confirmed", 1), ("confirmed", None)])
def test_reopen_refuses_unknown_inflight_exhausted_or_uncapped_managed_calls(tmp_path, monkeypatch, status, cap):
    with closing(store.connect()) as con:
        sm = chat(tmp_path)
        row = interrupted_study(con, sm, monkeypatch)
        rid = row["run_id"]
        run = runs.get(con, rid)
        grant = SimpleNamespace(workspaceId="test", sourceIds=[], question="fixture")
        store.bind(con, tmp_path, run, grant, {"model": "fixture/local", "sisterModels": {}}, 2)
        ticket = reopen.issue(con, row)
        assert ticket
        con.execute("UPDATE desktop_studies SET call_cap=? WHERE run_id=?", (cap, rid))
        con.execute("INSERT INTO desktop_research_calls VALUES (?,1,?,'fixture/local',0,NULL,?)", (rid, rid, status))
        assert not reopen.issue(con, row)
        assert reopen._revision(con, rid, row["id"], row["path"]) is None
        assert store.call_status(con, rid, 2)["remaining"] == 1
        con.execute("UPDATE desktop_studies SET call_cap=2 WHERE run_id=?", (rid,))
        con.execute("UPDATE desktop_research_calls SET status='confirmed' WHERE run_id=?", (rid,))
        assert reopen.issue(con, row)


def test_call_withdrawn_between_lease_and_actual_dispatch(study):
    con, rid = study
    request = scope.StudyCall(MODEL, None)
    request.reserve()
    runs.request_stop(con, rid)
    with pytest.raises(RuntimeError, match="active"):
        request.before_attempt()
    assert not request.started


async def test_single_turn_is_only_available_to_the_root_plan(study):
    con, rid = study
    runs.set_state(con, rid, phase="active")
    con.execute("UPDATE desktop_studies SET call_cap=1 WHERE run_id=?", (rid,))
    root = runs.root(con, rid)["id"]
    for phase, node, purpose in [("research", root, "main"), ("plan", "other", "main"),
                                 ("plan", root, "lcm_summary")]:
        with observation_context(phase=phase, node_id=node, purpose=purpose):
            assert (await attempt(lambda _: finished())).stopReason == "error"
    assert store.call_status(con, rid, 1)["remaining"] == 1
    with observation_context(phase="plan", node_id=root):
        assert (await attempt(lambda _: finished())).stopReason == "stop"
        assert (await attempt(lambda _: finished())).stopReason == "error"
    assert store.call_status(con, rid, 1)["confirmed"] == 1


async def test_active_managed_study_preserves_last_call_for_initial_root_synthesis(study):
    con, rid = study
    runs.set_state(con, rid, phase="active")
    node_id = runs.root(con, rid)["id"]
    with observation_context(phase="research", node_id=node_id):
        assert (await attempt(lambda _: finished())).stopReason == "stop"
        blocked = await attempt(lambda _: finished())
        assert blocked.stopReason == "error" and "收尾" in blocked.errorMessage
    with observation_context(phase="synthesis", node_id=node_id):
        with observation_context(purpose="lcm_summary", auxiliary=True):
            assert (await attempt(lambda _: finished())).stopReason == "error"
        assert store.call_status(con, rid, 2)["remaining"] == 1
        assert (await attempt(lambda _: finished())).stopReason == "stop"
    assert store.call_status(con, rid, 2)["confirmed"] == 2


def test_final_synthesis_receipt_can_commit_after_concurrent_refusal_and_reopen(study, tmp_path):
    from misaka.core.research import drafts, planner

    con, rid = study
    sm = chat(tmp_path)
    runs.set_state(con, rid, phase="active", root_session=sm.getSessionFile())
    root = runs.root(con, rid)
    runs.set_node(con, root["id"], status="synthesizing", session_file=sm.getSessionFile())
    run, node = runs.get(con, rid), runs.root(con, rid)
    config = {"roles_root": str(tmp_path), "provider": "fixture", "default_model": "local"}
    assert asyncio.run(attempt(lambda _: finished())).stopReason == "stop"
    deliveries = []

    def finish(_profile, _prompt, _provider, _model, **options):
        deliveries.append(1)
        assert asyncio.run(attempt(lambda _: finished())).stopReason == "stop"
        # The response arrived. Another worker asks for a request before the
        # owning coordinator has persisted its report tool call.
        assert asyncio.run(attempt(lambda _: pytest.fail("overspent"))).stopReason == "error"
        tool = next(t for t in options["extra_tools"] if t.name == drafts.TOOL)
        response = asyncio.run(tool.execute("submit", {"base_version": 0, "markdown": "Supported.", "final": True},
                                            None, None, SimpleNamespace(sessionManager=sm)))
        assert response["terminate"]
        return None, "done", None

    def synthesize(db):
        draft = drafts.Draft(db, rid, node["id"], "synthesis:1:test")
        return planner.synthesize(db, run, config, SimpleNamespace(run_llm_json=finish), node, [], draft=draft)

    assert synthesize(con) == "Supported.\n"
    with closing(store.connect()) as reopened:
        assert synthesize(reopened) == "Supported.\n"
        assert store.call_status(reopened, rid, 2)["confirmed"] == 2
        assert deliveries == [1]


async def test_late_budget_change_does_not_send_a_tool_enabled_last_request(study):
    from misaka.ai.types import Tool

    con, rid = study
    runs.set_state(con, rid, phase="active")
    node_id = runs.root(con, rid)["id"]
    context = Context(messages=[], tools=[Tool(name="doc_find", description="find", parameters={})])
    with observation_context(phase="synthesis", node_id=node_id):
        assert (await attempt(lambda _: finished())).stopReason == "stop"
        def unexpected(_):
            pytest.fail("a stale tool-enabled request used the writing slot")
        refused = await metering.meter(MODEL, context, SimpleStreamOptions(), unexpected).result()
        assert refused.stopReason == "error" and "收尾" in refused.errorMessage
        assert store.call_status(con, rid, 2)["remaining"] == 1
        assert (await attempt(lambda _: finished())).stopReason == "stop"
        assert store.call_status(con, rid, 2)["confirmed"] == 2
