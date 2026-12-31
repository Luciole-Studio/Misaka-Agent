"""Curated desktop theme presets (4 native Misaka families + 12 MIT DSH presets).

Community palette anchor sets are adapted from:
- BarneyZhaoooo/dsh-theme-native (MIT License)
- orxz/deepseek-harness-themes (MIT License)
"""

from __future__ import annotations

from typing import Any

from .engine import derive_desktop_tokens, evaluate_contrast

BUILTIN_PRESETS: tuple[dict[str, Any], ...] = (
    # --- 4 Native Misaka Families ---
    {
        "id": "classic",
        "label": "经典默认",
        "group": "builtin",
        "description": "Misaka 默认瓷白与石墨深灰配色",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#ffffff", "fg": "#18181b", "accent": "#b12a55", "surface": "#f8f9fa", "sidebar": "#f6f7f8"},
            "dark": {"bg": "#17181c", "fg": "#f3f4f6", "accent": "#cb3862", "surface": "#1e2026", "sidebar": "#131417"},
        },
    },
    {
        "id": "sky",
        "label": "天空",
        "group": "builtin",
        "description": "清透冷静的晴空蓝与中性灰",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#ffffff", "fg": "#1f2328", "accent": "#0969da", "surface": "#f6f8fa", "sidebar": "#f0f4f8"},
            "dark": {"bg": "#0f141c", "fg": "#e6edf3", "accent": "#58a6ff", "surface": "#161d27", "sidebar": "#0b0f15"},
        },
    },
    {
        "id": "parchment",
        "label": "羊皮纸",
        "group": "builtin",
        "description": "温润暖纸与陶土强调色，适合长文精读",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#faf8f5", "fg": "#292524", "accent": "#a44126", "surface": "#f4efe8", "sidebar": "#efe8de"},
            "dark": {"bg": "#1c1917", "fg": "#f5f2eb", "accent": "#e08463", "surface": "#24201d", "sidebar": "#161412"},
        },
    },
    {
        "id": "forest",
        "label": "森林绿",
        "group": "builtin",
        "description": "低饱和松林护眼绿",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#f7faf8", "fg": "#1b2a20", "accent": "#1a703e", "surface": "#eff5f1", "sidebar": "#e9f1ec"},
            "dark": {"bg": "#131b16", "fg": "#edf4ef", "accent": "#6ec28a", "surface": "#1a251e", "sidebar": "#0e1511"},
        },
    },
    # --- 12 Curated DSH Community & Reading Presets (MIT) ---
    {
        "id": "flexoki",
        "label": "Flexoki",
        "group": "community",
        "description": "暖墨纸质阅读基调（Flexoki Paper & Ink）",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#fffcf0", "fg": "#100f0f", "accent": "#205ea6", "surface": "#f2f0e5", "sidebar": "#ebe8db"},
            "dark": {"bg": "#100f0f", "fg": "#cecdc3", "accent": "#66a0c8", "surface": "#1c1b1a", "sidebar": "#0b0a0a"},
        },
    },
    {
        "id": "catppuccin",
        "label": "Catppuccin",
        "group": "community",
        "description": "柔和舒缓的 Latte 与 Mocha 经典组合",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#eff1f5", "fg": "#4c4f69", "accent": "#8839ef", "surface": "#e6e9ef", "sidebar": "#dce0e8"},
            "dark": {"bg": "#1e1e2e", "fg": "#cdd6f4", "accent": "#cba6f7", "surface": "#252639", "sidebar": "#181825"},
        },
    },
    {
        "id": "gruvbox",
        "label": "Gruvbox",
        "group": "community",
        "description": "复古暖琥珀与深炭棕",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#fbf1c7", "fg": "#3c3836", "accent": "#af3a03", "surface": "#f2e5bc", "sidebar": "#ebdbb2"},
            "dark": {"bg": "#282828", "fg": "#ebdbb2", "accent": "#fabd2f", "surface": "#32302f", "sidebar": "#1d2021"},
        },
    },
    {
        "id": "everforest",
        "label": "Everforest",
        "group": "community",
        "description": "柔和苔藓绿与低疲劳对比",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#fdf6e3", "fg": "#435057", "accent": "#4c7224", "surface": "#f4eed9", "sidebar": "#ece6cf"},
            "dark": {"bg": "#2d353b", "fg": "#d3c6aa", "accent": "#a7c080", "surface": "#343f44", "sidebar": "#232a2e"},
        },
    },
    {
        "id": "nord",
        "label": "Nord",
        "group": "community",
        "description": "极地霜蓝与冷静岩板灰",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#eceff4", "fg": "#2e3440", "accent": "#3b6ea5", "surface": "#e5e9f0", "sidebar": "#d8dee9"},
            "dark": {"bg": "#2e3440", "fg": "#eceff4", "accent": "#88c0d0", "surface": "#363e4d", "sidebar": "#242933"},
        },
    },
    {
        "id": "rose-pine",
        "label": "Rosé Pine",
        "group": "community",
        "description": "玫瑰松木 Dawn 与 Main 柔和色调",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#faf4ed", "fg": "#464261", "accent": "#9b435c", "surface": "#f2e9e1", "sidebar": "#ebe0d6"},
            "dark": {"bg": "#191724", "fg": "#e0def4", "accent": "#ebbcba", "surface": "#211f30", "sidebar": "#13111c"},
        },
    },
    {
        "id": "dracula",
        "label": "Dracula",
        "group": "community",
        "description": "鲜明高对比紫调夜间主题",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#f8f8f2", "fg": "#282a36", "accent": "#6d28d9", "surface": "#efefe8", "sidebar": "#e6e6de"},
            "dark": {"bg": "#282a36", "fg": "#f8f8f2", "accent": "#bd93f9", "surface": "#313444", "sidebar": "#21222c"},
        },
    },
    {
        "id": "tokyo-night",
        "label": "Tokyo Night",
        "group": "community",
        "description": "东京夜色蓝紫霓虹与清朗日间版",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#e6e7ed", "fg": "#2c324a", "accent": "#2959aa", "surface": "#dcdee7", "sidebar": "#d2d5e0"},
            "dark": {"bg": "#1a1b26", "fg": "#c0caf5", "accent": "#7aa2f7", "surface": "#222434", "sidebar": "#15161f"},
        },
    },
    {
        "id": "github",
        "label": "GitHub",
        "group": "community",
        "description": "清爽克制的标准研发文档配色",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#ffffff", "fg": "#1f2328", "accent": "#0969da", "surface": "#f6f8fa", "sidebar": "#f3f4f6"},
            "dark": {"bg": "#0d1117", "fg": "#e6edf3", "accent": "#58a6ff", "surface": "#161b22", "sidebar": "#090c10"},
        },
    },
    {
        "id": "solarized",
        "label": "Solarized",
        "group": "community",
        "description": "经典精算对比度长时阅读配色",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#fdf6e3", "fg": "#073642", "accent": "#1b6ca8", "surface": "#eee8d5", "sidebar": "#e6dfc9"},
            "dark": {"bg": "#002b36", "fg": "#eee8d5", "accent": "#5ec4be", "surface": "#073642", "sidebar": "#00212b"},
        },
    },
    {
        "id": "kanagawa",
        "label": "Kanagawa",
        "group": "community",
        "description": "浮世绘墨蓝与和纸莲黄",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#f2ecbc", "fg": "#1f1f28", "accent": "#3b598a", "surface": "#e7dfb0", "sidebar": "#dcd3a1"},
            "dark": {"bg": "#1f1f28", "fg": "#dcd7ba", "accent": "#7e9cd8", "surface": "#282834", "sidebar": "#16161d"},
        },
    },
    {
        "id": "oled",
        "label": "OLED True Black",
        "group": "community",
        "description": "纯黑零眩光与高锐度极白",
        "uiFont": "system",
        "codeFont": "mono",
        "anchors": {
            "light": {"bg": "#ffffff", "fg": "#09090b", "accent": "#1d4ed8", "surface": "#f4f4f5", "sidebar": "#ececef"},
            "dark": {"bg": "#000000", "fg": "#f4f4f5", "accent": "#60a5fa", "surface": "#0c0d10", "sidebar": "#060608"},
        },
    },
)

PRESET_IDS: frozenset[str] = frozenset(p["id"] for p in BUILTIN_PRESETS)


def resolve_theme_record(raw: dict[str, Any]) -> dict[str, Any]:
    """Expand a compact preset/custom theme definition into full desktop tokens + contrast."""
    light_tokens = derive_desktop_tokens(raw["anchors"]["light"], "light")
    dark_tokens = derive_desktop_tokens(raw["anchors"]["dark"], "dark")
    return {
        "id": raw["id"],
        "label": raw["label"],
        "group": raw.get("group", "custom"),
        "description": raw.get("description", ""),
        "uiFont": raw.get("uiFont", "system"),
        "codeFont": raw.get("codeFont", "mono"),
        "sourceFormat": raw.get("sourceFormat", "misaka-v1"),
        "anchors": {
            "light": dict(raw["anchors"]["light"]),
            "dark": dict(raw["anchors"]["dark"]),
        },
        "tokens": {
            "light": light_tokens,
            "dark": dark_tokens,
        },
        "contrast": {
            "light": evaluate_contrast(light_tokens),
            "dark": evaluate_contrast(dark_tokens),
        },
    }


def list_resolved_presets() -> list[dict[str, Any]]:
    return [resolve_theme_record(p) for p in BUILTIN_PRESETS]


def find_preset(theme_id: str) -> dict[str, Any] | None:
    for preset in BUILTIN_PRESETS:
        if preset["id"] == theme_id:
            return resolve_theme_record(preset)
    return None
