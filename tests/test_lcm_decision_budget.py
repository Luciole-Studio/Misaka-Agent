"""A native summary shares a deadline and output allowance across L1, L2 and fallback."""

import sys
import time
from types import SimpleNamespace

import pytest

from misaka.ai.runtime_observation import observation_sink
from misaka.core.session_manager import SessionManager
from misaka.extensions.misaka_lcm.host import llm
from misaka.extensions.misaka_lcm.vendor import escalation


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    llm.install()
    ctx = SimpleNamespace(
        modelRegistry=None,
        model=None,
        cwd=str(tmp_path),
        sessionManager=SessionManager.inMemory(cwd=str(tmp_path)),
    )
    with llm.runtime(ctx):
        yield ctx


def summarize(source="a" * 4000, **kwargs):
    return escalation.summarize_with_escalation(source, 1000, 140, timeout=5, **kwargs)


def reply(content, status="stop", output=40):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason=status, message=SimpleNamespace(content=content)
            )
        ],
        usage=SimpleNamespace(completion_tokens=output),
    )


def stub(monkeypatch, replies):
    sent = []

    def invoke(**kwargs):
        sent.append(kwargs)
        time.sleep(0.01)
        return replies[len(sent) - 1]

    monkeypatch.setattr(sys.modules["agent.auxiliary_client"], "call_llm", invoke)
    return sent


def test_cut_summary_rejected_and_second_attempt_has_only_remaining_allowance(
    runtime, monkeypatch
):
    monkeypatch.setenv("LCM_SUMMARY_OUTPUT_TOKENS", "800")
    sent = stub(
        monkeypatch, [reply("unreliable fragment", "length", 400), reply("reliable")]
    )
    assert summarize() == ("reliable", 2)
    assert 0 < sent[0]["max_tokens"] <= 800 and 0 < sent[1]["max_tokens"] <= 400
    assert 0 < sent[0]["timeout"] <= 5
    assert 0 < sent[1]["timeout"] < 5


def test_spent_output_budget_does_not_send_another_request(runtime, monkeypatch):
    monkeypatch.setenv("LCM_SUMMARY_OUTPUT_TOKENS", "300")
    sent = stub(monkeypatch, [reply("partial", "length", 300)])
    result, level = summarize()
    assert level == 3 and "partial" not in result
    assert len(sent) == 1


def test_one_deadline_is_shared_across_both_levels(runtime, monkeypatch):
    sent = stub(monkeypatch, [reply("", "stop"), reply("too late")])
    _, level = escalation.summarize_with_escalation(
        "a" * 4000, 1000, 200, timeout=0.005
    )
    assert len(sent) == 1 and level == 3


def test_validated_summary_reused_only_for_same_owner_and_source(runtime, monkeypatch):
    events = []
    sent = stub(
        monkeypatch,
        [
            reply("first"),
            reply("other task"),
            reply("other source"),
            reply("other owner"),
        ],
    )
    with observation_sink(lambda kind, data: events.append((kind, data))):
        assert summarize(focus_topic="a") == ("first", 1)
        assert summarize(focus_topic="a") == ("first", 1)
        assert len(sent) == 1
        assert summarize(focus_topic="b") == ("other task", 1)
        assert summarize("z" * 4000, focus_topic="a") == ("other source", 1)
        other = SimpleNamespace(
            cwd=runtime.cwd, sessionManager=SessionManager.inMemory(cwd=runtime.cwd)
        )
        with llm.runtime(other):
            assert summarize(focus_topic="a") == ("other owner", 1)
    assert len(sent) == 4
    assert [x["status"] for event, x in events if event == "context_lcm_result"].count(
        "reused_summary"
    ) == 1


@pytest.mark.parametrize("thinking", ["off", "high"])
def test_custom_route_sends_only_the_requested_native_control_and_clamped_cap(
    tmp_path, monkeypatch, thinking
):
    import asyncio
    import json

    from misaka.core.model_registry import ModelRegistry
    from misaka.core.model_runtime import ModelRuntime
    from tests.openai_fake import installFakeOpenAI

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    monkeypatch.setenv("LCM_SUMMARY_THINKING", thinking)
    model = {
        "id": "flash",
        "name": "flash",
        "contextWindow": 128000,
        "maxTokens": 8000,
        "reasoning": True,
        "compat": {"thinkingFormat": "deepseek", "supportsReasoningEffort": True},
    }
    (tmp_path / "models.json").write_text(
        json.dumps(
            {
                "providers": {
                    "relay": {
                        "baseUrl": "https://fixture.invalid/v1",
                        "api": "openai-completions",
                        "apiKey": "fake",
                        "models": [model],
                    }
                }
            }
        )
    )
    (tmp_path / "settings.json").write_text(
        json.dumps(
            {
                "auxiliary": {
                    "compression": {
                        "provider": "relay",
                        "model": "flash",
                        "extra_body": {"max_completion_tokens": 99999},
                    }
                }
            }
        )
    )
    fake = installFakeOpenAI(
        monkeypatch,
        [
            {
                "choices": [
                    {"delta": {"content": "evidence"}, "finish_reason": "stop"}
                ],
                "usage": {
                    "prompt_tokens": 20,
                    "completion_tokens": 18,
                    "total_tokens": 38,
                },
            }
        ],
    )
    llm.install()
    registry = ModelRegistry(asyncio.run(ModelRuntime.create()))
    ctx = SimpleNamespace(
        modelRegistry=registry,
        model=registry.find("relay", "flash"),
        cwd=str(tmp_path),
        sessionManager=SessionManager.inMemory(cwd=str(tmp_path)),
    )
    events = []
    with (
        observation_sink(lambda kind, row: events.append((kind, row))),
        llm.runtime(ctx),
    ):
        assert summarize() == ("evidence", 1)
    [body] = fake.requests
    assert body["thinking"] == {"type": "disabled" if thinking == "off" else "enabled"}
    assert "reasoning" not in body
    assert body["max_completion_tokens"] <= 560
    [attempt] = [x for k, x in events if k == "context_lcm_attempt"]
    assert attempt["counts"]["wire_thinking"] == int(thinking == "high")
    [result] = [x for k, x in events if k == "context_lcm_result"]
    assert result["counts"]["generated_tokens"] == 18


def test_hidden_reasoning_on_short_documents_has_space_but_explicit_limits_win(
    runtime, monkeypatch
):
    monkeypatch.delenv("LCM_SUMMARY_OUTPUT_TOKENS", raising=False)
    sent = stub(
        monkeypatch, [reply("verified", output=2310), reply("small", output=100)]
    )
    assert escalation.summarize_with_escalation("material", 4000, 2000, timeout=60) == (
        "verified",
        1,
    )
    assert sent[0]["max_tokens"] == 4000
    monkeypatch.setenv("LCM_SUMMARY_OUTPUT_TOKENS", "300")
    monkeypatch.setenv("LCM_SUMMARY_TARGET_TOKENS", "80")
    assert escalation.summarize_with_escalation("material", 4000, 2000, timeout=60) == (
        "small",
        1,
    )
    assert sent[1]["max_tokens"] <= 300
    assert "80 tokens" in sent[1]["messages"][0]["content"]


def test_one_short_output_does_not_open_circuit_for_the_next_summary(
    runtime, monkeypatch
):
    from unittest.mock import Mock

    breaker = Mock()
    breaker.allows.return_value = True
    stub(monkeypatch, [reply("cut", "length", 250), reply("complete", "stop", 75)])
    assert summarize(circuit_breaker=breaker) == ("complete", 2)
    breaker.record_failure.assert_not_called()


@pytest.mark.parametrize("field", ["reasoning_content", "content"])
async def test_timeout_distinguishes_started_text_from_reasoning_only(
    monkeypatch, field
):
    from test_lcm_provider_stream import _kimi_aux_call

    from misaka.extensions.misaka_lcm.native import auxiliary_recovery

    monkeypatch.setattr(auxiliary_recovery, "_transient_retry_count", lambda: 0)
    monkeypatch.setattr(llm, "_kimi_code_endpoint", lambda _: False)
    chunks = [{"choices": [{"delta": {field: "partial"}}]} for _ in range(10)]
    events = []
    with (
        observation_sink(lambda kind, row: events.append((kind, row))),
        pytest.raises(TimeoutError),
    ):
        await _kimi_aux_call(
            monkeypatch, "k3", reasoning={}, timeout=0.42, delay=0.1, chunks=chunks
        )
    [attempt] = [x for k, x in events if k == "context_lcm_attempt"]
    assert attempt["status"] == "total_timeout"
    assert "first_content_ms" in attempt["counts"]
    assert ("first_text_ms" in attempt["counts"]) == (field == "content")


def test_recover_after_failed_assembly_reuses_valid_result_only_on_same_branch(
    runtime, monkeypatch
):
    from misaka.extensions.misaka_lcm.host import summary_budget

    built = SimpleNamespace()
    owner = SimpleNamespace(session_id="s", project="p", branch=[{"id": "entry1"}])
    sent = stub(
        monkeypatch, [reply("saved"), reply("other route"), reply("other branch")]
    )
    with (
        pytest.raises(RuntimeError, match="save failed"),
        summary_budget.retry_scope(built, owner, "route"),
    ):
        assert summarize() == ("saved", 1)
        raise RuntimeError("save failed")
    with llm.runtime(runtime), summary_budget.retry_scope(built, owner, "route"):
        assert summarize() == ("saved", 1)
    with llm.runtime(runtime), summary_budget.retry_scope(built, owner, "new route"):
        assert summarize() == ("other route", 1)
    owner.branch.append({"id": "entry2"})
    with llm.runtime(runtime), summary_budget.retry_scope(built, owner, "route"):
        assert summarize() == ("other branch", 1)
    assert len(sent) == 3


def test_local_summary_capacity_refusal_falls_back_without_provider_retry(
    runtime, monkeypatch
):
    from misaka.ai.utils.diagnostics import ProviderCallbackError
    from misaka.extensions.misaka_lcm.host import capacity

    calls = []

    async def refuse(*args, **kwargs):
        calls.append(1)
        try:
            capacity.validate_request(
                {"messages": [{"content": "big " * 200}]},
                SimpleNamespace(contextWindow=80),
            )
        except ValueError as error:
            raise ProviderCallbackError("onPayload", error) from error

    monkeypatch.setattr(llm, "_complete", refuse)
    assert summarize()[1] == 3
    assert len(calls) == 1
