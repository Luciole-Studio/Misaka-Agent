"""Regression tests for PR-1 targeted upstream sync (Pi, herdr, FrontierAgent, PageIndex, LCM)."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from misaka.ai.types import AssistantMessage, Model, ModelCost, Usage, UsageCost
from misaka.core.compaction import compaction
from misaka.core.session_manager import SessionManager
from misaka.core.subagent import configuration
from misaka.ui.tui import utils as tui_utils


def _fake_model() -> Model:
    return Model(
        id="test-model",
        name="Test Model",
        api="openai-completions",
        provider="openai",
        baseUrl="https://api.example.com/v1",
        reasoning=False,
        input=["text"],
        cost=ModelCost(input=0, output=0, cacheRead=0, cacheWrite=0),
        contextWindow=128000,
        maxTokens=16384,
    )


def _fake_assistant(text: str = "summary text") -> AssistantMessage:
    return AssistantMessage(
        content=[{"type": "text", "text": text}],
        api="openai-completions",
        provider="openai",
        model="test-model",
        usage=Usage(
            input=10,
            output=5,
            cacheRead=0,
            cacheWrite=0,
            totalTokens=15,
            cost=UsageCost(input=0, output=0, cacheRead=0, cacheWrite=0, total=0),
        ),
        stopReason="stop",
        timestamp=1,
    )


def test_corrupt_project_settings_fails_closed(tmp_path):
    project_dir = tmp_path / ".misaka"
    project_dir.mkdir()
    (project_dir / "settings.json").write_text('{"permissions": {"deny": ["Bash(git push)"]', encoding="utf-8")

    loaded = configuration.project_settings(str(tmp_path))
    assert "_permissions_load_error" in loaded

    class FakeSettingsManager:
        def isProjectTrusted(self):
            return True

        def getGlobalSettings(self):
            return {}

        def getProjectSettings(self):
            return loaded

        def getManagedSettings(self):
            return {}

    session = SimpleNamespace(settingsManager=FakeSettingsManager(), cwd=str(tmp_path), moments=None)
    assert configuration.initial_permission_mode(session) == "default"
    layers = configuration.permission_settings(session)
    assert configuration.permission_decision(layers, "bash", {"command": "echo hi"}) == "deny"


def test_wrong_shape_project_permissions_fails_closed(tmp_path):
    project_dir = tmp_path / ".misaka"
    project_dir.mkdir()
    (project_dir / "settings.json").write_text(
        json.dumps({"permissions": {"deny": "Bash(rm -rf)"}}),
        encoding="utf-8",
    )

    loaded = configuration.project_settings(str(tmp_path))
    assert "_permissions_load_error" in loaded


def test_real_settings_manager_corrupt_project_settings_fails_closed(tmp_path):
    from misaka.core.settings_manager import SettingsManager

    project_dir = tmp_path / ".misaka"
    project_dir.mkdir()
    (project_dir / "settings.json").write_text('{"permissions": {"deny": ["Bash(git push)"]', encoding="utf-8")
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()

    manager = SettingsManager.create(str(tmp_path), str(agent_dir))
    manager.setProjectTrusted(True)
    session = SimpleNamespace(settingsManager=manager, cwd=str(tmp_path), moments=None)
    assert configuration.initial_permission_mode(session) == "default"
    layers = configuration.permission_settings(session)
    assert configuration.permission_decision(layers, "bash", {"command": "echo hi"}) == "deny"


def test_compaction_excludes_excluded_bash_output():
    excluded = {
        "role": "bashExecution",
        "command": "git diff",
        "output": "x" * 800,
        "excludeFromContext": True,
    }
    included = {
        "role": "bashExecution",
        "command": "git diff",
        "output": "x" * 800,
        "excludeFromContext": False,
    }
    assert compaction.estimateTokens(excluded) == 0
    assert compaction.estimateTokens(included) == 202


def test_compaction_summary_omits_fixed_max_tokens_and_forwards_split_turn_instructions():
    captured_options = []
    captured_contexts = []

    def fake_stream(model, context, options):
        captured_options.append(options)
        captured_contexts.append(context)

        class _Stream:
            async def result(self):
                return _fake_assistant("merged summary")

        return _Stream()

    prep = compaction.CompactionPreparation(
        firstKeptEntryId="entry-keep",
        messagesToSummarize=[],
        turnPrefixMessages=[{"role": "user", "content": "check migration", "timestamp": 1}],
        isSplitTurn=True,
        tokensBefore=100,
        previousSummary="prior summary",
        fileOps=compaction.FileOperations(),
        settings=compaction.CompactionSettings(enabled=True, reserveTokens=2000, keepRecentTokens=20),
    )

    result = asyncio.run(
        compaction.compact(
            prep,
            _fake_model(),
            "test-key",
            customInstructions="keep migration decisions",
            streamFn=fake_stream,
        )
    )
    assert "merged summary" in result.summary
    assert len(captured_options) == 1
    assert captured_options[0].maxTokens is None
    assert "Additional focus: keep migration decisions" in str(captured_contexts[0])


def test_tui_simple_visible_width_fast_path_for_box_drawing():
    assert tui_utils.simpleVisibleWidth("╭─╮\t█░") == 8
    assert tui_utils.visibleWidth("\x1b[31m│ row 0001 │\x1b[0m") == 12
    assert tui_utils.visibleWidth("│日本│") == 6
    assert tui_utils.visibleWidth("│\u0301│") == 2


def test_session_manager_get_session_name_incremental_cache():
    sm = SessionManager.inMemory()
    assert sm.getSessionName() is None
    sm.appendModelChange("openai", "gpt-5")
    assert sm.getSessionName() is None
    sm.appendSessionInfo("first title")
    assert sm.getSessionName() == "first title"
    sm.appendModelChange("openai", "gpt-5.1")
    assert sm.getSessionName() == "first title"
    sm.appendSessionInfo("   ")
    assert sm.getSessionName() is None
    sm.appendSessionInfo("second title")
    assert sm.getSessionName() == "second title"
