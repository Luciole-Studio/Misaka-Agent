"""Offline paired regression tests for G4 reading-to-research selection handoff."""

import json
import time
from contextlib import closing
from uuid import uuid4

import pytest
from starlette.exceptions import HTTPException

from misaka.serve import desk, desk_model, research_store
from misaka.serve import desk_store as store
from misaka.serve.desk_commands import Plan
from tests.serve.test_desk import Desk, browser


@pytest.fixture
def env(tmp_path, monkeypatch):
    prompts = []
    paragraphs = {
        "N0": "第一段说明户籍。\n\n第二段讨论赈粮。",
        "N1": "分支一独有结论。",
        "N2": "分支二兄弟节点私密对照。",
    }

    async def confirm(*a, **kw):
        return {
            "test/reader": {
                "contextWindow": 32000,
                "maxOutput": 3200,
                "levels": ["auto"],
                "researchDefault": "auto",
                "fingerprint": "a" * 64,
                "endpoint": "http://127.0.0.1:4001",
                "isLocal": True,
            }
        }

    async def ask(model, prompt, check, config):
        check()
        prompts.append(prompt)
        if "本机研究工作台" in prompt:
            return ("记载排除了外来流民 [2:5]。", 30, False, None, {})
        if "分支二" in prompt:
            body = paragraphs["N2"]
        elif "分支一" in prompt:
            body = paragraphs["N1"]
        else:
            body = paragraphs["N0"]
        return (
            json.dumps(
                {
                    "summary": f"摘要{len(prompts)}",
                    "understanding": body,
                    "quotes": [{"material": 1, "page": 5, "quote": "外来流民"}],
                    "questions": ["未选中的问题？"],
                },
                ensure_ascii=False,
            ),
            64,
            False,
            None,
            {},
        )

    monkeypatch.setattr(desk_model, "confirm", confirm)
    monkeypatch.setattr(desk_model, "ask", ask)
    with browser(tmp_path / "工作台") as c:
        d = Desk(c)
        d.do("sample")
        sid = d.state["sampleId"]
        second = c.post(
            f"/api/v1/workspaces/{d.id}/materials",
            params={"name": "附卷.txt"},
            content="附卷第一页内容。".encode(),
        ).json()["id"]
        d.do(
            "note",
            sourceId=sid,
            page=5,
            quote="外来流民",
            text="私注Q7X",
            question="未经选择的问题",
        )
        d.graph = d.path.removesuffix("desk") + "reading-graph"
        d.sid = sid
        d.second = second
        d.prompts = prompts
        d.paragraphs = paragraphs
        yield d


def _post(d, url, body, code=200):
    res = d.client.post(url, json=body)
    assert res.status_code == code, res.text
    return res.json()


def _wait_graph(d, graph):
    for _ in range(130):
        res = d.client.get(d.graph, params={"readingId": graph["id"]})
        assert res.status_code == 200, res.text
        data = res.json()
        if not data["busy"]:
            return data
        time.sleep(0.04)
    pytest.fail("reading did not finish")


def _run_step(d, graph, method="overview", node="N0", **opts):
    req = {
        "action": "preview",
        "requestId": uuid4().hex,
        "readingId": graph["id"],
        "revision": graph["revision"],
        "model": "test/reader",
        "operation": {"method": method, "nodeId": node, **opts},
    }
    preview = _post(d, d.graph, req)
    _post(d, d.graph, {**req, "action": "execute", "approval": preview["approval"]})
    after = _wait_graph(d, graph)
    assert after["operations"][0]["status"] == "completed", after["operations"][0]
    return after


def _open_graph(d, materials):
    return _post(
        d,
        d.graph,
        {
            "action": "open",
            "requestId": uuid4().hex,
            "question": "哪些人不在名册？",
            "materials": materials,
        },
    )


def _plan_body(d, state, materials=None, selections=None, **overrides):
    mats = materials or [{"sourceId": d.sid, "ranges": [{"first": 5, "last": 5}]}]
    first_mat = mats[0]
    body = {
        "action": "plan",
        "requestId": uuid4().hex,
        "revision": state["revision"],
        "sourceId": first_mat["sourceId"],
        "first": first_mat["ranges"][0]["first"],
        "last": first_mat["ranges"][-1]["last"],
        "materials": mats,
        "question": "核对户籍与赈粮依据。",
        "topic": "户籍",
        "mode": "standard",
        "members": ["甲"],
        "memberModels": {"甲": "test/reader"},
        "independent": False,
        "twoReaders": False,
        "differentModels": False,
        "practice": False,
        "model": "test/reader",
        "limit": 4,
    }
    if selections is not None:
        body["readingSelections"] = selections
    body.update(overrides)
    return body


def test_freeze_exact_paragraph_origin_numbers_isolation_and_idempotency(env):
    d = env
    graph = _open_graph(
        d,
        [
            {"sourceId": d.sid, "ranges": [{"first": 5, "last": 5}]},
            {"sourceId": d.second, "ranges": [{"first": 1, "last": 1}]},
        ],
    )
    graph = _run_step(d, graph, "overview")
    graph = _run_step(d, graph, "reconstruct", lenses=["分支一", "分支二"])

    selection = {
        "readingId": graph["id"],
        "revision": graph["revision"],
        "nodeId": "N0",
        "sectionIndex": 0,
        "value": "第二段讨论赈粮。",
    }
    # Reorder materials in the new plan so originNumbers must remap [2, 1].
    reordered = [
        {"sourceId": d.second, "ranges": [{"first": 1, "last": 1}]},
        {"sourceId": d.sid, "ranges": [{"first": 5, "last": 5}]},
    ]
    plan_req = _plan_body(d, d.state, materials=reordered, selections=[selection])
    after = _post(d, d.path, plan_req)
    run = after["runs"][0]
    assert run["readingSelections"] == [{**selection, "originNumbers": [2, 1]}]

    frozen_text = json.dumps(run["readingSelections"], ensure_ascii=False)
    for forbidden in ("第一段说明户籍。", "分支一独有结论。", "分支二兄弟节点私密对照。", "私注Q7X", "未选中的问题？"):
        assert forbidden not in frozen_text

    # Idempotent replay with identical requestId succeeds without modifying revision.
    replay = _post(d, d.path, plan_req)
    assert replay["revision"] == after["revision"]
    assert replay["runs"][0]["id"] == run["id"]

    # Same requestId with different content must be rejected with 409.
    _post(d, d.path, {**plan_req, "question": "篡改问题"}, code=409)

    d.read()
    count = len(d.prompts)
    d.do("approve", runId=run["id"], planVersion=1)
    finished = d.finish(run["id"])
    assert finished["status"] in {"limited", "done"}, finished
    research_prompts = d.prompts[count:]
    assert len(research_prompts) == 2
    for prompt in research_prompts:
        assert "第二段讨论赈粮。" in prompt and "[2, 1]" in prompt
        assert all(secret not in prompt for secret in (
            "第一段说明户籍。", "分支一独有结论。", "分支二兄弟节点私密对照。", "私注Q7X", "未选中的问题？"
        ))


def test_reject_invalid_paragraph_duplicates_and_limits(env):
    d = env
    graph = _open_graph(d, [{"sourceId": d.sid, "ranges": [{"first": 5, "last": 5}]}])
    graph = _run_step(d, graph, "overview")
    base = {
        "readingId": graph["id"],
        "revision": graph["revision"],
        "nodeId": "N0",
        "sectionIndex": 0,
        "value": "第一段说明户籍。",
    }

    # Substring, cross-paragraph, untrimmed whitespace, wrong section, unknown node.
    for bad in (
        {**base, "value": "第一段"},
        {**base, "value": "第一段说明户籍。\n\n第二段讨论赈粮。"},
        {**base, "value": " 第一段说明户籍。 "},
        {**base, "sectionIndex": 1},
    ):
        _post(d, d.path, _plan_body(d, d.state, selections=[bad]), code=409)

    _post(d, d.path, _plan_body(d, d.state, selections=[{**base, "nodeId": "N99"}]), code=404)
    _post(d, d.path, _plan_body(d, d.state, selections=[base, base]), code=400)
    _post(d, d.path, _plan_body(d, d.state, selections=[base] * 13), code=400)


def test_reject_stale_revision_busy_cross_workspace_practice_and_driver(env):
    d = env
    graph = _open_graph(d, [{"sourceId": d.sid, "ranges": [{"first": 5, "last": 5}]}])
    graph = _run_step(d, graph, "overview")
    sel = {
        "readingId": graph["id"],
        "revision": graph["revision"],
        "nodeId": "N0",
        "sectionIndex": 0,
        "value": "第一段说明户籍。",
    }

    # Stale revision.
    _post(d, d.path, _plan_body(d, d.state, selections=[{**sel, "revision": graph["revision"] + 1}]), code=409)

    # Practice disallowed.
    _post(
        d,
        d.path,
        _plan_body(d, d.state, selections=[sel], practice=True, limit=0, model="演示"),
        code=400,
    )

    # Unsupported driver disallowed.
    plan = Plan.model_validate(_plan_body(d, d.state, selections=[sel]))
    with store.transaction(d.client.app.state.root, d.id) as (db, state):
        grants = store.freeze_materials(d.client.app.state.root, d.id, state, plan)
        with pytest.raises(HTTPException) as exc:
            store.freeze_readings(
                d.client.app.state.root, d.id, state, plan, grants, db=db, driver="legacy"
            )
        assert exc.value.status_code == 400

    # Cross-workspace readingId rejected.
    other = Desk(
        d.client,
        d.client.post("/api/v1/workspaces", json={"name": "另一项目"}).json()["id"],
    )
    added = d.client.post(
        f"/api/v1/workspaces/{other.id}/materials",
        params={"name": "他处.txt"},
        content="他处内容。".encode(),
    ).json()["id"]
    _post(
        d,
        other.path,
        _plan_body(other, other.state, materials=[{"sourceId": added, "ranges": [{"first": 1, "last": 1}]}], selections=[sel]),
        code=404,
    )

    # Busy reading rejected without mutating desktop_readings.
    root = d.client.app.state.root
    with closing(research_store.connect(root / "workspaces.db")) as db:
        row = db.execute(
            "SELECT data FROM desktop_readings WHERE workspace=? AND id=?", (d.id, graph["id"])
        ).fetchone()
        raw = json.loads(row[0])
        raw["busy"] = True
        db.execute(
            "UPDATE desktop_readings SET data=? WHERE workspace=? AND id=?",
            (json.dumps(raw, ensure_ascii=False), d.id, graph["id"]),
        )
        db.commit()
    _post(d, d.path, _plan_body(d, d.state, selections=[sel]), code=409)


def test_reauthorization_coverage_layer_privacy_and_write_atomicity(env, monkeypatch):
    d = env
    graph = _open_graph(
        d,
        [
            {"sourceId": d.sid, "ranges": [{"first": 5, "last": 5}]},
            {"sourceId": d.second, "ranges": [{"first": 1, "last": 1}]},
        ],
    )
    graph = _run_step(d, graph, "overview")
    sel = {
        "readingId": graph["id"],
        "revision": graph["revision"],
        "nodeId": "N0",
        "sectionIndex": 0,
        "value": "第一段说明户籍。",
    }
    full = [
        {"sourceId": d.sid, "ranges": [{"first": 5, "last": 5}]},
        {"sourceId": d.second, "ranges": [{"first": 1, "last": 1}]},
    ]

    # Missing second material or page must fail with 403.
    _post(
        d,
        d.path,
        _plan_body(d, d.state, materials=[{"sourceId": d.sid, "ranges": [{"first": 5, "last": 5}]}], selections=[sel]),
        code=403,
    )

    # Layer digest mismatch must fail with 403.
    root = d.client.app.state.root
    with closing(research_store.connect(root / "workspaces.db")) as db:
        row = db.execute(
            "SELECT data FROM desktop_readings WHERE workspace=? AND id=?", (d.id, graph["id"])
        ).fetchone()
        original = json.loads(row[0])
        tampered = json.loads(row[0])
        tampered["materials"][0]["layers"]["5"] = "deadbeef"
        db.execute(
            "UPDATE desktop_readings SET data=? WHERE workspace=? AND id=?",
            (json.dumps(tampered, ensure_ascii=False), d.id, graph["id"]),
        )
        db.commit()
    _post(d, d.path, _plan_body(d, d.state, materials=full, selections=[sel]), code=403)
    with closing(research_store.connect(root / "workspaces.db")) as db:
        db.execute(
            "UPDATE desktop_readings SET data=? WHERE workspace=? AND id=?",
            (json.dumps(original, ensure_ascii=False), d.id, graph["id"]),
        )
        db.commit()

    # Atomic re-validation in _write catches revision bump during validate_plan.
    real_validate = desk.runner.validate_plan

    async def bump_during_validate(run):
        result = await real_validate(run)
        with closing(research_store.connect(root / "workspaces.db")) as db:
            bumped = {**original, "revision": original["revision"] + 1}
            db.execute(
                "UPDATE desktop_readings SET data=? WHERE workspace=? AND id=?",
                (json.dumps(bumped, ensure_ascii=False), d.id, graph["id"]),
            )
            db.commit()
        return result

    monkeypatch.setattr(desk.runner, "validate_plan", bump_during_validate)
    _post(d, d.path, _plan_body(d, d.state, materials=full, selections=[sel]), code=409)
    monkeypatch.setattr(desk.runner, "validate_plan", real_validate)
    with closing(research_store.connect(root / "workspaces.db")) as db:
        db.execute(
            "UPDATE desktop_readings SET data=? WHERE workspace=? AND id=?",
            (json.dumps(original, ensure_ascii=False), d.id, graph["id"]),
        )
        db.commit()

    # Valid plan succeeds, then privacy(localOnly=True) revokes and clears readingSelections.
    planned = _post(d, d.path, _plan_body(d, d.state, materials=full, selections=[sel]))
    assert planned["runs"][0]["readingSelections"]
    d.read()
    d.do("privacy", sourceId=d.second, localOnly=True)
    after_revoke = d.client.get(d.path).json()
    revoked = next(r for r in after_revoke["runs"] if r["id"] == planned["runs"][0]["id"])
    assert revoked["status"] == "revoked"
    assert "readingSelections" not in revoked
