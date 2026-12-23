"""An interrupted author must be able to resume after a rejected partial delivery."""
import pytest

from misaka.serve import desk_model

pytest_plugins = ["tests.serve.test_desk"]


@pytest.mark.parametrize("record", [
    'MISAKA_QUESTION {"question":"分母是否完整？","page":2,"check":"核对名册","impact":"口径不明"}',
    "## 工作记录\n### 待核对 [1:2]",
])
def test_close_without_prose_preserves_work_for_resume(desk, fake_model, monkeypatch, record):
    prompts = []

    async def reply(model, prompt, check):
        check()
        prompts.append(prompt)
        return [record, "report.docx", "名册载明在册一百户 [1:2]。"][len(prompts) - 1]

    monkeypatch.setattr(desk_model, "ask", reply)
    rid = desk.plan(practice=False, model="local/test", planVersion=1, limit=3,
                    members=["甲"], memberModels={"甲": "local/test"})
    desk.do("approve", runId=rid)
    paused = desk.finish(rid)
    assert paused["status"] == "interrupted" and paused["used"] == 2
    assert paused["canClose"] is False
    desk.do("close", runId=rid, code=409)
    assert desk.read()["runs"][0] == paused
    desk.do("resume", runId=rid)
    finished = desk.finish(rid)
    assert finished["versions"][0]["body"] == "名册载明在册一百户 [1:2]。"
    assert [r["kind"] for r in finished["receipts"]] == ["evidence", "final", "final"]
    assert ("分母是否完整？" if record.startswith("MISAKA_QUESTION") else record) in prompts[2]
