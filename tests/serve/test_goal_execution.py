"""Drive the actual local service. Only the model boundary is replaced."""
import time
import uuid

import pytest

from misaka.serve import desk_model, desk_store
from tests.serve.test_desk import desk, fake_model  # noqa: F401 - pytest fixtures

URL = "/api/v1/goals"


def post(client, path=URL, **payload):
    data = {"requestId": uuid.uuid4().hex, **payload}
    r = client.post(path, json=data)
    assert r.status_code in (200, 201), r.text
    return r.json()


def start(desk, *, budget=4, **options):  # noqa: F811
    sid = desk.state["sampleId"]
    _, src = desk_store.material(desk.client.app.state.root, desk.id, sid)
    g = post(desk.client, workspaceId=desk.id, objective="哪些人没有登记？", **options)
    scope = {"materials":[{"sourceId":sid, "sourceVersion":src.digest, "ranges":[{"first":1,"last":4}]}],
             "tools":["read"], "models":["local/test"], "mode":"standard", "allowSupplement":True}
    return control(desk, g, "confirm", authScope=scope, budgetCap=budget, closeoutReserve=1)


def control(desk, g, action, **kwargs):  # noqa: F811
    return post(desk.client, URL+"/"+g["id"]+"/commands", action=action, expectedVersion=g["version"],
                expectedAuthVersion=g["authVersion"], **kwargs)


def wait(desk, gid):  # noqa: F811
    end = time.monotonic() + 15
    while time.monotonic() < end:
        current = desk.client.get(URL+"/"+gid).json()
        if current["status"] != "running":
            return current
        time.sleep(.05)
    pytest.fail(str(current))


def test_review_only_requires_complete_matched_evidence():
    from misaka.core.research import desk as engine
    from misaka.core.research import desk_evidence

    run = {"sourceId": "book", "sourceVersion": "v1", "practice": False, "receipts": [],
           "issues": [], "chosen": [], "versions": []}
    pages = {1: "名册登记在册一百户。", 2: "其中九十户已领粮。"}
    body = "名册登记一百户 [1:1]。\n\n九十户已领粮 [1:2]。"

    def version(text=body, **options):
        return engine.finalize(run, pages, "名册", text, complete=True, **options)["versions"][0]

    initial = version()
    assert desk_evidence.needs_only_author_review(initial)
    assert not desk_evidence.needs_only_author_review(version(body + "另有十户。"))
    assert not desk_evidence.needs_only_author_review(version("完全无关 [1:1]。"))
    conflict = version(base=initial, checks=[{
        "paragraphId": initial["paragraphs"][0]["id"], "page": 1, "quote": "在册一百户",
        "relation": "contradict", "reason": "与册外人数口径冲突。",
    }])
    assert not desk_evidence.needs_only_author_review(conflict)
    run["receipts"] = [{"truncated": True}]
    assert not desk_evidence.needs_only_author_review(version())


def test_goal_leaves_matched_citations_to_author_without_supplement(desk, fake_model, monkeypatch):  # noqa: F811
    from misaka.cli.goal import Client, describe

    calls = []

    async def ask(model, prompt, check):
        check()
        calls.append(prompt)
        return "名册记载在册一百户 [1:2]。"

    monkeypatch.setattr(desk_model, "ask", ask)
    result = wait(desk, start(desk)["id"])
    assert result["status"] == "bounded_closeout" and not result["blocker"]
    assert result["budgetSpent"] == len(calls) == len(result["runIds"]) == 1
    assert result["budgetRemaining"] > result["closeoutReserve"]
    row = desk.read()["runs"][0]
    version = row["versions"][0]
    assert row["adopted"] is None and version["pending"]
    assert "等待作者核验" not in describe(result)
    desk.do("revise", runId=row["id"], version=1, body=version["body"],
            checks=[{"paragraphId": version["paragraphs"][0]["id"], "page": 2, "quote": "在册一百户",
                         "relation": "support", "reason": "名册记载在册户。"}])
    class LocalClient(Client):
        def __init__(self):
            self.workspace = desk.id

        def request(self, path, body=None):
            response = desk.client.get(path) if body is None else desk.client.post(path, json=body)
            response.raise_for_status()
            return response.json()

    cli = LocalClient()
    done = cli.execute(["verify", row["id"], "2", "原句已核实。"])
    assert done["status"] == "achieved" and done["budgetSpent"] == len(calls) == 1
    assert done["verifiedAnswers"][0]["artifactId"] == row["id"] + ":v2"
    assert desk.read()["runs"][0]["adopted"] is None


@pytest.fixture
def counterexample(monkeypatch):
    """Exercise a known contrary passage. Ordinary citation notes never trigger rework."""
    from misaka.core.research import desk_evidence
    evidence = desk_evidence.evidence

    def checked(run, pages, label, body, **kwargs):
        parts, sources, notes = evidence(run, pages, label, body, **kwargs)
        if "有遗漏。" in body:
            sources[0]["relation"] = "contradict"
            notes.append("第 1 段 · 关键反证，后续档案的登记范围不一致。")
        return parts, sources, notes

    monkeypatch.setattr(desk_evidence, "evidence", checked)


def test_goal_revisits_gaps_preserves_boundaries_and_closes_once(desk, fake_model, monkeypatch, counterexample):  # noqa: F811
    calls = []
    async def ask(model, prompt, check):
        check()
        calls.append(prompt)
        assert "外来流民" not in prompt
        return "名册记载在册一百户 [1:2]。有遗漏。" if len(calls)==1 else "一百户仅为在册数，登记范围尚需核实 [1:2]。"
    monkeypatch.setattr(desk_model, "ask", ask)
    g = start(desk)
    result = wait(desk, g["id"])
    assert result["status"] == "bounded_closeout" and not result["blocker"], result
    assert result["budgetSpent"] == len(calls) == 2
    assert "名册记载在册一百户" in calls[1]
    assert len(result["runIds"]) == 2 and result["manuscriptVersions"]
    assert {r["id"] for r in desk.read()["runs"]} == set(result["runIds"])
    assert len(calls)==2


def test_new_source_enables_one_last_revision_without_spending_reserve(desk, fake_model, monkeypatch, counterexample):  # noqa: F811
    prompts = []
    async def ask(model, prompt, check):
        check()
        prompts.append(prompt)
        if len(prompts) == 1:
            return "名册记载在册一百户 [1:2]。有遗漏。"
        return "名册记载在册一百户 [1:2]，领粮簿载领取九十户 [1:3]。有遗漏。"
    monkeypatch.setattr(desk_model, "ask", ask)
    result = wait(desk, start(desk, budget=5)["id"])
    assert result["budgetSpent"] == len(prompts) == len(result["runIds"]) == 3
    assert "替换正文" in prompts[2] and "领取九十户" in prompts[2]
    assert result["status"] == "bounded_closeout"
    assert all(not run.get("adopted") for run in desk.read()["runs"])


def test_withdrawal_of_prior_delivery_fences_an_active_revision(desk, fake_model, monkeypatch, counterexample):  # noqa: F811
    import asyncio
    import threading
    entered = threading.Event()
    calls = []
    async def ask(model, prompt, check):
        check()
        calls.append(prompt)
        if len(calls) == 2:
            entered.set()
            await asyncio.sleep(20)
        return "名册记载在册一百户 [1:2]。有遗漏。"
    monkeypatch.setattr(desk_model, "ask", ask)
    g = start(desk)
    assert entered.wait(10)
    parent = desk.read()["runs"][-1]
    desk.do("revoke", runId=parent["id"])
    result = wait(desk, g["id"])
    assert result["status"] == "paused" and not result["authorizationActive"]
    runs = desk.read()["runs"]
    assert len(runs) == len(calls) == 2
    assert all(r["status"] == "revoked" for r in runs)
    assert "名册记载" not in runs[0].get("question", "")


def test_pause_does_not_rearm_after_unknown_request(desk, fake_model, monkeypatch):  # noqa: F811
    import asyncio
    import threading
    entered = threading.Event()
    async def ask(model, prompt, check):
        check()
        entered.set()
        await asyncio.sleep(20)
    monkeypatch.setattr(desk_model, "ask", ask)
    g = start(desk)
    assert entered.wait(8)
    active = desk.client.get(URL+"/"+g["id"]).json()
    paused = control(desk,active,"pause")
    assert paused["status"]=="paused"
    assert desk.client.post(URL+"/"+g["id"]+"/commands",json={
        "action":"resume","expectedAuthVersion":paused["authVersion"],
        "expectedVersion":paused["version"],"requestId":uuid.uuid4().hex}).status_code==409


def test_author_checks_are_bound_to_visible_edition(desk, fake_model, monkeypatch):  # noqa: F811
    async def ask(model, prompt, check):
        check()
        return "名册记载在册一百户 [1:2]。"
    monkeypatch.setattr(desk_model, "ask", ask)
    g = start(desk, budget=2, acceptance=["限定范围"], requiredAnswers=["人数"])
    current = wait(desk, g["id"])
    assert current["blocker"] == "awaiting_verification"
    row = desk.read()["runs"][0]
    assert row["goalId"]==g["id"]
    rid = row["id"]
    part = row["versions"][0]["paragraphs"][0]
    desk.do("revise",runId=rid,version=1,body=row["versions"][0]["body"],
            checks=[{"paragraphId": part["id"], "page": 2, "quote": "在册一百户",
                         "relation": "support", "reason": "第二页原文明确限定为在册户。"}])
    assert desk.run["status"]=="done",desk.run["pending"]
    first = control(desk,current,"verify",item="限定范围",runId=rid,edition=2,reason="仅指在册户。")
    assert first["pendingItems"] == ["人数"]
    done = control(desk,first,"verify",item="人数",runId=rid,edition=2,reason="登记一百户。")
    assert done["status"]=="achieved" and done["budgetSpent"]==1
    assert f"{rid}:v2" in done["manuscriptVersions"]
    assert desk.read()["runs"][0]["adopted"] is None

def test_manual_verification_closes_without_erasing_source_notes(desk, fake_model, monkeypatch):  # noqa: F811
    async def ask(model, prompt, check):
        check()
        return "名册上有一百户，不能推及全县 [1:2]。"
    monkeypatch.setattr(desk_model, "ask", ask)
    current = wait(desk, start(desk, acceptance=["登记口径"])["id"])
    run = desk.read()["runs"][0]
    assert current["blocker"] == "awaiting_verification" and run["pending"]
    current = control(desk, current, "verify", runId=run["id"], edition=1,
                      item="登记口径", reason="已核对登记范围。")
    assert current["status"] == "bounded_closeout" and not current["pendingItems"]
    assert desk.read()["runs"][0]["pending"] and run["adopted"] is None
