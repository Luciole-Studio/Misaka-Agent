"""Narrow desktop connectors. Never inherit CLI servers or execute repository commands."""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import re
from decimal import Decimal
from urllib.parse import quote, urlsplit

import httpx
from starlette.exceptions import HTTPException

from misaka.serve import market_sources as zot

GITHUB = "https://api.githubcopilot.com/mcp/"
NOTION = "https://mcp.notion.com/mcp"
GITHUB_READ = frozenset(
    {
        "search_repositories",
        "search_code",
        "search_issues",
        "list_issues",
        "issue_read",
        "get_file_contents",
        "list_discussions",
        "get_discussion",
        "get_discussion_comments",
        "list_discussion_categories",
    }
)
NOTION_READ = frozenset(
    {
        "notion-search",
        "notion-fetch",
        "notion-get-comments",
        "notion-get-users",
        "notion-get-teams",
    }
)


def access_kind(url, key, hints):
    """Use explicit provider contracts. Generic declarations may only narrow access."""
    if hints.get("destructiveHint") is True:
        return None
    if url == GITHUB:
        return "read" if key in GITHUB_READ else None
    if url == NOTION:
        if key in NOTION_READ:
            return "read"
        return "create" if key == "notion-create-pages" else None
    if hints.get("readOnlyHint") is True:
        return "read"
    if (
        re.fullmatch(
            r"(?i)(?:[a-z0-9]+[._-])*(?:add|create|new)[._-](?:note|item|entry)", key
        )
        and hints.get("destructiveHint") is False
    ):
        return "create"
    return None


def validate_remote(target, key, args):
    definition = target["tools"][key]
    schema = definition["schema"]
    if any(name not in args for name in schema.get("required", ())):
        raise HTTPException(400, "请填写所选工具的必填参数。")
    if target.get("url") == NOTION and key == "notion-create-pages":
        pages = args.get("pages")
        parent = args.get("parent")
        if (
            set(args) != {"parent", "pages"}
            or not isinstance(parent, dict)
            or set(parent) - {"page_id", "type"}
            or not parent.get("page_id")
            or parent.get("type", "page_id") != "page_id"
            or not isinstance(pages, list)
            or len(pages) != 1
            or not isinstance(pages[0], dict)
            or set(pages[0]) - {"properties", "content"}
            or not isinstance(pages[0].get("properties"), dict)
            or set(pages[0]["properties"]) != {"title"}
            or not isinstance(pages[0]["properties"]["title"], str)
            or not pages[0]["properties"]["title"].strip()
            or not isinstance(pages[0].get("content", ""), str)
        ):
            raise HTTPException(
                400, "每次只能在明确指定的父页面下新建一个有标题的 Notion 页面。"
            )


ZBASE = "http://127.0.0.1:23119/api/"
KINDS = {
    "literature.search": "OpenAlex · 检索公开文献",
    "citation.lookup": "Crossref · DOI 题录",
    "documents.read": "本机材料 · 读取获准选段",
    "table.calculate": "本机计算 · 合计、平均、比例",
    "files.export": "本机项目 · 另存文本或编码表",
    "zotero.read": "Zotero · 查询个人库题录",
    "zotero.create": "Zotero · 新建文献",
    "zotero.note": "Zotero · 新建笔记",
}
FORMATS = {
    "literature.search": {"query": "检索词"},
    "citation.lookup": {"doi": "10.…/…"},
    "documents.read": {"number": 1, "page": 1, "start": 0},
    "table.calculate": {"formula": "mean", "values": [1, 2]},
    "files.export": {"title": "标题", "text": "内容"},
    "zotero.read": {"query": "关键词"},
    "zotero.create": {
        "type": "book",
        "title": "书名",
        "author": "",
        "date": "",
        "doi": "",
        "collection": "",
    },
    "zotero.note": {"text": "笔记正文", "parent": "", "collection": ""},
}


def digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    ).hexdigest()


def validate_url(url):
    parsed = urlsplit(url)
    if any(c.isspace() or ord(c) < 32 or c in ("\\",) for c in url):
        raise HTTPException(400, "请核对 MCP 地址。")
    if (
        not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or not (
            parsed.scheme == "https"
            or (
                parsed.scheme == "http"
                and parsed.hostname in ("127.0.0.1", "::1", "localhost")
            )
        )
    ):
        raise HTTPException(400, "使用 HTTPS 或本机回环地址，登录凭据请单独填写。")
    return url


async def mcp(url, auth, *, name=None, args=None, expected=None, before=None):
    from misaka.config import VERSION
    from misaka.mcp.client import McpClient
    from misaka.mcp.transports.streamable_http import StreamableHttpTransport

    client = McpClient({"name": "Misaka", "version": VERSION})
    headers = {"Authorization": "Bearer " + auth} if auth else {}
    if url == GITHUB:
        headers.update(
            {"X-MCP-Readonly": "true", "X-MCP-Toolsets": "repos,issues,discussions"}
        )
    transport = StreamableHttpTransport(
        {
            "url": validate_url(url),
            "headers": headers,
            "openGetStream": False,
            "maxMessageBytes": 1_000_000,
        }
    )
    try:
        async with asyncio.timeout(25):
            await client.connect(transport)
            tools = {}
            for entry in await client.listTools():
                key = entry.get("name", "")
                if (
                    not re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", key)
                    or key in tools
                    or len(json.dumps(entry.get("inputSchema"))) > 16000
                    or len(tools) >= 128
                ):
                    raise HTTPException(400, "工具名称、数量或参数说明无效。")
                hints = entry.get("annotations") or {}
                access = access_kind(url, key, hints)
                if access:
                    tools[key] = {
                        "schema": entry.get("inputSchema", {}),
                        "digest": digest(entry),
                        "access": access,
                    }
            if not name:
                if not tools:
                    raise HTTPException(
                        400, "该服务未声明兼容的只读或新建条目、笔记工具。"
                    )
                return tools
            item = tools.get(name)
            if not item or expected != item["digest"]:
                raise HTTPException(409, "工具声明已变更，请重新连接并核对权限。")
            if before:
                before()
            result = await client.callTool(name, args)
            if result.get("isError"):
                raise HTTPException(502, "工具返回错误，请核对目标服务。")
            content = result.get("structuredContent", result.get("content"))
            if isinstance(content, list) and all(
                isinstance(row, dict) and row.get("type") == "text" for row in content
            ):
                text = "\n".join(str(row.get("text", "")) for row in content)
            else:
                text = json.dumps(content, ensure_ascii=False)
            return {"result": text[:48000], "truncated": len(text) > 48000}
    finally:
        await client.close()


def _validate(args, allowed, required=()):
    if set(args) - set(allowed) or any(not args.get(k) for k in required):
        raise HTTPException(400, "请核对工具参数和必填项。")
    for key, value in args.items():
        if key == "values":
            if (
                not isinstance(value, list)
                or not 1 <= len(value) <= 512
                or any(
                    type(x) not in (int, float) or not -1e15 <= x <= 1e15 for x in value
                )
            ):
                raise HTTPException(400, "请提供有限数值。")
        elif key in ("number", "page", "start"):
            if type(value) is not int or not 0 <= value <= 100_000_000:
                raise HTTPException(400, "请核对材料编号与页码。")
        elif not isinstance(value, str) or len(value) > (
            24000 if key == "text" else 500
        ):
            raise HTTPException(400, "工具参数无效或过长。")


def checked(tool, args):
    if tool.startswith("mcp."):
        if not re.fullmatch(r"mcp\.[a-zA-Z0-9_.-]{1,100}", tool):
            raise HTTPException(400, "未知工具。")
        return args
    if tool not in FORMATS:
        raise HTTPException(400, "未知工具。")
    required = {
        "table.calculate": ("values", "formula"),
        "files.export": ("title", "text"),
        "documents.read": ("page", "number"),
        "citation.lookup": ("doi",),
        "zotero.create": ("title", "type"),
        "zotero.note": ("text",),
    }.get(tool, ("query",))
    _validate(args, FORMATS[tool], required)
    if any(isinstance(args[k], str) and not args[k].strip() for k in required):
        raise HTTPException(400, "请填写完整内容。")
    for k in ("parent", "collection"):
        if args.get(k):
            zot._key(args[k])
    if args.get("parent") and args.get("collection"):
        raise HTTPException(400, "关联笔记随父条目归类，不要另指定集合。")
    if "type" in args and args["type"] not in ("book", "journalArticle"):
        raise HTTPException(400, "请选择图书或期刊论文。")
    if args.get("doi") and not re.fullmatch(r"10\.[0-9]{4,9}/[^\s]+", args["doi"]):
        raise HTTPException(400, "请输入完整 DOI。")
    if args.get("type") == "book" and args.get("doi"):
        raise HTTPException(400, "图书请将 DOI 另记入笔记，或改选期刊论文。")
    return args


def calculate(args):
    values = [Decimal(str(x)) for x in args["values"]]
    op = args["formula"]
    if op == "mean":
        result = sum(values) / len(values)
    elif op == "sum":
        result = sum(values)
    elif op == "percent" and len(values) == 2 and values[1]:
        result = values[0] * 100 / values[1]
    else:
        raise HTTPException(400, "可选 sum、mean，或 percent（分子、非零分母）。")
    return {
        "value": str(result),
        "unit": "%" if op == "percent" else "",
        "formula": op,
        "inputs": len(values),
    }


async def library():
    client = zot.Client()
    rows = await client.get("collections", limit=100)
    return {
        "server": client.server or "",
        "collections": [
            {"key": r["key"], "name": data["name"]} for r, data in zot._rows(rows)
        ],
    }


async def search_library(connection, query):
    client = zot.Client(connection["server"])
    rows = await client.get("items/top", q=query, limit=10)
    return [zot._entry(r) for r, _ in zot._rows(rows)]


async def duplicates(connection, tool, args):
    if connection.get("provider") == "obsidian" and tool == "mcp.create_note":
        from misaka.serve import local_connectors

        root = local_connectors.validate_root(connection["path"])
        path = local_connectors._relative(root, args.get("path"))
        if path.exists():
            return [{"path": args["path"], "exists": True}]
        return []
    if tool == "zotero.create":
        return await search_library(connection, args.get("doi") or args["title"])
    if args.get("parent"):
        parent = await zot.Client(connection["server"]).get("items/" + args["parent"])
        return [{"parent": zot._entry(parent)}]
    return []


def create_item(args, key):
    item = {"key": key, "version": 0}
    if "text" in args:
        item.update(
            itemType="note",
            note="<p>" + html.escape(args["text"]).replace("\n", "<br>") + "</p>",
        )
        if args.get("parent"):
            item["parentItem"] = args["parent"]
    else:
        item.update(
            itemType=args["type"], title=args["title"], date=args.get("date", "")
        )
        if args.get("doi"):
            item["DOI"] = args["doi"]
        if args.get("author"):
            item["creators"] = [{"creatorType": "author", "name": args["author"]}]
    if args.get("collection"):
        item["collections"] = [args["collection"]]
    return item


async def write_zotero(connection, args, operation, before):
    server = connection["server"]
    if not server:
        raise HTTPException(
            409, "当前实例未声明写入能力。请使用支持本机写入的 Zotero 10 或更新版本。"
        )
    headers = {"Zotero-Server-ID": server, "Zotero-API-Version": "3"}
    async with httpx.AsyncClient(
        base_url=ZBASE, timeout=60, trust_env=False, follow_redirects=False
    ) as client:
        auth = await client.post(
            "local/authorize", json={"appName": "Misaka Desktop"}, headers=headers
        )
        if auth.status_code != 200 or auth.headers.get("Zotero-Server-ID") != server:
            raise HTTPException(
                409, "Zotero 未授权此次写入或实例已切换。请保留本机草稿。"
            )
        key = auth.json().get("key")
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9]{32}", key):
            raise HTTPException(409, "没有收到有效的本机写入授权。")
        before()
        result = await client.post(
            "users/0/items",
            headers={**headers, "Zotero-API-Key": key},
            json=[create_item(args, operation["key"])],
        )
        if (
            result.status_code != 200
            or result.headers.get("Zotero-Server-ID") != server
        ):
            raise RuntimeError("unknown")
        item = result.json().get("successful", {}).get("0", {})
        if item.get("key") != operation["key"]:
            raise RuntimeError("unknown")
        return {"key": item["key"], "version": item.get("version")}


async def reconcile(connection, operation):
    if connection.get("provider") == "obsidian" and operation["tool"] == "mcp.create_note":
        from misaka.serve import local_connectors

        return local_connectors.reconcile_create(
            local_connectors.validate_root(connection["path"]), operation
        )
    if connection.get("provider") in {"obsidian", "folder", "generic", "stdio"}:
        raise HTTPException(
            409, "该服务没有可证明内容一致的回查能力，保留未知状态，不会自动重发。"
        )
    item = await zot.Client(connection["server"]).get("items/" + operation["key"])
    expected = create_item(operation["args"], operation["key"])
    if item.get("key") != expected["key"] or any(
        item.get("data", {}).get(k) != v
        for k, v in expected.items()
        if k not in ("key", "version") and v
    ):
        raise HTTPException(
            409, "没有核对到内容一致的条目，保留未知状态，不会自动重发。"
        )
    return {"key": item["key"], "version": item.get("version")}


async def public_search(tool, args):
    async with httpx.AsyncClient(
        timeout=12, trust_env=False, follow_redirects=False
    ) as client:
        if tool == "citation.lookup":
            response = await client.get(
                "https://api.crossref.org/works/" + quote(args["doi"], safe="")
            )
            response.raise_for_status()
            item = response.json()["message"]
            return {
                "title": item.get("title", []),
                "doi": item.get("DOI"),
                "journal": item.get("container-title", []),
                "published": item.get("published"),
                "author": item.get("author", [])[:12],
            }
        response = await client.get(
            "https://api.openalex.org/works",
            params={
                "search": args["query"],
                "per_page": 8,
                "select": "id,title,doi,publication_year",
            },
        )
        response.raise_for_status()
        return {"works": response.json()["results"]}


async def invoke(connection, tool, args, operation, *, auth="", before):
    if connection.get("provider") in {"obsidian", "folder"}:
        from misaka.serve import local_connectors

        before()
        root = local_connectors.validate_root(connection["path"])
        name = tool[4:]
        if name in {"search_notes", "search_files"}:
            return local_connectors.search(connection["provider"], root, args)
        if name in {"read_note", "read_file"}:
            return local_connectors.read(connection["provider"], root, args)
        if name == "create_note" and connection["provider"] == "obsidian":
            return local_connectors.create_note(root, args)
        raise HTTPException(400, "该本地工具只适用于已选择的账户。")
    if tool.startswith("mcp."):
        return await mcp(
            connection["url"],
            auth,
            name=tool[4:],
            args=args,
            expected=connection["tools"][tool[4:]]["digest"],
            before=before,
        )
    if tool == "zotero.read":
        return {"entries": await search_library(connection, args["query"])}
    if tool.startswith("zotero."):
        return await write_zotero(connection, args, operation, before)
    if tool in ("citation.lookup", "literature.search"):
        return await public_search(tool, args)
    if tool == "table.calculate":
        return calculate(args)
    if tool == "files.export":
        return {"title": args["title"], "text": args["text"]}
    raise HTTPException(400, "该工具只适用于研究中的获准材料。")
