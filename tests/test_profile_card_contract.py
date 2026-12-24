"""Sister cards respect sharing, cancellation, phase snapshots, and explicit model selection."""
import asyncio
import json
import os
import sys
from types import SimpleNamespace

import pytest

from misaka.config import identity, product
from misaka.core.network import profile_summary as cards
from misaka.core.network import roster
from misaka.core.network.wiring.capabilities import SisterCapabilitiesPart
from misaka.core.platform import budget, metering
from misaka.utils.js import AbortController


@pytest.fixture
def sister(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    folder = tmp_path / "profiles" / "sisters" / "Kai"
    folder.mkdir(parents=True)
    (folder / "DESCRIBE.md").write_text("History", encoding="utf8")
    (folder / "SOUL.md").write_bytes("保密身份".encode("gb18030"))
    return folder


def configure(sister, **options):
    data = {"defaultProvider": "global", "defaultModel": "main",
            "subagents": {"small_fast_model": "sub/aux"}, "summary": options}
    (sister.parents[2] / "settings.json").write_text(json.dumps(data), encoding="utf8")
    product._settings_cache = None


def current(sister):
    return roster.read_catalog_profile(sister.name, str(sister.parent))[0]


def test_no_implicit_provider_or_soul(sister, monkeypatch):
    configure(sister)
    assert cards.resolve_summary_model_ref() is None
    monkeypatch.setattr(cards, "schedule_background_refresh", lambda *a, **kw: pytest.fail("unrequested model call"))
    item = current(sister)
    assert roster.coordinator_profile(item, allow_background=True)["summary"] == "History"
    assert "保密身份" in identity.prompt_sections(str(sister), "sisters/Kai")[0]
    configure(sister, include_soul_for=["Else"])
    assert "保密身份" not in roster.coordinator_profile(current(sister))["summary"]
    configure(sister, include_soul_for=["Kai"])
    assert "保密身份" in roster.coordinator_profile(current(sister))["summary"]


def test_cache_key_and_legacy_consent(sister):
    configure(sister, model="chosen/small")
    entry = current(sister)
    old_key = str(cards.home.folded(sister))
    cards._save_cache_entry(old_key, {"hash": entry["profile_fingerprint"], "summary": "pre-consent"})
    assert "pre-consent" not in roster.coordinator_profile(entry)["summary"]
    assert old_key in cards._load_cache()
    f1 = entry["profile_fingerprint"]
    (sister / "SOUL.md").write_text("different identity", encoding="utf8")
    assert current(sister)["profile_fingerprint"] == f1
    configure(sister, model="chosen/small", include_soul_for=["Kai"])
    assert current(sister)["profile_fingerprint"] != f1


async def section(part):
    sections = {}
    await part.before_agent_start({"systemPromptOptions": {"sections": sections}, "systemPrompt": ""}, None)
    return sections["sister_capabilities"]


async def test_frozen_card_and_immediate_revocation(sister):
    configure(sister, include_soul_for=["Kai"])
    part = SisterCapabilitiesPart(str(sister.parent), catalog=[current(sister)])
    first = await section(part)
    assert "保密身份" in first
    (sister / "DESCRIBE.md").write_text("Revised", encoding="utf8")
    assert await section(part) == first
    configure(sister)
    assert "保密身份" not in await section(part)
    (sister.parent / "Kai").rename(sister.parent / ".retired")
    assert "History" not in await section(part)


@pytest.mark.parametrize("transition", ["tool", "next", "reopen", "no_publisher", "warm"])
async def test_card_revocation_reaches_provider_payloads(sister, tmp_path, monkeypatch, transition):
    from misaka.ai.api import anthropic_messages, openai_responses
    from misaka.ai.providers.all import getBuiltinModel
    from misaka.ai.providers.faux import fauxAssistantMessage, fauxToolCall
    from misaka.ai.types import DoneEvent
    from misaka.ai.utils.event_stream import AssistantMessageEventStream
    from misaka.core.auth_storage import AuthStorage
    from misaka.core.model_runtime import ModelRuntime
    from misaka.core.sdk import createAgentSession
    from misaka.core.session_manager import SessionManager
    from misaka.core.settings_manager import SettingsManager

    configure(sister, include_soul_for=["Kai"])
    (tmp_path / "public.txt").write_text("tool-success", encoding="utf8")
    model = getBuiltinModel("anthropic", "claude-opus-5").model_copy(
        update={"promptCache": {"short": 300, "long": 3600}})
    assert anthropic_messages._getAnthropicCompat(model).supportsMidConvoSystemMessages
    responses = getBuiltinModel("openai", "gpt-5.4")
    compat = {**openai_responses._getCompat(responses), "supportsMidConvoSystemMessages": True}
    sent = []
    auth = AuthStorage.inMemory({"anthropic": {"type": "api_key", "key": "offline-test"}})
    runtime = await ModelRuntime.create({"authStorage": auth, "modelsPath": None, "allowModelNetwork": False})

    def capture(model, context, options):
        params = [
            anthropic_messages._buildParams(model, context, False, {}).params,
            openai_responses._buildParams(responses, context, {}, compat, {}, None),
        ]
        sent.append([json.dumps(payload, ensure_ascii=False) for payload in params])
        if transition == "tool" and len(sent) == 1:
            configure(sister)
            reply = fauxAssistantMessage(fauxToolCall("read", {"path": "public.txt"}), {"stopReason": "toolUse"})
        else:
            reply = fauxAssistantMessage("done")
        reply.api, reply.model, reply.provider = model.api, model.id, model.provider
        stream = AssistantMessageEventStream()
        stream.push(DoneEvent(message=reply, reason=reply.stopReason))
        stream.end()
        return stream

    monkeypatch.setattr(runtime, "streamSimple", capture)

    async def open_session(manager, parts):
        return (await createAgentSession({
            "cwd": str(tmp_path), "agentDir": str(tmp_path / "agent"), "model": model,
            "modelRuntime": runtime, "sessionManager": manager, "parts": parts,
            "settingsManager": SettingsManager.inMemory({"cacheWarming": "idle"}),
        }))["session"]

    def publisher():
        return SisterCapabilitiesPart(str(tmp_path), catalog=[current(sister)])

    session = await open_session(SessionManager.create(str(tmp_path), str(tmp_path / "sessions")), [publisher()])
    try:
        await session.prompt("literal <sister_capabilities> in a user message")
        assert all("保密身份" in payload for payload in sent[0])
        if transition == "warm":
            warmer = session._cacheWarmer
            run = warmer.run
            assert run and run.isCurrent()
            run.timer.cancel()

            async def revoke_before_refresh(_):
                configure(sister)
                return "warm"

            warmer.decide = revoke_before_refresh
            await warmer.refresh(run)
            assert len(sent) == 1 and warmer.run is None
            return
        if transition in ("reopen", "no_publisher"):
            path = session.sessionManager.getSessionFile()
            session.dispose()
            configure(sister)
            session = await open_session(SessionManager.open(path), [] if transition == "no_publisher" else [publisher()])
        if transition == "next":
            sister.rename(sister.parent / ".retired")
        if transition != "tool":
            await session.prompt("continue")
        assert len(sent) == 2
        for payload in sent[1]:
            assert "保密身份" not in payload
            assert "literal <sister_capabilities> in a user message" in payload
            assert ("History" in payload) == (transition not in ("next", "no_publisher"))
            assert payload.count("## Sister capability profiles") == int(transition != "no_publisher")
            if transition == "tool":
                assert "tool-success" in payload
        assert "保密身份" in str(session.sessionManager.getBranch())
    finally:
        session.dispose()


async def test_optional_budget_refusal_keeps_research_running(monkeypatch):
    from misaka.ai.runtime_observation import observation_context
    from misaka.ai.types import Context, SimpleStreamOptions, UserMessage
    model = SimpleNamespace(provider="test", id="model", api="openai-completions", maxTokens=1024)
    ctx = Context(messages=[UserMessage(content="hello", timestamp=1)])
    reached = []
    monkeypatch.setattr(budget, "cap_reached_path", lambda *args: reached.append(args))
    monkeypatch.setattr(budget, "lease_request_path",
                        lambda *args: {"status": "exhausted", "used": 995, "held": 0, "cap": 1000})
    with budget.usage_context("fake.db", "run", "1", 1000):
        with observation_context(purpose="profile_summary"):
            stream = metering.meter(model, ctx, SimpleStreamOptions(), lambda _: pytest.fail("unexpected send"))
            assert (await stream.result()).stopReason == "error"
            assert not reached
        stream = metering.meter(model, ctx, SimpleStreamOptions(), lambda _: pytest.fail("unexpected send"))
        assert (await stream.result()).stopReason == "error"
        assert reached == [("fake.db", "run", 1000)]


async def test_abort_while_waiting_for_grant_settles_without_send(monkeypatch):
    from misaka.ai.types import Context, SimpleStreamOptions, UserMessage
    model = SimpleNamespace(provider="test", id="model", api="openai-completions", maxTokens=1024)
    ctx = Context(messages=[UserMessage(content="hello", timestamp=1)])
    control = AbortController()
    billed = []

    async def grant(*_):
        control.abort()
        return {"status": "granted", "lease": "held", "tokens": 1500}

    monkeypatch.setattr(metering, "_lease", grant)
    monkeypatch.setattr(budget, "settle_request_path", lambda *a: billed.append(a))
    with budget.usage_context("fake.db", "run", "1", 2000):
        stream = metering.meter(model, ctx, SimpleStreamOptions(signal=control.signal),
                                lambda _: pytest.fail("sent after cancellation"))
        result = await asyncio.wait_for(stream.result(), 0.5)
        await stream.settled()
    assert result.stopReason == "aborted"
    assert billed == [("fake.db", "held", "run", "1", 0)]


@pytest.mark.parametrize("cleanup_failure", [False, True])
async def test_cancel_after_send_joins_transport_and_charges_once(monkeypatch, cleanup_failure):
    from misaka.ai.providers.faux import fauxAssistantMessage
    from misaka.ai.types import Context, ErrorEvent, SimpleStreamOptions
    from misaka.ai.utils.event_stream import (
        AssistantMessageEventStream,
        spawn_stream_task,
    )

    model = SimpleNamespace(provider="test", id="model", api="openai-completions", maxTokens=1024)
    control = AbortController()
    sent, cleaning, release, cleaned = (asyncio.Event() for _ in range(4))
    billed = []

    async def grant(*args):
        return {"status": "granted", "lease": "lease", "tokens": 2048}

    def send(options):
        inner = AssistantMessageEventStream()

        async def produce():
            sent.set()
            while not options.signal.aborted:
                await asyncio.sleep(0)
            reply = fauxAssistantMessage([], {"stopReason": "aborted"})
            reply.usage.input = reply.usage.totalTokens = 11
            inner.push(ErrorEvent(reason="aborted", error=reply))
            inner.end()
            cleaning.set()
            await release.wait()
            cleaned.set()
            if cleanup_failure:
                raise RuntimeError("cleanup failed")

        spawn_stream_task(produce(), stream=inner)
        return inner

    monkeypatch.setattr(metering, "_lease", grant)
    monkeypatch.setattr(budget, "settle_request_path", lambda *args: billed.append((cleaned.is_set(), args)))
    with budget.usage_context("fixture", "run", "1", 5000):
        stream = metering.meter(model, Context(messages=[]), SimpleStreamOptions(signal=control.signal), send)
        await asyncio.wait_for(sent.wait(), 2)
        control.abort()
        await asyncio.wait_for(cleaning.wait(), 2)
        joined = asyncio.create_task(stream.settled())
        try:
            done, _ = await asyncio.wait({joined}, timeout=0.05)
        finally:
            release.set()
        await asyncio.wait_for(joined, 2)
        assert not done and cleaned.is_set()
        assert billed == [(True, ("fixture", "lease", "run", "1", 11))]
        assert (await stream.result()).stopReason == "aborted"


def test_sister_history_focus_when_roster_permission_denied(monkeypatch):
    from misaka import config
    from misaka.core import session_catalog
    from misaka.ui.panel import panel

    def blocked():
        raise product.ProfilePermissionError("list", "unreadable")

    monkeypatch.setattr(config, "sisters", blocked)
    monkeypatch.setattr(panel, "_current_session_owner", lambda *a, **kw: "saved")
    monkeypatch.setattr(session_catalog, "available", lambda row: True)
    monkeypatch.setattr(panel, "_session_pane_rank", lambda pane: panel._HISTORY_PANE)
    row = {"session_kind": "foreground", "role": "Kai"}
    assert panel._session_open_mode(row, {"id": "open"}) == "focus"
    assert panel._session_open_mode(row, None) == "history"


def test_osc_marker_does_not_swallow_unrelated_text():
    from misaka.ui.tui import terminal
    assert not terminal._osc133UnterminatedTail("\x1b]133;A\x1b[31mhello")
    assert terminal._osc133UnterminatedTail("\x1b]133;A\x1b") == "\x1b]133;A\x1b"


@pytest.mark.skipif(sys.platform != "win32", reason="native atomic conversion")
def test_conversion_flush_failure_leaves_original(sister, monkeypatch):
    from misaka.utils import windows_security
    soul = sister / "SOUL.md"
    original = soul.read_bytes()

    def fail(fd):
        raise OSError("write failed")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError):
        windows_security.rewrite_profile_file(soul, original, "replacement")
    assert soul.read_bytes() == original


def test_invalid_source_list_does_not_grant_consent(sister):
    configure(sister, include_soul_for="Kai")
    assert product.validate_settings()
    assert not cards.share_soul("Kai")


def test_management_wizard_saves_only_selected_role(sister, monkeypatch, capsys):
    from misaka.cli import setup_wizard

    configure(sister, include_soul_for=["Else"])
    monkeypatch.setattr(setup_wizard, "prompt_choice", lambda *_: 0)
    answers = iter((False, True, True))
    monkeypatch.setattr(setup_wizard, "prompt_yes_no", lambda *_: next(answers))
    wizard = setup_wizard.Wizard()
    wizard.sisters()
    assert product.settings_document()["summary"]["include_soul_for"] == ["Else", "Kai"]
    assert "DESCRIBE.md and SOUL.md" in capsys.readouterr().out
    assert cards.resolve_summary_model_ref() is None


class _Runtime:
    def __init__(self, dispatch):
        self.dispatch = dispatch

    def getModel(self, provider, model_id):
        return self.getModels()[0]

    def getModels(self):
        return [SimpleNamespace(provider="chosen", id="small", maxTokens=1024, api="openai-completions")]

    def streamSimple(self, model, context, options):
        return self.dispatch(model, context, options)


def test_manual_refresh_uses_explicit_model_and_valid_cache_when_disabled(sister, monkeypatch, capsys):
    from misaka.ai.api._common import _empty_usage
    from misaka.ai.types import AssistantMessage, TextContent
    from misaka.ai.utils.event_stream import AssistantMessageEventStream
    from misaka.cli import setup_wizard

    configure(sister, model="chosen/small")
    requests = []

    def dispatch(model, context, options):
        requests.append((model.provider, context.messages[0].content))
        stream = AssistantMessageEventStream()
        stream.end(AssistantMessage(content=[TextContent(text="Historical research")],
                                    usage=_empty_usage(), stopReason="stop", timestamp=1,
                                    api=model.api, provider=model.provider, model=model.id))
        return stream

    monkeypatch.setattr(roster, "_runtime", lambda: _Runtime(dispatch))
    monkeypatch.setattr(setup_wizard, "prompt_choice", lambda *_: 0)
    answers = iter((False, True, False, True))
    monkeypatch.setattr(setup_wizard, "prompt_yes_no", lambda *_: next(answers))
    setup_wizard.Wizard().sisters()
    assert len(requests) == 1 and requests[0][0] == "chosen"
    assert "保密身份" not in requests[0][1] and "SOUL.md" not in requests[0][1]
    assert "chosen/small" in capsys.readouterr().out
    assert roster.coordinator_profile(current(sister))["summary"] == "Historical research"
    configure(sister, model="different/model")
    assert roster.coordinator_profile(current(sister))["summary"] == "History"
    configure(sister)
    assert roster.coordinator_profile(current(sister))["summary"] == "Historical research"
    configure(sister, include_soul_for=["Kai"])
    assert roster.coordinator_profile(current(sister))["summary"] != "Historical research"


@pytest.mark.parametrize("change", ["home", "model", "consent"])
async def test_queue_does_not_resolve_different_runtime_after_switch(sister, tmp_path, monkeypatch, change):
    from misaka.cli import auth_overview

    configure(sister, model="chosen/small", include_soul_for=["Kai"])
    attempted = []

    async def runtime(**kwargs):
        attempted.append(kwargs)
        raise AssertionError("cross-scope task")

    monkeypatch.setattr(auth_overview, "create_auth_runtime", runtime)
    roster.coordinator_profile(current(sister), allow_background=True, owner="original")
    tasks = tuple(cards._BACKGROUND_TASKS)
    assert len(tasks) == 1
    if change == "home":
        monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "other"))
    elif change == "model":
        configure(sister, model="different/model", include_soul_for=["Kai"])
    else:
        configure(sister, model="chosen/small")
    await asyncio.gather(*tasks)
    assert not attempted and not cards._INFLIGHT


@pytest.mark.parametrize("reason", ["timeout", "shutdown"])
async def test_refresh_cancellation_joins_producer_and_settles_lease(sister, monkeypatch, reason):
    from misaka.ai.runtime_observation import observation_context, observation_metadata
    from misaka.cli import auth_overview

    configure(sister, model="chosen/small")
    begun = asyncio.Event()
    billed = []
    sent = []
    observed = []
    monkeypatch.setattr(cards, "_REFRESH_TIMEOUT", 0.06)

    async def grant(current, local, need, want, signal, on_wait):
        assert current == ("fixture.db", "r_1", "1", 8000)
        begun.set()
        while not signal.aborted:
            await asyncio.sleep(0.005)
        return {"status": "granted", "lease": "lease1", "tokens": want}

    def dispatch(model, context, options):
        observed.append(observation_metadata())
        return metering.meter(model, context, options, lambda _: sent.append(True))

    async def runtime(**kwargs):
        return SimpleNamespace(runtime=_Runtime(dispatch))

    monkeypatch.setattr(auth_overview, "create_auth_runtime", runtime)
    monkeypatch.setattr(metering, "_lease", grant)
    monkeypatch.setattr(budget, "settle_request_path", lambda *args: billed.append(args))
    ctx = SimpleNamespace(sessionManager=SimpleNamespace(sessionId="original"))
    with budget.usage_context("fixture.db", "r_1", "1", 8000), observation_context(request_id="main"):
        roster.coordinator_profile(current(sister), allow_background=True, owner="original")
        roster.coordinator_profile(current(sister), allow_background=True, owner="original")
        tasks = tuple(cards._BACKGROUND_TASKS)
        assert len(tasks) == 1
    await asyncio.wait_for(begun.wait(), 2)
    if reason == "shutdown":
        await SisterCapabilitiesPart(".").session_shutdown({}, ctx)
    else:
        await asyncio.wait_for(asyncio.gather(*tasks), 2)
    assert not sent
    assert observed[0]["purpose"] == "profile_summary"
    assert observed[0]["request_id"] is None and observed[0]["parent_request_id"] == "main"
    assert billed == [("fixture.db", "lease1", "r_1", "1", 0)]
    assert not cards._INFLIGHT and not cards._OWNERS


@pytest.mark.skipif(sys.platform != "win32", reason="native atomic conversion")
def test_conversion_failure_and_competing_save_preserve_data(sister, monkeypatch):
    from misaka.utils import windows_security

    original = (sister / "SOUL.md").read_bytes()
    path = sister / "SOUL.md"
    save = sister / "draft"
    save.write_bytes(b"concurrent save")
    replace = windows_security._replace_profile

    def race(kernel, target, staged, backup):
        if save.exists():
            assert replace(kernel, target, save, sister / "race.bak")
        return replace(kernel, target, staged, backup)

    monkeypatch.setattr(windows_security, "_replace_profile", race)
    assert windows_security.rewrite_profile_file(path, original, "new text") == (False, "changed")
    assert path.read_bytes() == b"concurrent save"


@pytest.mark.skipif(sys.platform != "win32", reason="native atomic conversion")
@pytest.mark.parametrize("second_save", ["rename", "in_place"])
def test_second_save_during_conversion_rollback_keeps_both_edits(sister, monkeypatch, second_save):
    from misaka.utils import windows_security

    path = sister / "SOUL.md"
    original = path.read_bytes()
    replace = windows_security._replace_profile
    calls = []

    def race(kernel, target, staged, backup):
        calls.append(backup)
        if len(calls) == 1:
            first = sister / "first-edit"
            first.write_bytes(b"first edit")
            assert replace(kernel, target, first, sister / "original.bak")
        elif len(calls) == 2:
            if second_save == "rename":
                latest = sister / "second-edit"
                latest.write_bytes(b"second edit")
                assert replace(kernel, target, latest, sister / "conversion.bak")
            else:
                target.write_bytes(b"second edit")
        else:
            pytest.fail("A further rollback could overwrite another editor's changes")
        return replace(kernel, target, staged, backup)

    monkeypatch.setattr(windows_security, "_replace_profile", race)
    ok, reason = windows_security.rewrite_profile_file(path, original, "converted")
    assert not ok and len(calls) == 2
    assert path.read_bytes() == b"first edit"
    assert (sister / "original.bak").read_bytes() == original
    assert calls[1].read_bytes() == b"second edit"
    assert calls[1].name in reason
