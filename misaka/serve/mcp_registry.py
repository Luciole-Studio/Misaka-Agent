"""Official MCP Registry (6h cached) + built-in curated MCP templates."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from misaka.config import home
from misaka.utils import atomic

from . import desk_bindings, market_github

REGISTRY_URL = "https://registry.modelcontextprotocol.io/v0/servers"
CACHE_TTL_SECONDS = 6 * 3600
MAX_REGISTRY_BYTES = 2 * 1024 * 1024

_cache_lock = threading.Lock()
_memory_cache: dict[str, dict[str, Any]] = {}

BUILTIN_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "id": "zotero",
        "name": "Zotero 本机文献库",
        "description": "查询本机 Zotero 题录、附件与批注，支持新建文献与笔记。",
        "category": "文献与知识库",
        "transport": "local",
        "offlineCompatible": True,
        "offlineNote": "",
        "url": "local://zotero",
        "command": "",
        "args": [],
        "envFields": [],
    },
    {
        "id": "obsidian",
        "name": "Obsidian 笔记库",
        "description": "只读搜索与查阅本机 Obsidian Vault 笔记，按需确认新建笔记。",
        "category": "文献与知识库",
        "transport": "local",
        "offlineCompatible": True,
        "offlineNote": "",
        "url": "",
        "command": "",
        "args": [],
        "envFields": [],
    },
    {
        "id": "github",
        "name": "GitHub MCP",
        "description": "只读搜索仓库代码、Issue 与讨论区，配合 GitHub 账户授权使用。",
        "category": "代码与协作",
        "transport": "streamable-http",
        "offlineCompatible": False,
        "offlineNote": "需联网并登录 GitHub 账户。",
        "url": "https://api.githubcopilot.com/mcp/",
        "command": "",
        "args": [],
        "envFields": [],
    },
    {
        "id": "notion",
        "name": "Notion MCP",
        "description": "搜索、读取 Notion 页面与评论，按需确认新建子页面。",
        "category": "代码与协作",
        "transport": "streamable-http",
        "offlineCompatible": False,
        "offlineNote": "需联网并完成 Notion OAuth 授权。",
        "url": "https://mcp.notion.com/mcp",
        "command": "",
        "args": [],
        "envFields": [],
    },
    {
        "id": "filesystem",
        "name": "Filesystem (stdio)",
        "description": "通过本地 stdio MCP 只读浏览指定目录下的研究资料。",
        "category": "本地工具",
        "transport": "stdio",
        "offlineCompatible": True,
        "offlineNote": "npx 首次运行需联网下载包；离线请改用已缓存的本地 node 脚本路径。",
        "url": "",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-filesystem", "."],
        "envFields": [],
    },
    {
        "id": "fetch",
        "name": "Fetch 网页读取 (stdio)",
        "description": "通过本地 uvx stdio MCP 抓取公开网页并转为干净 Markdown。",
        "category": "学术检索",
        "transport": "stdio",
        "offlineCompatible": False,
        "offlineNote": "uvx 首次运行及抓取网页均需联网。",
        "url": "",
        "command": "uvx",
        "args": ["mcp-server-fetch"],
        "envFields": [],
    },
    {
        "id": "arxiv",
        "name": "arXiv 学术检索 (stdio)",
        "description": "检索 arXiv 论文摘要、章节与元数据，适合文献调研工作流。",
        "category": "学术检索",
        "transport": "stdio",
        "offlineCompatible": False,
        "offlineNote": "uvx 首次运行及查询 arXiv 均需联网。",
        "url": "",
        "command": "uvx",
        "args": ["arxiv-mcp-server"],
        "envFields": [{"key": "ARXIV_STORAGE_PATH", "label": "本地缓存目录（可选）", "secret": False}],
    },
)


def _cache_file() -> Path:
    return home.home() / "cache" / "mcp-registry-cache.json"


def clear_cache() -> None:
    with _cache_lock:
        _memory_cache.clear()
    try:
        path = _cache_file()
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def _https_url(value: Any) -> str:
    if not isinstance(value, str) or not value.isprintable() or not value.startswith("https://"):
        return ""
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        return ""
    return value if url.host and not url.userinfo else ""


def _normalize_server(raw: dict[str, Any]) -> dict[str, Any] | None:
    server = raw.get("server") if isinstance(raw.get("server"), dict) else raw
    if not isinstance(server, dict):
        return None
    name = str(server.get("name") or "").strip()
    if not name:
        return None
    description = str(server.get("description") or "").strip()[:280]
    version = str(server.get("version") or "").strip()
    remotes = server.get("remotes") if isinstance(server.get("remotes"), list) else []
    packages = server.get("packages") if isinstance(server.get("packages"), list) else []

    transport = "stdio"
    url = ""
    command = ""
    args: list[str] = []
    for remote in remotes:
        if isinstance(remote, dict) and (url := _https_url(remote.get("url"))):
            transport = "streamable-http"
            break
    for pkg in packages:
        if url:
            break
        if not isinstance(pkg, dict):
            continue
        reg_type = str(pkg.get("registryType") or pkg.get("registry_type") or "").lower()
        ident = pkg.get("identifier")
        pkg_transport = pkg.get("transport")
        if isinstance(pkg_transport, dict) and pkg_transport.get("type") in ("streamable-http", "sse"):
            if url := _https_url(pkg_transport.get("url")):
                transport = "streamable-http"
                break
            continue
        if not isinstance(ident, str) or not ident or ident.startswith("-") or not ident.isprintable() or ident != ident.strip():
            continue
        if reg_type == "npm":
            command = "npx"
            args = ["-y", ident]
        elif reg_type == "pypi":
            command = "uvx"
            args = [ident]
        elif reg_type == "oci":
            command = "docker"
            args = ["run", "-i", "--rm", ident]
        if command:
            break
    if not (url or command):
        return None

    return {
        "id": name,
        "name": name,
        "description": description,
        "version": version,
        "transport": transport,
        "url": url,
        "command": command,
        "args": args,
    }


def _read_disk_cache(allow_stale: bool = False) -> tuple[list[dict[str, Any]], float] | None:
    path = _cache_file()
    if path.is_symlink() or not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return None
        ts = float(payload.get("fetchedAt", 0))
        servers = payload.get("servers")
        if not isinstance(servers, list):
            return None
        if not allow_stale and (time.time() - ts) > CACHE_TTL_SECONDS:
            return None
        return servers, ts
    except (OSError, ValueError, TypeError):
        return None


def _write_disk_cache(servers: list[dict[str, Any]]) -> None:
    try:
        path = _cache_file()
        if path.is_symlink():
            return
        payload = json.dumps({"fetchedAt": time.time(), "servers": servers}, ensure_ascii=False).encode("utf-8")
        atomic.write_bytes(path, payload)
    except OSError:
        pass


def _fetch_remote_servers() -> tuple[list[dict[str, Any]], str]:
    now = time.time()
    cache_key = str(_cache_file())
    with _cache_lock:
        cached = _memory_cache.get(cache_key)
        if cached and (now - cached["fetchedAt"]) <= CACHE_TTL_SECONDS:
            return cached["servers"], ""
    disk = _read_disk_cache(allow_stale=False)
    if disk is not None:
        disk_servers, disk_ts = disk
        with _cache_lock:
            _memory_cache[cache_key] = {"fetchedAt": disk_ts, "servers": disk_servers}
        return disk_servers, ""
    try:
        raw_chunks: list[bytes] = []
        total_bytes = 0
        with (
            httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as client,
            client.stream("GET", REGISTRY_URL) as resp,
        ):
            if resp.status_code != 200:
                raise httpx.HTTPError(f"HTTP {resp.status_code}")
            for chunk in resp.iter_bytes():
                total_bytes += len(chunk)
                if total_bytes > MAX_REGISTRY_BYTES:
                    raise ValueError("MCP Registry response exceeds 2 MB cap")
                raw_chunks.append(chunk)
        data = json.loads(b"".join(raw_chunks).decode("utf-8"))
        raw_list = data.get("servers") if isinstance(data, dict) else []
        normalized = [
            entry
            for item in (raw_list or [])
            if isinstance(item, dict) and (entry := _normalize_server(item)) is not None
        ][:120]
        with _cache_lock:
            _memory_cache[cache_key] = {"fetchedAt": now, "servers": normalized}
        _write_disk_cache(normalized)
        return normalized, ""
    except (httpx.HTTPError, OSError, ValueError, TypeError, RuntimeError, RecursionError) as exc:
        stale_entry = _read_disk_cache(allow_stale=True)
        stale = stale_entry[0] if stale_entry is not None else []
        return stale, f"暂时无法访问 Official MCP Registry（{type(exc).__name__}），已回退本地模板与缓存。"


def list_registry(wid: str, *, q: str = "", transport: str = "") -> dict[str, Any]:
    local_only = (not market_github.online(wid)) or desk_bindings.offline()
    query = q.strip().lower()
    tr_filter = transport.strip().lower()

    def match(item: dict[str, Any]) -> bool:
        if tr_filter and str(item.get("transport", "")).lower() != tr_filter:
            return False
        if not query:
            return True
        hay = " ".join([
            str(item.get("id", "")),
            str(item.get("name", "")),
            str(item.get("description", "")),
            str(item.get("category", "")),
        ]).lower()
        return query in hay

    templates = [t for t in BUILTIN_TEMPLATES if match(t)]
    if local_only:
        return {
            "templates": templates,
            "servers": [],
            "onlineBlocked": True,
            "localOnly": True,
            "remoteError": "",
        }

    remote, remote_error = _fetch_remote_servers()
    servers = [s for s in remote if match(s)]
    return {
        "templates": templates,
        "servers": servers,
        "onlineBlocked": False,
        "localOnly": False,
        "remoteError": remote_error,
    }
