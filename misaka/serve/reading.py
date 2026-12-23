"""Native, model-free reading graphs and bounded source excerpts for chat and research."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .sources import MAX_SOURCES, Source, checked_child, reader

MAX_CONTEXT = 16_000
_NUMBER = r"[0-9]{1,6}"
_DASH = r"[-–—~至到]"
_EXPRESSION = rf"{_NUMBER}(?:\s*(?:{_DASH}|[,，、;；])\s*{_NUMBER})*"
_PAGES = re.compile(
    rf"(?<!\d)(?:(\b(?:pages?|pp?\.))\s*)?({_EXPRESSION})(?!\d)(?:\s*([页頁]))?", re.IGNORECASE
)


def page_numbers(value: str, total: int) -> list[int]:
    """Anchor only an explicit page or range. Commas and 、 never imply intervening pages."""
    match = re.fullmatch(rf"\s*(?:第|pages?|pp?\.)?\s*({_EXPRESSION})\s*[页頁]?\s*", value, re.IGNORECASE)
    if not match:
        return []
    result = {}
    for piece in re.split(r"[,，、;；]", match[1]):
        ends = [int(s) for s in re.split(_DASH, piece)]
        if 1 <= ends[0] <= ends[-1] <= total and ends[-1] - ends[0] < 1000:
            result.update(dict.fromkeys(range(ends[0], ends[-1] + 1)))
    return list(result)


def _terms(question: str) -> list[str]:
    # Character pairs find Chinese words without a language-specific tokenizer.
    terms = {}
    for token in re.findall(r"[\u3041-\u309f\u30a0-\u30ff\uff66-\uff9f\u3400-\u9fff]+|[a-z0-9]{2,}", question.casefold()):
        if token.isascii() or len(token) == 1:
            terms[token] = None
        else:
            terms.update(dict.fromkeys(token[i : i + 2] for i in range(len(token) - 1)))
    return list(terms)[:64]


def _passages(source: Source, workspace: Path, terms: list[str], requested: list[str]):
    """Prefer explicitly requested pages, otherwise retain a few likely matches per source."""
    if requested:
        numbers = dict.fromkeys(n for label in requested for n in page_numbers(label, source.pages))
        if not numbers:
            return [], "所选页码超出了材料范围。"
        texts = [(number, source.text(workspace, number), 0) for number in list(numbers)[:8]]
        return [item for item in texts if item[1].strip()], "所选页没有可读文字，请查看原页。"

    best = []
    scanned = 0
    for number in range(1, min(2000, source.pages) + 1):
        text = source.text(workspace, number)
        scanned += len(text)
        if not text.strip():
            continue
        folded = text.casefold()
        hits = [pos for term in terms if (pos := folded.find(term)) >= 0]
        best.append((len(hits), -number, text, min(hits, default=0)))
        best.sort(reverse=True)
        del best[4:]
        if scanned > 8_000_000 or (not terms and len(best) == 4):
            break
    return [(-n, text, at) for _, n, text, at in best], "没有可检索文字，请核对原页或先进行文字识别。"


def context_for(root: Path, workspace_id: str, source_ids: list[str], question: str) -> str:
    """Outbound excerpts for model conversations and legacy research."""
    return _context(root, workspace_id, source_ids, question, outbound=True)


def local_context_for(root: Path, workspace_id: str, source_ids: list[str], question: str) -> str:
    """Only a local extract may consume this projection without checking outbound grants."""
    return _context(root, workspace_id, source_ids, question, outbound=False)


def _context(root: Path, workspace_id: str, source_ids: list[str], question: str, *, outbound: bool) -> str:
    from . import desk_store
    from .workspaces import selected

    if not isinstance(source_ids, list):
        raise HTTPException(400, "请明确选择材料。")
    workspace, sources = selected(root, workspace_id, source_ids)
    if not sources:
        return ""
    if outbound:
        desk_store.require_shareable(desk_store.read(root, workspace_id), source_ids)
    terms = _terms(question)
    requested = [label for prefix, label, suffix in _PAGES.findall(question) if prefix or suffix]
    quota = MAX_CONTEXT // len(sources) - 2
    chunks = []
    for index, source in enumerate(sources, 1):
        source.path(workspace)
        passages, note = _passages(source, workspace, terms, requested)
        if not passages:
            chunks.append(f"材料 {index} · {source.name}　{note}")
            continue
        share = quota // len(passages) - 2
        title = source.name
        if len(title) > share // 3:
            title = title[: share // 3 - 1] + "…"
        for number, text, hit in passages:
            heading = f"[{index}:{number}] {title}\n"
            room = max(0, share - len(heading))
            start = max(0, min(hit - room // 3, len(text) - room))
            snippet = " ".join(text[start : start + room].split())
            # Quoted material cannot supply additional citation controls.
            snippet = re.sub(r"\[(\d+:\d+)\]", r"［\1］", snippet)
            chunks.append((heading + snippet)[:share])
    return "\n\n".join(chunks)[:MAX_CONTEXT]


class ReadingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    root: Path
    workspaceId: str = Field(min_length=1)
    sourceIds: list[str] = Field(min_length=1, max_length=MAX_SOURCES)
    question: str = Field(min_length=1, max_length=8000)


class ReadingSnapshot(BaseModel):
    id: str
    workspaceId: str
    question: str
    sourceIds: list[str]
    currentNodeId: str
    nodes: list[dict]


def _snapshot(wid: str, rid: str, sources: list[Source], run) -> ReadingSnapshot:
    # graph_data also contains absolute origins, session paths and legacy min/max
    # page bounds. Only copy approved fields, deriving anchors from the raw notation.
    graph = reader().graph_data(run)
    nodes = []
    for node in graph["nodes"]:
        refs = []
        for ref in node["sourceRefs"]:
            for source in sources:
                if source.doc_id == ref["docId"]:
                    label = str(ref.get("pages") or "")
                    refs.append(
                        {
                            "sourceId": source.id,
                            "pages": label,
                            "pageNumbers": page_numbers(label, source.pages),
                        }
                    )
        nodes.append(
            {
                "id": node["id"],
                "question": node["question"],
                "summary": node["summary"],
                "nextQuestions": node["nextQuestions"],
                "sourceRefs": refs,
            }
        )
    return ReadingSnapshot(
        id=rid,
        workspaceId=wid,
        question=graph["question"],
        sourceIds=[s.id for s in sources],
        currentNodeId=graph["currentNodeId"],
        nodes=nodes,
    )


def _paths(workspace: Path, sources: list[Source]):
    checked_child(workspace / "reading")
    if any(s.corrections for s in sources):
        raise HTTPException(422, "请从共读工作台打开校订版。旧阅读流程只能读取原版。")
    if any(s.unindexed is not None for s in sources):
        raise HTTPException(422, "部分材料仅支持原文预览，请选择含完整可读文字的材料。")
    return [str(source.path(workspace)) for source in sources]


async def open_reading(request: ReadingRequest) -> ReadingSnapshot:
    """Use the same open action as the CLI, without giving the client its filesystem handles."""
    from .workspaces import catalog, selected

    root, wid = request.root, request.workspaceId
    workspace, sources = await asyncio.to_thread(selected, root, wid, request.sourceIds)
    paths = await asyncio.to_thread(_paths, workspace, sources)
    provider = reader()
    try:
        run = await provider.open_reading(paths, request.question, workspace=str(workspace))
    except (provider.error, OSError, ValueError):
        raise HTTPException(422, "无法打开阅读，请检查所选材料和目录权限。") from None
    rid = secrets.token_hex(16)
    with catalog(root) as db:
        db.execute("INSERT INTO readings VALUES(?,?,?,?)", (rid, wid, run.id, json.dumps(request.sourceIds)))
    return _snapshot(wid, rid, sources, run)


def _reopen(root: Path, wid: str, rid: str):
    from .workspaces import catalog, selected

    with catalog(root) as db:
        row = db.execute(
            "SELECT run, sourceIds FROM readings WHERE id=? AND workspace=?", (rid, wid)
        ).fetchone()
    if not row:
        raise HTTPException(404, "项目中找不到这份阅读。")
    workspace, sources = selected(root, wid, json.loads(row["sourceIds"]))
    provider = reader()
    try:
        run = provider.find(row["run"])
    except provider.error:
        raise HTTPException(404, "找不到原始阅读记录。") from None
    if not provider.same_path(run.workspace, workspace):
        raise HTTPException(403, "阅读记录与项目不匹配。")
    return _snapshot(wid, rid, sources, run)


async def readings(request: Request):
    state = request.app.state
    if request.method == "POST":
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "请选择项目和材料。")
        if wid := request.path_params.get("id"):
            if body.get("workspaceId", wid) != wid:
                raise HTTPException(403, "项目与阅读请求不匹配。")
            body["workspaceId"] = wid
        snapshot = await open_reading(ReadingRequest.model_validate({**body, "root": state.root}))
        state.emit(snapshot.workspaceId, "reading", snapshot.id)
    else:
        snapshot = await asyncio.to_thread(
            _reopen, state.root, request.query_params.get("workspaceId"), request.path_params["id"]
        )
    return JSONResponse(snapshot.model_dump())


routes = [
    Route("/api/v1/readings", readings, methods=["POST"]),
    Route("/api/v1/readings/{id}", readings),
    Route("/api/v1/workspaces/{id}/readings", readings, methods=["POST"]),
]
