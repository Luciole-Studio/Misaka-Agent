"""TDD tests for the bundled custom desktop theme extension (misaka/extensions/theme)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from misaka import extensions
from misaka.config import home
from misaka.serve.app import ServeConfig, create_app

REPO_ROOT = Path(__file__).resolve().parents[2]
TOKENS_TS = REPO_ROOT / "gui" / "apps" / "web" / "src" / "community" / "theme" / "tokens.ts"


def _parse_tokens_ts_roles() -> list[str]:
    text = TOKENS_TS.read_text(encoding="utf-8")
    start = text.index("export const PALETTE = [")
    end = text.index("] as const", start)
    block = text[start:end]
    roles = re.findall(r"\[\s*'([a-z0-9-]+)'\s*,", block)
    assert len(roles) >= 90, f"Expected >= 90 roles in tokens.ts, found {len(roles)}"
    return roles


def _auth_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, port: int = 8123, subdir: str = "desktop"):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    app = create_app(ServeConfig(port=port, root=tmp_path / subdir))
    client = TestClient(app, base_url=app.state.origin)
    client.__enter__()
    code = app.state.auth.issue_code()
    res = client.post("/api/pair", json={"code": code}, headers={"origin": app.state.origin})
    assert res.status_code == 200, res.text
    token = res.json()["token"]
    client.headers.update({"authorization": f"Bearer {token}", "origin": app.state.origin})
    return app, client


def test_engine_derives_exact_tokens_ts_inventory_and_wcag_for_all_16_presets():
    from misaka.extensions.theme.engine import derive_desktop_tokens, evaluate_contrast
    from misaka.extensions.theme.presets import BUILTIN_PRESETS

    expected_roles = set(_parse_tokens_ts_roles())
    assert len(BUILTIN_PRESETS) == 16
    ids = [p["id"] for p in BUILTIN_PRESETS]
    assert len(set(ids)) == 16
    assert {"classic", "sky", "parchment", "forest", "flexoki", "catppuccin", "gruvbox", "everforest", "nord", "rose-pine", "dracula", "tokyo-night", "github", "solarized", "kanagawa", "oled"} == set(ids)

    hex_re = re.compile(r"^(transparent|#[0-9a-f]{6}([0-9a-f]{2})?)$")
    for preset in BUILTIN_PRESETS:
        for mode in ("light", "dark"):
            colors = derive_desktop_tokens(preset["anchors"][mode], mode)
            assert set(colors.keys()) == expected_roles, f"{preset['id']}/{mode} token drift"
            for role, value in colors.items():
                assert hex_re.match(value), f"{preset['id']}/{mode} invalid color {role}={value!r}"
            report = evaluate_contrast(colors)
            assert report["textOnSurface0"] >= 4.5, f"{preset['id']}/{mode} text contrast {report}"
            assert report["mutedOnSurface0"] >= 4.5, f"{preset['id']}/{mode} muted contrast {report}"
            assert report["accentOnSurface0"] >= 3.0, f"{preset['id']}/{mode} accent contrast {report}"
            assert report["onAccentOnAccent"] >= 4.5, f"{preset['id']}/{mode} on-accent contrast {report}"
            assert report["passed"] is True, f"{preset['id']}/{mode} failed contrast {report}"

            # Determinism check
            assert colors == derive_desktop_tokens(preset["anchors"][mode], mode)


def test_formats_parse_misaka_json_dsh_json_and_ghostty_and_reject_oversized():
    from misaka.extensions.theme.formats import (
        MAX_THEME_BYTES,
        export_misaka_json,
        parse_theme_content,
    )

    # 1. Misaka v1 JSON round-trip
    misaka_doc = {
        "schemaVersion": 1,
        "id": "my-warm-ink",
        "label": "Warm Ink",
        "light": {"bg": "#faf6ee", "fg": "#1e1b18", "accent": "#8c3b2b"},
        "dark": {"bg": "#181614", "fg": "#ede6da", "accent": "#e07a5f"},
        "uiFont": "system",
        "codeFont": "mono",
    }
    parsed = parse_theme_content(json.dumps(misaka_doc))
    assert parsed["detectedFormat"] == "misaka-v1"
    assert parsed["id"] == "my-warm-ink"
    assert parsed["label"] == "Warm Ink"
    assert parsed["anchors"]["dark"]["accent"] == "#e07a5f"
    exported = export_misaka_json(parsed)
    assert exported["schemaVersion"] == 1
    assert exported["dark"]["bg"] == "#181614"

    # 2. dsh-theme-native compact anchor JSON
    dsh_native = {
        "name": "Nord Custom",
        "lightBg": "#eceff4",
        "lightFg": "#2e3440",
        "darkBg": "#2e3440",
        "darkFg": "#eceff4",
        "accent": "#5e81ac",
    }
    parsed_dsh = parse_theme_content(json.dumps(dsh_native))
    assert parsed_dsh["detectedFormat"] == "dsh-json"
    assert parsed_dsh["anchors"]["light"]["bg"] == "#eceff4"
    assert parsed_dsh["anchors"]["dark"]["bg"] == "#2e3440"

    # 3. @dshthemes/core CSS variable token map JSON
    dsh_tokens = {
        "name": "DSH Core Token Map",
        "mode": "dark",
        "tokens": {
            "--dsw-alias-bg-base": "#1e1e2e",
            "--dsw-alias-label-primary": "#cdd6f4",
            "--dsw-alias-brand-primary": "#cba6f7",
            "--dsw-alias-bg-surface": "#252639",
        },
    }
    parsed_core = parse_theme_content(json.dumps(dsh_tokens))
    assert parsed_core["detectedFormat"] == "dsh-json"
    assert parsed_core["anchors"]["dark"]["bg"] == "#1e1e2e"
    assert parsed_core["anchors"]["dark"]["accent"] == "#cba6f7"

    # 4. Ghostty config format
    ghostty_text = """
    # Catppuccin Mocha Ghostty
    background = #1e1e2e
    foreground = #cdd6f4
    cursor-color = #f5e0dc
    palette = 0=#45475a
    palette = 4=#89b4fa
    palette = 5=#f5c2e7
    """
    parsed_ghostty = parse_theme_content(ghostty_text, filename="Catppuccin Mocha.conf")
    assert parsed_ghostty["detectedFormat"] == "ghostty"
    assert parsed_ghostty["anchors"]["dark"]["bg"] == "#1e1e2e"
    assert parsed_ghostty["anchors"]["dark"]["fg"] == "#cdd6f4"
    assert parsed_ghostty["anchors"]["light"]["bg"].startswith("#")

    # 5. Oversized payload rejected
    with pytest.raises(ValueError, match="64 KB|size|too large"):
        parse_theme_content("a" * (MAX_THEME_BYTES + 10))


def test_storage_guards_slugs_reserved_ids_traversal_and_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from misaka.extensions.theme import storage

    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    sample_anchors = {
        "light": {"bg": "#ffffff", "fg": "#18181b", "accent": "#2563eb"},
        "dark": {"bg": "#111318", "fg": "#f3f4f6", "accent": "#60a5fa"},
    }

    for bad_id in ("../escape", "a/b", "UPPER", "default", "dark", "classic", "catppuccin", "valid\n", ""):
        with pytest.raises(ValueError):
            storage.save_theme(bad_id, "Bad", sample_anchors)

    with pytest.raises(ValueError):
        storage.save_theme("ink", "bad\nlabel", sample_anchors)
    saved = storage.save_theme("study-ink", "书房墨色", sample_anchors, ui_font="serif")
    assert saved["id"] == "study-ink"
    stored_file = home.path("themes") / "desktop" / "study-ink.json"
    assert stored_file.is_file()

    listed = storage.list_custom_themes()
    assert [t["id"] for t in listed] == ["study-ink"]
    assert storage.delete_theme("study-ink") is True
    assert not stored_file.exists()

    with pytest.raises(ValueError):
        storage.delete_theme("classic")


def test_theme_routes_crud_preview_import_and_extension_disable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _app, client = _auth_client(tmp_path, monkeypatch)
    try:
        # 1. Capability advertised in /api/hello
        hello = client.get("/api/hello").json()
        assert "themeExtension" in hello["capabilities"]

        # 2. List returns 16 presets + 0 custom
        listed = client.get("/api/v1/themes")
        assert listed.status_code == 200
        body = listed.json()
        assert body["totalPresets"] == 16
        assert len(body["presets"]) == 16
        assert body["custom"] == []

        # 3. Live preview (pure compute, does not persist)
        prev = client.post(
            "/api/v1/themes/preview",
            json={
                "mode": "dark",
                "anchors": {"bg": "#14161a", "fg": "#e8eaed", "accent": "#60a5fa"},
            },
        )
        assert prev.status_code == 200
        pdata = prev.json()
        assert pdata["contrast"]["passed"] is True
        assert pdata["tokens"]["surface-0"] == "#14161a"

        # 4. Save custom theme
        save_res = client.post(
            "/api/v1/themes",
            json={
                "id": "midnight-study",
                "label": "深夜书房",
                "anchors": {
                    "light": {"bg": "#fbf9f5", "fg": "#1e1b18", "accent": "#9a3412"},
                    "dark": {"bg": "#121318", "fg": "#eceef2", "accent": "#f59e0b"},
                },
                "uiFont": "system",
                "codeFont": "mono",
            },
        )
        assert save_res.status_code == 200, save_res.text
        assert save_res.json()["theme"]["id"] == "midnight-study"

        # 5. Import Ghostty with reserved filename Nord.conf auto-disambiguates on dryRun
        ghostty = "background = #1a1b26\nforeground = #c0caf5\npalette = 4=#7aa2f7\n"
        dry = client.post(
            "/api/v1/themes/import",
            json={"content": ghostty, "filename": "Nord.conf", "dryRun": True},
        )
        assert dry.status_code == 200, dry.text
        assert dry.json()["detectedFormat"] == "ghostty"
        assert dry.json()["saved"] is False
        assert dry.json()["theme"]["id"] == "nord-custom"

        # Explicit reserved ID on dryRun must be rejected immediately (never falsely approved)
        bad_dry = client.post(
            "/api/v1/themes/import",
            json={"content": ghostty, "id": "nord", "dryRun": True},
        )
        assert bad_dry.status_code == 400

        # Mid-gray background contrast direction check (0.179 < L < 0.25)
        mid_prev = client.post(
            "/api/v1/themes/preview",
            json={
                "mode": "dark",
                "anchors": {"bg": "#767676", "fg": "#111111", "accent": "#111111", "surface": None},
            },
        )
        assert mid_prev.status_code == 200, mid_prev.text
        assert mid_prev.json()["contrast"]["mutedOnSurface0"] >= 4.5

        imp = client.post(
            "/api/v1/themes/import",
            json={"content": ghostty, "id": "tokyo-imported", "label": "Tokyo Imported", "dryRun": False},
        )
        assert imp.status_code == 200
        assert imp.json()["saved"] is True
        assert imp.json()["theme"]["id"] == "tokyo-imported"

        # 6. Delete custom theme succeeds; deleting built-in preset fails 400
        del_ok = client.delete("/api/v1/themes/midnight-study")
        assert del_ok.status_code == 200
        del_builtin = client.delete("/api/v1/themes/flexoki")
        assert del_builtin.status_code == 400
    finally:
        client.__exit__(None, None, None)

    # 7. Disabling via settings.json "-builtin:theme" removes capability & routes cleanly
    settings_path = home.path("settings")
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps({"extensions": ["-builtin:theme"]}), encoding="utf-8")
    assert extensions.desktop_api("theme") is None
    _app2, client2 = _auth_client(tmp_path, monkeypatch, port=8124, subdir="desktop2")
    try:
        hello2 = client2.get("/api/hello").json()
        assert "themeExtension" not in hello2["capabilities"]
        assert client2.get("/api/v1/themes").status_code == 404
    finally:
        client2.__exit__(None, None, None)


def test_theme_cli_command_list_import_export_delete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    monkeypatch.setenv("MISAKA_HOME", str(tmp_path / "home"))
    cmds = extensions.commands()
    assert "theme" in cmds
    cmd = cmds["theme"]

    assert cmd(["list"]) == 0
    out = capsys.readouterr().out
    assert "flexoki" in out
    assert "catppuccin" in out

    ghostty_file = tmp_path / "nord-mine.conf"
    ghostty_file.write_text("background = #2e3440\nforeground = #eceff4\npalette = 4=#88c0d0\n", encoding="utf-8")
    assert cmd(["import", str(ghostty_file), "--id", "nord-mine", "--label", "Nord Mine"]) == 0
    assert "Imported nord-mine" in capsys.readouterr().out
    assert cmd(["export", "nord-mine"]) == 0
    exported = json.loads(capsys.readouterr().out)
    assert exported["schemaVersion"] == 1
    assert exported["id"] == "nord-mine"

    exported["id"] = "dark"
    source = tmp_path / "dark.json"
    source.write_text(json.dumps(exported), encoding="utf-8-sig")
    assert cmd(["import", str(source)]) == 0
    assert "Imported dark-custom" in capsys.readouterr().out
    assert cmd(["delete", "nord-mine"]) == 0
