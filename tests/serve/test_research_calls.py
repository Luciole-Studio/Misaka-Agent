"""The desktop study's call allowance covers every native provider attempt."""
import asyncio
import json
from contextlib import closing
from types import SimpleNamespace

import pytest

from misaka.ai.providers.faux import fauxAssistantMessage
from misaka.ai.types import Context, SimpleStreamOptions
from misaka.ai.utils.event_stream import AssistantMessageEventStream, spawn_stream_task
from misaka.ai.utils.provider_retry import ProviderResponseError, retryProviderRequest
from misaka.config import CFG, home
from misaka.core.platform import budget, metering
from misaka.core.research import runs, scope
from misaka.serve import research_store as store

MODEL = SimpleNamespace(provider="fixture", id="local", api="openai-completions", maxTokens=1024)


@pytest.fixture
def study(tmp_path, monkeypatch):
    with closing(store.connect()) as con:
        run = runs.create(con, workspace=tmp_path, question="核对日期", limits={"mode": "deep"})
        rid = run["id"]
        grant = SimpleNamespace(workspaceId="wid", sourceIds=[], question="核对日期")
        models = {"model": "fixture/local", "sisterModels": {"10032": "fixture/local"}}
        store.bind(con, tmp_path, run, grant, models, 2)
        monkeypatch.setenv(scope.SCOPE_ENV, str(tmp_path))
        monkeypatch.setenv(scope.RUN_ENV, rid)
        monkeypatch.setenv(scope.MODELS_ENV, json.dumps(models))
        yield con, rid


def test_ready_card_cannot_spin_forever_on_reserved_closeout(study):
    from misaka.core.platform import cards
    from misaka.serve.research_worker import _plan_spent_cap
    con, rid = study
    run = runs.get(con, rid)
    tid = cards.create(con, run["workspace"], "校核", "## deliverable\nx.md\n", "10032")
    runs.link_task(con, rid, tid, kind="research", node=runs.root(con, rid), round=1, local_id="check")
    con.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
    assert not _plan_spent_cap(con, rid)
    con.execute("INSERT INTO desktop_research_calls VALUES (?,?,?, ?,1,'pid','inFlight')",
                (rid, 1, tid, "fixture/local"))
    assert not _plan_spent_cap(con, rid)
    con.execute("UPDATE desktop_research_calls SET status='confirmed' WHERE run_id=?", (rid,))
    assert _plan_spent_cap(con, rid)
    con.execute("UPDATE tasks SET status='done' WHERE id=?", (tid,))
    assert not _plan_spent_cap(con, rid)


async def attempt(send):
    stream = metering.meter(MODEL, Context(messages=[]), SimpleStreamOptions(), send)
    message = await asyncio.wait_for(stream.result(), 10)
    await stream.settled()
    return message


def finished():
    stream = AssistantMessageEventStream()
    stream.end(fauxAssistantMessage([]))
    return stream


async def test_parallel_cards_nested_helper_and_restart_share_one_cap(study):
    con, rid = study
    sent = []
    release = asyncio.Event()

    def send(_):
        stream = AssistantMessageEventStream()
        sent.append(stream)

        async def complete():
            await release.wait()
            stream.end(fauxAssistantMessage([]))

        spawn_stream_task(complete(), stream=stream)
        return stream

    async def card(i):
        with budget.usage_context(CFG["db"], f"card-{i}", 1, 0):
            return await attempt(send)

    batch = asyncio.gather(*(card(i) for i in range(5)))
    try:
        async with asyncio.timeout(5):
            while len(sent) < 2:
                await asyncio.sleep(.01)
        assert store.call_status(con, rid, 2) == {"inFlight": 2, "confirmed": 0, "unknown": 0, "remaining": 0}
    finally:
        release.set()
        replies = await batch
    assert len(sent) == 2 and sum(reply.stopReason == "error" for reply in replies) == 3
    # A helper without a task token lease still belongs to the same study.
    assert (await attempt(lambda _: pytest.fail("unmetered helper"))).stopReason == "error"
    with closing(store.connect()) as reopened:
        assert store.call_status(reopened, rid, 2)["confirmed"] == 2


async def test_retries_and_failures_do_not_return_missing_receipts(study):
    con, rid = study
    sent, errors = [], []

    def send(_):
        stream = AssistantMessageEventStream()

        async def request():
            sent.append(True)
            raise ProviderResponseError("busy", status=503, headers={"retry-after-ms": "0"})

        async def retry():
            try:
                await retryProviderRequest(request, {"maxRetries": 3})
            except RuntimeError as exc:
                errors.append(str(exc))
            finally:
                stream.end(fauxAssistantMessage([], {"stopReason": "error"}))

        spawn_stream_task(retry(), stream=stream)
        return stream

    assert (await attempt(send)).stopReason == "error"
    assert len(sent) == 2
    assert errors and "call_cap" in errors[0]
    assert store.call_status(con, rid, 2) == {"inFlight": 0, "confirmed": 0, "unknown": 2, "remaining": 0}


async def test_saved_limit_only_tightens(study):
    con, rid = study
    home.path("settings").write_text(json.dumps({"research": {"call_cap": 1}}))
    assert (await attempt(lambda _: finished())).stopReason == "stop"
    home.path("settings").write_text(json.dumps({"research": {"call_cap": 12}}))
    assert (await attempt(lambda _: pytest.fail("cap raised"))).stopReason == "error"
    assert con.execute("SELECT call_cap FROM desktop_studies WHERE run_id=?", (rid,)).fetchone()[0] == 1


async def test_migrated_record_keeps_its_original_terms(study):
    con, rid = study
    con.execute("UPDATE desktop_studies SET call_cap=NULL WHERE run_id=?", (rid,))
    con.execute("UPDATE research_runs SET limits_json='{}' WHERE id=?", (rid,))
    home.path("settings").write_text(json.dumps({"research": {"call_cap": 1}}))
    for _ in range(2):
        assert (await attempt(lambda _: finished())).stopReason == "stop"
    assert con.execute("SELECT count(*) FROM desktop_research_calls").fetchone()[0] == 0


async def test_a_dead_worker_with_no_receipt_still_spent_its_reservation(study, monkeypatch):
    con, rid = study
    scope.StudyCall(MODEL, None).reserve()
    monkeypatch.setattr(store.processes, "observe_liveness", lambda *_: SimpleNamespace(exit_kind="gone"))
    with closing(store.connect()) as reopened:
        assert store.call_status(reopened, rid, 2) == {
            "inFlight": 0, "confirmed": 0, "unknown": 1, "remaining": 1}
    assert (await attempt(lambda _: finished())).stopReason == "stop"
    assert (await attempt(lambda _: pytest.fail("orphan refunded"))).stopReason == "error"
    assert store.call_status(con, rid, 2)["remaining"] == 0


async def test_cancel_during_reservation_cannot_send(study, monkeypatch):
    from misaka.utils.js import AbortController

    control = AbortController()
    reserve = scope.StudyCall.reserve

    def cancel_after_admission(call):
        reserve(call)
        control.abort()

    sent = []
    monkeypatch.setattr(scope.StudyCall, "reserve", cancel_after_admission)
    stream = metering.meter(MODEL, Context(messages=[]), SimpleStreamOptions(signal=control.signal),
                            lambda _: sent.append(True) or finished())
    assert (await stream.result()).stopReason == "aborted"
    await stream.settled()
    assert not sent
