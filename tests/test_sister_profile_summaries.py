"""Tests for fingerprint-cached Sister summaries, summary.model fallback, and DESCRIBE+SOUL reader."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

from misaka.core import wiring
from misaka.core.network import profile_summary, roster
from misaka.core.network.wiring import network


def test_summary_model_four_level_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    settings_path = tmp_path / "settings.json"

    from misaka.config import product

    # Level 3: falls back to global default provider/model.
    settings_path.write_text(json.dumps({"defaultProvider": "openai", "defaultModel": "gpt-5.4"}), encoding="utf-8")
    product._settings_cache = None
    assert profile_summary.resolve_summary_model_ref() == "openai/gpt-5.4"

    # Level 2: subagents.small_fast_model overrides global default.
    settings_path.write_text(
        json.dumps({"defaultProvider": "openai", "defaultModel": "gpt-5.4", "subagents": {"small_fast_model": "openai/gpt-4o-mini"}}),
        encoding="utf-8",
    )
    product._settings_cache = None
    assert profile_summary.resolve_summary_model_ref() == "openai/gpt-4o-mini"

    # Level 1: summary.model takes top priority.
    settings_path.write_text(
        json.dumps({
            "defaultProvider": "openai",
            "defaultModel": "gpt-5.4",
            "subagents": {"small_fast_model": "openai/gpt-4o-mini"},
            "summary": {"model": "anthropic/claude-haiku-4-5"},
        }),
        encoding="utf-8",
    )
    product._settings_cache = None
    assert profile_summary.resolve_summary_model_ref() == "anthropic/claude-haiku-4-5"


def test_fingerprint_cache_invalidates_on_obsidian_edit_without_touching_source(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    root = tmp_path / "profiles" / "sisters"
    folder = root / "Katie"
    folder.mkdir(parents=True)
    # Pure Chinese Markdown without YAML frontmatter, well beyond 200 characters.
    describe_text = (
        "# 体育社会学研究导师\n"
        "- 专长：中国职业足球球迷组织、民族志田野调查、媒介话语分析与质性访谈。\n"
        "- 任务范围：研究设计评审、文献综述梳理、访谈提纲设计与编码核查。\n"
        + ("补充研究背景说明。" * 40)
        + "\n- 远超两百字截断线的尾部核心标记：BEYOND_200_MARKER_CONFIRMED\n"
    )
    soul_text = "# 说话风格\n温和严谨，先给结论再拆论证步骤。\n"
    (folder / "DESCRIBE.md").write_text(describe_text, encoding="utf-8")
    (folder / "SOUL.md").write_text(soul_text, encoding="utf-8")
    orig_describe_bytes = (folder / "DESCRIBE.md").read_bytes()
    orig_soul_bytes = (folder / "SOUL.md").read_bytes()

    desc, body, _enc, d_bytes = roster.describe_with_meta("Katie", root=str(root))
    soul, _senc, s_bytes = roster.read_soul("Katie", root=str(root))
    fp = profile_summary.profile_fingerprint(d_bytes, s_bytes)

    # First read returns clean structural summary immediately.
    info1 = profile_summary.get_summary(
        "Katie", str(root), description=desc, describe_body=body, soul_body=soul,
        describe_bytes=d_bytes, soul_bytes=s_bytes, allow_background=False,
    )
    assert info1["source"] == "structural"
    assert "体育社会学研究导师" in info1["summary"]

    # Simulate cached semantic summary written by background model refresh.
    cache_key = str(profile_summary.home.folded(os.path.join(str(root), "Katie")))
    profile_summary._save_cache_entry(cache_key, {"id": "Katie", "hash": fp, "summary": "专攻体育社会学与质性访谈，风格温和严谨。", "source": "llm"})
    info2 = profile_summary.get_summary(
        "Katie", str(root), description=desc, describe_body=body, soul_body=soul,
        describe_bytes=d_bytes, soul_bytes=s_bytes, allow_background=False,
    )
    assert info2["source"] == "llm"
    assert info2["summary"] == "专攻体育社会学与质性访谈，风格温和严谨。"

    # User edits SOUL.md in Obsidian -> hash changes -> stale LLM summary is NOT reused!
    new_soul = "# 说话风格\n改为犀利反方红队评审风格。\n"
    (folder / "SOUL.md").write_text(new_soul, encoding="utf-8")
    soul2, _, s_bytes2 = roster.read_soul("Katie", root=str(root))
    info3 = profile_summary.get_summary(
        "Katie", str(root), description=desc, describe_body=body, soul_body=soul2,
        describe_bytes=d_bytes, soul_bytes=s_bytes2, allow_background=False,
    )
    assert info3["source"] == "structural"
    assert info3["stale"] is True
    # Source DESCRIBE.md was never mutated by caching.
    assert (folder / "DESCRIBE.md").read_bytes() == orig_describe_bytes
    assert orig_soul_bytes != s_bytes2


async def test_misaka_sister_view_reads_both_describe_and_soul_and_auto_decodes_gbk(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    root = tmp_path / "profiles" / "sisters"
    folder = root / "Katie"
    folder.mkdir(parents=True)
    long_describe = ("# 成都球迷田野研究\n" + ("方法论铺垫与文献回顾句子。" * 35) + "\n核心核验标记：MARKER_AT_CHAR_500_PLUS")
    assert long_describe.index("MARKER_AT_CHAR_500_PLUS") > 350
    (folder / "DESCRIBE.md").write_bytes(long_describe.encode("gbk"))
    (folder / "SOUL.md").write_text("# 风格\n像耐心的人文社科导师一样交流。", encoding="utf-8")

    collector = wiring.ToolCollector()
    network._install(collector, SimpleNamespace())
    tool = next(t for t in collector.tools if t.name == "misaka_sister_view")

    with patch.dict(network.CFG, profiles_root=str(root)):
        res = await tool.execute("call-1", {"sister": "Katie"}, None, None, SimpleNamespace(cwd=str(tmp_path)))
    text = res["content"][0]["text"]
    assert "MARKER_AT_CHAR_500_PLUS" in text
    assert "像耐心的人文社科导师一样交流" in text
    assert "gb18030" in text


async def test_refresh_summary_now_uses_real_model_runtime_contract(tmp_path, monkeypatch):
    from misaka.ai.types import (
        AssistantMessage,
        Model,
        ModelCost,
        TextContent,
        Usage,
        UsageCost,
    )
    from misaka.config import product

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    (tmp_path / "settings.json").write_text(
        json.dumps({"summary": {"model": "openai/gpt-4o-mini"}}),
        encoding="utf-8",
    )
    product._settings_cache = None

    root = tmp_path / "profiles" / "sisters"
    folder = root / "Katie"
    folder.mkdir(parents=True)
    (folder / "DESCRIBE.md").write_text("# 体育社会学导师\n专攻足球球迷民族志与媒介话语分析。\n", encoding="utf-8")
    (folder / "SOUL.md").write_text("# 风格\n细致耐心，重视一手田野证据。\n", encoding="utf-8")

    fake_model = Model(
        id="gpt-4o-mini",
        name="GPT-4o mini",
        api="openai-responses",
        provider="openai",
        baseUrl="https://api.openai.com/v1",
        reasoning=False,
        input=["text"],
        cost=ModelCost(input=0, output=0, cacheRead=0, cacheWrite=0),
        contextWindow=128000,
        maxTokens=4096,
    )
    calls: list[tuple[str, str, int | None]] = []

    class _StubRuntime:
        def getModel(self, provider: str, model_id: str):
            calls.append(("getModel", f"{provider}/{model_id}", None))
            return fake_model if (provider, model_id) == ("openai", "gpt-4o-mini") else None

        def getModels(self):
            return [fake_model]

        async def completeSimple(self, model, context, options=None):
            calls.append(("completeSimple", model.id, getattr(options, "maxTokens", None)))
            return AssistantMessage(
                content=[TextContent(text="体育社会学导师，专攻足球球迷民族志与媒介话语分析，风格细致耐心且重田野证据。")],
                api=model.api,
                provider=model.provider,
                model=model.id,
                usage=Usage(input=10, output=20, cacheRead=0, cacheWrite=0, totalTokens=30,
                            cost=UsageCost(input=0, output=0, cacheRead=0, cacheWrite=0, total=0)),
                stopReason="stop",
                timestamp=1,
            )

    desc, body, _, d_bytes = roster.describe_with_meta("Katie", root=str(root))
    soul, _, s_bytes = roster.read_soul("Katie", root=str(root))
    fp = profile_summary.profile_fingerprint(d_bytes, s_bytes)
    summary = await profile_summary.refresh_summary_now(
        "Katie",
        str(root),
        fingerprint=fp,
        description=desc,
        describe_body=body,
        soul_body=soul,
        runtime=_StubRuntime(),
    )
    assert summary == "体育社会学导师，专攻足球球迷民族志与媒介话语分析，风格细致耐心且重田野证据。"
    assert ("getModel", "openai/gpt-4o-mini", None) in calls
    assert ("completeSimple", "gpt-4o-mini", 260) in calls

    # Subsequent get_summary hits the exact cached LLM entry with matching 2-file fingerprint.
    cached = profile_summary.get_summary(
        "Katie", str(root), description=desc, describe_body=body, soul_body=soul,
        describe_bytes=d_bytes, soul_bytes=s_bytes, allow_background=False,
    )
    assert cached["source"] == "llm"
    assert cached["summary"] == summary


async def test_partial_sister_view_does_not_pollute_two_file_fingerprint_and_pages_soul(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    root = tmp_path / "profiles" / "sisters"
    folder = root / "Katie"
    folder.mkdir(parents=True)
    (folder / "DESCRIBE.md").write_text("# 档案研究\n擅长地方志与口述史。\n", encoding="utf-8")
    long_soul = "# 风格规范\n" + ("温和细致核对史料。" * 1400) + "\nTAIL_SOUL_MARKER_END"
    assert len(long_soul) > 10_000
    (folder / "SOUL.md").write_text(long_soul, encoding="utf-8")

    # Seed valid 2-file LLM cache.
    d_bytes = (folder / "DESCRIBE.md").read_bytes()
    s_bytes = (folder / "SOUL.md").read_bytes()
    fp = profile_summary.profile_fingerprint(d_bytes, s_bytes)
    cache_key = str(profile_summary.home.folded(os.path.join(str(root), "Katie")))
    profile_summary._save_cache_entry(cache_key, {"id": "Katie", "hash": fp, "summary": "精准缓存摘要", "source": "llm"})

    collector = wiring.ToolCollector()
    network._install(collector, SimpleNamespace())
    view_tool = next(t for t in collector.tools if t.name == "misaka_sister_view")

    with patch.dict(network.CFG, profiles_root=str(root)):
        # Partial read of file="soul" must still compute the 2-file fingerprint and hit the LLM cache!
        soul_p1 = await view_tool.execute("v1", {"sister": "Katie", "file": "soul"}, None, None, SimpleNamespace(cwd=str(tmp_path)))
        soul_p1_text = soul_p1["content"][0]["text"]
        assert "精准缓存摘要" in soul_p1_text
        assert '"next_offset": 10000' in soul_p1_text

        soul_p2 = await view_tool.execute(
            "v2", {"sister": "Katie", "file": "soul", "offset": 10000}, None, None, SimpleNamespace(cwd=str(tmp_path))
        )
        assert "TAIL_SOUL_MARKER_END" in soul_p2["content"][0]["text"]

        # file="both" exposes next_soul_offset and supports soul_offset paging.
        both_p1 = await view_tool.execute("v3", {"sister": "Katie", "file": "both"}, None, None, SimpleNamespace(cwd=str(tmp_path)))
        assert '"next_soul_offset": 10000' in both_p1["content"][0]["text"]
        both_p2 = await view_tool.execute(
            "v4", {"sister": "Katie", "file": "both", "soul_offset": 10000}, None, None, SimpleNamespace(cwd=str(tmp_path))
        )
        assert "TAIL_SOUL_MARKER_END" in both_p2["content"][0]["text"]


async def test_convert_profile_utf8_requires_confirmation_and_converts_gbk_safely(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    root = tmp_path / "profiles" / "sisters"
    folder = root / "Katie"
    folder.mkdir(parents=True)
    original_text = "---\ndescription: 田野档案\n---\n# 简介\n中文研究笔记内容。\n"
    (folder / "DESCRIBE.md").write_bytes(original_text.encode("gbk"))

    collector = wiring.ToolCollector()
    network._install(collector, SimpleNamespace())
    convert_tool = next(t for t in collector.tools if t.name == "misaka_convert_profile_utf8")

    with patch.dict(network.CFG, profiles_root=str(root)):
        refused = await convert_tool.execute(
            "c1", {"sister": "Katie", "file": "describe", "user_confirmed": False}, None, None, SimpleNamespace(cwd=str(tmp_path))
        )
        assert "Refused" in refused["content"][0]["text"]
        # File remained GBK untouched.
        assert (folder / "DESCRIBE.md").read_bytes() == original_text.encode("gbk")

        converted = await convert_tool.execute(
            "c2", {"sister": "Katie", "file": "describe", "user_confirmed": True}, None, None, SimpleNamespace(cwd=str(tmp_path))
        )
        assert "Converted" in converted["content"][0]["text"]
        assert (folder / "DESCRIBE.md").read_text(encoding="utf-8") == original_text
