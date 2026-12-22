"""The desktop can use a local reference without copying it into settings."""
from types import SimpleNamespace

import pytest

from misaka.ai.env_api_keys import _envMap
from misaka.config import home
from misaka.core import setup_actions as setup

STEP = setup.SetupChange(provider="step5-air", model="step-5")


@pytest.mark.parametrize(("stop", "text", "returned"), [
    ("length", "", "step-5"), ("stop", "   ", "step-5"), ("stop", "OK", "another-model"),
    ("stop", "OK", "step-5"),
])
async def test_verification_needs_a_visible_step5_response(monkeypatch, stop, text, returned):
    monkeypatch.setenv("STEP_5_API", "offline-fixture")
    calls = []

    async def complete(self, model, context, options):
        calls.append((options.reasoning, options.maxRetries))
        return SimpleNamespace(stopReason=stop, responseModel=returned,
                               content=[SimpleNamespace(type="text", text=text)])

    monkeypatch.setattr(setup.ModelRuntime, "completeSimple", complete)
    if text.strip() and returned == "step-5":
        await setup.verify_setup(STEP)
    else:
        with pytest.raises(setup.VerificationFailed):
            await setup.verify_setup(STEP)
    assert calls == [("low", 0)]


@pytest.mark.parametrize(("ref", "expected"), [("step5-air/step-5", 8192), ("local/test", 2800)])
async def test_desk_leaves_room_for_step5_reasoning_without_extra_attempts(monkeypatch, ref, expected):
    from misaka.cli import auth_overview
    from misaka.config import profiles
    from misaka.serve import desk_model

    class Captured(Exception):
        pass

    def capture(model, context, options):
        assert options.maxTokens == expected and options.maxRetries == 0
        assert options.reasoning == ("low" if ref == "step5-air/step-5" else None)
        assert options.temperature == (None if ref == "step5-air/step-5" else 0.1)
        raise Captured

    async def runtime(**kwargs):
        model = SimpleNamespace(maxTokens=8192)
        return SimpleNamespace(runtime=SimpleNamespace(getModel=lambda *a: model, streamSimple=capture))

    monkeypatch.setattr(auth_overview, "create_auth_runtime", runtime)
    monkeypatch.setattr(profiles, "resolve_model_reference", lambda *a, **kw: ref)
    with pytest.raises(Captured):
        await desk_model.ask(ref, "test", lambda: None)


async def test_gateway_is_explicit_and_environment_only(monkeypatch):
    monkeypatch.delenv("STEP_5_API", raising=False)
    before = await setup.inspect_setup()
    choice = next(p for p in before.providers if p.id == STEP.provider)
    assert choice.baseUrl == "https://co.air-outer.com/v1"
    assert not choice.envAvailable and choice.credentialEnv == "STEP_5_API"
    assert _envMap[STEP.provider] == choice.credentialEnv
    with pytest.raises(setup.SetupProblem):
        await setup.apply_setup(STEP)
    credential = "example-for-offline-test-only"
    monkeypatch.setenv("STEP_5_API", credential)
    ready = await setup.inspect_setup()
    assert ready.provider == before.provider
    assert next(p for p in ready.providers if p.id == STEP.provider).envAvailable
    saved = await setup.apply_setup(STEP)
    assert saved.configured and saved.coordinatorModel == "step5-air/step-5"
    assert credential not in saved.model_dump_json()
    assert credential not in home.path("settings").read_text(encoding="utf-8")
    assert not home.path("auth").exists()
    with pytest.raises(setup.SetupProblem):
        await setup.apply_setup(setup.SetupChange(provider=STEP.provider, model=STEP.model, apiKey=credential))


async def test_gateway_cannot_be_redirected_by_custom_mapping(monkeypatch):
    monkeypatch.setenv("STEP_5_API", "example-for-offline-test-only")
    runtime, _ = await setup._runtime()
    model = runtime.getModel(STEP.provider, STEP.model)
    assert model and model.baseUrl == "https://co.air-outer.com/v1"
    assert model.reasoning and model.compat.supportsReasoningEffort
    monkeypatch.setattr(runtime, "getModel", lambda *args: model.model_copy(update={"baseUrl": "https://other.invalid/v1"}))

    async def changed():
        return runtime, None

    monkeypatch.setattr(setup, "_runtime", changed)
    with pytest.raises(setup.SetupProblem):
        await setup.verify_setup(STEP)
