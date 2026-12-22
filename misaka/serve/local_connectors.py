"""Explicit local Obsidian vault and folder adapters for MCP accounts.

Paths come from the desktop picker, are pinned to a real directory, and every
child is checked for redirects. Search never walks outside the selected root and
never sends keywords to a network service.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from starlette.exceptions import HTTPException

from misaka.serve import sources

MAX_ENTRIES = 4000
MAX_TEXT_BYTES = 512 * 1024
MAX_RESULT_CHARS = 24000
_TEXT = {".md", ".markdown", ".txt"}
_IMPORTABLE = {".pdf", *_TEXT}
_SKIP_DIRS = {".git", ".pageindex", "downloads", "node_modules"}


def _schema(properties, required):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _tool(access, schema, identity):
    return {
        "schema": schema,
        "digest": hashlib.sha256((identity + "\0" + repr(schema)).encode()).hexdigest(),
        "access": access,
    }


def validate_root(raw):
    try:
        path = Path(raw).expanduser()
    except (TypeError, ValueError):
        raise HTTPException(400, "请选择本地目录。") from None
    if not raw or not path.is_absolute() or not path.is_dir():
        raise HTTPException(403, "本地目录不存在或不是绝对路径。")
    try:
        if path.resolve(strict=True) != path:
            raise HTTPException(403, "本地目录不能是重定向。")
        sources.checked_child(path)
    except (OSError, RuntimeError):
        raise HTTPException(403, "本地目录不可读或已变化。") from None
    return path


def reference(provider, root):
    return "local://" + provider + "/" + hashlib.sha256(str(root).encode()).hexdigest()[:24]


def catalog(provider, root, account):
    root = validate_root(root)
    identity = f"{provider}\0{root}\0{account}"
    search = "search_notes" if provider == "obsidian" else "search_files"
    read = "read_note" if provider == "obsidian" else "read_file"
    query_schema = _schema(
        {"query": {"type": "string", "minLength": 1, "maxLength": 250},
         "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}},
        ("query",),
    )
    path_schema = _schema(
        {"path": {"type": "string", "minLength": 1, "maxLength": 500}},
        ("path",),
    )
    create_schema = _schema(
        {"path": {"type": "string", "minLength": 1, "maxLength": 500},
         "content": {"type": "string", "maxLength": 24000}},
        ("path", "content"),
    )
    tools = {
        search: _tool("read", query_schema, identity + search),
        read: _tool("read", path_schema, identity + read),
        "import_file": _tool("create", path_schema, identity + "import_file"),
    }
    if provider == "obsidian":
        tools["create_note"] = _tool("create", create_schema, identity + "create_note")
    return root, tools


def _relative(root, raw):
    if not isinstance(raw, str) or not raw or "\x00" in raw or "\\" in raw:
        raise HTTPException(400, "请选择库内文件。")
    relative = Path(raw)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise HTTPException(403, "文件路径超出所选目录。")
    path = root / relative
    try:
        sources.checked_child(path)
        if not path.resolve().is_relative_to(root.resolve()):
            raise HTTPException(403, "文件路径超出所选目录。")
    except (OSError, RuntimeError):
        raise HTTPException(403, "文件路径不可用。") from None
    return path


def _files(root, provider):
    extensions = _TEXT if provider == "obsidian" else _IMPORTABLE
    count = 0
    for base, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(
            name for name in dirs
            if name not in _SKIP_DIRS and not name.startswith(".")
            and not (Path(base) / name).is_symlink()
            and not (Path(base) / name).is_junction()
        )
        for name in sorted(names):
            count += 1
            if count > MAX_ENTRIES:
                raise HTTPException(413, "目录过大，请缩小本地账户范围。")
            path = Path(base) / name
            if path.suffix.lower() not in extensions or path.is_symlink() or path.is_junction():
                continue
            try:
                sources.checked_child(path)
                if path.is_file():
                    yield path
            except (OSError, RuntimeError, HTTPException):
                continue


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def search(provider, root, args):
    query = args.get("query", "").casefold().strip()
    limit = args.get("limit", 20)
    if not query or type(limit) is not int or not 1 <= limit <= 50:
        raise HTTPException(400, "请填写检索词并限制结果数量。")
    found = []
    for path in _files(root, provider):
        try:
            if path.stat().st_size > MAX_TEXT_BYTES:
                continue
            data = path.read_bytes()
            text = data.decode("utf-8", errors="replace") if path.suffix.lower() in _TEXT else ""
        except OSError:
            continue
        haystack = (path.name + "\n" + text).casefold()
        if query not in haystack:
            continue
        offset = haystack.find(query)
        snippet = text[max(0, offset - 60):offset + 180].replace("\n", " ")
        found.append(
            {
                "path": path.relative_to(root).as_posix(),
                "name": path.name,
                "snippet": snippet,
                "digest": _digest(data),
            }
        )
        if len(found) >= limit:
            break
    return {"entries": found, "calls": 0, "network": False}


def read(provider, root, args):
    path = _relative(root, args.get("path"))
    if path.suffix.lower() not in _TEXT or not path.is_file():
        raise HTTPException(415, "此适配器只读取 Markdown 或纯文本。")
    if path.stat().st_size > MAX_TEXT_BYTES:
        raise HTTPException(413, "文件过大，请先缩小所选内容。")
    try:
        data = path.read_bytes()
        text = data.decode("utf-8", errors="replace")
    except OSError:
        raise HTTPException(409, "无法读取所选文件。") from None
    return {
        "path": path.relative_to(root).as_posix(),
        "text": text[:MAX_RESULT_CHARS],
        "truncated": len(text) > MAX_RESULT_CHARS,
        "digest": _digest(data),
        "calls": 0,
        "network": False,
    }


def create_note(root, args):
    path = _relative(root, args.get("path"))
    if path.suffix.lower() not in {".md", ".markdown"}:
        raise HTTPException(400, "Obsidian 笔记必须是 Markdown 文件。")
    content = args.get("content")
    if not isinstance(content, str) or len(content.encode()) > MAX_TEXT_BYTES:
        raise HTTPException(400, "笔记内容无效或过大。")
    if not path.parent.is_dir():
        raise HTTPException(409, "目标目录不存在。")
    data = content.encode("utf-8")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise HTTPException(409, "目标文件已存在，请重新选择路径。") from None
    except OSError:
        raise HTTPException(409, "无法创建笔记，请检查目录权限。") from None
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except OSError:
        raise HTTPException(502, "笔记结果未知，请回查目标文件；不会自动重发。") from None
    return {"path": path.relative_to(root).as_posix(), "digest": _digest(data), "calls": 0}


def import_bytes(root, args):
    path = _relative(root, args.get("path"))
    if path.suffix.lower() not in _IMPORTABLE or not path.is_file():
        raise HTTPException(415, "只导入 PDF、Markdown 或纯文本。")
    try:
        with path.open("rb") as handle:
            data = handle.read(sources.MAX_BYTES + 1)
    except OSError:
        raise HTTPException(409, "无法读取所选文件。") from None
    if len(data) > sources.MAX_BYTES:
        raise HTTPException(413, "文件超过 32 MiB。")
    return {"name": path.name, "data": data, "digest": _digest(data), "path": path.relative_to(root).as_posix()}


def reconcile_create(root, operation):
    path = _relative(root, operation["args"]["path"])
    expected = operation["args"]["content"].encode("utf-8")
    try:
        actual = path.read_bytes() if path.is_file() else None
    except OSError:
        actual = None
    if actual != expected:
        raise HTTPException(409, "没有核对到内容一致的笔记，保留未知状态，不会自动重发。")
    return {"path": operation["args"]["path"], "digest": _digest(expected), "calls": 0}
