"""Tests for human-readable approval proposal summaries."""
from misaka.serve.approvals import _format_proposal_summary


def test_format_proposal_summary_prefers_explicit_markdown_or_summary():
    assert _format_proposal_summary("plan", {"plan_markdown": "  # 计划\n  细则  "}) == "# 计划\n  细则"
    assert _format_proposal_summary("plan", {"summary": "简短摘要"}) == "简短摘要"


def test_format_proposal_summary_renders_structured_fields_without_raw_json():
    text = _format_proposal_summary(
        "consent",
        {
            "question": "县志口径是否一致？",
            "reason": "第5页附注排除了外来流民",
            "proposed_action": "收窄结论范围并重算比例",
            "cards": [{"id": "c1"}, {"id": "c2"}],
            "max_calls": 12,
        },
    )
    assert "原问题的前提不成立" in text
    assert "研究问题：县志口径是否一致？" in text
    assert "原因说明：第5页附注排除了外来流民" in text
    assert "拟执行动作：收窄结论范围并重算比例" in text
    assert "任务卡数量：2 项" in text
    assert "预算上限：12" in text
    assert "{" not in text


def test_goal_cli_default_port_reads_valid_env(monkeypatch):
    from misaka.cli.goal import _default_port

    monkeypatch.delenv("MISAKA_DESK_PORT", raising=False)
    assert _default_port() is None
    monkeypatch.setenv("MISAKA_DESK_PORT", "43123")
    assert _default_port() == 43123
    monkeypatch.setenv("MISAKA_DESK_PORT", "invalid")
    assert _default_port() is None
    monkeypatch.setenv("MISAKA_DESK_PORT", "70000")
    assert _default_port() is None
