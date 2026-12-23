from types import SimpleNamespace

import pytest

from misaka.serve import desk_model, generation

pytest_plugins = ["tests.serve.test_desk"]


def test_distinct_stage_controls_and_legacy_fallback():
    caps = {"contextWindow": 65536, "maxOutput": 8192, "researchDefault":"auto",
            "levels": ["low"], "endpoint":"local", "fingerprint":"v1"}
    stages = [{"kind": k, "by": "总管"} for k in ("counter", "draft", "final")]
    run = {"model":"test", "members":[], "memberModels":{}, "stages": stages}
    prefs = SimpleNamespace(generationSettings={}, rolesGeneration={}, allowedLocalModel=None,
                            stageGeneration={"draft":{"maxOutput":2000}, "final":{"reasoning":"low", "maxOutput":4000}})
    options = generation.plan_options(run, prefs, {"test": caps})
    run["generationResolved"] = options
    assert generation.config_for(run, stages[2]) == options["总管"]
    run["generationByStage"] = generation.phase_options(run, prefs, {"test": caps}, options)
    assert [generation.config_for(run, s)["maxOutput"] for s in stages] == [2800, 2000, 4000]


@pytest.mark.parametrize("failure", ["review","final"])
def test_empty_response_rescues_prior_draft_without_resending(desk, fake_model, monkeypatch, failure):
    calls = []
    draft = "名册只载明在册一百户 [1:2]，并未给出全县人数。"
    async def ask(model, prompt, check):
        check()
        calls.append(prompt)
        if len(calls) == (4 if failure == "review" else 5):
            raise desk_model.Incomplete(3500, "未返回正文", stop_reason="length",
                                        usage={"reportedReasoning":3000}, reasoning_only=True)
        return draft if len(calls) == 3 else "名册中有一百户 [1:2]。"
    monkeypatch.setattr(desk_model, "ask", ask)
    rid = desk.plan(practice=False, model="local/test", mode="deep", planVersion=1, limit=5,
                    members=["甲","乙"], memberModels={"甲":"local/test","乙":"local/test"})
    desk.do("approve", runId=rid)
    run = desk.finish(rid)
    assert run["status"] == "limited" and run["partial"] and run["adopted"] is None
    assert run["versions"][0]["body"] == draft and run["versions"][0]["by"] == "阶段稿"
    assert run["receipts"][-1]["reasoningOnly"] and run["receipts"][-1]["tokens"] == 3500
    assert run["used"] == len(calls) and run["pending"]
    assert desk.read()["runs"][0]["delivery"] == "partial"
    assert run["incompleteFirst"]
    desk.do("revise", runId=rid, version=1, body="作者已补齐登记范围。名册只载明在册一百户 [1:2]。")
    desk.do("adopt", runId=rid, version=2)
    assert desk.read()["runs"][0]["adopted"] == 2


def test_complete_final_after_member_cutoff_can_be_adopted(desk, fake_model, monkeypatch):
    calls = []

    async def ask(model, prompt, check):
        check()
        calls.append(prompt)
        return "名册只载明在册一百户 [1:2]。", 105, len(calls) == 1

    monkeypatch.setattr(desk_model, "ask", ask)
    rid = desk.plan(practice=False, model="local/test", mode="standard", planVersion=1, limit=2,
                    members=["甲"], memberModels={"甲": "local/test"})
    desk.do("approve", runId=rid)
    run = desk.finish(rid)
    assert run["receipts"][0]["truncated"] and run["receipts"][-1]["stopReason"] == "stop"
    assert not run["incompleteFirst"]
    desk.do("adopt", runId=rid, version=1)
    adopted = desk.read()["runs"][0]
    assert adopted["adopted"] == 1 and adopted["pending"] == run["pending"]
    assert len(calls) == 2


@pytest.mark.parametrize("fragment,truncated", [("[1:2]", False), ("在册一百户，尚未", True)])
def test_unusable_final_preserves_sealed_draft_without_resubmission(desk, fake_model, monkeypatch,
                                                                    fragment, truncated):
    prompts = []
    draft = "名册记载在册一百户 [1:2]。"

    async def ask(model, prompt, check):
        check()
        prompts.append(prompt)
        if len(prompts) == 5:
            return fragment, 120, truncated
        return draft

    monkeypatch.setattr(desk_model, "ask", ask)
    rid = desk.plan(practice=False, model="local/test", mode="deep", planVersion=1, limit=5,
                    members=["甲", "乙"], memberModels={"甲": "local/test", "乙": "local/test"})
    desk.do("approve", runId=rid)
    run = desk.finish(rid)
    assert run["status"] == "limited" and run["partial"]
    assert len(prompts) == run["used"] == 5
    assert run["versions"][0]["body"] == draft and run["versions"][0]["by"] == "阶段稿"
    assert run["adopted"] is None
    if truncated:
        assert run["receipts"][-1]["partialText"] == fragment
    else:
        assert run["receipts"][-1]["invalid"]
    desk.do("revoke", runId=rid)
    revoked = desk.read()["runs"][0]
    assert revoked["used"] == 5 and not revoked["versions"]
    assert "partialText" not in revoked["receipts"][-1]


def test_metered_failed_turn_retains_actual_usage_and_visible_status(desk, fake_model, monkeypatch):
    calls = []
    async def ask(model, prompt, check):
        check()
        calls.append(prompt)
        if len(calls) == 5:
            raise desk_model.Incomplete(28, "中断", stop_reason="error",
                                        usage={"reportedTotal": 28}, visible_empty=False)
        return "名册登记在册一百户 [1:2]。"
    monkeypatch.setattr(desk_model, "ask", ask)
    rid = desk.plan(practice=False, model="local/test", mode="deep", planVersion=1, limit=5,
                    members=["甲", "乙"], memberModels={"甲": "local/test", "乙": "local/test"})
    desk.do("approve", runId=rid)
    run = desk.finish(rid)
    last = run["receipts"][-1]
    assert last["status"] == "completed" and last["invalid"] and not last["visibleEmpty"]
    assert last["tokens"] == last["contextUsage"]["reportedTotal"] == 28
    assert run["used"] == len(calls) == 5 and run["partial"] and run["status"] == "limited"
    assert run["versions"][0]["unresolvedReceipts"] == [last["id"]]


def test_goal_author_repair_of_cut_answer_never_rewrites_original_or_reruns(desk, fake_model, monkeypatch):
    from tests.serve.test_goal_execution import control, start, wait

    calls = []
    async def ask(model, prompt, check):
        check()
        calls.append(prompt)
        return "名册记载一百户 [1:2]。", 160, True
    monkeypatch.setattr(desk_model, "ask", ask)
    goal = wait(desk, start(desk)["id"])
    assert goal["status"] == "bounded_closeout"
    run = desk.read()["runs"][0]
    original = run["versions"][0]
    assert run["partial"] and original["unresolvedReceipts"] == [run["receipts"][0]["id"]]
    desk.do("revise", runId=run["id"], version=1, body="名册记载在册一百户 [1:2]。",
            review="核实登记范围，撤回超出名册的判断。",
            checks=[{"paragraphId": original["paragraphs"][0]["id"], "page": 2, "quote": "在册一百户",
                     "relation": "support", "reason": "名册所载的是在册户。"}])
    edited = desk.read()["runs"][0]
    assert not edited["partial"] and edited["receipts"][0]["truncated"]
    assert edited["versions"][0] == original and not edited["versions"][1]["pending"]
    done = control(desk, goal, "verify", runId=run["id"], edition=2, reason="已对照名册原句。")
    assert done["status"] == "achieved" and done["budgetSpent"] == len(calls) == 1
    assert edited["adopted"] is None
