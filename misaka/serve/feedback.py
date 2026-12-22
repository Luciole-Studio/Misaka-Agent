"""GitHub feedback, scoped to the desktop distribution repository.

Only user-written, previewed text may leave the device. Received comments are
plain text stored outside the conversation and never become tool instructions.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import sys
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from misaka.config import VERSION

from . import github_access as github
from . import workspaces

REPOSITORY = "AlexenderSokolov/Misaka-Desktop-Pilot"
BASE = "/repos/" + REPOSITORY + "/issues"
PUBLIC = "https://github.com/" + REPOSITORY + "/issues/"
CATEGORIES = {
    "reading": "阅读",
    "models": "模型",
    "writing": "稿件",
    "research": "研究",
    "install": "安装",
    "other": "工作台",
}
REDACT = re.compile(
    r"(?i)\b(?:Bearer\s+\S+|(?:gh[pousr]_|github_pat_|sk-)[a-z0-9_-]{8,}|[a-z0-9_.+-]+@[a-z0-9.-]+\.[a-z]{2,})|(?:[a-z]:[\\/]|\\\\|/(?:Users|home|tmp|mnt|var|opt)/)[^\r\n]*|(?:密钥|password|api[_-]?key|authorization|token)\s*[:=]\s*\S+"
)


class Request(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    action: Literal["draft", "publish", "refresh", "seen", "receipt"]
    category: str = "other"
    kind: Literal["bug", "idea"] = "bug"
    account: str = Field(default="", max_length=80)
    title: str = Field(default="", max_length=160)
    steps: str = Field(default="", max_length=2000)
    actual: str = Field(default="", max_length=2000)
    expected: str = Field(default="", max_length=2000)
    desktop: str = Field(default="", pattern=r"^(?:\d{1,4}\.\d{1,4}\.\d{1,4})?$")
    requestId: str = Field(default="", max_length=80)
    confirmation: str = Field(default="", max_length=128)
    number: int = Field(default=0, ge=0)


def draft(data):
    category = CATEGORIES.get(data.category, "工作台")
    title = REDACT.sub("[已隐藏]", data.title.strip())
    if not title:
        raise HTTPException(400, "请填写问题或建议。")
    parts = [
        f"### {label}\n{REDACT.sub('[已隐藏]', value.strip())}"
        for label, value in [
            ("复现步骤", data.steps),
            ("实际表现", data.actual),
            ("预期效果", data.expected),
        ]
        if value.strip()
    ]
    parts.append(
        f"Misaka Desktop {data.desktop or '未知'} · Agent {VERSION} · {sys.platform}"
    )
    heading = "建议" if data.kind == "idea" else "问题"
    return {"title": f"[{heading} · {category}] {title}", "body": "\n\n".join(parts)}


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS desktop_feedback(
        wid TEXT, request TEXT, digest TEXT, number INTEGER, title TEXT, state TEXT, comments TEXT, unread INTEGER,
        updated REAL, PRIMARY KEY(wid, request))""")


def _list(root, wid):
    with workspaces.catalog(root) as db:
        schema(db)
        return [
            {
                "title": title,
                "number": n,
                "url": PUBLIC + str(n) if n else PUBLIC,
                "state": status,
                "unread": bool(unread),
                "comments": json.loads(comments),
                "updated": updated,
            }
            for n, title, status, comments, unread, updated in db.execute(
                "SELECT number,title,state,comments,unread,updated FROM desktop_feedback WHERE wid=? ORDER BY updated DESC LIMIT 40",
                (wid,),
            )
        ]


async def _refresh(root, wid, number):
    index = _list(root, wid)
    updated = 0
    for item in sorted(index, key=lambda entry: entry["updated"]):
        if updated >= 4 and not number:
            break
        n = item["number"]
        if (
            not n
            or (number and n != number)
            or (not number and time.time() - item["updated"] < 1800)
        ):
            continue
        github.permitted(wid)
        issue = await github.exchange("GET", BASE + "/" + str(n))
        total = int(issue.get("comments", 0))
        records = []
        if total:
            page = (total - 1) // 20 + 1
            for p in range(max(1, page - 1), page + 1):
                github.permitted(wid)
                batch = await github.exchange(
                    "GET", BASE + f"/{n}/comments", params={"per_page": 20, "page": p}
                )
                records.extend(
                    {
                        "id": c["id"],
                        "author": c["user"]["login"],
                        "text": c["body"][:6000],
                    }
                    for c in batch
                )
        records = records[-20:]
        updated += 1
        changed = issue["state"] != item["state"] or records != item["comments"]
        with workspaces.catalog(root) as db:
            db.execute(
                """UPDATE desktop_feedback SET state=?,comments=?,updated=?,unread=MAX(unread,?)
                          WHERE wid=? AND number=?""",
                (
                    issue["state"],
                    json.dumps(records),
                    time.time(),
                    int(changed),
                    wid,
                    n,
                ),
            )


async def dispatch(request):
    app, wid = request.app, request.path_params["id"]
    root = app.state.root
    workspaces.workspace_path(root, wid)
    if request.method == "GET":
        return JSONResponse({"repo": REPOSITORY, "items": _list(root, wid)})
    data = Request.model_validate(await request.json())
    if data.action == "seen":
        with workspaces.catalog(root) as db:
            schema(db)
            db.execute(
                "UPDATE desktop_feedback SET unread=0 WHERE wid=? AND number=?",
                (wid, data.number),
            )
        return JSONResponse({"items": _list(root, wid)})
    if data.action == "refresh":
        if not hasattr(app.state, "feedback_busy"):
            app.state.feedback_busy = set()
        if wid not in app.state.feedback_busy:
            app.state.feedback_busy.add(wid)
            try:
                await _refresh(root, wid, data.number)
            finally:
                app.state.feedback_busy.discard(wid)
        return JSONResponse({"items": _list(root, wid)})
    payload = draft(data)
    if not re.fullmatch(r"[a-zA-Z0-9_-]{10,80}", data.requestId):
        raise HTTPException(400, "请核对反馈操作编号。")
    digest = hashlib.sha256(
        json.dumps([wid, REPOSITORY, data.account, payload], sort_keys=True).encode()
    ).hexdigest()
    if not hasattr(app.state, "issue_previews"):
        app.state.issue_previews = {}
    cache = app.state.issue_previews
    key = (wid, request.state.client_id)
    if data.action == "draft":
        matches = []
        error = ""
        # Search a fixed public category, never transmit a draft to find duplicates.
        try:
            github.permitted(wid)
            category = CATEGORIES.get(data.category, "工作台")
            result = await github.exchange(
                "GET",
                "/search/issues",
                params={
                    "q": f"repo:{REPOSITORY} is:issue {category} in:title",
                    "per_page": 5,
                },
            )
            matches = [
                {"title": r["title"], "url": PUBLIC + str(int(r["number"]))}
                for r in result["items"]
            ]
        except HTTPException:
            error = "未完成联网查重，草稿仍可查看。"
        token = secrets.token_hex(24)
        cache[key] = (data.requestId, digest, token, time.monotonic() + 600)
        return JSONResponse(
            {
                "public": payload,
                "repo": REPOSITORY,
                "confirmation": token,
                "matches": matches,
                "warning": error,
            }
        )

    def existing(db):
        schema(db)
        old = db.execute(
            "SELECT digest,number,state FROM desktop_feedback WHERE wid=? AND request=?",
            (wid, data.requestId),
        ).fetchone()
        if not old:
            return None
        if old[0] != digest:
            raise HTTPException(409, "反馈内容已变化，请重新预览。")
        return JSONResponse({"number": old[1], "state": old[2]})

    with workspaces.catalog(root) as db:
        if previous := existing(db):
            return previous
        if data.action == "receipt":
            return JSONResponse({"state": "unrecorded"})
    proof = cache.get(key)
    if (
        not proof
        or proof[:3] != (data.requestId, digest, data.confirmation)
        or time.monotonic() > proof[3]
    ):
        raise HTTPException(409, "请核对即将公开的完整内容。")
    token = await asyncio.to_thread(github.github_token, app, wid, data.account)
    with workspaces.catalog(root) as db:
        db.execute("BEGIN IMMEDIATE")
        if previous := existing(db):
            return previous
        if cache.get(key) != proof or time.monotonic() > proof[3]:
            raise HTTPException(409, "请重新确认要公开发布的内容。")
        github.permitted(wid)
        db.execute(
            "INSERT INTO desktop_feedback VALUES(?,?,?,NULL,?,'unknown','[]',0,?)",
            (wid, data.requestId, digest, payload["title"], time.time()),
        )
        cache.pop(key, None)
    try:
        result = await github.exchange("POST", BASE, token=token, payload=payload)
        number = result["number"]
        if type(number) is not int or number <= 0:
            raise ValueError
    except github.Refused as exc:
        with workspaces.catalog(root) as db:
            db.execute(
                "UPDATE desktop_feedback SET state='rejected' WHERE wid=? AND request=?",
                (wid, data.requestId),
            )
        return JSONResponse({"state": "rejected", "code": exc.remote_status})
    except (HTTPException, KeyError, ValueError, TypeError):
        raise HTTPException(
            409, "发布结果待核对，请先检查 GitHub，应用不会自动重发。"
        ) from None
    with workspaces.catalog(root) as db:
        db.execute(
            "UPDATE desktop_feedback SET number=?,state='open' WHERE wid=? AND request=?",
            (number, wid, data.requestId),
        )
    return JSONResponse({"state": "open", "number": number})


routes = [Route("/api/v1/workspaces/{id}/feedback", dispatch, methods=["GET", "POST"])]
