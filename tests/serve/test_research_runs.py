"""Native board and workflow integration for desktop research."""
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from misaka.config import CFG
from misaka.core.platform import tasks
from misaka.core.research import runs, workflow
from misaka.core.research.actions import ResearchSpec, start_research
from misaka.core.research.scope import ResearchScope
from misaka.serve import research_worker


async def test_launch_uses_existing_workflow(tmp_path, monkeypatch):
    with closing(tasks.connect(CFG["db"])) as con:
        run = await start_research(ResearchSpec(
            con=con, workspace=str(tmp_path), question="比较两份县志", limits={"plan_approval": True, "max_depth": 1}))
        assert runs.root(con, run["id"])["question"] == "比较两份县志"
        assert runs.limits(run)["max_depth"] == 1
        assert runs.limits(run)["plan_approval"] is True
        assert not (tmp_path / ".git").exists()
        drive = AsyncMock(return_value={"reason": "waiting_input"})
        monkeypatch.setattr(workflow, "run", drive)
        await research_worker.drive(con, run, resume=False, text="")
        assert drive.await_args.kwargs["run_id"] == run["id"]
        assert drive.await_args.args[0] is con
        assert drive.await_args.args[1]["db"] == CFG["db"]


async def test_project_and_role_are_scoped(tmp_path):
    path = tmp_path / "run"
    path.mkdir()
    output = path / "nodes" / "node" / "cards" / "task"
    output.mkdir(parents=True)
    (path / "sources.md").write_text("source")
    (tmp_path / "secret.txt").write_text("not selected")
    (path / "alias").symlink_to(tmp_path / "secret.txt")
    ctx = SimpleNamespace(cwd=str(path))
    for scope in [ResearchScope(path), ResearchScope(path, output)]:
        async def check(name, target, scope=scope):
            return await scope.tool_call({"toolName": name, "input": {"path": str(target)}}, ctx)

        for target in ["../secret.txt", "alias", tmp_path / "secret.txt"]:
            assert (await check("read", target))["block"]
        assert not (await check("read", "sources.md") or {}).get("block")
        assert (await check("write", "sources.md"))["block"]
        for name in ("bash", "web_search", "misaka_research_start", "misaka_research_consent"):
            assert (await check(name, ""))["block"]
        denied = (await check("write", output / "result.md") or {}).get("block")
        assert bool(denied) == (scope.output is None)


async def test_managed_root_cannot_escape_selected_study(tmp_path):
    (tmp_path / "study").mkdir()
    with pytest.raises(ValueError):
        ResearchScope(tmp_path / "study", tmp_path)


@pytest.mark.parametrize("exit_kind", ["gone", "reused"])
async def test_parent_death_only_stops_its_own_driver(tmp_path, monkeypatch, exit_kind):
    import os
    import socket

    from misaka.core.platform import processes
    with closing(tasks.connect(CFG["db"])) as con:
        run = runs.create(con, workspace=tmp_path, question="parent death")
        rid = run["id"]
        lock = f"driver:{socket.gethostname()}:{os.getpid()}:1234"
        assert runs.acquire_driver(con, rid, lock)
        monkeypatch.setattr(processes, "observe_liveness", lambda *args: SimpleNamespace(exit_kind=exit_kind))
        await research_worker.watch_parent(con, rid, 101, "parent")
        assert runs.get(con, rid)["status"] == "stopping"


async def test_session_guard_refuses_an_unconfirmed_provider(tmp_path):
    scope = ResearchScope(tmp_path, model="fixture/selected")
    with pytest.raises(RuntimeError):
        await scope.session_context_prepare({"model": SimpleNamespace(provider="other", id="wrong")}, None)


def test_scoped_driver_and_role_do_not_load_implicit_dotenv(monkeypatch, tmp_path):
    from misaka.config import env
    from misaka.core.research.scope import SCOPE_ENV

    monkeypatch.setenv(SCOPE_ENV, str(tmp_path))
    monkeypatch.setattr(env, "read", lambda *args: pytest.fail("No implicit environment imports"))
    assert env.load() == []
    assert env.role_overlay(tmp_path) == {}


async def test_managed_study_cannot_be_resumed_without_its_scoped_driver(tmp_path, monkeypatch):
    from misaka.core.research.scope import SCOPE_ENV
    from misaka.serve import research_store, workspaces

    monkeypatch.delenv(SCOPE_ENV, raising=False)
    monkeypatch.setattr(workspaces, "context_for", lambda *args: "")
    folder = research_store.study_folder(tmp_path, "wid", [], "question")
    with closing(tasks.connect(CFG["db"])) as con:
        run = await start_research(ResearchSpec(con, folder, "question", {}))
        runs.set_state(con, run["id"], status="stopped")
        monkeypatch.setattr(workflow, "_drive_run", AsyncMock())
        with pytest.raises(RuntimeError, match="managed"):
            await workflow.run(con, {}, None, run_id=run["id"], resume=True)
        workflow._drive_run.assert_not_called()


async def test_no_initial_model_turn_if_parent_already_exited(monkeypatch):
    from misaka.core.platform import processes

    monkeypatch.setattr(processes, "observe_liveness", lambda *args: SimpleNamespace(exit_kind="gone"))
    monkeypatch.setattr(research_worker, "drive", AsyncMock())
    await research_worker.supervise(None, {"id": "rid"}, {
        "parentPid": 101, "parentIdentity": "dead", "resume": True, "text": "", "requestId": "r"})
    research_worker.drive.assert_not_awaited()


async def test_new_review_observes_final_model_usage_and_owner(monkeypatch):
    """The model can finish and publish an approval during the await on its owner."""
    from misaka.serve import research

    rid = "preview"
    service = SimpleNamespace(server="api", root=None, con=None, jobs={rid: True})
    state = {"driver_lock": "original", "status": "active", "used": 0}
    target = SimpleNamespace(public={"round": 1}, record={"instance": "one"},
                             identity={"kind": "plan"}, revision_failed=True)

    async def owner_reply(_con, _run):
        state["used"] += 1
        if state["used"] > 1:
            state["driver_lock"] = "new"
        return [target]

    monkeypatch.setattr(research.store, "lookup", lambda *_: ({"desk_digest": None}, state.copy()))
    monkeypatch.setattr(research.store, "graph", lambda _c, _b, run: {"budget": {"used": run["used"]}})
    monkeypatch.setattr(research.approvals, "proposals", owner_reply)
    monkeypatch.setattr(research.exports, "report_text", lambda *_: "")
    monkeypatch.setattr(research.store, "revision", lambda *_: 1)
    current, *_ = await research.Research.snapshot(service, rid)
    assert current["budget"]["used"] == 1 and current["reviews"] == [{"round": 1}]
    replaced, *_ = await research.Research.snapshot(service, rid)
    assert replaced["reviews"] == []
    assert "approve" not in replaced["allowedActions"]
