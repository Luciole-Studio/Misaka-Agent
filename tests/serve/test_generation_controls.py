"""Verify desktop controls at the adapter boundary, using local fixtures."""
from types import SimpleNamespace

import pytest
from starlette.exceptions import HTTPException

from misaka.core.model_controls import capability
from misaka.serve import generation as controls
from misaka.serve import preferences


def test_resolve_explicit_options_fail_closed():
    model = SimpleNamespace(id="m", provider="local", baseUrl="http://127.0.0.1/v1", api="openai-completions",
                            contextWindow=32768, maxTokens=8192, reasoning=False, thinkingLevelMap=None)
    caps = capability(model)
    assert caps["levels"] == ["off"]
    assert controls.resolve(caps, {"contextWindow": 8192, "maxOutput": 1000}, research=True)["contextWindow"] == 8192
    for spec in ({"reasoning": "high"}, {"contextWindow": 65536}, {"contextWindow":4096,"maxOutput":4096}):
        with pytest.raises(HTTPException):
            controls.resolve(caps, spec, research=True)
    model.baseUrl="https://localhost/changed"
    assert capability(model)["fingerprint"] != caps["fingerprint"]


def test_known_qwen_gateway_preserves_the_output_ceiling_and_reports_actual_switch():
    model = SimpleNamespace(id="Qwen", provider="custom", api="openai-completions",
                            baseUrl="https://hpc-api.westlake.edu.cn/v1/", reasoning=True,
                            contextWindow=65536, maxTokens=6144, thinkingLevelMap=None)
    cfg = controls.resolve(capability(model), {}, research=True)
    assert cfg["reasoning"] == "off" and cfg["maxOutput"] == 2800
    assert controls.measure({"chat_template_kwargs":{"enable_thinking":False}}, cfg)["wireReasoning"] == "disabled"
    assert controls.measure({"enable_thinking":True}, cfg)["wireReasoning"] == "enabled"
    model.compat = SimpleNamespace(thinkingFormat="qwen")
    assert capability(model)["researchDefault"] == "auto"
    model.compat = None
    model.baseUrl = "https://hpc-api.westlake.edu.cn.invalid/v1"
    assert capability(model)["researchDefault"] == "auto"


def test_project_and_role_precedence():
    pref = preferences.merge({
        "app": {"values": {"generationSettings": {"reasoning": "low", "contextWindow": 8192}}},
        "project": {"values": {"generationSettings": {"reasoning":"medium"},
                               "rolesGeneration": {"reviewer":{"reasoning":"high"}}}},
    })
    assert controls.options(pref, "reviewer", None, {}) == {"reasoning":"high", "contextWindow":8192}
    assert controls.options(pref, "last_order", {"reasoning":"auto"}, {})["reasoning"] == "auto"
    assert controls.options(pref, "reviewer", None, {"reviewer":{"contextWindow":4096}})["contextWindow"] == 4096


def test_capacity_validation_uses_final_payload_and_output_reservation():
    cfg = {"contextWindow": 4096, "maxOutput": 1024, "reasoning": "high"}
    with pytest.raises(controls.TooLarge):
        controls.measure({"messages":[{"content": "学术材料" * 8000}]}, cfg)
    receipt = controls.measure({"messages":[{"content":"正文"}],"reasoning_effort":"high","max_tokens":1024}, cfg)
    assert receipt["wireReasoning"] == "high" and receipt["estimatedInput"] > 0
    assert "正文" not in str(receipt)
    payload = {"messages": [{"role":"system","content":"系统任务"},{"role":"assistant","content":"旧答案"},
                            {"role":"user","content":"新问题"}], "tools":[{"name":"查阅"}]}
    measured = controls.measure(payload,cfg)
    assert sum(measured["breakdown"].values()) == measured["estimatedInput"]
    assert all(n>0 for n in measured["breakdown"].values())
    assert "旧答案" not in str(measured)


def test_window_fair_share_and_middle_qualification():
    from misaka.core.research import desk
    original = "序" * 10000 + "仅登记者" + "末" * 10000
    pages = {1: "短页", 2: original}
    def projection(size):
        report = []
        run = {"question":"总体？", "chosen":[], "sourceId":"doc", "_pageBudget":size, "_pageCoverage":report}
        prompt, _ = desk.reading_input(run, {"kind":"final"}, pages, [])
        assert "仅登记者" in prompt and "短页" in prompt
        return report
    short = projection(1000)
    assert short[0]["ranges"] == [(0, 2)]
    assert len(short[1]["ranges"]) == 3
    assert sum(b-a for a,b in short[1]["ranges"]) == 998
    assert projection(30000)[1]["ranges"] == [(0, len(original))]


def test_registered_provider_receives_approved_limits_and_unaffordable_input_never_leaves(monkeypatch, tmp_path):
    import json
    import time

    def finish(d):
        end = time.monotonic() + 45
        while time.monotonic() < end:
            d.read()
            if d.run["status"] != "running":
                return d.run
            time.sleep(.1)
        pytest.fail("No final receipt from loopback fixture")

    from tests.http_capture import Reply, captureServer
    from tests.serve.test_desk import Desk, browser

    def respond(request):
        chunk = {"id": "x", "model": "fixture-test", "created": 0, "object": "chat.completion.chunk",
                 "choices": [{"index": 0, "delta": {"role": "assistant", "content": "仅适用于名册 [1:5]。"},
                              "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 88, "completion_tokens": 8, "total_tokens": 96}}
        return Reply(body=("data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n").encode())

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(key, raising=False)
    with captureServer(respond) as server, browser(tmp_path / "本机") as client:
        address = server.baseUrl.rstrip("/") + "/v1"
        reg = client.post("/api/v1/setup/compatible",json={"action":"register","destination":{
            "name":"回环模型","model":"fixture-test","baseUrl":address,"contextWindow":65536,"maxOutput":8192,
            "supportsEffort":True,"localWithoutKey":True}})
        assert reg.status_code == 200, reg.text
        provider = reg.json()["provider"]
        saved = client.post("/api/v1/setup/apply",json={"provider":provider,"model":"fixture-test"})
        assert saved.status_code == 200, saved.text
        d = Desk(client)
        d.do("sample")
        ref = provider + "/fixture-test"
        restrictions = client.post("/api/v1/setup/preferences", json={
            "scope": "project", "workspaceId": d.id, "revision": 0,
            "values": {"allowedLocalModel": ref, "stageModels":{"summary":ref},
                       "stageGeneration":{"summary":{"contextWindow":8192,"maxOutput":250,"reasoning":"medium"}}}})
        assert restrictions.status_code == 200, restrictions.text
        assert preferences.no_external(d.id)
        assert not preferences.effective(d.id).localOnly
        caps = restrictions.json()["modelCapabilities"]
        assert caps[ref]["isLocal"]
        assert controls.summary_target(preferences.effective(d.id), caps, ref)[1]["reasoning"] == "medium"
        d.plan(practice=False, model="cloud/model", limit=1, code=409)
        rid = d.plan(practice=False, model=ref, limit=1, generationSettings={
            "contextWindow":16384,"maxOutput":600,"reasoning":"high"})
        assert d.run["generationResolved"]["总管"]["maxOutput"] == 600
        d.do("approve", runId=rid)
        result = finish(d)
        assert result["status"] in ("done", "limited"), result.get("error")
        assert len(server.requests) == 1
        body = server.requests[0].body
        assert body["reasoning_effort"] == "high"
        assert body.get("max_tokens", body.get("max_completion_tokens")) == 600
        usage = result["receipts"][0]["contextUsage"]
        assert usage["reportedInput"] == 88 and usage["reportedOutput"] == 8
        assert usage["wireReasoning"] == "high"
        rid = d.plan(practice=False, model=ref, limit=1, generationSettings={
            "contextWindow":1024,"maxOutput":1010,"reasoning":"medium"})
        d.do("approve", runId=rid)
        paused = finish(d)
        assert paused["status"] == "interrupted" and paused["used"] == 0
        assert "窗口" in paused["error"] and len(server.requests) == 1


def test_summary_and_reader_roles_cannot_escape_device_scope():
    caps = {"contextWindow":32768,"maxOutput":4096,"levels":["low","high"],"isLocal":True,
            "endpoint":"http://127.0.0.1:12345/v1","fingerprint":"local","researchDefault":"auto"}
    targets = {"local/model":caps,"cloud/model":{**caps,"isLocal":False,"fingerprint":"cloud"}}
    prefs = preferences.Values(allowedLocalModel="local/model", stageModels={"summary":"cloud/model"},
                               stageGeneration={"cold":{"reasoning":"high"},"review":{"reasoning":"low"}})
    with pytest.raises(HTTPException):
        controls.summary_target(prefs, targets, "local/model", "cloud")
    run = {"model":"local/model","members":["甲","乙"],"memberModels":{"甲":"local/model","乙":"local/model"},
           "stages":[{"by":"甲","kind":"cold"},{"by":"乙","kind":"review"}]}
    resolved = controls.plan_options(run,prefs,targets)
    assert resolved["甲"]["reasoning"] == "high"
    assert resolved["乙"]["reasoning"] == "low"
    run["memberModels"]["甲"] = "cloud/model"
    with pytest.raises(HTTPException):
        controls.plan_options(run,prefs,targets)


def test_visible_scope_keeps_unset_overrides_distinct_from_auto(monkeypatch):
    rows = {
        "app": {"values": {"generationSettings": {"contextWindow":8192,"maxOutput":2000},
                           "rolesGeneration":{"r":{"reasoning":"high"}}}},
        "project": {"values": {"stageGeneration":{"review":{"maxOutput":None}}}},
    }
    monkeypatch.setattr(preferences,"read",lambda _:rows)
    status = SimpleNamespace(provider="a",model="b",model_dump=lambda **k:{})
    monkeypatch.setattr(preferences,"project_setup",lambda current,prefs:current)
    snapshot = preferences.snapshot(status,"ws")["preferences"]
    assert snapshot["rolesGeneration"]["r"] == {"reasoning":"high"}
    assert snapshot["stageGeneration"]["review"] == {"maxOutput":None}
    assert {**snapshot["generationSettings"], **snapshot["rolesGeneration"]["r"],
            **snapshot["stageGeneration"]["review"]} == {"contextWindow":8192,"reasoning":"high","maxOutput":None}
    monkeypatch.setattr(preferences, "effective", lambda _:preferences.Values(allowedLocalModel="desktop-a/model"))
    with pytest.raises(HTTPException):
        preferences.enforce_research("ws",{"model":"desktop-a/model","limit":1})
