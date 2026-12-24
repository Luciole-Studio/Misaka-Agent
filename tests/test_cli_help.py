"""Tests for top-level CLI --help ergonomics and hidden internal subcommands."""

from __future__ import annotations

from misaka.cli.app import _parser


def test_top_level_help_hides_internal_plumbing_and_groups_common_commands():
    help_text = _parser().format_help()
    assert "Common commands:" in help_text
    assert "misaka doctor" in help_text
    assert "misaka panel" in help_text
    for internal in ("net-daemon", "card-shell", "ally-card", "ally-bridge"):
        assert internal not in help_text


def test_hidden_internal_subcommands_remain_parseable():
    parser = _parser()
    assert parser.parse_args(["net-daemon"]).cmd == "net-daemon"
    assert parser.parse_args(["ally-bridge"]).cmd == "ally-bridge"
    cs = parser.parse_args(["card-shell", "task-123", "--resume"])
    assert cs.cmd == "card-shell"
    assert cs.task_id == "task-123"
    assert cs.resume is True
    ac = parser.parse_args(["ally-card", "task-456"])
    assert ac.cmd == "ally-card"
    assert ac.task_id == "task-456"
