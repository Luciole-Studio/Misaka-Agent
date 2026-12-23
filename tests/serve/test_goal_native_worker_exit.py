"""Keep launch, process tracking, the native board and owner verification real."""
import asyncio
import time
from contextlib import closing

import pytest

from misaka.config import CFG
from misaka.core.research import runs
from misaka.serve import research, research_store
from tests.serve.test_desk import desk  # noqa: F401
from tests.serve.test_goal_execution import URL, control, post
from tests.serve.test_goal_native import _native_scope

# Only the worker entry point is replaced. Its process reads the same launch
# payload and can leave behind a real lease tagged with its own process ID.
_EXIT_WORKER = """
import json, os, socket, sys
from misaka.config import CFG
from misaka.core.research import runs
from misaka.serve import research_store

payload = json.load(sys.stdin)
con = research_store.connect(CFG["db"])
rid = payload["runId"]
if payload["resume"]:
    runs.set_state(con, rid, status="waiting_input", phase="clarification")
elif sys.argv[1] == "leased":
    assert runs.acquire_driver(con, rid, f"driver:{socket.gethostname()}:{os.getpid()}:test")
elif sys.argv[1] == "failed":
    con.execute("INSERT INTO desktop_research_calls VALUES (?,?,?,?,?,?,?)",
                (rid, 1, "task_1", "local/test", os.getpid(), "test", "confirmed"))
    runs.set_state(con, rid, status="failed", phase="failed")
con.close()
sys.exit(13)
"""


def _until(client, url, ready):
    end = time.monotonic() + 25
    while time.monotonic() < end:
        current = client.get(url).json()
        if ready(current):
            return current
        time.sleep(.1)
    pytest.fail(str(current))


@pytest.mark.parametrize("failure", ["unclaimed", "leased", "failed"])
def test_only_author_resume_can_recover_a_native_worker_exit(desk, monkeypatch, failure):  # noqa: F811
    client = desk.client
    scope = _native_scope(client.app.state.root, desk.id, desk.state["sampleId"])
    children = []
    spawn = asyncio.create_subprocess_exec

    async def offline_models(wid, expected=None):
        return {"model": scope["model"], "sisterModels": scope["memberModels"]}

    async def spawn_exit_worker(exe, *args, **kwargs):
        assert args == ("-m", "misaka.serve.research_worker")
        child = await spawn(exe, "-B", "-c", _EXIT_WORKER, failure, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(research, "executable_models", offline_models)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn_exit_worker)
    item = post(client, workspaceId=desk.id, objective="核对名册范围")
    control(desk, item, "confirm", authScope=scope, budgetCap=8, closeoutReserve=1)
    url = URL + "/" + item["id"]
    blocked = _until(client, url, lambda row: row["status"] == "blocked")
    rid, = blocked["runIds"]
    assert len(children) == 1 and children[0].returncode == 13
    assert blocked["budgetSpent"] == int(failure == "failed")
    with closing(research_store.connect(CFG["db"])) as con:
        run = runs.get(con, rid)
        if failure == "leased":
            # A Windows virtual environment may put a launcher between
            # the service and the actual lease-owning interpreter.
            assert runs._local_driver_pid(run["driver_lock"]) and runs.driverless(run)
        if failure == "failed":
            assert run["status"] == "failed"
    assert control(desk, blocked, "resume")["status"] == "running"
    waiting = _until(client, url, lambda row: len(children) == 2 and children[-1].returncode == 13
                     and row["nextStep"] == "请在研究图中补充说明")
    assert waiting["runIds"] == [rid] and waiting["status"] == "running"
    assert waiting["budgetSpent"] == blocked["budgetSpent"]
    assert len(desk.read()["runs"]) == 1
