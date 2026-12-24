"""Exercise the paired service across process death. No provider or credentials are used."""
import asyncio
import os
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from misaka.core import goal_rounds
from misaka.serve import desk_model, desk_runner, desk_store, research_store
from tests.serve.test_desk import Desk, browser

GOALS = "/api/v1/goals"


async def _offline(*args, **kwargs):
    return None


def _submit(d, path=GOALS, **body):
    response = d.client.post(path, json={"requestId": uuid4().hex, **body})
    assert response.status_code in {200, 201}, response.text
    return response.json()


def _command(d, item, action, **args):
    return _submit(d, GOALS + "/" + item["id"] + "/commands",
                   action=action, expectedVersion=item["version"],
                   expectedAuthVersion=item["authVersion"], **args)


def _start(d):
    sid = d.state["sampleId"]
    _, source = desk_store.material(d.client.app.state.root, d.id, sid)
    item = _submit(d, workspaceId=d.id, objective="哪些人未登记？")
    scope = {"materials": [{"sourceId": sid, "sourceVersion": source.digest,
                            "ranges": [{"first": 1, "last": 4}]}],
             "models": ["local/test"], "mode": "standard", "tools": ["read"],
             "members": ["甲"], "memberModels": {"甲": "local/test"}}
    return _command(d, item, "confirm", authScope=scope, budgetCap=3, closeoutReserve=1)


def _wait(d, gid):
    until = time.monotonic() + 15
    while time.monotonic() < until:
        item = d.client.get(f"{GOALS}/{gid}").json()
        if item["status"] != "running":
            return item
        time.sleep(.04)
    pytest.fail(f"goal did not settle: {item}")


def _child(root, at):
    """Terminate the whole server after the actual reservation or first committed artifact."""
    desk_model.confirm = _offline
    original = desk_runner.finish_step

    async def ask(model, prompt, check, *args):
        check()
        if at == "sent":
            os._exit(81)
        return "第一位成员核对的登记户 [1:2]。"

    def finish(*args):
        result = original(*args)
        if not result and at == "settled":
            os._exit(82)
        return result

    desk_model.ask = ask
    desk_runner.finish_step = finish
    with browser(root) as client:
        d = Desk(client)
        d.do("sample")
        _start(d)
        time.sleep(15)
        raise AssertionError("the selected crash point was never reached")


@pytest.mark.parametrize("at,exit_code", [("sent", 81), ("settled", 82)])
def test_service_restart_reconciles_the_native_ledger(tmp_path, monkeypatch, at, exit_code):
    root = tmp_path / "paired"
    root.mkdir()
    child = subprocess.run([sys.executable, "-B", "-c",
                            "import runpy,sys,pathlib; runpy.run_path(sys.argv[1])['_child'](pathlib.Path(sys.argv[2]),sys.argv[3])",
                            str(Path(__file__).resolve()), str(root), at],
                           cwd=Path(desk_runner.__file__).resolve().parents[2],
                           capture_output=True, text=True, encoding="utf8", errors="replace", timeout=45, check=False)
    assert child.returncode == exit_code, child.stderr[-1800:]
    with closing(research_store.connect(root / "workspaces.db")) as db:
        gid, wid = db.execute("SELECT id,workspace_id FROM goal_runs").fetchone()
        first = desk_store.snapshot(db, wid)["runs"][0]
        rid = first["id"]
        assert first["used"] == 1 and len(first["receipts"]) == 1
        assert goal_rounds.active(db, gid)["phase"] == "admitted"
        assert first["receipts"][0]["status"] == ("reserved" if at == "sent" else "completed")
    received = []

    async def ask(model, prompt, check, *args):
        check()
        received.append(prompt)
        return "本地名册登记一百户 [1:2]。"

    monkeypatch.setattr(desk_model, "confirm", _offline)
    monkeypatch.setattr(desk_model, "ask", ask)
    for _ in range(2):
        with browser(root) as client:
            d = Desk(client, wid)
            result = _wait(d, gid)
            records = d.read()["runs"]
            assert [r["id"] for r in records] == [rid]
            if at == "sent":
                assert result["status"] == "blocked", result
                assert result["unknownReceipts"] == result["budgetSpent"] == 1
                assert records[0]["receipts"][0]["status"] == "unknown"
                assert received == []
            else:
                assert result["status"] == "bounded_closeout", result
                assert not result["blocker"]
                assert result["budgetSpent"] == 2 and len(received) == 1
                assert "第一位成员核对的登记户" in received[0]
                assert [r["kind"] for r in records[0]["receipts"]] == ["evidence", "final"]
    with closing(research_store.connect(root / "workspaces.db")) as db:
        calls = research_store.call_status(db, rid, 2)
        assert (calls["confirmed"], calls["unknown"], calls["inFlight"]) == (
            (2, 0, 0) if at == "settled" else (0, 1, 0))


@pytest.mark.parametrize("pause", [True, False], ids=["manual-pause", "service-exit"])
def test_between_steps_then_reopen_and_resume(tmp_path, monkeypatch, pause):
    root = tmp_path / "paired"
    reached = threading.Event()
    original = desk_runner.validate_plan
    received = []

    async def validate(run):
        if run.get("_sealed") and not reached.is_set():
            reached.set()
            await asyncio.sleep(30)
        return await original(run)

    async def ask(model, prompt, check, *args):
        check()
        received.append(prompt)
        return "登记户数一百 [1:2]。"

    monkeypatch.setattr(desk_model, "confirm", _offline)
    monkeypatch.setattr(desk_model, "ask", ask)
    monkeypatch.setattr(desk_runner, "validate_plan", validate)
    with browser(root) as client:
        d = Desk(client)
        d.do("sample")
        gid = _start(d)["id"]
        assert reached.wait(10)
        if pause:
            paused = _command(d, client.get(f"{GOALS}/{gid}").json(), "pause")
            assert paused["status"] == "paused"
            run = d.read()["runs"][0]
            d.do("ask",runId=run["id"],sourceId=run["sourceId"],page=1,
                 question="绕过目标的追问",by="总管",code=409)
            d.do("declineSupplement",runId=run["id"],code=409)
            d.do("proposeExtension",runId=run["id"],planVersion=run["planVersion"],
                 sourceId=run["sourceId"],page=1,question="追加研究",by="总管",code=409)
        before = d.read()["runs"][0]
        assert len(before["receipts"]) == 1 and before["receipts"][0]["status"] == "completed"
        wid = d.id
    with browser(root) as client:
        d = Desk(client, wid)
        if pause:
            paused = client.get(f"{GOALS}/{gid}").json()
            assert paused["status"] == "paused" and paused["budgetSpent"] == 1
            assert len(received) == 1
            _command(d, paused, "resume")
        result = _wait(d, gid)
        assert result["status"] == "bounded_closeout", result
        assert not result["blocker"]
        assert result["budgetSpent"] == len(received) == 2
        after = d.read()["runs"][0]
        assert after["id"] == before["id"]
        assert [r["kind"] for r in after["receipts"]] == ["evidence", "final"]

