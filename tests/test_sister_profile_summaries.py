"""Tests for fingerprint-cached Sister summaries, explicit summary.model, and DESCRIBE+SOUL reader."""

from __future__ import annotations

import asyncio
import builtins
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from misaka.core import wiring
from misaka.core.network import profile_summary, roster
from misaka.core.network.wiring import capabilities, network
from misaka.utils import atomic


def _configure_shared(home):
    (home / "settings.json").write_text(
        json.dumps({"summary": {"model": "test/fixture", "include_soul_for": ["Katie"]}}), encoding="utf-8",
    )


def _seed_card(folder, fingerprint, summary):
    policy = profile_summary.CardPolicy.current(folder.name, str(folder.parent))
    assert policy.include_soul and policy.model
    assert profile_summary._save_cache_entry(policy.key, {
        "id": folder.name, "hash": fingerprint, "summary": summary, "source": "llm",
        "include_soul": True, "model": policy.model, "version": profile_summary._CARD_VERSION,
    })


@pytest.fixture
def sister_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    _configure_shared(tmp_path)
    folder = tmp_path / "profiles" / "sisters" / "Katie"
    folder.mkdir(parents=True)
    monkeypatch.setitem(network.CFG, "profiles_root", str(folder.parent))
    return folder


async def _profile_tool(name, **params):
    collector = wiring.ToolCollector()
    network._install(collector, SimpleNamespace())
    tool = next(t for t in collector.tools if t.name == name)
    result = await tool.execute("profile-test", {"sister": "Katie", **params}, None, None, SimpleNamespace())
    return result["content"][0]["text"]


def _deny_profile_read(monkeypatch, denied_path):
    def guarded_open(path, *args, **kwargs):
        if path == str(denied_path) or path == denied_path:
            raise PermissionError(13, "Access denied", str(denied_path))
        return builtins_open(path, *args, **kwargs)

    builtins_open = builtins.open
    monkeypatch.setattr(builtins, "open", guarded_open)


async def _publish_profiles(catalog):
    options = {"sections": {}}
    part = capabilities.SisterCapabilitiesPart("/fixture", catalog=catalog)
    await part.before_agent_start({"systemPromptOptions": options}, None)
    text = options["sections"]["sister_capabilities"]
    body = text.split('<<<UNTRUSTED-DATA name="sister-capabilities">>>\n', 1)[1]
    return json.loads(body.split("\n<<<END-UNTRUSTED-DATA>>>", 1)[0])


async def test_research_catalog_uses_same_two_file_summary_as_sister_view(sister_folder):
    describe = sister_folder / "DESCRIBE.md"
    soul = sister_folder / "SOUL.md"
    describe.write_bytes("# 口述史资料\r\n正文".encode("gbk"))
    soul.write_text("# 核查证据", encoding="utf-8")
    fingerprint = profile_summary.profile_fingerprint(describe.read_bytes(), soul.read_bytes())
    _seed_card(sister_folder, fingerprint, "同一份最新双文件摘要")
    assert "同一份最新双文件摘要" in await _profile_tool("misaka_sister_view", file="both")
    catalog = roster.capability_catalog(root=str(sister_folder.parent))
    profile = next(entry for entry in await _publish_profiles(catalog) if entry["id"] == "Katie")
    assert profile == {"id": "Katie", "description": "", "summary": "同一份最新双文件摘要", "status": "encoding_compat"}


async def test_fixture_catalog_does_not_open_local_profile_cache(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("a synthetic catalog opened the profile cache")

    monkeypatch.setattr(profile_summary, "_load_cache", forbidden)
    profiles = await _publish_profiles([{"id": "Katie", "profile": "Fixture introduction"}])
    assert profiles == [{"id": "Katie", "description": "", "summary": "Fixture introduction"}]


@pytest.mark.parametrize("failure", ["permission", "decode"])
async def test_view_both_reports_soul_read_failures(sister_folder, monkeypatch, failure):
    (sister_folder / "DESCRIBE.md").write_text("# Katie", encoding="utf-8")
    soul = sister_folder / "SOUL.md"
    soul.write_bytes(b"\xff\xfe\x00" if failure == "decode" else b"Style")
    if failure == "permission":
        _deny_profile_read(monkeypatch, soul)
    result = await _profile_tool("misaka_sister_view", file="both")
    assert ("Permission denied reading SOUL.md" if failure == "permission" else "SOUL.md could not be decoded") in result
    assert sister_folder.name not in result


async def test_view_soul_redacts_unrequested_describe_error(sister_folder, monkeypatch):
    describe = sister_folder / "DESCRIBE.md"
    describe.write_text("# Katie", encoding="utf-8")
    (sister_folder / "SOUL.md").write_text("Readable soul", encoding="utf-8")
    _deny_profile_read(monkeypatch, describe)
    result = await _profile_tool("misaka_sister_view", file="soul")
    assert "Readable soul" in result
    assert "Permission denied" not in result
    assert sister_folder.parent.parent.parent.name not in result


def test_routing_read_failure_does_not_refresh_summary(sister_folder, monkeypatch):
    (sister_folder / "DESCRIBE.md").write_text("# Katie", encoding="utf-8")
    soul = sister_folder / "SOUL.md"
    soul.write_bytes(b"\xff\xfe\x00")
    refreshes = []
    monkeypatch.setattr(profile_summary, "schedule_background_refresh", lambda *args, **kwargs: refreshes.append(args))
    profile = next(item for item in roster.routing_catalog(str(sister_folder.parent)) if item["id"] == "Katie")
    assert not refreshes
    assert profile["status"] == "decode_error"


async def test_cancel_before_summary_task_starts_releases_inflight(sister_folder, monkeypatch):
    monkeypatch.setattr(profile_summary, "_BACKGROUND_TASKS", set())
    monkeypatch.setattr(profile_summary, "_INFLIGHT", set())
    assert profile_summary.schedule_background_refresh(
        "Katie", str(sister_folder.parent), fingerprint="test", description=None, describe_body="Notes", soul_body=None,
    )
    task, = profile_summary._BACKGROUND_TASKS
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)
    assert not profile_summary._INFLIGHT


async def test_summary_failure_cools_down_only_the_failed_fingerprint(sister_folder, monkeypatch):
    monkeypatch.setattr(profile_summary, "_BACKGROUND_TASKS", set())
    monkeypatch.setattr(profile_summary, "_INFLIGHT", set())
    monkeypatch.setattr(profile_summary, "_FAILED_UNTIL", {}, raising=False)

    async def failed(*args, **kwargs):
        return None

    monkeypatch.setattr(profile_summary, "refresh_summary_now", failed)
    root = str(sister_folder.parent)
    data = {"description": None, "describe_body": "Notes", "soul_body": None}
    assert profile_summary.schedule_background_refresh("Katie", root, fingerprint="failed", **data)
    await asyncio.gather(*profile_summary._BACKGROUND_TASKS)
    same_file_restarted = profile_summary.schedule_background_refresh("Katie", root, fingerprint="failed", **data)
    edited_file_started = profile_summary.schedule_background_refresh("Katie", root, fingerprint="edited", **data)
    await asyncio.gather(*profile_summary._BACKGROUND_TASKS)
    assert not same_file_restarted and edited_file_started


def test_concurrent_sister_cache_writes_merge_entries(sister_folder, monkeypatch):
    in_first_write, release_first_write, second_started = Event(), Event(), Event()
    write_text = atomic.write_text

    def hold_first_write(path, text, **kwargs):
        if list(json.loads(text)) == ["first"]:
            in_first_write.set()
            assert release_first_write.wait(5)
        return write_text(path, text, **kwargs)

    def save_second_entry():
        second_started.set()
        profile_summary._save_cache_entry("second", {"summary": "Second"})

    monkeypatch.setattr(atomic, "write_text", hold_first_write)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(profile_summary._save_cache_entry, "first", {"summary": "First"})
        try:
            assert in_first_write.wait(5)
            second = pool.submit(save_second_entry)
            assert second_started.wait(5)
            try:
                second.result(timeout=0.5)
            except TimeoutError:
                pass  # A serialized writer waits for the first replacement to finish.
        finally:
            release_first_write.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert set(profile_summary._load_cache()) == {"first", "second"}


def test_cache_merge_preserves_an_existing_cache_if_read_access_fails(sister_folder, monkeypatch):
    profile_summary._save_cache_entry("original", {"summary": "Original"})
    path = profile_summary._cache_path()
    original = path.read_bytes()
    read_text = Path.read_text

    def deny_cache_read(file, *args, **kwargs):
        if file == path:
            raise PermissionError(13, "Access denied", str(path))
        return read_text(file, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_cache_read)
    profile_summary._save_cache_entry("new", {"summary": "New"})
    assert path.read_bytes() == original


def test_summary_model_requires_explicit_selection(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    settings_path = tmp_path / "settings.json"

    from misaka.config import product

    # A global provider has no authority over shared cards.
    settings_path.write_text(json.dumps({"defaultProvider": "openai", "defaultModel": "gpt-5.4"}), encoding="utf-8")
    product._settings_cache = None
    assert profile_summary.resolve_summary_model_ref() is None

    # The sub-agent model is independent.
    settings_path.write_text(
        json.dumps({"defaultProvider": "openai", "defaultModel": "gpt-5.4", "subagents": {"small_fast_model": "openai/gpt-4o-mini"}}),
        encoding="utf-8",
    )
    product._settings_cache = None
    assert profile_summary.resolve_summary_model_ref() is None

    # Only the explicitly selected model can receive the data.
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
    _configure_shared(tmp_path)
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
    _seed_card(folder, fp, "专攻体育社会学与质性访谈，风格温和严谨。")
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


@pytest.mark.parametrize("case", ["normal", "edited-during-request", "ambiguous-bare-id"])
async def test_refresh_summary_now_uses_real_model_runtime_contract(tmp_path, monkeypatch, case):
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
        json.dumps({
            "defaultProvider": "openai",
            "defaultModel": "gpt-4o-mini",
            "summary": {"include_soul_for": ["Katie"], "model": "gpt-4o-mini" if case == "ambiguous-bare-id" else "openai/gpt-4o-mini"},
        }),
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
    newer_summary = "已经保存的新版摘要"

    class _StubRuntime:
        def getModel(self, provider: str, model_id: str):
            calls.append(("getModel", f"{provider}/{model_id}", None))
            return fake_model if (provider, model_id) == ("openai", "gpt-4o-mini") else None

        def getModels(self):
            if case == "ambiguous-bare-id":
                return [fake_model.model_copy(update={"provider": "openrouter"}), fake_model]
            return [fake_model]

        def streamSimple(self, model, context, options=None):
            from misaka.ai.utils.event_stream import AssistantMessageEventStream
            stream = AssistantMessageEventStream()
            calls.append(("streamSimple", model.id, getattr(options, "maxTokens", None)))
            assert "细致耐心" in context.messages[0].content
            if case == "edited-during-request":
                (folder / "SOUL.md").write_text("# 新的风格", encoding="utf-8")
                newest = profile_summary.profile_fingerprint(
                    (folder / "DESCRIBE.md").read_bytes(), (folder / "SOUL.md").read_bytes(),
                )
                _seed_card(folder, newest, newer_summary)
            stream.end(AssistantMessage(
                content=[TextContent(text="体育社会学导师，专攻足球球迷民族志与媒介话语分析，风格细致耐心且重田野证据。")],
                api=model.api,
                provider=model.provider,
                model=model.id,
                usage=Usage(input=10, output=20, cacheRead=0, cacheWrite=0, totalTokens=30,
                            cost=UsageCost(input=0, output=0, cacheRead=0, cacheWrite=0, total=0)),
                stopReason="stop",
                timestamp=1,
            ))
            return stream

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
    expected = None if case == "edited-during-request" else "体育社会学导师，专攻足球球迷民族志与媒介话语分析，风格细致耐心且重田野证据。"
    assert summary == expected
    assert ("getModel", "openai/gpt-4o-mini", None) in calls
    assert ("streamSimple", "gpt-4o-mini", 260) in calls

    # The late response must not replace a summary for an edit made during its request.
    soul, _, s_bytes = roster.read_soul("Katie", root=str(root))
    cached = profile_summary.get_summary(
        "Katie", str(root), description=desc, describe_body=body, soul_body=soul,
        describe_bytes=d_bytes, soul_bytes=s_bytes, allow_background=False,
    )
    assert cached["source"] == "llm"
    assert cached["summary"] == (newer_summary if case == "edited-during-request" else summary)


async def test_partial_sister_view_does_not_pollute_two_file_fingerprint_and_pages_soul(tmp_path, monkeypatch):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path))
    root = tmp_path / "profiles" / "sisters"
    folder = root / "Katie"
    folder.mkdir(parents=True)
    (folder / "DESCRIBE.md").write_text("# 档案研究\n擅长地方志与口述史。\n", encoding="utf-8")
    long_soul = "# 风格规范\n" + ("温和细致核对史料。" * 1400) + "\nTAIL_SOUL_MARKER_END"
    assert len(long_soul) > 10_000
    (folder / "SOUL.md").write_text(long_soul, encoding="utf-8")

    _configure_shared(tmp_path)
    # Seed valid 2-file LLM cache.
    d_bytes = (folder / "DESCRIBE.md").read_bytes()
    s_bytes = (folder / "SOUL.md").read_bytes()
    fp = profile_summary.profile_fingerprint(d_bytes, s_bytes)
    _seed_card(folder, fp, "精准缓存摘要")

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
        assert '"next_soul_offset": null' in both_p2["content"][0]["text"]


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


@pytest.mark.parametrize("failure", ["missing", "decode"])
async def test_convert_both_preflight_keeps_first_file_unmodified(sister_folder, failure):
    describe = sister_folder / "DESCRIBE.md"
    original = "旧版说明".encode("gbk")
    describe.write_bytes(original)
    if failure == "decode":
        (sister_folder / "SOUL.md").write_bytes(b"\xff\xfe\x00")
    result = await _profile_tool("misaka_convert_profile_utf8", user_confirmed=True, file="both")
    assert describe.read_bytes() == original
    assert "SOUL.md" in result


async def test_convert_refuses_linked_profile_file(sister_folder):
    target = sister_folder.parent.parent / "obsidian-notes.md"
    original = "旧版说明".encode("gbk")
    target.write_bytes(original)
    describe = sister_folder / "DESCRIBE.md"
    try:
        describe.symlink_to(target)
    except OSError as error:
        if getattr(error, "winerror", None) in (1, 5, 50, 1314):
            pytest.skip("the test account cannot create a file symlink")
        raise
    result = await _profile_tool("misaka_convert_profile_utf8", user_confirmed=True, file="describe")
    assert "Refused" in result and "DESCRIBE.md" in result
    assert describe.is_symlink()
    assert target.read_bytes() == original


@pytest.mark.parametrize("location", ["sister", "roster", "profiles"])
async def test_convert_refuses_a_linked_sister_directory(tmp_path, monkeypatch, location):
    home_dir = tmp_path / "home"
    monkeypatch.setenv("MISAKA_HOME", str(home_dir))
    root = home_dir / "profiles" / "sisters"
    monkeypatch.setitem(network.CFG, "profiles_root", str(root))
    link = {"sister": root / "Katie", "roster": root, "profiles": root.parent}[location]
    link.parent.mkdir(parents=True)
    target = tmp_path / "obsidian-files"
    directory = target / (root / "Katie").relative_to(link)
    directory.mkdir(parents=True)
    source = directory / "DESCRIBE.md"
    original = "旧版说明".encode("gbk")
    source.write_bytes(original)
    if os.name == "nt":
        import _winapi

        try:
            _winapi.CreateJunction(str(target), str(link))
        except OSError as error:
            if getattr(error, "winerror", None) in (1, 5, 50, 1314):
                pytest.skip("the test account cannot create a directory junction")
            raise
    else:
        link.symlink_to(target, target_is_directory=True)
    result = await _profile_tool("misaka_convert_profile_utf8", user_confirmed=True, file="describe")
    assert "Refused" in result and "DESCRIBE.md" in result
    assert source.read_bytes() == original


async def test_convert_reports_a_partial_write_without_exposing_local_paths(sister_folder, monkeypatch):
    from misaka.utils import windows_security

    describe = sister_folder / "DESCRIBE.md"
    soul = sister_folder / "SOUL.md"
    describe.write_bytes("旧版简介".encode("gbk"))
    original = "旧版风格".encode("gbk")
    soul.write_bytes(original)
    write_text = atomic.write_text
    rewrite = windows_security.rewrite_profile_file

    def blocked_soul_write(path, *args, **kwargs):
        if Path(path) == soul:
            raise PermissionError(13, "Access denied", str(soul))
        return write_text(path, *args, **kwargs)

    def blocked_soul_rewrite(path, expected, text):
        if Path(path) == soul:
            raise PermissionError(13, "Access denied", str(soul))
        return rewrite(path, expected, text)

    monkeypatch.setattr(atomic, "write_text", blocked_soul_write)
    monkeypatch.setattr(windows_security, "rewrite_profile_file", blocked_soul_rewrite)
    result = await _profile_tool("misaka_convert_profile_utf8", user_confirmed=True, file="both")
    assert "Converted" in result and "DESCRIBE.md" in result and "SOUL.md" in result
    assert sister_folder.parent.parent.parent.name not in result
    assert describe.read_text(encoding="utf-8") == "旧版简介"
    assert soul.read_bytes() == original


async def test_convert_verifies_the_entire_file_and_preserves_endings(sister_folder, monkeypatch):
    from misaka.utils import windows_security

    describe = sister_folder / "DESCRIBE.md"
    text = "首行说明\r\n" + ("中文正文。" * 30) + "\r\n最后一句。"
    describe.write_bytes(text.encode("gbk"))
    write_text = atomic.write_text
    rewrite = windows_security.rewrite_profile_file

    def truncate_write(path, value, **kwargs):
        return write_text(path, value[:-4], **kwargs)

    def truncate_rewrite(path, expected, value):
        return rewrite(path, expected, value[:-4])

    monkeypatch.setattr(atomic, "write_text", truncate_write)
    monkeypatch.setattr(windows_security, "rewrite_profile_file", truncate_rewrite)
    result = await _profile_tool("misaka_convert_profile_utf8", user_confirmed=True, file="describe")
    assert "verification failed" in result.lower()
    assert "DESCRIBE.md" in result
    assert describe.read_bytes().decode("utf-8") == text[:-4]
