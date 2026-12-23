"""Page navigation and offline OCR. Accepted corrections always create a new immutable edition."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import desk_store as store
from .contracts import Identifier

BASE = "/api/v1/workspaces/{id}/reading-layers"
_HEADING = re.compile(
    r"^(?:#{1,6}\s+|第[〇零一二三四五六七八九十百千两\d]+[编章节卷篇部]|(?:chapter|part|section|book)\s+\w+|[一二三四五六七八九十]+、|[序引结]言|前言|参考文献|附录)",
    re.IGNORECASE,
)
# Language packs the editing workbench offers. Anything else the machine has is not advertised.
_OCR_LANGUAGES = ("eng", "chi_sim", "jpn")


class OCRLanguageUnavailable(HTTPException):
    """The machine's Tesseract lacks a language pack the OCR request named. The body keeps the
    human-readable ``error`` string every client already renders, and adds a stable ``code`` and
    the language names so a localized client can word the prompt itself."""

    code = "ocr_language_unavailable"

    def __init__(self, language, missing, available):
        names = "、".join(missing)
        have = "、".join(available) or "无"
        super().__init__(
            409,
            f"本机 Tesseract 缺少所选 OCR 语言包（{names}），请安装语言包后重试，"
            f"或改用可用语言（{have}）、对照原图手工录入。",
        )
        self.fields = {
            "language": language,
            "missingLanguages": list(missing),
            "availableLanguages": list(available),
        }


class Browse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sourceId: Identifier
    start: int = Field(default=1, ge=1)


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["ocr", "save"]
    sourceId: Identifier
    page: int = Field(ge=1)
    language: Literal["chi_sim+eng", "eng", "chi_sim", "jpn", "jpn+eng"] = "chi_sim+eng"
    text: str = Field(default="", max_length=50000)
    base: str = Field(default="", max_length=64)
    requestId: str = Field(default="", max_length=128)


def _engine():
    if sys.platform == "win32":
        candidates = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            / "Tesseract-OCR"
            / "tesseract.exe"
        ]
    else:
        candidates = [
            Path(p) / "tesseract"
            for p in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin")
        ]
    return next((p for p in candidates if p.is_absolute() and p.is_file()), None)


@lru_cache(maxsize=8)
def _languages(binary):
    if binary is None:
        return []
    try:
        result = subprocess.run(
            [str(binary), "--list-langs"],
            cwd=binary.parent,
            capture_output=True,
            timeout=5,
            check=True,
            env=_environment(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return sorted(
            set(_OCR_LANGUAGES).intersection(
                result.stdout.decode("utf8", "replace").splitlines()
            )
        )
    except (OSError, subprocess.SubprocessError):
        return []


def _environment():
    env = {
        k: os.environ[k]
        for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG")
        if k in os.environ
    }
    env["OMP_THREAD_LIMIT"] = "2"
    return env


def _check_languages(binary, language):
    """Refuse a language the machine's Tesseract does not carry before rendering or spawning it;
    otherwise ``tesseract -l jpn`` fails and surfaces only as a generic 422."""
    available = _languages(binary)
    missing = [name for name in language.split("+") if name and name not in available]
    if missing:
        raise OCRLanguageUnavailable(language, missing, available)


def _recognize(source, workspace, page, language):
    binary = _engine()
    if not binary:
        raise HTTPException(409, "未找到本机 Tesseract，可对照原图手工录入。")
    _check_languages(binary, language)
    png = source.page(workspace, page, image=True).body
    env = _environment()
    try:
        result = subprocess.run(
            [str(binary), "stdin", "stdout", "-l", language],
            cwd=binary.parent,
            env=env,
            input=png,
            capture_output=True,
            timeout=90,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        text = result.stdout.decode("utf8").strip()
    except subprocess.CalledProcessError as error:
        stderr = error.stderr
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf8", "replace")
        if "Failed loading language" in (stderr or "") or "Error opening data file" in (stderr or ""):
            # The probe above is cached: a language pack removed since then lands here.
            raise OCRLanguageUnavailable(language, [language], _languages(binary)) from None
        raise HTTPException(422, "本页识别失败，请核对本机语言包或手工录入。") from None
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise HTTPException(422, "本页识别失败，请核对本机语言包或手工录入。") from None
    if not text or len(text) > 50000:
        raise HTTPException(422, "没有取得适合校订的文字，请对照原图录入。")
    return text


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _browse(root, wid, q):
    workspace, source = store.material(root, wid, q.sourceId)
    if q.start > source.pages:
        raise HTTPException(404, "材料中没有这一页。")
    rows = []
    stop = min(source.pages, q.start + 79)
    for page in range(q.start, stop + 1):
        text = source.text(workspace, page)
        lines = [s.strip() for s in text[:5000].splitlines() if s.strip()]
        heading = next(
            (s.lstrip("# ").strip()[:100] for s in lines if _HEADING.match(s)), ""
        )
        rows.append(
            {
                "page": page,
                "label": source.labels.get(page),
                "heading": heading,
                "lead": lines[0][:56] if lines else "缺少可读文字",
                "corrected": page in source.corrections,
                "base": _hash(text),
            }
        )
    return {
        "pages": rows,
        "next": stop + 1 if stop < source.pages else None,
        "ocr": bool(_engine()),
        "ocrLanguages": _languages(_engine()) if source.kind == "pdf" else [],
        "imageId": source.image_id,
        "sourceId": source.id,
    }


def _edit(root, wid, cmd):
    workspace, source = store.material(root, wid, cmd.sourceId)
    if source.kind != "pdf":
        raise HTTPException(415, "仅支持 PDF 文字层。")
    prior = source.text(workspace, cmd.page)
    base = _hash(prior)
    if cmd.action == "ocr":
        return {
            "base": base,
            "text": _recognize(source, workspace, cmd.page, cmd.language),
        }
    if not cmd.requestId or not cmd.text.strip() or cmd.text == prior:
        raise HTTPException(400, "请核对后填写有变化的校订文字。")
    if cmd.base != base:
        raise HTTPException(409, "原页内容已变化，请先保留当前校订并重新核对。")
    with store.transaction(root, wid) as (db, state):
        db.execute("""CREATE TABLE IF NOT EXISTS reading_layer_receipts (
            workspace TEXT, request TEXT, digest TEXT, source TEXT, PRIMARY KEY(workspace,request))""")
        digest = store.request_digest(cmd.model_dump())
        receipt = db.execute(
            "SELECT digest, source FROM reading_layer_receipts WHERE workspace=? AND request=?",
            (wid, cmd.requestId),
        ).fetchone()
        if receipt:
            if receipt[0] != digest:
                raise HTTPException(409, "该操作已经记录，不能替换已保存的校订。")
            return {"id": receipt[1]}
        corrections = {**source.corrections, cmd.page: cmd.text}
        if sum(map(len, corrections.values())) > 4_000_000:
            raise HTTPException(413, "此文字层的校订内容已达上限。")
        source.path(workspace)
        sid = store.token()
        image_name = source.image_name or source.name
        child = source.model_copy(
            update={
                "id": sid,
                "name": image_name[:-4] + " · 校订 " + sid[:6] + ".pdf",
                "image_id": source.image_id or source.id,
                "image_name": image_name,
                "corrections": corrections,
            }
        )
        db.execute(
            "INSERT INTO sources VALUES(?,?,?)", (sid, wid, child.model_dump_json())
        )
        db.execute(
            "INSERT INTO reading_layer_receipts VALUES(?,?,?,?)",
            (wid, cmd.requestId, digest, sid),
        )
        state.setdefault("layerParents", {})[sid] = source.id
        state.setdefault("localOnly", []).append(sid)
        store.save(db, wid, state)
        return {"id": sid}


async def dispatch(request):
    root, wid = request.app.state.root, request.path_params["id"]
    if request.method == "GET":
        value = await asyncio.to_thread(
            _browse, root, wid, Browse.model_validate(dict(request.query_params))
        )
    else:
        value = await asyncio.to_thread(
            _edit, root, wid, Edit.model_validate(await request.json())
        )
    return JSONResponse(value)


routes = [Route(BASE, dispatch, methods=["GET", "POST"])]
