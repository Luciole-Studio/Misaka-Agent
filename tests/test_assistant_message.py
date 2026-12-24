"""Translated from pi's ``coding-agent/test/assistant-message.test.ts`` (v1.1.0).

MISAKA fork (D1): "collapses individual thinking runs when clicked" is not ported; only the fullscreen renderer delivers
clicks.
"""

from __future__ import annotations

import re
import time
from typing import Any

import pytest

from misaka.ai.types import AssistantMessage
from misaka.modes.interactive.components.assistant_message import (
    AssistantMessageComponent,
)
from misaka.modes.interactive.components.user_message import UserMessageComponent
from misaka.modes.interactive.theme.theme import initTheme
from misaka.utils.ansi import stripAnsi

OSC133_ZONE_START = "\x1b]133;A\x07"
OSC133_ZONE_END = "\x1b]133;B\x07"
OSC133_ZONE_FINAL = "\x1b]133;C\x07"


def createAssistantMessage(content: list[dict[str, Any]], stopReason: str = "stop") -> AssistantMessage:
    return AssistantMessage.model_validate(
        {
            "role": "assistant",
            "content": content,
            "api": "openai-responses",
            "provider": "openai",
            "model": "gpt-4o-mini",
            "usage": {
                "input": 0,
                "output": 0,
                "cacheRead": 0,
                "cacheWrite": 0,
                "totalTokens": 0,
                "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0},
            },
            "stopReason": stopReason,
            "timestamp": int(time.time() * 1000),
        }
    )


@pytest.fixture(autouse=True)
def dark_theme():
    initTheme("dark")


@pytest.mark.parametrize("diagnostics", [None, [
    {"type": "provider_transport_failure", "error": {"name": "EarlierWebSocketError"}},
]])
def test_legacy_error_ignores_websocket_fallback(diagnostics):
    message = {"role": "assistant", "content": [], "stopReason": "error", "errorMessage": ""}
    if diagnostics is not None:
        message["diagnostics"] = diagnostics
    assert "Error: Unknown error" in stripAnsi("\n".join(AssistantMessageComponent(message).render(80)))


def test_displayed_request_error_uses_only_the_type_and_reaches_non_tui_consumers():
    from misaka.ai.utils.diagnostics import displayedRequestError
    from misaka.core.compaction.compaction import getSummarizationFailure
    from misaka.core.network.todo import _turn_failure
    from misaka.modes.interactive.program_status_reporter import ProgramStatusReporter

    message = createAssistantMessage([], stopReason="error")
    message.errorMessage = ""
    from misaka.ai.utils.diagnostics import recordEmptyProviderFailureDiagnostic

    try:
        raise OSError("network unreachable")
    except OSError as cause:
        try:
            raise RuntimeError("") from cause
        except RuntimeError as outer:
            recordEmptyProviderFailureDiagnostic(message, outer)

    expected = "RuntimeError"
    assert displayedRequestError(message) == expected
    assert stripAnsi("\n".join(AssistantMessageComponent(message).render(120))).strip() == f"Error: {expected}"
    assert _turn_failure({"messages": [message]}) == ("error", expected, None, "request error")
    assert getSummarizationFailure(message, "Compaction") == f"Compaction failed: {expected}"

    reported = []
    reporter = ProgramStatusReporter(lambda: None, lambda: None)
    reporter.report = lambda: reported.append(dict(reporter.runResult))
    reporter.handleEvent({"type": "message_end", "message": message})
    assert reported[-1] == {"state": "error", "message": expected}


def test_empty_failure_diagnostic_skips_aborted():
    from misaka.ai.utils.diagnostics import (
        recordEmptyProviderFailureDiagnostic,
    )

    aborted = createAssistantMessage([], stopReason="aborted")
    aborted.errorMessage = ""
    recordEmptyProviderFailureDiagnostic(aborted, RuntimeError(""))
    assert not aborted.diagnostics


def test_empty_failure_diagnostic_omits_implicit_context_and_preserves_whitespace_error_message():
    from misaka.ai.utils.diagnostics import (
        displayedRequestError,
        recordEmptyProviderFailureDiagnostic,
    )

    message = createAssistantMessage([], stopReason="error")
    message.errorMessage = "   \n"
    try:
        try:
            raise ConnectionResetError("reset by peer")
        except ConnectionResetError:
            raise RuntimeError("")  # noqa: B904 - intentionally tests implicit exception context
    except RuntimeError as outer:
        recordEmptyProviderFailureDiagnostic(message, outer)

    assert message.errorMessage == "   \n"
    assert displayedRequestError(message) == "RuntimeError"
    assert message.diagnostics[-1].error.message == ""


@pytest.mark.parametrize(("name", "expected"), [("ReadError", "ReadError"), (None, "Unknown error")])
def test_legacy_terminal_diagnostic_never_displays_its_nested_detail(name, expected):
    message = {"role": "assistant", "content": [], "stopReason": "error", "errorMessage": "",
               "diagnostics": [{"type": "provider_request_failure",
                                "error": {"name": name, "message": "private nested error detail"}}]}
    assert stripAnsi("\n".join(AssistantMessageComponent(message).render(120))).strip() == f"Error: {expected}"


def test_displayed_request_error_reaches_tree_selector_and_subagent():
    from types import SimpleNamespace

    from misaka.ai.utils.diagnostics import (
        displayedRequestError,
        recordEmptyProviderFailureDiagnostic,
    )
    from misaka.core.subagent.child import _terminal_error
    from misaka.modes.interactive.components.tree_selector import TreeList

    message = createAssistantMessage([], stopReason="error")
    message.errorMessage = ""
    recordEmptyProviderFailureDiagnostic(message, TimeoutError(""))
    expected = "TimeoutError"
    assert displayedRequestError(message) == expected

    dumped = message.model_dump()
    assert _terminal_error([dumped]) == expected

    node = SimpleNamespace(
        entry={"type": "message", "id": "m1", "message": dumped},
        children=[],
        label=None,
    )
    tree = TreeList([node], None, 20)
    rendered = stripAnsi(tree.getEntryDisplayText(node, False))
    assert expected in rendered and "(no content)" not in rendered
    assert tree.getEntryCopyText(node) == expected


def test_displayed_request_error_reaches_the_reading_engine():
    from types import SimpleNamespace

    from misaka.ai.utils.diagnostics import (
        displayedRequestError,
        recordEmptyProviderFailureDiagnostic,
    )
    from misaka.extensions.reading.engine import _stop_reason

    message = createAssistantMessage([], stopReason="error")
    message.errorMessage = ""
    recordEmptyProviderFailureDiagnostic(message, TimeoutError(""))
    expected = "TimeoutError"
    assert displayedRequestError(message) == expected

    dumped = message.model_dump()
    assert _stop_reason(SimpleNamespace(messages=[dumped])) == f"the provider reported: {expected}"


async def test_agent_run_failure_and_turn_end_preserve_empty_exception_name():
    from misaka.agent.agent import Agent
    from misaka.ai.types import Model
    from misaka.ai.utils.diagnostics import displayedRequestError

    async def failing_stream(_model, _context, _options):
        raise ConnectionRefusedError("")

    model = Model(
        id="gpt-5-codex",
        name="GPT-5 Codex",
        api="openai-codex-responses",
        provider="openai-codex",
        baseUrl="https://chatgpt.com/backend-api",
        reasoning=False,
        input=["text"],
        cost={"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
        contextWindow=128000,
        maxTokens=4096,
    )
    agent = Agent({"initialState": {"model": model}, "streamFn": failing_stream})
    await agent.prompt("hi")
    last = agent.state.messages[-1]
    assert last.stopReason == "error" and last.errorMessage == ""
    assert displayedRequestError(last) == "ConnectionRefusedError"
    assert agent.state.errorMessage == "ConnectionRefusedError"


async def test_bedrock_empty_transport_error_records_provider_request_failure():
    from unittest.mock import patch

    from misaka.ai.api import bedrock_converse_stream
    from misaka.ai.types import Model, TranscriptContext, UserMessage
    from misaka.ai.utils.diagnostics import displayedRequestError

    class BrokenClient:
        def __init__(self, _config):
            pass

        async def send(self, *_args, **_kwargs):
            raise TimeoutError("")

    model = Model(
        id="anthropic.claude-3-5-sonnet",
        name="Claude",
        api="bedrock-converse-stream",
        provider="amazon-bedrock",
        baseUrl="https://bedrock-runtime.us-east-1.amazonaws.com",
        reasoning=False,
        input=["text"],
        cost={"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
        contextWindow=200000,
        maxTokens=4096,
    )
    ctx = TranscriptContext(messages=[UserMessage(role="user", content="hi", timestamp=1)])
    with patch.object(bedrock_converse_stream._bedrock_sdk, "BedrockRuntimeClient", BrokenClient):
        stream = bedrock_converse_stream.stream(model, ctx)
        result = await stream.result()
    assert result.stopReason == "error" and result.errorMessage == ""
    assert displayedRequestError(result) == "TimeoutError"


def test_adds_osc_133_zone_markers_to_assistant_messages_without_tool_calls():
    component = AssistantMessageComponent(createAssistantMessage([{"type": "text", "text": "hello"}]))
    lines = component.render(40)

    assert len(lines) != 0
    assert OSC133_ZONE_START in lines[0]
    assert lines[len(lines) - 1].startswith(OSC133_ZONE_END + OSC133_ZONE_FINAL)


def test_does_not_add_osc_133_zone_markers_when_assistant_message_contains_tool_calls():
    component = AssistantMessageComponent(
        createAssistantMessage(
            [
                {"type": "text", "text": "calling tool"},
                {"type": "toolCall", "id": "tool-1", "name": "read", "arguments": {"path": "file.txt"}},
            ]
        )
    )
    rendered = "\n".join(component.render(60))

    assert OSC133_ZONE_START not in rendered
    assert OSC133_ZONE_END not in rendered
    assert OSC133_ZONE_FINAL not in rendered


def test_renders_length_stops_with_neutral_truncation_wording():
    component = AssistantMessageComponent(
        createAssistantMessage([{"type": "thinking", "thinking": "private reasoning"}], stopReason="length"),
        True,
    )
    rendered = "\n".join(component.render(80))

    assert "Thinking..." in rendered
    assert "Response was truncated before completion." in rendered


def test_coalesces_adjacent_thinking_blocks_into_one_hidden_thinking_label():
    component = AssistantMessageComponent(
        createAssistantMessage(
            [
                {"type": "thinking", "thinking": "first thought"},
                {"type": "thinking", "thinking": ""},
                {"type": "thinking", "thinking": "second thought"},
                {"type": "text", "text": "answer"},
            ]
        ),
        True,
    )
    rendered = stripAnsi("\n".join(component.render(80)))

    assert len(re.findall(r"Thinking\.\.\.", rendered)) == 1
    assert "answer" in rendered


def test_uses_configured_output_padding_for_text_and_thinking():
    component = AssistantMessageComponent(
        createAssistantMessage(
            [
                {"type": "text", "text": "hello"},
                {"type": "thinking", "thinking": "reasoning"},
            ]
        ),
        False,
        None,
        "Thinking...",
        1,
    )
    lines = [stripAnsi(line) for line in component.render(80)]

    assert any(" hello" in line for line in lines)
    assert any(" reasoning" in line for line in lines)

    component.setOutputPad(0)
    updatedLines = [stripAnsi(line) for line in component.render(80)]
    assert any(line.startswith("hello") for line in updatedLines)
    assert any(line.startswith("reasoning") for line in updatedLines)


def test_chains_markdown_transformers_in_registration_order():
    calls: list[str] = []
    message = createAssistantMessage([{"type": "text", "text": "The result is $x^2$."}])

    def formula(markdown: str, context: Any) -> str:
        calls.append("formula")
        assert context == {"messageType": "assistant", "isStreaming": False, "availableWidth": 78}
        return markdown.replace("$x^2$", "x²")

    def suffix(markdown: str, _context: Any) -> str:
        calls.append("suffix")
        return f"{markdown} Done."

    component = AssistantMessageComponent(message, False, None, "Thinking...", 1, [formula, suffix])

    assert "The result is x². Done." in stripAnsi("\n".join(component.render(80)))
    assert calls == ["formula", "suffix"]


def test_identifies_partial_assistant_markdown_as_streaming():
    streamingStates: list[bool] = []
    message = createAssistantMessage([{"type": "text", "text": "partial"}])

    def transform(markdown: str, context: Any) -> str:
        streamingStates.append(context["isStreaming"])
        return markdown if context["isStreaming"] else f"{markdown} transformed"

    component = AssistantMessageComponent(None, False, None, "Thinking...", 1, [transform])

    component.updateContent(message, True)
    assert "transformed" not in stripAnsi("\n".join(component.render(80)))

    component.updateContent(message, False)
    assert "partial transformed" in stripAnsi("\n".join(component.render(80)))
    assert streamingStates == [True, False]


def test_reapplies_markdown_transformers_when_available_width_changes():
    availableWidths: list[int] = []

    def transform(markdown: str, context: Any) -> str:
        availableWidths.append(context["availableWidth"])
        return f"{markdown} ({context['availableWidth']})"

    component = AssistantMessageComponent(
        createAssistantMessage([{"type": "text", "text": "answer"}]), False, None, "Thinking...", 1, [transform]
    )

    assert "answer (78)" in stripAnsi("\n".join(component.render(80)))
    component.render(80)
    assert "answer (58)" in stripAnsi("\n".join(component.render(60)))
    assert availableWidths == [78, 58]


def test_continues_the_markdown_transformer_chain_when_a_transformer_throws():
    calls: list[str] = []

    def first(markdown: str, _context: Any) -> str:
        calls.append("first")
        return markdown.replace("still", "remains")

    def broken(_markdown: str, _context: Any) -> str:
        calls.append("throw")
        raise RuntimeError("broken transformer")

    def last(markdown: str, _context: Any) -> str:
        calls.append("last")
        return f"{markdown} after error"

    component = AssistantMessageComponent(
        createAssistantMessage([{"type": "text", "text": "still visible"}]),
        False,
        None,
        "Thinking...",
        1,
        [first, broken, last],
    )

    assert "remains visible after error" in stripAnsi("\n".join(component.render(80)))
    assert calls == ["first", "throw", "last"]


def test_transforms_text_and_thinking_markdown_without_mutating_the_original_message():
    message = createAssistantMessage(
        [
            {"type": "text", "text": "answer"},
            {"type": "thinking", "thinking": "reasoning"},
        ]
    )
    component = AssistantMessageComponent(
        message, False, None, "Thinking...", 1, [lambda markdown, context: f"{context['messageType']}:{markdown}"]
    )

    rendered = stripAnsi("\n".join(component.render(80)))
    assert "assistant:answer" in rendered
    assert "assistant-thinking:reasoning" in rendered
    assert [block.model_dump(exclude_none=True) for block in message.content] == [
        {"type": "text", "text": "answer"},
        {"type": "thinking", "thinking": "reasoning"},
    ]


def test_uses_configured_output_padding_for_user_messages():
    paddedComponent = UserMessageComponent("hello", None, 1)
    paddedLines = [stripAnsi(line) for line in paddedComponent.render(40)]
    assert any(line.startswith(" hello") for line in paddedLines)

    unpaddedComponent = UserMessageComponent("hello", None, 0)
    unpaddedLines = [stripAnsi(line) for line in unpaddedComponent.render(40)]
    assert any(line.startswith("hello") for line in unpaddedLines)
