"""Offline /goal closeout-reserve regression tests for truncated final deliveries."""
from __future__ import annotations

import asyncio
import threading

import pytest

from misaka.serve import desk_model, desk_runner, desk_store
from tests.serve.test_goal_execution import URL, control, post, wait

pytest_plugins = ["tests.serve.test_desk"]

FIRST_BODY = "原稿，名册记载在册一百户 [1:2]。"
SECOND_BODY = "补稿，名册记载在册一百户 [1:2]。"


def _start(desk, *, budget=2, reserve=1, allow_closeout=True, members=()):
    sid = desk.state["sampleId"]
    _, src = desk_store.material(desk.client.app.state.root, desk.id, sid)
    g = post(desk.client, workspaceId=desk.id, objective="名册记载多少户？")
    scope = {
        "materials": [{"sourceId": sid, "sourceVersion": src.digest, "ranges": [{"first": 2, "last": 2}]}],
        "tools": ["read"],
        "models": ["local/test"],
        "mode": "standard",
        "members": list(members),
        "allowSupplement": False,
    }
    if allow_closeout is not None:
        scope["allowCloseout"] = allow_closeout
    return control(desk, g, "confirm", authScope=scope, budgetCap=budget, closeoutReserve=reserve)


def _reply(body=FIRST_BODY, *, truncated=True, tokens=42):
    usage = {} if tokens is None else {"reportedTotal": tokens, "reportedInput": 30, "reportedOutput": tokens - 30,
                                       "reportedCacheRead": 0, "reportedCacheWrite": 0}
    return body, tokens, truncated, "local/test", usage


@pytest.fixture
def answers(fake_model, monkeypatch):
    prompts = []

    def prepare(*replies):
        async def ask(model, prompt, check):
            check()
            prompts.append(prompt)
            reply = replies[len(prompts) - 1]
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(desk_model, "ask", ask)
        return prompts

    return prepare


@pytest.mark.parametrize("members", [(), ("甲", "乙")])
def test_confirmed_truncation_spends_reserve_once_and_preserves_original(desk, answers, members):
    evidence = [_reply(f"{member}核对九月名册在册一百户 [1:2]。", truncated=False) for member in members]
    calls = answers(*evidence, _reply(), _reply(SECOND_BODY, truncated=False, tokens=38))
    budget = 2 + len(members)
    result = wait(desk, _start(desk, budget=budget, members=members)["id"])

    assert len(calls) == result["budgetSpent"] == budget
    assert result["budgetRemaining"] == 0
    for prompt in calls:
        assert "在册一百户" in prompt
        assert "外来流民" not in prompt and "十月查领粮簿" not in prompt
    first, second = result["runIds"]
    runs = {r["id"]: r for r in desk.read()["runs"]}
    assert set(runs) == {first, second}
    assert FIRST_BODY in calls[-1]
    assert [r["by"] for r in runs[first]["receipts"]] == [*members, "总管"]
    initial = runs[first]["versions"][0]["body"]
    if members:
        # A sealed member delivery stays editable alongside the cut final.
        assert all(reply[0] in initial for reply in evidence)
        assert runs[first]["receipts"][-1]["partialText"] == FIRST_BODY
    else:
        assert initial == FIRST_BODY
    assert runs[second]["versions"][0]["body"] == FIRST_BODY + SECOND_BODY
    assert runs[first]["adopted"] is None and runs[second]["adopted"] is None
    assert runs[second]["members"] == [] and runs[second]["mode"] == "standard"
    assert len(runs[second]["receipts"]) == 1 and not runs[second]["allowSupplement"]
    for run, tokens, reason in ((runs[first], 42, "length"), (runs[second], 38, "stop")):
        receipt = run["receipts"][-1]
        assert receipt["kind"] == "final" and receipt["by"] == "总管"
        assert receipt["model"] == "local/test" and receipt["pages"] == [2]
        assert receipt["stopReason"] == reason and receipt["tokens"] == tokens
        assert receipt["status"] == "completed"


@pytest.mark.parametrize(("allow", "reserve"), [(None, 1), (False, 1), (True, 0)])
def test_no_closeout_without_opt_in_and_reserve(desk, answers, allow, reserve):
    calls = answers(_reply())
    result = wait(desk, _start(desk, reserve=reserve, allow_closeout=allow)["id"])
    assert len(calls) == result["budgetSpent"] == len(result["runIds"]) == 1
    run = desk.read()["runs"][0]
    assert run["versions"][0]["body"] == FIRST_BODY and run["adopted"] is None


@pytest.mark.parametrize("reply", [
    _reply(truncated=False),
    _reply(tokens=None),
    desk_model.Incomplete(42, "仅有推理", stop_reason="length", reasoning_only=True),
], ids=["complete", "missing-usage", "reasoning-only"])
def test_only_confirmed_truncated_prose_can_spend_the_reserve(desk, answers, reply):
    calls = answers(reply)
    result = wait(desk, _start(desk)["id"])
    assert len(calls) == result["budgetSpent"] == len(result["runIds"]) == 1


def test_timeout_unknown_receipt_does_not_resend(desk, answers):
    calls = answers(TimeoutError("request timed out"))
    result = wait(desk, _start(desk)["id"])
    assert len(calls) == result["budgetSpent"] == len(result["runIds"]) == 1
    assert result["status"] == "blocked" and result["unknownReceipts"] == 1
    assert desk.client.get(f"{URL}/{result['id']}").json()["status"] == "blocked"


def test_second_truncation_never_resends_with_spare_budget(desk, answers):
    calls = answers(_reply(), _reply(SECOND_BODY))
    result = wait(desk, _start(desk, budget=4, reserve=2)["id"])
    assert len(calls) == result["budgetSpent"] == len(result["runIds"]) == 2
    assert result["status"] != "achieved" and result["budgetRemaining"] == 2
    runs = desk.read()["runs"]
    assert all(r["adopted"] is None and r["receipts"][-1]["truncated"] for r in runs)
    assert {r["versions"][0]["body"] for r in runs} == {FIRST_BODY, FIRST_BODY + SECOND_BODY}


@pytest.mark.parametrize(("prefix", "tail"), [
    ("名册所列 [1:2] 的总户", "数为一百。"),
    ("名册 [1:2]\n\n| 地方 | 户数 |\n|---|---|\n| 安平 | 1", "00 |\n"),
    ("依据名册 [1:2] 核算。\n\n```python\nif data:\n", "    count = len(data)\n```"),
])
def test_closeout_continues_at_exact_break(desk, answers, prefix, tail):
    calls = answers(_reply(prefix), _reply(tail, truncated=False))
    result = wait(desk, _start(desk)["id"])
    assert "只输出余下正文" in calls[-1] and len(calls) == 2
    first, second = result["runIds"]
    runs = {r["id"]: r for r in desk.read()["runs"]}
    assert runs[first]["receipts"][-1]["partialText"] == prefix
    assert runs[second]["versions"][0]["body"] == prefix + tail


def test_interrupted_stream_survives_reopen_without_exposing_thought_or_decisions(
        desk, fake_model, monkeypatch):

    class Stream:
        async def __aiter__(self):
            yield {"type": "thinking_delta", "delta": "私有思考"}
            yield {"type": "text_delta", "delta": "名册记载"}
            state = desk_store.read(desk.client.app.state.root, desk.id)
            assert state["runs"][0]["receipts"][-1]["partialText"] == "名册记载"
            yield {"type": "text_delta", "delta": "一百户。\nMISAKA_DECISIONS []"}
            raise ConnectionError

    async def ask(model, prompt, check):
        check()
        await desk_model._receive(Stream())

    monkeypatch.setattr(desk_model, "ask", ask)
    result = wait(desk, _start(desk)["id"])
    assert result["unknownReceipts"] == 1 and result["budgetSpent"] == 1
    state = desk_store.read(desk.client.app.state.root, desk.id)
    run = state["runs"][0]
    assert run["receipts"][0]["partialText"] == "名册记载一百户。"
    assert not run["versions"] and run["status"] == "interrupted"
    desk.do("revoke", runId=run["id"])
    assert "partialText" not in desk.read()["runs"][0]["receipts"][0]


def test_empty_protocol_tail_never_uses_a_member_record_as_final():
    from misaka.core.goal_research import cut_final

    candidate = {"driver": "scoped", "status": "limited", "partial": True, "delivery": "partial",
                 "versions": [{"number": 1, "body": "### 甲 · 工作记录\n未公开的初读记录。"}],
                 "receipts": [{"kind": "final", "status": "completed", "stopReason": "length",
                               "truncated": True, "tokens": 42}]}
    assert cut_final(candidate) is None
    for invalid in ("", "  ", "[1:2]", "# 仅有标题"):
        candidate["receipts"][0]["partialText"] = invalid
        assert cut_final(candidate) is None


def test_pause_after_commit_can_resume_only_the_available_closeout(desk, answers, monkeypatch):
    saved, release = threading.Event(), threading.Event()
    execute = desk_runner.execute

    async def after_first(*args):
        await execute(*args)
        if not saved.is_set():
            saved.set()
            await asyncio.to_thread(release.wait, 15)

    monkeypatch.setattr(desk_runner, "execute", after_first)
    calls = answers(_reply(), _reply(SECOND_BODY, truncated=False))
    item = _start(desk)
    try:
        assert saved.wait(10)
        control(desk, item, "pause")
    finally:
        release.set()
    paused = wait(desk, item["id"])
    assert paused["status"] == "paused" and paused["budgetRemaining"] == paused["closeoutReserve"] == 1
    assert paused.get("canResumeCloseout")
    control(desk, paused, "resume")
    final = wait(desk, item["id"])
    assert final["budgetSpent"] == len(calls) == 2
    assert FIRST_BODY in calls[1]


def test_draft_before_closeout_transport_releases_unsent_reservation(desk, fake_model, monkeypatch):
    ready, release = threading.Event(), threading.Event()
    sent = []

    async def ask(model, prompt, check):
        if sent:
            ready.set()
            await asyncio.to_thread(release.wait, 15)
        check()
        sent.append(prompt)
        return _reply()

    monkeypatch.setattr(desk_model, "ask", ask)
    target = _start(desk)
    try:
        assert ready.wait(10)
        original = desk.read()["runs"][-1]
        desk.do("draft", runId=original["id"], version=1, body="私有修订 [1:2]。")
    finally:
        release.set()
    item = wait(desk, target["id"])
    assert len(sent) == item["budgetSpent"] == 1
    assert item["unknownReceipts"] == 0
    assert desk.read()["runs"][0]["receipts"][0]["status"] == "unsent"


@pytest.mark.parametrize("action", ["revoke", "draft", "revise"])
def test_intervention_after_first_delivery_prevents_resend(desk, answers, monkeypatch, action):
    # Stop at a real transaction boundary while the author intervenes through the service.
    saved, release = threading.Event(), threading.Event()
    execute = desk_runner.execute

    async def after_save(*args):
        await execute(*args)
        saved.set()
        await asyncio.to_thread(release.wait, 15)

    monkeypatch.setattr(desk_runner, "execute", after_save)
    calls = answers(_reply())
    target = _start(desk)
    try:
        assert saved.wait(10)
        first = desk.read()["runs"][0]
        assert first["versions"][0]["body"] == FIRST_BODY
        edit = {} if action == "revoke" else {"version": 1, "body": "作者另有解释 [1:2]。"}
        desk.do(action, runId=first["id"], **edit)
    finally:
        release.set()
    result = wait(desk, target["id"])
    assert len(calls) == len(result["runIds"]) == 1
    if action == "revoke":
        assert not result["authorizationActive"]
    else:
        run = desk.read()["runs"][0]
        assert (run["draft"] if action == "draft" else run["versions"][-1])["body"] == edit["body"]
