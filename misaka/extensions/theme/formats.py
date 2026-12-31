"""Pure offline parsers and exporters for Misaka JSON v1, DSH JSON, and Ghostty themes.

Ghostty theme parser and DSH compact anchor compatibility ported from:
- BarneyZhaoooo/dsh-theme-native (MIT License)
- orxz/deepseek-harness-themes (MIT License)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .engine import (
    contrast_ratio,
    normalize_anchors,
    normalize_hex,
    raise_to_contrast,
    relative_luminance,
    synthesize_companion_anchors,
)

MAX_THEME_BYTES = 64 * 1024

_GHOSTTY_LINE_RE = re.compile(r"^\s*([a-zA-Z0-9_-]+)\s*=\s*(.+?)\s*$")
_PALETTE_RE = re.compile(r"^(\d{1,2})\s*=\s*(.+)$")


def slugify_theme_id(raw: str, fallback: str = "imported-theme") -> str:
    stem = Path(raw).stem if raw else ""
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", stem.lower()).strip("-_")
    cleaned = re.sub(r"-{2,}", "-", cleaned)[:63]
    if not cleaned or not cleaned[0].isalnum():
        return fallback
    return cleaned


def _pick_first_color(mapping: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for k in keys:
        val = mapping.get(k)
        if isinstance(val, str) and val.strip():
            try:
                return normalize_hex(val)
            except ValueError:
                continue
    return None


def _extract_mode_anchors(mapping: dict[str, Any]) -> dict[str, str] | None:
    bg = _pick_first_color(
        mapping,
        ("bg", "background", "surface-0", "--dsw-alias-bg-base", "--bg", "base"),
    )
    fg = _pick_first_color(
        mapping,
        ("fg", "foreground", "text-main", "text", "--dsw-alias-label-primary", "--fg"),
    )
    accent = _pick_first_color(
        mapping,
        ("accent", "primary", "brand", "--dsw-alias-brand-primary", "--accent"),
    )
    if not (bg and fg and accent):
        return None
    out: dict[str, str] = {"bg": bg, "fg": fg, "accent": accent}
    surface = _pick_first_color(
        mapping,
        ("surface", "surface-1", "--dsw-alias-bg-surface", "panel"),
    )
    sidebar = _pick_first_color(
        mapping,
        ("sidebar", "well", "--dsw-alias-bg-sidebar", "rail"),
    )
    if surface:
        out["surface"] = surface
    if sidebar:
        out["sidebar"] = sidebar
    for sem in ("success", "warning", "danger", "info"):
        val = _pick_first_color(mapping, (sem, f"--dsw-alias-{sem}"))
        if val:
            out[sem] = val
    return out


def _parse_json_theme(data: dict[str, Any], *, filename: str = "") -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("Theme JSON root must be an object.")  # noqa: TRY004 - malformed theme values share the import validation error.

    label = str(data.get("label") or data.get("name") or Path(filename).stem or "Imported Theme").strip()[:80]
    theme_id = slugify_theme_id(str(data.get("id") or label or filename))
    ui_font = str(data.get("uiFont") or "system").strip() or "system"
    code_font = str(data.get("codeFont") or "mono").strip() or "mono"

    # Format 1: Misaka v1 JSON (schemaVersion == 1 or explicit light/dark anchors)
    if isinstance(data.get("light"), dict) or isinstance(data.get("dark"), dict):
        light_raw = _extract_mode_anchors(data["light"]) if isinstance(data.get("light"), dict) else None
        dark_raw = _extract_mode_anchors(data["dark"]) if isinstance(data.get("dark"), dict) else None
        if light_raw or dark_raw:
            light_a = normalize_anchors(light_raw, "light") if light_raw else synthesize_companion_anchors(dark_raw, "dark")
            dark_a = normalize_anchors(dark_raw, "dark") if dark_raw else synthesize_companion_anchors(light_raw, "light")
            is_v1 = data.get("schemaVersion") == 1
            return {
                "detectedFormat": "misaka-v1" if is_v1 else "dsh-json",
                "id": theme_id,
                "label": label,
                "description": str(data.get("description") or "").strip()[:160],
                "uiFont": ui_font,
                "codeFont": code_font,
                "sourceFormat": "misaka-v1" if is_v1 else "dsh-json",
                "anchors": {"light": light_a, "dark": dark_a},
            }

    # Format 2: dsh-theme-native compact source anchors (lightBg / darkBg / accent)
    if any(k in data for k in ("lightBg", "darkBg", "lightFg", "darkFg")):
        base_accent = _pick_first_color(data, ("accent", "primary", "brand"))
        light_accent = _pick_first_color(data, ("lightAccent",)) or base_accent
        dark_accent = _pick_first_color(data, ("darkAccent",)) or base_accent
        light_bg = _pick_first_color(data, ("lightBg",))
        light_fg = _pick_first_color(data, ("lightFg",))
        dark_bg = _pick_first_color(data, ("darkBg",))
        dark_fg = _pick_first_color(data, ("darkFg",))
        light_raw = (
            {"bg": light_bg, "fg": light_fg, "accent": light_accent}
            if light_bg and light_fg and light_accent
            else None
        )
        dark_raw = (
            {"bg": dark_bg, "fg": dark_fg, "accent": dark_accent}
            if dark_bg and dark_fg and dark_accent
            else None
        )
        if light_raw or dark_raw:
            light_a = normalize_anchors(light_raw, "light") if light_raw else synthesize_companion_anchors(dark_raw, "dark")
            dark_a = normalize_anchors(dark_raw, "dark") if dark_raw else synthesize_companion_anchors(light_raw, "light")
            return {
                "detectedFormat": "dsh-json",
                "id": theme_id,
                "label": label,
                "description": str(data.get("description") or "").strip()[:160],
                "uiFont": ui_font,
                "codeFont": code_font,
                "sourceFormat": "dsh-json",
                "anchors": {"light": light_a, "dark": dark_a},
            }

    # Format 3: @dshthemes/core token map (tokens / colors / flat CSS vars)
    token_bag = data.get("tokens") if isinstance(data.get("tokens"), dict) else data.get("colors") if isinstance(data.get("colors"), dict) else data
    extracted = _extract_mode_anchors(token_bag) if isinstance(token_bag, dict) else None
    if extracted:
        declared_mode = str(data.get("mode") or "").lower()
        mode = (
            declared_mode
            if declared_mode in ("light", "dark")
            else ("light" if relative_luminance(extracted["bg"]) > 0.35 else "dark")
        )
        if mode == "light":
            light_a = normalize_anchors(extracted, "light")
            dark_a = synthesize_companion_anchors(light_a, "light")
        else:
            dark_a = normalize_anchors(extracted, "dark")
            light_a = synthesize_companion_anchors(dark_a, "dark")
        return {
            "detectedFormat": "dsh-json",
            "id": theme_id,
            "label": label,
            "description": str(data.get("description") or "").strip()[:160],
            "uiFont": ui_font,
            "codeFont": code_font,
            "sourceFormat": "dsh-json",
            "anchors": {"light": light_a, "dark": dark_a},
        }

    raise ValueError("Unsupported theme JSON structure: missing bg/fg/accent colors.")


def parse_ghostty_theme(content: str, *, filename: str = "") -> dict[str, Any]:
    """Parse Ghostty terminal theme text (background/foreground/palette) into Misaka anchors."""
    bg: str | None = None
    fg: str | None = None
    cursor_color: str | None = None
    selection_bg: str | None = None
    palette: dict[int, str] = {}

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = _GHOSTTY_LINE_RE.match(line)
        if not m:
            continue
        key, val = m.group(1).lower(), m.group(2).strip()
        if key == "palette":
            pm = _PALETTE_RE.match(val)
            if pm:
                idx = int(pm.group(1))
                try:
                    palette[idx] = normalize_hex(pm.group(2).strip())
                except ValueError:
                    pass
            continue
        try:
            hex_val = normalize_hex(val)
        except ValueError:
            continue
        if key == "background":
            bg = hex_val
        elif key == "foreground":
            fg = hex_val
        elif key == "cursor-color":
            cursor_color = hex_val
        elif key == "selection-background":
            selection_bg = hex_val

    if not bg or not fg:
        raise ValueError("Ghostty theme must include both 'background' and 'foreground'.")

    # Prefer chromatic ANSI blue/magenta/cyan/green (4, 5, 6, 12, 13, 2), then cursor-color.
    accent_candidates = [
        palette.get(4),
        palette.get(12),
        palette.get(5),
        palette.get(6),
        palette.get(2),
        cursor_color,
        selection_bg,
    ]
    accent = next((c for c in accent_candidates if c and contrast_ratio(c, bg) >= 3.0), None)
    if accent is None:
        raw_accent = next((c for c in accent_candidates if c), fg)
        accent = raise_to_contrast(raw_accent, bg, 3.6)

    is_light = relative_luminance(bg) > 0.35
    mode = "light" if is_light else "dark"
    primary: dict[str, str] = {"bg": bg, "fg": fg, "accent": accent}
    if 2 in palette:
        primary["success"] = palette[2]
    if 3 in palette:
        primary["warning"] = palette[3]
    if 1 in palette:
        primary["danger"] = palette[1]
    if 4 in palette:
        primary["info"] = palette[4]

    if mode == "light":
        light_a = normalize_anchors(primary, "light")
        dark_a = synthesize_companion_anchors(light_a, "light")
    else:
        dark_a = normalize_anchors(primary, "dark")
        light_a = synthesize_companion_anchors(dark_a, "dark")

    label = (Path(filename).stem if filename else "Ghostty Theme").strip()[:80] or "Ghostty Theme"
    return {
        "detectedFormat": "ghostty",
        "id": slugify_theme_id(filename or label, fallback="ghostty-theme"),
        "label": label,
        "description": "Imported from Ghostty theme",
        "uiFont": "system",
        "codeFont": "mono",
        "sourceFormat": "ghostty",
        "anchors": {"light": light_a, "dark": dark_a},
    }


def parse_theme_content(content: str, *, filename: str = "") -> dict[str, Any]:
    """Auto-detect and parse Misaka JSON v1, DSH JSON, or Ghostty theme content."""
    if not isinstance(content, str) or not content.strip():
        raise ValueError("Theme content is empty.")
    if len(content.encode("utf-8")) > MAX_THEME_BYTES:
        raise ValueError(f"Theme payload exceeds maximum size of {MAX_THEME_BYTES // 1024} KB.")

    content = content.removeprefix("\ufeff")
    stripped = content.lstrip()
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid theme JSON: {exc.msg}") from exc
        return _parse_json_theme(data, filename=filename)

    return parse_ghostty_theme(content, filename=filename)


def export_misaka_json(theme_record: dict[str, Any]) -> dict[str, Any]:
    """Serialize a theme record into canonical portable Misaka Theme JSON v1."""
    anchors = theme_record["anchors"]
    return {
        "schemaVersion": 1,
        "id": theme_record["id"],
        "label": theme_record["label"],
        "description": theme_record.get("description", ""),
        "uiFont": theme_record.get("uiFont", "system"),
        "codeFont": theme_record.get("codeFont", "mono"),
        "light": dict(anchors["light"]),
        "dark": dict(anchors["dark"]),
    }
