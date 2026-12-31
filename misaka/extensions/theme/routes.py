"""HTTP API routes (/api/v1/themes*) for the bundled Misaka desktop theme extension."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .engine import derive_desktop_tokens, evaluate_contrast, normalize_anchors
from .formats import parse_theme_content
from .presets import list_resolved_presets, resolve_theme_record
from .storage import (
    MAX_CUSTOM_THEMES,
    delete_theme,
    disambiguate_theme_id,
    list_custom_themes,
    normalize_fonts,
    normalize_label,
    save_theme,
    validate_theme_id,
)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ThemePreviewCmd(_StrictModel):
    mode: Literal["dark", "light"]
    anchors: dict[str, str | None]


class ThemeSaveCmd(_StrictModel):
    id: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=160)
    anchors: dict[str, dict[str, str | None]]
    uiFont: str = Field(default="system", max_length=32)
    codeFont: str = Field(default="mono", max_length=32)


class ThemeImportCmd(_StrictModel):
    content: str = Field(min_length=1, max_length=70000)
    filename: str = Field(default="", max_length=160)
    id: str | None = Field(default=None, max_length=64)
    label: str | None = Field(default=None, max_length=80)
    dryRun: bool = False


async def _parse_json(request: Request, model_cls: type[_StrictModel]) -> Any:
    try:
        raw = await request.json()
    except Exception as exc:
        raise HTTPException(400, "请求体必须是合法 JSON。") from exc
    try:
        return model_cls.model_validate(raw)
    except Exception as exc:
        raise HTTPException(400, f"主题参数无效：{exc}") from exc


async def list_themes(_request: Request) -> JSONResponse:
    presets = list_resolved_presets()
    custom = await asyncio.to_thread(list_custom_themes)
    return JSONResponse(
        {
            "presets": presets,
            "custom": custom,
            "totalPresets": len(presets),
            "maxCustom": MAX_CUSTOM_THEMES,
        }
    )


async def preview_theme(request: Request) -> JSONResponse:
    cmd = await _parse_json(request, ThemePreviewCmd)
    try:
        anchors = normalize_anchors(cmd.anchors, cmd.mode)
        tokens = derive_desktop_tokens(anchors, cmd.mode)
        contrast = evaluate_contrast(tokens)
    except (KeyError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return JSONResponse(
        {
            "mode": cmd.mode,
            "anchors": anchors,
            "tokens": tokens,
            "contrast": contrast,
        }
    )


async def create_or_update_theme(request: Request) -> JSONResponse:
    cmd = await _parse_json(request, ThemeSaveCmd)
    try:
        theme = await asyncio.to_thread(
            save_theme,
            cmd.id,
            cmd.label,
            cmd.anchors,
            description=cmd.description,
            ui_font=cmd.uiFont,
            code_font=cmd.codeFont,
        )
    except (KeyError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(500, "Unable to save theme.") from exc
    return JSONResponse({"theme": theme})


async def import_theme(request: Request) -> JSONResponse:
    cmd = await _parse_json(request, ThemeImportCmd)
    try:
        parsed = parse_theme_content(cmd.content, filename=cmd.filename)
        if cmd.id is not None and cmd.id.strip():
            target_id = validate_theme_id(cmd.id)
        else:
            target_id = validate_theme_id(disambiguate_theme_id(parsed["id"]))
        target_label = normalize_label(cmd.label or parsed["label"])
        parsed["uiFont"], parsed["codeFont"] = normalize_fonts(
            parsed.get("uiFont", "system"), parsed.get("codeFont", "mono")
        )
        if cmd.dryRun:
            preview_rec = resolve_theme_record(
                {
                    **parsed,
                    "id": target_id,
                    "label": target_label,
                    "group": "custom",
                }
            )
            return JSONResponse(
                {
                    "detectedFormat": parsed["detectedFormat"],
                    "theme": preview_rec,
                    "saved": False,
                }
            )
        saved = await asyncio.to_thread(
            save_theme,
            target_id,
            target_label,
            parsed["anchors"],
            description=parsed.get("description", ""),
            ui_font=parsed.get("uiFont", "system"),
            code_font=parsed.get("codeFont", "mono"),
            source_format=parsed["detectedFormat"],
        )
    except (KeyError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(500, "Unable to import theme.") from exc
    return JSONResponse(
        {
            "detectedFormat": parsed["detectedFormat"],
            "theme": saved,
            "saved": True,
        }
    )


async def remove_theme(request: Request) -> JSONResponse:
    theme_id = request.path_params["theme_id"]
    try:
        deleted = await asyncio.to_thread(delete_theme, theme_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(500, "Unable to remove theme.") from exc
    if not deleted:
        raise HTTPException(404, f"未找到自定义主题：{theme_id}")
    return JSONResponse({"deleted": True, "id": theme_id})


routes = [
    Route("/api/v1/themes", list_themes, methods=["GET"]),
    Route("/api/v1/themes", create_or_update_theme, methods=["POST"]),
    Route("/api/v1/themes/preview", preview_theme, methods=["POST"]),
    Route("/api/v1/themes/import", import_theme, methods=["POST"]),
    Route("/api/v1/themes/{theme_id}", remove_theme, methods=["DELETE"]),
]
