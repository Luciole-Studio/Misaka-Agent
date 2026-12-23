"""Exercise the bounded research driver across the real browser API and native board."""
from contextlib import closing

import pytest

from misaka.core.research import desk, runs
from misaka.serve import desk_model, desk_runner, desk_store, research_store
from tests.serve.test_desk import Desk, browser

pytest_plugins = ["tests.serve.test_desk"]


def test_step5_decisions_are_separate_from_the_manuscript():
    run = {"chosen": [{"part": "question"}]}
    raw = '记录 [1:3]。\nMISAKI_DECISIONS [{"index":1,"decision":"待核","reason":"分母不详。"}]'
    body, decisions = desk.split_decisions(run, raw)
    assert body == "记录 [1:3]。"
    assert decisions == {1: {"decision": "待核", "reason": "分母不详。"}}
    assert desk.split_decisions({"chosen": []}, raw) == (body, {})
    prose = "文档里的 MISAKA_DECISIONS 一词是此处的研究对象。"
    assert desk.split_decisions(run, prose) == (prose, {})


def _plan(d, **changes):
    args = {"practice": False, "model": "local/test", "planVersion": 1, "limit": 3, "independent": True,
                "members": ["甲"], "memberModels": {"甲": "local/test"}, "topic": "制度与分类"}
    return d.plan(**{**args, **changes})


def test_joint_steps_and_independent_material_selection(tmp_path, fake_model, monkeypatch):
    root = tmp_path / "本机"
    calls = []

    async def respond(model, prompt, check):
        check()
        calls.append(prompt)
        if len(calls) == 1:
            return '{"pages":[3,5]}', 12, False
        if len(calls) == 2:
            return '流民不在登记之内 [1:5]。\nMISAKA_QUESTION {"question":"外来者另领吗？","page":5,"check":"查附表","impact":"分母不完整"}', 25, False
        return ('在册一百户中领取九十户，领取率为90% [1:2] [1:3]。流民不入领粮名册 [1:5]。\n'
                'MISAKA_DECISIONS [{"index":1,"decision":"暂不采纳","reason":"附表不载，另查账簿 [1:6]"}]'), 55, False

    monkeypatch.setattr(desk_model, "ask", respond)
    with browser(root) as client:
        d = Desk(client)
        d.do("sample")
        s = d.state["sampleId"]
        d.do("note", sourceId=s, page=2, quote="在册", text="私有标记-A")
        _plan(d, limit=2, code=400)
        rid = _plan(d, question="判断登记口径-X")
        assert d.run["planVersion"] == 1 and len(d.run["stages"]) == 3
        d.do("ask", runId=rid, by="甲", question="不应打扰独立阶段", page=2, code=409)
        d.do("ask", runId=rid, by="总管", question="再核分母-Y", page=2)
        msg = d.message("approve", runId=rid, planVersion=1)
        assert client.post(d.path, json=msg).status_code == 200
        out = d.finish(rid)
        assert out["status"] in {"done","limited"}, out
        assert len(calls) == 3 and out["used"] == 3
        assert all("私有标记" not in x for x in calls)
        assert all("口径-X" not in x and "分母-Y" not in x for x in calls[:2])
        assert "附注" in calls[1] and "一百户" not in calls[1] and "九十户" in calls[1]
        assert "分母-Y" in calls[2] and "外来者另领吗" in calls[2]
        assert out["issues"][0]["decision"] == "暂不采纳"
        assert out["inquiries"][0]["status"] == "answered"
        assert out["receipts"][1]["pages"] == [3, 5]
        assert all(r["taskId"] and r["inputChars"] > 0 for r in out["receipts"])
        assert out["nativeRunId"] == rid
        assert client.post(d.path, json=msg).status_code == 200
        assert len(calls) == 3
    with closing(research_store.connect(root / "workspaces.db")) as con:
        assert runs.get(con, rid)["status"] == "done"
        cards = runs.tasks(con, rid)
        assert len(cards) == 3 and all(t["status"] == "done" for t in cards)
        assert research_store.call_status(con, rid, 3)["confirmed"] == 3
        assert len(runs.artifacts(con, rid, kind="desk_report")) == 1


def test_disjoint_ranges_and_frozen_note_versions(tmp_path, fake_model):
    with browser(tmp_path) as client:
        d = Desk(client)
        d.do("sample")
        d.do("note", sourceId=d.state["sampleId"], page=3, quote="十月", text="A", question="B")
        note = d.state["notes"][0]
        choice = {"part": "text", "noteId": note["id"], "noteVersion": 1, "value": "A"}
        spans = [{"first": 1,"last": 2}, {"first": 4,"last": 4}]
        base = {"first": 1,"last": 4,"ranges": spans,"independent": False, "members": [], "memberModels": {},"limit": 1}
        _plan(d, chosen=[choice], code=403, **base)
        _plan(d, chosen=[dict(choice,noteVersion=2)], code=409)
        _plan(d, code=400, ranges=[{"first": 1,"last": 4},{"first": 4,"last": 6}])
        rid = _plan(d, **base)
        d.do("ask", runId=rid, by="总管", question="谁？", page=3, code=403)
        d.do("approve",runId=rid,planVersion=2,code=409)
        d.do("approve",runId=rid,planVersion=1)
        out = d.finish(rid)
        assert out["receipts"][0]["pages"] == [1,2,4]
        assert "九十户" not in fake_model[0][0][1]
        assert "流民" not in fake_model[0][0][1]


def test_unapproved_selection_fails_closed_and_is_not_retried(tmp_path, fake_model, monkeypatch):
    async def choose(model,prompt,check):
        return '{"pages":[1,5]}'
    monkeypatch.setattr(desk_model, "ask", choose)
    with browser(tmp_path) as client:
        d = Desk(client)
        d.do("sample")
        rid = _plan(d, last=4)
        d.do("approve", runId=rid)
        run = d.finish(rid)
        assert run["status"] == "interrupted"
        assert run["used"] == 1 and run["receipts"][0]["status"] == "completed"
        assert not run["canClose"]
        assert "选页" in run["error"]
        d.do("close", runId=rid,code=409)
        d.do("resume",runId=rid,code=409)


def test_read_tool_uses_one_extra_native_card_and_cannot_repeat(tmp_path, fake_model, monkeypatch):
    calls = []

    async def evidence(model, prompt, check):
        calls.append(prompt)
        return 'MISAKA_READ {"pages":[5]}' if len(calls) == 1 else "排除在册以外者 [1:5]。"

    monkeypatch.setattr(desk_model, "ask", evidence)
    with browser(tmp_path) as client:
        d = Desk(client)
        d.do("sample")
        rid = _plan(d, independent=False)
        d.do("approve", runId=rid)
        out = d.finish(rid)
        assert out["status"] in ("limited", "done")
        first, follow, final = out["receipts"]
        assert first["selectedPages"] == follow["pages"] == [5]
        assert first["pages"] == [1,2,3,4] and "外来流民" not in calls[0]
        assert "外来流民" in calls[1] and "MISAKA_READ" not in calls[1]
        assert final["kind"] == "final" and out["used"] == 3
        assert [r["stageIndex"] for r in out["receipts"]] == [0, 1, 2]


def test_invalid_read_requeues_directed_question_for_resume(tmp_path, fake_model, monkeypatch):
    prompts = []

    async def evidence(model, prompt, check):
        prompts.append(prompt)
        return ['MISAKA_READ {"pages":[6]}', "只统计在册户 [1:2]。", "定稿 [1:2]。"][len(prompts) - 1]

    monkeypatch.setattr(desk_model, "ask", evidence)
    with browser(tmp_path) as client:
        d = Desk(client)
        d.do("sample")
        rid = _plan(d, independent=False, last=5)
        d.do("ask", runId=rid, by="甲", question="请核对分母-X", page=2)
        d.do("approve", runId=rid)
        paused = d.finish(rid)
        assert paused["status"] == "interrupted" and paused["used"] == 1
        assert paused["receipts"][0]["invalid"] and "MISAKA_READ" in prompts[0]
        assert paused["inquiries"][0]["status"] == "queued"
        assert "requestId" not in paused["inquiries"][0]
        d.do("resume", runId=rid)
        completed = d.finish(rid)
        assert completed["status"] in ("done", "limited") and completed["used"] == 3
        assert ["请核对分母-X" in p for p in prompts] == [True, True, False]
        question = completed["inquiries"][0]
        assert question["status"] == "answered" and question["answer"] == "只统计在册户 [1:2]。"
        assert question["requestId"] == completed["receipts"][1]["id"] != paused["receipts"][0]["id"]


@pytest.mark.parametrize("action", ["stop", "recover", "mismatch"])
def test_resume_before_reservation_does_not_resettle_unknown(tmp_path, fake_model, monkeypatch, action):
    async def failed(*args):
        raise RuntimeError("lost response")

    async def before_reservation(*args):
        pass

    with browser(tmp_path) as client:
        d = Desk(client)
        d.do("sample")
        rid = _plan(d, independent=False, members=[], memberModels={}, limit=2)
        with monkeypatch.context() as patch:
            patch.setattr(desk_model, "ask", failed)
            d.do("approve", runId=rid)
            paused = d.finish(rid)
            receipt, = paused["receipts"]
            assert receipt["status"] == "unknown"
            patch.setattr(desk_runner, "execute", before_reservation)
            d.do("resume", runId=rid)
            if action == "mismatch":
                with desk_store.transaction(tmp_path, d.id, board=True) as (db, _):
                    db.execute("UPDATE desktop_research_calls SET status='confirmed' WHERE run_id=?", (rid,))
                d.do("stop", runId=rid, code=409)
                assert d.read()["runs"][0]["status"] == "running"
                return
            if action == "recover":
                patch.setattr(desk_store, "alive", lambda owner: False)
                assert d.read()["runs"][0]["status"] == "interrupted"
            else:
                d.do("stop", runId=rid)
                assert d.run["status"] == "stopped"
        assert d.run["receipts"] == [receipt] and d.run["used"] == 1
        with closing(research_store.connect(tmp_path / "workspaces.db")) as board:
            assert research_store.call_status(board, rid, 2) == {
                "unknown": 1, "confirmed": 0, "inFlight": 0, "remaining": 1,
            }
            assert board.execute("SELECT count(*) FROM events WHERE task_id=? AND kind='desk_call'",
                                 (receipt["taskId"],)).fetchone()[0] == 1
        d.do("resume", runId=rid)
        assert [r["status"] for r in d.finish(rid)["receipts"]] == ["unknown", "completed"]


def test_proven_preflight_failure_does_not_spend_or_drop_question(tmp_path, fake_model, monkeypatch):
    replies = []

    async def ask(model, prompt, check):
        replies.append(prompt)
        if len(replies) == 1:
            raise desk_model.Unsent()
        return "收到附加问题 [1:2]。"

    monkeypatch.setattr(desk_model, "ask", ask)
    with browser(tmp_path) as client:
        d = Desk(client)
        d.do("sample")
        rid = _plan(d, independent=False, members=[], memberModels={}, limit=1)
        d.do("ask", runId=rid, question="请列明时间", by="总管", page=2)
        d.do("approve", runId=rid)
        interrupted = d.finish(rid)
        assert interrupted["used"] == 0 and interrupted["status"] == "interrupted"
        assert interrupted["receipts"][0]["status"] == "unsent"
        assert interrupted["inquiries"][0]["status"] == "queued"
        d.do("resume", runId=rid)
        completed = d.finish(rid)
        assert completed["used"] == 1 and completed["status"] in ("done","limited")
        assert all("请列明时间" in s for s in replies)
        assert completed["receipts"][1]["stageIndex"] == 0
        first, second = completed["receipts"]
        assert first["sequence"] == second["sequence"] == 1
        assert first["taskId"] != second["taskId"]
        assert completed["inquiries"][0]["status"] == "answered"
    with closing(research_store.connect(tmp_path / "workspaces.db")) as con:
        assert research_store.call_status(con, rid, 1) == {
            "confirmed":1, "inFlight":0, "remaining":0, "unknown":0,
        }


def test_cannot_close_half_a_sealed_group(tmp_path, fake_model, monkeypatch):
    replies = []

    async def respond(model, prompt, check):
        replies.append(prompt)
        if len(replies)==1:
            return '{"pages":[1,2]}'
        if len(replies)==2:
            return "第一位-仅供封存 [1:2]"
        raise RuntimeError("missing second reader")

    monkeypatch.setattr(desk_model, "ask", respond)
    with browser(tmp_path) as client:
        d = Desk(client)
        d.do("sample")
        rid = _plan(d, members=["甲","乙"],memberModels={"甲":"local/test","乙":"local/test"},
                    twoReaders=True,limit=5)
        d.do("approve", runId=rid)
        out = d.finish(rid)
        assert out["status"] == "interrupted" and out["used"] == 3
        assert "仅供封存" not in str(out) and not out["canClose"]
        d.do("close", runId=rid, code=409)
        d.do("revoke", runId=rid)
        assert not d.run["findings"] and d.run["status"]=="revoked"


def test_empty_reply_with_usage_is_a_failed_paid_attempt(tmp_path, fake_model, monkeypatch):
    async def empty(model, prompt, check):
        raise desk_model.Incomplete(700, "模型没有返回正文。")
    monkeypatch.setattr(desk_model, "ask", empty)
    with browser(tmp_path) as client:
        d = Desk(client)
        d.do("sample")
        rid=_plan(d, independent=False, members=[], memberModels={}, limit=1)
        d.do("approve",runId=rid)
        out=d.finish(rid)
        assert out["status"]=="interrupted" and not out["versions"]
        assert out["used"]==1 and out["receipts"][0]["invalid"] and out["receipts"][0]["tokens"]==700
        assert out["receipts"][0]["status"]=="completed"
        assert out["error"]=="模型没有返回正文。"


def test_supplement_repeats_only_its_directed_question_and_empty_prose_can_recover(tmp_path, fake_model, monkeypatch):
    calls = []
    async def replies(model, prompt, check):
        calls.append(prompt)
        return ['MISAKA_READ {"pages":[5]}', "需要查证原文 [1:5]。", "report.docx", "定稿内容 [1:5]。"][len(calls)-1]

    monkeypatch.setattr(desk_model, "ask", replies)
    with browser(tmp_path) as client:
        d = Desk(client)
        d.do("sample")
        rid = _plan(d, limit=4, independent=False)
        d.do("ask", runId=rid, by="甲", question="限定范围-A", page=3)
        d.do("approve",runId=rid)
        out=d.finish(rid)
        assert "限定范围-A" in calls[1]
        assert out["status"]=="interrupted" and out["canClose"]
        assert out["inquiries"][0]["requestId"]==out["receipts"][1]["id"]
        assert out["used"]==3 and out["receipts"][-1]["invalid"]
        d.do("resume",runId=rid)
        assert d.finish(rid)["versions"][0]["body"].startswith("定稿")
        d.do("revoke",runId=rid)
        with closing(research_store.connect(tmp_path / "workspaces.db")) as board:
            assert runs.get(board,rid)["status"]=="revoked"
            assert not runs.artifacts(board,rid,kind="desk_report")
