"""Pair the human-only materials command with the same local service as the GUI."""
from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from misaka.cli.goal import Client
from misaka.cli.goal_materials import manage
from misaka.core.material_files import MAX_BYTES
from tests.serve.test_reading import WORKSPACES, create, page_url, pdf, upload

pytest_plugins = ["tests.serve.test_reading"]


class Prompts:
    def __init__(self, value=None, choice=0):
        self.value = value
        self.choice = choice
        self.labels = []

    async def input(self, title):
        self.labels.append(title)
        return self.value

    async def select(self, title, choices):
        self.labels.extend([title, *choices])
        return choices[self.choice] if self.choice is not None else None


class Project(Client):
    """Only the HTTP transport is substituted. Pair as an ordinary CLI client."""

    def __init__(self, client, workspace):
        self.client = client
        self.pages = []
        self.names = []
        super().__init__(8765, client.app.state.auth.issue_code(), workspace)

    def _send(self, path, payload, content_type):
        headers = {"Content-Type": content_type}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if path.startswith("/api/v1/sources/"):
            self.pages.append(path)
        if content_type == "application/octet-stream":
            self.names.append(parse_qs(urlsplit(path).query)["name"][0])
        response = self.client.request("GET" if payload is None else "POST", path,
                                       content=payload, headers=headers)
        response.raise_for_status()
        return response.json()


async def test_import_and_read_chinese_path_in_current_workspace_only(client, tmp_path):
    first = Project(client, create(client, "甲项目"))
    second = Project(client, create(client, "乙项目"))
    source = tmp_path / "私有目录" / "甲县 记录.txt"
    source.parent.mkdir()
    original = "甲县年鉴记载秋水暴涨，东南五庄皆有损失。"
    source.write_text(original, encoding="utf-8")
    result = await manage(first, Prompts(f'"{source}"'), ["import"])
    assert first.names == [source.name] and source.name in result and "私有目录" not in result
    assert source.read_text(encoding="utf-8") == original
    assert source.name in await manage(first, Prompts(), [])
    assert source.name not in await manage(second, Prompts(), ["list"])
    assert original in await manage(first, Prompts("1"), ["read"])
    assert original not in await manage(second, Prompts("1"), ["read"])
    assert not second.pages
    row, = client.get(f"{WORKSPACES}/{first.workspace}/materials").json()["materials"]
    assert first.pages == [page_url(first.workspace, row["id"], 1)]
    assert client.get(page_url(second.workspace, row["id"], 1)).status_code == 404


async def test_pdf_labels_chosen_range_and_cancellation(client):
    project = Project(client, create(client))
    source = upload(client, project.workspace, "乙县档案.pdf", pdf("乙县", 4)).json()
    assert not await manage(project, Prompts(choice=None), ["read"])
    assert not await manage(project, Prompts(None), ["read"])
    for invalid in ("0", "1-5", "3-2", "x"):
        with pytest.raises(ValueError):
            await manage(project, Prompts(invalid), ["read"])
    assert not project.pages
    text = "".join((await manage(project, Prompts("2-3"), ["read"])).split())
    assert "乙县水灾记载第2条" in text and "乙县水灾记载第3条" in text
    assert "第1条" not in text and "第4条" not in text
    assert "102" in text and "103" in text
    assert project.pages == [page_url(project.workspace, source["id"], 2) + "&last=3"]
    assert client.get(page_url(project.workspace, source["id"], 2) + "&last=5").status_code == 400


async def test_import_fails_before_upload_and_never_echoes_private_paths(tmp_path):
    project = SimpleNamespace(workspace="project")
    assert not await manage(project, Prompts(None), ["import"])
    parent = tmp_path / "私人资料"
    parent.mkdir()
    large = parent / "过大.txt"
    with large.open("wb") as stream:
        stream.truncate(MAX_BYTES + 1)
    empty = parent / "空白.md"
    empty.write_bytes(b"")
    for bad in (parent / "未找到.pdf", parent / "不可导入.exe", large, empty,
                r"\\host\私人资料\file.md", r"C:\私人资料\private.txt:stream.txt"):
        with pytest.raises(ValueError) as exc:
            await manage(project, Prompts(str(bad)), ["import"])
        assert "私人资料" not in str(exc.value)
    for command in ("import", "read", "list"):
        with pytest.raises(ValueError) as exc:
            await manage(project, Prompts(), [command, str(large)])
        assert "私人资料" not in str(exc.value)


async def test_original_and_catalog_are_terminal_safe():
    unsafe = "\x1b[31m恶意\x1b[0m\x9b\x07\r\u202e"

    def request(path):
        if path.endswith("/materials"):
            return {"materials": [{"id":"doc", "name":unsafe, "pages":1, "sourceVersion":"abc", "kind":"pdf"}]}
        return {"name":unsafe, "text":unsafe + "原文", "printedPage":unsafe, "page":1, "pages":1}

    ui = Prompts("1")
    project = SimpleNamespace(workspace="ws", request=request)
    rendered = await manage(project, ui, ["read"])
    assert "原文" in rendered
    rendered += await manage(project, ui, ["list"])
    assert not set("\x1b\x9b\x07\r\u202e") & set(rendered + "".join(ui.labels))
