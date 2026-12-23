"""Exercise the service through the paired browser, never the user's model or home."""
import asyncio
import base64
import io
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from docx import Document
from starlette.testclient import TestClient

from misaka.serve.app import ServeConfig, create_app

API = "/api/v1/workspaces"


def browser(root):
    app = create_app(ServeConfig(port=8742, root=root))
    client = TestClient(app, base_url=app.state.origin, headers={"Origin": app.state.origin})
    token = client.post("/api/pair", json={"code": app.state.auth.issue_code(desktop=True)}).json()["token"]
    client.headers["Authorization"] = "Bearer " + token
    return client


class Desk:
    def __init__(self, client, wid=None):
        self.client = client
        self.id = wid or client.post(API, json={"name": "赈务"}).json()["id"]
        self.path = f"{API}/{self.id}/desk"
        self.read()

    def read(self):
        res = self.client.get(self.path)
        assert res.status_code == 200, res.text
        self.state = res.json()
        return self.state

    def message(self, action, **data):
        return dict(requestId=uuid4().hex, revision=self.state["revision"], action=action, **data)

    def do(self, action, *, code=200, **data):
        res = self.client.post(self.path, json=self.message(action, **data))
        assert res.status_code == code, res.text
        if code == 200:
            self.state = res.json()
        return res.json()

    @property
    def run(self):
        return self.state["runs"][0]

    def plan(self, **opts):
        body = {"sourceId": self.state["sampleId"], "first": 1, "last": 6, "question": "全县是否九成灾户领粮？",
                    "topic": "本地赈务", "members": [], "mode": "standard", "independent": False,
                    "practice": True, "model": "演示", "chosen": [], "limit": 0}
        code = opts.pop("code", 200)
        self.do("plan", code=code, **{**body, **opts})
        if code != 200:
            return None
        return self.run["id"]

    def finish(self, rid):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            self.read()
            if self.run["status"] != "running":
                return self.run
            time.sleep(.03)
        pytest.fail(f"never settled: {rid}")


@pytest.fixture
def desk(tmp_path):
    with browser(tmp_path / "本机") as c:
        d = Desk(c)
        d.do("sample")
        yield d


def test_ordered_sample_notes_receipts_and_reopen(tmp_path):
    root = tmp_path / "独立项目"
    with browser(root) as c:
        d = Desk(c)
        d.do("sample")
        sid = d.state["sampleId"]
        assert sid and d.state["notes"] == []
        note = {"sourceId": sid, "page": 5, "quote": "外来流民", "text": "私注Q7X", "question": "分母包含哪些人？"}
        d.do("note", code=409, **{**note, "quote": "不存在的原句"})
        msg = d.message("note", **note)
        first = c.post(d.path, json=msg)
        assert first.status_code == 200, first.text
        assert c.post(d.path, json=msg).json() == first.json()
        assert c.post(d.path, json={**msg, "text": "修改"}).status_code == 409
        d.do("note", code=409, **note)
        saved = d.read()["notes"][0]
        question = {"part": "question", "value": saved["question"], "noteId": saved["id"]}
        rid = d.plan(chosen=[question])
        d.do("note", noteId=saved["id"], **{**note, "question": "后改的问题"})
        assert d.run["chosen"][0]["value"] == saved["question"]
        assert "私注Q7X" not in str(d.run)
        d.do("approve", runId=rid)
        run = d.finish(rid)
        assert (run["status"], run["used"], run["adopted"]) == ("done", 0, None)
        assert "[1:5]" in run["versions"][0]["body"] and "90%" in run["versions"][0]["body"]
        assert len(run["issues"]) >= 2 and all(i["reason"] for i in run["issues"])
        d.do("revise", runId=rid, version=1, body="作者保留在册 90% [1:2] [1:3]")
        d.do("revise", code=409, runId=rid, version=1, body="迟到的修改")
        d.do("adopt", runId=rid, version=2)
        d.do("reread", runId=rid, version=2)
        d.do("reread", runId=rid, version=2)
        assert len(d.state["notes"]) == 2
        assert d.state["notes"][1]["text"] == "私注Q7X"
    with browser(root) as c:
        reopened = Desk(c, d.id)
        assert reopened.run["adopted"] == 2
        assert reopened.run["versions"][1]["body"].startswith("作者")
        payload = {"version": 2, "runId": rid, "revision": reopened.state["revision"]}
        res = c.post(d.path + "/export", json=payload)
        assert res.status_code == 200, res.text
        copy = Document(io.BytesIO(base64.b64decode(res.json()["content"])))
        assert "作者保留在册" in "".join(p.text for p in copy.paragraphs)
        assert c.post(d.path + "/export", json={**payload, "revision": 0}).status_code == 409


def test_four_pages_are_a_grant_not_a_retrieval_preference(desk):
    d = desk
    d.do("note", sourceId=d.state["sampleId"], page=5, quote="流民", text="私注Q7X", question="是否入册？")
    choice = {"part": "question", "value": "是否入册？", "noteId": d.state["notes"][0]["id"]}
    d.plan(last=4, chosen=[choice], code=403)
    rid = d.plan(last=4)
    d.do("approve", runId=rid)
    run = d.finish(rid)
    assert run["status"] == "limited"
    assert all(s["page"] <= 4 for s in run["sources"])
    assert "外来流民" not in str(run) and "私注Q7X" not in str(run)
    d.do("adopt", runId=rid, version=1)
    assert d.run["adopted"] == 1 and d.run["pending"]
    d.do("revoke", runId=rid)
    assert d.run["status"] == "revoked" and not d.run["versions"]
    d.do("resume", code=409, runId=rid)


@pytest.fixture
def fake_model(monkeypatch):
    from misaka.serve import desk_model
    calls = []
    setup = SimpleNamespace(configured=True, coordinatorModel="local/test", sisters=["甲", "乙"],
                            sisterModels={"甲": "local/test", "乙": "local/test"})

    async def inspect():
        return setup

    async def ask(model, prompt, check):
        check()
        calls.append((model, prompt))
        return "在册一百户，领粮九十户 [1:2] [1:3]。注意名册口径 [1:5]。"

    monkeypatch.setattr(desk_model, "inspect_setup", inspect)
    monkeypatch.setattr(desk_model, "ask", ask)
    return calls, setup


def test_independent_prompt_and_ordinary_selection(desk, fake_model):
    d, (calls, _) = desk, fake_model
    d.do("note", sourceId=d.state["sampleId"], page=5, quote="外来流民", text="私人Q7X", question="选交问题K9")
    choice = {"part": "question", "value": "选交问题K9", "noteId": d.state["notes"][0]["id"]}
    rid = d.plan(practice=False, model="local/test", limit=6, members=["甲"], independent=True,
                 memberModels={"甲": "local/test"}, question="原假设W6", chosen=[choice])
    assert calls == [] and d.run["status"] == "planned"
    d.do("approve", runId=rid)
    run = d.finish(rid)
    assert 2 <= len(calls) == run["used"] <= 6
    assert "外来流民" in calls[0][1] and "本地赈务" in calls[0][1]
    assert "原假设W6" not in calls[0][1] and "选交问题K9" not in calls[0][1]
    assert "私人Q7X" not in str(calls)
    assert any("选交问题K9" in p for _, p in calls[1:])
    assert run["versions"]


def test_budget_and_model_change(desk, fake_model):
    d, (calls, setup) = desk, fake_model
    rid = d.plan(practice=False, model="local/test", limit=1)
    setup.coordinatorModel = "other/x"
    d.do("approve", runId=rid, code=409)
    assert not calls
    setup.coordinatorModel = "local/test"
    d.do("approve", runId=rid)
    assert d.finish(rid)["used"] == len(calls) == 1
    d.do("approve", runId=rid, code=409)
    assert len(calls) == 1


def test_revocation_discards_late_answer(desk, fake_model, monkeypatch):
    import threading

    from misaka.serve import desk_model

    started = threading.Event()

    async def slow(*_):
        started.set()
        await asyncio.sleep(2)
        return "迟到结果"

    monkeypatch.setattr(desk_model, "ask", slow)
    rid = desk.plan(practice=False, model="local/test", limit=2)
    desk.do("approve", runId=rid)
    assert started.wait(4)
    desk.read()
    desk.do("revoke", runId=rid)
    assert desk.read()["runs"][0]["status"] == "revoked"
    assert "迟到结果" not in str(desk.run)


def test_immutable_handoff_once_after_two_windows(desk, fake_model):
    d, (calls, _) = desk, fake_model
    d.do("note", sourceId=d.state["sampleId"], page=5, quote="外来流民", text="私有S", question="分母是谁？")
    note = d.state["notes"][0]
    rid = d.plan(practice=False, limit=1, model="local/test",
                 chosen=[{"noteId": note["id"], "part": "question", "value": "分母是谁？"}])
    stale = d.message("approve", runId=rid)
    d.do("note", noteId=note["id"], sourceId=d.state["sampleId"], page=5,
         quote="外来流民", text="新私有", question="新问题X")
    assert d.client.post(d.path, json=stale).status_code == 409
    once = d.message("approve", runId=rid)
    for _ in range(2):
        assert d.client.post(d.path, json=once).status_code == 200
    assert d.client.post(d.path, json={**once, "action": "stop"}).status_code == 409
    run = d.finish(rid)
    assert len(calls) == 1 and "分母是谁？" in calls[0][1]
    assert "新问题X" not in str(calls) and "私有S" not in str(calls)
    assert run["chosen"][0]["noteVersion"] == 1 and run["limits"]["max_depth"] == 0
    assert run["receipts"][0]["firstPages"] == [1, 2, 3, 4]
    assert run["receipts"][0]["pages"] == [1, 2, 3, 4, 5, 6]


def test_author_can_repair_invalid_reference_and_revoke_without_losing_work(desk, fake_model, monkeypatch):
    from misaka.serve import desk_model

    async def wrong(*args):
        return "页码错误 [1:9]"

    monkeypatch.setattr(desk_model, "ask", wrong)
    rid = desk.plan(practice=False, limit=1, model="local/test")
    desk.do("approve", runId=rid)
    assert desk.finish(rid)["status"] == "limited"
    desk.do("revise", runId=rid, version=1, body="作者核对后的判断 [1:5]")
    desk.do("adopt", runId=rid, version=2)
    desk.do("reread", runId=rid, version=2)
    derived = desk.state["notes"][0]
    desk.do("revoke", runId=rid)
    assert desk.run["archived"] == [{"number": 2, "body": "作者核对后的判断 [1:5]", "by": "作者"}]
    assert desk.run["adopted"] == 2
    assert not desk.run["sources"] and not desk.run["versions"]
    assert desk.client.post(desk.path + "/export", json={"revision": desk.state["revision"],
                                                        "runId": rid, "version": 2}).status_code == 409
    desk.plan(chosen=[{"noteId": derived["id"], "part": "text", "value": derived["text"]}], code=403)


def test_selected_question_receives_only_its_decision_and_links_back(desk, fake_model, monkeypatch):
    from misaka.serve import desk_model

    async def reply(*args):
        return ('范围只含在册户 [1:2] [1:5]。\nMISAKA_DECISIONS '
                '[{"index":1,"decision":"修订","reason":"改为在册户 [1:5]。"},'
                '{"index":4,"decision":"待核","reason":"无关条目"}]')

    monkeypatch.setattr(desk_model, "ask", reply)
    desk.do("note", sourceId=desk.state["sampleId"], page=5, quote="流民", question="如何改分母？")
    note = desk.state["notes"][0]
    rid = desk.plan(practice=False, model="local/test", limit=1, chosen=[
        {"noteId": note["id"], "part": "question", "value": "如何改分母？"}])
    desk.do("approve", runId=rid)
    run = desk.finish(rid)
    assert run["issues"] == [{"question": "如何改分母？", "decision": "修订", "reason": "改为在册户 [1:5]。"}]
    assert "MISAKA_DECISIONS" not in str(run["versions"])
    desk.do("reread", runId=rid, version=1)
    assert desk.state["notes"][0]["parentId"] == note["id"]
    assert desk.state["notes"][0]["page"] == 5


def test_stop_resume_conserves_budget_on_interrupted_turn(desk, fake_model, monkeypatch):
    import threading

    from misaka.serve import desk_model

    started = threading.Event()
    sends = []

    async def block(_ref, prompt, check):
        check()
        sends.append(prompt)
        if len(sends) == 1:
            started.set()
            await asyncio.sleep(15)
        return "补查过 [1:5]。"

    monkeypatch.setattr(desk_model, "ask", block)
    rid = desk.plan(practice=False, model="local/test", limit=2)
    desk.do("approve", runId=rid)
    assert started.wait(5)
    desk.do("stop", runId=rid)
    assert desk.read()["runs"][0]["receipts"][0]["status"] == "unknown"
    desk.do("resume", runId=rid)
    run = desk.finish(rid)
    assert run["used"] == len(sends) == 2
    assert [r["status"] for r in run["receipts"]] == ["unknown", "completed"]


def test_local_only_source_cannot_be_dispatched_or_reattached(desk, fake_model):
    from starlette.exceptions import HTTPException

    from misaka.serve.reading import context_for

    calls, _ = fake_model
    sid = desk.state["sampleId"]
    rid = desk.plan(practice=False, limit=1, model="local/test")
    desk.do("privacy", sourceId=sid, localOnly=True)
    assert desk.state["localOnly"] == [sid]
    assert desk.run["status"] == "revoked"
    desk.do("approve", runId=rid, code=409)
    desk.plan(practice=False, limit=1, model="local/test", code=403)
    with pytest.raises(HTTPException) as blocked:
        context_for(desk.client.app.state.root, desk.id, [sid], "名册")
    assert blocked.value.status_code == 403
    desk.do("note", sourceId=sid, page=5, quote="流民", text="仅供个人")
    demo = desk.plan()
    desk.do("approve", runId=demo)
    assert desk.finish(demo)["status"] == "done"
    assert not calls
    desk.do("privacy", sourceId=sid, localOnly=False)
    desk.do("approve", runId=rid, code=409)
    assert not calls
    assert desk.plan(practice=False, limit=1, model="local/test")


def test_reread_preserves_entire_grant_and_transitive_revocation(desk, fake_model):
    calls, _ = fake_model
    first = desk.plan()
    desk.do("approve", runId=first)
    desk.finish(first)
    desk.do("reread", runId=first, version=1)
    note = desk.state["notes"][0]
    assert note["page"] == 2 and "外来流民" in note["text"]
    choose = [{"noteId": note["id"], "part": "text", "value": "外来流民"}]
    desk.plan(chosen=choose, last=4, code=403)
    second = desk.plan(chosen=choose)
    desk.do("approve", runId=second)
    desk.finish(second)
    desk.do("reread", runId=second, version=1)
    latest = desk.state["notes"][0]
    third = desk.plan(practice=False, model="local/test", limit=1, chosen=[
        {"noteId": latest["id"], "part": "text", "value": latest["text"]}])
    desk.do("revoke", runId=first)
    assert all(r["status"] == "revoked" for r in desk.state["runs"])
    desk.do("approve", runId=third, code=409)
    assert not calls


async def test_no_second_transport_attempt_under_one_approval(monkeypatch):
    from misaka.ai.utils.diagnostics import recordProviderRetryEvent
    from misaka.cli import auth_overview
    from misaka.config import profiles
    from misaka.serve import desk_model

    sends = []

    def dispatch(_model, _context, options):
        options.onPayload({}, _model)
        for attempt in range(2):
            recordProviderRetryEvent(attempt=True)
            sends.append(attempt)
        raise AssertionError("unapproved fallback")

    async def auth(**_kw):
        return SimpleNamespace(runtime=SimpleNamespace(getModel=lambda *_: object(), streamSimple=dispatch))

    monkeypatch.setattr(auth_overview, "create_auth_runtime", auth)
    monkeypatch.setattr(profiles, "resolve_model_reference", lambda ref, *a, **kw: ref)
    with pytest.raises(RuntimeError, match="attempt"):
        await desk_model.ask("test/fixture", "测试", lambda: None)
    assert sends == [0]


def test_missing_decision_cannot_become_citation_or_silent_approval(desk, fake_model, monkeypatch):
    from misaka.serve import desk_model

    async def malformed(*args):
        return '正文没有依据。\nMISAKA_DECISIONS [1:2] 这段并非正文。'

    monkeypatch.setattr(desk_model, "ask", malformed)
    desk.do("note", sourceId=desk.state["sampleId"], page=5, quote="流民", question="需核对的问题")
    rid = desk.plan(practice=False, limit=1, model="local/test", chosen=[
        {"noteId": desk.state["notes"][0]["id"], "part": "question", "value": "需核对的问题"}])
    desk.do("approve", runId=rid)
    run = desk.finish(rid)
    assert run["status"] == "limited" and not run["sources"]
    assert run["versions"][0]["body"] == "正文没有依据。"
    assert any("需核对的问题" in p for p in run["pending"])
    desk.do("adopt", runId=rid, version=1)
    assert desk.run["adopted"] == 1 and desk.run["pending"] and not desk.run["sources"]
    desk.do("revise", runId=rid, version=1, body="已核对 [1:5]。", review="作者按第五页核实了条件。")
    desk.do("adopt", runId=rid, version=2)
    desk.do("revise", runId=rid, version=2, body="新一版还有问题 [1:99]")
    assert desk.run["status"] == "limited" and desk.run["adopted"] == 2
    desk.do("adopt", runId=rid, version=2)


def test_separate_first_drafts_and_partial_close(desk, fake_model, monkeypatch):
    from misaka.serve import desk_model

    sends, setup = fake_model
    options = {"practice": False, "model": "local/test", "limit": 3, "members": ["甲", "乙"],
               "independent": True, "twoReaders": True, "differentModels": True}
    desk.plan(**options, memberModels=setup.sisterModels, code=409)
    setup.sisterModels["乙"] = "local/other"

    async def read(model, prompt, check):
        check()
        sends.append((model, prompt))
        if len(sends) == 3:
            raise RuntimeError("failure after two independent reads")
        return "已封存" + model + " [1:5]"

    monkeypatch.setattr(desk_model, "ask", read)
    rid = desk.plan(**options, memberModels=setup.sisterModels)
    desk.do("approve", runId=rid)
    run = desk.finish(rid)
    assert run["status"] == "interrupted" and run["used"] == 3
    assert not run["findings"] and not run["versions"]
    assert "已封存" not in sends[1][1] and "全县是否" not in sends[1][1]
    assert "已封存local/test" in sends[2][1] and "已封存local/other" in sends[2][1]
    desk.do("resume", runId=rid, code=409)
    desk.do("close", runId=rid)
    assert desk.run["status"] == "limited" and "已封存" in desk.run["versions"][0]["body"]
    desk.do("adopt", runId=rid, version=1, code=409)
    desk.do("revise", runId=rid, version=1, body="真有其文 [1:5]")
    desk.do("adopt", runId=rid, version=2)
    assert desk.run["adopted"] == 2
    assert len(sends) == 3


def test_first_evidence_pass_keeps_four_but_final_can_check_the_appendix(desk, fake_model):
    calls, _ = fake_model
    rid = desk.plan(practice=False, model="local/test", limit=2, members=["甲"],
                    memberModels={"甲": "local/test"})
    desk.do("approve", runId=rid)
    result = desk.finish(rid)
    assert [r["pages"] for r in result["receipts"]] == [[1, 2, 3, 4], [1, 2, 3, 4, 5, 6]]
    assert "外来流民" not in calls[0][1] and "外来流民" in calls[1][1]


def test_response_length_is_a_marked_draft_not_a_finished_report(desk, fake_model, monkeypatch):
    from misaka.serve import desk_model

    async def short(*args):
        return "截断前已核对的原文 [1:3]。", 42, True

    monkeypatch.setattr(desk_model, "ask", short)
    rid = desk.plan(practice=False, limit=1, model="local/test")
    desk.do("approve", runId=rid)
    run = desk.finish(rid)
    assert run["status"] == "limited" and run["receipts"][0]["tokens"] == 42
    assert run["versions"][0]["body"].startswith("截断前") and run["versions"][0]["pending"]
    desk.do("adopt", runId=rid, version=1, code=409)
