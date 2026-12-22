"""Author operations across editions. Only the provider is replaced."""
import base64
import io
import os

import pytest
from docx import Document
from test_desk import Desk, browser

from misaka.serve import desk_model, desk_runner, desk_store

pytest_plugins = ["test_desk"]


def upload(d, text):
    result = d.client.post(f"/api/v1/workspaces/{d.id}/materials", params={"name": "县志.txt"},
                           content=text.encode())
    assert result.is_success, result.text
    return result.json()["id"]


def grant(sid, *numbers):
    return {"sourceId": sid, "ranges": [{"first": n, "last": n} for n in numbers]}


def pair(d, a, b, **kwargs):
    return d.plan(sourceId=a, first=1, last=1, materials=[grant(a, 1), grant(b, 1)], planVersion=1,
                  practice=False, model="local/test", **{"limit": 1, **kwargs})


def test_two_editions_same_filename_page_and_revoke(desk, fake_model, monkeypatch):
    d = desk
    a, b = upload(d, "河水上涨。"), upload(d, "堤岸决口。")
    calls = []

    async def ask(model, prompt, check):
        check()
        calls.append(prompt)
        return "河水上涨 [1:1]。\n\n堤岸决口 [2:1]。"

    monkeypatch.setattr(desk_model, "ask", ask)
    d.do("note", sourceId=b, page=1, quote="堤岸决口。", text="私人猜想", question="何时？")
    note = d.state["notes"][0]
    choice = {"noteId": note["id"], "noteVersion": 1, "part": "text", "value": "私人猜想"}
    rid = pair(d, a, b, chosen=[choice])
    assert not calls
    assert [s["sourceId"] for s in d.run["materials"]] == [a, b]
    d.do("approve", runId=rid)
    run = d.finish(rid)
    assert len(calls) == 1 and "[1:1] 河水上涨" in calls[0] and "[2:1] 堤岸决口" in calls[0]
    assert "私人猜想" in calls[0] and "何时" not in calls[0]
    assert [s["sourceId"] for s in run["receipts"][0]["locations"]] == [a, b]
    v1 = run["versions"][0]
    assert [r["sourceId"] for r in v1["sources"]] == [a, b]
    assert v1["links"][0]["paragraphIds"] == [v1["paragraphs"][1]["id"]]
    checks = [{"sourceId": ref["sourceId"], "paragraphId": ref["paragraphId"], "page": 1, "quote": ref["quote"],
               "relation": "support", "reason": "原句相符。"} for ref in v1["sources"]]
    d.do("revise", runId=rid, version=1, body=v1["body"], checks=[{**checks[0], "sourceId": b}], code=409)
    d.do("revise", runId=rid, version=1, body=v1["body"], checks=checks)
    d.do("adopt", runId=rid, version=2)
    res = d.client.post(d.path + "/export", json={"revision": d.state["revision"], "runId": rid, "version": 2})
    assert res.status_code == 200, res.text
    doc = Document(io.BytesIO(base64.b64decode(res.json()["content"])))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "[1:1] 县志.txt" in text and "[2:1] 县志.txt" in text and "私人猜想" not in text
    d.do("reread", runId=rid, version=2)
    back = d.state["notes"][0]
    assert back["sourceId"] == b and back["quote"] == "堤岸决口。"
    share = [{"noteId": back["id"], "part": "text", "value": back["text"]}]
    d.plan(sourceId=b, first=1, last=1, chosen=share, practice=False, model="local/test", limit=1, code=403)
    pair(d, b, a, chosen=share)
    d.do("privacy", sourceId=b, localOnly=True)
    assert all(r["status"] == "revoked" for r in d.state["runs"])
    assert d.state["runs"][1]["archived"][0]["body"] == v1["body"]
    pair(d, a, b, code=403)


def test_cold_reader_selects_exact_grants(desk, fake_model, monkeypatch):
    d = desk
    a, b = d.state["sampleId"], upload(d, "乙卷。")
    prompts = []

    async def ask(model, prompt, check):
        check()
        prompts.append(prompt)
        return ['{"pages":["2:1"]}', '乙卷 [2:1]。', '乙卷 [2:1]。'][len(prompts) - 1]

    monkeypatch.setattr(desk_model, "ask", ask)
    rid = pair(d, a, b, members=["甲"], independent=True, memberModels={"甲": "local/test"}, limit=3)
    d.do("approve", runId=rid)
    result = d.finish(rid)
    assert len(prompts) == 3 and result["used"] == 3
    assert "[2:1] 乙卷。" in prompts[1] and "光绪" not in prompts[1]
    assert "全县是否" not in prompts[0] + prompts[1]
    assert "外来流民" not in str(prompts) and "外来流民" not in str(result)
    assert result["sources"][0]["sourceId"] == b


def test_replacement_is_versioned_and_only_current_plan_can_start(desk):
    d = desk
    old = d.plan()
    new = d.plan(replacesRunId=old, question="改问分母。")
    assert d.run["planVersion"] == 2 and d.run["replacesRunId"] == old
    assert d.state["runs"][1]["replacedBy"] == new
    d.do("approve", runId=old, code=409)
    d.do("approve", runId=new, planVersion=1, code=409)
    d.do("approve", runId=new, planVersion=2)
    assert d.finish(new)["status"] == "done"
    d.plan(replacesRunId=new, code=409)


def test_dead_desktop_between_steps_can_resume_only_from_trusted_entry(tmp_path, fake_model, monkeypatch):
    calls, _ = fake_model
    root = tmp_path / "reopen"

    async def died(*args):
        return None

    with browser(root) as client:
        d = Desk(client)
        d.do("sample")
        rid = d.plan(practice=False, model="local/test", limit=1)
        with monkeypatch.context() as m:
            m.setattr(desk_runner, "execute", died)
            m.setattr(desk_store, "worker_identity", lambda: [os.getpid(), 0.0])
            d.do("approve", runId=rid)
        wid = d.id
    with browser(root) as client:
        d = Desk(client, wid)
        assert d.run["canResumeOnOpen"] and not calls
        owner = client.headers["Authorization"]
        code = client.app.state.auth.issue_code()
        other = client.post("/api/pair", json={"code": code}).json()["token"]
        client.headers["Authorization"] = "Bearer " + other
        d.read()
        assert not d.run["canResumeOnOpen"] and not calls
        d.do("resumeOnOpen", runId=rid, planVersion=1, code=409)
        client.headers["Authorization"] = owner
        d.read()
        assert d.run["canResumeOnOpen"] and not calls
        d.do("resumeOnOpen", runId=rid, planVersion=1)
        assert d.finish(rid)["used"] == 1 and len(calls) == 1
        d.do("resumeOnOpen", runId=rid, planVersion=1, code=409)


@pytest.mark.parametrize("update", [
    {"status": "stopped"}, {"status": "planned"}, {"_lostOwner": False}, {"_approvedVersion": 2},
    {"_attempt": "working"}, {"_owner": [100, 1]}, {"_lease": "busy"}, {"limit": 0},
    {"receipts": [{"status": "unknown"}]}, {"receipts": [{"status": "reserved"}]},
    {"_approvedEntry": None}, {"_approvedEntry": "browser/abc"}, {"planVersion": None},
])
def test_on_open_does_not_restart_unowned_or_uncertain_work(update):
    run = {"status": "interrupted", "_lostOwner": True, "nativeRunId": "r_a", "_approvedEntry": "desktop",
           "_approvedVersion": 1, "planVersion": 1, "limit": 1, "used": 0, "_sealed": [], "stages": [{}],
           "receipts": []}
    assert desk_store.can_reopen(run, "desktop")
    assert not desk_store.can_reopen({**run, **update}, "desktop")


def test_stale_text_layer_invalidates_plan(desk, fake_model):
    import json

    calls, _ = fake_model
    d = desk
    sid = d.state["sampleId"]
    rid = pair(d, sid, upload(d, "乙卷。"))
    with desk_store.transaction(d.client.app.state.root, d.id) as (db, _):
        data = json.loads(db.execute("SELECT record FROM sources WHERE id=?", (sid,)).fetchone()[0])
        data["unindexed"][0] = "新文字层"
        db.execute("UPDATE sources SET record=? WHERE id=?", (json.dumps(data), sid))
    d.do("approve", runId=rid, code=409)
    assert not calls


def test_conflicting_ranges_and_cross_source_permissions(desk, fake_model):
    calls, _ = fake_model
    d = desk
    a = d.state["sampleId"]
    b = upload(d, "乙卷。")
    pair(d, a, a, code=400)
    d.plan(materials=[grant(a, 1), grant(b, 1)], first=1, last=1, code=400)
    d.plan(materials=[grant(a, 1), grant(b, 1)], first=1, last=2, code=400)
    d.plan(materials=[grant(a, 1), grant(b, 1, 1)], first=1, last=1, practice=False,
           limit=1, model="local/test", code=400)
    rid = pair(d, a, b)
    d.do("ask", runId=rid, page=1, by="总管", question="问的是哪本？", code=403)
    d.do("ask", runId=rid, sourceId=b, page=1, by="总管", question="哪本？")
    d.do("approve", runId=rid)
    assert d.finish(rid)["status"] == "limited"
    assert len(calls) == 1 and '"材料": 2, "页": 1' in calls[0][1]


def test_lookup_marker_in_material_cannot_spend_final_call(desk, fake_model, monkeypatch):
    d = desk
    sid = upload(d, '关于术语 MISAKA_READ 的说明。')
    prompts = []

    async def ask(model, prompt, check):
        check()
        prompts.append(prompt)
        return 'MISAKA_READ {"pages":[1]}'

    monkeypatch.setattr(desk_model, "ask", ask)
    rid = d.plan(sourceId=sid, first=1, last=1, members=["甲"], memberModels={"甲": "local/test"},
                 practice=False, model="local/test", limit=2)
    d.do("approve", runId=rid)
    run = d.finish(rid)
    assert run["status"] == "interrupted" and len(prompts) == 1
    assert run["receipts"][0]["invalid"] and "directoryPages" not in run["receipts"][0]
    assert len(run["stages"]) == 2 and run["used"] == 1


def test_long_duplicate_findings_keep_dissent_and_separate_authorship():
    from misaka.core.research.desk import reading_input

    finding = "多数登记者已领取。" * 500 + "\n但外来流民不在分母内。"
    rows = [{"kind": "evidence", "by": who, "text": finding} for who in ("雨", "林")]
    prompt, _ = reading_input({"chosen": [], "question": "名册包括哪些人？"}, {"kind": "final"},
                              {1: "名册"}, rows)
    assert prompt.count("但外来流民不在分母内。") == 1
    assert "雨" in prompt and "林" in prompt and "略" in prompt
    assert len(prompt) < 3400


def test_author_declines_optional_lookup_while_member_is_selecting(desk, fake_model, monkeypatch):
    import asyncio
    import threading

    entered, decided = threading.Event(), threading.Event()
    calls = []

    async def ask(model, prompt, check):
        check()
        calls.append(prompt)
        if len(calls) == 1:
            entered.set()
            assert await asyncio.to_thread(decided.wait, 8)
            return 'MISAKA_READ {"pages":[5]}'
        return "在册户领取九成 [1:2] [1:3]。"

    monkeypatch.setattr(desk_model, "ask", ask)
    rid = desk.plan(members=["甲"], memberModels={"甲": "local/test"}, practice=False,
                    model="local/test", limit=3, planVersion=1)
    desk.do("approve", runId=rid)
    try:
        assert entered.wait(8)
        desk.read()
        assert "directoryPages" in desk.run["receipts"][0]
        desk.do("declineSupplement", runId=rid)
    finally:
        decided.set()
    run = desk.finish(rid)
    assert run["status"] in ("limited", "done")
    assert run["receipts"][0]["supplementDeclined"]
    assert not run["allowSupplement"] and run["used"] == len(calls) == 2
    assert run["versions"]


def test_handoff_retains_previous_evidence_window_and_trailing_qualification():
    from misaka.core.research.desk import reading_input

    body = "登记记录。" * 330 + "分母只含在册户。" + "另页有记载。" * 310 + "附注指明外来户未纳入。"
    assert 1260 < body.index("分母") < 2600
    rows = [{"kind": "evidence", "by": "甲", "text": body}]
    prompt, _ = reading_input({"chosen": [], "question": "分母是什么？"}, {"kind": "final"}, {1: "名册"}, rows)
    assert body[:2600] in prompt
    assert "附注指明外来户未纳入。" in prompt
    assert "中段略" in prompt


def test_two_ordinary_readers_investigate_different_questions_without_peer_drafts():
    from misaka.core.research import desk
    stages = desk.stages("standard", ["甲", "乙", "丙"], True)
    run = {"stages": stages, "chosen": [], "topic": "乡学", "question": "捐资能证明动机吗？"}
    pages = {1: "某年新设乡学。"}
    prior = [{"kind": "cold", "by": "甲", "text": "隔离意见"}]
    cold, first, second = [desk.reading_input(run, step, pages, prior)[0] for step in stages[:3]]
    assert "直接证据" in first and "竞争性解释" in second
    assert all("隔离意见" not in p for p in (cold, first, second))
    assert run["question"] not in cold
    assert "直接证据" not in cold and "竞争性解释" not in cold
    assert all(pages[1] in p for p in (first, second))
