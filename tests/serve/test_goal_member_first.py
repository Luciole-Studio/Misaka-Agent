"""Read isolation at the first native proposal, dispatch fences and the paired CLI."""
import asyncio
from contextlib import closing
from pathlib import Path

import pytest
from starlette.exceptions import HTTPException

from misaka.cli.goal import Client, describe
from misaka.core import goal
from misaka.core.platform import cards
from misaka.core.research import runs, scope
from misaka.serve import research_store
from tests.serve.test_goal_native import (
    _control,
    _native_scope,
    _post,
    _wait_until,
    goal_native_env,  # noqa: F401 - pytest fixture
)


def test_member_first_is_explicit_and_cannot_hide_every_source(goal_native_env):  # noqa: F811
    _client, root, wid, sid, *_ = goal_native_env
    grant = _native_scope(root, wid, sid)
    for ids in ([], [sid], ["absent"], [sid, sid], sid):
        with pytest.raises(ValueError):
            goal.validate_scope(dict(grant, memberFirstSourceIds=ids))
    grant["materials"].append(dict(grant["materials"][0], sourceId="extra"))
    grant["memberFirstSourceIds"] = ["extra"]
    goal.validate_scope(grant)
    del grant["engine"]
    with pytest.raises(ValueError):
        goal.validate_scope(grant)


def test_coordinator_only_opens_appendix_after_reader_delivers(tmp_path, monkeypatch):
    folder = tmp_path.resolve()
    brief = folder / "planning.md"
    brief.write_text("主卷",encoding="utf8")
    full = folder / "sources.md"
    full.write_text("主卷与附页",encoding="utf8")
    digest = research_store.excerpt_digest(folder)
    brief.write_text("被改动",encoding="utf8")
    assert digest != research_store.excerpt_digest(folder)
    visible = False
    monkeypatch.setattr(scope, "_awaiting_reader", lambda *_: not visible)
    lo = scope.ResearchScope(folder, planning_only=True)
    async def read():
        return await lo.tool_call({"toolName":"read","input":{"path":str(full)}}, {})
    assert asyncio.run(read())["updatedInput"]["path"] == str(brief)
    assert asyncio.run(lo.tool_call({"toolName":"doc_read"}, {}))["block"]
    visible = True
    assert asyncio.run(read())["updatedInput"]["path"] == str(full)


def test_native_scope_and_receipts_are_checked_at_dispatch(goal_native_env, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from misaka.core import model_controls

    client, root, wid, sid, _, launched, *_ = goal_native_env
    response = client.post(f"/api/v1/workspaces/{wid}/materials", params={"name":"补卷.txt"},
                           content="乙卷原始记录\n另有附记".encode())
    assert response.status_code in (200, 201)
    appendix = response.json()
    grant = _native_scope(root, wid, sid, memberFirstSourceIds=[appendix["id"]])
    grant["modelFingerprints"] = {"local/test": "a" * 64}
    grant["materials"].append({"sourceId": appendix["id"], "sourceVersion": appendix["sourceVersion"],
                                   "ranges": [{"first": 1, "last": 1}]})
    g = _post(client, workspaceId=wid, objective="核对名册")
    fresh = _control(client, g, "confirm", authScope=grant, budgetCap=12, closeoutReserve=2)
    _wait_until(lambda: launched)
    rid = launched[0]["run"]["id"]
    monkeypatch.setenv(scope.RUN_ENV, rid)
    with closing(research_store.connect()) as board:
        row, run = research_store.lookup(board, root, rid)
        folder = Path(run["workspace"])
        assert "乙卷原始记录" in (folder/"sources.md").read_text(encoding="utf8")
        assert "乙卷原始记录" not in (folder/"planning.md").read_text(encoding="utf8")
        assert scope._awaiting_reader(folder, None)
        assert not scope._awaiting_reader(folder, folder/"card")
        from misaka.core.research.planner import _managed_brief

        monkeypatch.setenv(scope.SCOPE_ENV, str(folder))
        prompt, balance = _managed_brief(board, run)
        assert "乙卷原始记录" not in prompt
        assert "独立查阅" in prompt
        assert 0 < balance <= 12
        research_store.check_desk_grant(row, folder, dispatch=True)
        receiver = SimpleNamespace(provider="local", id="test", binding="a" * 64)
        monkeypatch.setattr(model_controls, "capability", lambda model: {"fingerprint": model.binding})
        research_store.check_desk_grant(row, folder, dispatch=True, receiver=receiver)
        receiver.binding = "b" * 64
        with pytest.raises(HTTPException, match="接收地址"):
            research_store.check_desk_grant(row, folder, dispatch=True, receiver=receiver)
        tid = cards.create(board, str(folder), "检查补卷", "## deliverable\nx.md\n", "甲")
        runs.link_task(board, rid, tid, kind="research", node=runs.root(board, rid),
                       round=1, local_id="appendix")
        board.execute("UPDATE tasks SET status='running' WHERE id=?", (tid,))
        board.commit()
        scope._record_member_read(folder, tid, "[1:1]\n无关的页")
        board.execute("UPDATE tasks SET status='done' WHERE id=?", (tid,))
        assert scope._awaiting_reader(folder, None)
        board.execute("UPDATE tasks SET status='running' WHERE id=?", (tid,))
        lines = (folder/"sources.md").read_text(encoding="utf8").splitlines()
        start = lines.index("[2:1]") + 2
        coverage = {}
        scope._record_member_read(folder, tid, "乙卷原始记录", offset=start, coverage=coverage)
        assert not board.execute("SELECT * FROM desktop_member_reads").fetchall()
        scope._record_member_read(folder, tid, "另有附记", offset=start + 1, coverage=coverage)
        assert len(board.execute("SELECT * FROM desktop_member_reads").fetchall()) == 1
        assert scope._awaiting_reader(folder, None)
        board.execute("UPDATE tasks SET status='done' WHERE id=?", (tid,))
        assert not scope._awaiting_reader(folder, None)
        board.execute("UPDATE tasks SET generation=generation+1 WHERE id=?", (tid,))
        assert scope._awaiting_reader(folder, None)
        from misaka.core.documents.wiring import documents
        from misaka.core.wiring import ToolCollector

        monkeypatch.setenv(scope.SCOPE_ENV, str(folder))
        monkeypatch.chdir(folder)
        collector = ToolCollector()
        documents.register(collector)
        planner = scope.ResearchScope(folder, planning_only=True)
        assert not any(t.name.startswith("doc_") for t in planner.project_tools(collector.tools))
        assert asyncio.run(planner.tool_call({"toolName": "doc_read"}, None))["block"]
        member = scope.ResearchScope(folder, output=folder / tid)
        read = next(t for t in member.project_tools(collector.tools) if t.name == "doc_read")
        paged = {"doc_id": "sources.md", "pages": "4"}
        board.execute("UPDATE tasks SET status='running' WHERE id=?", (tid,))
        board.commit()
        content = asyncio.run(read.execute("member", paged, None, None, SimpleNamespace(cwd=str(folder))))
        assert "乙卷原始记录" in content["content"][0]["text"]
        asyncio.run(member.tool_result(dict(content, input=paged, toolName="doc_read")))
        assert scope._awaiting_reader(folder, None)
        board.execute("UPDATE tasks SET status='done' WHERE id=?", (tid,))
        board.commit()
        assert not scope._awaiting_reader(folder, None)
        goal.pause_goal(client.app.state.goals_con, fresh["id"], root=root)
        with pytest.raises(HTTPException, match="目标"):
            research_store.check_desk_grant(row, folder, dispatch=True)


def test_goal_research_read_is_project_scoped():
    cli = Client.__new__(Client)
    cli.workspace = "w"
    study = {"workspaceId": "w", "goalId": "g", "id": "r", "status": "done", "question": "学校史",
                 "nodes": [{"id": "node","status": "done","question": "谁创办？","cards": [],
                             "plans": [{"round": 2,"text": "核对接办收据"}]}],
                 "memberObjections": [{"by": "甲","claim": "不是初创","evidence": "交接书",
                                        "executedTaskIds": ["t2"]}],"report": "原校此前已开办。"}
    def request(path):
        if "?" in path:
            return {"currentId":"g", "goals":[{"id": "g", "authScope": {"engine":"native"},"runIds": ["r"]}]}
        return study
    cli.request = request
    text = describe(cli.execute(["graph"]))
    assert all(k in text for k in ("第 2 轮","核对接办收据","交接书","t2","原校此前已开办"))
    with pytest.raises(ValueError):
        cli.execute(["graph","other"])
    study["workspaceId"] = "other"
    with pytest.raises(ValueError):
        cli.execute(["graph"])
