"""Safe local JSON persistence under ~/.misaka/themes/desktop/<id>.json."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from misaka.config import home
from misaka.utils import atomic

from .engine import normalize_anchors
from .formats import MAX_THEME_BYTES, export_misaka_json
from .presets import PRESET_IDS, resolve_theme_record

SLUG_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,63}\Z")
RESERVED_IDS: frozenset[str] = (
    frozenset({"default", "dark", "light", "system", "auto", "custom", "preview", "import", "export"})
    | PRESET_IDS
)
MAX_CUSTOM_THEMES = 50
ALLOWED_UI_FONTS = frozenset({"system", "sans", "serif", "humanist"})
ALLOWED_CODE_FONTS = frozenset({"mono", "jetbrains", "fira", "system-mono"})


def desktop_themes_dir() -> Path:
    return home.path("themes") / "desktop"


def validate_theme_id(theme_id: str) -> str:
    if not isinstance(theme_id, str) or not SLUG_RE.fullmatch(theme_id):
        raise ValueError(r"Theme ID must match \A[a-z0-9][a-z0-9_-]{0,63}\Z.")
    if theme_id in RESERVED_IDS:
        raise ValueError(f"Theme ID '{theme_id}' is reserved or belongs to a built-in preset.")
    return theme_id


def disambiguate_theme_id(theme_id: str) -> str:
    """When an auto-derived import slug collides with a built-in/reserved ID, append -custom."""
    if theme_id not in RESERVED_IDS and SLUG_RE.fullmatch(theme_id):
        return theme_id
    base = re.sub(r"[^a-z0-9_-]+", "-", (theme_id or "imported").lower()).strip("-_")[:52] or "imported"
    if not base[0].isalnum():
        base = "t-" + base
    candidate = f"{base}-custom"
    suffix = 2
    while candidate in RESERVED_IDS:
        candidate = f"{base}-custom-{suffix}"
        suffix += 1
    return candidate


def _ensure_safe_roots() -> Path:
    themes_parent = home.path("themes")
    if themes_parent.is_symlink() or themes_parent.is_junction():
        raise ValueError("Themes directory must not be a symlink.")
    root = themes_parent / "desktop"
    if root.is_symlink() or root.is_junction():
        raise ValueError("Desktop themes directory must not be a symlink.")
    resolved_root = root.resolve(strict=False)
    resolved_home = home.home().resolve(strict=False)
    if not resolved_root.is_relative_to(resolved_home):
        raise ValueError("Desktop themes directory escapes MISAKA_HOME.")
    return root


def _safe_theme_path(theme_id: str) -> Path:
    safe_id = validate_theme_id(theme_id)
    root = _ensure_safe_roots()
    candidate = root / f"{safe_id}.json"
    resolved_root = root.resolve(strict=False)
    resolved_file = candidate.resolve(strict=False)
    if resolved_file.parent != resolved_root:
        raise ValueError("Theme path escapes desktop themes directory.")
    if candidate.is_symlink() or candidate.is_junction():
        raise ValueError("Theme file must not be a symlink.")
    return candidate


def _read_custom_file(path: Path) -> dict[str, Any] | None:
    if path.is_symlink() or path.is_junction() or not path.is_file():
        return None
    try:
        with path.open("rb") as stream:
            raw_bytes = stream.read(MAX_THEME_BYTES + 1)
    except OSError:
        return None
    if len(raw_bytes) > MAX_THEME_BYTES:
        return None
    try:
        data = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    stem = path.stem
    try:
        validate_theme_id(stem)
        light_a = normalize_anchors(data.get("light", {}), "light")
        dark_a = normalize_anchors(data.get("dark", {}), "dark")
    except (KeyError, ValueError):
        return None
    ui_font = str(data.get("uiFont") or "system")
    code_font = str(data.get("codeFont") or "mono")
    record = {
        "id": stem,
        "label": str(data.get("label") or stem).strip()[:80] or stem,
        "group": "custom",
        "description": str(data.get("description") or "").strip()[:160],
        "uiFont": ui_font if ui_font in ALLOWED_UI_FONTS else "system",
        "codeFont": code_font if code_font in ALLOWED_CODE_FONTS else "mono",
        "sourceFormat": str(data.get("sourceFormat") or "misaka-v1"),
        "anchors": {"light": light_a, "dark": dark_a},
    }
    return resolve_theme_record(record)


def list_custom_themes() -> list[dict[str, Any]]:
    try:
        root = _ensure_safe_roots()
    except ValueError:
        return []
    if not root.is_dir():
        return []
    themes: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json")):
        resolved = _read_custom_file(path)
        if resolved is not None:
            themes.append(resolved)
    return themes


def get_custom_theme(theme_id: str) -> dict[str, Any] | None:
    path = _safe_theme_path(theme_id)
    return _read_custom_file(path)


def normalize_label(label: str) -> str:
    if re.search(r"[\x00-\x1f\x7f]", label):
        raise ValueError("Theme label contains control characters.")
    clean = label.strip()[:80]
    if not clean:
        raise ValueError("Theme label is required.")
    return clean


def normalize_fonts(ui: str, code: str) -> tuple[str, str]:
    return (ui if ui in ALLOWED_UI_FONTS else "system", code if code in ALLOWED_CODE_FONTS else "mono")


def save_theme(
    theme_id: str,
    label: str,
    anchors: dict[str, dict[str, Any]],
    *,
    description: str = "",
    ui_font: str = "system",
    code_font: str = "mono",
    source_format: str = "misaka-v1",
) -> dict[str, Any]:
    path = _safe_theme_path(theme_id)
    clean_label = normalize_label(label)
    if not isinstance(anchors, dict) or "light" not in anchors or "dark" not in anchors:
        raise ValueError("Theme anchors must include both 'light' and 'dark' palettes.")

    light_a = normalize_anchors(anchors["light"], "light")
    dark_a = normalize_anchors(anchors["dark"], "dark")

    if not path.exists():
        existing = list_custom_themes()
        if len(existing) >= MAX_CUSTOM_THEMES:
            raise ValueError(f"Maximum of {MAX_CUSTOM_THEMES} custom desktop themes reached.")

    safe_ui, safe_code = normalize_fonts(ui_font, code_font)
    raw_record = {
        "id": theme_id,
        "label": clean_label,
        "group": "custom",
        "description": str(description or "").strip()[:160],
        "uiFont": safe_ui,
        "codeFont": safe_code,
        "sourceFormat": source_format,
        "anchors": {"light": light_a, "dark": dark_a},
    }
    resolved = resolve_theme_record(raw_record)
    payload = export_misaka_json(resolved)
    payload["sourceFormat"] = source_format
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(encoded) > MAX_THEME_BYTES:
        raise ValueError("Serialized theme exceeds 64 KB limit.")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic.write_bytes(path, encoded, mode=0o600)
    return resolved


def delete_theme(theme_id: str) -> bool:
    path = _safe_theme_path(theme_id)
    if not path.exists():
        return False
    path.unlink()
    return True
