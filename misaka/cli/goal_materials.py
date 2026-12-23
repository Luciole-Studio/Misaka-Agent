"""Local, human-only material operations through the paired Agent service."""
from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path
from urllib.parse import quote

from misaka.cli.chat import _display_value
from misaka.cli.goal_prompt import _interval
from misaka.core.material_files import _FORMATS, MAX_BYTES, PAGE_BATCH, safe_filename


def _label(text):
    """A single line in the selector or page heading."""
    return " ".join(_display_value(str(text)).split())


def _read_local_file(raw: str) -> tuple[str, bytes]:
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1]
    path = Path(text)
    if (text.replace("/", "\\").startswith("\\\\") or ":" in text[len(path.drive):]
            or not text.isprintable() or (path.drive and not path.root)):
        raise ValueError("请选择本机普通文件，不支持网络路径、设备或附加数据流。")
    if path.suffix.lower() not in _FORMATS or not safe_filename(path.name):
        raise ValueError("请选择文件名有效的 PDF、Markdown 或纯文本材料。")
    try:
        # Refuse redirects even when a parent is a Windows junction. Check the
        # opened file again so a replaced path cannot silently select a new source.
        if path.resolve(strict=True) != Path(os.path.abspath(path)):
            raise ValueError("请直接选择原文件，不能通过链接或重定向导入。")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("只能导入普通文件。")
        if info.st_size > MAX_BYTES:
            raise ValueError(f"单份材料不能超过 {MAX_BYTES // (1024 * 1024)} MiB。")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
                raise ValueError("所选文件已变化，请重新选择。")
            data = stream.read(MAX_BYTES + 1)
    except (OSError, RuntimeError):
        raise ValueError("无法读取所选材料，请核对文件是否存在并可读。") from None
    if not data:
        raise ValueError("不能导入空文件。")
    if len(data) > MAX_BYTES or len(data) != info.st_size:
        raise ValueError("读取期间文件大小已改变，请重新选择。")
    return path.name, data


def _description(doc):
    note = " · 需 OCR" if doc.get("needsOcr") else ""
    return f'{_label(doc["name"])} · {int(doc["pages"])} 页{note}'


async def manage(client, ui, words) -> str:
    """Keep local paths and selected pages out of slash-command history."""
    if not client.workspace:
        raise ValueError("请先选择一个项目。")
    action = words[0] if words else "list"
    if len(words) > 1 or action not in {"list", "import", "read"}:
        raise ValueError("用法 /goal materials [list|import|read]。文件路径和页码请在提示时输入。")
    workspace = client.workspace
    if action == "import":
        raw = await ui.input("本机材料路径，支持 PDF、Markdown 或纯文本，留空取消")
        if not raw or not raw.strip():
            return ""
        name, data = await asyncio.to_thread(_read_local_file, raw)
        if client.workspace != workspace:
            raise ValueError("当前项目已切换，请重新选择材料。")
        result = await asyncio.to_thread(client.upload, name, data)
        return "已导入当前项目 " + _description(result)

    wid = quote(workspace, safe="")
    catalog = await asyncio.to_thread(client.request, f"/api/v1/workspaces/{wid}/materials")
    docs = catalog["materials"]
    if not docs:
        return "当前项目暂无材料，可用 /goal materials import 导入。"
    choices = [f"{i}. {_description(doc)}" for i, doc in enumerate(docs, 1)]
    if action == "list":
        return "\n".join(choices)
    selected = await ui.select("选择要查看的材料", choices)
    if not selected:
        return ""
    if selected not in choices:
        raise ValueError("材料选择已变化，请重新选择。")
    doc = docs[choices.index(selected)]
    count = doc["pages"]
    if count < 1:
        raise ValueError("所选材料没有可读页面。")
    span = {"first": 1, "last": 1}
    if count > 1:
        raw = await ui.input(f"共 {count} 页，请输入页码或页段，例如 2 或 2-5，留空取消")
        if not raw or not raw.strip():
            return ""
        span = _interval(raw, count)
    sid = quote(doc["id"], safe="")
    sections = []
    number = span["first"]
    while number <= span["last"]:
        if client.workspace != workspace:
            raise ValueError("当前项目已切换，请重新选择材料。")
        end = min(number + PAGE_BATCH - 1, span["last"])
        url = f"/api/v1/sources/{sid}/pages/{number}?workspaceId={wid}"
        result = await asyncio.to_thread(client.request, url + (f"&last={end}" if end > number else ""))
        # Older services return just the first page and ignore the extra parameter.
        items = result.get("items", [result])
        if not items or len(items) > end - number + 1:
            raise ValueError("材料页码已变化，请刷新后重选。")
        for page in items:
            if page["page"] != number or page["pages"] != count:
                raise ValueError("材料页码已变化，请刷新后重选。")
            printed = page.get("printedPage")
            label = f" · 原书页码 {_label(printed)}" if printed else ""
            body = _display_value(page["text"].replace("\r\n", "\n").replace("\r", "\n"))
            if not body.strip():
                body = "本页需要 OCR 识别，暂无文字层。" if page.get("needsOcr") else "本页无可读文字。"
            sections.append(f'{_label(doc["name"])} · 第 {number} 页{label}\n{body}')
            number += 1
        if number <= span["last"] and hasattr(ui, "notify"):
            ui.notify("\n\n".join(sections), "info")
            sections.clear()
    return "\n\n".join(sections)
