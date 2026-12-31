"""Bundled Misaka custom desktop theme extension.

Provides Oklab anchor-based desktop palettes, 16 curated presets (4 built-in Misaka families +
12 MIT community presets adapted from dsh-theme-native and deepseek-harness-themes), WCAG
contrast evaluation, Ghostty/DSH/Misaka JSON import/export, and safe persistence under
``~/.misaka/themes/desktop/``.

Can be switched off via ``"extensions": ["-builtin:theme"]`` in user settings.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from misaka.config import home

EXTENSION_NAME = "theme"
BUILTIN = True
DESKTOP_FEATURE = "theme"
COMMAND = "theme"
ROLES = {"last_order"}
SESSION_KINDS = {"foreground", "dm"}


def is_enabled_in_settings() -> bool:
    """Respect ``"extensions": ["-builtin:theme"]`` in global settings.json."""
    settings_path = home.path("settings")
    if not settings_path.is_file():
        return True
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return True
    if not isinstance(data, dict):
        return True
    entries = data.get("extensions")
    if not isinstance(entries, list):
        return True
    enabled = True
    for raw in entries:
        if not isinstance(raw, str):
            continue
        token = raw.strip()
        if token in ("-builtin:theme", "!builtin:theme"):
            enabled = False
        elif token == "+builtin:theme":
            enabled = True
    return enabled


def desktop_api():
    """Optional desktop service adapter for `/api/v1/themes*`."""
    if not is_enabled_in_settings():
        return None
    from . import routes

    return SimpleNamespace(
        capability="themeExtension",
        routes=routes.routes,
    )


def command(argv: list[str]) -> int:
    """Manage desktop theme presets and custom themes: list, import, export, delete."""
    from .formats import MAX_THEME_BYTES, export_misaka_json, parse_theme_content
    from .presets import find_preset, list_resolved_presets
    from .storage import (
        delete_theme,
        disambiguate_theme_id,
        get_custom_theme,
        list_custom_themes,
        save_theme,
    )

    parser = argparse.ArgumentParser(prog="misaka theme", description="Manage Misaka desktop themes.")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list", help="List built-in presets and custom desktop themes.")

    p_imp = sub.add_parser("import", help="Import a Misaka JSON, DSH JSON, or Ghostty theme file.")
    p_imp.add_argument("file", help="Path to theme file.")
    p_imp.add_argument("--id", dest="theme_id", default=None, help="Override theme ID slug.")
    p_imp.add_argument("--label", default=None, help="Override display label.")

    p_exp = sub.add_parser("export", help="Export a preset or custom theme as Misaka JSON v1.")
    p_exp.add_argument("theme_id", help="Theme ID to export.")

    p_del = sub.add_parser("delete", help="Delete a custom desktop theme.")
    p_del.add_argument("theme_id", help="Custom theme ID to delete.")

    try:
        ns = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)

    if ns.action == "list":
        presets = list_resolved_presets()
        custom = list_custom_themes()
        print("Built-in & Community Presets:")
        for p in presets:
            print(f"  {p['id']:<14} [{p['group']}] {p['label']}")
        if custom:
            print("Custom Themes:")
            for c in custom:
                print(f"  {c['id']:<14} [custom] {c['label']}")
        return 0

    if ns.action == "import":
        src = Path(ns.file)
        if not src.is_file():
            print(f"Theme file not found: {src}", file=sys.stderr)
            return 1
        try:
            if src.stat().st_size > MAX_THEME_BYTES:
                raise ValueError("Theme file exceeds size limit.")
            with src.open("rb") as stream:
                content = stream.read(MAX_THEME_BYTES + 1)
            parsed = parse_theme_content(content.decode("utf-8"), filename=src.name)
            saved = save_theme(
                ns.theme_id or disambiguate_theme_id(parsed["id"]),
                ns.label or parsed["label"],
                parsed["anchors"],
                description=parsed.get("description", ""),
                ui_font=parsed.get("uiFont", "system"),
                code_font=parsed.get("codeFont", "mono"),
                source_format=parsed["detectedFormat"],
            )
        except (OSError, ValueError) as exc:
            print(f"Import failed: {exc}", file=sys.stderr)
            return 1
        print(f"Imported {saved['id']} ({parsed['detectedFormat']})")
        return 0

    if ns.action == "export":
        record = find_preset(ns.theme_id)
        if record is None:
            try:
                record = get_custom_theme(ns.theme_id)
            except ValueError:
                record = None
        if record is None:
            print(f"Theme not found: {ns.theme_id}", file=sys.stderr)
            return 1
        print(json.dumps(export_misaka_json(record), ensure_ascii=False, indent=2))
        return 0

    if ns.action == "delete":
        try:
            ok = delete_theme(ns.theme_id)
        except ValueError as exc:
            print(f"Delete failed: {exc}", file=sys.stderr)
            return 1
        if not ok:
            print(f"Custom theme not found: {ns.theme_id}", file=sys.stderr)
            return 1
        print(f"Deleted {ns.theme_id}")
        return 0

    return 1


def activate(_spec):
    """Register read-only `/theme-packs` command without shadowing TUI `/theme`."""
    from .presets import list_resolved_presets
    from .storage import list_custom_themes

    def register(harn):
        if hasattr(harn, "registerCommand"):
            def _list_packs(_args, ctx):
                presets = [p["id"] for p in list_resolved_presets()]
                custom = [c["id"] for c in list_custom_themes()]
                msg = f"Desktop theme presets ({len(presets)}): {', '.join(presets)}"
                if custom:
                    msg += f"\nCustom desktop themes ({len(custom)}): {', '.join(custom)}"
                if hasattr(ctx, "ui") and hasattr(ctx.ui, "notify"):
                    ctx.ui.notify(msg, "info")
                return msg

            harn.registerCommand(
                "theme-packs",
                {
                    "description": "List available Misaka desktop theme presets and custom themes",
                    "handler": _list_packs,
                },
            )

    return register
