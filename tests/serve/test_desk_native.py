"""Offline tests for opt-in Desk native engine creation and control."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from starlette.exceptions import HTTPException
from starlette.testclient import TestClient

from misaka.config import CFG
from misaka.core.platform import tasks
from misaka.core.research import runs
from misaka.core.research.scope import MARKER
from misaka.serve import desk_runner, research, research_store
from misaka.serve.app import ServeConfig, create_app

API = "/api/v1/workspaces"


def _browser(root: Path):
    app = create_app(ServeConfig(port=8743, root=root))
    client = TestClient(app, base_url=app.state.origin, headers={"Origin": app.state.origin})
    token = client.post("/api/pair", json={"code": app.state.auth.issue_code(desktop=True)}).json()["token"]
    client.headers["Authorization"] = "Bearer " + token
    return client


class DeskHelper:
    def __init__(self, client: TestClient, wid: str | None = None):
        self.client = client
        self.app = client.app
        self.root = client.app.state.root
        self.id = wid or client.post(API, json={"name": "原生研究"}).json()["id"]
        self.path = f"{API}/{self.id}/desk"
        self.read()

    def read(self):
        res = self.client.get(self.path)
        assert res.status_code == 200, res.text
        self.state = res.json()
        return self.state

    def message(self, action: str, **data):
        return dict(requestId=uuid4().hex, revision=self.state["revision"], action=action, **data)

    def do(self, action: str, *, code: int = 200, **data):
        res = self.client.post(self.path, json=self.message(action, **data))
        assert res.status_code == code, res.text
        if code == 200:
            self.state = res.json()
        return res.json()

    @property
    def run(self):
        return self.state["runs"][0]

    def native_plan(self, **opts):
        body = {
            "sourceId": self.state["sampleId"],
            "first": 1,
            "last": 3,
            "question": "县志中赈粮覆盖比例是多少？",
            "topic": "赈务",
            "members": ["甲", "乙"],
            "memberModels": {"甲": "local/test", "乙": "local/test"},
            "mode": "standard",
            "independent": False,
            "practice": False,
            "model": "local/test",
            "chosen": [],
            "limit": 5,
            "engine": "native",
        }
        code = opts.pop("code", 200)
        res = self.do("plan", code=code, **{**body, **opts})
        return self.run["id"] if code == 200 else res


@pytest.fixture
def native_env(tmp_path, monkeypatch):
    models = {"model": "local/test", "sisterModels": {"甲": "local/test", "乙": "local/test"}}
    launched = []
    scoped_calls = []

    async def fake_executable_models(wid, expected=None):
        if expected is not None and expected != models:
            raise HTTPException(409, "研究模型或协作者已变化")
        return {"model": models["model"], "sisterModels": dict(models["sisterModels"])}

    async def fake_launch(self, row, run, *, resume=False, text="", request_id=None):
        launched.append({
            "row": dict(row),
            "run": dict(run),
            "resume": resume,
            "text": text,
            "request_id": request_id,
        })

    async def forbid_scoped(*args, **kwargs):
        scoped_calls.append((args, kwargs))
        raise AssertionError("desk_runner.execute must never be called for engine='native'")

    monkeypatch.setattr(research, "executable_models", fake_executable_models)
    monkeypatch.setattr(research.Research, "launch", fake_launch)
    monkeypatch.setattr(desk_runner, "execute", forbid_scoped)

    with _browser(tmp_path / "service") as client:
        desk = DeskHelper(client)
        desk.do("sample")
        yield desk, models, launched, scoped_calls


def test_omitted_engine_preserves_practice_and_scoped_paths(tmp_path):
    with _browser(tmp_path / "legacy") as client:
        desk = DeskHelper(client)
        desk.do("sample")
        desk.do(
            "plan",
            sourceId=desk.state["sampleId"],
            first=1,
            last=6,
            question="全县是否九成灾户领粮？",
            topic="本地赈务",
            members=[],
            mode="standard",
            independent=False,
            practice=True,
            model="演示",
            chosen=[],
            limit=0,
        )
        assert desk.run["driver"] == "practice"
        assert "engine" not in desk.run
        assert desk.run["status"] == "planned"


def test_native_plan_rejects_incompatible_inputs_before_dispatch(native_env):
    desk, _, launched, scoped_calls = native_env
    sid = desk.state["sampleId"]

    cases = [
        ({"practice": True, "model": "演示", "limit": 0}, 400),
        ({"independent": True, "members": ["甲"]}, 400),
        ({"twoReaders": True, "independent": True, "members": ["甲", "乙"]}, 400),
        ({"differentModels": True, "twoReaders": True, "independent": True, "members": ["甲", "乙"]}, 400),
        ({"method": {"id": "m", "version": "1", "role": "甲"}}, 409),
        ({"derivedFrom": "r_deadbeef01"}, 409),
        ({"allowSupplement": False}, 409),
        ({"generationSettings": {"maxOutput": 512}}, 409),
        ({"generationSettings": {"reasoning": "high"}}, 409),
        ({"rolesGeneration": {"甲": {"maxOutput": 512}}}, 409),
        ({"limit": 0}, 400),
        ({"question": "短"}, 400),
        ({"mode": "deep", "members": ["甲"]}, 400),
        ({"model": "other/model"}, 409),
        ({"members": ["未知"]}, 409),
        ({"members": [], "memberModels": {}}, 409),
        ({"members": ["甲"], "memberModels": {"甲": "local/test"}}, 409),
        ({"members": ["甲"], "memberModels": {"甲": "other/model"}}, 409),
        ({"memberModels": {"甲": "local/test"}}, 409),
    ]
    for overrides, expected_code in cases:
        desk.native_plan(code=expected_code, **overrides)

    # Privacy-blocked material must fail before planning.
    desk.do("privacy", sourceId=sid, localOnly=True)
    desk.native_plan(code=403)
    desk.do("privacy", sourceId=sid, localOnly=False)

    # Note from an unapproved page must fail.
    desk.do("note", sourceId=sid, page=5, quote="外来流民", text="私注", question="是否入册？")
    note_id = desk.state["notes"][0]["id"]
    desk.native_plan(
        last=3,
        chosen=[{"noteId": note_id, "part": "question", "value": "是否入册？"}],
        code=403,
    )

    assert launched == []
    assert scoped_calls == []
    assert desk.read()["runs"] == []


def test_native_standard_enforces_excerpt_notes_same_id_and_graph_row(native_env):
    desk, _, launched, scoped_calls = native_env
    sid = desk.state["sampleId"]

    # Approved page note: only 'question' is chosen, private 'text' must stay excluded.
    desk.do("note", sourceId=sid, page=2, quote="在册一百户", text="私密批注A", question="选交问题A")
    note_a = desk.state["notes"][0]["id"]
    # Unapproved page note: must never appear in sources.md.
    desk.do("note", sourceId=sid, page=5, quote="外来流民", text="私密批注B", question="未选问题B")

    rid = desk.native_plan(
        first=1,
        last=3,
        limit=5,
        mode="standard",
        chosen=[{"noteId": note_a, "part": "question", "value": "选交问题A"}],
    )
    assert rid.startswith("r_")
    assert desk.run["driver"] == "native"
    assert desk.run["engine"] == "native"
    assert desk.run["planApproval"] is True
    assert desk.run["status"] == "planned"
    assert launched == []

    desk.do("approve", runId=rid)
    assert len(launched) == 1
    assert scoped_calls == []
    assert desk.run["nativeRunId"] == rid
    assert desk.run["status"] == "running"

    native_run = launched[0]["run"]
    assert native_run["id"] == rid
    assert launched[0]["resume"] is False

    # Verify isolated study folder contains ONLY approved pages and selected note part.
    folder = Path(native_run["workspace"])
    assert (folder / MARKER).is_file()
    sources_md = (folder / "sources.md").read_text(encoding="utf-8")
    assert "[1:1]" in sources_md and "[1:2]" in sources_md and "[1:3]" in sources_md
    assert "[1:4]" not in sources_md and "[1:5]" not in sources_md
    assert "外来流民" not in sources_md
    assert "选交问题A" in sources_md
    assert "私密批注A" not in sources_md
    assert "未选问题B" not in sources_md
    assert "私密批注B" not in sources_md

    # Verify research_store row registered in CFG["db"] and visible via graph API.
    with closing(research_store.connect(CFG["db"])) as con:
        row, stored = research_store.lookup(con, desk.root, rid)
        assert row["workspace_id"] == desk.id
        assert row["call_cap"] == 5
        assert json.loads(row["sources"]) == [sid]
        limits = runs.limits(stored)
        assert limits["mode"] == "standard"
        assert limits["plan_approval"] is True

    detail = desk.client.get(f"/api/v1/research/runs/{rid}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["id"] == rid
    assert detail.json()["limits"]["maxCalls"] == 5
    assert detail.json()["limits"]["mode"] == "standard"
    assert detail.json()["limits"]["planApproval"] is True

    # Scoped-only post-plan operations must fail explicitly.
    desk.do("declineSupplement", runId=rid, code=409)
    desk.do("ask", runId=rid, by="总管", page=1, question="追问", code=409)
    desk.do("close", runId=rid, code=409)


def test_native_deep_plan_approval_false_and_revision(native_env):
    desk, _, launched, scoped_calls = native_env
    first_id = desk.native_plan(
        mode="deep",
        planApproval=False,
        members=["甲", "乙"],
        memberModels={"甲": "local/test", "乙": "local/test"},
        limit=10,
    )
    second_id = desk.native_plan(
        replacesRunId=first_id,
        mode="deep",
        planApproval=False,
        members=["甲", "乙"],
        memberModels={"甲": "local/test", "乙": "local/test"},
        limit=12,
    )
    assert second_id != first_id
    assert desk.run["id"] == second_id
    assert desk.run["planVersion"] == 2
    old = next(r for r in desk.state["runs"] if r["id"] == first_id)
    assert old["status"] == "revoked"
    desk.do("approve", runId=first_id, code=409)

    desk.do("approve", runId=second_id)
    assert len(launched) == 1
    assert scoped_calls == []
    with closing(research_store.connect(CFG["db"])) as con:
        row, stored = research_store.lookup(con, desk.root, second_id)
        assert row["call_cap"] == 12
        limits = runs.limits(stored)
        assert limits["mode"] == "deep"
        assert limits["plan_approval"] is False


def test_native_model_drift_blocks_approve(native_env):
    desk, models, launched, scoped_calls = native_env
    rid = desk.native_plan()
    models["model"] = "other/changed"
    desk.do("approve", runId=rid, code=409)
    assert launched == []
    assert scoped_calls == []
    assert desk.read()["runs"][0]["status"] == "planned"


def test_native_stop_resume_revoke_and_call_cap(native_env, monkeypatch):
    desk, _, launched, scoped_calls = native_env
    rid = desk.native_plan(limit=2)
    desk.do("approve", runId=rid)
    assert len(launched) == 1

    # Stop must request stop on native store and never call scoped runner.
    desk.do("stop", runId=rid)
    assert desk.run["status"] == "stopped"
    with closing(research_store.connect(CFG["db"])) as con:
        native = runs.get(con, rid)
        assert native["stop_requested"] == 1
        assert native["status"] == "stopping"
        # Simulate native worker finished stopping cleanly.
        runs.set_state(con, rid, status="stopped", phase="stopped")

    # Resume uses native recovery.control_run -> manager.launch(..., resume=True).
    called_control = []

    async def fake_control_run(cmd):
        called_control.append(cmd.action)
        await cmd.launch(resume=True, text="")
        return {"requestId": cmd.request_id, "status": "accepted"}

    from misaka.serve import recovery

    monkeypatch.setattr(recovery, "control_run", fake_control_run)
    desk.do("resume", runId=rid)
    assert called_control == ["resume"]
    assert len(launched) == 2
    assert launched[1]["resume"] is True
    assert scoped_calls == []

    # Stop again, exhaust call cap, verify resume is rejected.
    desk.do("stop", runId=rid)
    with closing(research_store.connect(CFG["db"])) as con:
        runs.set_state(con, rid, status="stopped", phase="stopped")
        with tasks.write_txn(con):
            con.execute(
                "INSERT INTO desktop_research_calls VALUES (?,?,?,?,?,?,?)",
                (rid, 1, "t1", "local/test", 1, "id1", "confirmed"),
            )
            con.execute(
                "INSERT INTO desktop_research_calls VALUES (?,?,?,?,?,?,?)",
                (rid, 2, "t2", "local/test", 1, "id1", "confirmed"),
            )
    desk.do("resume", runId=rid, code=409)
    assert len(launched) == 2

    # Revoke marks native run revoked and withdraws sources.md.
    folder = Path(launched[0]["run"]["workspace"])
    desk.do("revoke", runId=rid)
    assert desk.run["status"] == "revoked"
    with closing(research_store.connect(CFG["db"])) as con:
        assert runs.get(con, rid)["status"] == "revoked"
    assert "撤销" in (folder / "sources.md").read_text(encoding="utf-8")
    assert scoped_calls == []


def test_native_privacy_revokes_active_native_run(native_env):
    desk, _, launched, scoped_calls = native_env
    sid = desk.state["sampleId"]
    rid = desk.native_plan()
    desk.do("approve", runId=rid)
    folder = Path(launched[0]["run"]["workspace"])

    desk.do("privacy", sourceId=sid, localOnly=True)
    assert desk.run["status"] == "revoked"
    with closing(research_store.connect(CFG["db"])) as con:
        assert runs.get(con, rid)["stop_requested"] == 1
    assert "撤销" in (folder / "sources.md").read_text(encoding="utf-8")
    assert scoped_calls == []


def test_native_launch_failure_marks_interrupted_without_fallback(native_env, monkeypatch):
    desk, _, launched, scoped_calls = native_env

    async def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(research.Research, "launch", boom)
    rid = desk.native_plan()
    res = desk.client.post(desk.path, json=desk.message("approve", runId=rid))
    assert res.status_code == 500, res.text
    refreshed = desk.read()["runs"][0]
    assert refreshed["status"] == "interrupted"
    assert refreshed["nativeRunId"] == rid
    assert scoped_calls == []
    assert launched == []


@pytest.mark.parametrize("invalidate", ["edited", "revoked"])
def test_admission_rechecked_before_send(native_env, monkeypatch, invalidate):
    from types import SimpleNamespace
    from misaka.core.research import scope

    desk, _, launched, _ = native_env
    rid = desk.native_plan()
    desk.do("approve", runId=rid)
    assert "nativeWorkspace" not in desk.run
    workspace = launched[0]["run"]["workspace"]
    monkeypatch.setenv(scope.SCOPE_ENV, workspace)
    monkeypatch.setenv(scope.RUN_ENV, rid)
    monkeypatch.setenv("MISAKA_DESKTOP_SERVICE", "1")
    call = scope.StudyCall(SimpleNamespace(provider="local", id="test"), None)
    call.reserve()
    if invalidate == "edited":
        (Path(workspace) / "sources.md").write_text("第三方修改", encoding="utf-8")
    else:
        desk.do("revoke", runId=rid)
    with pytest.raises((RuntimeError, HTTPException)):
        call.before_attempt()
    assert not call.started and call.number is None
    with closing(research_store.connect()) as con:
        assert research_store.call_status(con, rid, 5)["remaining"] == 5
    if invalidate == "edited":
        desk.do("revoke", runId=rid)
        assert (Path(workspace) / "sources.md").read_text(encoding="utf-8") == "第三方修改"
    assert desk.client.get(f"/api/v1/research/runs/{rid}").status_code == 403
