"""Tool-state equivalence and transports that can add but not remove tools."""
from misaka.ai.types import SystemMessage, Tool, UserMessage
from misaka.ai.utils.transcript import (
    declarationsEqual,
    getToolStateChanges,
    resolveTranscriptTools,
)


def tool(name, schema=None):
    return Tool(name=name, description="fixture", parameters=schema or {"type": "object", "properties": {}})


def test_schema_order_is_not_a_change_but_arrays_and_types_are_significant():
    before = tool("a", {"properties": {"x": {"type": "string", "enum": ["a", "b"]}}, "type": "object"})
    after = tool("a", {"type": "object", "properties": {"x": {"enum": ["a", "b"], "type": "string"}}})
    delta = getToolStateChanges([before], [after])
    assert not delta.toolsAdded and not delta.toolsRemoved
    assert list(before.parameters) == ["properties", "type"]
    assert not declarationsEqual(tool("a", {"enum": ["x", "y"]}), tool("a", {"enum": ["y", "x"]}))
    assert not declarationsEqual(tool("a", {"const": False}), tool("a", {"const": 0}))


def stream_history():
    return [
        SystemMessage(content="", toolsAdded=[tool("a")], timestamp=0),
        UserMessage(content="first", timestamp=1),
        SystemMessage(content="", toolsAdded=[tool("b")], timestamp=2),
        SystemMessage(content="", toolsRemoved=[{"name": "a"}], timestamp=3),
        SystemMessage(content="", toolsAdded=[tool("c")], timestamp=4),
    ]


def test_additions_after_last_removal_keep_their_position():
    full = resolveTranscriptTools(stream_history(), False)
    assert [t.name for t in full.requestTools] == ["b", "c"]
    incremental = resolveTranscriptTools(stream_history(), True)
    assert [t.name for t in incremental.requestTools] == ["b"]
    assert incremental.foldedSystemMessages == 3
