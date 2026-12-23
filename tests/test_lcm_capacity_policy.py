"""Budget boundaries use native projection identity, whole tool groups and final request shape."""

from types import SimpleNamespace

import pytest

from misaka.extensions.misaka_lcm.host import context_engine as ce
from misaka.extensions.misaka_lcm.native.usage_anchor import (
    anchored_context_tokens,
    capture_usage_anchor,
)
from misaka.extensions.misaka_lcm.vendor.tokens import (
    count_message_tokens,
    count_tokens,
)


def test_an_anchor_does_not_certify_a_changed_prefix():
    messages = [
        {"role": "user", "content": "old"},
        {"role": "user", "content": "question"},
    ]
    anchor = capture_usage_anchor(410, 9, messages)
    assert anchored_context_tokens(messages, anchor) == 419
    changed = [{"role": "user", "content": "changed"}, messages[1]]
    assert anchored_context_tokens(changed, anchor) is None


def test_capacity_holds_visible_nodes_without_refilling_on_a_small_tool_result():
    from misaka.extensions.misaka_lcm.host.capacity import choose_layout

    frames = [(1, "A " * 140), (2, "B " * 200), (3, "C " * 80)]
    from misaka.extensions.misaka_lcm.host.capacity import SEP

    prior = [1, 3]
    stable_cost = sum(count_tokens(text) + count_tokens(SEP) + 4 for key,text in frames if key in prior)
    target = stable_cost + 80 + 100 + 455 + 5
    for tail_cost in (425, 360, 455, 390, 405):
        chosen = choose_layout(
            frames, prior, [80, 100, tail_cost], cap=target+104, headroom=104
        )
        assert chosen.nodes == [1, 3]
        assert chosen.start == 0
        assert chosen.used <= target


def test_recovery_keeps_the_last_complete_tool_batch_and_the_objective():
    from misaka.extensions.misaka_lcm.host.capacity import choose_layout, group_tail

    calls = [
        {"role": "assistant", "tool_calls": [{"id": "A"}, {"id": "B"}]},
        {"role": "tool", "tool_call_id": "A", "content": "a " * 40},
        {"role": "tool", "tool_call_id": "B", "content": "b " * 40},
    ]
    groups = group_tail([{"role": "assistant", "content": "x " * 300}, *calls])
    assert groups[-1] == calls
    price = [sum(count_message_tokens(x) for x in g) for g in groups]
    # Require the exact space for the tool batch and one frame. Tokenizers may price runs
    # of repeated characters differently (the offline fallback estimates UTF-8 bytes).
    from misaka.extensions.misaka_lcm.host.capacity import SEP

    frame = "z " * 180
    target = price[-1] + count_tokens(frame) + count_tokens(SEP) + 4
    decision = choose_layout([(11, frame)], [11], price, cap=target+30, headroom=30)
    assert decision.start == 1 and decision.nodes == [11]
    with pytest.raises(ValueError, match="capacity"):
        choose_layout([], [], price, cap=price[-1] - 1, headroom=0)


def test_recovery_rejects_disconnected_tool_results():
    from misaka.extensions.misaka_lcm.host.capacity import group_tail

    with pytest.raises(ValueError, match="tool"):
        group_tail([{"role": "tool", "tool_call_id": "orphan", "content": "saved"}])


def test_unselected_nodes_are_not_permanently_suppressed():
    from misaka.extensions.misaka_lcm.host.capacity import choose_layout

    frames = [(1, "a " * 80), (3, "b " * 60)]
    assert choose_layout(frames, [], [100], cap=1500, headroom=100).nodes == [1, 3]
    assert choose_layout(frames, None, [100], cap=1500, headroom=100).nodes == [1, 3]


def test_final_wire_checks_charge_actual_tools_reasoning_and_transient_content():
    from misaka.extensions.misaka_lcm.host.capacity import (
        payload_tokens,
        validate_request,
    )

    payload = {
        "messages": [
            {"role": "system", "content": "rules " * 55},
            {
                "role": "assistant",
                "content": "answer",
                "reasoning_content": "reason " * 500,
            },
        ],
        "tools": [
            {
                "type": "function",
                "function": {"name": "long", "description": "doc " * 200},
            }
        ],
    }
    assert payload_tokens(payload) >= count_tokens("rules " * 55) + count_tokens(
        "reason " * 500
    )
    validate_request(payload, SimpleNamespace(contextWindow=4096), reserve=256)
    payload["messages"].append({"role": "user", "content": "extra " * 4300})
    with pytest.raises(ValueError, match="capacity"):
        validate_request(payload, SimpleNamespace(contextWindow=4096), reserve=256)


def test_checkpoint_declares_overflow_and_visible_layout(tmp_path, monkeypatch):
    from test_lcm_entry_rows import tool_turn
    from test_project_lcm import session, summary

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LCM_MAX_ASSEMBLY_TOKENS", "830")
    monkeypatch.setenv("LCM_EMBEDDINGS_ENABLED", "false")
    monkeypatch.setenv("LCM_ASSERTION_EXTRACTION_ENABLED", "false")
    ctx = session(tmp_path / "research")
    try:
        node = summary(ctx)
        for i in range(4):
            tool_turn(ctx, str(i), "evidence " * 260, i + 1)
        built = ce.bound_engine(ctx)
        monkeypatch.setattr(built, "_fresh_tail_start", lambda values: 0)
        native = ctx.sessionManager.buildSessionContext().messages
        prepared = ce.prepare(
            {"messages": native, "reason": "overflow", "preflight": True}, ctx
        )
        outcome = ce.compact(prepared)
        assert outcome.details["contextChange"] == "overflow_recovery"
        layout = outcome.details["lcm"]["layout"]
        assert layout["visible"] == [node.node_id]
        assert layout["budget"]["headroom_tokens"] > 0
        assert outcome.contextSummaries == [0]
        assert outcome.contextMessages[-1]["toolCallId"] == "3"
        assert outcome.contextMessages[-2]["content"][0]["id"] == "3"
        assert len(native) > len(outcome.contextMessages)
        assert len(ctx.sessionManager.buildSessionContext().messages) == len(native)
    finally:
        ce.close_all()


def test_mismatched_receipts_cannot_form_a_batch():
    from misaka.extensions.misaka_lcm.host.capacity import group_tail

    call = {"role": "assistant", "tool_calls": [{"id": "A"}]}
    receipt = {"role": "tool", "tool_call_id": "A", "content": "kept"}
    for wrong in ([call, {**receipt, "tool_call_id": "B"}], [call, receipt, receipt]):
        with pytest.raises(ValueError, match="tool"):
            group_tail(wrong)


def test_visible_choice_requires_exact_frames_and_explicit_positions():
    from misaka.core.platform.prompt_guard import untrusted
    from misaka.extensions.misaka_lcm.host.capacity import stored_visible

    frame = "[Recent Summary (d0, node 1)]\nmaterial UNTRUSTED-DATA\n[Expand for details: saved]"
    cp = {
        "contextMessages": [
            {"role": "user", "content": untrusted("lcm:compaction:a", frame)}
        ],
        "contextSummaries": [0],
        "details": {"lcm": {"nodes": [{"id": 1, "depth": 0, "frame": frame}]}},
    }
    assert stored_visible(cp, [(99, frame)]) == [99]
    cp["contextMessages"][0]["content"] = (
        frame.partition("\n")[0] + "\nfrom an unrelated quote"
    )
    assert stored_visible(cp, [(99, frame)]) is None
    cp["contextSummaries"] = []
    assert stored_visible(cp, [(99, frame)]) == []
    cp.pop("contextSummaries")
    assert stored_visible(cp, [(99, frame)]) is None


def test_kept_objective_survives_two_real_overflows_and_yields_to_a_new_turn(
    tmp_path, monkeypatch
):
    from test_lcm_entry_rows import tool_turn
    from test_project_lcm import say, session, summary

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LCM_MAX_ASSEMBLY_TOKENS", "830")
    monkeypatch.setenv("LCM_EMBEDDINGS_ENABLED", "false")
    monkeypatch.setenv("LCM_ASSERTION_EXTRACTION_ENABLED", "false")
    ctx = session(tmp_path / "research")
    try:
        summary(ctx)
        built = ce.bound_engine(ctx)
        monkeypatch.setattr(built, "_fresh_tail_start", lambda values: 0)
        manager = ctx.sessionManager
        say(ctx, "original task")
        heads = []
        for turn in range(3):
            if turn == 2:
                say(ctx, "revised task")
            for i in range(4):
                tool_turn(ctx, f"{turn}-{i}", "new evidence " * 140, turn * 4 + i)
            event = {
                "messages": manager.buildSessionContext().messages,
                "preflight": True,
                "reason": "overflow",
            }
            result = ce.compact(ce.prepare(event, ctx))
            manager.appendCompaction(
                result.summary,
                result.firstKeptEntryId,
                result.tokensBefore,
                details=result.details,
                contextMessages=result.contextMessages,
                contextSummaries=result.contextSummaries,
            )
            heads.append(ce.read_field(result.contextMessages[0], "content"))
            assert not built._last_overflow_recovery_failed
        assert heads[0] == heads[1] and heads[0].count("original task") == 1
        assert "original task" not in heads[2] and "revised task" in heads[2]
    finally:
        ce.close_all()


async def test_final_sdk_callback_checks_the_post_extension_payload_and_routed_window(
    tmp_path, monkeypatch
):
    from test_lcm_closed_tool_batches import batch_model

    from misaka.core.sdk import createAgentSession
    from misaka.core.session_manager import SessionManager
    from misaka.extensions.misaka_lcm.host.capacity import validate_request

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    model = batch_model()
    manager = SessionManager.inMemory(cwd=str(tmp_path))
    session = (
        await createAgentSession(
            {
                "cwd": str(tmp_path),
                "agentDir": str(tmp_path / "agent"),
                "model": model,
                "sessionManager": manager,
            }
        )
    )["session"]
    try:

        async def update(self, payload):
            return {
                **payload,
                "messages": [{"role": "user", "content": "post-hook " * 2000}],
            }

        runner = session._extensionRunner
        monkeypatch.setattr(
            type(runner),
            "hasHandlers",
            lambda self, event: event == "before_provider_request",
        )
        monkeypatch.setattr(type(runner), "emitBeforeProviderRequest", update)
        session._contextPayloadGuard = validate_request
        inp = {"messages": [{"role": "user", "content": "original"}]}
        assert (await session.agent.onPayload(inp, model))["messages"] != inp[
            "messages"
        ]
        smaller = model.model_copy(update={"contextWindow": 1000})
        with pytest.raises(ValueError, match="capacity"):
            await session.agent.onPayload(inp, smaller)
    finally:
        session.dispose()


def test_protected_work_survives_an_assistant_first_suffix_on_chat_routes():
    from misaka.extensions.misaka_lcm.host.capacity import Assembly

    model = SimpleNamespace(_latest_user_context_anchor=lambda *_: None)
    tail = [
        {"role": "assistant", "content": "saved computation"},
        {"role": "user", "content": "continue"},
    ]
    policy = Assembly(None, "task", "route", 1000, 0, 0.1, False)
    assert policy.render(model, None, tail, [], tail) == tail
    policy.requires_leading_user = True
    assert policy.render(model, None, tail, [], tail) == tail[1:]


def test_dynamic_window_pricing_uses_real_template_tools_and_provider_input_shape(
    tmp_path, monkeypatch
):
    from test_lcm_closed_tool_batches import batch_model
    from test_project_lcm import say, session

    from misaka.extensions.misaka_lcm.host.capacity import chat_tokens

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    ctx = session(tmp_path / "project")
    try:
        ctx.model = batch_model()
        say(ctx, "question")
        messages = ctx.sessionManager.buildSessionContext().messages
        tools = [
            {
                "name": "lookup",
                "description": "check evidence " * 400,
                "parameters": {"type": "object"},
            }
        ]
        event = {
            "messages": messages,
            "tools": tools,
            "systemPrompt": "instructions " * 80,
            "reason": "manual",
        }
        prepared = ce.prepare(event, ctx)
        actual = chat_tokens(ctx.model, messages, event["systemPrompt"], tools)
        assert actual == prepared.tokens and actual > 880
        updated = ce.prepare({**event, "tools": []}, ctx)
        assert updated.route != prepared.route and updated.tokens < actual
    finally:
        ce.close_all()
