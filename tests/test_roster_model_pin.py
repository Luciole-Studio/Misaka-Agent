"""Pinning a model on a new Sister (`misaka create --model`, `/create`).

A pin is stored as ``provider/id``. The menu used to offer bare IDs and the writer used to
split whatever it got at the first slash, so every concrete menu choice failed after the
profile files were already on disk, and a gateway ID such as ``anthropic/claude-opus-4`` was
silently pinned to the ``anthropic`` provider. These tests pin the repaired contract.
"""

from __future__ import annotations

import json
import os
import sys

import pytest

from misaka.core.network import roster


@pytest.fixture
def product_provider(monkeypatch):
    """A product provider with configured auth so the menu has something to list."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fixture")
    monkeypatch.setattr(roster, "current_config", lambda: {"provider": "anthropic"})
    return "anthropic"


def _pin(root: str, sid: str) -> dict:
    with open(os.path.join(root, sid, "settings.json"), encoding="utf-8") as handle:
        data = json.load(handle)
    return {"defaultProvider": data.get("defaultProvider"), "defaultModel": data.get("defaultModel")}


def test_the_menu_offers_provider_qualified_references(product_provider):
    runtime = roster._runtime()
    choices = roster.model_choices(runtime)
    assert choices[0] == roster.DEFAULT_CHOICE and choices[-1] == roster.CUSTOM_CHOICE
    concrete = choices[1:-1]
    assert concrete and all(item.startswith(f"{product_provider}/") for item in concrete)
    for item in concrete:
        assert roster.resolve_pin(item, runtime) == item


def test_an_invalid_pin_creates_nothing(tmp_path, product_provider):
    ok, message = roster.create_sister("10077", root=str(tmp_path), specialty="x", model="no-such-model")
    assert ok is False and "Unknown model" in message
    assert not os.path.exists(tmp_path / "10077")
    ok, message = roster.create_sister("10077", root=str(tmp_path), model="anthropic/claude-opus-5")
    assert ok is True and "Pinned model: anthropic/claude-opus-5" in message


def test_a_bare_id_pins_on_the_product_provider(tmp_path, product_provider):
    ok, _message = roster.create_sister("10078", root=str(tmp_path), model="claude-opus-5")
    assert ok is True
    assert _pin(str(tmp_path), "10078") == {"defaultProvider": "anthropic", "defaultModel": "claude-opus-5"}


def test_a_gateway_id_with_slashes_pins_on_the_gateway_not_the_vendor(tmp_path, product_provider):
    from misaka.ai.compat import getModels, getProviders

    providers = set(getProviders())
    owners: dict[str, set[str]] = {}
    for provider in providers:
        for model in getModels(provider):
            owners.setdefault(model.id, set()).add(provider)
    raw = next(
        model_id
        for model_id, holders in sorted(owners.items())
        if len(holders) == 1 and "/" in model_id and model_id.split("/", 1)[0] in providers
        and model_id.split("/", 1)[0] not in holders
    )
    gateway = next(iter(owners[raw]))
    ok, message = roster.create_sister("10079", root=str(tmp_path), model=raw)
    assert ok is True, message
    assert _pin(str(tmp_path), "10079") == {"defaultProvider": gateway, "defaultModel": raw}
    assert f"Pinned model: {gateway}/{raw}" in message


def test_an_ambiguous_raw_id_names_the_candidates_instead_of_guessing(tmp_path, product_provider):
    ok, message = roster.create_sister("10080", root=str(tmp_path), model="openai/gpt-oss-120b")
    assert ok is False and "Ambiguous model" in message and "groq/openai/gpt-oss-120b" in message
    assert not os.path.exists(tmp_path / "10080")


@pytest.mark.parametrize("sid", ["Ms.", "10032.", "test..", "CON", "aux", "NUL", "com1", "LPT9", "con.1", "aux.md"])
def test_create_sister_handles_windows_names_for_the_current_platform(tmp_path, sid):
    ok, message = roster.create_sister(sid, root=str(tmp_path), specialty="Routing fixture")
    if sys.platform == "win32":
        assert not ok and "Invalid Sister ID" in message
        assert not list(tmp_path.iterdir())
    else:
        assert ok, message
        assert roster.roster_names(root=tmp_path) == [sid]
        assert roster.describe(sid, root=tmp_path) == ("Routing fixture", "Routing fixture")


@pytest.mark.parametrize("bad_id", ["last-order", "last_order", "Last-Order", "LAST_ORDER"])
def test_create_sister_reserves_product_role_names(tmp_path, bad_id):
    ok, message = roster.create_sister(bad_id, root=str(tmp_path))
    assert ok is False and "Invalid Sister ID" in message
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("good_id", ["10032", "Ms.Katie", "console", "aux_1"])
def test_create_sister_accepts_safe_names_including_dotted_and_prefixed(tmp_path, good_id):
    ok, message = roster.create_sister(good_id, root=str(tmp_path))
    assert ok is True, message
    assert (tmp_path / good_id / "DESCRIBE.md").is_file()
    assert (tmp_path / good_id / "SOUL.md").is_file()


def test_describe_handles_non_utf8_describe_md_without_crashing(tmp_path):
    sister_dir = tmp_path / "10032"
    sister_dir.mkdir()
    # GBK / GB18030 files auto-decode cleanly so Windows Notepad edits work out of the box.
    (sister_dir / "DESCRIBE.md").write_bytes("---\ndescription: 中文简介\n---\n性格设定\n".encode("gbk"))
    desc, body = roster.describe("10032", root=str(tmp_path))
    assert desc == "中文简介"
    assert body == "性格设定"
    # Unsupported encodings (e.g. UTF-16) still degrade safely without crashing.
    (sister_dir / "DESCRIBE.md").write_bytes("---\ndescription: 中文简介\n---\n性格设定\n".encode("utf-16"))
    desc_bad, body_bad = roster.describe("10032", root=str(tmp_path))
    assert desc_bad and "DESCRIBE.md could not be read" in desc_bad
    assert body_bad is None
