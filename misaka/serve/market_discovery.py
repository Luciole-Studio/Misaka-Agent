"""Search a local catalog first, refresh public seeds only when the market opens."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import market_github as gh
from . import market_reviews, workspaces

DAY = 24 * 60 * 60
ALIASES = [
    (
        "质性",
        "访谈",
        "编码",
        "扎根理论",
        "qualitative",
        "interview",
        "codebook",
        "coding",
        "ethnography",
    ),
    ("史料", "历史", "档案", "人文", "history", "archives", "humanities"),
    ("综述", "文献", "引文", "literature", "bibliography", "citation", "review"),
    ("主题分析", "thematic", "访谈"),
    ("量化", "定量", "统计", "statistics", "economics", "quantitative"),
]


class Query(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    query: str = Field(default="", max_length=220)
    online: bool = False
    refresh: bool = False


class Filters(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    enabled: bool = True
    hidden: list[str] = Field(default_factory=list, max_length=100)
    interests: list[str] = Field(default_factory=list, max_length=12)


def _schema(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS desk_discovery (workspace TEXT PRIMARY KEY, settings TEXT, expires REAL, refreshed REAL)"
    )
    db.execute("""CREATE TABLE IF NOT EXISTS desk_skill_index (workspace TEXT, id TEXT, entry TEXT, stamp REAL,
               PRIMARY KEY(workspace,id))""")


def _prefs(db, wid):
    _schema(db)
    row = db.execute(
        "SELECT settings,expires,refreshed FROM desk_discovery WHERE workspace=?",
        (wid,),
    ).fetchone()
    return (
        (Filters.model_validate_json(row[0]), row[1], row[2])
        if row
        else (Filters(), 0, 0)
    )


def _configure(root, wid, filters):
    if any(not 1 <= len(value) <= 180 for value in filters.hidden + filters.interests):
        raise HTTPException(400, "筛选条件无效。")
    with workspaces.catalog(root) as db:
        _schema(db)
        db.execute(
            """INSERT INTO desk_discovery VALUES(?,?,0,0)
            ON CONFLICT(workspace) DO UPDATE SET settings=excluded.settings""",
            (wid, filters.model_dump_json()),
        )


def _cache(root, wid, entries, *, finished=False, warning=""):
    with workspaces.catalog(root) as db:
        _schema(db)
        now = time.time()
        db.executemany(
            "INSERT OR REPLACE INTO desk_skill_index VALUES(?,?,?,?)",
            [
                (wid, item["id"], json.dumps(item, ensure_ascii=False), now)
                for item in entries
            ],
        )
        if finished:
            db.execute(
                "UPDATE desk_discovery SET expires=?,refreshed=CASE WHEN ? THEN ? ELSE refreshed END WHERE workspace=?",
                (now + (300 if warning else DAY), int(bool(entries)), now, wid),
            )


def _claim(root, wid, force):
    with workspaces.catalog(root) as db:
        db.execute("BEGIN IMMEDIATE")
        settings, expires, _ = _prefs(db, wid)
        if not settings.enabled or (not force and time.time() < expires):
            return False
        db.execute(
            """INSERT INTO desk_discovery VALUES(?,?,?,0)
            ON CONFLICT(workspace) DO UPDATE SET expires=excluded.expires""",
            (wid, settings.model_dump_json(), time.time() + 60),
        )
        return True


def _match(entries, term, interests):
    # The index is disposable. No queries or project text are stored for recommendations.
    term = term.lower().strip()
    keywords = {term}
    if term:
        for group in ALIASES:
            if term in group:
                keywords.update(group)

    def haystack(item):
        return " ".join(
            item.get(k, "") for k in ("repo", "folder", "title", "category", "result")
        ).lower()

    hits = set()
    if term and term.isascii():
        with closing(sqlite3.connect(":memory:")) as fts:
            try:
                fts.execute("CREATE VIRTUAL TABLE terms USING fts5(id UNINDEXED, body)")
                fts.executemany(
                    "INSERT INTO terms VALUES(?,?)",
                    [(v["id"], haystack(v)) for v in entries],
                )
                phrase = '"' + term.replace('"', '""') + '"*'
                hits = {
                    r[0]
                    for r in fts.execute(
                        "SELECT id FROM terms WHERE terms MATCH ?", (phrase,)
                    )
                }
            except sqlite3.OperationalError:
                pass

    def rank(item):
        hay = haystack(item)
        return (
            term in hay or item["id"] in hits,
            any(t.lower() in hay for t in interests),
            item.get("reviewed", False),
            item["category"] != "GitHub",
            item.get("pushed") or "",
            item.get("stars") or 0,
        )

    return sorted(
        [
            x
            for x in entries
            if x["id"] in hits or any(k in haystack(x) for k in keywords)
        ],
        key=rank,
        reverse=True,
    )


def local(root, wid, query="", *, browse=False):
    with workspaces.catalog(root) as db:
        filters, _, refreshed = _prefs(db, wid)
        entries = {
            e["id"]: e
            for e in (
                json.loads(r[0])
                for r in db.execute(
                    "SELECT entry FROM desk_skill_index WHERE workspace=? ORDER BY stamp DESC LIMIT 250",
                    (wid,),
                )
            )
        }
        for repo, folder, title, category, description in gh.SEEDS:
            value = gh.candidate(repo, folder)
            entries[value["id"]] = {
                **value,
                **entries.get(value["id"], {}),
                "title": title,
                "category": category,
                "result": description,
                "seed": True,
            }
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_skill_reviews'"
        ).fetchone():
            for row in db.execute(
                "SELECT data FROM desk_skill_reviews WHERE workspace=? ORDER BY rowid DESC LIMIT 100",
                (wid,),
            ):
                item = json.loads(row[0])
                if item["source"] != "github":
                    continue
                value = entries.setdefault(
                    item["id"], gh.candidate(item["repo"], item["folder"])
                )
                if "cached" not in value:
                    value.update(
                        cached=item["version"], license=item["license"], reviewed=True
                    )
                    if not value.get("seed"):
                        value.update(title=item["title"], result=item["result"])
    if browse:
        entries = {
            k: e
            for k, e in entries.items()
            if filters.enabled
            and e.get("seed")
            and not (
                {e["id"], e["repo"], e["repo"].split("/")[0]} & set(filters.hidden)
            )
        }
    return {
        "online": gh.online(wid),
        "settings": filters.model_dump(),
        "refreshed": datetime.fromtimestamp(refreshed, UTC).isoformat()
        if refreshed
        else None,
        "entries": _match(list(entries.values()), query, filters.interests),
        "retryAt": gh.retry_time(),
    }


def _discover(root, wid, cmd):
    warn = ""
    if gh.online(wid) and _claim(root, wid, cmd.refresh):
        entries = []
        for repo, folder, *_ in gh.SEEDS:
            with workspaces.catalog(root) as db:
                filters, _, _ = _prefs(db, wid)
            if not filters.enabled:
                break
            if {gh.skill_id(repo, folder), repo, repo.split("/")[0]} & set(
                filters.hidden
            ):
                continue
            try:
                info = gh.metadata(wid, repo)
                entries.append(gh.candidate(repo, folder, info))
            except HTTPException as err:
                warn = err.detail
                if err.status_code in (403, 429, 503):
                    break
        _cache(root, wid, entries, finished=True, warning=warn)
    return {**local(root, wid, browse=True), "warning": warn}


def _search(root, wid, cmd):
    term = cmd.query.strip()
    warning = ""
    online = []
    if term and cmd.online and gh.online(wid):
        if len(term) > 120 or re.search(r"[\r\n\x00]|https?://", term):
            raise HTTPException(400, "请输入简短的检索词，仓库链接请用「检查链接」。")
        try:
            online, warning = gh.search(wid, term)
            _cache(root, wid, online)
        except HTTPException as err:
            warning = err.detail
    data = local(root, wid, term)
    seen = {v["id"] for v in data["entries"]}
    data["entries"].extend(x for x in online if x["id"] not in seen)
    return {**data, "warning": warning, "remoteCount": len(online)}


def _dispatch(root, wid, action, body):
    workspaces.workspace_path(root, wid)
    if action == "preview":
        return market_reviews.preview(
            root, wid, market_reviews.Request.model_validate(body)
        )
    if action == "filters":
        _configure(root, wid, Filters.model_validate(body))
        return local(root, wid, browse=True)
    command = Query.model_validate(body)
    return (_discover if action == "discover" else _search)(root, wid, command)


async def discovery(request):
    return JSONResponse(
        await asyncio.to_thread(
            _dispatch,
            request.app.state.root,
            request.path_params["id"],
            request.url.path.rsplit("/", 1)[-1],
            await request.json(),
        )
    )


def routes(base):
    return [
        Route(base + "/" + action, discovery, methods=["POST"])
        for action in ("discover", "search", "preview", "filters")
    ]
