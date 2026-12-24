"""Import a selected file into a project and resolve its original pages locally."""

from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import stat
import subprocess
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from misaka import extensions
from misaka.core.documents import index as corpus
from misaka.core.material_files import _FORMATS, MAX_BYTES, PAGE_BATCH, safe_filename
from misaka.utils.atomic import write_bytes

MAX_SOURCES = 12
_UNAVAILABLE = "材料已被移动或修改，请重新导入。"


def reader():
    adapter = extensions.desktop_api("reading")
    if adapter is None:
        raise HTTPException(503, "当前安装不包含阅读扩展，仍可使用项目和对话。")
    return adapter


def checked_child(path: Path) -> Path:
    """Reject redirects, including dangling links and Windows junctions."""
    try:
        if not path.is_junction() and path.resolve() == path:
            try:
                info = path.lstat()
            except FileNotFoundError:
                return path
            if stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
                return path
    except (OSError, RuntimeError):
        pass
    raise HTTPException(403, "项目路径存在重定向，请检查目录后重试。")


def _check_index(workspace: Path, doc_id: str):
    root = checked_child(workspace / ".pageindex")
    locks = checked_child(root / ".locks")
    for suffix in (".lock", ".reading.lock"):
        checked_child(locks / (doc_id + suffix))
    doc = checked_child(root / doc_id)
    checked_child(doc / "pages")
    checked_child(doc / "meta.json")
    if doc.exists() and not corpus.resolve_doc(doc_id, workspace=str(workspace)):
        raise HTTPException(409, "本地索引已有冲突记录，请检查项目中的材料索引。")


def _page_hashes(data: bytearray, suffix: str, count: int) -> list[str]:
    # Native ingest may reuse a pre-existing project index. Derive the pins from
    # the actual selected bytes, independent of the project's mutable cache.
    with tempfile.TemporaryDirectory(prefix="misaka-import-") as directory:
        original = Path(directory) / ("selected" + suffix)
        original.write_bytes(data)
        pages = corpus.extract_pages(str(original))
    if len(pages) != count:
        raise HTTPException(409, _UNAVAILABLE)
    # The native index writes in text mode and read_page uses universal newlines.
    return [
        hashlib.sha256(
            text.replace("\n", os.linesep).replace("\r\n", "\n").replace("\r", "\n").encode()
        ).hexdigest()
        for text in pages
    ]


class Source(BaseModel):
    """A unique import, even if the native index already knows its content hash."""

    id: str
    name: str
    kind: Literal["pdf", "md", "txt"]
    size: int
    pages: int
    needsOcr: bool
    digest: str
    page_hashes: list[str] = Field(default_factory=list)
    labels: dict[int, str] = Field(default_factory=dict)
    # The native index refuses image-only PDFs and very short texts. Keep those
    # originals and their exact text layers available for manual verification.
    unindexed: list[str] | None = None
    # Corrections refer to one immutable PDF import and never change its original text index.
    image_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    image_name: str | None = None
    corrections: dict[int, str] = Field(default_factory=dict)

    def public(self) -> dict:
        return self.model_dump(exclude={"digest", "labels", "page_hashes", "unindexed",
                                       "image_id", "image_name", "corrections"}) | {"sourceVersion": self.digest}

    @property
    def doc_id(self) -> str:
        return self.digest[:12]

    def path(self, workspace: Path) -> Path:
        if self.image_id and (self.kind != "pdf" or not self.image_name or not safe_filename(self.image_name)):
            raise HTTPException(409, _UNAVAILABLE)
        path = checked_child(workspace / "downloads" / (self.image_id or self.id) /
                             (self.image_name if self.image_id else self.name))
        if not path.is_file() or path.stat().st_size != self.size or corpus.sha256_file(path) != self.digest:
            raise HTTPException(409, _UNAVAILABLE)
        _check_index(workspace, self.doc_id)
        return path

    def text(self, workspace: Path, number: int) -> str:
        if not 1 <= number <= self.pages:
            raise HTTPException(404, "材料中没有这一页。")
        if number in self.corrections:
            return self.corrections[number]
        if self.unindexed is not None:
            return self.unindexed[number - 1]
        page = workspace / ".pageindex" / self.doc_id / "pages" / f"p{number:04d}.txt"
        if not checked_child(page).is_file():
            raise HTTPException(409, _UNAVAILABLE)
        text = corpus.read_page(self.doc_id, number, workspace=str(workspace))
        if (
            text is None
            or len(self.page_hashes) != self.pages
            or hashlib.sha256(text.encode()).hexdigest() != self.page_hashes[number - 1]
        ):
            raise HTTPException(409, _UNAVAILABLE)
        return text

    def page(self, workspace: Path, number: int, *, image: bool) -> Response:
        path = self.path(workspace)
        if not 1 <= number <= self.pages:
            raise HTTPException(404, "材料中没有这一页。")
        if image:
            if self.kind != "pdf":
                raise HTTPException(415, "只有 PDF 提供原页图像。")
            # Use the same bounded, short-lived PDFium child as doc_page_image.
            from misaka.core.documents.wiring.documents import _render_page

            try:
                png, count = _render_page(str(path), number, 1.75)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                raise HTTPException(422, "无法显示这页 PDF，请检查文件。") from None
            if not png or count != self.pages:
                raise HTTPException(409, _UNAVAILABLE)
            return Response(png, media_type="image/png")
        return JSONResponse(self._page_record(workspace, number))

    def _page_record(self, workspace: Path, number: int) -> dict:
        text = self.text(workspace, number)
        return {"name": self.name, "text": text, "page": number, "pages": self.pages,
                "printedPage": self.labels.get(number), "needsOcr": self.kind == "pdf" and not text.strip()}

    def page_batch(self, workspace: Path, first: int, last: int) -> JSONResponse:
        if not 1 <= first <= last <= self.pages or last - first >= PAGE_BATCH:
            raise HTTPException(400, "请缩小或核对请求的页段。")
        self.path(workspace)
        return JSONResponse({"items": [self._page_record(workspace, n) for n in range(first, last + 1)]})


async def read_upload(request: Request) -> tuple[str, bytearray]:
    name = request.query_params.get("name", "")
    if Path(name).suffix.lower() not in _FORMATS or not safe_filename(name):
        raise HTTPException(400, "请选择文件名有效的 PDF、Markdown 或纯文本文件。")
    data = bytearray()
    async for part in request.stream():
        if len(data) + len(part) > MAX_BYTES:
            raise HTTPException(413, "每份材料不能超过 32 MiB。")
        data.extend(part)
    if not data:
        raise HTTPException(400, "不能导入空文件。")
    return name, data


def _reserve(workspace: Path, path: Path, data: bytearray) -> str:
    digest = hashlib.sha256(data).hexdigest()
    checked_child(workspace / "downloads")
    _check_index(workspace, digest[:12])
    path.parent.mkdir(parents=True, mode=0o700)
    return digest


def _discard(path: Path):
    # Remove only our copy. A failed import never warrants a recursive delete.
    with suppress(HTTPException, OSError):
        checked_child(path).unlink(missing_ok=True)
        checked_child(path.parent).rmdir()


def _store(path: Path, data: bytearray) -> list[str]:
    write_bytes(path, data, mode=0o600)
    labels = []
    if path.suffix.lower() == ".pdf":
        labels = corpus._pdf_page_labels(str(path))
        if not labels:
            raise HTTPException(422, "请检查 PDF 是否损坏或需要密码。")
    return labels


async def import_file(workspace: Path, name: str, data: bytearray) -> Source:
    provider = reader()
    kind = _FORMATS[Path(name).suffix.lower()]
    sid = secrets.token_hex(16)
    path = workspace / "downloads" / sid / name
    try:
        digest = await asyncio.to_thread(_reserve, workspace, path, data)
    except OSError:
        raise HTTPException(409, "无法创建材料目录，请检查写入权限。") from None
    imported = False
    try:
        labels = await asyncio.to_thread(_store, path, data)
        unindexed = None
        try:
            record, _ = await provider.add(str(path), str(workspace), str(path.parent))
            count = record["pages"]
            if record["doc_id"] != digest[:12] or (labels and count != len(labels)):
                raise HTTPException(409, _UNAVAILABLE)
            row = corpus.doc_row(record["doc_id"], workspace=str(workspace)) or {}
            needs_ocr = kind == "pdf" and bool(row.get("unread_pages"))
        except provider.error:
            if kind == "pdf":
                unindexed = await asyncio.to_thread(corpus._pdf_text_layer, str(path))
                unindexed = unindexed or [""] * len(labels)
                if len(unindexed) != len(labels):
                    raise HTTPException(422, "PDF 页数不一致，无法可靠定位原文。") from None
            else:
                unindexed = await asyncio.to_thread(corpus.extract_pages, str(path))
                if not unindexed:
                    raise HTTPException(422, "材料中没有可读文字。") from None
            if corpus._has_text_layer(unindexed):
                raise HTTPException(422, "材料未能通过索引检查，请检查文件。") from None
            needs_ocr = kind == "pdf" and any(not text.strip() for text in unindexed)
            count = len(unindexed)
        # Unindexed text lives entirely in our private record, outside the project.
        hashes = (
            [] if unindexed is not None else await asyncio.to_thread(_page_hashes, data, path.suffix, count)
        )
        source = Source(
            id=sid,
            page_hashes=hashes,
            name=name,
            kind=kind,
            size=len(data),
            pages=count,
            needsOcr=needs_ocr,
            digest=digest,
            unindexed=unindexed,
            labels={i: label for i, label in enumerate(labels, 1) if label and label != str(i)},
        )
        imported = True
        return source
    except (ValueError, OSError):
        raise HTTPException(422, "无法导入材料，请检查文件格式、编码与写入权限。") from None
    finally:
        if not imported:
            await asyncio.to_thread(_discard, path)
