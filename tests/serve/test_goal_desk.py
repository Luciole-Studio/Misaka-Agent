"""Cross-component fences for the desk and the persistent goal driver."""
from contextlib import closing

import pytest

from misaka.core import goal
from misaka.core.platform import tasks
from misaka.serve import desk_store, research_store


MATERIAL = {"sourceId": "s", "sourceVersion": "a"*64, "ranges": [{"first": 3, "last": 6}]}
SCOPE = {"materials": [MATERIAL], "models": ["Q"], "mode": "standard", "tools": ["read"]}


@pytest.fixture
def board(tmp_path):
    with closing(research_store.connect(tmp_path / "workspaces.db")) as con:
        desk_store.empty_schema(con)
        g = goal.create_goal(con, "w", "概念变迁", root=tmp_path, budget_cap=8, closeout_reserve=2,
                             acceptance=["核对日期"])
        yield con, goal.confirm_authorization(con, g["id"], expected_version=1, auth_scope=SCOPE)


def test_decision_checks_frozen_material_and_model(board):
    con, g = board

    def allowed(**details):
        return goal.evaluate_decision(con, g["id"], "dispatch", {**SCOPE, **details},
                                      auth_version=g["authVersion"])["approved"]

    assert allowed()
    assert allowed(materials=[dict(MATERIAL, ranges=[{"first": 4, "last": 5}])])
    assert not allowed(materials=[dict(MATERIAL, sourceVersion="b"*64)])
    assert not allowed(materials=[dict(MATERIAL, ranges=[{"first": 2, "last": 6}])])
    assert not allowed(memberModels={"X": "Q"})
    assert not allowed(mode="deep")
    assert not allowed(externalSend=True)
    assert not allowed(cost=7)
    assert not goal.evaluate_decision(con, g["id"], "dispatch", {}, auth_version=g["authVersion"])["approved"]


def test_control_transactions_preserve_outer_rollback_and_version(board):
    con, g = board
    with pytest.raises(RuntimeError):
        with tasks.write_txn(con):
            goal.pause_goal(con, g["id"])
            raise RuntimeError("rollback")
    assert goal.get_goal(con, g["id"])["status"] == "running"
    paused = goal.pause_goal(con, g["id"])
    assert paused["version"] > g["version"]
    resumed = goal.resume_goal(con, g["id"])
    assert resumed["version"] > paused["version"]
    assert resumed["authVersion"] == g["authVersion"]


def test_desk_delivery_requires_matching_goal_and_item_coverage(board):
    con, g = board
    gid = g["id"]
    version = {"number": 1, "body": "经核对，年份为一八八三。", "sources": [{"page": 3}],
               "paragraphs": [{"text": "经核对，年份为一八八三。"}], "pending": []}
    from misaka.core.research.desk_evidence import delivery_digest
    run = {"id": "r_1", "_goalId": gid, "_goalAuthVersion":g["authVersion"],
           "workspaceId": "w", "status": "done", "versions": [version]}
    version["deliveryDigest"] = delivery_digest(run,version)
    state = {"revision": 0, "runs": [run]}

    def complete():
        return goal.complete_goal(con, gid, status="achieved", evidence_refs=["r_1:v1"], basis="已核对")

    with tasks.write_txn(con):
        con.execute("UPDATE goal_runs SET run_ids_json=? WHERE id=?", ('["r_1"]', gid))
        desk_store.save(con, "w", state)
    with pytest.raises(ValueError):
        complete()
    goal.record_progress(con, gid, kind="verification", completed_item="核对日期")
    for field, wrong in (("_goalId", "g_other"), ("status", "revoked"), ("workspaceId", "w2"),
                         ("versions", [dict(version, pending=["遗漏"])]), ("versions", []),
                         ("versions", [dict(version, body="末稿被替换。")]), ("_goalAuthVersion", None)):
        with tasks.write_txn(con):
            desk_store.save(con, "w", dict(state, runs=[{**run, field: wrong}]))
        with pytest.raises(ValueError):
            complete()
    with tasks.write_txn(con):
        desk_store.save(con, "w", state)
    assert complete()["status"] == "achieved"
