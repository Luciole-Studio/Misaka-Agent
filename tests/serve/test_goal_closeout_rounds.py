"""An optional reserve can pay for a single scoped synthesis after a settled call."""
import sqlite3
from contextlib import closing

import pytest

from misaka.core import goal, goal_rounds


GRANT = {
    "materials": [{"sourceId": "a", "sourceVersion": "v1", "ranges": [{"first": 1, "last": 2}]}],
    "models": ["member", "editor"], "model": "editor", "tools": ["read"], "mode": "deep",
    "members": ["x", "y"], "memberModels": {"x": "member", "y": "member"},
    "modelFingerprints": {"member": "b" * 64, "editor": "a" * 64},
    "allowSupplement": True, "allowCloseout": True,
}


@pytest.fixture
def con():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    goal.init(db)
    goal_rounds.init(db)
    yield db
    db.close()


def start(db, grant=GRANT, *, spent=3, reserve=1):
    item = goal.create_goal(db, "desk", "Read", budget_cap=4, closeout_reserve=reserve)
    item = goal.confirm_authorization(db, item["id"], expected_version=1, auth_scope=grant)
    goal.record_budget_charge(db, item["id"], spent)
    return item["id"]


def reserve(db, gid):
    return goal_rounds.reserve(db, gid, expected_version=2, owner_id="owner", closeout=True)


def decision(db, gid, token, *, kind="revise", closeout=True, **changes):
    details = dict(goal.closeout_scope(GRANT), cost=1, step=token)
    details.update(changes)
    return goal.evaluate_decision(db, gid, kind, details, auth_version=2, closeout=closeout)


@pytest.mark.parametrize("value", [1, "true", None, {}, []])
def test_closeout_grant_must_be_boolean(value):
    with pytest.raises(ValueError):
        goal.validate_scope(dict(GRANT, allowCloseout=value))


def test_grant_keeps_normal_dispatch_and_revision_inside_original_budget(con):
    gid = start(con, spent=0)
    assert not goal_rounds.can_closeout(con, gid, expected_version=2)
    for kind in ("dispatch", "revise"):
        assert goal.evaluate_decision(con, gid, kind, dict(GRANT, cost=3), auth_version=2)["approved"]
        assert not goal.evaluate_decision(con, gid, kind, dict(GRANT, cost=4), auth_version=2)["approved"]
    assert goal.closeout_scope(GRANT) == {
        "materials": GRANT["materials"], "mode": "standard", "models": ["editor"],
        "model": "editor", "modelFingerprints": {"editor": "a" * 64}, "members": [],
        "memberModels": {}, "allowSupplement": False, "tools": ["read"],
    }
    minimal = {k: v for k, v in GRANT.items() if k not in ("modelFingerprints", "model")}
    assert goal.closeout_scope(minimal)["model"] == "member"
    assert "modelFingerprints" not in goal.closeout_scope(minimal)


def test_only_explicit_scoped_grant_and_unspent_reserve_can_close(con):
    for grant in ({k: v for k, v in GRANT.items() if k != "allowCloseout"},
                  dict(GRANT, allowCloseout=False), dict(GRANT, engine="native")):
        with pytest.raises(ValueError):
            goal.closeout_scope(grant)
        gid = start(con, grant)
        assert not reserve(con, gid)
    assert not reserve(con, start(con, reserve=0))
    assert not reserve(con, start(con, spent=4))


def test_only_an_approved_dedicated_round_can_spend_reserve_once(con):
    gid = start(con)
    assert goal_rounds.can_closeout(con, gid, expected_version=2)
    assert not goal_rounds.can_closeout(con, gid, expected_version=1)
    assert not goal_rounds.reserve(con, gid, expected_version=2, owner_id="owner")
    token = reserve(con, gid)
    assert token and goal_rounds.active(con, gid)["closeout"]
    assert not goal_rounds.can_closeout(con, gid, expected_version=2)
    assert not goal_rounds.admit(con, token, owner_id="owner", closeout=True)
    assert not goal_rounds.admit(con, token, owner_id="owner")
    assert not decision(con, gid, token, closeout=False)["approved"]
    assert not decision(con, gid, "forged")["approved"]
    for kind in ("dispatch", "supplement", "closeout_export", "review", "reframe"):
        assert not decision(con, gid, token, kind=kind)["approved"]
    for change in ({"cost": 2}, {"cost": True}, {"members": ["x"]}, {"allowSupplement": True},
                   {"mode": "deep"}, {"materials": []}, {"model": "member"}, {"modelFingerprints": {}},
                   {"allowCloseout": True}, {"tool": "read"}, {"calls": 1}):
        assert not decision(con, gid, token, **change)["approved"]
    ok = decision(con, gid, token)
    assert ok["approved"] and not ok["deduplicated"]
    assert decision(con, gid, token)["deduplicated"]
    assert not goal_rounds.admit(con, token, owner_id="other", closeout=True)
    assert goal_rounds.admit(con, token, owner_id="owner", closeout=True)
    assert not decision(con, gid, token)["approved"]
    assert goal_rounds.finish(con, token, owner_id="owner")
    assert not reserve(con, gid)
    assert not goal_rounds.can_closeout(con, gid, expected_version=2)


@pytest.mark.parametrize("change", [
    "authorization_active=0", "version=3", "auth_version=3", "unknown_receipts=1",
    "status='stopped'", "status='paused'", "budget_spent=4", "closeout_reserve=0",
    "auth_scope_json='{}'",
])
def test_recheck_after_reservation_and_after_approval(con, change):
    gid = start(con)
    token = reserve(con, gid)
    assert decision(con, gid, token)["approved"]
    con.execute(f"UPDATE goal_runs SET {change} WHERE id=?", (gid,))
    assert not decision(con, gid, token)["approved"]
    assert not goal_rounds.admit(con, token, owner_id="owner", closeout=True)


def test_cancel_unadmitted_round_does_not_burn_the_closeout(con):
    gid = start(con, spent=2)
    ordinary = goal_rounds.reserve(con, gid, expected_version=2, owner_id="owner")
    assert ordinary and not goal_rounds.active(con, gid)["closeout"]
    assert not decision(con, gid, ordinary)["approved"]
    assert not goal_rounds.admit(con, ordinary, owner_id="owner", closeout=True)
    assert goal_rounds.finish(con, ordinary, owner_id="owner")
    token = reserve(con, gid)
    assert token and decision(con, gid, token)["approved"]
    assert not goal_rounds.admit(con, token, owner_id="owner")
    assert goal_rounds.finish(con, token, owner_id="owner")
    assert not decision(con, gid, token)["approved"]
    another = reserve(con, gid)
    assert another and another != token
    assert goal_rounds.finish(con, another, owner_id="owner", unknown=True)
    assert not reserve(con, gid)


def test_consumed_closeout_survives_restart_and_new_authorization(tmp_path):
    path = tmp_path / "workspaces.db"
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        goal.init(db)
        goal_rounds.init(db)
        gid = start(db, spent=2)
        token = reserve(db, gid)
        other = start(db, spent=2)
        assert not decision(db, other, token)["approved"]
        assert decision(db, gid, token)["approved"]
        assert goal_rounds.admit(db, token, owner_id="owner", closeout=True)
        assert goal_rounds.finish(db, token, owner_id="owner")
        db.commit()
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        goal_rounds.init(db)
        item = goal.confirm_authorization(db, gid, expected_version=2, auth_scope=GRANT, budget_cap=6)
        assert not goal_rounds.can_closeout(db, gid, expected_version=item["version"])
        assert not goal_rounds.reserve(db, gid, expected_version=item["version"], owner_id="owner", closeout=True)
        assert reserve(db, other)


def test_legacy_round_migration_is_atomic_and_keeps_ordinary_admission():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    try:
        goal.init(db)
        gid = start(db, spent=2)
        db.execute("CREATE TABLE goal_rounds(token TEXT PRIMARY KEY, goal_id TEXT, owner_id TEXT,"
                   "expected_version INTEGER, phase TEXT, created_at INTEGER, updated_at INTEGER)")
        db.execute("INSERT INTO goal_rounds VALUES('old', ?, 'owner', 2, 'reserved', 1, 1)", (gid,))
        db.commit()
        assert not goal_rounds.active(db, gid)["closeout"]
        db.execute("BEGIN IMMEDIATE")
        goal_rounds.init(db)
        assert not goal_rounds.active(db, gid)["closeout"]
        db.rollback()
        assert "closeout" not in {row[1] for row in db.execute("PRAGMA table_info(goal_rounds)")}
        goal_rounds.init(db)
        goal_rounds.init(db)
        assert not goal_rounds.admit(db, "old", owner_id="owner", closeout=True)
        assert goal_rounds.admit(db, "old", owner_id="owner")
    finally:
        db.close()
