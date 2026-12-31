"""Oklab color derivation and WCAG 2.1 contrast engine for Misaka desktop themes.

Ported and adapted from:
- BarneyZhaoooo/dsh-theme-native (MIT License): Oklab color-space mixing, anchor-to-token
  surface ramp derivation, and `raiseToContrast` WCAG lightness ladder.
- orxz/deepseek-harness-themes (MIT License): REQUIRED_TOKENS completeness check and
  WCAG contrast verification thresholds.
"""

from __future__ import annotations

import math
import re
from typing import Any, Literal

Mode = Literal["dark", "light"]

_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

# Exact ordered inventory matching gui/apps/web/src/community/theme/tokens.ts PALETTE.
COLOR_ROLES: tuple[str, ...] = (
    "accent",
    "accent-soft",
    "on-accent",
    "on-danger",
    "on-chart",
    "surface-0",
    "surface-1",
    "surface-2",
    "surface-3",
    "surface-hover",
    "border-subtle",
    "border",
    "border-strong",
    "border-accent",
    "text-main",
    "muted",
    "dim",
    "disabled",
    "focus-ring",
    "thinking-text",
    "research-notice-border",
    "research-notice-surface",
    "research-notice-text",
    "research-contract",
    "success",
    "warning",
    "danger",
    "info",
    "success-surface",
    "warning-surface",
    "danger-surface",
    "info-surface",
    "success-border",
    "warning-border",
    "danger-border",
    "info-border",
    "chart-1",
    "chart-2",
    "chart-3",
    "chart-4",
    "chart-5",
    "chart-6",
    "switch-thumb",
    "overlay",
    "copy-success",
    "activity-ping",
    "activity-dot",
    "permission-plan",
    "permission-edit",
    "permission-bypass",
    "slider-thumb",
    "slider-thumb-border",
    "slider-passed",
    "slider-streak",
    "brand-zhipu",
    "brand-deepseek",
    "brand-anthropic",
    "brand-openai",
    "brand-kimi",
    "brand-xiaomi",
    "brand-qwen",
    "brand-custom",
    "scrollbar-thumb",
    "scrollbar-hover",
    "shadow-ink",
    "shadow-catch",
    "glass-highlight",
    "well",
    "band-1",
    "band-2",
    "band-3",
    "thinking-quiet",
    "md-heading",
    "md-link",
    "md-code",
    "md-quote",
    "md-quote-border",
    "md-hr",
    "md-list-marker",
    "md-table-header",
    "tool-title",
    "tool-output",
    "tool-error",
    "tool-error-border",
    "graph-background",
    "graph-grid",
    "graph-edge",
    "graph-edge-active",
    "graph-edge-strong",
    "graph-minimap-mask",
    "graph-control-bg",
    "graph-control-surface",
    "graph-minimap-background",
    "graph-control-hover",
    "graph-control-text",
    "graph-control-border",
    "window-background",
    "window-symbol",
)


def normalize_hex(value: str, *, allow_alpha: bool = False) -> str:
    """Validate and normalize a CSS hex color to lowercase #rrggbb (or #rrggbbaa)."""
    if not isinstance(value, str):
        raise ValueError("Color value must be a string.")  # noqa: TRY004 - malformed theme values share the import validation error.
    s = value.strip()
    if s and not s.startswith("#"):
        s = "#" + s
    m = _HEX_RE.match(s)
    if not m:
        raise ValueError(f"Invalid hex color: {value!r}")
    body = m.group(1).lower()
    if len(body) == 3:
        return "#" + "".join(ch * 2 for ch in body)
    if len(body) == 8:
        if allow_alpha:
            return "#" + body
        return "#" + body[:6]
    return "#" + body


def _clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else min(x, 1.0)


def hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    norm = normalize_hex(hex_color)
    return (
        int(norm[1:3], 16) / 255.0,
        int(norm[3:5], 16) / 255.0,
        int(norm[5:7], 16) / 255.0,
    )


def rgb_to_hex(r: float, g: float, b: float) -> str:
    ri = round(_clamp01(r) * 255.0)
    gi = round(_clamp01(g) * 255.0)
    bi = round(_clamp01(b) * 255.0)
    return f"#{ri:02x}{gi:02x}{bi:02x}"


def _srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(c: float) -> float:
    c = _clamp01(c)
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


def _cbrt(x: float) -> float:
    return math.copysign(abs(x) ** (1.0 / 3.0), x)


def hex_to_oklab(hex_color: str) -> tuple[float, float, float]:
    r, g, b = (_srgb_to_linear(c) for c in hex_to_rgb(hex_color))
    l_ = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m_ = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s_ = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    lc, mc, sc = _cbrt(l_), _cbrt(m_), _cbrt(s_)
    L = 0.2104542553 * lc + 0.7936177850 * mc - 0.0040720468 * sc
    a = 1.9779984951 * lc - 2.4285922050 * mc + 0.4505937099 * sc
    bk = 0.0259040371 * lc + 0.7827717662 * mc - 0.8086757660 * sc
    return (L, a, bk)


def oklab_to_hex(L: float, a: float, bk: float) -> str:
    lc = L + 0.3963377774 * a + 0.2158037573 * bk
    mc = L - 0.1055613458 * a - 0.0638541728 * bk
    sc = L - 0.0894841775 * a - 1.2914855480 * bk
    l3, m3, s3 = lc * lc * lc, mc * mc * mc, sc * sc * sc
    r = +4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3
    g = -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3
    b = -0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3
    return rgb_to_hex(_linear_to_srgb(r), _linear_to_srgb(g), _linear_to_srgb(b))


def mix_oklab(hex_a: str, hex_b: str, t: float) -> str:
    """Perceptually uniform Oklab interpolation between two hex colors."""
    u = _clamp01(t)
    la, aa, ba = hex_to_oklab(hex_a)
    lb, ab, bb = hex_to_oklab(hex_b)
    return oklab_to_hex(la + (lb - la) * u, aa + (ab - aa) * u, ba + (bb - ba) * u)


def relative_luminance(hex_color: str) -> float:
    r, g, b = (_srgb_to_linear(c) for c in hex_to_rgb(hex_color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = relative_luminance(fg_hex)
    l2 = relative_luminance(bg_hex)
    lighter, darker = (l1, l2) if l1 >= l2 else (l2, l1)
    return (lighter + 0.05) / (darker + 0.05)


def raise_to_contrast(fg_hex: str, bg_hex: str, target_ratio: float) -> str:
    """Nudge Oklab lightness of fg_hex away from bg_hex until contrast >= target_ratio."""
    fg = normalize_hex(fg_hex)
    bg = normalize_hex(bg_hex)
    if contrast_ratio(fg, bg) >= target_ratio:
        return fg
    L, a, bk = hex_to_oklab(fg)
    bg_lum = relative_luminance(bg)
    # Exact WCAG luminance midpoint where white and black have equal contrast: sqrt(1.05 * 0.05) - 0.05 ≈ 0.1791
    go_light = bg_lum < (math.sqrt(1.05 * 0.05) - 0.05)
    lo, hi = (L, 1.0) if go_light else (0.0, L)
    best = "#ffffff" if go_light else "#000000"
    for _ in range(18):
        mid = (lo + hi) * 0.5
        # Soften chroma slightly near lightness extremes to stay cleanly inside sRGB gamut
        chroma_scale = 1.0 - max(0.0, (abs(mid - 0.5) - 0.35) / 0.15) * 0.45
        cand = oklab_to_hex(mid, a * chroma_scale, bk * chroma_scale)
        if contrast_ratio(cand, bg) >= target_ratio:
            best = cand
            if go_light:
                hi = mid
            else:
                lo = mid
        else:
            if go_light:
                lo = mid
            else:
                hi = mid
    if contrast_ratio(best, bg) < target_ratio:
        fallback = "#ffffff" if go_light else "#000000"
        return fallback if contrast_ratio(fallback, bg) > contrast_ratio(best, bg) else best
    return best


def pick_on_color(bg_hex: str) -> str:
    """Select legible foreground color (#ffffff or #111216) for badges/buttons on bg_hex."""
    white_cr = contrast_ratio("#ffffff", bg_hex)
    dark_cr = contrast_ratio("#111216", bg_hex)
    if white_cr >= 4.5:
        return "#ffffff"
    return "#ffffff" if white_cr >= dark_cr else "#111216"


def normalize_anchors(raw: dict[str, Any], mode: Mode) -> dict[str, str]:
    """Validate and normalize 3..9 anchor hex inputs for a single theme mode."""
    if not isinstance(raw, dict):
        raise ValueError("Theme anchors must be an object.")  # noqa: TRY004 - malformed theme values share the import validation error.
    bg = normalize_hex(raw["bg"])
    fg = normalize_hex(raw["fg"])
    accent = normalize_hex(raw["accent"])
    out: dict[str, str] = {"bg": bg, "fg": fg, "accent": accent}
    for opt in ("surface", "sidebar", "success", "warning", "danger", "info"):
        val = raw.get(opt)
        if isinstance(val, str) and val.strip():
            out[opt] = normalize_hex(val)
    return out


def derive_desktop_tokens(anchors: dict[str, Any], mode: Mode) -> dict[str, str]:
    """Deterministically derive Misaka Desktop's full 98-role ThemeColors map from 3-9 anchors."""
    if mode not in ("dark", "light"):
        raise ValueError(f"Unsupported theme mode: {mode!r}")
    a = normalize_anchors(anchors, mode)
    is_dark = mode == "dark"

    bg = a["bg"]
    fg = a["fg"]
    accent = a["accent"]
    surface_1 = a.get("surface") or (
        mix_oklab(bg, fg, 0.055) if is_dark else mix_oklab(bg, fg, 0.032)
    )
    well = a.get("sidebar") or (
        mix_oklab(bg, "#000000", 0.22) if is_dark else mix_oklab(bg, fg, 0.045)
    )

    # Elevation ramp
    surface_2 = mix_oklab(surface_1, fg, 0.055 if is_dark else 0.045)
    surface_3 = mix_oklab(surface_2, fg, 0.055 if is_dark else 0.045)
    surface_hover = mix_oklab(surface_1, fg, 0.038 if is_dark else 0.032)

    # Borders
    border_subtle = mix_oklab(bg, fg, 0.09 if is_dark else 0.10)
    border = mix_oklab(bg, fg, 0.15 if is_dark else 0.16)
    border_strong = mix_oklab(bg, fg, 0.26 if is_dark else 0.28)
    border_accent = mix_oklab(bg, accent, 0.52 if is_dark else 0.42)

    # Typography ramp with WCAG contrast guarantees on surface-0
    text_main = fg
    muted = raise_to_contrast(mix_oklab(bg, fg, 0.72 if is_dark else 0.68), bg, 4.6)
    dim = raise_to_contrast(mix_oklab(bg, fg, 0.52 if is_dark else 0.54), bg, 3.05)
    disabled = mix_oklab(bg, fg, 0.36 if is_dark else 0.38)

    # Accent & focus derivatives
    accent_soft = raise_to_contrast(
        mix_oklab(accent, fg, 0.22 if is_dark else 0.05),
        bg,
        4.55,
    )
    on_accent = pick_on_color(accent)
    focus_ring = accent_soft

    # Semantics
    success = a.get("success") or ("#8fd19e" if is_dark else "#256d3b")
    warning = a.get("warning") or ("#e2b74a" if is_dark else "#8c5a0d")
    danger = a.get("danger") or ("#ef6c6c" if is_dark else "#b3302f")
    info = a.get("info") or ("#8bb7eb" if is_dark else "#285d96")
    success = raise_to_contrast(success, bg, 4.5)
    warning = raise_to_contrast(warning, bg, 4.5)
    danger = raise_to_contrast(danger, bg, 4.5)
    info = raise_to_contrast(info, bg, 4.5)

    on_danger = pick_on_color(danger)

    success_surface = mix_oklab(bg, success, 0.14 if is_dark else 0.13)
    warning_surface = mix_oklab(bg, warning, 0.15 if is_dark else 0.14)
    danger_surface = mix_oklab(bg, danger, 0.15 if is_dark else 0.13)
    info_surface = mix_oklab(bg, info, 0.15 if is_dark else 0.13)

    success_border = mix_oklab(bg, success, 0.38 if is_dark else 0.34)
    warning_border = mix_oklab(bg, warning, 0.40 if is_dark else 0.36)
    danger_border = mix_oklab(bg, danger, 0.40 if is_dark else 0.35)
    info_border = mix_oklab(bg, info, 0.40 if is_dark else 0.35)

    # Research / thinking accents
    violet = "#9b7de0" if is_dark else "#6f54b3"
    research_notice_border = mix_oklab(bg, violet, 0.52 if is_dark else 0.48)
    research_notice_surface = mix_oklab(bg, violet, 0.16 if is_dark else 0.12)
    research_notice_text = raise_to_contrast(mix_oklab(violet, fg, 0.45 if is_dark else 0.35), research_notice_surface, 4.6)
    thinking_text = raise_to_contrast(mix_oklab(accent, fg, 0.42 if is_dark else 0.30), bg, 4.5)
    research_contract = accent_soft

    # Charts & bands
    chart_1 = accent
    chart_2 = warning
    chart_3 = success
    chart_4 = "#42a58c" if is_dark else "#2a7a66"
    chart_5 = info
    chart_6 = mix_oklab(accent, violet, 0.5)

    shadow_ink = mix_oklab(bg, "#000000", 0.72) if is_dark else mix_oklab(fg, accent, 0.15)
    minimap_mask = f"{bg}b3"

    tokens: dict[str, str] = {
        "accent": accent,
        "accent-soft": accent_soft,
        "on-accent": on_accent,
        "on-danger": on_danger,
        "on-chart": "#ffffff",
        "surface-0": bg,
        "surface-1": surface_1,
        "surface-2": surface_2,
        "surface-3": surface_3,
        "surface-hover": surface_hover,
        "border-subtle": border_subtle,
        "border": border,
        "border-strong": border_strong,
        "border-accent": border_accent,
        "text-main": text_main,
        "muted": muted,
        "dim": dim,
        "disabled": disabled,
        "focus-ring": focus_ring,
        "thinking-text": thinking_text,
        "research-notice-border": research_notice_border,
        "research-notice-surface": research_notice_surface,
        "research-notice-text": research_notice_text,
        "research-contract": research_contract,
        "success": success,
        "warning": warning,
        "danger": danger,
        "info": info,
        "success-surface": success_surface,
        "warning-surface": warning_surface,
        "danger-surface": danger_surface,
        "info-surface": info_surface,
        "success-border": success_border,
        "warning-border": warning_border,
        "danger-border": danger_border,
        "info-border": info_border,
        "chart-1": chart_1,
        "chart-2": chart_2,
        "chart-3": chart_3,
        "chart-4": chart_4,
        "chart-5": chart_5,
        "chart-6": chart_6,
        "switch-thumb": "#ffffff",
        "overlay": "#00000099",
        "copy-success": "#10b981",
        "activity-ping": "#34d399",
        "activity-dot": "#10b981",
        "permission-plan": "#38bdf8",
        "permission-edit": "#34d399",
        "permission-bypass": "#fb7185",
        "slider-thumb": "#ffffff",
        "slider-thumb-border": "#ffffff" if is_dark else border,
        "slider-passed": "#ffffff",
        "slider-streak": "#ffffff",
        "brand-zhipu": "#3b6ea5",
        "brand-deepseek": "#4d6bfe",
        "brand-anthropic": "#d97757",
        "brand-openai": "#10a37f",
        "brand-kimi": "#7a5af8",
        "brand-xiaomi": "#ff6900",
        "brand-qwen": "#615ced",
        "brand-custom": dim,
        "scrollbar-thumb": mix_oklab(bg, fg, 0.16 if is_dark else 0.14),
        "scrollbar-hover": mix_oklab(bg, fg, 0.34 if is_dark else 0.30),
        "shadow-ink": shadow_ink,
        "shadow-catch": "#ffffff14" if is_dark else "transparent",
        "glass-highlight": "#ffffff24" if is_dark else "#ffffffcc",
        "well": well,
        "band-1": chart_1,
        "band-2": chart_6,
        "band-3": chart_5,
        "thinking-quiet": accent,
        "md-heading": text_main,
        "md-link": accent_soft,
        "md-code": accent_soft,
        "md-quote": muted,
        "md-quote-border": border_accent,
        "md-hr": border_subtle,
        "md-list-marker": accent_soft,
        "md-table-header": surface_2,
        "tool-title": text_main,
        "tool-output": text_main,
        "tool-error": danger,
        "tool-error-border": danger_border,
        "graph-background": bg,
        "graph-grid": border,
        "graph-edge": border,
        "graph-edge-active": accent,
        "graph-edge-strong": border_strong,
        "graph-minimap-mask": minimap_mask,
        "graph-control-bg": surface_2,
        "graph-control-surface": surface_1,
        "graph-minimap-background": surface_1,
        "graph-control-hover": surface_3,
        "graph-control-text": text_main,
        "graph-control-border": border_subtle,
        "window-background": bg,
        "window-symbol": text_main,
    }
    return tokens


def evaluate_contrast(colors: dict[str, str]) -> dict[str, Any]:
    """Evaluate WCAG 2.1 contrast thresholds on key desktop UI pairs."""
    surface_0 = colors["surface-0"]
    text_cr = round(contrast_ratio(colors["text-main"], surface_0), 2)
    muted_cr = round(contrast_ratio(colors["muted"], surface_0), 2)
    accent_cr = round(contrast_ratio(colors["accent"], surface_0), 2)
    on_accent_cr = round(contrast_ratio(colors["on-accent"], colors["accent"]), 2)

    warnings: list[str] = []
    if text_cr < 4.5:
        warnings.append("text")
    if muted_cr < 4.5:
        warnings.append("muted")
    if accent_cr < 3.0:
        warnings.append("accent")
    if on_accent_cr < 4.5:
        warnings.append("onAccent")

    return {
        "textOnSurface0": text_cr,
        "mutedOnSurface0": muted_cr,
        "accentOnSurface0": accent_cr,
        "onAccentOnAccent": on_accent_cr,
        "passed": len(warnings) == 0,
        "warnings": warnings,
    }


def synthesize_companion_anchors(anchors: dict[str, str], source_mode: Mode) -> dict[str, str]:
    """Synthesize a readable opposite-mode anchor set when an import only specifies one mode."""
    target_mode: Mode = "light" if source_mode == "dark" else "dark"
    _L_bg, a_bg, b_bg = hex_to_oklab(anchors["bg"])
    _L_fg, a_fg, b_fg = hex_to_oklab(anchors["fg"])
    L_acc, a_acc, b_acc = hex_to_oklab(anchors["accent"])

    if target_mode == "light":
        # Preserve subtle tint of source bg/fg at light paper lightness
        new_bg = oklab_to_hex(0.975, a_bg * 0.35, b_bg * 0.35)
        new_fg = oklab_to_hex(0.24, a_fg * 0.35, b_fg * 0.35)
        new_fg = raise_to_contrast(new_fg, new_bg, 9.0)
        new_accent = raise_to_contrast(oklab_to_hex(min(L_acc, 0.56), a_acc, b_acc), new_bg, 4.6)
        new_surface = mix_oklab(new_bg, new_fg, 0.032)
        new_sidebar = mix_oklab(new_bg, new_fg, 0.05)
    else:
        new_bg = oklab_to_hex(0.21, a_bg * 0.45, b_bg * 0.45)
        new_fg = oklab_to_hex(0.91, a_fg * 0.35, b_fg * 0.35)
        new_fg = raise_to_contrast(new_fg, new_bg, 9.0)
        new_accent = raise_to_contrast(oklab_to_hex(max(L_acc, 0.68), a_acc, b_acc), new_bg, 4.6)
        new_surface = mix_oklab(new_bg, new_fg, 0.055)
        new_sidebar = mix_oklab(new_bg, "#000000", 0.22)

    return {
        "bg": new_bg,
        "fg": new_fg,
        "accent": new_accent,
        "surface": new_surface,
        "sidebar": new_sidebar,
    }
