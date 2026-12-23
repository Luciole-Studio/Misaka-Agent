import asyncio
from contextlib import closing
from types import SimpleNamespace

import pytest

from misaka.core.platform import tasks
from misaka.core.research import commands, runs
from misaka.core.research.review import decide, pending_review


@pytest.fixture
def review(tmp_path):
    with closing(tasks.connect(str(tmp_path / "board.sqlite"))) as con:
        run = runs.create(con, workspace=tmp_path, question="Plan approval?")
        root = runs.root(con, run["id"])
        path = str(tmp_path / "root.jsonl")
        runs.set_state(con, run["id"], root_session=path)
        runs.set_node(con, root["id"], status="awaiting_approval", session_file=path)
        run = runs.get(con, run["id"])
        node = runs.root(con, run["id"])
        runs.replace_action(con, run, node, runs.plan_key(1), {"status": "ready", "plan_markdown": "plan A"},
                            session_file=path, tool_call_id="a")
        control = SimpleNamespace(
            catalog=SimpleNamespace(instance="owner"), session=SimpleNamespace(
                sessionManager=SimpleNamespace(sessionFile=path), isIdle=True),
            inputs=set(), review_tools=commands.review_tools(con, run, node, validate=lambda x: x, session_file=path),
        )
        yield con, run, node, control


def command(review):
    _, run, _, _ = review
    return {"runId": run["id"], "action": "approve", "requestId": "first", "instance": "owner",
            "review": pending_review(*review)}


async def test_stale_plan_cannot_start(review):
    con, run, node, _control = review
    request = command(review)
    runs.replace_action(con, run, node, runs.plan_key(1), {"status": "ready", "plan_markdown": "plan B"},
                        session_file=node["session_file"], tool_call_id="b")
    with pytest.raises(ValueError):
        await decide(*review, request)
    assert not runs.plan_started(con, run["id"], node["id"])
    for wrong in [{"round": 2}, {"nodeId": "other"}, {"toolCallId": "a"}]:
        req = command(review)
        req["review"].update(wrong)
        with pytest.raises(ValueError):
            await decide(*review, req)
    with pytest.raises(ValueError):
        await decide(*review, {**command(review), "instance": "wrong-owner"})
    assert not runs.plan_started(con, run["id"], node["id"])


async def test_reconcile_requires_current_root(review):
    con, run, node, control = review
    path = run["root_session"]
    runs.set_node(con, node["id"], status="closed")
    control.review_tools = commands.reconcile_review_tools(con, run, round=1, validate=lambda x: x, session_file=path)
    runs.record_reconcile(con, run, 1, {"summary": "plan A"}, session_file=path, tool_call_id="r1")
    request = command(review)
    runs.record_reconcile(con, run, 1, {"summary": "plan B"}, session_file=path, tool_call_id="r2")
    with pytest.raises(ValueError):
        await decide(*review, request)
    request = command(review)
    control.session.sessionManager.sessionFile = "other"
    with pytest.raises(ValueError):
        await decide(*review, request)
    assert not runs.reconcile_approved(con, run["id"], 1)
    control.session.sessionManager.sessionFile = path
    await decide(*review, request)
    assert runs.reconcile_approved(con, run["id"], 1)


@pytest.mark.parametrize("_attempt", range(10))
async def test_parallel_answers_have_one_winner(review, _attempt):
    con, run, node, _control = review
    first = command(review)
    results = await asyncio.gather(
        decide(*review, first), decide(*review, {**first, "requestId": "second"}), return_exceptions=True)
    assert sum(isinstance(answer, ValueError) for answer in results) == 1
    assert runs.plan_started(con, run["id"], node["id"])
    assert pending_review(*review) is None


async def test_reject_stops_without_approval(review):
    con, run, node, _control = review
    await decide(*review, {**command(review), "action": "reject"})
    assert runs.stop_requested(con, run["id"])
    assert not runs.plan_started(con, run["id"], node["id"])


async def test_consent_targets_latest_conclusion(review):
    con, run, node, control = review
    rid, nid = run["id"], node["id"]
    path = run["root_session"]
    control.review_tools = [commands.consent_tool(con, run, session_file=path)]
    for version in (1, 2):
        runs.write_text(con, rid, "synthesis", "A", runs.generated_path(f"synthesis-{version}.md", node_id=nid),
                        f"结论 {version}", branch_id=nid)
        runs.record_action(con, run, node, runs.dissolve_key(version),
                           {"question": "research_question", "grounds": "原先的前提不成立"},
                           session_file=path, tool_call_id=f"why-{version}")
        if version == 1:
            prior = command(review)
    assert prior["review"]["kind"] == "consent"
    with pytest.raises(ValueError):
        await decide(*review, prior)
    assert not runs.action(con, rid, nid, runs.CONSENT_KEY)
    await decide(*review, {**command(review), "action": "reject"})
    assert not runs.action(con, rid, nid, runs.CONSENT_KEY)["payload"]["agreed"]
